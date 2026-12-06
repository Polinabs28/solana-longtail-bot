import asyncio
import html
import json
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote

import requests
from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)
from openai import OpenAI

try:
    from curl_cffi import requests as curl_requests
except ImportError:  # curl_cffi is optional; requests remains the fallback
    curl_requests = None

load_dotenv()

COINGECKO_API_KEY = os.getenv("COINGECKO_API_KEY")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

# AI provider (OpenAI-compatible endpoint configured in .env)
AI_API_KEY = os.getenv("OPENCODE_API_KEY")
AI_BASE_URL = os.getenv("OPENCODE_BASE_URL", "https://llm.sufy.com/v1").rstrip("/")
# OpenRouter's OpenAI-compatible API lives under /api/v1
if "openrouter.ai" in AI_BASE_URL and not AI_BASE_URL.endswith("/api/v1"):
    AI_BASE_URL += "/api/v1"
AI_MODEL = os.getenv("OPENCODE_MODEL", "meta-llama/llama-3.3-70b-instruct:free")

# Fallback models tried in order if the primary model is unavailable
AI_MODEL_FALLBACKS = list(
    dict.fromkeys(
        [
            AI_MODEL,
            "meta-llama/llama-3.3-70b-instruct:free",
            "google/gemma-2-9b-it:free",
            "qwen/qwen-2.5-72b-instruct:free",
        ]
    )
)

client = OpenAI(api_key=AI_API_KEY, base_url=AI_BASE_URL)

# ---- Long-tail filter config ----
MAX_MARKET_CAP_USD = 50_000_000
MAX_LONGTAIL_TOKENS = 10
MAX_SCAN_TOKENS_SHOWN = 5
MAX_MESSAGE_CHARS = 3900

# ---- Opt-in market alerts ----
ALERTS_STATE_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "alerts_state.json"
)
ALERT_CHECK_INTERVAL_SECONDS = 15 * 60
ALERT_INITIAL_DELAY_SECONDS = 60
ALERT_COOLDOWN_SECONDS = 6 * 60 * 60
ALERT_MIN_VOLUME_SPIKE = 2.0
ALERT_MIN_1H_CHANGE_PCT = 15.0
MAX_ALERTS_PER_SCAN = 3

# ---- Lightweight HTTP health-check server (Render Web Service) ----
HEALTH_HOST = "0.0.0.0"
HEALTH_PATH = "/"

# Majors, wrapped assets, liquid staking tokens and stablecoins to remove
EXCLUDED_SYMBOLS = {
    # majors / wrapped / liquid staking
    "BTC", "WBTC", "CBBTC", "TBTC", "SOL", "WSOL", "JITOSOL", "MSOL",
    "BSOL", "STSOL", "JUPSOL", "BONKSOL",
    # stablecoins
    "USDT", "USDC", "USD1", "USDG", "DAI", "USDE", "USDS", "FDUSD",
    "PYUSD", "TUSD", "USDD", "USDP", "GUSD", "FRAX", "LUSD", "EURC",
    "USDY", "USDL", "USDX",
}

SOLANA_ADDRESS_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
RISK_LABELS = {
    "low": "🟢 LOW RISK",
    "medium": "🟡 MEDIUM RISK",
    "high": "🔴 HIGH RISK",
}

# Convert any raw metric names the model echoes back into plain English.
AI_TERM_REPLACEMENTS = {
    "volume_spike_ratio_1h_vs_24h_avg": "1h volume spike ratio",
    "market_cap_or_fdv_usd": "market cap or FDV",
    "liquidity_to_mcap_pct": "liquidity-to-market-cap ratio",
    "turnover_24h_pct": "24h turnover",
    "risk_score_0_10": "risk score",
    "heuristic_risk_badge": "heuristic risk badge",
    "risk_drivers": "risk drivers",
    "change_1h_pct": "1h price change",
    "change_24h_pct": "24h price change",
    "volume_1h_usd": "1h volume",
    "volume_24h_usd": "24h volume",
    "liquidity_usd": "liquidity",
    "market_cap_usd": "market cap",
    "fdv_usd": "FDV",
    "buys_1h": "1h buys",
    "sells_1h": "1h sells",
    "pool_created_at": "pool creation time",
    # Short aliases the model may still produce.
    "volume_spike_ratio": "1h volume spike ratio",
    "liquidity_to_mcap": "liquidity-to-market-cap ratio",
    "market_cap_or_fdv": "market cap or FDV",
    "heuristic_risk": "heuristic risk",
    "risk_score": "risk score",
    "price_usd": "price (USD)",
    "volume_1h": "1h volume",
    "volume_24h": "24h volume",
    "change_1h": "1h price change",
    "change_24h": "24h price change",
    "pool_age": "pool age",
}
_AI_TERM_PATTERN = re.compile(
    r"\b(?:"
    + "|".join(
        re.escape(term) for term in sorted(AI_TERM_REPLACEMENTS, key=len, reverse=True)
    )
    + r")\b"
)


def _to_float(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


def _health_port():
    """Resolve the HTTP health-check port, preferring the PORT env var."""
    raw = os.getenv("PORT", "8080")
    try:
        port = int(str(raw).strip())
    except (TypeError, ValueError):
        print(f"WARNING: invalid PORT={raw!r}; falling back to 8080")
        return 8080
    if not 0 < port < 65536:
        print(f"WARNING: PORT={port} is out of range; falling back to 8080")
        return 8080
    return port


async def _handle_health_request(reader, writer):
    """Serve a minimal HTTP/1.1 response for Render health checks."""
    try:
        request_line = await asyncio.wait_for(reader.readline(), timeout=5)
        if not request_line:
            return
        while True:
            header = await asyncio.wait_for(reader.readline(), timeout=5)
            if not header or header in (b"\r\n", b"\n"):
                break

        parts = request_line.decode("latin-1").split()
        method = parts[0].upper() if parts else ""
        path = parts[1].split("?", 1)[0] if len(parts) > 1 else "/"

        if method in ("GET", "HEAD") and path == HEALTH_PATH:
            status, body = "200 OK", b"OK"
        else:
            status, body = "404 Not Found", b"Not Found"

        payload = b"" if method == "HEAD" else body
        response = (
            f"HTTP/1.1 {status}\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii") + payload
        writer.write(response)
        await writer.drain()
    except (asyncio.TimeoutError, ConnectionError):
        pass
    except Exception as exc:
        print(f"Health request error: {str(exc)[:120]}")
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def _start_health_server():
    """Start the lightweight health-check server on 0.0.0.0:$PORT."""
    port = _health_port()
    try:
        server = await asyncio.start_server(
            _handle_health_request, HEALTH_HOST, port
        )
    except Exception as exc:
        print(
            f"WARNING: could not start health server on "
            f"{HEALTH_HOST}:{port}: {str(exc)[:160]}"
        )
        return None
    print(f"Health check listening on http://{HEALTH_HOST}:{port}{HEALTH_PATH}")
    return server


def _load_alerts_state():
    """Load subscribers and per-token cooldowns from the lightweight JSON file."""
    state = {"subscribers": [], "cooldowns": {}}
    try:
        with open(ALERTS_STATE_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return state
    except Exception as exc:
        print(f"WARNING: could not load alert state: {exc}")
        return state

    if not isinstance(data, dict):
        return state

    subscribers = data.get("subscribers")
    if isinstance(subscribers, list):
        cleaned = set()
        for value in subscribers:
            try:
                cleaned.add(int(value))
            except (TypeError, ValueError):
                continue
        state["subscribers"] = sorted(cleaned)

    cooldowns = data.get("cooldowns")
    if isinstance(cooldowns, dict):
        for address, value in cooldowns.items():
            timestamp = _to_float(value)
            if timestamp is not None:
                state["cooldowns"][str(address)] = timestamp

    return state


def _save_alerts_state():
    """Persist alert subscribers and cooldowns, pruning stale cooldowns."""
    cooldowns = ALERTS_STATE.get("cooldowns", {})
    cutoff = time.time() - (7 * 24 * 60 * 60)
    ALERTS_STATE["cooldowns"] = {
        address: timestamp
        for address, timestamp in cooldowns.items()
        if timestamp >= cutoff
    }
    try:
        temp_path = ALERTS_STATE_FILE + ".tmp"
        with open(temp_path, "w", encoding="utf-8") as handle:
            json.dump(ALERTS_STATE, handle, indent=2, sort_keys=True)
        os.replace(temp_path, ALERTS_STATE_FILE)
    except Exception as exc:
        print(f"WARNING: could not save alert state: {exc}")


def _remove_alert_subscriber(chat_id):
    subscribers = ALERTS_STATE.get("subscribers", [])
    if chat_id in subscribers:
        subscribers.remove(chat_id)
        _save_alerts_state()


ALERTS_STATE = _load_alerts_state()


def _esc(value):
    """Escape text for Telegram HTML parse mode."""
    return html.escape(str(value), quote=False)


def _clean_ai_text(value):
    """Normalize model output and replace raw snake_case metric names."""
    text = str(value or "")
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text, flags=re.DOTALL)
    text = re.sub(r"__(.+?)__", r"\1", text, flags=re.DOTALL)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = text.replace("`", "")
    text = _AI_TERM_PATTERN.sub(
        lambda match: AI_TERM_REPLACEMENTS[match.group(0)], text
    )
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _fmt_usd(value):
    value = _to_float(value)
    if value is None:
        return "n/a"
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value >= 1_000_000_000:
        return f"{sign}${value / 1_000_000_000:.2f}B"
    if value >= 1_000_000:
        return f"{sign}${value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"{sign}${value / 1_000:.1f}K"
    return f"{sign}${value:.2f}"


def _fmt_price(value):
    value = _to_float(value)
    if value is None:
        return "n/a"
    if value >= 1:
        return f"${value:,.2f}"
    if value >= 0.01:
        return f"${value:.4f}"
    return f"${value:.8f}"


def _fmt_pct(value):
    value = _to_float(value)
    if value is None:
        return "n/a"
    return f"{value:+.1f}%"


def _fmt_spike(value):
    value = _to_float(value)
    if value is None:
        return "n/a"
    return f"{value:.2f}x"


def _short_address(address):
    address = str(address or "")
    return address if len(address) <= 12 else f"{address[:4]}...{address[-4:]}"


def _is_solana_address(value):
    return bool(SOLANA_ADDRESS_RE.match(str(value or "").strip()))


def _market_cap(token):
    return _to_float(token.get("market_cap_usd")) or _to_float(token.get("fdv_usd"))


def _request_json(url, params, headers):
    """Request JSON with a curl_cffi browser fingerprint first, then requests."""
    attempts = []
    if curl_requests is not None:
        attempts.append(
            (
                "curl_cffi",
                lambda: curl_requests.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=15,
                    impersonate="chrome",
                ),
            )
        )
    attempts.append(
        (
            "requests",
            lambda: requests.get(url, params=params, headers=headers, timeout=15),
        )
    )

    errors = []
    for label, request_fn in attempts:
        try:
            resp = request_fn()
            if resp.status_code == 200 and resp.text.strip():
                return resp.json(), None
            errors.append(f"{label}: HTTP {resp.status_code}")
        except Exception as exc:
            errors.append(f"{label}: {str(exc)[:80]}")
    return None, "; ".join(errors)


def cg_get(path, params=None):
    """GET a CoinGecko v3 path, trying Pro then Demo credentials."""
    hosts = [
        ("https://pro-api.coingecko.com/api/v3", {"x-cg-pro-api-key": COINGECKO_API_KEY}),
        ("https://api.coingecko.com/api/v3", {"x-cg-demo-api-key": COINGECKO_API_KEY}),
    ]
    base_headers = {
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    }
    errors = []
    for base, key_headers in hosts:
        headers = {**base_headers, **{k: v for k, v in key_headers.items() if v}}
        data, err = _request_json(base + path, params, headers)
        if data is not None:
            return data, None
        if err:
            errors.append(f"{base}: {err}")
    return None, "; ".join(errors)


# BTC = overall crypto baseline, SOL = Solana ecosystem baseline.
# Both always lead the data as benchmarks and are excluded from the long-tail list.
BENCHMARKS = [
    {"id": "bitcoin", "symbol": "BTC", "name": "Bitcoin", "label": "overall crypto market"},
    {"id": "solana", "symbol": "SOL", "name": "Solana", "label": "Solana ecosystem"},
]


def _fetch_benchmark(meta):
    data, err = cg_get("/coins/markets", {"vs_currency": "usd", "ids": meta["id"]})
    if data:
        c = data[0]
        return {
            "name": c.get("name", meta["name"]),
            "symbol": meta["symbol"],
            "label": meta["label"],
            "price_usd": _to_float(c.get("current_price")),
            "change_24h_pct": _to_float(c.get("price_change_percentage_24h")),
            "volume_24h_usd": _to_float(c.get("total_volume")),
            "market_cap_usd": _to_float(c.get("market_cap")),
        }, None

    # Fallback: /search/trending
    trend, trend_err = cg_get("/search/trending")
    if trend:
        for coin in trend.get("coins", []):
            item = coin.get("item", {})
            if (item.get("symbol") or "").upper() == meta["symbol"]:
                d = item.get("data", {}) or {}
                chg = d.get("price_change_percentage_24h")
                if isinstance(chg, dict):
                    chg = chg.get("usd")
                return {
                    "name": item.get("name", meta["name"]),
                    "symbol": meta["symbol"],
                    "label": meta["label"],
                    "price_usd": _to_float(d.get("price")),
                    "change_24h_pct": _to_float(chg),
                    "volume_24h_usd": _to_float(d.get("total_volume")),
                    "market_cap_usd": _to_float(d.get("market_cap")),
                }, None
    return None, f"{meta['symbol']}: {err or trend_err or 'benchmark unavailable'}"


def fetch_benchmarks():
    """Return the benchmark list (BTC first, then SOL) and any errors."""
    benchmarks = []
    errors = []
    for meta in BENCHMARKS:
        bench, err = _fetch_benchmark(meta)
        if bench:
            benchmarks.append(bench)
        if err:
            errors.append(err)
    return benchmarks, errors


def normalize_pool(pool):
    """Convert a GeckoTerminal/onchain pool into a compact token record."""
    a = pool.get("attributes", {}) or {}
    rel = pool.get("relationships", {}) or {}
    base_id = ((rel.get("base_token") or {}).get("data") or {}).get("id") or ""
    address = base_id.split("_", 1)[1] if "_" in base_id else a.get("address")

    pool_name = a.get("name") or ""
    base_symbol = pool_name.split("/")[0].strip() if "/" in pool_name else pool_name.strip()
    if not base_symbol:
        base_symbol = (address or "")[:6]

    change = a.get("price_change_percentage", {}) or {}
    volume = a.get("volume_usd", {}) or {}
    tx = a.get("transactions", {}) or {}
    h1_vol = _to_float(volume.get("h1"))
    h24_vol = _to_float(volume.get("h24"))
    avg_hourly = (h24_vol / 24.0) if h24_vol else None
    spike = (h1_vol / avg_hourly) if h1_vol and avg_hourly else None
    h1_tx = tx.get("h1", {}) or {}

    return {
        "name": base_symbol,
        "symbol": base_symbol.upper(),
        "address": address,
        "pool_address": a.get("address"),
        "price_usd": _to_float(a.get("base_token_price_usd")),
        "market_cap_usd": _to_float(a.get("market_cap_usd")),
        "fdv_usd": _to_float(a.get("fdv_usd")),
        "liquidity_usd": _to_float(a.get("reserve_in_usd")),
        "volume_1h_usd": h1_vol,
        "volume_24h_usd": h24_vol,
        "volume_spike_ratio": round(spike, 2) if spike is not None else None,
        "change_1h_pct": _to_float(change.get("h1")),
        "change_24h_pct": _to_float(change.get("h24")),
        "buys_1h": h1_tx.get("buys"),
        "sells_1h": h1_tx.get("sells"),
        "pool_created_at": a.get("pool_created_at"),
        "pool_name": pool_name,
        "source": "onchain",
    }


def is_longtail(token):
    """Keep only new low-cap tokens: drop excluded symbols and > $50M caps."""
    symbol = (token.get("symbol") or "").upper()
    if symbol in EXCLUDED_SYMBOLS:
        return False
    mcap = _market_cap(token)
    if mcap is not None and mcap > MAX_MARKET_CAP_USD:
        return False
    return True


def fetch_longtail_onchain():
    """Fetch Solana trending + new pools, filter to low-cap long-tail gems."""
    candidates = {}
    errors = []
    endpoints = [
        ("trending_pools", "/onchain/networks/solana/trending_pools"),
        ("new_pools", "/onchain/networks/solana/new_pools"),
    ]
    for label, path in endpoints:
        data, err = cg_get(path)
        if err:
            errors.append(f"{label}: {err}")
            continue
        for pool in (data or {}).get("data", []):
            token = normalize_pool(pool)
            if not is_longtail(token):
                continue
            key = (token["symbol"] or token.get("address") or "").lower()
            prev = candidates.get(key)
            if prev is None or (token.get("volume_24h_usd") or 0) > (prev.get("volume_24h_usd") or 0):
                token["source"] = label
                candidates[key] = token

    tokens = list(candidates.values())
    # Rank by recent activity; weight 1h volume to surface early spikes
    tokens.sort(
        key=lambda t: ((t.get("volume_24h_usd") or 0) + 12 * (t.get("volume_1h_usd") or 0)),
        reverse=True,
    )
    return tokens[:MAX_LONGTAIL_TOKENS], errors


def fetch_longtail_markets():
    """Fallback: low-cap Solana tokens from the markets endpoint."""
    data, err = cg_get(
        "/coins/markets",
        {
            "vs_currency": "usd",
            "category": "solana-ecosystem",
            "order": "volume_desc",
            "per_page": 100,
            "page": 1,
        },
    )
    if not data:
        return [], ([err] if err else [])

    tokens = []
    for c in data:
        token = {
            "name": c.get("name"),
            "symbol": (c.get("symbol") or "").upper(),
            "address": c.get("id"),
            "price_usd": _to_float(c.get("current_price")),
            "market_cap_usd": _to_float(c.get("market_cap")),
            "fdv_usd": _to_float(c.get("fully_diluted_valuation")),
            "liquidity_usd": None,
            "volume_1h_usd": None,
            "volume_24h_usd": _to_float(c.get("total_volume")),
            "volume_spike_ratio": None,
            "change_1h_pct": None,
            "change_24h_pct": _to_float(c.get("price_change_percentage_24h")),
            "buys_1h": None,
            "sells_1h": None,
            "pool_created_at": None,
            "pool_name": None,
            "source": "markets",
        }
        if is_longtail(token):
            tokens.append(token)

    tokens.sort(key=lambda t: t.get("volume_24h_usd") or 0, reverse=True)
    return tokens[:MAX_LONGTAIL_TOKENS], []


def fetch_trending_data():
    """Return (benchmarks, longtail_tokens, errors). BTC and SOL lead the data."""
    benchmarks, bench_errors = fetch_benchmarks()
    tokens, errors = fetch_longtail_onchain()
    if not tokens:
        market_tokens, market_errors = fetch_longtail_markets()
        tokens = market_tokens
        errors += market_errors
    return benchmarks, tokens, bench_errors + errors


def fetch_token_by_address(address):
    """Fetch live on-chain token + pool metrics for a specific Solana contract."""
    address = str(address or "").strip()
    errors = []

    token_info, token_err = cg_get(f"/onchain/networks/solana/tokens/{address}")
    if token_err:
        errors.append(f"token endpoint: {token_err}")

    pools_data, pools_err = cg_get(
        f"/onchain/networks/solana/tokens/{address}/pools",
        {"page": 1},
    )
    if pools_err:
        errors.append(f"pools endpoint: {pools_err}")

    attrs = ((token_info or {}).get("data") or {}).get("attributes") or {}
    pool_records = []
    for pool in (pools_data or {}).get("data", []) or []:
        record = normalize_pool(pool)
        if record.get("address"):
            pool_records.append(record)

    # Prefer pools where this contract is the base token, so pool metrics are
    # directly attributable to the requested token.
    base_matches = [p for p in pool_records if p.get("address") == address]
    usable_pools = base_matches or pool_records
    best_pool = None
    for record in usable_pools:
        if best_pool is None or (record.get("liquidity_usd") or 0) > (best_pool.get("liquidity_usd") or 0):
            best_pool = record

    if not attrs and not best_pool:
        return None, errors

    token = dict(best_pool or {})
    token["address"] = address
    token["name"] = attrs.get("name") or token.get("name") or address[:6]
    token["symbol"] = (attrs.get("symbol") or token.get("symbol") or address[:6]).upper()

    price = _to_float(attrs.get("price_usd"))
    if price is not None:
        token["price_usd"] = price
    fdv = _to_float(attrs.get("fdv_usd"))
    if fdv is not None:
        token["fdv_usd"] = fdv
    market_cap = _to_float(attrs.get("market_cap_usd"))
    if market_cap is not None:
        token["market_cap_usd"] = market_cap
    liquidity = _to_float(attrs.get("total_reserve_in_usd"))
    if liquidity is not None:
        token["liquidity_usd"] = liquidity

    volume = attrs.get("volume_usd") or {}
    if isinstance(volume, dict):
        vol_24h = _to_float(volume.get("h24"))
        if vol_24h is not None:
            token["volume_24h_usd"] = vol_24h
        vol_1h = _to_float(volume.get("h1"))
        if vol_1h is not None:
            token["volume_1h_usd"] = vol_1h

    token["total_supply"] = _to_float(attrs.get("total_supply"))
    token["source"] = "token_lookup"
    return token, errors


def calculate_risk(token):
    """Heuristic risk badge from liquidity/MCap and volume/price behaviour."""
    liquidity = _to_float(token.get("liquidity_usd"))
    cap = _market_cap(token)
    volume_24h = _to_float(token.get("volume_24h_usd"))
    spike = _to_float(token.get("volume_spike_ratio"))
    change_1h = _to_float(token.get("change_1h_pct"))
    change_24h = _to_float(token.get("change_24h_pct"))
    buys = token.get("buys_1h")
    sells = token.get("sells_1h")

    ratio = (liquidity / cap) if liquidity is not None and cap and cap > 0 else None
    turnover = (volume_24h / cap) if volume_24h is not None and cap and cap > 0 else None

    score = 0
    reasons = []

    if ratio is None:
        score += 2
        reasons.append("liquidity depth unavailable")
    elif ratio < 0.01:
        score += 3
        reasons.append("very thin liquidity relative to market cap")
    elif ratio < 0.03:
        score += 2
        reasons.append("thin liquidity relative to market cap")
    elif ratio < 0.05:
        score += 1
        reasons.append("moderate liquidity relative to market cap")
    else:
        reasons.append("healthy liquidity relative to market cap")

    if turnover is None:
        score += 1
        reasons.append("24h turnover unavailable")
    elif turnover < 0.05:
        score += 1
        reasons.append("low 24h trading activity")
    elif turnover > 3:
        score += 2
        reasons.append("exceptionally high 24h turnover")
    elif turnover > 1:
        score += 1
        reasons.append("elevated 24h turnover")
    else:
        reasons.append("normal 24h turnover")

    if spike is not None:
        if spike >= 10:
            score += 1
            reasons.append("extreme 1h volume spike")
        elif spike >= 3:
            reasons.append("strong 1h volume spike")

    if change_24h is not None:
        if change_24h <= -35:
            score += 2
            reasons.append("severe 24h drawdown")
        elif change_24h <= -20:
            score += 1
            reasons.append("sharp 24h drawdown")

    if change_1h is not None and change_1h <= -20:
        score += 1
        reasons.append("sharp 1h drawdown")

    if buys is not None and sells is not None and (buys + sells) > 0:
        if sells >= max(10, buys * 1.5):
            score += 1
            reasons.append("sell pressure outpaces buying")
        elif buys >= max(10, sells * 2):
            reasons.append("buy pressure is dominant")

    if score <= 1:
        level = "low"
    elif score <= 3:
        level = "medium"
    else:
        level = "high"

    return {
        "level": level,
        "label": RISK_LABELS[level],
        "score": min(score, 10),
        "liquidity_mcap_pct": (ratio * 100) if ratio is not None else None,
        "turnover_pct": (turnover * 100) if turnover is not None else None,
        "reasons": reasons,
        "summary": "; ".join(reasons[:3]),
    }


def _run_ai(prompt, max_tokens=500, temperature=0.4):
    last_error = None
    for model_name in AI_MODEL_FALLBACKS:
        try:
            response = client.chat.completions.create(
                model=model_name,
                messages=[{"role": "user", "content": prompt}],
                temperature=temperature,
                max_tokens=max_tokens,
            )
            return response.choices[0].message.content or ""
        except Exception as exc:
            last_error = exc
    raise last_error


def analyze_with_ai(benchmarks, tokens):
    bench_summary = (
        {
            b["symbol"]: {
                "Label": b.get("label"),
                "Price (USD)": b.get("price_usd"),
                "24h price change (%)": b.get("change_24h_pct"),
                "24h volume (USD)": _fmt_usd(b.get("volume_24h_usd")),
                "Market cap (USD)": _fmt_usd(b.get("market_cap_usd")),
            }
            for b in benchmarks
        }
        if benchmarks
        else "unavailable"
    )

    compact = []
    for t in tokens:
        risk = calculate_risk(t)
        compact.append(
            {
                "Symbol": t.get("symbol"),
                "Name": t.get("name"),
                "Contract address": t.get("address"),
                "Price (USD)": t.get("price_usd"),
                "Market cap or FDV (USD)": _fmt_usd(_market_cap(t)),
                "Liquidity (USD)": _fmt_usd(t.get("liquidity_usd")),
                "Liquidity-to-market-cap (%)": (
                    round(risk["liquidity_mcap_pct"], 2)
                    if risk["liquidity_mcap_pct"] is not None
                    else None
                ),
                "1h volume (USD)": _fmt_usd(t.get("volume_1h_usd")),
                "24h volume (USD)": _fmt_usd(t.get("volume_24h_usd")),
                "1h volume spike ratio (vs 24h hourly average)": t.get(
                    "volume_spike_ratio"
                ),
                "1h price change (%)": t.get("change_1h_pct"),
                "24h price change (%)": t.get("change_24h_pct"),
                "1h buys": t.get("buys_1h"),
                "1h sells": t.get("sells_1h"),
                "Pool created at": t.get("pool_created_at"),
                "Heuristic risk badge": risk["label"],
                "Data source": t.get("source"),
            }
        )

    prompt = (
        "You are a Solana long-tail trading analyst.\n"
        "MARKET & ECOSYSTEM BENCHMARKS - Bitcoin (BTC = overall crypto market) and "
        f"Solana (SOL = Solana ecosystem): {bench_summary}\n\n"
        "Below are new / low-cap Solana tokens (long-tail gems), already filtered to exclude majors, "
        "stables and tokens above $50M market cap.\n"
        "Use BTC as the overall market baseline and SOL as the Solana ecosystem baseline. "
        "Compare each token's strength against BOTH BTC and SOL - explicitly call out tokens that "
        "outperform even while SOL is falling, and tokens that are weaker than the ecosystem.\n"
        "For each token judge price momentum, early volume spikes "
        "(a 1h volume spike ratio above ~2 means 1h volume is running hot), "
        "buy/sell pressure, liquidity, and breakout potential.\n"
        "Rank the tokens with the strongest early volume spike or breakout setup first. "
        "Flag clear risks: thin liquidity, very new pools, possible rug/honeypot behavior, and overextension.\n"
        "Use plain English metric names in your response - never snake_case field names. "
        "Respond in clear, professional English. "
        "Write concise plain text only (no markdown symbols like ** or #). Keep under 1800 characters.\n\n"
        f"LONG-TAIL SOLANA TOKENS:\n{compact}"
    )
    return _run_ai(prompt, max_tokens=500, temperature=0.4)


def analyze_token_risk(token, deep=False):
    """Run a concise (or deep) AI risk review for one token."""
    risk = calculate_risk(token)
    metrics = {
        "Name": token.get("name"),
        "Symbol": token.get("symbol"),
        "Contract address": token.get("address"),
        "Price (USD)": token.get("price_usd"),
        "Market cap (USD)": token.get("market_cap_usd"),
        "FDV (USD)": token.get("fdv_usd"),
        "Liquidity (USD)": token.get("liquidity_usd"),
        "Liquidity-to-market-cap (%)": (
            round(risk["liquidity_mcap_pct"], 2)
            if risk["liquidity_mcap_pct"] is not None
            else None
        ),
        "1h volume (USD)": token.get("volume_1h_usd"),
        "24h volume (USD)": token.get("volume_24h_usd"),
        "24h turnover (% of market cap)": (
            round(risk["turnover_pct"], 2) if risk["turnover_pct"] is not None else None
        ),
        "1h volume spike ratio (vs 24h hourly average)": token.get(
            "volume_spike_ratio"
        ),
        "1h price change (%)": token.get("change_1h_pct"),
        "24h price change (%)": token.get("change_24h_pct"),
        "1h buys": token.get("buys_1h"),
        "1h sells": token.get("sells_1h"),
        "Pool created at": token.get("pool_created_at"),
        "Heuristic risk badge": risk["label"],
        "Risk score (0-10)": risk["score"],
        "Risk drivers": risk["reasons"],
    }

    prompt = (
        "You are a Solana on-chain risk analyst. Audit the token below using only the supplied metrics.\n"
        f"TOKEN METRICS:\n{json.dumps(metrics, ensure_ascii=False, default=str)}\n\n"
        "Cover: liquidity depth and exit risk; 24h/1h volume authenticity and spike quality; "
        "price momentum; buy/sell pressure; pool age; and possible rug pull, honeypot, or "
        "overextension red flags. Call out what the data does NOT prove. Do not invent holder "
        "concentration or contract security data that is not provided. "
        "Finish with 'Verdict:' and a one-line summary aligned with the heuristic risk badge. "
        + (
            "Go deeper than a standard check and include concrete invalidation signals to watch. "
            "Keep under 1800 characters. "
            if deep
            else "Keep under 900 characters. "
        )
        + "Use plain English metric names - never snake_case field names. "
        "Respond in clear, professional English, plain text only, no markdown symbols, no financial advice."
    )
    return _run_ai(prompt, max_tokens=1100 if deep else 700, temperature=0.3)


def analyze_alert_with_ai(token, trigger_reasons):
    """Produce a brief AI summary for an opt-in market alert."""
    risk = calculate_risk(token)
    metrics = {
        "Name": token.get("name"),
        "Symbol": token.get("symbol"),
        "Contract address": token.get("address"),
        "Price (USD)": token.get("price_usd"),
        "Market cap or FDV (USD)": _fmt_usd(_market_cap(token)),
        "Liquidity (USD)": _fmt_usd(token.get("liquidity_usd")),
        "24h volume (USD)": _fmt_usd(token.get("volume_24h_usd")),
        "1h volume spike ratio (vs 24h hourly average)": token.get(
            "volume_spike_ratio"
        ),
        "1h price change (%)": token.get("change_1h_pct"),
        "24h price change (%)": token.get("change_24h_pct"),
        "1h buys": token.get("buys_1h"),
        "1h sells": token.get("sells_1h"),
        "Heuristic risk badge": risk["label"],
        "Risk drivers": risk["summary"],
    }
    prompt = (
        "You are a Solana on-chain market alert analyst.\n"
        f"ALERT TRIGGER: {'; '.join(trigger_reasons)}\n"
        f"TOKEN METRICS:\n{json.dumps(metrics, ensure_ascii=False, default=str)}\n\n"
        "Write a brief 2-4 sentence alert summary for a Telegram message. Explain what "
        "moved, whether the volume and price action looks credible or speculative, and "
        "the main risk. Do not invent holder or contract-security data. Use plain English "
        "metric names - never snake_case field names. No markdown symbols. Keep under "
        "500 characters. Do not give financial advice."
    )
    return _run_ai(prompt, max_tokens=320, temperature=0.3)


def build_alert_text(token, summary, trigger_reasons):
    stamp = datetime.now(timezone.utc).strftime("%d %b %Y %H:%M UTC")
    symbol = _esc(token.get("symbol") or "?")
    name = _esc(token.get("name") or "")
    address = _esc(token.get("address") or "")
    risk = calculate_risk(token)
    ratio = risk["liquidity_mcap_pct"]
    ratio_text = f"{ratio:.2f}%" if ratio is not None else "n/a"

    lines = [
        "<b>🚨 SOLANA LONG-TAIL ALERT</b>",
        f"<i>{stamp}</i>",
        f"<b>${symbol}</b> · {risk['label']}",
    ]
    if name and name.upper() != symbol.upper():
        lines.append(f"<i>{name}</i>")
    lines.extend(
        [
            f"<code>{address}</code>",
            "",
            f"<b>Trigger</b> {_esc('; '.join(trigger_reasons))}",
            "",
            f"<b>Price</b> {_fmt_price(token.get('price_usd'))}",
            f"<b>Liquidity</b> {_fmt_usd(token.get('liquidity_usd'))}",
            f"<b>24h Volume</b> {_fmt_usd(token.get('volume_24h_usd'))}",
            f"<b>Market Cap / FDV</b> {_fmt_usd(_market_cap(token))}",
            f"<b>1h Volume Spike</b> {_fmt_spike(token.get('volume_spike_ratio'))}",
            f"<b>1h Price Change</b> {_fmt_pct(token.get('change_1h_pct'))}",
            f"<b>Liquidity / MCap</b> {ratio_text}",
            "",
            "<b>🤖 AI Summary</b>",
            "<blockquote expandable>"
            + _esc(_clean_ai_text(summary or "AI summary unavailable.")[:600])
            + "</blockquote>",
            "",
            "<i>Informational only — not financial advice.</i>",
            "<i>Data provided by CoinGecko API</i>",
        ]
    )
    return _clip_html("\n".join(lines))


def build_alert_keyboard(address):
    return InlineKeyboardMarkup(_trade_button_rows(address))


def _trade_button_rows(address):
    encoded = quote(address, safe="")
    return [
        [
            InlineKeyboardButton("🪐 Jupiter", url=f"https://jup.ag/swap/SOL-{encoded}"),
            InlineKeyboardButton(
                "📈 DexScreener", url=f"https://dexscreener.com/solana/{encoded}"
            ),
        ],
        [
            InlineKeyboardButton(
                "🐦 Birdeye",
                url=f"https://birdeye.so/token/{encoded}?chain=solana",
            ),
            InlineKeyboardButton(
                "🔎 Solscan", url=f"https://solscan.io/token/{encoded}"
            ),
        ],
    ]


def build_scan_keyboard(tokens):
    rows = []
    shown = 0
    for token in tokens:
        address = token.get("address")
        if not _is_solana_address(address):
            continue
        symbol = re.sub(r"\s+", " ", str(token.get("symbol") or "TOKEN"))[:12]
        rows.extend(_trade_button_rows(address))
        rows.append(
            [
                InlineKeyboardButton(
                    f"📊 AI Deep Audit ${symbol}",
                    callback_data=f"audit:{address}",
                )
            ]
        )
        shown += 1
        if shown >= MAX_SCAN_TOKENS_SHOWN:
            break
    rows.append([InlineKeyboardButton("🔄 Refresh Scan", callback_data="refresh")])
    return InlineKeyboardMarkup(rows)


def build_check_keyboard(address):
    return InlineKeyboardMarkup(_trade_button_rows(address))


def _benchmark_block(benchmarks):
    if not benchmarks:
        return "<b>📈 Market Baselines</b>\nUnavailable"
    lines = ["<b>📈 Market Baselines</b>"]
    for b in benchmarks:
        lines.append(
            f"<b>{_esc(b.get('symbol') or '?')}</b> "
            f"{_fmt_price(b.get('price_usd'))} "
            f"({_fmt_pct(b.get('change_24h_pct'))}) · "
            f"Vol {_fmt_usd(b.get('volume_24h_usd'))}"
        )
    return "\n".join(lines)


def _token_card(rank, token):
    symbol = _esc(token.get("symbol") or "?")
    name = _esc(token.get("name") or "")
    risk = calculate_risk(token)
    ratio = risk["liquidity_mcap_pct"]
    ratio_text = f"{ratio:.2f}%" if ratio is not None else "n/a"
    cap = _market_cap(token)

    lines = [f"<b>{rank}. ${symbol}</b> · {risk['label']}"]
    if name and name.upper() != symbol.upper():
        lines.append(f"<i>{name}</i>")
    lines.append(
        f"Price {_fmt_price(token.get('price_usd'))} · "
        f"MCap/FDV {_fmt_usd(cap)}"
    )
    lines.append(
        f"Liquidity {_fmt_usd(token.get('liquidity_usd'))} · "
        f"24h Vol {_fmt_usd(token.get('volume_24h_usd'))}"
    )
    activity = (
        f" · 1h Buys/Sells {token.get('buys_1h')}/{token.get('sells_1h')}"
        if token.get("buys_1h") is not None and token.get("sells_1h") is not None
        else ""
    )
    lines.append(
        f"24h {_fmt_pct(token.get('change_24h_pct'))} · "
        f"1h Vol Spike {_fmt_spike(token.get('volume_spike_ratio'))}{activity}"
    )
    lines.append(f"Liq/MCap {ratio_text} · {_esc(risk['summary'])}")
    return "\n".join(lines)


def _clip_html(text, limit=MAX_MESSAGE_CHARS):
    """Keep messages below Telegram's limit without leaving broken HTML tags."""
    if len(text) <= limit:
        return text

    cut = text.rfind("\n\n", 0, limit)
    if cut < limit // 2:
        cut = text.rfind("\n", 0, limit)
    if cut < limit // 2:
        cut = limit

    clipped = text[:cut].rstrip()
    last_open = clipped.rfind("<")
    last_close = clipped.rfind(">")
    if last_open > last_close:
        clipped = clipped[:last_open].rstrip()

    for tag in ("b", "i", "code", "a", "blockquote"):
        opens = len(re.findall(rf"<{tag}(?:\s[^>]*)?>", clipped))
        closes = len(re.findall(rf"</{tag}>", clipped))
        if opens > closes:
            clipped += f"</{tag}>" * (opens - closes)

    return clipped + "\n\n<i>… output truncated.</i>"


def build_trending_text(benchmarks, tokens, analysis, errors):
    stamp = datetime.now(timezone.utc).strftime("%d %b %Y %H:%M UTC")
    parts = [
        "<b>🔍 SOLANA LONG-TAIL SCAN</b>",
        f"<i>Updated {stamp} · low-cap Solana tokens below "
        f"{_fmt_usd(MAX_MARKET_CAP_USD)} market cap</i>",
        _benchmark_block(benchmarks),
    ]

    analysis_text = _clean_ai_text(analysis)
    if analysis_text:
        if len(analysis_text) > 1100:
            analysis_text = analysis_text[:1097].rstrip() + "..."
        parts.append(
            "<b>🧠 AI Market Read</b>\n"
            f"<blockquote expandable>{_esc(analysis_text)}</blockquote>"
        )

    if tokens:
        cards = [
            _token_card(i, token)
            for i, token in enumerate(tokens[:MAX_SCAN_TOKENS_SHOWN], start=1)
        ]
        parts.append("<b>🎯 Top Long-Tail Tokens</b>\n\n" + "\n\n".join(cards))
    else:
        parts.append(
            "<b>🎯 Top Long-Tail Tokens</b>\n"
            "No tokens matched the long-tail filter this time."
        )

    if errors:
        note = "; ".join(str(e) for e in errors[:2])
        if len(note) > 300:
            note = note[:297] + "..."
        parts.append(f"<i>⚠️ Data note: {_esc(note)}</i>")

    parts.append(
        "<i>Risk badges are heuristic, based on liquidity/market-cap and volume "
        "trends. Informational only — not financial advice.</i>\n"
        "<i>Data provided by CoinGecko API</i>"
    )
    return _clip_html("\n\n".join(parts))


def build_check_text(token, analysis, risk, errors, deep=False):
    symbol = _esc(token.get("symbol") or "?")
    name = _esc(token.get("name") or "")
    address = _esc(token.get("address") or "")
    ratio = risk["liquidity_mcap_pct"]
    ratio_text = f"{ratio:.2f}%" if ratio is not None else "n/a"
    title = "📊 AI DEEP AUDIT" if deep else "🔎 TOKEN CHECK"

    lines = [f"<b>{title} · ${symbol}</b>"]
    if name and name.upper() != symbol.upper():
        lines.append(f"<i>{name}</i>")
    lines.extend(
        [
            f"{risk['label']} · Risk score {risk['score']}/10",
            f"<code>{address}</code>",
            "",
            f"<b>Price</b> {_fmt_price(token.get('price_usd'))}",
        ]
    )
    lines.extend(
        [
            f"<b>Liquidity</b> {_fmt_usd(token.get('liquidity_usd'))}",
            f"<b>24h Volume</b> {_fmt_usd(token.get('volume_24h_usd'))}",
            f"<b>Market Cap / FDV</b> {_fmt_usd(_market_cap(token))}",
            f"<b>24h Change</b> {_fmt_pct(token.get('change_24h_pct'))}",
            f"<b>1h Volume Spike</b> {_fmt_spike(token.get('volume_spike_ratio'))}",
            f"<b>Liquidity / MCap</b> {ratio_text}",
        ]
    )
    if token.get("buys_1h") is not None and token.get("sells_1h") is not None:
        lines.append(
            f"<b>1h Buys / Sells</b> {token.get('buys_1h')} / {token.get('sells_1h')}"
        )
    if token.get("pool_created_at"):
        lines.append(f"<b>Pool Created</b> {_esc(token.get('pool_created_at'))}")

    lines.extend(
        [
            "",
            f"<b>Risk Drivers</b> {_esc(risk['summary'])}",
            "",
            "<b>🤖 AI Risk Analysis</b>",
            "<blockquote expandable>"
            + _esc(
                _clean_ai_text(analysis or "AI analysis is unavailable right now.")[
                    :1800
                ]
            )
            + "</blockquote>",
        ]
    )

    if errors:
        note = "; ".join(str(e) for e in errors[:2])
        if len(note) > 240:
            note = note[:237] + "..."
        lines.extend(["", f"<i>⚠️ Data note: {_esc(note)}</i>"])

    lines.extend(
        [
            "",
            "<i>Informational only — not financial advice.</i>",
            "<i>Data provided by CoinGecko API</i>",
        ]
    )
    return _clip_html("\n".join(lines))


async def _scan_results():
    benchmarks, tokens, errors = await asyncio.to_thread(fetch_trending_data)
    if not benchmarks and not tokens:
        return None, None, errors

    try:
        analysis = await asyncio.to_thread(analyze_with_ai, benchmarks, tokens)
    except Exception as exc:
        analysis = ""
        errors.append(f"AI analysis unavailable: {str(exc)[:120]}")

    text = build_trending_text(benchmarks, tokens, analysis, errors)
    return text, build_scan_keyboard(tokens), errors


async def alerts_on(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    subscribers = ALERTS_STATE.setdefault("subscribers", [])
    if chat_id in subscribers:
        message = "<b>🔔 Market alerts are already enabled for this chat.</b>"
    else:
        subscribers.append(chat_id)
        subscribers.sort()
        _save_alerts_state()
        message = (
            "<b>🔔 Market alerts enabled.</b>\n\n"
            "This chat will receive opt-in Solana long-tail alerts when a token "
            "under $50M market cap shows a 1h volume spike of at least 2.0x or "
            "a 1h price gain of at least 15%. Scans run every 15 minutes, and "
            "each token has a cooldown to prevent spam.\n\n"
            "Use /alerts_off to unsubscribe."
        )
    await update.message.reply_text(message, parse_mode=ParseMode.HTML)


async def alerts_off(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    subscribers = ALERTS_STATE.setdefault("subscribers", [])
    if chat_id in subscribers:
        subscribers.remove(chat_id)
        _save_alerts_state()
        message = (
            "<b>🔕 Market alerts disabled for this chat.</b>\n\n"
            "Use /alerts_on to subscribe again at any time."
        )
    else:
        message = "<b>Market alerts are already disabled for this chat.</b>"
    await update.message.reply_text(message, parse_mode=ParseMode.HTML)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "<b>Solana LongTail AI Bot is online.</b>\n\n"
        "Use /trending to fetch the latest Solana long-tail analysis, "
        "/check &lt;CA&gt; to audit a specific token, or /help for instructions.",
        parse_mode=ParseMode.HTML,
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "<b>Solana LongTail AI Bot - Help</b>\n\n"
        "<b>/trending</b> - Fetch and analyze the latest Solana long-tail tokens "
        "(under $50M market cap), benchmarked against BTC and the overall crypto "
        "market, plus SOL and the Solana ecosystem.\n\n"
        "<b>/check &lt;CA&gt;</b> - Audit a specific Solana token by contract address. "
        "The bot pulls live on-chain price, liquidity, 24h volume and market-cap/FDV "
        "data, then returns a concise AI risk analysis.\n\n"
        "<b>/alerts_on</b> - Subscribe this chat to opt-in long-tail market alerts. "
        "Alerts are checked every 15 minutes and only fire for tokens under $50M "
        "market cap with a 1h volume spike of at least 2.0x or a 1h price gain of "
        "at least 15%. Each token has a cooldown to prevent spam.\n\n"
        "<b>/alerts_off</b> - Unsubscribe this chat from market alerts.\n\n"
        "<b>/help</b> - Show this message.\n\n"
        "<b>Inline buttons</b>\n"
        "• <b>Refresh Scan</b> re-runs /trending with fresh data.\n"
        "• <b>Jupiter / Dex / Birdeye / Solscan</b> open Quick Trade and chart pages "
        "for the selected token.\n"
        "• <b>AI Deep Audit</b> runs a deeper AI risk breakdown for a top token.\n\n"
        "Risk badges (🟢 LOW, 🟡 MEDIUM, 🔴 HIGH) are heuristic and based on "
        "liquidity-to-market-cap ratio and volume trends. All data is for "
        "informational purposes only and is not financial advice.",
        parse_mode=ParseMode.HTML,
    )


async def trending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    status = await update.message.reply_text(
        "🔎 Fetching and analyzing Solana long-tail data..."
    )
    try:
        text, keyboard, errors = await _scan_results()
        if text is None:
            await status.edit_text(
                "<b>Data Fetch Error</b>\n"
                "Unable to retrieve market data right now. Please try again shortly.\n\n"
                f"<i>{_esc('; '.join(errors)[:300])}</i>",
                parse_mode=ParseMode.HTML,
            )
            return

        try:
            await status.edit_text(
                text,
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
            )
        except BadRequest:
            await update.message.reply_text(
                text,
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
            )
    except Exception as exc:
        await status.edit_text(
            "<b>Scan Error</b>\n"
            "Unable to complete the scan right now. Please try again shortly.\n\n"
            f"<i>{_esc(str(exc)[:300])}</i>",
            parse_mode=ParseMode.HTML,
        )


async def check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Usage: <code>/check &lt;Solana contract address&gt;</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    address = context.args[0].strip().strip(".,;")
    if not _is_solana_address(address):
        await update.message.reply_text(
            "❌ Invalid Solana contract address.\n"
            "Please send a base58 token mint address, for example:\n"
            "<code>/check DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    status = await update.message.reply_text(
        f"🔎 Checking <code>{_esc(address)}</code>...",
        parse_mode=ParseMode.HTML,
    )
    try:
        token, errors = await asyncio.to_thread(fetch_token_by_address, address)
        if not token:
            await status.edit_text(
                "<b>Token Not Found</b>\n"
                "No live on-chain data was returned for this contract address. "
                "Check the address and try again.\n\n"
                f"<i>{_esc('; '.join(errors)[:300])}</i>",
                parse_mode=ParseMode.HTML,
            )
            return

        risk = calculate_risk(token)
        try:
            analysis = await asyncio.to_thread(analyze_token_risk, token, False)
        except Exception as exc:
            analysis = (
                "AI risk analysis is temporarily unavailable. "
                f"Heuristic drivers: {risk['summary']}."
            )
            errors.append(f"AI analysis unavailable: {str(exc)[:120]}")

        text = build_check_text(token, analysis, risk, errors, deep=False)
        await status.edit_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=build_check_keyboard(address),
        )
    except Exception as exc:
        await status.edit_text(
            "<b>Check Error</b>\n"
            "Unable to complete the token check right now. Please try again shortly.\n\n"
            f"<i>{_esc(str(exc)[:300])}</i>",
            parse_mode=ParseMode.HTML,
        )


async def refresh_scan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer("Refreshing scan...")

    chat_id = query.message.chat_id if query.message else query.from_user.id
    message_id = query.message.message_id if query.message else None

    if message_id:
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text="🔄 Refreshing Solana long-tail scan...",
            )
        except BadRequest:
            pass

    try:
        text, keyboard, errors = await _scan_results()
        if text is None:
            text = (
                "<b>Data Fetch Error</b>\n"
                "Unable to retrieve market data right now. Please try again shortly.\n\n"
                f"<i>{_esc('; '.join(errors)[:300])}</i>"
            )
            keyboard = None

        if message_id:
            try:
                await context.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=keyboard,
                )
                return
            except BadRequest:
                pass

        await context.bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
    except Exception as exc:
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "<b>Refresh Error</b>\n"
                "Unable to refresh the scan right now. Please try again shortly.\n\n"
                f"<i>{_esc(str(exc)[:300])}</i>"
            ),
            parse_mode=ParseMode.HTML,
        )


async def deep_audit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data or ""
    address = data.partition(":")[2].strip()
    await query.answer("Running AI deep audit...")

    chat_id = query.message.chat_id if query.message else query.from_user.id
    if not _is_solana_address(address):
        await context.bot.send_message(
            chat_id=chat_id,
            text="❌ Invalid token address for this audit.",
        )
        return

    status = await context.bot.send_message(
        chat_id=chat_id,
        text=(
            "<b>📊 Running AI deep audit...</b>\n"
            f"<code>{_esc(address)}</code>"
        ),
        parse_mode=ParseMode.HTML,
    )

    try:
        token, errors = await asyncio.to_thread(fetch_token_by_address, address)
        if not token:
            await status.edit_text(
                "<b>Token Not Found</b>\n"
                "No live on-chain data was returned for this contract address.\n\n"
                f"<i>{_esc('; '.join(errors)[:300])}</i>",
                parse_mode=ParseMode.HTML,
            )
            return

        risk = calculate_risk(token)
        try:
            analysis = await asyncio.to_thread(analyze_token_risk, token, True)
        except Exception as exc:
            analysis = (
                "AI deep audit is temporarily unavailable. "
                f"Heuristic drivers: {risk['summary']}."
            )
            errors.append(f"AI deep audit unavailable: {str(exc)[:120]}")

        text = build_check_text(token, analysis, risk, errors, deep=True)
        await status.edit_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=build_check_keyboard(address),
        )
    except Exception as exc:
        await status.edit_text(
            "<b>Deep Audit Error</b>\n"
            "Unable to complete the audit right now. Please try again shortly.\n\n"
            f"<i>{_esc(str(exc)[:300])}</i>",
            parse_mode=ParseMode.HTML,
        )


async def _run_alert_scan(application):
    """Check the long tail and send opt-in alerts for qualifying tokens."""
    subscribers = list(ALERTS_STATE.get("subscribers", []))
    if not subscribers:
        return

    tokens, errors = await asyncio.to_thread(fetch_longtail_onchain)
    if errors:
        print(f"Alert scan data note: {'; '.join(str(e) for e in errors[:2])}")

    now = time.time()
    cooldowns = ALERTS_STATE.setdefault("cooldowns", {})
    alerts_sent = 0

    for token in tokens:
        if alerts_sent >= MAX_ALERTS_PER_SCAN:
            break

        address = token.get("address")
        if not _is_solana_address(address):
            continue
        if not is_longtail(token):
            continue
        cap = _market_cap(token)
        if cap is not None and cap > MAX_MARKET_CAP_USD:
            continue

        spike = _to_float(token.get("volume_spike_ratio"))
        change_1h = _to_float(token.get("change_1h_pct"))
        trigger_reasons = []
        if spike is not None and spike >= ALERT_MIN_VOLUME_SPIKE:
            trigger_reasons.append(
                f"1h volume spike {spike:.1f}x vs the 24h hourly average"
            )
        if change_1h is not None and change_1h >= ALERT_MIN_1H_CHANGE_PCT:
            trigger_reasons.append(f"1h price gain +{change_1h:.1f}%")
        if not trigger_reasons:
            continue

        last_alert = _to_float(cooldowns.get(address)) or 0
        if now - last_alert < ALERT_COOLDOWN_SECONDS:
            continue

        try:
            summary = await asyncio.to_thread(
                analyze_alert_with_ai, token, trigger_reasons
            )
        except Exception as exc:
            summary = (
                "AI summary unavailable. "
                + "; ".join(trigger_reasons)
                + ". Treat the move as speculative until liquidity and follow-through confirm."
            )
            print(f"Alert AI summary error: {str(exc)[:120]}")

        text = build_alert_text(token, summary, trigger_reasons)
        keyboard = build_alert_keyboard(address)
        delivered = 0

        for chat_id in list(subscribers):
            try:
                await application.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=keyboard,
                )
                delivered += 1
            except Forbidden:
                _remove_alert_subscriber(chat_id)
            except Exception as exc:
                print(f"Alert delivery error for chat {chat_id}: {str(exc)[:120]}")

        if delivered:
            cooldowns[address] = now
            _save_alerts_state()
            alerts_sent += 1


async def _alert_loop(application):
    """Run the opt-in alert scan every 15 minutes."""
    await asyncio.sleep(ALERT_INITIAL_DELAY_SECONDS)
    while True:
        try:
            await _run_alert_scan(application)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"Alert scan error: {str(exc)[:200]}")
        await asyncio.sleep(ALERT_CHECK_INTERVAL_SECONDS)


async def post_init(application):
    application.bot_data["health_server"] = await _start_health_server()
    application.bot_data["alert_task"] = asyncio.create_task(_alert_loop(application))


async def post_shutdown(application):
    server = application.bot_data.pop("health_server", None)
    if server is not None:
        server.close()
        try:
            await server.wait_closed()
        except Exception as exc:
            print(f"Health server shutdown error: {str(exc)[:120]}")

    task = application.bot_data.pop("alert_task", None)
    if task is None:
        return
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        print(f"Alert task shutdown error: {str(exc)[:120]}")


if __name__ == "__main__":
    print(
        f"Bot v9 (BTC + SOL benchmarks + Solana long-tail + /check + inline audits "
        f"+ opt-in alerts via {AI_BASE_URL}, model={AI_MODEL}) is running..."
    )
    if not AI_API_KEY:
        print("WARNING: OPENCODE_API_KEY is missing from .env")
    app = (
        ApplicationBuilder()
        .token(TELEGRAM_BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("trending", trending))
    app.add_handler(CommandHandler("check", check))
    app.add_handler(CommandHandler("alerts_on", alerts_on))
    app.add_handler(CommandHandler("alerts_off", alerts_off))
    app.add_handler(CallbackQueryHandler(refresh_scan, pattern=r"^refresh$"))
    app.add_handler(CallbackQueryHandler(deep_audit, pattern=r"^audit:"))
    app.run_polling(drop_pending_updates=True)

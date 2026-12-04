# Solana LongTail AI Bot

**Telegram:** [@SolanaLongTailAIBot](https://t.me/SolanaLongTailAIBot)

Built for the **Superteam Earn x CoinGecko Long Tail Hackathon - AI Agents Track**.

> **Data provided by CoinGecko API**

Solana LongTail AI Bot is an on-demand Telegram AI agent for discovering and auditing low-cap Solana tokens. It scans Solana trending and new pools, filters out majors and stablecoins, benchmarks the market against BTC and SOL, and uses an AI model to produce concise market reads and token risk audits.

The bot does **not** execute trades. Quick Trade buttons open third-party trading and explorer pages for the selected token.

---

## Overview

The Solana long tail moves quickly, but most low-cap tokens are noisy, thinly traded, and difficult to evaluate consistently. This bot combines live CoinGecko on-chain data with an AI analyst layer so users can:

- Surface new and low-cap Solana tokens in one command.
- Compare token strength against BTC (overall crypto market) and SOL (Solana ecosystem).
- See heuristic risk badges based on liquidity and volume behavior.
- Audit any Solana token contract address on demand.
- Jump directly to Jupiter, DexScreener, Birdeye, or Solscan.
- Request a deeper AI risk breakdown for a top scan result.

Scans and audits are request-driven. Automated market alerts are strictly opt-in via `/alerts_on` and can be stopped at any time with `/alerts_off`.

---

## Features

- **Long-tail Solana scanner**
  - Pulls Solana trending pools and new pools.
  - Excludes majors, wrapped assets, liquid staking tokens, and stablecoins.
  - Filters out tokens whose market cap, or FDV when market cap is unavailable, exceeds **$50M**.
  - Ranks candidates by recent volume activity, weighting 1h volume to surface early spikes.
  - Displays up to the top 5 tokens in the Telegram message.

- **BTC and SOL benchmarks**
  - BTC is used as the overall crypto-market baseline.
  - SOL is used as the Solana-ecosystem baseline.
  - Benchmarks lead the scan output and are excluded from the long-tail list.

- **AI market read**
  - Produces a concise market summary for the current scan.
  - Compares token momentum against both BTC and SOL.
  - Flags thin liquidity, very new pools, possible rug/honeypot behavior, and overextension.

- **Heuristic risk badges**
  - `🟢 LOW RISK`
  - `🟡 MEDIUM RISK`
  - `🔴 HIGH RISK`
  - Calculated from liquidity-to-market-cap ratio, 24h turnover, 1h volume spikes, price drawdowns, and 1h buy/sell pressure.

- **Custom token checker**
  - `/check <CA>` fetches live price, liquidity, 24h volume, market cap/FDV, and pool activity for a specific Solana token.
  - Returns a concise AI risk analysis plus Quick Trade buttons for that contract address.

- **AI Deep Audit**
  - Each top scan result with a valid Solana contract address has a `📊 AI Deep Audit $SYMBOL` button.
  - Runs a longer risk review with concrete invalidation signals.

- **Clean Telegram formatting**
  - HTML parse mode with escaped dynamic text.
  - Expandable `<blockquote expandable>` panels for AI analysis.
  - 2x2 Quick Trade button grid to avoid truncated labels on mobile.

- **Opt-in 15-minute long-tail spike alerts**
  - `/alerts_on` subscribes the current chat to Solana long-tail spike alerts; `/alerts_off` unsubscribes.
  - A background task checks the long-tail scanner every 15 minutes.
  - Alerts fire only for Solana tokens under $50M market cap with a 1h volume spike of at least 2.0x or a 1h price gain of at least 15%.
  - A 6-hour per-token cooldown and a 3-alert-per-scan cap keep alerts non-intrusive.
  - Each alert includes a brief AI summary, 2x2 Quick Trade links, and CoinGecko attribution.
  - No alerts are sent to chats that have not opted in.

---

## Bot Commands

| Command | Description |
| --- | --- |
| `/start` | Shows the welcome message and main entry points. |
| `/trending` | Runs a fresh Solana long-tail scan with BTC/SOL benchmarks and AI market commentary. |
| `/check <CA>` | Audits a specific Solana token by contract address using live on-chain/pool data and AI risk analysis. |
| `/alerts_on` | Subscribes the current chat to opt-in Solana long-tail market alerts. |
| `/alerts_off` | Unsubscribes the current chat from market alerts. |
| `/help` | Displays the command guide, button behavior, risk badges, and alert instructions. |

### Usage examples

```text
/start
/trending
/check <SOLANA_TOKEN_CONTRACT_ADDRESS>
/alerts_on
/alerts_off
/help
```

---

## Inline Buttons

| Button | Action |
| --- | --- |
| `🔄 Refresh Scan` | Re-runs `/trending` with fresh data and updates the existing message when possible. |
| `📊 AI Deep Audit $SYMBOL` | Runs a deeper AI risk audit for that top token. |
| `🪐 Jupiter` | Opens the Jupiter swap page for the token. |
| `📈 DexScreener` | Opens the DexScreener chart for the token. |
| `🐦 Birdeye` | Opens the Birdeye token page. |
| `🔎 Solscan` | Opens the Solscan token page. |

Quick Trade and explorer buttons are laid out in a 2x2 grid.

---

## Market Alerts

Market alerts are opt-in and chat-specific.

| Setting | Behavior |
| --- | --- |
| Subscription | `/alerts_on` adds the current `chat_id`; `/alerts_off` removes it. |
| Scan interval | Every 15 minutes after an initial startup delay. |
| Market-cap ceiling | Tokens must be under $50M market cap, using FDV when market cap is unavailable. |
| Volume trigger | 1h volume spike ratio of at least 2.0x versus the 24h hourly average. |
| Price trigger | 1h price gain of at least +15%. |
| Cooldown | 6 hours per token contract address. |
| Per-scan cap | Up to 3 qualifying alerts per scan. |
| AI summary | Brief 2-4 sentence alert summary. |
| Quick links | Jupiter, DexScreener, Birdeye, and Solscan in a 2x2 grid. |
| Attribution | Every alert includes “Data provided by CoinGecko API”. |

Alert subscriptions and cooldowns are stored in `alerts_state.json`, which is git-ignored and contains no API keys.

---

## Risk Badges

| Badge | Heuristic Score | General Meaning |
| --- | --- | --- |
| `🟢 LOW RISK` | 0-1 | Healthier liquidity relative to market cap and normal volume behavior. |
| `🟡 MEDIUM RISK` | 2-3 | Some thin liquidity, unusual turnover, or weaker volume/price behavior. |
| `🔴 HIGH RISK` | 4+ | Very thin liquidity, extreme volume behavior, sharp drawdowns, or sell pressure. |

The score considers:

- Liquidity-to-market-cap ratio.
- 24h volume turnover relative to market cap.
- 1h volume spike ratio versus the 24h hourly average.
- 1h and 24h price drawdowns.
- 1h buy/sell pressure.

Risk badges are heuristics, not contract audits. They do not prove that a token is safe or malicious.

---

## How It Works

1. **Fetch market baselines**
   - CoinGecko `/coins/markets` for BTC and SOL.
   - `/search/trending` as a benchmark fallback.

2. **Scan the Solana long tail**
   - `/onchain/networks/solana/trending_pools`
   - `/onchain/networks/solana/new_pools`
   - `/coins/markets?category=solana-ecosystem` as a fallback when on-chain pools are unavailable.

3. **Normalize and filter**
   - Pool and token records are converted into a compact internal format.
   - Majors, stablecoins, wrapped assets, liquid staking tokens, and tokens above the $50M ceiling are removed. The ceiling uses market cap, or FDV when market cap is unavailable.

4. **Compute risk badges**
   - A deterministic heuristic score is calculated before the AI call.
   - The AI receives the heuristic badge and supporting metrics for context.

5. **Run AI analysis**
   - The scan receives a concise market read.
   - `/check` receives a shorter risk analysis.
   - Deep Audit receives a longer risk breakdown.

6. **Format for Telegram**
   - Dynamic text is escaped with `html.escape()`.
   - Messages use HTML parse mode.
   - AI analysis is wrapped in an expandable blockquote.
   - Inline keyboards provide refresh, trade, explorer, and audit actions.

7. **Run opt-in alert checks**
   - A background async task wakes every 15 minutes.
   - If there are no subscribers, it skips the API call entirely.
   - Qualifying tokens trigger a brief AI summary and a Quick Trade alert.
   - Cooldowns and subscribers persist in `alerts_state.json`.

---

## Data Sources

| Source | Usage |
| --- | --- |
| CoinGecko API | Market data, benchmark data, and Solana on-chain pool/token metrics. |
| GeckoTerminal on-chain endpoints via CoinGecko | Trending pools, new pools, token lookup, and token pools. |
| Jupiter | Swap links. |
| DexScreener | Chart links. |
| Birdeye | Token chart and market links. |
| Solscan | Solana explorer links. |

The bot tries the CoinGecko Pro host first, then the Demo host. HTTP requests use `curl_cffi` browser impersonation when available, with a `requests` fallback.

---

## Tech Stack

- Python 3.9+
- `python-telegram-bot` for long polling and inline keyboards.
- `openai` Python client against an OpenAI-compatible endpoint.
- `requests` and optional `curl_cffi` for CoinGecko API requests.
- `python-dotenv` for local environment configuration.

---

## Project Structure

```text
solana-longtail-bot/
├── bot.py             # Telegram bot, data pipeline, risk scoring, AI prompts, formatting
├── requirements.txt   # Python dependencies
├── README.md          # Project documentation
├── .env               # Local secrets (git-ignored, never commit)
├── .gitignore         # Excludes .env, alert state, __pycache__, and *.pyc
├── alerts_state.json  # Local alert subscribers/cooldowns (git-ignored)
└── bot.log            # Runtime log created when the bot is started
```

---

## Setup

### Prerequisites

- Python 3.9 or newer.
- A Telegram bot token from [@BotFather](https://t.me/BotFather).
- A CoinGecko API key with access to the endpoints used by the bot.
- An API key for an OpenAI-compatible AI provider, such as OpenRouter.

### 1. Open the project

```bash
git clone <your-repository-url>
cd solana-longtail-bot
```

If you already have the project locally, open a terminal in the project directory.

### 2. Create a virtual environment

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

macOS / Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install dependencies

```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 4. Create `.env`

Create a file named `.env` in the project root:

```env
TELEGRAM_BOT_TOKEN=your_telegram_bot_token_here
COINGECKO_API_KEY=your_coingecko_api_key_here
OPENCODE_API_KEY=your_ai_provider_api_key_here
OPENCODE_BASE_URL=https://openrouter.ai
OPENCODE_MODEL=deepseek/deepseek-chat
PORT=8080
```

Use your own values. The placeholders above are not real credentials.

> **Security:** `.env` is listed in `.gitignore`. Never commit real API keys, bot tokens, or private credentials.

### 5. Run the bot

```bash
python bot.py
```

For a simple background run with a log file:

```bash
python -u bot.py > bot.log 2>&1
```

The bot uses Telegram long polling, so no webhook or public server is required. Only one polling instance should run per bot token. Market alerts remain off until a chat sends `/alerts_on`; subscription and cooldown state is saved to `alerts_state.json`.

### 6. Open Telegram

Start a chat with [@SolanaLongTailAIBot](https://t.me/SolanaLongTailAIBot) and send:

```text
/start
```

---

## Deploy on Render (Web Service)

The bot uses Telegram long polling, so it needs no public webhook. Render's Web Service tier still expects an HTTP port, so `bot.py` starts a lightweight health-check server alongside the Telegram poller and the 15-minute alert loop.

| Setting | Value |
| --- | --- |
| Environment | Python 3 |
| Build command | `pip install -r requirements.txt` |
| Start command | `python -u bot.py` |
| Health check path | `/` |

- The health server listens on `0.0.0.0` and reads `PORT` from the environment, defaulting to `8080`.
- `GET /` returns `200 OK` with the body `OK`; `HEAD /` is also supported, and other paths return `404`.
- Add the environment variables from the Configuration Reference in the Render dashboard. Never commit `.env`.
- The health server and alert loop are started in `post_init` and shut down cleanly in `post_shutdown`.

---

## Configuration Reference

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | Yes | None | Telegram bot token from BotFather. |
| `COINGECKO_API_KEY` | Yes | None | CoinGecko Pro or Demo API key. |
| `OPENCODE_API_KEY` | Yes | None | API key for the OpenAI-compatible AI provider. |
| `OPENCODE_BASE_URL` | No | `https://llm.sufy.com/v1` | Base URL for the OpenAI-compatible endpoint. |
| `OPENCODE_MODEL` | No | `deepseek-chat` | Primary AI model name. |
| `PORT` | No | `8080` | HTTP port for the built-in health-check server. Render sets this automatically. |

If `OPENCODE_BASE_URL` contains `openrouter.ai`, the bot automatically appends `/api/v1` when needed.

The AI client tries the configured model first, then falls back to `deepseek/deepseek-chat`.

---

## Example Flow

A typical `/trending` response includes:

1. **Scan metadata** - timestamp and $50M long-tail ceiling.
2. **Market baselines** - BTC and SOL price, 24h change, and volume.
3. **AI Market Read** - expandable blockquote with the AI summary.
4. **Top Long-Tail Tokens** - up to five token cards with:
   - Risk badge
   - Price
   - Market cap or FDV
   - Liquidity
   - 24h volume
   - 24h price change
   - 1h volume spike ratio
   - Liquidity-to-market-cap ratio
   - Risk drivers
5. **Inline keyboard** - Quick Trade 2x2 grid, AI Deep Audit buttons, and Refresh Scan.
6. **Attribution** - disclaimer and CoinGecko credit.

A `/check <CA>` response includes the token name/symbol, risk badge, contract address, live metrics, risk drivers, expandable AI risk analysis, and Quick Trade buttons for that contract.

---

## Security and Safety

- Keep `.env` private and out of version control.
- `alerts_state.json` stores only chat IDs and token cooldowns; it is git-ignored and contains no API keys.
- Rotate any API key that is accidentally exposed.
- The bot never asks for wallet private keys or seed phrases.
- The bot does not sign transactions or execute trades.
- Quick Trade links open third-party websites.
- AI output and heuristic badges are informational only.

---

## Troubleshooting

### Bot does not respond

- Confirm `TELEGRAM_BOT_TOKEN` is correct.
- Confirm only one bot polling instance is running.
- Check `bot.log` for startup or network errors.

### CoinGecko data errors

- Confirm `COINGECKO_API_KEY` is valid.
- Check the key's plan and rate limits.
- Some endpoints may require access that is not available on every plan.
- The bot attempts the Pro API host first, then the Demo host.

### AI analysis errors

- Confirm `OPENCODE_API_KEY` and `OPENCODE_BASE_URL` are correct.
- Confirm the configured `OPENCODE_MODEL` is available on your provider.
- The bot falls back to `deepseek/deepseek-chat` if the primary model fails.
- Data-only results can still be returned when the AI call fails.

### Market alerts are not arriving

- Confirm the chat is subscribed with `/alerts_on`.
- Alerts only fire when a token under $50M market cap meets the 1h volume or price trigger.
- A token can be silent for up to 6 hours after a previous alert due to its cooldown.
- The per-scan cap is 3 alerts, so additional qualifying tokens wait for a later scan.
- Check `bot.log` for CoinGecko, AI, or Telegram delivery errors.

### No Quick Trade buttons for a token

- The buttons require a valid Solana contract address.
- Fallback market data may return a CoinGecko identifier rather than a Solana mint address.

---

## Attribution

**Data provided by CoinGecko API.**

Market data and Solana on-chain pool data used by this project are provided by the CoinGecko API. The attribution is also displayed in the bot's `/trending`, `/check`, AI Deep Audit, and market alert footers.

Jupiter, DexScreener, Birdeye, and Solscan are third-party services with their own terms and policies.

---

## Disclaimer

This bot is for research and informational purposes only. It is not financial advice, an endorsement, or a guarantee of token safety. Low-cap and long-tail tokens are highly volatile and can lose all value. Always do your own research and manage risk carefully.

---

**Built for the Superteam Earn x CoinGecko Long Tail Hackathon - AI Agents Track.**

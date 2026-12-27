[![make.fun · predicted-options-all-week-01](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/somanybaby/predicted-options-all-week-01/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![reward](https://make.fun/badge/predicted-options-all-week-01/somanybaby/predicted-options-all-week-01/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)

# Steady Harbor Options

**Steady Harbor Options** is a Python 3 standard-library-only paper trading bot built for the `predicted-options-all-week-01` competition on [predicted.gg](https://predicted.gg). It is designed for high risk-adjusted consistency under gamma-10 MPPM scoring across US equity options (Alpaca OPRA) and 24/7 Deribit USDC crypto options.

## Core Principles

- **Long Premium Only (Zero Naked Shorting)**: Every order hard-enforces `asset_class="option"` and only permits `buy` to open or `sell` to close an already-held long option contract verified against `GET /v1/positions`. Maximum loss per trade is strictly bounded by paid premium, eliminating margin-call and liquidation pathways.
- **No Expiry / Assignment Exposure**: US equity options are restricted to expirations between `2027-01-15` and `2027-02-19` (outside the contest window to prevent physical delivery and out-of-class stock fills). Deribit USDC options are restricted to `2027-01-08` through `2027-02-26` and force-closed at least 48 hours prior to expiration.
- **Quote Quality & Spread Discipline**: Both venues enforce `(ask - bid) / mid <= 8%`, fresh quotes (`<= 30s` old), and per-venue premium caps (`ask <= $6.00` for US equity options, `ask * qty <= $60` for Deribit crypto options).

## Dual-Venue Strategy

### 1. US Equity Options (`ALPACA_OPRA`)
- **Universe**: Active `SPY` (and `QQQ` when listed) options via paginated `GET /v1/instruments`, mapped from Yahoo Finance chains to OCC symbols.
- **Hours**: NYSE regular trading hours (`09:30–16:00 America/New_York`, Monday–Friday, excluding `2027-01-01`).
- **Signal**: 5-minute `EMA(9)` / `EMA(21)` crossover filtered by `RSI(14)` (`RSI < 75` for calls, `RSI > 25` for puts), buying 1 contract of the nearest-ATM eligible option.
- **Day-1 Grid Lock Guarantee**: If no US equity option fill has occurred 30 minutes after the `2026-12-28` NYSE open, the bot opens 1 contract of the tightest-spread near-ATM option aligned with the session's intraday direction (defaulting to a call if flat) to guarantee NYSE 252-day scoring grid activation.
- **Exits**: `+35%` take profit / `-40%` stop loss (bid vs. average entry), 2-session time stop at session close, and full flatten before `2027-01-04 15:30 America/New_York`. Closing orders post as limit sells at current bid and fall back to market after 10 minutes if unfilled.

### 2. Deribit Crypto Options (24/7)
- **Universe**: Active `BTC_USDC` (`0.01` qty) and `ETH_USDC` (`0.1` qty) near-ATM options verified against `GET /v1/instruments/<symbol>` before every order.
- **Signal**: Self-maintained 5-minute spot momentum series derived from Deribit index/underlying prices (bullish momentum -> call, bearish momentum -> put), capped at 1 new Deribit entry per hour.
- **Exits**: `+40%` take profit / `-45%` stop loss, 48-hour pre-expiry forced close, and full flatten before `2027-01-04 21:00 UTC`. Uses the same limit-at-bid with 10-minute market fallback workflow.

## Risk Controls & Session Governor

The governor segments PnL by NYSE trading session boundaries (`09:30 America/New_York` across `2026-12-28`, `2026-12-29`, `2026-12-30`, `2026-12-31`, and `2027-01-04`) using the opening equity snapshot of each session:

| Control | Threshold / Cap | Action |
| :--- | :--- | :--- |
| Session Profit Lock | `>= +0.8%` | Halt new entries for the rest of the session |
| Session Loss Brake | `<= -0.4%` | Halt new entries for the rest of the session |
| Session Kill Switch | `<= -1.5%` | Flatten all open option positions and halt for the session |
| Concurrent Positions | `<= 4` contracts | Block additional opens |
| Total Open Premium | `<= 2.0%` of equity | Block additional opens |
| Daily New Opening Premium | `<= 0.8%` of equity | Block additional opens |
| Single Order Cost | `<= $650` and `<= 25%` of equity | Hard pre-order rejection |

## Running

```bash
export CT_API_KEY="your-predicted-gg-api-key"
export TAG_PREFIX="mf1.<commit8>"
export STATE_FILE="state.json"
export LOG_FILE="bot.log"
export DRY="1"   # set DRY=0 for live paper trading
python3 bot.py
```

The sandbox verification entrypoint `main.py` copies `PREDICTED.json` from `MAKEFUN_BOT_DIR` to `MAKEFUN_OUTPUT_DIR` with `0644` permissions.

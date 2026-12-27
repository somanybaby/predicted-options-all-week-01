#!/usr/bin/env python3
"""Steady Harbor Options — predicted.gg dual-venue long-only options trading bot.

Trades US equity options (SPY/QQQ on ALPACA_OPRA) during NYSE regular hours and
Deribit USDC crypto options (BTC/ETH) 24/7 using Python 3 standard library only.

Hard invariants:
- asset_class is hardcoded to "option" for every order.
- Strictly long-premium only: buy-to-open and sell-to-close held long positions only.
- Never sells to open, never places non-option orders, never exercises options.
"""

from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
import http.cookiejar
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------------------
# Environment & static configuration (hardcoded spec thresholds)
# ---------------------------------------------------------------------------

API_BASE = "https://api.predicted.gg"
YAHOO_CHART_URL = "https://query2.finance.yahoo.com/v8/finance/chart/{symbol}?interval=5m&range=5d"
YAHOO_OPTIONS_URL = "https://query2.finance.yahoo.com/v7/finance/options/{symbol}"
YAHOO_CRUMB_URL = "https://query2.finance.yahoo.com/v1/test/getcrumb"
YAHOO_COOKIE_URL = "https://fc.yahoo.com"

DERIBIT_INSTRUMENTS_URL = (
    "https://www.deribit.com/api/v2/public/get_instruments"
    "?currency=USDC&kind=option&expired=false"
)
DERIBIT_TICKER_URL = "https://www.deribit.com/api/v2/public/ticker?instrument_name={name}"
DERIBIT_INDEX_URL = "https://www.deribit.com/api/v2/public/get_index_price?index_name={index_name}"

ASSET_CLASS = "option"
NY_TZ = ZoneInfo("America/New_York")

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

CT_API_KEY = os.environ.get("CT_API_KEY", "").strip()
TAG_PREFIX = os.environ.get("TAG_PREFIX", "").strip()
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
LOG_FILE = os.environ.get("LOG_FILE", "bot.log")
DRY = os.environ.get("DRY", "") == "1"

# Loop & timing
POLL_INTERVAL_SECONDS = 30.0
QUOTE_MAX_AGE_SECONDS = 30.0
LIMIT_CLOSE_TIMEOUT_SECONDS = 600.0  # 10 min limit-to-market escalation
FILL_POLL_TIMEOUT_SECONDS = 5.0
FILL_POLL_STEP_SECONDS = 0.5
US_INSTRUMENT_REFRESH_SECONDS = 1800.0
DERIBIT_INSTRUMENT_REFRESH_SECONDS = 900.0
YAHOO_CRUMB_REFRESH_SECONDS = 1800.0
DERIBIT_ENTRY_COOLDOWN_SECONDS = 3600.0  # max 1 new Deribit entry per hour

# Universal spread & exposure caps
MAX_SPREAD_RATIO = Decimal("0.08")
MAX_CONCURRENT_POSITIONS = 4
MAX_TOTAL_PREMIUM_EQUITY_PCT = Decimal("0.02")
MAX_DAILY_NEW_PREMIUM_EQUITY_PCT = Decimal("0.008")
MAX_SINGLE_ORDER_EQUITY_PCT = Decimal("0.25")
MAX_SINGLE_ORDER_USD = Decimal("650")

# Governor thresholds (per NYSE session segment, starting 09:30 NY)
PROFIT_LOCK_PCT = Decimal("0.008")     # +0.8% -> lock, no new entries
LOSS_BRAKE_PCT = Decimal("-0.004")     # -0.4% -> brake, no new entries
KILL_SWITCH_PCT = Decimal("-0.015")    # -1.5% -> flatten all + stop session

# Contest session calendar & deadlines
NYSE_HOLIDAYS = {date(2027, 1, 1)}
CONTEST_SESSION_DATES = (
    date(2026, 12, 28),
    date(2026, 12, 29),
    date(2026, 12, 30),
    date(2026, 12, 31),
    date(2027, 1, 4),
)
FIRST_NYSE_SESSION_DATE = date(2026, 12, 28)
NYSE_OPEN_TIME = dtime(9, 30)
NYSE_CLOSE_TIME = dtime(16, 0)
DAY1_GUARANTEE_TIME = dtime(10, 0)     # 30 minutes after 09:30 NY open
US_SESSION_END_EXIT_TIME = dtime(15, 45)
US_SESSION_END_MARKET_TIME = dtime(15, 55)
US_LAST_NEW_ENTRY_TIME = dtime(15, 50)

US_CUTOFF_NY = datetime(2027, 1, 4, 15, 30, tzinfo=NY_TZ)
US_CUTOFF_NO_NEW_NY = datetime(2027, 1, 4, 15, 10, tzinfo=NY_TZ)
US_CUTOFF_START_CLOSE_NY = datetime(2027, 1, 4, 15, 18, tzinfo=NY_TZ)
US_CUTOFF_FORCE_MKT_NY = datetime(2027, 1, 4, 15, 27, tzinfo=NY_TZ)

DERIBIT_CUTOFF_UTC = datetime(2027, 1, 4, 21, 0, tzinfo=timezone.utc)
DERIBIT_CUTOFF_NO_NEW_UTC = datetime(2027, 1, 4, 20, 30, tzinfo=timezone.utc)
DERIBIT_CUTOFF_START_CLOSE_UTC = datetime(2027, 1, 4, 20, 45, tzinfo=timezone.utc)
DERIBIT_CUTOFF_FORCE_MKT_UTC = datetime(2027, 1, 4, 20, 56, tzinfo=timezone.utc)

# US equity options spec
US_UNDERLYINGS = ("SPY", "QQQ")
US_EXP_MIN = date(2027, 1, 15)
US_EXP_MAX = date(2027, 2, 19)
US_CONTRACT_QTY = Decimal("1")
US_CONTRACT_MULTIPLIER = Decimal("100")
US_MAX_ASK_PRICE = Decimal("6.00")
US_MIN_BID_PRICE = Decimal("0.05")
US_TAKE_PROFIT_PCT = Decimal("0.35")
US_STOP_LOSS_PCT = Decimal("-0.40")
US_RSI_CALL_MAX = 75.0
US_RSI_PUT_MIN = 25.0
US_MAX_SESSIONS_HELD = 2

# Deribit crypto options spec
DERIBIT_COINS = {
    "BTC": {"prefix": "BTC_USDC-", "index": "btc_usdc", "qty": Decimal("0.01")},
    "ETH": {"prefix": "ETH_USDC-", "index": "eth_usdc", "qty": Decimal("0.1")},
}
DERIBIT_EXP_MIN = date(2027, 1, 8)
DERIBIT_EXP_MAX = date(2027, 2, 26)
DERIBIT_MAX_COST_USD = Decimal("60")
DERIBIT_TAKE_PROFIT_PCT = Decimal("0.40")
DERIBIT_STOP_LOSS_PCT = Decimal("-0.45")
DERIBIT_FORCE_CLOSE_BEFORE_EXP_SEC = 48 * 3600.0
DERIBIT_MIN_OPEN_TTE_SEC = 54 * 3600.0
DERIBIT_MOMENTUM_15M_MIN = 0.0025
DERIBIT_MOMENTUM_30M_MIN = 0.0035
DERIBIT_5M_SERIES_MAX_BARS = 72

# Symbol parsing patterns
OCC_RE = re.compile(r"^([A-Z]{1,6})(\d{2})(\d{2})(\d{2})([CP])(\d{8})$")
DERIBIT_RE = re.compile(
    r"^(BTC|ETH)_USDC-(\d{1,2})([A-Z]{3})(\d{2})-(\d+(?:\.\d+)?)-([CP])$"
)
MONTH_MAP = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}


# ---------------------------------------------------------------------------
# Logging & Decimal utilities
# ---------------------------------------------------------------------------

def utc_now():
    return datetime.now(timezone.utc)


def ny_now(now_utc=None):
    return (now_utc or utc_now()).astimezone(NY_TZ)


def log(message):
    stamp = utc_now().strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    line = f"{stamp} {message}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        log_dir = os.path.dirname(os.path.abspath(LOG_FILE))
        if log_dir:
            os.makedirs(log_dir, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def to_dec(val):
    if val is None or val == "":
        return None
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return None


def dec_str(val):
    d = to_dec(val)
    if d is None:
        return "0"
    rendered = format(d, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    if rendered in ("", "-0"):
        return "0"
    return rendered


def quantize_tick(price, tick):
    p = to_dec(price)
    t = to_dec(tick)
    if p is None or p <= 0:
        return None
    if t is None or t <= 0:
        return p
    steps = (p / t).to_integral_value(rounding=ROUND_DOWN)
    out = steps * t
    return out if out > 0 else t


# ---------------------------------------------------------------------------
# Option symbol & calendar helpers
# ---------------------------------------------------------------------------

def build_occ_symbol(underlying, exp_date, right, strike):
    strike_dec = to_dec(strike)
    if strike_dec is None or strike_dec <= 0:
        return None
    strike_milli = int((strike_dec * Decimal("1000")).to_integral_value(rounding=ROUND_HALF_UP))
    return f"{underlying.upper()}{exp_date.strftime('%y%m%d')}{right.upper()}{strike_milli:08d}"


def parse_option_symbol(symbol):
    """Parse an option symbol into structured metadata or return None if invalid."""
    if not isinstance(symbol, str) or not symbol:
        return None

    m_occ = OCC_RE.match(symbol)
    if m_occ:
        und, yy, mm, dd, right, strike_raw = m_occ.groups()
        try:
            exp_date = date(2000 + int(yy), int(mm), int(dd))
        except ValueError:
            return None
        exp_dt = datetime(exp_date.year, exp_date.month, exp_date.day, 16, 0, tzinfo=NY_TZ).astimezone(timezone.utc)
        return {
            "venue": "ALPACA_OPRA",
            "symbol": symbol,
            "underlying": und,
            "exp_date": exp_date,
            "exp_ts": exp_dt.timestamp(),
            "right": right,
            "strike": Decimal(strike_raw) / Decimal("1000"),
            "multiplier": US_CONTRACT_MULTIPLIER,
        }

    m_der = DERIBIT_RE.match(symbol)
    if m_der:
        coin, day_s, mon_s, yy_s, strike_s, right = m_der.groups()
        mon = MONTH_MAP.get(mon_s)
        if not mon:
            return None
        try:
            exp_date = date(2000 + int(yy_s), mon, int(day_s))
        except ValueError:
            return None
        exp_dt = datetime(exp_date.year, exp_date.month, exp_date.day, 8, 0, tzinfo=timezone.utc)
        return {
            "venue": "DERIBIT",
            "symbol": symbol,
            "underlying": coin,
            "exp_date": exp_date,
            "exp_ts": exp_dt.timestamp(),
            "right": right,
            "strike": to_dec(strike_s) or Decimal("0"),
            "multiplier": Decimal("1"),
        }

    return None


def is_allowed_open_symbol(symbol):
    """Strict symbol and expiration window gate for opening trades."""
    meta = parse_option_symbol(symbol)
    if not meta:
        return False
    if meta["venue"] == "ALPACA_OPRA":
        return (
            meta["underlying"] in US_UNDERLYINGS
            and US_EXP_MIN <= meta["exp_date"] <= US_EXP_MAX
        )
    if meta["venue"] == "DERIBIT":
        return (
            meta["underlying"] in DERIBIT_COINS
            and DERIBIT_EXP_MIN <= meta["exp_date"] <= DERIBIT_EXP_MAX
        )
    return False


def is_nyse_trading_day(d):
    return d.weekday() < 5 and d not in NYSE_HOLIDAYS


def is_nyse_regular_hours(now_utc=None):
    ny = ny_now(now_utc)
    if not is_nyse_trading_day(ny.date()):
        return False
    t = ny.time()
    return NYSE_OPEN_TIME <= t < NYSE_CLOSE_TIME


def nyse_sessions_elapsed(entry_date_str, current_date):
    """Count how many NYSE trading sessions have been occupied from entry_date through current_date inclusive."""
    if not entry_date_str:
        return 1
    try:
        start_d = date.fromisoformat(entry_date_str)
    except ValueError:
        return 1
    if current_date < start_d:
        return 1
    count = 0
    cursor = start_d
    while cursor <= current_date:
        if is_nyse_trading_day(cursor):
            count += 1
        cursor += timedelta(days=1)
    return max(1, count)


def compute_governor_segment(now_utc=None):
    """Return active NYSE session-day key anchored at 09:30 America/New_York.

    Contest segments: 2026-12-28, 2026-12-29, 2026-12-30, 2026-12-31, 2027-01-04.
    Times before 2026-12-28 09:30 NY belong to pre-session 'pre-2026-12-28'.
    """
    ny = ny_now(now_utc)
    first_open = datetime.combine(FIRST_NYSE_SESSION_DATE, NYSE_OPEN_TIME, tzinfo=NY_TZ)
    if ny < first_open:
        return "pre-2026-12-28"

    # Check explicit contest sessions first
    active = None
    for sday in CONTEST_SESSION_DATES:
        boundary = datetime.combine(sday, NYSE_OPEN_TIME, tzinfo=NY_TZ)
        if ny >= boundary:
            active = sday
    if active is not None and ny.date() <= CONTEST_SESSION_DATES[-1]:
        return active.isoformat()

    # Fallback generic NYSE trading day calculation after contest end
    d = ny.date()
    if ny.time() < NYSE_OPEN_TIME:
        d -= timedelta(days=1)
    while not is_nyse_trading_day(d):
        d -= timedelta(days=1)
    return d.isoformat()


def check_spread_and_freshness(bid, ask, quote_ts, fetched_at, now_ts):
    """Validate quote freshness (<=30s) and spread ((ask-bid)/mid <= 8%)."""
    b = to_dec(bid)
    a = to_dec(ask)
    if b is None or a is None or b <= 0 or a <= 0 or a < b:
        return False, None, "invalid_bid_ask"

    if fetched_at is None or (now_ts - fetched_at) > QUOTE_MAX_AGE_SECONDS:
        return False, None, "stale_fetch"

    if quote_ts is None:
        return False, None, "missing_quote_ts"
    age = now_ts - float(quote_ts)
    if age > QUOTE_MAX_AGE_SECONDS:
        return False, None, f"stale_quote({age:.1f}s)"

    mid = (a + b) / Decimal("2")
    if mid <= 0:
        return False, None, "zero_mid"
    spread_ratio = (a - b) / mid
    if spread_ratio > MAX_SPREAD_RATIO:
        return False, spread_ratio, f"wide_spread({spread_ratio:.4f})"
    return True, spread_ratio, "ok"


# ---------------------------------------------------------------------------
# Technical indicators (stdlib only)
# ---------------------------------------------------------------------------

def calc_ema(values, period):
    if not values or period <= 0:
        return []
    alpha = 2.0 / (period + 1.0)
    ema = float(values[0])
    out = [ema]
    for v in values[1:]:
        ema = float(v) * alpha + ema * (1.0 - alpha)
        out.append(ema)
    return out


def calc_rsi(values, period=14):
    if len(values) <= period:
        return 50.0
    gains = []
    losses = []
    for i in range(1, len(values)):
        delta = float(values[i]) - float(values[i - 1])
        gains.append(delta if delta > 0.0 else 0.0)
        losses.append(-delta if delta < 0.0 else 0.0)
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0.0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def evaluate_us_signal(closes):
    """SPY/QQQ 5m EMA9/EMA21 crossover with RSI14 filter."""
    if len(closes) < 22:
        return None
    ema9 = calc_ema(closes, 9)
    ema21 = calc_ema(closes, 21)
    if len(ema9) < 2 or len(ema21) < 2:
        return None
    rsi = calc_rsi(closes, 14)
    if ema9[-2] <= ema21[-2] and ema9[-1] > ema21[-1] and rsi < US_RSI_CALL_MAX:
        return "C"
    if ema9[-2] >= ema21[-2] and ema9[-1] < ema21[-1] and rsi > US_RSI_PUT_MIN:
        return "P"
    return None


def evaluate_crypto_momentum(bars):
    """Self-maintained 5m spot momentum signal for BTC/ETH."""
    if len(bars) < 7:
        return None
    closes = [float(px) for _, px in bars]
    if closes[-4] <= 0 or closes[-7] <= 0:
        return None
    ret_15m = (closes[-1] - closes[-4]) / closes[-4]
    ret_30m = (closes[-1] - closes[-7]) / closes[-7]
    ema3 = calc_ema(closes, 3)
    ema6 = calc_ema(closes, 6)
    if ret_15m >= DERIBIT_MOMENTUM_15M_MIN and ret_30m >= DERIBIT_MOMENTUM_30M_MIN and ema3[-1] > ema6[-1]:
        return "C"
    if ret_15m <= -DERIBIT_MOMENTUM_15M_MIN and ret_30m <= -DERIBIT_MOMENTUM_30M_MIN and ema3[-1] < ema6[-1]:
        return "P"
    return None


# ---------------------------------------------------------------------------
# Persistent JSON state store
# ---------------------------------------------------------------------------

class StateStore:
    def __init__(self, path):
        self.path = path
        self.data = self._load()
        self._ensure_defaults()

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
                if isinstance(loaded, dict):
                    return loaded
        except FileNotFoundError:
            pass
        except Exception as exc:
            log(f"ERROR state load failed ({self.path}): {exc}")
        return {}

    def _ensure_defaults(self):
        self.data.setdefault("seq", 0)
        self.data.setdefault("segment", None)
        self.data.setdefault("equity_start", None)
        self.data.setdefault("profit_lock", False)
        self.data.setdefault("loss_brake", False)
        self.data.setdefault("kill_switch", False)
        self.data.setdefault("daily_new_premium", "0")
        self.data.setdefault("positions_meta", {})
        self.data.setdefault("us_option_fills", 0)
        self.data.setdefault("us_last_bar_ts", {})
        self.data.setdefault("last_deribit_open_ts", 0.0)
        self.data.setdefault("crypto_5m", {"BTC": [], "ETH": []})

    def save(self):
        try:
            parent = os.path.dirname(os.path.abspath(self.path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp_path = f"{self.path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, indent=2, sort_keys=True)
            os.replace(tmp_path, self.path)
        except Exception as exc:
            log(f"ERROR state save failed ({self.path}): {exc}")

    def next_client_order_id(self):
        if not TAG_PREFIX:
            log("ERROR order refused: TAG_PREFIX is empty")
            return None
        self.data["seq"] = int(self.data.get("seq", 0)) + 1
        self.save()
        return f"{TAG_PREFIX}.{self.data['seq']}"


# ---------------------------------------------------------------------------
# Generic HTTP helper (stdlib urllib)
# ---------------------------------------------------------------------------

def http_json(method, url, headers=None, payload=None, timeout=15, opener=None, retries=2):
    req_headers = {"User-Agent": BROWSER_UA}
    if headers:
        req_headers.update(headers)
    body_bytes = None
    if payload is not None:
        body_bytes = json.dumps(payload).encode("utf-8")
        req_headers["Content-Type"] = "application/json"

    last_err = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=body_bytes, headers=req_headers, method=method)
        try:
            if opener is not None:
                resp_ctx = opener.open(req, timeout=timeout)
            else:
                resp_ctx = urllib.request.urlopen(req, timeout=timeout)
            with resp_ctx as resp:
                text = resp.read().decode("utf-8", errors="replace")
                if not text:
                    return {}
                try:
                    return json.loads(text)
                except json.JSONDecodeError:
                    return {"raw": text}
        except urllib.error.HTTPError as err:
            last_err = err
            snippet = ""
            try:
                snippet = err.read().decode("utf-8", errors="replace").replace("\r", " ").replace("\n", " ").strip()[:240]
            except Exception:
                pass
            if err.code in (429, 503) and attempt < retries:
                retry_hdr = err.headers.get("Retry-After") if err.headers else None
                try:
                    delay = min(float(retry_hdr), 15.0) if retry_hdr else 3.0
                except ValueError:
                    delay = 3.0
                log(f"ERROR HTTP {err.code} {method} {url} retry_in={delay}s body={snippet}")
                time.sleep(delay)
                continue
            if 400 <= err.code < 500:
                raise urllib.error.HTTPError(
                    url, err.code, f"{err.reason} | {snippet}", err.headers, None
                )
            if attempt < retries:
                time.sleep(1.0 * (2 ** attempt))
                continue
            raise
        except Exception as err:
            last_err = err
            if attempt < retries:
                time.sleep(1.0 * (2 ** attempt))
                continue
            raise
    if last_err is not None:
        raise last_err
    raise RuntimeError(f"HTTP request failed: {method} {url}")


# ---------------------------------------------------------------------------
# Predicted.gg API client (with iron-law long-only option guard)
# ---------------------------------------------------------------------------

class PredictedClient:
    def __init__(self, api_key, state_store, dry=False):
        self.api_key = api_key
        self.state = state_store
        self.dry = dry

    def _headers(self):
        hdrs = {"User-Agent": BROWSER_UA}
        if self.api_key:
            hdrs["Authorization"] = f"Bearer {self.api_key}"
        return hdrs

    def _extract_list(self, payload, key):
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            for field in ("items", key, "data"):
                if isinstance(payload.get(field), list):
                    return payload[field]
        return []

    def get_account(self):
        return http_json("GET", f"{API_BASE}/v1/account", headers=self._headers())

    def get_equity(self):
        account = self.get_account()
        if not isinstance(account, dict):
            return None
        eq = to_dec(account.get("equity"))
        if eq is not None:
            return eq
        for dom in account.get("domains") or []:
            if isinstance(dom, dict) and dom.get("domain") in ("option", "options", "equity_options"):
                dom_eq = to_dec(dom.get("domain_equity"))
                if dom_eq is not None:
                    return dom_eq
        return to_dec(account.get("cash"))

    def get_option_positions(self):
        """Fetch live positions from GET /v1/positions and filter to option contracts."""
        data = http_json("GET", f"{API_BASE}/v1/positions", headers=self._headers())
        raw_items = self._extract_list(data, "positions")
        positions = {}
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            sym = item.get("symbol") or item.get("ticker") or ""
            ac = item.get("asset_class")
            parsed = parse_option_symbol(sym)
            if ac is not None and ac != ASSET_CLASS:
                continue
            if ac is None and parsed is None:
                continue
            qty = None
            for k in ("qty", "quantity", "size"):
                if item.get(k) is not None:
                    qty = to_dec(item.get(k))
                    if qty is not None:
                        break
            if qty is None or qty == 0:
                continue
            avg_cost = None
            for k in ("avg_cost", "avg_entry_price", "average_entry_price", "avg_price", "entry_price"):
                if item.get(k) is not None:
                    val = to_dec(item.get(k))
                    if val is not None and val > 0:
                        avg_cost = val
                        break
            positions[sym] = {
                "symbol": sym,
                "qty": qty,
                "avg_cost": avg_cost,
                "mark_price": to_dec(item.get("mark_price")),
                "parsed": parsed,
                "raw": item,
            }
        return positions

    def get_orders(self, status="open"):
        data = http_json("GET", f"{API_BASE}/v1/orders?status={urllib.parse.quote(status)}", headers=self._headers())
        return self._extract_list(data, "orders")

    def get_order(self, order_id):
        data = http_json("GET", f"{API_BASE}/v1/orders/{urllib.parse.quote(str(order_id))}", headers=self._headers())
        if isinstance(data, dict) and isinstance(data.get("order"), dict):
            return data["order"]
        return data if isinstance(data, dict) else {}

    def cancel_order(self, order_id, symbol=""):
        if not order_id:
            return False
        if self.dry:
            log(f"DRY cancel order_id={order_id} symbol={symbol}")
            return True
        if not self.api_key:
            log(f"ERROR cancel skipped (no CT_API_KEY) order_id={order_id} symbol={symbol}")
            return False
        try:
            http_json("DELETE", f"{API_BASE}/v1/orders/{urllib.parse.quote(str(order_id))}", headers=self._headers())
            log(f"ORDER cancelled order_id={order_id} symbol={symbol}")
            return True
        except Exception as exc:
            log(f"ERROR cancel failed order_id={order_id} symbol={symbol}: {exc}")
            return False

    def list_us_option_instruments(self, underlying):
        """Paginate GET /v1/instruments?underlying=<und>&asset_class=option&limit=100."""
        active_map = {}
        cursor = None
        seen_cursors = set()
        pages = 0
        while pages < 100:
            pages += 1
            qs = urllib.parse.urlencode({
                "underlying": underlying,
                "asset_class": ASSET_CLASS,
                "limit": 100,
            })
            if cursor:
                qs += "&" + urllib.parse.urlencode({"cursor": cursor})
            data = http_json("GET", f"{API_BASE}/v1/instruments?{qs}", headers=self._headers())
            items = self._extract_list(data, "instruments")
            for item in items:
                if not isinstance(item, dict):
                    continue
                sym = item.get("symbol") or ""
                status = str(item.get("status", "active")).lower()
                if status != "active" or item.get("tradable") is False:
                    continue
                parsed = parse_option_symbol(sym)
                if not parsed or parsed["venue"] != "ALPACA_OPRA":
                    continue
                if parsed["underlying"] != underlying:
                    continue
                # Extract explicit expiration date if provided, else use OCC date
                exp_date = parsed["exp_date"]
                for exp_field in ("expiration_date", "expiration", "expiry", "maturity_date"):
                    raw_exp = item.get(exp_field)
                    if isinstance(raw_exp, str) and len(raw_exp) >= 10:
                        try:
                            exp_date = date.fromisoformat(raw_exp[:10])
                            break
                        except ValueError:
                            pass
                if not (US_EXP_MIN <= exp_date <= US_EXP_MAX):
                    continue
                active_map[sym] = {
                    "symbol": sym,
                    "underlying": underlying,
                    "exp_date": exp_date,
                    "right": parsed["right"],
                    "strike": parsed["strike"],
                    "price_increment": to_dec(item.get("price_increment")) or Decimal("0.01"),
                    "min_qty": to_dec(item.get("min_qty")) or Decimal("1"),
                    "qty_increment": to_dec(item.get("qty_increment")) or Decimal("1"),
                }

            next_cursor = None
            has_more = False
            if isinstance(data, dict):
                next_cursor = data.get("next_cursor")
                has_more = bool(data.get("has_more"))
            if not next_cursor or next_cursor in seen_cursors or (not has_more and len(items) < 100):
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        return active_map

    def verify_instrument_active(self, symbol):
        """Verify GET /v1/instruments/<symbol> exists and is active on predicted.gg."""
        if not self.api_key:
            return None
        try:
            url = f"{API_BASE}/v1/instruments/{urllib.parse.quote(symbol, safe='')}"
            data = http_json("GET", url, headers=self._headers(), retries=1)
        except urllib.error.HTTPError as err:
            if err.code == 404:
                return None
            log(f"ERROR instrument check failed {symbol}: {err}")
            return None
        except Exception as exc:
            log(f"ERROR instrument check failed {symbol}: {exc}")
            return None

        inst = data.get("instrument") if isinstance(data, dict) and isinstance(data.get("instrument"), dict) else data
        if not isinstance(inst, dict) or not inst:
            return None
        status = str(inst.get("status", "active")).lower()
        if status != "active" or inst.get("tradable") is False:
            return None
        ac = inst.get("asset_class")
        if ac is not None and ac != ASSET_CLASS:
            return None
        return inst

    def submit_option_order(
        self,
        symbol,
        side,
        position_effect,
        qty,
        order_type="market",
        limit_price=None,
        time_in_force="gtc",
        held_long_qty=None,
    ):
        """Iron-law guarded order submission.

        ONLY allows:
        - side="buy", position_effect="open" on allowed option symbols
        - side="sell", position_effect="close" on already-held long option positions (qty <= held_long_qty)
        ALWAYS hardcodes asset_class="option".
        """
        if side == "buy" and position_effect == "open":
            if not is_allowed_open_symbol(symbol):
                log(f"ERROR HARD_GUARD refused buy-open for disallowed symbol={symbol}")
                return None
        elif side == "sell" and position_effect == "close":
            if parse_option_symbol(symbol) is None:
                log(f"ERROR HARD_GUARD refused sell-close for non-option symbol={symbol}")
                return None
            held = to_dec(held_long_qty)
            if held is None or held <= 0:
                log(f"ERROR HARD_GUARD refused sell-close without positive long position symbol={symbol} held={held_long_qty}")
                return None
        else:
            log(
                f"ERROR HARD_GUARD refused forbidden side/effect combination: "
                f"symbol={symbol} side={side} position_effect={position_effect}"
            )
            return None

        q = to_dec(qty)
        if q is None or q <= 0:
            log(f"ERROR order refused invalid qty={qty} symbol={symbol}")
            return None
        if side == "sell" and position_effect == "close":
            held = to_dec(held_long_qty)
            if q > held:
                q = held

        if not TAG_PREFIX:
            log(f"ERROR order refused: TAG_PREFIX is empty (symbol={symbol} side={side})")
            return None

        coid = self.state.next_client_order_id()
        if not coid:
            return None

        payload = {
            "client_order_id": coid,
            "symbol": symbol,
            "asset_class": ASSET_CLASS,  # HARDCODED "option"
            "side": side,
            "type": order_type,
            "time_in_force": time_in_force,
            "qty": dec_str(q),
            "position_effect": position_effect,
        }
        if order_type == "limit":
            lp = to_dec(limit_price)
            if lp is None or lp <= 0:
                log(f"ERROR order refused invalid limit_price={limit_price} symbol={symbol}")
                return None
            payload["limit_price"] = dec_str(lp)

        if self.dry:
            log(f"DRY order {coid} {symbol} {side} {dec_str(q)} payload={json.dumps(payload)}")
            return {
                "order": {
                    "id": f"dry-{coid}",
                    "client_order_id": coid,
                    "status": "filled",
                    "filled_qty": dec_str(q),
                    "avg_fill_price": payload.get("limit_price", "0"),
                    **payload,
                }
            }

        if not self.api_key:
            log(f"ERROR order skipped (no CT_API_KEY): {coid} {symbol} {side} {dec_str(q)}")
            return None

        try:
            resp = http_json("POST", f"{API_BASE}/v1/orders", headers=self._headers(), payload=payload, retries=1)
            log(f"ORDER sent {coid} {symbol} {side} {dec_str(q)} type={order_type} effect={position_effect}")
            return resp
        except Exception as exc:
            log(f"ERROR order failed {coid} {symbol} {side} {dec_str(q)}: {exc}")
            return None

    def wait_for_fill(self, resp, expected_coid, symbol, side, fallback_price):
        """Poll briefly for market order confirmation and emit ORDER filled log."""
        if not isinstance(resp, dict):
            return False, Decimal("0"), fallback_price, "unknown", None
        order_obj = resp.get("order") if isinstance(resp.get("order"), dict) else resp
        order_id = order_obj.get("id")
        coid = order_obj.get("client_order_id") or expected_coid

        if self.dry:
            fqty = to_dec(order_obj.get("filled_qty")) or Decimal("0")
            fpx = to_dec(order_obj.get("avg_fill_price"))
            if fpx is None or fpx <= 0:
                fpx = fallback_price
            return True, fqty, fpx, "filled", order_id

        if not order_id:
            return False, Decimal("0"), fallback_price, "no_order_id", None

        deadline = time.time() + FILL_POLL_TIMEOUT_SECONDS
        status = str(order_obj.get("status", "accepted")).lower()
        filled_qty = to_dec(order_obj.get("filled_qty")) or Decimal("0")
        avg_px = to_dec(order_obj.get("avg_fill_price"))

        while time.time() < deadline and status not in ("filled", "cancelled", "rejected", "expired"):
            time.sleep(FILL_POLL_STEP_SECONDS)
            try:
                latest = self.get_order(order_id)
            except Exception as exc:
                log(f"ERROR order poll failed id={order_id}: {exc}")
                continue
            status = str(latest.get("status", status)).lower()
            fq = to_dec(latest.get("filled_qty"))
            if fq is not None:
                filled_qty = fq
            px = to_dec(latest.get("avg_fill_price"))
            if px is not None and px > 0:
                avg_px = px

        if filled_qty > 0:
            eff_px = avg_px if (avg_px is not None and avg_px > 0) else fallback_price
            log(
                f"ORDER filled {coid} {symbol} {side} {dec_str(filled_qty)} "
                f"avg_price={dec_str(eff_px)} status={status}"
            )
            return True, filled_qty, eff_px, status, order_id
        return False, Decimal("0"), fallback_price, status, order_id


# ---------------------------------------------------------------------------
# Yahoo Finance Feed (cookie/crumb + 5m chart + option chains)
# ---------------------------------------------------------------------------

class YahooFeed:
    def __init__(self):
        self.cookie_jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookie_jar))
        self.crumb = None
        self.crumb_fetched_at = 0.0
        self.exp_dates_cache = {}  # underlying -> (fetched_at, [unix_ts...])

    def _refresh_crumb(self):
        self.cookie_jar.clear()
        try:
            req = urllib.request.Request(YAHOO_COOKIE_URL, headers={"User-Agent": BROWSER_UA})
            try:
                with self.opener.open(req, timeout=10):
                    pass
            except urllib.error.HTTPError:
                # fc.yahoo.com intentionally responds 404 while setting session cookies
                pass
            req_crumb = urllib.request.Request(YAHOO_CRUMB_URL, headers={"User-Agent": BROWSER_UA})
            with self.opener.open(req_crumb, timeout=10) as resp:
                crumb = resp.read().decode("utf-8", errors="replace").strip()
            if crumb:
                self.crumb = crumb
                self.crumb_fetched_at = time.time()
                return crumb
        except Exception as exc:
            log(f"ERROR yahoo crumb refresh failed: {exc}")
        return None

    def _ensure_crumb(self, force=False):
        if force or not self.crumb or (time.time() - self.crumb_fetched_at) > YAHOO_CRUMB_REFRESH_SECONDS:
            return self._refresh_crumb()
        return self.crumb

    def fetch_5m_chart(self, underlying):
        """Return (spot_dec, day_open_dec, closed_5m_bars[(ts, close)], quote_ts)."""
        url = YAHOO_CHART_URL.format(symbol=urllib.parse.quote(underlying))
        data = http_json("GET", url, opener=self.opener, retries=1)
        results = (data.get("chart") or {}).get("result") or []
        if not results:
            raise ValueError(f"Empty Yahoo chart result for {underlying}")
        res = results[0]
        meta = res.get("meta") or {}
        spot = to_dec(meta.get("regularMarketPrice"))
        day_open = to_dec(meta.get("regularMarketOpen"))
        quote_ts = meta.get("regularMarketTime")

        timestamps = res.get("timestamp") or []
        quotes = ((res.get("indicators") or {}).get("quote") or [{}])[0]
        closes = quotes.get("close") or []
        opens = quotes.get("open") or []

        now_ts = time.time()
        today_ny = ny_now().date()
        bars = []
        for idx, ts in enumerate(timestamps):
            if ts is None or idx >= len(closes):
                continue
            c = closes[idx]
            if c is None:
                continue
            ts_int = int(ts)
            bar_dt_ny = datetime.fromtimestamp(ts_int, tz=timezone.utc).astimezone(NY_TZ)
            if day_open is None and bar_dt_ny.date() == today_ny:
                o_val = opens[idx] if idx < len(opens) and opens[idx] is not None else c
                day_open = to_dec(o_val)
            # Keep only closed 5-minute bars (at least 300s elapsed since bar open)
            if ts_int + 300 <= now_ts:
                bars.append((ts_int, float(c)))
        return spot, day_open, bars, quote_ts

    def _fetch_options_raw(self, underlying, exp_unix=None):
        crumb = self._ensure_crumb()
        for attempt in range(2):
            params = {}
            if exp_unix is not None:
                params["date"] = int(exp_unix)
            if crumb:
                params["crumb"] = crumb
            url = YAHOO_OPTIONS_URL.format(symbol=urllib.parse.quote(underlying))
            if params:
                url += "?" + urllib.parse.urlencode(params)
            try:
                return http_json("GET", url, opener=self.opener, retries=0)
            except urllib.error.HTTPError as err:
                if err.code in (401, 403) and attempt == 0:
                    crumb = self._ensure_crumb(force=True)
                    continue
                raise
        raise RuntimeError(f"Yahoo options fetch failed for {underlying}")

    def get_window_expirations(self, underlying):
        """Return list of (exp_date, unix_ts) within US_EXP_MIN..US_EXP_MAX."""
        cached = self.exp_dates_cache.get(underlying)
        now_ts = time.time()
        if cached and (now_ts - cached[0]) < 600.0:
            return cached[1]
        data = self._fetch_options_raw(underlying)
        results = (data.get("optionChain") or {}).get("result") or []
        if not results:
            return []
        exps = []
        for ts in results[0].get("expirationDates") or []:
            try:
                ts_int = int(ts)
                d = datetime.fromtimestamp(ts_int, tz=timezone.utc).date()
                if US_EXP_MIN <= d <= US_EXP_MAX:
                    exps.append((d, ts_int))
            except Exception:
                continue
        exps.sort(key=lambda item: item[0])
        self.exp_dates_cache[underlying] = (now_ts, exps)
        return exps

    def fetch_chain_for_expiration(self, underlying, exp_date, exp_unix):
        """Fetch option chain for one expiration and map contracts to OCC symbols."""
        data = self._fetch_options_raw(underlying, exp_unix=exp_unix)
        fetched_at = time.time()
        results = (data.get("optionChain") or {}).get("result") or []
        if not results:
            return None
        res = results[0]
        quote = res.get("quote") or {}
        spot = to_dec(quote.get("regularMarketPrice"))
        day_open = to_dec(quote.get("regularMarketOpen"))
        quote_ts = quote.get("regularMarketTime")
        opt_blocks = res.get("options") or []
        if not opt_blocks:
            return None
        block = opt_blocks[0]

        contracts = {}
        for right, list_key in (("C", "calls"), ("P", "puts")):
            for row in block.get(list_key) or []:
                strike = to_dec(row.get("strike"))
                if strike is None or strike <= 0:
                    continue
                occ = build_occ_symbol(underlying, exp_date, right, strike)
                if not occ:
                    continue
                contracts[occ] = {
                    "symbol": occ,
                    "underlying": underlying,
                    "exp_date": exp_date,
                    "right": right,
                    "strike": strike,
                    "bid": to_dec(row.get("bid")),
                    "ask": to_dec(row.get("ask")),
                    "last": to_dec(row.get("lastPrice")),
                    "quote_ts": quote_ts,
                    "fetched_at": fetched_at,
                }
        return {
            "underlying": underlying,
            "exp_date": exp_date,
            "spot": spot,
            "day_open": day_open,
            "quote_ts": quote_ts,
            "fetched_at": fetched_at,
            "contracts": contracts,
        }


# ---------------------------------------------------------------------------
# Deribit Public Market Feed
# ---------------------------------------------------------------------------

class DeribitFeed:
    def __init__(self):
        self.instruments = {}  # coin -> list of dicts
        self.instruments_by_name = {}
        self.last_refresh = 0.0

    def refresh_instruments(self, force=False):
        now_ts = time.time()
        if not force and self.instruments_by_name and (now_ts - self.last_refresh) < DERIBIT_INSTRUMENT_REFRESH_SECONDS:
            return
        data = http_json("GET", DERIBIT_INSTRUMENTS_URL, retries=1)
        rows = data.get("result") if isinstance(data, dict) else []
        if not isinstance(rows, list):
            return
        grouped = {coin: [] for coin in DERIBIT_COINS}
        by_name = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = row.get("instrument_name") or ""
            if not row.get("is_active", False) or row.get("state") != "open":
                continue
            parsed = parse_option_symbol(name)
            if not parsed or parsed["venue"] != "DERIBIT":
                continue
            coin = parsed["underlying"]
            exp_ms = row.get("expiration_timestamp")
            if exp_ms is None:
                continue
            exp_ts = float(exp_ms) / 1000.0
            exp_date = datetime.fromtimestamp(exp_ts, tz=timezone.utc).date()
            if not (DERIBIT_EXP_MIN <= exp_date <= DERIBIT_EXP_MAX):
                continue
            info = {
                "symbol": name,
                "coin": coin,
                "right": parsed["right"],
                "strike": to_dec(row.get("strike")) or parsed["strike"],
                "exp_date": exp_date,
                "exp_ts": exp_ts,
                "tick_size": to_dec(row.get("tick_size")) or Decimal("0.1"),
                "min_trade_amount": to_dec(row.get("min_trade_amount")) or DERIBIT_COINS[coin]["qty"],
            }
            grouped[coin].append(info)
            by_name[name] = info
        self.instruments = grouped
        self.instruments_by_name = by_name
        self.last_refresh = now_ts

    def fetch_index_price(self, coin):
        idx_name = DERIBIT_COINS[coin]["index"]
        url = DERIBIT_INDEX_URL.format(index_name=urllib.parse.quote(idx_name))
        data = http_json("GET", url, retries=1)
        res = data.get("result") if isinstance(data, dict) else {}
        return to_dec((res or {}).get("index_price"))

    def fetch_ticker(self, instrument_name):
        url = DERIBIT_TICKER_URL.format(name=urllib.parse.quote(instrument_name))
        data = http_json("GET", url, retries=1)
        fetched_at = time.time()
        res = data.get("result") if isinstance(data, dict) else {}
        if not isinstance(res, dict) or not res:
            return None
        ts_ms = res.get("timestamp")
        quote_ts = float(ts_ms) / 1000.0 if ts_ms is not None else None
        return {
            "symbol": instrument_name,
            "bid": to_dec(res.get("best_bid_price")),
            "ask": to_dec(res.get("best_ask_price")),
            "mark": to_dec(res.get("mark_price")),
            "underlying_price": to_dec(res.get("underlying_price")),
            "index_price": to_dec(res.get("index_price")),
            "quote_ts": quote_ts,
            "fetched_at": fetched_at,
        }


# ---------------------------------------------------------------------------
# Strategy & Session Governor Engine
# ---------------------------------------------------------------------------

class SteadyHarborOptionsBot:
    def __init__(self):
        self.state = StateStore(STATE_FILE)
        self.api = PredictedClient(CT_API_KEY, self.state, dry=DRY)
        self.yahoo = YahooFeed()
        self.deribit = DeribitFeed()
        self.us_instruments = {}  # underlying -> {occ: spec}
        self.us_instruments_refreshed_at = 0.0
        self.initial_reconcile_done = False

    # -- Instrument caches --------------------------------------------------

    def refresh_us_instruments(self, force=False):
        now_ts = time.time()
        if not CT_API_KEY:
            return
        if not force and self.us_instruments and (now_ts - self.us_instruments_refreshed_at) < US_INSTRUMENT_REFRESH_SECONDS:
            return
        loaded_total = 0
        for und in US_UNDERLYINGS:
            try:
                inst_map = self.api.list_us_option_instruments(und)
                if inst_map:
                    self.us_instruments[und] = inst_map
                    loaded_total += len(inst_map)
                elif und not in self.us_instruments:
                    self.us_instruments[und] = {}
            except Exception as exc:
                log(f"ERROR US instruments refresh failed ({und}): {exc}")
        self.us_instruments_refreshed_at = now_ts
        if loaded_total > 0:
            summary = {u: len(m) for u, m in self.us_instruments.items()}
            log(f"INSTRUMENTS us_options={summary}")

    # -- Crypto 5m series maintenance ---------------------------------------

    def update_crypto_5m_series(self, now_ts):
        """Sample Deribit BTC/ETH index prices into persistent 5-minute buckets."""
        bucket_ts = int(now_ts // 300) * 300
        series_map = self.state.data.setdefault("crypto_5m", {"BTC": [], "ETH": []})
        index_prices = {}
        changed = False

        for coin in DERIBIT_COINS:
            try:
                px = self.deribit.fetch_index_price(coin)
            except Exception as exc:
                log(f"ERROR deribit index fetch failed ({coin}): {exc}")
                px = None
            if px is None or px <= 0:
                continue
            index_prices[coin] = px
            bars = series_map.setdefault(coin, [])
            px_float = float(px)
            if bars and int(bars[-1][0]) == bucket_ts:
                bars[-1][1] = px_float
            else:
                bars.append([bucket_ts, px_float])
                if len(bars) > DERIBIT_5M_SERIES_MAX_BARS:
                    del bars[:-DERIBIT_5M_SERIES_MAX_BARS]
            changed = True

        if changed:
            self.state.save()
        return index_prices

    def get_closed_crypto_5m_bars(self, coin, now_ts):
        current_bucket = int(now_ts // 300) * 300
        raw_bars = self.state.data.get("crypto_5m", {}).get(coin, [])
        return [(int(ts), float(px)) for ts, px in raw_bars if int(ts) < current_bucket]

    # -- Position reconciliation & meta sync --------------------------------

    def reconcile_positions(self):
        """Reconcile against GET /v1/positions; platform state is authoritative."""
        if not CT_API_KEY:
            if DRY:
                # Explicitly attempt/report missing key cleanly without crashing
                try:
                    return self.api.get_option_positions()
                except Exception as exc:
                    log(f"ERROR positions fetch failed: {exc}")
                    return {}
            log("ERROR CT_API_KEY is not set; cannot fetch positions")
            return {}
        try:
            return self.api.get_option_positions()
        except Exception as exc:
            log(f"ERROR positions fetch failed: {exc}")
            return None

    def startup_reconcile(self, positions):
        """Sync historical US option fills and cancel orphan open option orders."""
        if self.initial_reconcile_done:
            return
        self.initial_reconcile_done = True
        if not CT_API_KEY:
            return
        try:
            all_orders = self.api.get_orders(status="all")
            us_filled = 0
            for order in all_orders:
                if not isinstance(order, dict):
                    continue
                sym = order.get("symbol") or ""
                parsed = parse_option_symbol(sym)
                if not parsed or parsed["venue"] != "ALPACA_OPRA":
                    continue
                fq = to_dec(order.get("filled_qty")) or Decimal("0")
                if fq > 0:
                    us_filled += 1
            if us_filled > int(self.state.data.get("us_option_fills", 0)):
                self.state.data["us_option_fills"] = us_filled
                self.state.save()
        except Exception as exc:
            log(f"ERROR startup orders scan failed: {exc}")

        try:
            open_orders = self.api.get_orders(status="open")
            for order in open_orders:
                if not isinstance(order, dict):
                    continue
                sym = order.get("symbol") or ""
                if parse_option_symbol(sym) is None:
                    continue
                if order.get("side") == "sell" and sym not in positions:
                    self.api.cancel_order(order.get("id"), symbol=sym)
        except Exception as exc:
            log(f"ERROR startup open-order cleanup failed: {exc}")

    def sync_positions_meta(self, positions, now_utc):
        """Keep STATE['positions_meta'] aligned with live platform positions."""
        meta_map = self.state.data.setdefault("positions_meta", {})
        ny_today = ny_now(now_utc).date().isoformat()
        changed = False

        # Detect closed positions & log fill if a pending close completed
        for sym in list(meta_map.keys()):
            if sym not in positions:
                old_meta = meta_map.pop(sym)
                pending = old_meta.get("pending_close")
                if pending and pending.get("order_id") and CT_API_KEY and not DRY:
                    try:
                        ord_info = self.api.get_order(pending["order_id"])
                        fq = to_dec(ord_info.get("filled_qty")) or Decimal("0")
                        apx = to_dec(ord_info.get("avg_fill_price")) or to_dec(pending.get("limit_price")) or Decimal("0")
                        coid = ord_info.get("client_order_id") or pending.get("coid") or "unknown"
                        if fq > 0:
                            log(f"ORDER filled {coid} {sym} sell {dec_str(fq)} avg_price={dec_str(apx)} reason={pending.get('reason')}")
                    except Exception as exc:
                        log(f"ERROR check filled close order failed ({sym}): {exc}")
                parsed = parse_option_symbol(sym)
                if parsed and parsed["venue"] == "ALPACA_OPRA":
                    self.state.data["us_option_fills"] = int(self.state.data.get("us_option_fills", 0)) + 1
                changed = True

        # Register newly discovered or existing positions
        for sym, info in positions.items():
            parsed = info.get("parsed") or parse_option_symbol(sym)
            if parsed and parsed["venue"] == "ALPACA_OPRA" and int(self.state.data.get("us_option_fills", 0)) == 0:
                self.state.data["us_option_fills"] = 1
                changed = True
            if sym not in meta_map:
                entry_px = info.get("avg_cost") or info.get("mark_price") or Decimal("0")
                meta_map[sym] = {
                    "venue": parsed["venue"] if parsed else "UNKNOWN",
                    "entry_price": dec_str(entry_px),
                    "entry_time": time.time(),
                    "entry_session_date": ny_today,
                    "pending_close": None,
                }
                changed = True
            else:
                if info.get("avg_cost") is not None and meta_map[sym].get("entry_price") != dec_str(info["avg_cost"]):
                    meta_map[sym]["entry_price"] = dec_str(info["avg_cost"])
                    changed = True

        if changed:
            self.state.save()

    # -- Governor & risk exposure -------------------------------------------

    def update_governor(self, now_utc, positions):
        seg = compute_governor_segment(now_utc)
        equity = None
        try:
            equity = self.api.get_equity()
        except Exception as exc:
            log(f"ERROR account fetch failed: {exc}")

        if self.state.data.get("segment") != seg:
            self.state.data["segment"] = seg
            self.state.data["profit_lock"] = False
            self.state.data["loss_brake"] = False
            self.state.data["kill_switch"] = False
            self.state.data["daily_new_premium"] = "0"
            self.state.data["equity_start"] = dec_str(equity) if (equity is not None and equity > 0) else None
            self.state.save()
            log(f"SEGMENT rollover segment={seg} equity_start={self.state.data.get('equity_start')}")

        equity_start = to_dec(self.state.data.get("equity_start"))
        if (equity_start is None or equity_start <= 0) and equity is not None and equity > 0:
            equity_start = equity
            self.state.data["equity_start"] = dec_str(equity)
            self.state.save()

        day_pnl_pct = Decimal("0")
        if equity is not None and equity_start is not None and equity_start > 0:
            day_pnl_pct = (equity - equity_start) / equity_start
            updated = False
            if day_pnl_pct >= PROFIT_LOCK_PCT and not self.state.data.get("profit_lock"):
                self.state.data["profit_lock"] = True
                log(f"GOVERNOR profit_lock triggered day_pnl_pct={day_pnl_pct * Decimal('100'):.4f}%")
                updated = True
            if day_pnl_pct <= LOSS_BRAKE_PCT and not self.state.data.get("loss_brake"):
                self.state.data["loss_brake"] = True
                log(f"GOVERNOR loss_brake triggered day_pnl_pct={day_pnl_pct * Decimal('100'):.4f}%")
                updated = True
            if day_pnl_pct <= KILL_SWITCH_PCT and not self.state.data.get("kill_switch"):
                self.state.data["kill_switch"] = True
                self.state.data["loss_brake"] = True
                log(f"GOVERNOR kill_switch triggered day_pnl_pct={day_pnl_pct * Decimal('100'):.4f}%")
                updated = True
            if updated:
                self.state.save()

        eq_disp = dec_str(equity) if equity is not None else "0"
        pnl_disp = f"{day_pnl_pct * Decimal('100'):.4f}%"
        log(
            f"GOVERNOR equity={eq_disp} day_pnl_pct={pnl_disp} positions={len(positions)} "
            f"segment={seg} profit_lock={bool(self.state.data.get('profit_lock'))} "
            f"loss_brake={bool(self.state.data.get('loss_brake'))} "
            f"kill_switch={bool(self.state.data.get('kill_switch'))}"
        )
        return equity, day_pnl_pct

    def compute_open_premium_cost(self, positions):
        total = Decimal("0")
        meta_map = self.state.data.get("positions_meta", {})
        for sym, info in positions.items():
            parsed = info.get("parsed") or parse_option_symbol(sym)
            mult = parsed["multiplier"] if parsed else Decimal("1")
            ref_px = (
                info.get("avg_cost")
                or to_dec((meta_map.get(sym) or {}).get("entry_price"))
                or info.get("mark_price")
                or Decimal("0")
            )
            total += abs(info["qty"]) * ref_px * mult
        return total

    def can_open_order(self, equity, positions, symbol, premium_cost):
        """Enforce all exposure & risk caps before sending a buy-to-open order."""
        if equity is None or equity <= 0:
            return False, "equity_unavailable"
        if symbol in positions:
            return False, "already_held"
        if len(positions) >= MAX_CONCURRENT_POSITIONS:
            return False, f"max_positions({MAX_CONCURRENT_POSITIONS})"
        if premium_cost <= 0:
            return False, "non_positive_cost"
        if premium_cost > MAX_SINGLE_ORDER_USD:
            return False, f"order_usd_cap({dec_str(premium_cost)}>{MAX_SINGLE_ORDER_USD})"
        if premium_cost > equity * MAX_SINGLE_ORDER_EQUITY_PCT:
            return False, f"platform_25pct_cap({dec_str(premium_cost)})"

        open_premium = self.compute_open_premium_cost(positions)
        if open_premium + premium_cost > equity * MAX_TOTAL_PREMIUM_EQUITY_PCT:
            return False, f"total_premium_2pct_cap({dec_str(open_premium + premium_cost)})"

        daily_used = to_dec(self.state.data.get("daily_new_premium")) or Decimal("0")
        if daily_used + premium_cost > equity * MAX_DAILY_NEW_PREMIUM_EQUITY_PCT:
            return False, f"daily_new_premium_0.8pct_cap({dec_str(daily_used + premium_cost)})"

        return True, "ok"

    # -- Closing workflow (limit @ bid -> 10m market escalation) ------------

    def close_position_order(self, symbol, reason, bid_price=None, force_market=False):
        """Close a held long option position after fresh /v1/positions reconciliation."""
        parsed = parse_option_symbol(symbol)
        if not parsed:
            log(f"ERROR close skipped non-option symbol={symbol}")
            return False

        if parsed["venue"] == "ALPACA_OPRA" and not is_nyse_regular_hours():
            log(f"CLOSE deferred (NYSE closed) symbol={symbol} reason={reason}")
            return False

        # Reconcile live position immediately before sending sell-to-close
        live_positions = self.reconcile_positions()
        if live_positions is None:
            return False
        live_pos = live_positions.get(symbol)
        if not live_pos or live_pos["qty"] <= 0:
            log(f"CLOSE skipped: no live long position for {symbol} (reason={reason})")
            self.state.data.get("positions_meta", {}).pop(symbol, None)
            self.state.save()
            return False

        live_qty = live_pos["qty"]
        tif = "day" if parsed["venue"] == "ALPACA_OPRA" else "gtc"
        meta = self.state.data.setdefault("positions_meta", {}).setdefault(symbol, {})
        pending = meta.get("pending_close")

        # Cancel any existing open limit close before escalating to market
        if force_market and pending and pending.get("order_id"):
            self.api.cancel_order(pending["order_id"], symbol=symbol)
            meta["pending_close"] = None
            self.state.save()
            # Re-verify remaining qty after cancel so we never oversell
            live_positions = self.reconcile_positions()
            if live_positions is None:
                return False
            live_pos = live_positions.get(symbol)
            if not live_pos or live_pos["qty"] <= 0:
                log(f"CLOSE already flat after cancel: {symbol}")
                self.state.data.get("positions_meta", {}).pop(symbol, None)
                self.state.save()
                return True
            live_qty = live_pos["qty"]

        bid = to_dec(bid_price)
        use_limit = (not force_market) and (bid is not None and bid > 0)

        if use_limit:
            tick = Decimal("0.01") if parsed["venue"] == "ALPACA_OPRA" else (
                (self.deribit.instruments_by_name.get(symbol) or {}).get("tick_size") or Decimal("0.1")
            )
            lim_px = quantize_tick(bid, tick)
            resp = self.api.submit_option_order(
                symbol=symbol,
                side="sell",
                position_effect="close",
                qty=live_qty,
                order_type="limit",
                limit_price=lim_px,
                time_in_force=tif,
                held_long_qty=live_qty,
            )
            if not resp:
                return False
            ord_obj = resp.get("order") if isinstance(resp.get("order"), dict) else resp
            oid = ord_obj.get("id")
            coid = ord_obj.get("client_order_id") or ""
            status = str(ord_obj.get("status", "accepted")).lower()
            fq = to_dec(ord_obj.get("filled_qty")) or Decimal("0")
            if status == "filled" or fq >= live_qty:
                apx = to_dec(ord_obj.get("avg_fill_price")) or lim_px
                log(f"ORDER filled {coid} {symbol} sell {dec_str(fq or live_qty)} avg_price={dec_str(apx)} reason={reason}")
                self.state.data.get("positions_meta", {}).pop(symbol, None)
                if parsed["venue"] == "ALPACA_OPRA":
                    self.state.data["us_option_fills"] = int(self.state.data.get("us_option_fills", 0)) + 1
                self.state.save()
                return True
            meta["pending_close"] = {
                "order_id": oid,
                "coid": coid,
                "placed_ts": time.time(),
                "limit_price": dec_str(lim_px),
                "reason": reason,
            }
            self.state.save()
            log(f"CLOSE limit resting {symbol} oid={oid} limit_price={dec_str(lim_px)} reason={reason}")
            return True

        # Market close (fallback after 10 min, missing bid, urgent cutoff, or kill switch)
        resp = self.api.submit_option_order(
            symbol=symbol,
            side="sell",
            position_effect="close",
            qty=live_qty,
            order_type="market",
            time_in_force=tif,
            held_long_qty=live_qty,
        )
        if not resp:
            return False
        ord_obj = resp.get("order") if isinstance(resp.get("order"), dict) else resp
        coid = ord_obj.get("client_order_id") or ""
        ok, fqty, fpx, _, _ = self.api.wait_for_fill(resp, coid, symbol, "sell", bid or Decimal("0"))
        if ok and fqty > 0:
            self.state.data.get("positions_meta", {}).pop(symbol, None)
            if parsed["venue"] == "ALPACA_OPRA":
                self.state.data["us_option_fills"] = int(self.state.data.get("us_option_fills", 0)) + 1
            self.state.save()
        return ok

    def flatten_all_positions(self, positions, reason, force_market=True):
        for sym in list(positions.keys()):
            log(f"FLATTEN {sym} reason={reason}")
            self.close_position_order(sym, reason=reason, bid_price=None, force_market=force_market)

    # -- Position exit monitoring -------------------------------------------

    def fetch_us_position_quotes(self, us_positions):
        """Fetch live Yahoo option quotes only for the expirations currently held."""
        quotes = {}
        needed = set()
        for sym, info in us_positions.items():
            parsed = info.get("parsed") or parse_option_symbol(sym)
            if parsed and parsed["venue"] == "ALPACA_OPRA":
                needed.add((parsed["underlying"], parsed["exp_date"]))

        for und, exp_d in needed:
            try:
                exps = self.yahoo.get_window_expirations(und)
                match_ts = None
                for d, ts in exps:
                    if d == exp_d:
                        match_ts = ts
                        break
                if match_ts is None:
                    # Fallback midnight UTC timestamp for exp_date
                    match_ts = int(datetime(exp_d.year, exp_d.month, exp_d.day, tzinfo=timezone.utc).timestamp())
                chain = self.yahoo.fetch_chain_for_expiration(und, exp_d, match_ts)
                if chain:
                    quotes.update(chain["contracts"])
            except Exception as exc:
                log(f"ERROR yahoo quote fetch failed ({und} {exp_d}): {exc}")
        return quotes

    def monitor_open_positions(self, positions, now_utc):
        """Check pending limit closes (10m escalation) and evaluate exit rules."""
        if not positions:
            return
        now_ts = now_utc.timestamp()
        ny_dt = ny_now(now_utc)
        nyse_open = is_nyse_regular_hours(now_utc)

        us_positions = {
            sym: info for sym, info in positions.items()
            if (info.get("parsed") or parse_option_symbol(sym) or {}).get("venue") == "ALPACA_OPRA"
        }
        us_quotes = self.fetch_us_position_quotes(us_positions) if (us_positions and nyse_open) else {}

        for sym, info in list(positions.items()):
            parsed = info.get("parsed") or parse_option_symbol(sym)
            if not parsed:
                continue
            venue = parsed["venue"]
            if venue == "ALPACA_OPRA" and not nyse_open:
                continue

            meta = self.state.data.setdefault("positions_meta", {}).setdefault(sym, {})
            entry_px = info.get("avg_cost") or to_dec(meta.get("entry_price"))
            pending = meta.get("pending_close")

            # Fetch live quote for this position
            quote = None
            if venue == "ALPACA_OPRA":
                quote = us_quotes.get(sym)
            else:
                try:
                    quote = self.deribit.fetch_ticker(sym)
                except Exception as exc:
                    log(f"ERROR deribit ticker failed for held {sym}: {exc}")

            bid = quote.get("bid") if quote else None
            quote_fresh = False
            if quote and bid is not None and bid > 0:
                q_ts = quote.get("quote_ts")
                f_at = quote.get("fetched_at")
                if q_ts is not None and f_at is not None:
                    quote_fresh = (
                        (now_ts - float(q_ts)) <= QUOTE_MAX_AGE_SECONDS
                        and (now_ts - float(f_at)) <= QUOTE_MAX_AGE_SECONDS
                    )

            # Determine urgency / mandatory deadline flags
            urgent_market = False
            mandatory_reason = None
            if venue == "ALPACA_OPRA":
                if ny_dt >= US_CUTOFF_FORCE_MKT_NY:
                    urgent_market = True
                    mandatory_reason = "contest_cutoff_us_market"
                elif ny_dt >= US_CUTOFF_START_CLOSE_NY:
                    mandatory_reason = "contest_cutoff_us"
                else:
                    sessions_held = nyse_sessions_elapsed(meta.get("entry_session_date"), ny_dt.date())
                    if sessions_held > US_MAX_SESSIONS_HELD:
                        mandatory_reason = "max_sessions_exceeded"
                    elif sessions_held >= US_MAX_SESSIONS_HELD and ny_dt.time() >= US_SESSION_END_EXIT_TIME:
                        mandatory_reason = "two_session_end"
                        if ny_dt.time() >= US_SESSION_END_MARKET_TIME:
                            urgent_market = True
            else:
                tte = parsed["exp_ts"] - now_ts
                if now_utc >= DERIBIT_CUTOFF_FORCE_MKT_UTC:
                    urgent_market = True
                    mandatory_reason = "contest_cutoff_deribit_market"
                elif now_utc >= DERIBIT_CUTOFF_START_CLOSE_UTC:
                    mandatory_reason = "contest_cutoff_deribit"
                elif tte <= DERIBIT_FORCE_CLOSE_BEFORE_EXP_SEC:
                    mandatory_reason = "expiry_48h_guard"
                    if tte <= 47 * 3600.0:
                        urgent_market = True

            # Handle an already-resting limit close order
            if pending:
                oid = pending.get("order_id")
                placed_ts = float(pending.get("placed_ts", 0.0))
                order_still_open = True
                if oid and CT_API_KEY and not DRY:
                    try:
                        ord_info = self.api.get_order(oid)
                        st = str(ord_info.get("status", "open")).lower()
                        if st == "filled":
                            fq = to_dec(ord_info.get("filled_qty")) or info["qty"]
                            apx = to_dec(ord_info.get("avg_fill_price")) or to_dec(pending.get("limit_price")) or Decimal("0")
                            coid = ord_info.get("client_order_id") or pending.get("coid") or ""
                            log(f"ORDER filled {coid} {sym} sell {dec_str(fq)} avg_price={dec_str(apx)}")
                            meta["pending_close"] = None
                            self.state.save()
                            continue
                        if st in ("cancelled", "rejected", "expired"):
                            meta["pending_close"] = None
                            self.state.save()
                            order_still_open = False
                    except Exception as exc:
                        log(f"ERROR pending close poll failed ({sym} oid={oid}): {exc}")

                if order_still_open:
                    elapsed = now_ts - placed_ts
                    if elapsed >= LIMIT_CLOSE_TIMEOUT_SECONDS or urgent_market:
                        esc_reason = f"{pending.get('reason', 'exit')}_mkt_fallback"
                        log(
                            f"CLOSE escalating to market {sym} elapsed={elapsed:.0f}s "
                            f"urgent={urgent_market} reason={esc_reason}"
                        )
                        self.close_position_order(sym, reason=esc_reason, bid_price=bid, force_market=True)
                    continue

            # Evaluate TP / SL / mandatory close triggers
            exit_reason = mandatory_reason
            if exit_reason is None and entry_px is not None and entry_px > 0 and bid is not None and bid > 0 and quote_fresh:
                pnl_pct = (bid - entry_px) / entry_px
                tp_thr = US_TAKE_PROFIT_PCT if venue == "ALPACA_OPRA" else DERIBIT_TAKE_PROFIT_PCT
                sl_thr = US_STOP_LOSS_PCT if venue == "ALPACA_OPRA" else DERIBIT_STOP_LOSS_PCT
                if pnl_pct >= tp_thr:
                    exit_reason = f"take_profit({pnl_pct * Decimal('100'):.1f}%)"
                elif pnl_pct <= sl_thr:
                    exit_reason = f"stop_loss({pnl_pct * Decimal('100'):.1f}%)"

            if exit_reason:
                log(
                    f"EXIT trigger {sym} venue={venue} reason={exit_reason} "
                    f"entry={dec_str(entry_px)} bid={dec_str(bid)} fresh={quote_fresh}"
                )
                self.close_position_order(
                    sym,
                    reason=exit_reason,
                    bid_price=bid if (quote_fresh or bid is not None) else None,
                    force_market=urgent_market,
                )

    # -- US equity option candidate selection & entry -----------------------

    def select_us_option_candidate(self, underlying, right, spot, tightest_spread_first=False):
        """Choose eligible US option in 2027-01-15..2027-02-19 with spread<=8%, ask<=$6, fresh<=30s."""
        try:
            exps = self.yahoo.get_window_expirations(underlying)
        except Exception as exc:
            log(f"ERROR yahoo expirations failed ({underlying}): {exc}")
            return None
        if not exps:
            return None

        active_instruments = self.us_instruments.get(underlying) or {}
        now_ts = time.time()
        candidates = []

        # Inspect up to the first 3 window expirations to balance breadth and API hygiene
        for exp_d, exp_unix in exps[:3]:
            try:
                chain = self.yahoo.fetch_chain_for_expiration(underlying, exp_d, exp_unix)
            except Exception as exc:
                log(f"ERROR yahoo chain failed ({underlying} {exp_d}): {exc}")
                continue
            if not chain:
                continue
            chain_spot = chain.get("spot") or spot
            if chain_spot is None or chain_spot <= 0:
                continue

            for occ, row in chain["contracts"].items():
                if row["right"] != right:
                    continue
                if CT_API_KEY and active_instruments and occ not in active_instruments:
                    continue
                if CT_API_KEY and not active_instruments:
                    continue
                ask = row.get("ask")
                bid = row.get("bid")
                if ask is None or bid is None or bid < US_MIN_BID_PRICE or ask > US_MAX_ASK_PRICE:
                    continue
                ok, spread_ratio, _ = check_spread_and_freshness(
                    bid, ask, row.get("quote_ts"), row.get("fetched_at"), now_ts
                )
                if not ok:
                    continue
                atm_dist = abs(row["strike"] - chain_spot)
                candidates.append({
                    "symbol": occ,
                    "underlying": underlying,
                    "exp_date": exp_d,
                    "right": right,
                    "strike": row["strike"],
                    "bid": bid,
                    "ask": ask,
                    "spread_ratio": spread_ratio,
                    "atm_dist": atm_dist,
                })

        if not candidates:
            return None

        if tightest_spread_first:
            # Day-1 guarantee: tightest spread among near-ATM candidates
            candidates.sort(key=lambda c: (c["atm_dist"], c["spread_ratio"], c["exp_date"]))
            near_atm_pool = candidates[:6]
            near_atm_pool.sort(key=lambda c: (c["spread_ratio"], c["atm_dist"], c["exp_date"]))
            return near_atm_pool[0]

        # Normal entries: nearest ATM first, then tightest spread, then nearest window expiration
        candidates.sort(key=lambda c: (c["atm_dist"], c["spread_ratio"], c["exp_date"]))
        return candidates[0]

    def execute_buy_open(self, symbol, venue, qty, ask_price, equity, reason):
        """Reconcile /v1/positions, verify caps, send buy-to-open, confirm fill."""
        live_positions = self.reconcile_positions()
        if live_positions is None:
            return False

        parsed = parse_option_symbol(symbol)
        if not parsed:
            return False
        premium_cost = qty * ask_price * parsed["multiplier"]

        allowed, why = self.can_open_order(equity, live_positions, symbol, premium_cost)
        if not allowed:
            log(f"ENTRY blocked {symbol} reason={why} cost=${dec_str(premium_cost)}")
            return False

        tif = "day" if venue == "ALPACA_OPRA" else "gtc"
        log(
            f"ENTRY opening {symbol} venue={venue} qty={dec_str(qty)} "
            f"ask={dec_str(ask_price)} cost=${dec_str(premium_cost)} trigger={reason}"
        )
        resp = self.api.submit_option_order(
            symbol=symbol,
            side="buy",
            position_effect="open",
            qty=qty,
            order_type="market",
            time_in_force=tif,
        )
        if not resp:
            return False

        ord_obj = resp.get("order") if isinstance(resp.get("order"), dict) else resp
        coid = ord_obj.get("client_order_id") or ""
        confirmed, filled_qty, fill_px, _, _ = self.api.wait_for_fill(
            resp, coid, symbol, "buy", ask_price
        )
        if not confirmed or filled_qty <= 0:
            return False

        actual_cost = filled_qty * fill_px * parsed["multiplier"]
        prev_daily = to_dec(self.state.data.get("daily_new_premium")) or Decimal("0")
        self.state.data["daily_new_premium"] = dec_str(prev_daily + actual_cost)
        self.state.data.setdefault("positions_meta", {})[symbol] = {
            "venue": venue,
            "entry_price": dec_str(fill_px),
            "entry_time": time.time(),
            "entry_session_date": ny_now().date().isoformat(),
            "pending_close": None,
        }
        if venue == "ALPACA_OPRA":
            self.state.data["us_option_fills"] = int(self.state.data.get("us_option_fills", 0)) + 1
        elif venue == "DERIBIT":
            self.state.data["last_deribit_open_ts"] = time.time()
        self.state.save()
        return True

    def maybe_enter_us_options(self, now_utc, equity, positions):
        """Evaluate SPY/QQQ 5m EMA9/EMA21+RSI14 signals and Day-1 NYSE guarantee."""
        ny_dt = ny_now(now_utc)
        if not is_nyse_regular_hours(now_utc):
            return
        if ny_dt >= US_CUTOFF_NO_NEW_NY or ny_dt.time() >= US_LAST_NEW_ENTRY_TIME:
            return

        # Determine active underlyings (SPY primary; QQQ if active instruments exist)
        active_unds = ["SPY"]
        if not CT_API_KEY or self.us_instruments.get("QQQ"):
            active_unds.append("QQQ")

        spy_spot = None
        spy_day_open = None
        opened_any_us = False

        for und in active_unds:
            if CT_API_KEY and not self.us_instruments.get(und):
                continue
            try:
                spot, day_open, bars, _ = self.yahoo.fetch_5m_chart(und)
            except Exception as exc:
                log(f"ERROR yahoo 5m chart failed ({und}): {exc}")
                continue

            if und == "SPY":
                spy_spot = spot
                spy_day_open = day_open

            if len(bars) < 22:
                continue
            last_bar_ts = bars[-1][0]
            prev_seen_ts = int(self.state.data.get("us_last_bar_ts", {}).get(und, 0))
            if last_bar_ts <= prev_seen_ts:
                continue

            closes = [px for _, px in bars]
            right = evaluate_us_signal(closes)
            self.state.data.setdefault("us_last_bar_ts", {})[und] = last_bar_ts
            self.state.save()
            if right is None:
                continue

            cand = self.select_us_option_candidate(und, right, spot, tightest_spread_first=False)
            if not cand:
                log(f"ENTRY skip {und} {right}: no eligible US option contract")
                continue

            if self.execute_buy_open(
                symbol=cand["symbol"],
                venue="ALPACA_OPRA",
                qty=US_CONTRACT_QTY,
                ask_price=cand["ask"],
                equity=equity,
                reason=f"us_ema_rsi_{und}_{right}",
            ):
                opened_any_us = True
                break

        # Day-1 Guarantee: 30 min after 2026-12-28 NYSE open (or later session if still 0 fills),
        # buy 1 tightest-spread near-ATM option to lock NYSE 252-day scoring grid.
        has_us_pos = any(
            (info.get("parsed") or parse_option_symbol(sym) or {}).get("venue") == "ALPACA_OPRA"
            for sym, info in positions.items()
        )
        us_fills = int(self.state.data.get("us_option_fills", 0))
        if (
            not opened_any_us
            and not has_us_pos
            and us_fills == 0
            and ny_dt.date() >= FIRST_NYSE_SESSION_DATE
            and ny_dt.time() >= DAY1_GUARANTEE_TIME
        ):
            if spy_spot is not None and spy_day_open is not None and spy_spot < spy_day_open:
                g_right = "P"
            else:
                g_right = "C"

            cand = self.select_us_option_candidate("SPY", g_right, spy_spot, tightest_spread_first=True)
            if not cand and self.us_instruments.get("QQQ"):
                cand = self.select_us_option_candidate("QQQ", g_right, None, tightest_spread_first=True)
            if cand:
                log(
                    f"DAY1_GUARANTEE triggered right={g_right} spot={dec_str(spy_spot)} "
                    f"open={dec_str(spy_day_open)} pick={cand['symbol']} spread={cand['spread_ratio']:.4f}"
                )
                self.execute_buy_open(
                    symbol=cand["symbol"],
                    venue="ALPACA_OPRA",
                    qty=US_CONTRACT_QTY,
                    ask_price=cand["ask"],
                    equity=equity,
                    reason=f"day1_nyse_guarantee_{g_right}",
                )
            else:
                log(f"DAY1_GUARANTEE waiting: no eligible fresh tight-spread US option for right={g_right}")

    # -- Deribit crypto option candidate selection & entry ------------------

    def select_deribit_candidate(self, coin, right, index_price, now_ts):
        """Find nearest-ATM Deribit USDC option passing spread<=8%, cost<=$60, fresh<=30s, active on predicted.gg."""
        inst_list = self.deribit.instruments.get(coin) or []
        if not inst_list or index_price is None or index_price <= 0:
            return None

        qty = DERIBIT_COINS[coin]["qty"]
        filtered = [
            item for item in inst_list
            if item["right"] == right and (item["exp_ts"] - now_ts) > DERIBIT_MIN_OPEN_TTE_SEC
        ]
        if not filtered:
            return None

        filtered.sort(key=lambda item: (abs(item["strike"] - index_price), item["exp_ts"]))
        for item in filtered[:8]:
            sym = item["symbol"]
            try:
                ticker = self.deribit.fetch_ticker(sym)
            except Exception as exc:
                log(f"ERROR deribit ticker failed ({sym}): {exc}")
                continue
            if not ticker:
                continue
            ask = ticker.get("ask")
            bid = ticker.get("bid")
            ok, spread_ratio, _ = check_spread_and_freshness(
                bid, ask, ticker.get("quote_ts"), ticker.get("fetched_at"), now_ts
            )
            if not ok:
                continue
            cost_usd = ask * qty
            if cost_usd > DERIBIT_MAX_COST_USD:
                continue

            # Required pre-order verification on predicted.gg
            if (not DRY) or CT_API_KEY:
                verified = self.api.verify_instrument_active(sym)
                if not verified:
                    log(f"ENTRY skip {sym}: not active on predicted.gg")
                    continue

            return {
                "symbol": sym,
                "coin": coin,
                "right": right,
                "qty": qty,
                "bid": bid,
                "ask": ask,
                "cost_usd": cost_usd,
                "spread_ratio": spread_ratio,
            }
        return None

    def maybe_enter_deribit_options(self, now_utc, equity, index_prices):
        """Evaluate BTC/ETH 5m momentum and open at most 1 new Deribit option per hour."""
        if now_utc >= DERIBIT_CUTOFF_NO_NEW_UTC:
            return

        now_ts = now_utc.timestamp()
        last_open = float(self.state.data.get("last_deribit_open_ts", 0.0))
        if (now_ts - last_open) < DERIBIT_ENTRY_COOLDOWN_SECONDS:
            return

        for coin in ("BTC", "ETH"):
            idx_px = index_prices.get(coin)
            if idx_px is None or idx_px <= 0:
                continue
            closed_bars = self.get_closed_crypto_5m_bars(coin, now_ts)
            right = evaluate_crypto_momentum(closed_bars)
            if right is None:
                continue

            cand = self.select_deribit_candidate(coin, right, idx_px, now_ts)
            if not cand:
                log(f"ENTRY skip deribit {coin} {right}: no eligible contract")
                continue

            if self.execute_buy_open(
                symbol=cand["symbol"],
                venue="DERIBIT",
                qty=cand["qty"],
                ask_price=cand["ask"],
                equity=equity,
                reason=f"deribit_5m_mom_{coin}_{right}",
            ):
                # Enforce max 1 new Deribit entry per hour
                break

    # -- Main cycle ---------------------------------------------------------

    def step(self):
        now_utc = utc_now()
        now_ts = now_utc.timestamp()

        # 1. Refresh instrument universes (non-fatal on failure)
        self.refresh_us_instruments()
        try:
            self.deribit.refresh_instruments()
        except Exception as exc:
            log(f"ERROR deribit instruments refresh failed: {exc}")

        # 2. Maintain 24/7 Deribit BTC/ETH 5m index series
        index_prices = self.update_crypto_5m_series(now_ts)

        # 3. Reconcile positions against platform
        positions = self.reconcile_positions()
        if positions is None:
            positions = {}
        else:
            self.startup_reconcile(positions)
            self.sync_positions_meta(positions, now_utc)

        # 4. Update NYSE-session Governor and log heartbeat line
        equity, _ = self.update_governor(now_utc, positions)

        # 5. Kill switch -> flatten all immediately and halt new entries
        if self.state.data.get("kill_switch"):
            if positions:
                self.flatten_all_positions(positions, reason="governor_kill_switch", force_market=True)
            return

        # 6. Monitor existing positions for TP / SL / time / cutoff / 10m limit escalation
        self.monitor_open_positions(positions, now_utc)

        # 7. Gate new entries on Governor flags
        if self.state.data.get("profit_lock") or self.state.data.get("loss_brake"):
            return

        # 8. Evaluate US equity options (NYSE regular hours) and Deribit options (24/7)
        if equity is None or equity <= 0:
            return

        self.maybe_enter_us_options(now_utc, equity, positions)
        self.maybe_enter_deribit_options(now_utc, equity, index_prices)

    def run_forever(self):
        log(f"START dry={1 if DRY else 0} tag_prefix={TAG_PREFIX}")
        while True:
            t0 = time.monotonic()
            try:
                self.step()
            except Exception as exc:
                log(f"ERROR loop exception: {exc}")
            elapsed = time.monotonic() - t0
            sleep_sec = max(0.0, POLL_INTERVAL_SECONDS - elapsed)
            time.sleep(sleep_sec)


if __name__ == "__main__":
    SteadyHarborOptionsBot().run_forever()

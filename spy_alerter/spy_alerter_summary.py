"""
SPY Breakout/Breakdown Alerter  (Wick-Based Edition)
======================================================
Monitors SPY (and optionally other tickers) on the 2-min timeframe.
Sends Discord alerts when price breaks above/below:
  - Previous day's high / low
  - Pre-market high / low

Trigger logic (wick-accurate):
  - BREAKOUT  ↑ : candle WICK TOP    (bar high) crosses ABOVE a level
  - BREAKDOWN ↓ : candle WICK BOTTOM (bar low)  crosses BELOW a level

Key levels are also wick-based:
  - Prev Day High = highest HIGH of the previous session bar
  - Prev Day Low  = lowest  LOW  of the previous session bar
  - Pre-Market High = highest HIGH across all pre-market 1-min bars
  - Pre-Market Low  = lowest  LOW  across all pre-market 1-min bars

Requirements:
    pip install alpaca-py requests python-dotenv schedule

Setup:
    1. Copy .env.example to .env and fill in your credentials
    2. Run: python spy_alerter.py
"""

import os
import sys
import time
import logging
import schedule
import requests
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

# Alpaca SDK
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest, StockLatestTradeRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

load_dotenv()

# ── Logging ────────────────────────────────────────────────────────────────────

class SafeStreamHandler(logging.StreamHandler):
    """Strips non-ASCII so Windows cp1252 terminal never chokes on emoji."""
    def emit(self, record):
        try:
            msg  = self.format(record)
            safe = msg.encode("ascii", errors="replace").decode("ascii")
            self.stream.write(safe + self.terminator)
            self.flush()
        except Exception:
            self.handleError(record)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        SafeStreamHandler(sys.stdout),
        logging.FileHandler("spy_alerter.log", encoding="utf-8"),
    ],
)
log = logging.getLogger(__name__)

# ── Config ─────────────────────────────────────────────────────────────────────

ALPACA_API_KEY      = os.getenv("ALPACA_API_KEY")
ALPACA_SECRET_KEY   = os.getenv("ALPACA_SECRET_KEY")
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL")

WATCHLIST = [
    "SPY",
    "QQQ",
    "IWM",
]

ET = ZoneInfo("America/New_York")

# Discord embed colors
COLOR_BREAKOUT     = 0x2ECC71   # Green  — wick top broke prev day high
COLOR_BREAKDOWN    = 0xE74C3C   # Red    — wick bottom broke prev day low
COLOR_PM_BREAKOUT  = 0xF39C12   # Amber  — wick top broke pre-market high
COLOR_PM_BREAKDOWN = 0x9B59B6   # Purple — wick bottom broke pre-market low
COLOR_INFO         = 0x3498DB   # Blue   — status / startup / summary

# ── State ──────────────────────────────────────────────────────────────────────

fired_alerts: dict[str, set]  = {ticker: set() for ticker in WATCHLIST}
key_levels:   dict[str, dict] = {}

# ── Alpaca client ──────────────────────────────────────────────────────────────

def get_client() -> StockHistoricalDataClient:
    return StockHistoricalDataClient(ALPACA_API_KEY, ALPACA_SECRET_KEY)

# ── Discord helper ─────────────────────────────────────────────────────────────

def send_discord(title: str, fields: list, color: int = COLOR_INFO,
                 description: str = "") -> None:
    """Post a rich embed to the Discord webhook."""
    embed = {
        "title":     title,
        "color":     color,
        "fields":    fields,
        "footer":    {"text": "SPY Alerter · 2-min · live price scanner"},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if description:
        embed["description"] = description

    try:
        r = requests.post(
            DISCORD_WEBHOOK_URL,
            json={"embeds": [embed]},
            timeout=10,
        )
        r.raise_for_status()
        log.info(f"Discord sent: {title}")
    except Exception as e:
        log.error(f"Discord error: {e}")

# ── Key-level fetching (wick-based) ────────────────────────────────────────────

def fetch_key_levels(ticker: str) -> dict:
    """
    Fetch previous-day H/L and pre-market H/L using wick prices.

    Previous day  : HIGH = bar high, LOW = bar low (wick top/bottom of daily candle)
    Pre-market    : HIGH = max(high), LOW = min(low) across 4:00-9:30 AM ET 1-min bars
    """
    client    = get_client()
    now_et    = datetime.now(ET)
    today     = now_et.date()
    yesterday = today - timedelta(days=1)

    # Previous session daily bar
    prev_day_req = StockBarsRequest(
        symbol_or_symbols=ticker,
        timeframe=TimeFrame.Day,
        start=datetime.combine(
            yesterday - timedelta(days=5), datetime.min.time()
        ).replace(tzinfo=ET),
        end=datetime.combine(yesterday, datetime.max.time()).replace(tzinfo=ET),
        feed="iex",
    )
    bars_df = client.get_stock_bars(prev_day_req).df

    if bars_df.empty:
        log.warning(f"No previous day bars for {ticker}")
        return {}

    last_bar  = bars_df.iloc[-1]
    prev_high = float(last_bar["high"])
    prev_low  = float(last_bar["low"])

    # Pre-market 1-min bars (4:00 AM – 9:30 AM ET)
    pm_req = StockBarsRequest(
        symbol_or_symbols=ticker,
        timeframe=TimeFrame(1, TimeFrameUnit.Minute),
        start=datetime.combine(today, datetime.min.time()).replace(
            hour=4, minute=0, tzinfo=ET
        ),
        end=datetime.combine(today, datetime.min.time()).replace(
            hour=9, minute=30, tzinfo=ET
        ),
        feed="iex",
    )
    pm_df = client.get_stock_bars(pm_req).df

    if pm_df.empty:
        pm_high = prev_high
        pm_low  = prev_low
        log.info(f"{ticker}: no pre-market data — using prev day levels as fallback")
    else:
        pm_high = float(pm_df["high"].max())
        pm_low  = float(pm_df["low"].min())

    levels = {
        "prev_high": prev_high,
        "prev_low":  prev_low,
        "pm_high":   pm_high,
        "pm_low":    pm_low,
    }
    log.info(
        f"{ticker} levels — "
        f"Prev H:{prev_high:.2f} L:{prev_low:.2f} | "
        f"PM H:{pm_high:.2f} L:{pm_low:.2f}"
    )
    return levels


def refresh_all_levels() -> None:
    """Refresh key levels for every ticker and post a startup embed."""
    log.info("Refreshing key levels...")
    for ticker in WATCHLIST:
        try:
            key_levels[ticker]   = fetch_key_levels(ticker)
            fired_alerts[ticker] = set()
        except Exception as e:
            log.error(f"Failed to fetch levels for {ticker}: {e}")

    log.info("All levels refreshed.")
    send_discord(
        title="SPY Alerter — Active",
        description=(
            f"Monitoring **{len(WATCHLIST)} tickers** on the "
            f"2-min **live price** breakout/breakdown scanner."
        ),
        fields=[
            {
                "name":   "Session",
                "value":  datetime.now(ET).strftime("%A %b %d, %Y"),
                "inline": True,
            },
            {
                "name":   "Levels refreshed",
                "value":  datetime.now(ET).strftime("%H:%M ET"),
                "inline": True,
            },
            {
                "name":   "Trigger method",
                "value":  "Live current price vs key levels",
                "inline": False,
            },
            {
                "name":   "Signals",
                "value":  "Prev Day H/L · Pre-Market H/L",
                "inline": False,
            },
        ],
        color=COLOR_INFO,
    )

# ── Bar fetching ───────────────────────────────────────────────────────────────

def get_latest_bar(ticker: str) -> dict | None:
    """Fetch the latest completed 2-min bar for a ticker."""
    client = get_client()
    now_et = datetime.now(ET)
    req = StockBarsRequest(
        symbol_or_symbols=ticker,
        timeframe=TimeFrame(2, TimeFrameUnit.Minute),
        start=now_et - timedelta(hours=2),
        end=now_et,
        feed="iex",
    )
    df = client.get_stock_bars(req).df
    if df.empty:
        return None

    bar = df.iloc[-1]
    return {
        "open":   float(bar["open"]),
        "high":   float(bar["high"]),   # wick top
        "low":    float(bar["low"]),    # wick bottom
        "close":  float(bar["close"]),
        "volume": float(bar["volume"]),
    }

# ── Real-time price ────────────────────────────────────────────────────────────

def get_latest_trade(ticker: str) -> float | None:
    """
    Fetch the most recent trade price (real-time last trade).
    Falls back to latest bar close if trade data is unavailable.
    """
    try:
        client = get_client()
        req    = StockLatestTradeRequest(symbol_or_symbols=ticker, feed="iex")
        trade  = client.get_stock_latest_trade(req)
        return float(trade[ticker].price)
    except Exception as e:
        log.warning(f"{ticker}: latest trade unavailable ({e}), falling back to bar close")
        bar = get_latest_bar(ticker)
        return bar["close"] if bar else None

# ── Status tag ─────────────────────────────────────────────────────────────────

def status_tag(wick_top: float, wick_bottom: float, price: float,
               prev_high: float, prev_low: float,
               pm_high: float,   pm_low: float) -> str:
    if wick_top    > prev_high: return "Above Prev High"
    if wick_bottom < prev_low:  return "Below Prev Low"
    if wick_top    > pm_high:   return "Above PM High"
    if wick_bottom < pm_low:    return "Below PM Low"
    if price >= (prev_high + prev_low) / 2: return "Upper half range"
    return                                         "Lower half range"

# ── 30-min summary ─────────────────────────────────────────────────────────────

def send_summary() -> None:
    """
    Every 30 minutes during market hours, post ONE single Discord message
    with a compact table of ALL tickers vs their key levels.
    """
    now_et = datetime.now(ET)
    if not (9 <= now_et.hour < 16):
        return

    log.info("Sending 30-min summary...")

    header  = f"{'TICKER':<7}   {'CUR.PRICE':>9}   {'P.HI':>8}   {'P.LO':>8}   {'PM.HI':>8}   {'PM.LO':>8}   STATUS"
    divider = "─" * len(header)
    lines   = [header, divider]

    for ticker in WATCHLIST:
        levels = key_levels.get(ticker)
        if not levels:
            lines.append(f"{ticker:<7}   — no levels —")
            continue

        try:
            price = get_latest_trade(ticker)
            if price is None:
                lines.append(f"{ticker:<7}   — no data —")
                continue

            bar         = get_latest_bar(ticker)
            wick_top    = bar["high"] if bar else price
            wick_bottom = bar["low"]  if bar else price
            prev_high   = levels["prev_high"]
            prev_low    = levels["prev_low"]
            pm_high     = levels["pm_high"]
            pm_low      = levels["pm_low"]

            tag  = status_tag(wick_top, wick_bottom, price,
                              prev_high, prev_low, pm_high, pm_low)
            line = (
                f"{ticker:<7}   ${price:>8.2f}   ${prev_high:>7.2f}   ${prev_low:>7.2f}   "
                f"${pm_high:>7.2f}   ${pm_low:>7.2f}   {tag}"
            )
            lines.append(line)

        except Exception as e:
            log.error(f"Summary error for {ticker}: {e}")
            lines.append(f"{ticker:<7}   — error —")

    lines.append(divider)

    table = "```\n" + "\n".join(lines) + "\n```"

    embed = {
        "title":       f"📊 Market Snapshot — {now_et.strftime('%H:%M ET')}",
        "description": f"**{now_et.strftime('%A %b %d, %Y')} · {len(WATCHLIST)} tickers**\n{table}",
        "color":       COLOR_INFO,
        "footer":      {"text": "SPY Alerter · 30-min summary · wick-based scanner"},
        "timestamp":   datetime.now(timezone.utc).isoformat(),
    }

    try:
        r = requests.post(DISCORD_WEBHOOK_URL, json={"embeds": [embed]}, timeout=10)
        r.raise_for_status()
        log.info("30-min summary sent.")
    except Exception as e:
        log.error(f"Summary Discord error: {e}")

# ── Breakout scanner (wick-based) ──────────────────────────────────────────────

def check_breakouts() -> None:
    """
    Scan all tickers using real-time current price (latest trade) for
    breakout / breakdown detection.

    Breakout  ↑ : current price > key level
    Breakdown ↓ : current price < key level
    """
    now_et = datetime.now(ET)
    if not (9 <= now_et.hour < 16):
        return

    log.info(f"Scanning at {now_et.strftime('%H:%M:%S ET')} [current price]...")

    for ticker in WATCHLIST:
        levels = key_levels.get(ticker)
        if not levels:
            continue

        try:
            price = get_latest_trade(ticker)
            if price is None:
                log.warning(f"{ticker}: no current price, skipping")
                continue

            alerts    = fired_alerts[ticker]
            prev_high = levels["prev_high"]
            prev_low  = levels["prev_low"]
            pm_high   = levels["pm_high"]
            pm_low    = levels["pm_low"]

            log.debug(
                f"{ticker} | price={price:.2f} | "
                f"prev_high={prev_high:.2f} prev_low={prev_low:.2f} "
                f"pm_high={pm_high:.2f} pm_low={pm_low:.2f}"
            )

            def fire_alert(label: str, emoji: str, direction: str,
                           level: float, color: int) -> None:
                if label in alerts:
                    return
                alerts.add(label)
                pct = ((price - level) / level) * 100
                send_discord(
                    title=f"{emoji}  {ticker} — {direction}",
                    fields=[
                        {"name": "Signal",        "value": f"Price broke **{label}**",  "inline": False},
                        {"name": "Cur. Price",    "value": f"**${price:.2f}**",          "inline": True},
                        {"name": "Key level",     "value": f"${level:.2f}",             "inline": True},
                        {"name": "Move vs level", "value": f"{pct:+.2f}%",              "inline": True},
                        {"name": "Time",          "value": now_et.strftime("%H:%M ET"), "inline": True},
                        {"name": "Scan",          "value": "2-min · live price",        "inline": True},
                    ],
                    color=color,
                )
                log.info(f"ALERT: {ticker} {direction} — {label} (price @ {price:.2f})")

            # Breakouts: current price crosses ABOVE resistance
            if price > prev_high:
                fire_alert("Prev Day High",   "🚀", "BREAKOUT ↑",     prev_high, COLOR_BREAKOUT)
            if price > pm_high:
                fire_alert("Pre-Market High", "⚡", "PM BREAKOUT ↑",  pm_high,   COLOR_PM_BREAKOUT)

            # Breakdowns: current price crosses BELOW support
            if price < prev_low:
                fire_alert("Prev Day Low",    "🔻", "BREAKDOWN ↓",    prev_low,  COLOR_BREAKDOWN)
            if price < pm_low:
                fire_alert("Pre-Market Low",  "🟣", "PM BREAKDOWN ↓", pm_low,    COLOR_PM_BREAKDOWN)

        except Exception as e:
            log.error(f"Error checking {ticker}: {e}")

# ── Entry point ────────────────────────────────────────────────────────────────

def main() -> None:
    log.info("SPY Alerter (wick-based) starting...")

    missing = [k for k, v in {
        "ALPACA_API_KEY":      ALPACA_API_KEY,
        "ALPACA_SECRET_KEY":   ALPACA_SECRET_KEY,
        "DISCORD_WEBHOOK_URL": DISCORD_WEBHOOK_URL,
    }.items() if not v]
    if missing:
        log.error(f"Missing environment variables: {', '.join(missing)}")
        sys.exit(1)

    refresh_all_levels()

    # 09:32 ET — fetch fresh prev-day + pre-market levels after open
    schedule.every().day.at("09:32").do(refresh_all_levels)
    # Every 2 minutes — scan wicks for breakouts/breakdowns
    schedule.every(2).minutes.do(check_breakouts)
    # Every 30 minutes — post summary of all ticker levels
    schedule.every(30).minutes.do(send_summary)

    # Run immediate scan on startup
    check_breakouts()

    log.info("Scheduler running. Press Ctrl+C to stop.")
    while True:
        schedule.run_pending()
        time.sleep(30)


if __name__ == "__main__":
    main()

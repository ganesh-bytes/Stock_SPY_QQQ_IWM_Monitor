"""
SPY Breakout/Breakdown Alerter  (Wick-Based Edition)
======================================================
Monitors SPY (and optionally other tickers) on the 5-min timeframe.
Sends Discord alerts when price breaks above/below:
  - Previous day's high / low
  - Pre-market high / low

Trigger logic (wick-accurate):
  - BREAKOUT  ↑  : candle WICK TOP  (bar high)  crosses ABOVE a level
  - BREAKDOWN ↓  : candle WICK BOTTOM (bar low)  crosses BELOW a level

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
from alpaca.data.requests import StockBarsRequest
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

# Tickers to monitor
WATCHLIST = [
    "SPY",
    "QQQ",
    "IWM",
]

ET = ZoneInfo("America/New_York")

# Discord embed colors
COLOR_BREAKOUT     = 0x2ECC71   # 🟢 Green   — wick top broke prev day high
COLOR_BREAKDOWN    = 0xE74C3C   # 🔴 Red     — wick bottom broke prev day low
COLOR_PM_BREAKOUT  = 0xF39C12   # 🟡 Amber   — wick top broke pre-market high
COLOR_PM_BREAKDOWN = 0x9B59B6   # 🟣 Purple  — wick bottom broke pre-market low
COLOR_INFO         = 0x3498DB   # 🔵 Blue    — status / startup

# ── State ──────────────────────────────────────────────────────────────────────
fired_alerts: dict[str, set]  = {ticker: set() for ticker in WATCHLIST}
key_levels:   dict[str, dict] = {}


# ── Helpers ────────────────────────────────────────────────────────────────────

def get_client() -> StockHistoricalDataClient:
    return StockHistoricalDataClient(ALPACA_API_KEY, ALPACA_SECRET_KEY)


def send_discord(title: str, fields: list, color: int = COLOR_INFO,
                 description: str = "") -> None:
    """Post a rich embed to the Discord webhook."""
    embed = {
        "title":     title,
        "color":     color,
        "fields":    fields,
        "footer":    {"text": "SPY Alerter · 2-min wick-based scanner"},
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

    Previous day:
        HIGH = bar's high  (wick top of the daily candle)
        LOW  = bar's low   (wick bottom of the daily candle)

    Pre-market (4:00 – 9:30 AM ET, 1-min bars):
        HIGH = max(high)  across all pre-market bars
        LOW  = min(low)   across all pre-market bars
    """
    client    = get_client()
    now_et    = datetime.now(ET)
    today     = now_et.date()
    yesterday = today - timedelta(days=1)

    # ── Previous session daily bar ────────────────────────────────────────────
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
    # wick top / wick bottom of the previous daily candle
    prev_high = float(last_bar["high"])
    prev_low  = float(last_bar["low"])

    # ── Pre-market 1-min bars (4:00 AM – 9:30 AM ET) ─────────────────────────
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
        # Fallback: use prev day levels when no pre-market data available
        pm_high = prev_high
        pm_low  = prev_low
        log.info(f"{ticker}: no pre-market data — using prev day levels as fallback")
    else:
        # Wick-based pre-market range
        pm_high = float(pm_df["high"].max())   # highest wick top in PM session
        pm_low  = float(pm_df["low"].min())    # lowest wick bottom in PM session

    levels = {
        "prev_high": prev_high,
        "prev_low":  prev_low,
        "pm_high":   pm_high,
        "pm_low":    pm_low,
    }
    log.info(
        f"{ticker} levels (wick-based) — "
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
            fired_alerts[ticker] = set()   # reset daily alerts on refresh
        except Exception as e:
            log.error(f"Failed to fetch levels for {ticker}: {e}")

    log.info("All levels refreshed.")
    send_discord(
        title="SPY Alerter — Active",
        description=(
            f"Monitoring **{len(WATCHLIST)} tickers** on the "
            f"2-min **wick-based** breakout/breakdown scanner."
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
                "value":  "Wick top (high) for breakouts · Wick bottom (low) for breakdowns",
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
    """
    Fetch the latest completed 5-min bar for a ticker.
    Returns open/high/low/close/volume dict, or None on failure.
    """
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


# ── Breakout scanner (wick-based) ──────────────────────────────────────────────

def check_breakouts() -> None:
    """
    Scan all tickers for wick-based breakouts / breakdowns.

    Breakout  ↑ : bar HIGH  (wick top)    > key level  → price touched above
    Breakdown ↓ : bar LOW   (wick bottom) < key level  → price touched below
    """
    now_et = datetime.now(ET)
    # Only scan during regular + extended hours (9:00 – 16:00 ET)
    if not (9 <= now_et.hour < 16):
        return

    log.info(f"Scanning wicks at {now_et.strftime('%H:%M:%S ET')} [2-min bars]...")

    for ticker in WATCHLIST:
        levels = key_levels.get(ticker)
        if not levels:
            continue

        try:
            bar = get_latest_bar(ticker)
            if not bar:
                log.warning(f"{ticker}: no bar returned, skipping")
                continue

            # Wick prices — these are the trigger values
            wick_top    = bar["high"]    # candle's highest point (upper wick / body)
            wick_bottom = bar["low"]     # candle's lowest  point (lower wick / body)
            close       = bar["close"]   # close is shown in the embed for context

            alerts    = fired_alerts[ticker]
            prev_high = levels["prev_high"]
            prev_low  = levels["prev_low"]
            pm_high   = levels["pm_high"]
            pm_low    = levels["pm_low"]

            log.debug(
                f"{ticker} | wick_top={wick_top:.2f} wick_bottom={wick_bottom:.2f} "
                f"close={close:.2f} | "
                f"prev_high={prev_high:.2f} prev_low={prev_low:.2f} "
                f"pm_high={pm_high:.2f} pm_low={pm_low:.2f}"
            )

            def fire_alert(
                label: str,
                emoji: str,
                direction: str,
                trigger_price: float,   # wick_top or wick_bottom
                level: float,
                color: int,
            ) -> None:
                """Send a Discord embed for a breakout/breakdown (once per day per label)."""
                if label in alerts:
                    return
                alerts.add(label)

                pct = ((trigger_price - level) / level) * 100
                send_discord(
                    title=f"{emoji}  {ticker} — {direction}",
                    fields=[
                        {
                            "name":   "Signal",
                            "value":  f"Wick broke **{label}**",
                            "inline": False,
                        },
                        {
                            "name":   "Wick price",
                            "value":  f"**${trigger_price:.2f}**",
                            "inline": True,
                        },
                        {
                            "name":   "Bar close",
                            "value":  f"${close:.2f}",
                            "inline": True,
                        },
                        {
                            "name":   "Move vs level",
                            "value":  f"{pct:+.2f}%",
                            "inline": True,
                        },
                        {
                            "name":   "Key level",
                            "value":  f"${level:.2f}",
                            "inline": True,
                        },
                        {
                            "name":   "Time",
                            "value":  now_et.strftime("%H:%M ET"),
                            "inline": True,
                        },
                        {
                            "name":   "Timeframe",
                            "value":  "2-min bar · wick trigger",
                            "inline": True,
                        },
                    ],
                    color=color,
                )
                log.info(f"ALERT: {ticker} {direction} — {label} (wick @ {trigger_price:.2f})")

            # ── Breakouts: wick TOP crosses ABOVE a resistance level ───────────
            if wick_top > prev_high:
                fire_alert(
                    label="Prev Day High",
                    emoji="🚀",
                    direction="BREAKOUT ↑",
                    trigger_price=wick_top,
                    level=prev_high,
                    color=COLOR_BREAKOUT,
                )
            if wick_top > pm_high:
                fire_alert(
                    label="Pre-Market High",
                    emoji="⚡",
                    direction="PM BREAKOUT ↑",
                    trigger_price=wick_top,
                    level=pm_high,
                    color=COLOR_PM_BREAKOUT,
                )

            # ── Breakdowns: wick BOTTOM crosses BELOW a support level ──────────
            if wick_bottom < prev_low:
                fire_alert(
                    label="Prev Day Low",
                    emoji="🔻",
                    direction="BREAKDOWN ↓",
                    trigger_price=wick_bottom,
                    level=prev_low,
                    color=COLOR_BREAKDOWN,
                )
            if wick_bottom < pm_low:
                fire_alert(
                    label="Pre-Market Low",
                    emoji="🟣",
                    direction="PM BREAKDOWN ↓",
                    trigger_price=wick_bottom,
                    level=pm_low,
                    color=COLOR_PM_BREAKDOWN,
                )

        except Exception as e:
            log.error(f"Error checking {ticker}: {e}")


# ── Entry point ────────────────────────────────────────────────────────────────

def main() -> None:
    log.info("SPY Alerter (wick-based) starting...")

    # Validate credentials at startup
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
    # Every 2 minutes — scan wicks
    schedule.every(2).minutes.do(check_breakouts)

    # Run an immediate scan on startup (don't wait 5 min)
    check_breakouts()

    log.info("Scheduler running. Press Ctrl+C to stop.")
    while True:
        schedule.run_pending()
        time.sleep(30)


if __name__ == "__main__":
    main()

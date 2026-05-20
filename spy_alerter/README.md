# 📈 SPY Breakout Alerter — Discord + Alpaca

Monitors **SPY + top 50 S&P 500 stocks** on the **15-min timeframe** and fires
rich Discord embed alerts the moment price breaks above or below:

| Level | Direction | Color |
|-------|-----------|-------|
| Previous Day High | Breakout ↑ | 🟢 Green |
| Previous Day Low | Breakdown ↓ | 🔴 Red |
| Pre-Market High | PM Breakout ↑ | 🟡 Amber |
| Pre-Market Low | PM Breakdown ↓ | 🟣 Purple |

---

## 🛠 Setup (5 minutes)

### 1. Install Python dependencies
```bash
pip install -r requirements.txt
```

### 2. Create a Discord Webhook
1. Open Discord → go to your server → pick or create a channel (e.g. **#stock-alerts**)
2. Click the **gear icon** next to the channel name → **Integrations** → **Webhooks**
3. Click **New Webhook** → give it a name (e.g. "SPY Alerter")
4. Click **Copy Webhook URL** — paste it in your `.env` file below

### 3. Get Alpaca API keys (free)
1. Sign up at [alpaca.markets](https://app.alpaca.markets)
2. Go to **Paper Trading** → API Keys → Generate
3. Copy your **API Key** and **Secret Key**

### 4. Configure environment
```bash
cp .env.example .env
# Open .env and fill in all 3 values
```

### 5. Run the alerter
```bash
python spy_alerter.py
```

---

## 📱 Enable Discord mobile notifications

So alerts ping your phone:
1. Open Discord on your phone → tap the channel → tap the **bell icon** → **All Messages**
2. In Discord settings → **Notifications** → make sure push notifications are on

---

## 📊 Sample Discord Alert

```
🚀  SPY — BREAKOUT ↑
────────────────────────────
Signal    Broke Prev Day High
Close     $521.45
Move      +0.18%
Level     $520.52
Time      10:15 ET
Timeframe 15-min bar
────────────────────────────
SPY Alerter · 15-min breakout scanner
```

---

## ⚙️ Customization

### Change the watchlist
Edit the `WATCHLIST` variable in `spy_alerter.py`.

### Add a buffer to reduce false signals
```python
if close > prev_high * 1.001:   # require 0.1% above before alerting
    alert(...)
```

### Change the scan timeframe
Change `TimeFrame(15, TimeFrameUnit.Minute)` and `schedule.every(15).minutes`
to your preferred interval (e.g. `2` for 2-min bars).

---

## 🕐 Schedule

| Time (ET) | Action |
|-----------|--------|
| 9:32 AM | Fetch prev day + pre-market levels for all tickers |
| Every 15 min (9:30–16:00) | Scan latest 15-min bar for breakouts |
| Each alert fires only **once per day** per ticker per level |

---

## 📋 Files

```
spy_alerter/
├── spy_alerter.py     ← Main alerter script
├── requirements.txt   ← Python dependencies
├── .env.example       ← Credentials template
├── .env               ← Your credentials (never commit this!)
└── spy_alerter.log    ← Auto-created log file
```

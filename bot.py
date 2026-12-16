import io
import json
import os
import time
import datetime as dt
import requests
import pandas as pd
import yfinance as yf
import schedule

# Read credentials from Environment Variables (or replace defaults for local testing)
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "YOUR_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "YOUR_CHAT_ID")

STATE_FILE = "watchlist.json"


def send_telegram(message: str):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        requests.post(
            url,
            json={"chat_id": CHAT_ID, "text": message, "parse_mode": "Markdown"},
            timeout=10,
        )
    except Exception as e:
        print(f"Telegram send error: {e}")


def load_state() -> dict:
    """Loads saved watchlist and today's alerted symbols so restarts don't lose data."""
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"watchlist": [], "alerted_date": "", "alerted_symbols": []}


def save_state(state: dict):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def run_eod_screener():
    """Runs at 6:45 PM IST: fetches NSE Bhavcopy + Delivery data and saves Top 5."""
    today = dt.datetime.now().strftime("%d%m%Y")
    url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{today}.csv"
    headers = {"User-Agent": "Mozilla/5.0"}

    try:
        resp = requests.get(url, headers=headers, timeout=20)
        if resp.status_code != 200:
            send_telegram(f"⚠️ NSE Bhavcopy not available for {today} (holiday or delayed).")
            return

        df = pd.read_csv(io.StringIO(resp.text))
        df.columns = df.columns.str.strip()
        for col in ["SYMBOL", "SERIES"]:
            df[col] = df[col].astype(str).str.strip()

        eq = df[df["SERIES"] == "EQ"].copy()
        for col in ["CLOSE_PRICE", "TTL_TRD_QNTY", "DELIV_PER"]:
            eq[col] = pd.to_numeric(eq[col], errors="coerce")

        # Liquid stocks (> ₹100, > 10L volume) with high delivery (> 50%)
        filtered = (
            eq[
                (eq["CLOSE_PRICE"] > 100)
                & (eq["TTL_TRD_QNTY"] > 1_000_000)
                & (eq["DELIV_PER"] > 50)
            ]
            .sort_values(by="TTL_TRD_QNTY", ascending=False)
            .head(5)
        )

        top_symbols = filtered["SYMBOL"].tolist()
        state = load_state()
        state["watchlist"] = top_symbols
        state["alerted_symbols"] = []  # Reset alerts for the next trading day
        save_state(state)

        lines = [f"📊 *Top 5 Intraday Watchlist ({today})*\n"]
        for _, row in filtered.iterrows():
            lines.append(
                f"• *{row['SYMBOL']}* — ₹{row['CLOSE_PRICE']:.1f} | "
                f"Vol: {int(row['TTL_TRD_QNTY']):,} | Deliv: {row['DELIV_PER']:.1f}%"
            )
        send_telegram("\n".join(lines))

    except Exception as e:
        send_telegram(f"❌ EOD Screener error: {e}")


def check_morning_orb():
    """Checks 15-min High/Low breakout on 5-min candles between 9:35 and 11:30 AM IST."""
    now = dt.datetime.now()
    if now.weekday() >= 5:  # Skip Saturday & Sunday
        return
    if not (dt.time(9, 35) <= now.time() <= dt.time(11, 30)):
        return

    state = load_state()
    watchlist = state.get("watchlist", [])
    if not watchlist:
        return

    today_str = now.strftime("%Y-%m-%d")
    if state.get("alerted_date") != today_str:
        state["alerted_date"] = today_str
        state["alerted_symbols"] = []

    alerted = set(state.get("alerted_symbols", []))

    for symbol in watchlist:
        if symbol in alerted:
            continue  # Duplicate-alert filter: skip if already alerted today

        try:
            data = yf.Ticker(f"{symbol}.NS").history(period="1d", interval="5m")
            if len(data) < 4:
                continue

            # First 3 five-minute candles = 9:15 to 9:30 AM (15-min Opening Range)
            orb_high = float(data["High"].iloc[:3].max())
            orb_low = float(data["Low"].iloc[:3].min())
            last_close = float(data["Close"].iloc[-1])
            prev_low = float(data["Low"].iloc[-2])
            prev_high = float(data["High"].iloc[-2])

            if last_close > orb_high:
                risk = max(last_close - prev_low, 0.5)
                target = last_close + (1.5 * risk)
                send_telegram(
                    f"🟢 *BUY Breakout: {symbol}*\n"
                    f"Entry: ₹{last_close:.2f} | SL: ₹{prev_low:.2f} | Target (1:1.5): ₹{target:.2f}"
                )
                alerted.add(symbol)

            elif last_close < orb_low:
                risk = max(prev_high - last_close, 0.5)
                target = last_close - (1.5 * risk)
                send_telegram(
                    f"🔴 *SELL Breakdown: {symbol}*\n"
                    f"Entry: ₹{last_close:.2f} | SL: ₹{prev_high:.2f} | Target (1:1.5): ₹{target:.2f}"
                )
                alerted.add(symbol)

        except Exception:
            continue

    state["alerted_symbols"] = list(alerted)
    save_state(state)


# Plain-English Schedule (No Cron)
for day in ["monday", "tuesday", "wednesday", "thursday", "friday"]:
    getattr(schedule.every(), day).at("18:45").do(run_eod_screener)

schedule.every(5).minutes.do(check_morning_orb)

if __name__ == "__main__":
    send_telegram("🤖 Intraday Bot Started! EOD scan at 6:45 PM IST; ORB alerts 9:35–11:30 AM IST.")
    while True:
        schedule.run_pending()
        time.sleep(20)

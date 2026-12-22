import os
import time
from datetime import datetime
import pytz
import requests
import pandas as pd
import streamlit as st

# ==========================================
# PAGE CONFIG & CONSTANTS
# ==========================================
st.set_page_config(page_title="NSE Nifty 500 Cash Scanner", layout="wide")
IST = pytz.timezone("Asia/Kolkata")

TRADE_LOG_FILE = "trade_log.csv"
MAX_DAILY_TRADES = 2
MAX_GAP_PCT = 3.0
MIN_CANDLE_TURNOVER = 2_500_000  # ₹25 Lakh minimum 5-min turnover

# Load credentials safely from Streamlit Secrets
TELEGRAM_BOT_TOKEN = st.secrets.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = st.secrets.get("TELEGRAM_CHAT_ID", "")
UPSTOX_ACCESS_TOKEN = st.secrets.get("UPSTOX_ACCESS_TOKEN", "")
FYERS_CLIENT_ID = st.secrets.get("FYERS_CLIENT_ID", "")
FYERS_ACCESS_TOKEN = st.secrets.get("FYERS_ACCESS_TOKEN", "")


# ==========================================
# DTYPE-SAFE TRADE LOG HANDLER
# ==========================================
LOG_COLUMNS = {
    "date": "str",
    "symbol": "str",
    "entry_time": "str",
    "entry_price": "float64",
    "sl_price": "float64",
    "target_1": "float64",
    "qty": "int64",
    "status": "str",
    "exit_time": "str",
    "exit_price": "float64",
    "pnl": "float64",
}


def load_trade_log() -> pd.DataFrame:
    if not os.path.exists(TRADE_LOG_FILE):
        df = pd.DataFrame({col: pd.Series(dtype=dt) for col, dt in LOG_COLUMNS.items()})
        df.to_csv(TRADE_LOG_FILE, index=False)
        return df

    df = pd.read_csv(TRADE_LOG_FILE)
    for col, dt in LOG_COLUMNS.items():
        if col not in df.columns:
            df[col] = "" if dt == "str" else 0
        if dt == "str":
            df[col] = df[col].fillna("").astype(str)
        elif dt == "int64":
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0).astype("int64")
        else:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0).astype("float64")
    return df


def log_new_trade(symbol: str, entry_price: float, sl_price: float, target_1: float, qty: int) -> bool:
    df = load_trade_log()
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    now_time = datetime.now(IST).strftime("%H:%M:%S")

    today_trades = df[df["date"] == today_str]
    if len(today_trades) >= MAX_DAILY_TRADES:
        return False
    if symbol in today_trades["symbol"].values:
        return False

    new_row = pd.DataFrame([{
        "date": str(today_str),
        "symbol": str(symbol),
        "entry_time": str(now_time),
        "entry_price": float(round(entry_price, 2)),
        "sl_price": float(round(sl_price, 2)),
        "target_1": float(round(target_1, 2)),
        "qty": int(qty),
        "status": "OPEN",
        "exit_time": "",
        "exit_price": 0.0,
        "pnl": 0.0,
    }])

    df = pd.concat([df, new_row], ignore_index=True)
    df.to_csv(TRADE_LOG_FILE, index=False)
    return True


# ==========================================
# TELEGRAM ALERT SENDER
# ==========================================
def send_telegram_alert(bot_token: str, chat_id: str, msg: str) -> bool:
    if not bot_token or not chat_id:
        return False
    url = f"https://telegram.org{bot_token}/sendMessage"
    payload = {
        "chat_id": str(chat_id).strip(),
        "text": msg,
        "parse_mode": "Markdown",
    }
    try:
        resp = requests.post(url, json=payload, timeout=8)
        return resp.status_code == 200
    except Exception:
        return False


# ==========================================
# BROKER 5-MIN DATA FETCHERS (UPSTOX / FYERS)
# ==========================================
def fetch_upstox_5m_candles(instrument_key: str, access_token: str) -> pd.DataFrame:
    if not access_token:
        return pd.DataFrame()
    encoded_key = requests.utils.quote(instrument_key, safe="")
    url = f"https://upstox.com{encoded_key}/1minute"
    headers = {"Accept": "application/json", "Authorization": f"Bearer {access_token}"}
    try:
        r = requests.get(url, headers=headers, timeout=8)
        candles = r.json().get("data", {}).get("candles", [])
        if not candles:
            return pd.DataFrame()
        df_1m = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])
        df_1m["timestamp"] = pd.to_datetime(df_1m["timestamp"])
        df_1m = df_1m.sort_values("timestamp").set_index("timestamp")
        df_5m = df_1m.resample("5min").agg({
            "open": "first",
            "high": "max",
            "low": "min",
            "close": "last",
            "volume": "sum"
        }).dropna().reset_index()
        return df_5m
    except Exception:
        return pd.DataFrame()


def fetch_fyers_5m_candles(symbol: str, client_id: str, access_token: str) -> pd.DataFrame:
    if not client_id or not access_token:
        return pd.DataFrame()
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    url = "https://fyers.in"
    headers = {"Authorization": f"{client_id}:{access_token}"}
    params = {
        "symbol": f"NSE:{symbol}-EQ",
        "resolution": "5",
        "date_format": "1",
        "range_from": today_str,
        "range_to": today_str,
        "cont_flag": "1",
    }
    try:
        r = requests.get(url, headers=headers, params=params, timeout=8)
        candles = r.json().get("candles", [])
        if not candles:
            return pd.DataFrame()
        df_5m = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df_5m["timestamp"] = pd.to_datetime(df_5m["timestamp"], unit="s", utc=True).dt.tz_convert(IST)
        return df_5m.sort_values("timestamp").reset_index(drop=True)
    except Exception:
        return pd.DataFrame()


# ==========================================
# UPDATED 5-MIN CASH ENTRY EVALUATOR
# ==========================================
def evaluate_cash_entry(
    symbol: str,
    df_5m: pd.DataFrame,
    prev_close: float,
    day_open: float,
    capital_per_trade: float = 100_000.0,
) -> dict | None:
    if df_5m is None or len(df_5m) < 5 or prev_close <= 0:
        return None

    now_ist = datetime.now(IST)
    t_str = now_ist.strftime("%H:%M")

    # Rule 1: Entry window 09:30 to 11:00 IST
    if not ("09:30" <= t_str <= "11:00"):
        return None

    # Rule 1: Opening gap-up <= 3.0% (and > 0%)
    gap_pct = ((day_open - prev_close) / prev_close) * 100.0
    if not (0.0 < gap_pct <= MAX_GAP_PCT):
        return None

    df = df_5m.copy()
    df["ema20"] = df["close"].ewm(span=20, adjust=False).mean()
    df["tp"] = (df["high"] + df["low"] + df["close"]) / 3.0
    df["vwap"] = (df["tp"] * df["volume"]).cumsum() / df["volume"].cumsum()
    df["turnover"] = df["close"] * df["volume"]

    # Last 3 completed 5-min candles + live candle
    impulse = df.iloc[-4]    # Preceding green impulse candle
    pullback = df.iloc[-3]   # Low-volume red pullback candle
    breakout = df.iloc[-2]   # Confirmed green breakout candle
    live_candle = df.iloc[-1]

    # Candle colors
    impulse_green = impulse["close"] > impulse["open"]
    pullback_red = pullback["close"] < pullback["open"]
    breakout_green = breakout["close"] > breakout["open"]
    if not (impulse_green and pullback_red and breakout_green):
        return None

    # Rule 2: Above VWAP & 20 EMA
    above_trend = (
        pullback["low"] > pullback["vwap"]
        and breakout["close"] > breakout["vwap"]
        and breakout["close"] > breakout["ema20"]
    )

    # Rule 3 & 4: Volume contraction on pullback + expansion & ₹25L turnover on breakout
    vol_valid = (
        pullback["volume"] < impulse["volume"]
        and breakout["volume"] > pullback["volume"]
        and breakout["turnover"] >= MIN_CANDLE_TURNOVER
    )

    # Rule 4: Breakout candle CLOSED above pullback red candle's high
    close_confirmed = breakout["close"] > pullback["high"]

    if not (above_trend and vol_valid and close_confirmed):
        return None

    entry_price = float(live_candle["open"])
    sl_price = float(pullback["low"])
    risk = entry_price - sl_price
    if risk <= 0:
        return None

    target_1 = entry_price + (2.0 * risk)
    qty = int(capital_per_trade // entry_price)
    if qty <= 0:
        return None

    return {
        "symbol": symbol,
        "gap_pct": round(gap_pct, 2),
        "entry_price": round(entry_price, 2),
        "sl_price": round(sl_price, 2),
        "target_1": round(target_1, 2),
        "qty": qty,
        "breakout_vol": int(breakout["volume"]),
        "pullback_vol": int(pullback["volume"]),
    }


# ==========================================
# STREAMLIT UI & SCANNER LOOP
# ==========================================
st.title("📈 Nifty 500 Top Gainers — 5-Min Cash Long Scanner")

with st.sidebar:
    st.header("Scanner Settings")
    feed_source = st.radio("Data Feed", ["Fyers", "Upstox"], index=0)
    capital_per_trade = st.number_input("Capital Per Trade (₹)", min_value=10000, value=100000, step=10000)
    auto_refresh = st.checkbox("Auto-Refresh Every 60s", value=True)

    st.divider()
    st.subheader("Top 5 Watchlist Inputs")
    st.caption("Format per line: SYMBOL,PREV_CLOSE,DAY_OPEN,UPSTOX_KEY(optional)")
    default_watchlist = "RELIANCE,1280.0,1298.0,NSE_EQ|INE002A01018\nTCS,3850.0,3905.0,NSE_EQ|INE467B01029"
    watchlist_raw = st.text_area("Top 5 Nifty 500 Gainers (≤3% Gap)", value=default_watchlist, height=140)

    if st.button("Send Test Telegram Alert"):
        ok = send_telegram_alert(
            TELEGRAM_BOT_TOKEN,
            TELEGRAM_CHAT_ID,
            "✅ *Test Alert:* Nifty 500 Updated Entry Scanner is LIVE!",
        )
        if ok:
            st.success("Telegram test message sent!")
        else:
            st.error("Failed to send. Check TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in Secrets.")

tab1, tab2 = st.tabs(["🎯 Live Entry Scanner", "📒 Trade Log (Forward Test)"])

with tab1:
    trade_df = load_trade_log()
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    trades_taken_today = len(trade_df[trade_df["date"] == today_str])

    col1, col2, col3 = st.columns(3)
    col1.metric("Current Time (IST)", datetime.now(IST).strftime("%H:%M:%S"))
    col2.metric("Trades Used Today", f"{trades_taken_today} / {MAX_DAILY_TRADES}")
    col3.metric("Entry Window", "09:30 – 11:00 IST")

    if trades_taken_today >= MAX_DAILY_TRADES:
        st.warning("Daily 2-trade cap reached. Scanner paused until tomorrow.")
    else:
        candidates = []
        for line in watchlist_raw.strip().splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 3:
                continue
            sym = parts[0].upper()
            prev_c = float(parts[1])
            day_o = float(parts[2])
            upstox_key = parts[3] if len(parts) > 3 else ""

            if feed_source == "Fyers":
                df_5m = fetch_fyers_5m_candles(sym, FYERS_CLIENT_ID, FYERS_ACCESS_TOKEN)
            else:
                df_5m = fetch_upstox_5m_candles(upstox_key, UPSTOX_ACCESS_TOKEN)

            candidates.append({
                "symbol": sym,
                "df_5m": df_5m,
                "prev_close": prev_c,
                "day_open": day_o,
            })

        triggered = []
        for item in candidates[:5]:
            sig = evaluate_cash_entry(
                symbol=item["symbol"],
                df_5m=item["df_5m"],
                prev_close=item["prev_close"],
                day_open=item["day_open"],
                capital_per_trade=float(capital_per_trade),
            )
            if sig:
                triggered.append(sig)
                if log_new_trade(sig["symbol"], sig["entry_price"], sig["sl_price"], sig["target_1"], sig["qty"]):
                    msg = (
                        f"🚀 *CASH LONG TRIGGER: {sig['symbol']}*\n"
                        f"• *Gap-Up:* +{sig['gap_pct']}%\n"
                        f"• *Entry:* ₹{sig['entry_price']}\n"
                        f"• *Initial SL:* ₹{sig['sl_price']}\n"
                        f"• *Target 1 (50% @ 1:2 RR):* ₹{sig['target_1']}\n"
                        f"• *Trail Remainder:* 5m Red Close < 20 EMA (Hard Exit 3:00 PM)\n"
                        f"• *Qty:* {sig['qty']} | *Vol:* {sig['breakout_vol']:,} > {sig['pullback_vol']:,}"
                    )
                    send_telegram_alert(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, msg)
                    trades_taken_today += 1
                    if trades_taken_today >= MAX_DAILY_TRADES:
                        break

        if triggered:
            st.success(f"Triggered {len(triggered)} confirmed setup(s)!")
            st.dataframe(pd.DataFrame(triggered), use_container_width=True)
        else:
            st.info("Scanning Top 5 Nifty 500 gainers (≤3% gap, Above VWAP/20EMA, Confirmed Breakout)...")

with tab2:
    st.subheader("Recorded Forward-Test Trades")
    st.dataframe(load_trade_log(), use_container_width=True)

if auto_refresh:
    time.sleep(60)
    st.rerun()

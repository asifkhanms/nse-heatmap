import os
import time
import hashlib
from datetime import datetime
from io import StringIO
from urllib.parse import urlparse, parse_qs

import numpy as np
import pandas as pd
import plotly.express as px
import pytz
import requests
import streamlit as st
from streamlit_autorefresh import st_autorefresh

# ==========================================================
# LIVE RVOL, CVD & 6-TIMEFRAME TREND ENGINE
# ==========================================================
def _calc_daily_structure(df_daily: pd.DataFrame) -> int:
    """1 = BULL (HH/HL), -1 = BEAR (LH/LL), 0 = SIDE"""
    if df_daily is None or len(df_daily) < 15:
        return 0
    highs = df_daily["high"].values
    lows = df_daily["low"].values

    ph_list, pl_list = [], []
    for i in range(3, len(df_daily) - 3):
        if highs[i] == max(highs[i - 3 : i + 4]):
            ph_list.append(highs[i])
        if lows[i] == min(lows[i - 3 : i + 4]):
            pl_list.append(lows[i])

    if len(ph_list) < 2 or len(pl_list) < 2:
        return 0
    if ph_list[-1] > ph_list[-2] and pl_list[-1] > pl_list[-2]:
        return 1
    if ph_list[-1] < ph_list[-2] and pl_list[-1] < pl_list[-2]:
        return -1
    return 0


def _calc_ema20_trend(df_tf: pd.DataFrame) -> int:
    """2H & 1H logic: Close vs 20 EMA"""
    if df_tf is None or len(df_tf) < 20:
        return 0
    ema20 = df_tf["close"].ewm(span=20, adjust=False).mean()
    c = df_tf["close"].iloc[-1]
    e = ema20.iloc[-1]
    return 1 if c > e else (-1 if c < e else 0)


def _calc_ltf_momentum(df_tf: pd.DataFrame) -> int:
    """30m, 15m, 5m logic: Last 2 closed candles green/red + vs 9 EMA"""
    if df_tf is None or len(df_tf) < 12:
        return 0
    ema9 = df_tf["close"].ewm(span=9, adjust=False).mean()
    c1, o1, e1 = df_tf["close"].iloc[-2], df_tf["open"].iloc[-2], ema9.iloc[-2]
    c2, o2 = df_tf["close"].iloc[-3], df_tf["open"].iloc[-3]

    if c1 > o1 and c2 > o2 and c1 > e1:
        return 1
    if c1 < o1 and c2 < o2 and c1 < e1:
        return -1
    return 0


def _resample_ohlcv(df_base: pd.DataFrame, rule: str) -> pd.DataFrame:
    """Resamples 1m or 5m NSE bars anchored to 9:15 AM IST."""
    if df_base is None or df_base.empty:
        return pd.DataFrame()
    return (
        df_base.resample(rule, offset="15min")
        .agg(
            {
                "open": "first",
                "high": "max",
                "low": "min",
                "close": "last",
                "volume": "sum",
            }
        )
        .dropna()
    )

def compute_live_signals(
    df_intraday: pd.DataFrame, df_daily: pd.DataFrame, rvol_thresh: float = 1.5, max_drop_52w: float = 25.0
) -> dict:
    """Computes 6-TF alignment, 52W High proximity, Banner Gate, 5m RVOL, and Session CVD."""
    default_out = {
        "1D": "SIDE",
        "2H": "SIDE",
        "1H": "SIDE",
        "30m": "SIDE",
        "15m": "SIDE",
        "5m": "SIDE",
        "TF_Align": "MIXED",
        "Drop_52W_%": 99.0,
        "Banner_Gate": False,
        "RVOL": 0.0,
        "CVD": 0.0,
        "CVD_Status": "NEUTRAL",
    }
    if df_intraday is None or len(df_intraday) < 25:
        return default_out

    df_i = df_intraday.copy()
    df_i.columns = [c.lower() for c in df_i.columns]
    df_d = df_daily.copy() if df_daily is not None else pd.DataFrame()
    if not df_d.empty:
        df_d.columns = [c.lower() for c in df_d.columns]

    # 52-Week High Proximity Check
    drop_52w_pct = 99.0
    if not df_d.empty and len(df_d) >= 10:
        high_52w = float(df_d["high"].tail(252).max())
        curr_px = float(df_i["close"].iloc[-1])
        if high_52w > 0:
            drop_52w_pct = round(((high_52w - curr_px) / high_52w) * 100.0, 2)

    df_5m = _resample_ohlcv(df_i, "5min")
    df_15m = _resample_ohlcv(df_i, "15min")
    df_30m = _resample_ohlcv(df_i, "30min")
    df_1h = _resample_ohlcv(df_i, "60min")
    df_2h = _resample_ohlcv(df_i, "120min")

    scores = {
        "1D": _calc_daily_structure(df_d),
        "2H": _calc_ema20_trend(df_2h),
        "1H": _calc_ema20_trend(df_1h),
        "30m": _calc_ltf_momentum(df_30m),
        "15m": _calc_ltf_momentum(df_15m),
        "5m": _calc_ltf_momentum(df_5m),
    }
    label_map = {1: "BULL", -1: "BEAR", 0: "SIDE"}
    tf_labels = {k: label_map[v] for k, v in scores.items()}

    # Mandatory Trend Banner Gate: Within 25% of 52W High + 1D BULL + 1H BULL + 15m BULL
    banner_gate = bool(
        (drop_52w_pct <= max_drop_52w)
        and (scores["1D"] == 1)
        and (scores["1H"] == 1)
        and (scores["15m"] == 1)
    )

    vals = list(scores.values())
    if all(v == 1 for v in vals):
        align_str = "ALL BULL (6/6)"
    elif all(v == -1 for v in vals):
        align_str = "ALL BEAR (6/6)"
    else:
        bull_cnt = sum(1 for v in vals if v == 1)
        bear_cnt = sum(1 for v in vals if v == -1)
        align_str = f"{bull_cnt}B / {bear_cnt}S"

    rvol = 0.0
    if len(df_5m) >= 20:
        avg_vol = df_5m["volume"].iloc[-20:].mean()
        curr_vol = df_5m["volume"].iloc[-1]
        rvol = round(float(curr_vol / avg_vol), 2) if avg_vol > 0 else 0.0

    latest_date = df_i.index[-1].date()
    today_df = df_i[df_i.index.date == latest_date].copy()

    bar_range = today_df["high"] - today_df["low"]
    safe_range = bar_range.replace(0, np.nan)
    buy_vol = np.where(
        bar_range > 0,
        today_df["volume"] * ((today_df["close"] - today_df["low"]) / safe_range),
        np.where(today_df["close"] >= today_df["open"], today_df["volume"], 0.0),
    )
    sell_vol = np.where(
        bar_range > 0,
        today_df["volume"] * ((today_df["high"] - today_df["close"]) / safe_range),
        np.where(today_df["close"] < today_df["open"], today_df["volume"], 0.0),
    )
    cum_delta = np.cumsum(buy_vol - sell_vol)
    session_cvd = float(cum_delta[-1]) if len(cum_delta) > 0 else 0.0
    prev_cvd = float(cum_delta[-2]) if len(cum_delta) > 1 else session_cvd
    cvd_rising = session_cvd > prev_cvd

    if session_cvd > 0 and cvd_rising:
        cvd_status = "BULL ↑"
    elif session_cvd < 0 and not cvd_rising:
        cvd_status = "BEAR ↓"
    elif session_cvd > 0 and not cvd_rising:
        cvd_status = "PULLBACK"
    else:
        cvd_status = "ABSORBING"

    return {
        **tf_labels,
        "TF_Align": align_str,
        "Drop_52W_%": drop_52w_pct,
        "Banner_Gate": banner_gate,
        "RVOL": rvol,
        "CVD": round(session_cvd, 0),
        "CVD_Status": cvd_status,
    }

# 1. Page Configuration & 60-Second Auto-Refresh
st.set_page_config(page_title="NSE F&O + Cash Momentum Scanner", layout="wide")
st_autorefresh(interval=60_000, key="dual_broker_fno_cash_dashboard_v13")

st.title("⚡ NSE F&O + Cash Momentum & 2-Trade Forward-Test Scanner")

TRADE_LOG_FILE = "trade_log.csv"

# 2. Curated NSE F&O Stocks by Sector
FNO_SECTORS = {
    "Banking": ["HDFCBANK", "ICICIBANK", "SBIN", "AXISBANK", "KOTAKBANK", "INDUSINDBK", "BANKBARODA", "PNB", "FEDERALBNK", "AUBANK"],
    "IT": ["TCS", "INFY", "HCLTECH", "WIPRO", "TECHM", "LTIM", "PERSISTENT", "COFORGE", "MPHASIS"],
    "Auto": ["MARUTI", "M&M", "BAJAJ-AUTO", "EICHERMOT", "HEROMOTOCO", "TVSMOTOR", "ASHOKLEY", "BHARATFORG", "MOTHERSON"],
    "Pharma & Healthcare": ["SUNPHARMA", "CIPLA", "DRREDDY", "DIVISLAB", "APOLLOHOSP", "LUPIN", "AUROPHARMA", "BIOCON", "LAURUSLABS"],
    "Financials": ["BAJFINANCE", "BAJAJFINSV", "CHOLAFIN", "SHRIRAMFIN", "JIOFIN", "SBILIFE", "HDFCLIFE", "ICICIGI", "PFC", "RECLTD"],
    "Metals & Mining": ["TATASTEEL", "HINDALCO", "JSWSTEEL", "VEDL", "NMDC", "NATIONALUM", "SAIL", "HINDZINC"],
    "Energy & Oil": ["RELIANCE", "ONGC", "NTPC", "POWERGRID", "BPCL", "IOC", "GAIL", "TATAPOWER", "ADANIPOWER"],
    "FMCG": ["HINDUNILVR", "ITC", "NESTLEIND", "BRITANNIA", "TATACONSUM", "GODREJCP", "MARICO", "DABUR", "VBL"],
    "Capital Goods & Infra": ["LT", "HAL", "BEL", "SIEMENS", "ABB", "ADANIPORTS", "DLF", "INDIGO", "BHEL", "POLYCAB"]
}

# 3. Helper Functions: Telegram & Trade Log Persistence
def send_telegram_message(bot_token, chat_id, text):
    if not (bot_token and chat_id):
        return False, "Missing Telegram credentials"
    try:
        tg_host = "https://" + "api.telegram.org"
        url = f"{tg_host}/bot{bot_token}/sendMessage"
        resp = requests.post(
            url,
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
            timeout=8
        )
        return resp.status_code == 200, resp.text
    except Exception as e:
        return False, str(e)

def load_trade_log():
    cols = [
        "Date", "Trigger_Time", "Segment", "Symbol", "Direction", "Sector_Or_Tag",
        "Entry", "Stop_Loss", "Target", "Qty", "Capital_Used", "Max_Risk_Rs",
        "Status", "Exit_Price", "Exit_Time", "Net_PnL_Rs", "R_Multiple"
    ]
    if os.path.exists(TRADE_LOG_FILE):
        try:
            df_log = pd.read_csv(TRADE_LOG_FILE)
            for c in cols:
                if c not in df_log.columns:
                    df_log[c] = ""
            return df_log[cols]
        except Exception:
            pass
    return pd.DataFrame(columns=cols)

def save_trade_log(df_log):
    df_log.to_csv(TRADE_LOG_FILE, index=False)

# 4. Sidebar: Broker Selection, Telegram & Capital Rules
with st.sidebar:
    st.header("🔄 Broker Selection")
    broker = st.radio(
        "Choose Live Data Feed:",
        ["Upstox (1-Year Analytics Token)", "Fyers (Daily Auth Code)"],
        index=0
    )
    st.divider()

    if broker.startswith("Upstox"):
        st.subheader("🟣 Upstox Settings")
        upstox_token = st.text_input(
            "Upstox Access / Analytics Token",
            value=st.secrets.get("UPSTOX_ACCESS_TOKEN", ""),
            type="password"
        )
        st.caption("Upstox Analytics Tokens stay valid for 1 year without daily login.")
    else:
        st.subheader("🔵 Fyers Daily Login")
        default_redirect = "https://" + "trade.fyers.in/api-login/redirect-uri/index.html"
        fyers_app_id = st.text_input("Fyers App ID (e.g., XXXXX-100)", value=st.secrets.get("FYERS_APP_ID", ""))
        fyers_secret_id = st.text_input("Fyers Secret ID", value=st.secrets.get("FYERS_SECRET_ID", ""), type="password")
        fyers_redirect_uri = st.text_input("Redirect URI", value=st.secrets.get("FYERS_REDIRECT_URI", default_redirect))

        if fyers_app_id and fyers_redirect_uri:
            fyers_auth_url = "https://" + "api-t1.fyers.in/api/v3/generate-authcode"
            login_url = f"{fyers_auth_url}?client_id={fyers_app_id}&redirect_uri={fyers_redirect_uri}&response_type=code&state=sample"
            st.link_button("1️⃣ Open Fyers Login Page", login_url, use_container_width=True)

        auth_input = st.text_input("2️⃣ Paste Redirect URL or auth_code here:", placeholder="Paste full URL after login...")
        if st.button("3️⃣ Generate Today's Access Token", use_container_width=True):
            if not (fyers_app_id and fyers_secret_id and auth_input):
                st.error("Please fill App ID, Secret ID, and paste the Redirect URL.")
            else:
                auth_code = parse_qs(urlparse(auth_input).query).get("auth_code", [""])[0] if "auth_code=" in auth_input else auth_input.strip()
                app_id_hash = hashlib.sha256(f"{fyers_app_id}:{fyers_secret_id}".encode()).hexdigest()
                validate_url = "https://" + "api-t1.fyers.in/api/v3/validate-authcode"
                resp = requests.post(
                    validate_url,
                    json={"grant_type": "authorization_code", "appIdHash": app_id_hash, "code": auth_code},
                    timeout=10
                ).json()
                if resp.get("s") == "ok" and "access_token" in resp:
                    st.session_state["fyers_daily_token"] = resp["access_token"]
                    st.success("✅ Fyers token active for today!")
                else:
                    st.error(f"Token generation failed: {resp.get('message', resp)}")

        manual_fyers_token = st.text_input("Or paste Access Token directly:", value=st.session_state.get("fyers_daily_token", ""), type="password")
        if manual_fyers_token:
            st.session_state["fyers_daily_token"] = manual_fyers_token

    st.divider()
    st.subheader("📲 Telegram & Paper-Test Rules")
    enable_auto_alerts = st.toggle("Enable Auto Entry Alerts & CSV Log", value=True)
    tg_bot_token = st.text_input("Telegram Bot Token", value=st.secrets.get("TELEGRAM_BOT_TOKEN", ""), type="password")
    tg_chat_id = st.text_input("Telegram Chat ID", value=st.secrets.get("TELEGRAM_CHAT_ID", ""))

    if st.button("🔔 Send Test Telegram Ping", use_container_width=True):
        ok, msg = send_telegram_message(tg_bot_token, tg_chat_id, "✅ <b>NSE Scanner Connected!</b> Ready for 2-trades/day forward testing.")
        if ok:
            st.success("Telegram ping sent!")
        else:
            st.error(f"Failed: {msg}")

    capital_rs = st.number_input("Test Capital (₹)", min_value=5000, max_value=500000, value=20000, step=5000)
    risk_per_trade_rs = st.number_input("Max Risk Per Trade (₹)", min_value=100, max_value=10000, value=250, step=50)
    max_trades_per_day = st.number_input("Max Trades Per Day", min_value=1, max_value=5, value=2, step=1)
    cutoff_11am = st.checkbox("Auto-Exit Open Paper Trades at 11:00 AM (Job Mode)", value=False)

    st.divider()
    st.subheader("⚙️ Momentum Sensitivity")
    lookback_mins = st.slider("Sector Lookback Window (mins)", min_value=5, max_value=30, value=15, step=5)
    min_move_pct = st.slider("Min F&O Move vs Open (%)", min_value=0.5, max_value=3.0, value=1.2, step=0.1)

# 5. Cache Upstox Equity + Near-Month Futures Maps & Nifty 500 List
@st.cache_data(ttl=86400)
def get_upstox_instrument_maps():
    proto = "https://"
    host = "assets." + "upstox.com"
    path = "/market-quote/instruments/exchange/complete.csv.gz"
    df_inst = pd.read_csv(proto + host + path, compression="gzip", low_memory=False)

    eq_df = df_inst[df_inst["exchange"] == "NSE_EQ"]
    eq_map = dict(zip(eq_df["tradingsymbol"], eq_df["instrument_key"]))

    fo_df = df_inst[
        (df_inst["exchange"] == "NSE_FO") &
        (df_inst["instrument_type"].astype(str).str.startswith("FUT"))
    ].copy()
    fo_df["expiry_dt"] = pd.to_datetime(fo_df["expiry"], errors="coerce")
    fo_df = fo_df.dropna(subset=["expiry_dt"]).sort_values("expiry_dt")

    sym_col = "asset_symbol" if "asset_symbol" in fo_df.columns else "name"
    fut_df = fo_df.drop_duplicates(subset=[sym_col], keep="first")
    fut_map = dict(zip(fut_df[sym_col], fut_df["instrument_key"]))

    return eq_map, fut_map

@st.cache_data(ttl=86400)
def get_nifty500_symbols():
    try:
        proto = "https://"
        host = "www." + "niftyindices.com"
        path = "/IndexConstituent/ind_nifty500list.csv"
        headers = {"User-Agent": "Mozilla/5.0"}
        resp = requests.get(proto + host + path, headers=headers, timeout=10)
        if resp.status_code == 200:
            df_n500 = pd.read_csv(StringIO(resp.text))
            return df_n500["Symbol"].dropna().unique().tolist()
    except Exception:
        pass
    return []

def classify_oi_buildup(pct_chg, oi_chg_pct):
    if pct_chg > 0 and oi_chg_pct > 0.5:
        return "🟢 Long Buildup"
    elif pct_chg < 0 and oi_chg_pct > 0.5:
        return "🔴 Short Buildup"
    elif pct_chg > 0 and oi_chg_pct < -0.5:
        return "🔵 Short Covering"
    elif pct_chg < 0 and oi_chg_pct < -0.5:
        return "🟡 Long Unwinding"
    return "⚪ Neutral OI"

# 6. Data Fetcher: Upstox (Fast Parallel Top-20 6-TF + RVOL + CVD)
from concurrent.futures import ThreadPoolExecutor


def _enrich_top20_6tf(df_fno: pd.DataFrame, df_cash: pd.DataFrame, fetch_fn, key_lookup: dict = None):
    """Enriches top 15 F&O movers + top 10 Cash candidates (>₹150) in parallel."""
    top_syms = set()
    if df_fno is not None and not df_fno.empty:
        top_fno = df_fno.reindex(df_fno["Chg vs Open (%)"].abs().sort_values(ascending=False).index).head(15)
        top_syms.update(top_fno["Symbol"].tolist())
    if df_cash is not None and not df_cash.empty:
        top_cash = (
            df_cash[
                (df_cash["Live LTP"] > 150.0) &
                (df_cash["Gap (%)"] > 0.0) &
                (df_cash["Gap (%)"] <= 3.0)
            ]
            .sort_values(by="Chg vs Open (%)", ascending=False)
            .head(10)
        )
        top_syms.update(top_cash["Symbol"].tolist())

    if key_lookup is not None:
        targets = {sym: key_lookup[sym] for sym in top_syms if sym in key_lookup}
    else:
        targets = {sym: sym for sym in top_syms}

    if not targets:
        return

    def _worker(item):
        sym, arg = item
        return sym, fetch_fn(arg)

    with ThreadPoolExecutor(max_workers=8) as pool:
        tf_results = dict(pool.map(_worker, targets.items()))

    for target_df in [df_fno, df_cash]:
        if target_df is not None and not target_df.empty:
            for idx, r in target_df.iterrows():
                sym = r["Symbol"]
                if sym in tf_results:
                    sig = tf_results[sym]
                    if sig["RVOL"] > 0:
                        target_df.at[idx, "RVOL"] = sig["RVOL"]
                    if sig["CVD"] != 0:
                        target_df.at[idx, "CVD"] = f"{sig['CVD_Status']} ({sig['CVD']:,.0f})"
                    target_df.at[idx, "6-TF Align"] = sig["TF_Align"]
                    target_df.at[idx, "1D|2H|1H|30m|15m|5m"] = (
                        f"{sig['1D']}|{sig['2H']}|{sig['1H']}|{sig['30m']}|{sig['15m']}|{sig['5m']}"
                    )
                    if "52W Drop (%)" in target_df.columns:
                        target_df.at[idx, "52W Drop (%)"] = sig.get("Drop_52W_%", 99.0)
                    if "Banner Gate" in target_df.columns:
                        target_df.at[idx, "Banner Gate"] = "✅ READY" if sig.get("Banner_Gate", False) else "🔒 LOCKED"


@st.cache_data(ttl=600)
def fetch_upstox_6tf_signals(token: str, instrument_key: str) -> dict:
    """Fetches Upstox historical 1m & 1D candles (cached 10m) and computes 6-TF + 5m RVOL + CVD."""
    try:
        ist = pytz.timezone("Asia/Kolkata")
        now_ist = datetime.now(ist)
        to_date = now_ist.strftime("%Y-%m-%d")
        from_date_daily = (now_ist - pd.Timedelta(days=370)).strftime("%Y-%m-%d")
        from_date_intra = (now_ist - pd.Timedelta(days=10)).strftime("%Y-%m-%d")

        encoded_key = requests.utils.quote(instrument_key, safe="")
        headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
        base_url = "https://" + "api." + "upstox.com" + "/v2/historical-candle"

        r_day = requests.get(f"{base_url}/{encoded_key}/day/{to_date}/{from_date_daily}", headers=headers, timeout=4)
        candles_day = r_day.json().get("data", {}).get("candles", []) if r_day.status_code == 200 else []
        df_daily = pd.DataFrame(candles_day, columns=["ts", "open", "high", "low", "close", "volume", "oi"])
        if not df_daily.empty:
            df_daily["ts"] = pd.to_datetime(df_daily["ts"])
            df_daily = df_daily.sort_values("ts").set_index("ts")

        r_hist = requests.get(f"{base_url}/{encoded_key}/1minute/{to_date}/{from_date_intra}", headers=headers, timeout=4)
        candles_hist = r_hist.json().get("data", {}).get("candles", []) if r_hist.status_code == 200 else []

        r_curr = requests.get(f"{base_url}/intraday/{encoded_key}/1minute", headers=headers, timeout=4)
        candles_curr = r_curr.json().get("data", {}).get("candles", []) if r_curr.status_code == 200 else []

        all_1m = candles_hist + candles_curr
        df_1m = pd.DataFrame(all_1m, columns=["ts", "open", "high", "low", "close", "volume", "oi"])
        if not df_1m.empty:
            df_1m["ts"] = pd.to_datetime(df_1m["ts"])
            df_1m = df_1m.drop_duplicates(subset=["ts"]).sort_values("ts").set_index("ts")

        return compute_live_signals(df_intraday=df_1m, df_daily=df_daily)
    except Exception:
        return compute_live_signals(None, None)


def fetch_upstox_data(token):
    eq_map, fut_map = get_upstox_instrument_maps()
    symbol_to_sector = {sym: sec for sec, syms in FNO_SECTORS.items() for sym in syms}
    n500_syms = get_nifty500_symbols()

    all_eq_syms = list(set(list(symbol_to_sector.keys()) + n500_syms))
    eq_keys = [eq_map[sym] for sym in all_eq_syms if sym in eq_map]
    fut_keys = [fut_map[sym] for sym in symbol_to_sector.keys() if sym in fut_map]
    rev_fut_map = {v: k for k, v in fut_map.items()}
    index_keys = ["NSE_INDEX|Nifty 50", "NSE_INDEX|Nifty Bank", "NSE_INDEX|Nifty 500"]

    proto = "https://"
    host = "api." + "upstox.com"
    path = "/v2/market-quote/quotes"
    url = proto + host + path
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}

    all_keys = list(set(index_keys + eq_keys + fut_keys))
    combined_data = {}
    for i in range(0, len(all_keys), 450):
        batch = all_keys[i:i + 450]
        resp = requests.get(url, headers=headers, params={"instrument_key": ",".join(batch)}, timeout=15)
        if resp.status_code != 200:
            return None, None, None, {}, {}, f"Upstox API Error ({resp.status_code}): {resp.text}"
        combined_data.update(resp.json().get("data", {}))

    if "baseline_oi" not in st.session_state:
        st.session_state.baseline_oi = {}
    if "tick_cvd_tracker" not in st.session_state:
        st.session_state.tick_cvd_tracker = {}

    fut_oi_map = {}
    for resp_key, quote in combined_data.items():
        inst_token = quote.get("instrument_token", "")
        if inst_token in rev_fut_map:
            sym = rev_fut_map[inst_token]
            curr_oi = float(quote.get("oi", 0) or 0)
            prev_oi = float(quote.get("prev_oi", 0) or quote.get("oi_day_low", 0) or 0)
            if curr_oi > 0:
                if prev_oi <= 0:
                    st.session_state.baseline_oi.setdefault(sym, curr_oi)
                    prev_oi = st.session_state.baseline_oi[sym]
                oi_pct = ((curr_oi - prev_oi) / prev_oi) * 100 if prev_oi > 0 else 0.0
                fut_oi_map[sym] = round(oi_pct, 2)

    indices_info, fno_rows, cash_rows, preopen_rows = {}, [], [], []
    n500_set = set(n500_syms)
    n500_adv, n500_dec = 0, 0

    for resp_key, quote in combined_data.items():
        inst_token = quote.get("instrument_token", "")
        if inst_token in rev_fut_map:
            continue

        ltp = float(quote.get("last_price", 0))
        ohlc = quote.get("ohlc", {})
        today_open = float(ohlc.get("open", 0))
        day_high = float(ohlc.get("high", ltp))
        day_low = float(ohlc.get("low", ltp))
        prev_close = float(ohlc.get("close", 0))

        if inst_token in index_keys or "Nifty" in resp_key:
            if today_open > 0 and ltp > 0:
                pts_chg = ltp - today_open
                pct_chg = (pts_chg / today_open) * 100
                label = "NIFTY 50" if "50" in resp_key and "500" not in resp_key else ("NIFTY 500" if "500" in resp_key else "BANK NIFTY")
                indices_info[label] = {
                    "open": round(today_open, 2),
                    "ltp": round(ltp, 2),
                    "pts_chg": round(pts_chg, 2),
                    "pct_chg": round(pct_chg, 2),
                    "direction": "🟢 BULLISH" if pts_chg > 0 else ("🔴 BEARISH" if pts_chg < 0 else "⚪ FLAT")
                }
            continue

        symbol = quote.get("symbol", "")
        volume = int(quote.get("volume", 0))
        vwap = float(quote.get("average_price", 0)) or ltp

        ref_pre_price = today_open if today_open > 0 else ltp
        gap_pct = ((ref_pre_price - prev_close) / prev_close) * 100 if (prev_close > 0 and ref_pre_price > 0) else 0.0
        if prev_close > 0 and ref_pre_price > 0:
            pre_val_cr = round((volume * ref_pre_price) / 1e7, 2)
            preopen_rows.append({
                "Symbol": symbol,
                "Segment": "F&O" if symbol in symbol_to_sector else "CASH",
                "Prev Close": round(prev_close, 2),
                "Pre/Open Price": round(ref_pre_price, 2),
                "Gap (%)": round(gap_pct, 2),
                "Turnover (₹ Cr)": pre_val_cr
            })

        if today_open <= 0 or ltp <= 0:
            continue

        pts_chg = ltp - today_open
        pct_chg = (pts_chg / today_open) * 100
        turnover_cr = round((volume * vwap) / 1e7, 2)

        tracker = st.session_state.tick_cvd_tracker.get(symbol)
        if tracker is None:
            day_rng = max(day_high - day_low, 0.05)
            init_cvd = volume * (((ltp - day_low) - (day_high - ltp)) / day_rng)
            tracker = {"last_vol": volume, "last_ltp": ltp, "cvd": init_cvd, "vol_history": [volume]}
        else:
            vol_diff = max(volume - tracker["last_vol"], 0)
            if vol_diff > 0:
                tracker["vol_history"].append(vol_diff)
                tracker["vol_history"] = tracker["vol_history"][-20:]
                if ltp > tracker["last_ltp"]:
                    tracker["cvd"] += vol_diff
                elif ltp < tracker["last_ltp"]:
                    tracker["cvd"] -= vol_diff
                else:
                    tracker["cvd"] += vol_diff if ltp >= vwap else -vol_diff
            tracker["last_vol"] = volume
            tracker["last_ltp"] = ltp
        st.session_state.tick_cvd_tracker[symbol] = tracker

        vol_hist = tracker["vol_history"]
        live_rvol = round(vol_hist[-1] / (sum(vol_hist) / len(vol_hist)), 2) if len(vol_hist) >= 3 and sum(vol_hist) > 0 else 1.0
        live_cvd = round(tracker["cvd"], 0)
        cvd_tag = f"BULL ↑ ({live_cvd:,.0f})" if live_cvd > 0 else (f"BEAR ↓ ({live_cvd:,.0f})" if live_cvd < 0 else "NEUTRAL (0)")

        if symbol in n500_set:
            if pts_chg > 0:
                n500_adv += 1
            elif pts_chg < 0:
                n500_dec += 1

        if symbol in symbol_to_sector:
            oi_chg_pct = fut_oi_map.get(symbol, 0.0)
            fno_rows.append({
                "Symbol": symbol,
                "Sector": symbol_to_sector[symbol],
                "Today's Open": round(today_open, 2),
                "Live LTP": round(ltp, 2),
                "Day High": round(day_high, 2),
                "Day Low": round(day_low, 2),
                "VWAP": round(vwap, 2),
                "Pts vs Open": round(pts_chg, 2),
                "Chg vs Open (%)": round(pct_chg, 2),
                "OI Chg (%)": oi_chg_pct,
                "Buildup": classify_oi_buildup(pct_chg, oi_chg_pct),
                "RVOL": live_rvol,
                "CVD": cvd_tag,
                "6-TF Align": "SCANNING",
                "1D|2H|1H|30m|15m|5m": "-",
                "Turnover (₹ Cr)": turnover_cr,
                "Abs_Move": max(abs(pct_chg), 0.15)
            })
        elif symbol in n500_set:
            cash_rows.append({
                "Symbol": symbol,
                "Prev Close": round(prev_close, 2),
                "Today's Open": round(today_open, 2),
                "Gap (%)": round(gap_pct, 2),
                "Live LTP": round(ltp, 2),
                "Day High": round(day_high, 2),
                "Day Low": round(day_low, 2),
                "VWAP": round(vwap, 2),
                "Chg vs Open (%)": round(pct_chg, 2),
                "RVOL": live_rvol,
                "CVD": cvd_tag,
                "6-TF Align": "SCANNING",
                "1D|2H|1H|30m|15m|5m": "-", 
                "52W Drop (%)": 99.0,
                "Banner Gate": "SCANNING",

                "Turnover (₹ Cr)": turnover_cr
            })

    df_fno = pd.DataFrame(fno_rows)
    df_cash = pd.DataFrame(cash_rows)
    df_preopen = pd.DataFrame(preopen_rows)

    _enrich_top20_6tf(
        df_fno,
        df_cash,
        fetch_fn=lambda ikey: fetch_upstox_6tf_signals(token, ikey),
        key_lookup=eq_map,
    )

    fno_adv = int((df_fno["Pts vs Open"] > 0).sum()) if not df_fno.empty else 0
    fno_dec = int((df_fno["Pts vs Open"] < 0).sum()) if not df_fno.empty else 0
    breadth = {"fno_adv": fno_adv, "fno_dec": fno_dec, "n500_adv": n500_adv, "n500_dec": n500_dec}
    return df_fno, df_cash, df_preopen, indices_info, breadth, None


# 7. Cache Fyers Near-Month Futures Map & Fast Parallel Top-20 6-TF Fetcher
@st.cache_data(ttl=86400)
def get_fyers_futures_map():
    try:
        proto = "https://"
        host = "public." + "fyers.in"
        path = "/sym_details/NSE_FO.csv"
        df_fo = pd.read_csv(proto + host + path, header=None, low_memory=False)
        fut_rows = df_fo[df_fo[9].astype(str).str.endswith("FUT")].copy()
        fut_rows[8] = pd.to_numeric(fut_rows[8], errors="coerce")
        fut_rows = fut_rows.dropna(subset=[8]).sort_values(8)
        fut_rows = fut_rows.drop_duplicates(subset=[13], keep="first")
        return dict(zip(fut_rows[13].astype(str).str.strip(), fut_rows[9].astype(str).str.strip()))
    except Exception:
        return {}


@st.cache_data(ttl=600)
def fetch_fyers_6tf_signals(app_id: str, access_token: str, symbol: str) -> dict:
    """Fetches Fyers historical 5m & 1D candles (cached 10m) and computes 6-TF + RVOL + CVD."""
    try:
        ist = pytz.timezone("Asia/Kolkata")
        now_ist = datetime.now(ist)
        to_date = now_ist.strftime("%Y-%m-%d")
        from_date_daily = (now_ist - pd.Timedelta(days=370)).strftime("%Y-%m-%d")
        from_date_intra = (now_ist - pd.Timedelta(days=10)).strftime("%Y-%m-%d")

        proto = "https://"
        host = "api-t1." + "fyers.in"
        url = f"{proto}{host}/data/history"
        headers = {"Authorization": f"{app_id}:{access_token}"}
        fyers_sym = f"NSE:{symbol}-EQ"

        r_day = requests.get(
            url,
            headers=headers,
            params={
                "symbol": fyers_sym,
                "resolution": "D",
                "date_format": "1",
                "range_from": from_date_daily,
                "range_to": to_date,
                "cont_flag": "1",
            },
            timeout=4,
        )
        c_day = r_day.json().get("candles", []) if r_day.status_code == 200 else []
        df_daily = pd.DataFrame(c_day, columns=["ts", "open", "high", "low", "close", "volume"])
        if not df_daily.empty:
            df_daily["ts"] = pd.to_datetime(df_daily["ts"], unit="s", utc=True).dt.tz_convert(ist)
            df_daily = df_daily.sort_values("ts").set_index("ts")

        r_5m = requests.get(
            url,
            headers=headers,
            params={
                "symbol": fyers_sym,
                "resolution": "5",
                "date_format": "1",
                "range_from": from_date_intra,
                "range_to": to_date,
                "cont_flag": "1",
            },
            timeout=4,
        )
        c_5m = r_5m.json().get("candles", []) if r_5m.status_code == 200 else []
        df_5m = pd.DataFrame(c_5m, columns=["ts", "open", "high", "low", "close", "volume"])
        if not df_5m.empty:
            df_5m["ts"] = pd.to_datetime(df_5m["ts"], unit="s", utc=True).dt.tz_convert(ist)
            df_5m = df_5m.sort_values("ts").set_index("ts")

        return compute_live_signals(df_intraday=df_5m, df_daily=df_daily)
    except Exception:
        return compute_live_signals(None, None)


def fetch_fyers_data(app_id, access_token):
    symbol_to_sector = {sym: sec for sec, syms in FNO_SECTORS.items() for sym in syms}
    n500_syms = get_nifty500_symbols()
    fyers_fut_map = get_fyers_futures_map()
    rev_fyers_fut = {v: k for k, v in fyers_fut_map.items()}

    all_target_syms = list(set(list(symbol_to_sector.keys()) + n500_syms))
    fyers_stock_syms = [f"NSE:{sym}-EQ" for sym in all_target_syms]
    fyers_fut_syms = [fyers_fut_map[sym] for sym in symbol_to_sector.keys() if sym in fyers_fut_map]
    fyers_index_syms = ["NSE:NIFTY50-INDEX", "NSE:NIFTYBANK-INDEX", "NSE:NIFTY500-INDEX"]
    all_syms = list(set(fyers_index_syms + fyers_stock_syms + fyers_fut_syms))

    headers = {"Authorization": f"{app_id}:{access_token}"}
    raw_items = []
    proto = "https://"
    host = "api-t1." + "fyers.in"
    path = "/data/quotes"
    fyers_quotes_url = proto + host + path

    for i in range(0, len(all_syms), 50):
        batch = all_syms[i:i + 50]
        resp = requests.get(fyers_quotes_url, headers=headers, params={"symbols": ",".join(batch)}, timeout=10)
        if resp.status_code != 200:
            return None, None, None, {}, {}, f"Fyers HTTP Error ({resp.status_code}): {resp.text}"

        payload = resp.json()
        if payload.get("s") != "ok":
            return None, None, None, {}, {}, f"Fyers API Error: {payload.get('message', payload)}"
        raw_items.extend(payload.get("d", []))

    if "baseline_oi" not in st.session_state:
        st.session_state.baseline_oi = {}
    if "tick_cvd_tracker" not in st.session_state:
        st.session_state.tick_cvd_tracker = {}

    fut_oi_map = {}
    for item in raw_items:
        n = item.get("n", "")
        if n in rev_fyers_fut:
            sym = rev_fyers_fut[n]
            v = item.get("v", {})
            curr_oi = float(v.get("oi", 0) or 0)
            prev_oi = float(v.get("pdoi", 0) or v.get("prev_oi", 0) or 0)
            if curr_oi > 0:
                if prev_oi <= 0:
                    st.session_state.baseline_oi.setdefault(sym, curr_oi)
                    prev_oi = st.session_state.baseline_oi[sym]
                oi_pct = ((curr_oi - prev_oi) / prev_oi) * 100 if prev_oi > 0 else 0.0
                fut_oi_map[sym] = round(oi_pct, 2)

    indices_info, fno_rows, cash_rows, preopen_rows = {}, [], [], []
    n500_set = set(n500_syms)
    n500_adv, n500_dec = 0, 0

    for item in raw_items:
        n = item.get("n", "")
        if n in rev_fyers_fut:
            continue

        v = item.get("v", {})
        ltp = float(v.get("lp", 0))
        today_open = float(v.get("open_price", 0))
        day_high = float(v.get("high_price", ltp))
        day_low = float(v.get("low_price", ltp))
        prev_close = float(v.get("prev_close_price", 0))

        if n in fyers_index_syms:
            if today_open > 0 and ltp > 0:
                pts_chg = ltp - today_open
                pct_chg = (pts_chg / today_open) * 100
                label = "NIFTY 50" if "NIFTY50" in n else ("NIFTY 500" if "NIFTY500" in n else "BANK NIFTY")
                indices_info[label] = {
                    "open": round(today_open, 2),
                    "ltp": round(ltp, 2),
                    "pts_chg": round(pts_chg, 2),
                    "pct_chg": round(pct_chg, 2),
                    "direction": "🟢 BULLISH" if pts_chg > 0 else ("🔴 BEARISH" if pts_chg < 0 else "⚪ FLAT")
                }
            continue

        clean_sym = n.replace("NSE:", "").replace("-EQ", "")
        volume = int(v.get("volume", 0))
        vwap = float(v.get("atp", 0)) or ltp

        ref_pre_price = today_open if today_open > 0 else ltp
        gap_pct = ((ref_pre_price - prev_close) / prev_close) * 100 if (prev_close > 0 and ref_pre_price > 0) else 0.0
        if prev_close > 0 and ref_pre_price > 0:
            pre_val_cr = round((volume * ref_pre_price) / 1e7, 2)
            preopen_rows.append({
                "Symbol": clean_sym,
                "Segment": "F&O" if clean_sym in symbol_to_sector else "CASH",
                "Prev Close": round(prev_close, 2),
                "Pre/Open Price": round(ref_pre_price, 2),
                "Gap (%)": round(gap_pct, 2),
                "Turnover (₹ Cr)": pre_val_cr
            })

        if today_open <= 0 or ltp <= 0:
            continue

        pts_chg = ltp - today_open
        pct_chg = (pts_chg / today_open) * 100
        turnover_cr = round((volume * vwap) / 1e7, 2)

        tracker = st.session_state.tick_cvd_tracker.get(clean_sym)
        if tracker is None:
            day_rng = max(day_high - day_low, 0.05)
            init_cvd = volume * (((ltp - day_low) - (day_high - ltp)) / day_rng)
            tracker = {"last_vol": volume, "last_ltp": ltp, "cvd": init_cvd, "vol_history": [volume]}
        else:
            vol_diff = max(volume - tracker["last_vol"], 0)
            if vol_diff > 0:
                tracker["vol_history"].append(vol_diff)
                tracker["vol_history"] = tracker["vol_history"][-20:]
                if ltp > tracker["last_ltp"]:
                    tracker["cvd"] += vol_diff
                elif ltp < tracker["last_ltp"]:
                    tracker["cvd"] -= vol_diff
                else:
                    tracker["cvd"] += vol_diff if ltp >= vwap else -vol_diff
            tracker["last_vol"] = volume
            tracker["last_ltp"] = ltp
        st.session_state.tick_cvd_tracker[clean_sym] = tracker

        vol_hist = tracker["vol_history"]
        live_rvol = round(vol_hist[-1] / (sum(vol_hist) / len(vol_hist)), 2) if len(vol_hist) >= 3 and sum(vol_hist) > 0 else 1.0
        live_cvd = round(tracker["cvd"], 0)
        cvd_tag = f"BULL ↑ ({live_cvd:,.0f})" if live_cvd > 0 else (f"BEAR ↓ ({live_cvd:,.0f})" if live_cvd < 0 else "NEUTRAL (0)")

        if clean_sym in n500_set:
            if pts_chg > 0:
                n500_adv += 1
            elif pts_chg < 0:
                n500_dec += 1

        if clean_sym in symbol_to_sector:
            oi_chg_pct = fut_oi_map.get(clean_sym, 0.0)
            fno_rows.append({
                "Symbol": clean_sym,
                "Sector": symbol_to_sector[clean_sym],
                "Today's Open": round(today_open, 2),
                "Live LTP": round(ltp, 2),
                "Day High": round(day_high, 2),
                "Day Low": round(day_low, 2),
                "VWAP": round(vwap, 2),
                "Pts vs Open": round(pts_chg, 2),
                "Chg vs Open (%)": round(pct_chg, 2),
                "OI Chg (%)": oi_chg_pct,
                "Buildup": classify_oi_buildup(pct_chg, oi_chg_pct),
                "RVOL": live_rvol,
                "CVD": cvd_tag,
                "6-TF Align": "SCANNING",
                "1D|2H|1H|30m|15m|5m": "-",
                "Turnover (₹ Cr)": turnover_cr,
                "Abs_Move": max(abs(pct_chg), 0.15)
            })
        elif clean_sym in n500_set:
            cash_rows.append({
                "Symbol": clean_sym,
                "Prev Close": round(prev_close, 2),
                "Today's Open": round(today_open, 2),
                "Gap (%)": round(gap_pct, 2),
                "Live LTP": round(ltp, 2),
                "Day High": round(day_high, 2),
                "Day Low": round(day_low, 2),
                "VWAP": round(vwap, 2),
                "Chg vs Open (%)": round(pct_chg, 2),
                "RVOL": live_rvol,
                "CVD": cvd_tag,
                "6-TF Align": "SCANNING",
                "1D|2H|1H|30m|15m|5m": "-",
                 "52W Drop (%)": 99.0,
                "Banner Gate": "SCANNING",
                "Turnover (₹ Cr)": turnover_cr
            })

    df_fno = pd.DataFrame(fno_rows)
    df_cash = pd.DataFrame(cash_rows)
    df_preopen = pd.DataFrame(preopen_rows)

    _enrich_top20_6tf(
        df_fno,
        df_cash,
        fetch_fn=lambda sym: fetch_fyers_6tf_signals(app_id, access_token, sym),
        key_lookup=None,
    )

    fno_adv = int((df_fno["Pts vs Open"] > 0).sum()) if not df_fno.empty else 0
    fno_dec = int((df_fno["Pts vs Open"] < 0).sum()) if not df_fno.empty else 0
    breadth = {"fno_adv": fno_adv, "fno_dec": fno_dec, "n500_adv": n500_adv, "n500_dec": n500_dec}
    return df_fno, df_cash, df_preopen, indices_info, breadth, None


# 7B. 5-Minute Intraday Candle Fetcher & Updated Cash Entry Evaluator
def fetch_5m_intraday_candles(symbol, today_str):
    try:
        if broker.startswith("Upstox") and upstox_token:
            eq_map, _ = get_upstox_instrument_maps()
            inst_key = eq_map.get(symbol)
            if not inst_key:
                return pd.DataFrame()
            encoded_key = requests.utils.quote(inst_key, safe="")
            proto = "https://"
            host = "api." + "upstox.com"
            url = f"{proto}{host}/v2/historical-candle/intraday/{encoded_key}/1minute"
            headers = {"Accept": "application/json", "Authorization": f"Bearer {upstox_token}"}
            r = requests.get(url, headers=headers, timeout=8)
            candles = r.json().get("data", {}).get("candles", [])
            if not candles:
                return pd.DataFrame()
            df_1m = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])
            df_1m["timestamp"] = pd.to_datetime(df_1m["timestamp"])
            df_1m = df_1m.sort_values("timestamp").set_index("timestamp")
            return df_1m.resample("5min").agg({
                "open": "first",
                "high": "max",
                "low": "min",
                "close": "last",
                "volume": "sum"
            }).dropna().reset_index()

        elif not broker.startswith("Upstox"):
            f_token = st.session_state.get("fyers_daily_token", "")
            if not (fyers_app_id and f_token):
                return pd.DataFrame()
            proto = "https://"
            host = "api-t1." + "fyers.in"
            url = f"{proto}{host}/data/history"
            headers = {"Authorization": f"{fyers_app_id}:{f_token}"}
            params = {
                "symbol": f"NSE:{symbol}-EQ",
                "resolution": "5",
                "date_format": "1",
                "range_from": today_str,
                "range_to": today_str,
                "cont_flag": "1",
            }
            r = requests.get(url, headers=headers, params=params, timeout=8)
            candles = r.json().get("candles", [])
            if not candles:
                return pd.DataFrame()
            df_5m = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume"])
            df_5m["timestamp"] = pd.to_datetime(df_5m["timestamp"], unit="s")
            return df_5m.sort_values("timestamp").reset_index(drop=True)
    except Exception:
        pass
    return pd.DataFrame()


def check_updated_cash_5m_setup(df_5m, banner_gate_ready: bool = False):
    if not banner_gate_ready or df_5m is None or len(df_5m) < 5:
        return None

    df = df_5m.copy()
    df["ema9"] = df["close"].ewm(span=9, adjust=False).mean()
    df["ema20"] = df["close"].ewm(span=20, adjust=False).mean()
    df["tp"] = (df["high"] + df["low"] + df["close"]) / 3.0
    df["vwap"] = (df["tp"] * df["volume"]).cumsum() / df["volume"].cumsum()
    df["turnover"] = df["close"] * df["volume"]

    impulse = df.iloc[-4]
    pullback = df.iloc[-3]
    breakout = df.iloc[-2]
    live_candle = df.iloc[-1]

    # Impulse green -> Pullback red (allowed below VWAP) -> Breakout green
    if not (impulse["close"] > impulse["open"] and pullback["close"] < pullback["open"] and breakout["close"] > breakout["open"]):
        return None

    # Breakout candle must reclaim and close ABOVE VWAP, 5m 9 EMA, and 5m 20 EMA
    reclaim_and_trend = (
        breakout["close"] > breakout["vwap"]
        and breakout["close"] > breakout["ema9"]
        and breakout["close"] > breakout["ema20"]
    )
    vol_valid = (
        pullback["volume"] < impulse["volume"]
        and breakout["volume"] > pullback["volume"]
        and breakout["turnover"] >= 2_500_000
    )
    close_confirmed = breakout["close"] > pullback["high"]

    if not (reclaim_and_trend and vol_valid and close_confirmed):
        return None

    entry_px = float(live_candle["open"])
    sl_px = float(pullback["low"])
    if entry_px <= sl_px:
        return None

    return {
        "entry": round(entry_px, 2),
        "sl": round(sl_px, 2),
        "breakout_vol": int(breakout["volume"]),
        "pullback_vol": int(pullback["volume"]),
    }



# 8. Sector Strengthening & Weakening Engine
if "sector_history" not in st.session_state:
    st.session_state.sector_history = []


def compute_sector_momentum(sector_df, lookback_minutes=15, threshold=0.12):
    now = time.time()
    curr_map = dict(zip(sector_df["Sector"], sector_df["Avg_Chg"]))

    if not st.session_state.sector_history or (now - st.session_state.sector_history[-1][0] >= 30):
        st.session_state.sector_history.append((now, curr_map))
        st.session_state.sector_history = [
            snap for snap in st.session_state.sector_history if now - snap[0] <= 7200
        ]

    target_time = now - (lookback_minutes * 60)
    past_map = min(st.session_state.sector_history, key=lambda x: abs(x[0] - target_time))[1]

    deltas, regimes = [], []
    for _, row in sector_df.iterrows():
        sec = row["Sector"]
        avg_chg = row["Avg_Chg"]
        delta = round(avg_chg - past_map.get(sec, avg_chg), 2)
        deltas.append(delta)

        if avg_chg > 0 and delta >= threshold:
            regimes.append("🟢 Bullish Acceleration")
        elif avg_chg > 0 and delta <= -threshold:
            regimes.append("🟡 Profit Booking")
        elif avg_chg < 0 and delta <= -threshold:
            regimes.append("🔴 Bearish Breakdown")
        elif avg_chg < 0 and delta >= threshold:
            regimes.append("🔵 Short Covering")
        else:
            regimes.append("⚪ Sideways / Steady")

    sector_df["Delta %"] = deltas
    sector_df["Sector Regime"] = regimes
    return sector_df


# 9. Automated Entry Trigger + 2-Trades/Day Cap + Live Outcome Tracker (Long & Short F&O + Cash)
def process_auto_triggers_and_tracking(df_fno, df_cash, df_preopen, now_ist):
    today_str = now_ist.strftime("%Y-%m-%d")
    time_str = now_ist.strftime("%H:%M:%S")
    hhmm = now_ist.hour * 100 + now_ist.minute

    df_log = load_trade_log()

    if not df_log.empty:
        str_cols = ["Date", "Trigger_Time", "Segment", "Symbol", "Direction", "Sector_Or_Tag", "Status", "Exit_Time"]
        for col in str_cols:
            if col in df_log.columns:
                df_log[col] = df_log[col].fillna("").astype(str)

        num_cols = ["Entry", "Stop_Loss", "Target", "Capital_Used", "Max_Risk_Rs", "Exit_Price", "Net_PnL_Rs", "R_Multiple"]
        for col in num_cols:
            if col in df_log.columns:
                df_log[col] = pd.to_numeric(df_log[col], errors="coerce").astype(float)

    # Step A: Update OPEN trades from today using live prices (handles both LONG and SHORT)
    if not df_log.empty:
        live_lookup = {}
        for d_src in [df_fno, df_cash]:
            if d_src is not None and not d_src.empty:
                for _, r in d_src.iterrows():
                    live_lookup[r["Symbol"]] = r

        updated = False
        for idx, row in df_log.iterrows():
            if row["Date"] == today_str and row["Status"] == "OPEN":
                sym = row["Symbol"]
                if sym not in live_lookup:
                    continue
                q = live_lookup[sym]
                ltp = float(q["Live LTP"])
                d_high = float(q["Day High"])
                d_low = float(q["Day Low"])
                entry = float(row["Entry"])
                sl = float(row["Stop_Loss"])
                tgt = float(row["Target"])
                qty = int(row["Qty"])
                direction = row["Direction"]
                risk_unit = abs(entry - sl) or 1.0

                hit_status, exit_px = None, None
                if direction == "LONG":
                    if d_low <= sl or ltp <= sl:
                        hit_status, exit_px = "SL_HIT", sl
                    elif d_high >= tgt or ltp >= tgt:
                        hit_status, exit_px = "TARGET_HIT", tgt
                else:
                    if d_high >= sl or ltp >= sl:
                        hit_status, exit_px = "SL_HIT", sl
                    elif d_low <= tgt or ltp <= tgt:
                        hit_status, exit_px = "TARGET_HIT", tgt

                if hit_status is None:
                    if cutoff_11am and hhmm >= 1100:
                        hit_status, exit_px = "11AM_EXIT", ltp
                    elif hhmm >= 1500:
                        hit_status, exit_px = "3PM_TIME_STOP", ltp

                if hit_status:
                    gross_pnl = (exit_px - entry) * qty if direction == "LONG" else (entry - exit_px) * qty
                    net_pnl = round(gross_pnl - 35.0, 2)
                    r_mult = round((exit_px - entry) / risk_unit if direction == "LONG" else (entry - exit_px) / risk_unit, 2)
                    df_log.at[idx, "Status"] = hit_status
                    df_log.at[idx, "Exit_Price"] = round(exit_px, 2)
                    df_log.at[idx, "Exit_Time"] = time_str
                    df_log.at[idx, "Net_PnL_Rs"] = net_pnl
                    df_log.at[idx, "R_Multiple"] = r_mult
                    updated = True

                    if enable_auto_alerts:
                        icon = "✅" if net_pnl > 0 else "❌"
                        msg = (
                            f"{icon} <b>TRADE CLOSED: {sym} [{direction}] ({row['Segment']})</b>\n"
                            f"Outcome: <b>{hit_status}</b> @ ₹{exit_px:.2f}\n"
                            f"Net P&L: <b>₹{net_pnl:+.2f}</b> ({r_mult:+.2f}R)"
                        )
                        send_telegram_message(tg_bot_token, tg_chat_id, msg)

        if updated:
            save_trade_log(df_log)

    # Step B: 9:08 AM - 9:14 AM Pre-Open Hotlist Telegram Summary
    if enable_auto_alerts and 908 <= hhmm <= 914 and df_preopen is not None and not df_preopen.empty:
        pre_flag_key = f"preopen_sent_{today_str}"
        if not st.session_state.get(pre_flag_key, False):
            hot_pre = df_preopen[
                (df_preopen["Gap (%)"] >= 1.5) &
                (df_preopen["Gap (%)"] <= 6.0) &
                (df_preopen["Turnover (₹ Cr)"] >= 1.0)
            ].sort_values(by="Gap (%)", ascending=False).head(5)

            if not hot_pre.empty:
                lines = ["🌅 <b>9:12 AM PRE-OPEN HOTLIST (Watch After 9:20 AM)</b>\n"]
                for _, r in hot_pre.iterrows():
                    lines.append(f"• <b>{r['Symbol']}</b> [{r['Segment']}]: {r['Gap (%)']:+.2f}% | ₹{r['Pre/Open Price']} (₹{r['Turnover (₹ Cr)']} Cr)")
                ok, _ = send_telegram_message(tg_bot_token, tg_chat_id, "\n".join(lines))
                if ok:
                    st.session_state[pre_flag_key] = True

    # Step C: New Entry Trigger Engine (9:30 AM to 11:00 AM, Max 2 Trades/Day, Long + Short F&O + Cash)
    today_trades = df_log[df_log["Date"] == today_str]
    triggered_count = len(today_trades)
    already_traded_syms = set(today_trades["Symbol"].tolist())

    if not enable_auto_alerts or triggered_count >= max_trades_per_day or not (930 <= hhmm <= 1100):
        return df_log

    candidates = []

    if df_fno is not None and not df_fno.empty and "Sector_Avg_%" in df_fno.columns:
        # 1. Bullish / Long (CE) F&O Setups
        fno_longs = df_fno[
            (df_fno["Chg vs Open (%)"] >= max(min_move_pct, 1.5)) &
            (df_fno["Live LTP"] > df_fno["VWAP"]) &
            (df_fno["Sector_Avg_%"] >= 0.4) &
            (df_fno["OI Chg (%)"] >= 1.2) &
            (df_fno["Rel_Turnover"] >= 1.2) &
            (df_fno["RVOL"] >= 1.5) &
            (df_fno["CVD"].str.contains("BULL", na=False)) &
            (~df_fno["6-TF Align"].str.contains("BEAR", na=False)) &
            (~df_fno["Symbol"].isin(already_traded_syms))
        ].sort_values(by="Chg vs Open (%)", ascending=False)

        for _, r in fno_longs.head(2).iterrows():
            entry = float(r["Live LTP"])
            raw_sl = max(float(r["VWAP"]) * 0.9985, entry * (1 - 0.0085))
            sl = round(min(raw_sl, entry * 0.995), 2)
            candidates.append({
                "Segment": "FNO_CE",
                "Symbol": r["Symbol"],
                "Direction": "LONG",
                "Tag": f"{r['Sector']} | OI {r['OI Chg (%)']:+.1f}% | RVOL {r['RVOL']}x | {r['6-TF Align']}",
                "Entry": entry,
                "Stop_Loss": sl,
                "Score": float(r["Chg vs Open (%)"]) + float(r["OI Chg (%)"]) * 0.3 + float(r["RVOL"])
            })

        # 2. Bearish / Short (PE) F&O Setups (6-TF Bearish + Short Buildup + Below VWAP + Bear CVD)
        fno_shorts = df_fno[
            (df_fno["Chg vs Open (%)"] <= -max(min_move_pct, 1.5)) &
            (df_fno["Live LTP"] < df_fno["VWAP"]) &
            (df_fno["Sector_Avg_%"] <= -0.4) &
            (df_fno["OI Chg (%)"] >= 1.2) &
            (df_fno["Rel_Turnover"] >= 1.2) &
            (df_fno["RVOL"] >= 1.5) &
            (df_fno["CVD"].str.contains("BEAR", na=False)) &
            (~df_fno["6-TF Align"].str.contains("BULL", na=False)) &
            (~df_fno["Symbol"].isin(already_traded_syms))
        ].sort_values(by="Chg vs Open (%)", ascending=True)

        for _, r in fno_shorts.head(2).iterrows():
            entry = float(r["Live LTP"])
            raw_sl = min(float(r["VWAP"]) * 1.0015, entry * (1 + 0.0085))
            sl = round(max(raw_sl, entry * 1.005), 2)
            candidates.append({
                "Segment": "FNO_PE",
                "Symbol": r["Symbol"],
                "Direction": "SHORT",
                "Tag": f"{r['Sector']} | OI {r['OI Chg (%)']:+.1f}% | RVOL {r['RVOL']}x | {r['6-TF Align']}",
                "Entry": entry,
                "Stop_Loss": sl,
                "Score": abs(float(r["Chg vs Open (%)"])) + float(r["OI Chg (%)"]) * 0.3 + float(r["RVOL"])
            })

                })

    if df_cash is not None and not df_cash.empty:
        preopen_syms = set()
        if df_preopen is not None and not df_preopen.empty:
            preopen_syms = set(
                df_preopen[
                    (df_preopen["Gap (%)"] > 0.0) & (df_preopen["Gap (%)"] <= 3.0)
                ]["Symbol"].tolist()
            )

        top10_cash_pool = df_cash[
            (df_cash["Live LTP"] > 150.0) &
            (df_cash["Gap (%)"] > 0.0) &
            (df_cash["Gap (%)"] <= 3.0) &
            (df_cash["Live LTP"] > df_cash["VWAP"]) &
            (df_cash["Turnover (₹ Cr)"] >= 5.0) &
            (df_cash["Banner Gate"] == "✅ READY") &
            (~df_cash["Symbol"].isin(already_traded_syms))
        ].copy()

        if not top10_cash_pool.empty:
            top10_cash_pool["PreOpen_Pref"] = np.where(top10_cash_pool["Symbol"].isin(preopen_syms), 1, 2)
            top10_cash_pool = top10_cash_pool.sort_values(
                by=["PreOpen_Pref", "Chg vs Open (%)"], ascending=[True, False]
            ).head(10)

            for _, r in top10_cash_pool.iterrows():
                df_5m = fetch_5m_intraday_candles(r["Symbol"], today_str)
                setup = check_updated_cash_5m_setup(df_5m, banner_gate_ready=True)
                if setup:
                    pref_bonus = 3.0 if r["PreOpen_Pref"] == 1 else 0.0
                    pref_label = "Pre-Open T1" if r["PreOpen_Pref"] == 1 else "Regular T2"
                    candidates.append({
                        "Segment": "CASH_5M_PB",
                        "Symbol": r["Symbol"],
                        "Direction": "LONG",
                        "Tag": f"{pref_label} | Gap +{r['Gap (%)']:.1f}% | 52W -{r['52W Drop (%)']:.1f}% | {r['6-TF Align']} | 5m PB",
                        "Entry": setup["entry"],
                        "Stop_Loss": setup["sl"],
                        "Score": float(r["Chg vs Open (%)"]) + 5.0 + pref_bonus + float(r["RVOL"])
                    })

    candidates = sorted(candidates, key=lambda x: x["Score"], reverse=True)


    for cand in candidates:
        if triggered_count >= max_trades_per_day:
            break
        if cand["Symbol"] in already_traded_syms:
            continue

        entry = cand["Entry"]
        sl = cand["Stop_Loss"]
        direction = cand["Direction"]

        if direction == "LONG":
            risk_per_share = max(entry - sl, entry * 0.003)
            tgt = round(entry + (2.0 * risk_per_share), 2)
            sl_pct_str = f"-{((entry - sl)/entry)*100:.2f}%"
            tgt_pct_str = f"+{((tgt - entry)/entry)*100:.2f}%"
            dir_badge = "🟢 LONG / CE"
        else:
            risk_per_share = max(sl - entry, entry * 0.003)
            tgt = round(entry - (2.0 * risk_per_share), 2)
            sl_pct_str = f"+{((sl - entry)/entry)*100:.2f}%"
            tgt_pct_str = f"-{((entry - tgt)/entry)*100:.2f}%"
            dir_badge = "🔴 SHORT / PE"

        qty_by_risk = int(risk_per_trade_rs // risk_per_share)
        leverage = 1.0 if cand["Segment"] == "CASH_5M_PB" else 5.0
        max_pos_value = capital_rs * (1.0 if cand["Segment"] == "CASH_5M_PB" else 2.2)
        qty_by_margin = int(max_pos_value // entry)
        qty = max(1, min(qty_by_risk, qty_by_margin))
        cap_used = round((qty * entry) / leverage, 2)
        actual_risk = round(qty * risk_per_share, 2)

        new_row = pd.DataFrame([{
            "Date": today_str,
            "Trigger_Time": time_str,
            "Segment": cand["Segment"],
            "Symbol": cand["Symbol"],
            "Direction": direction,
            "Sector_Or_Tag": cand["Tag"],
            "Entry": round(entry, 2),
            "Stop_Loss": sl,
            "Target": tgt,
            "Qty": qty,
            "Capital_Used": cap_used,
            "Max_Risk_Rs": actual_risk,
            "Status": "OPEN",
            "Exit_Price": 0.0,
            "Exit_Time": "",
            "Net_PnL_Rs": 0.0,
            "R_Multiple": 0.0
        }])

        df_log = pd.concat([df_log, new_row], ignore_index=True)
        save_trade_log(df_log)
        triggered_count += 1
        already_traded_syms.add(cand["Symbol"])

        alert_msg = (
            f"🚨 <b>TRADE #{triggered_count}/{max_trades_per_day}: {cand['Symbol']} [{dir_badge}]</b>\n"
            f"Setup: {cand['Tag']}\n"
            f"Entry: <b>₹{entry:.2f}</b>\n"
            f"Initial SL: <b>₹{sl:.2f}</b> ({sl_pct_str})\n"
            f"Target 1 (50% @ 1:2 RR): <b>₹{tgt:.2f}</b> ({tgt_pct_str})\n"
            f"Trail Remainder: 5m Close vs 20 EMA (Hard Exit 3:00 PM)\n"
            f"Qty: <b>{qty} shares</b> (Risk: ₹{actual_risk:.0f} | Capital: ~₹{cap_used:,.0f})"
        )
        send_telegram_message(tg_bot_token, tg_chat_id, alert_msg)

    return df_log


# 10. Execute Selected Broker Feed
df, df_cash, df_preopen, indices_info, breadth, error_msg = None, None, None, {}, {}, None

if broker.startswith("Upstox"):
    if not upstox_token:
        st.warning("👈 Open the sidebar and enter your **Upstox Access / Analytics Token**.")
    else:
        with st.spinner("Fetching live Upstox F&O + Nifty 500 Cash quotes..."):
            df, df_cash, df_preopen, indices_info, breadth, error_msg = fetch_upstox_data(upstox_token)
else:
    f_token = st.session_state.get("fyers_daily_token", "")
    if not (fyers_app_id and f_token):
        st.warning("👈 Open the sidebar and complete the **3-step Fyers Daily Login**.")
    else:
        with st.spinner("Fetching live Fyers F&O + Nifty 500 Cash quotes..."):
            df, df_cash, df_preopen, indices_info, breadth, error_msg = fetch_fyers_data(fyers_app_id, f_token)

# 11. Render Dashboard
if error_msg:
    st.error(error_msg)
elif df is not None and not df.empty:
    ist = pytz.timezone("Asia/Kolkata")
    now_ist = datetime.now(ist)
    active_source = "Upstox" if broker.startswith("Upstox") else "Fyers"
    st.caption(f"🟢 Live via **{active_source}** • Auto-refresh: 60s • Updated: {now_ist.strftime('%d %b %Y, %I:%M:%S %p IST')} • Measured vs Today's 9:15 AM Open")

    b1, b2, b3, b4 = st.columns(4)
    if "NIFTY 50" in indices_info:
        n = indices_info["NIFTY 50"]
        b1.metric(f"NIFTY 50 • {n['direction']}", f"{n['ltp']:,.2f}", f"{n['pts_chg']:+.2f} ({n['pct_chg']:+.2f}%)")
    if "BANK NIFTY" in indices_info:
        bn = indices_info["BANK NIFTY"]
        b2.metric(f"BANK NIFTY • {bn['direction']}", f"{bn['ltp']:,.2f}", f"{bn['pts_chg']:+.2f} ({bn['pct_chg']:+.2f}%)")

    fno_adv, fno_dec = breadth.get("fno_adv", 0), breadth.get("fno_dec", 0)
    fno_bias = "🟢 Bullish" if fno_adv > fno_dec else ("🔴 Bearish" if fno_dec > fno_adv else "⚪ Neutral")
    b3.metric(f"F&O BASKET ADV/DEC • {fno_bias}", f"🟢 {fno_adv}  |  🔴 {fno_dec}", f"Net {fno_adv - fno_dec:+d}", delta_color="off")

    n500_adv, n500_dec = breadth.get("n500_adv", 0), breadth.get("n500_dec", 0)
    n500_bias = "🟢 Bullish" if n500_adv > n500_dec else ("🔴 Bearish" if n500_dec > n500_adv else "⚪ Neutral")
    n500_idx_txt = f" ({indices_info['NIFTY 500']['pct_chg']:+.2f}%)" if "NIFTY 500" in indices_info else ""
    b4.metric(f"NIFTY 500 ADV/DEC{n500_idx_txt}", f"🟢 {n500_adv}  |  🔴 {n500_dec}", f"{n500_bias} • Net {n500_adv - n500_dec:+d}", delta_color="off")

    sector_summary = df.groupby("Sector").agg(
        Avg_Chg=("Chg vs Open (%)", "mean"),
        Total_Turnover=("Turnover (₹ Cr)", "sum"),
        Advances=("Pts vs Open", lambda x: (x > 0).sum()),
        Declines=("Pts vs Open", lambda x: (x < 0).sum())
    ).reset_index()
    sector_summary["Avg_Chg"] = sector_summary["Avg_Chg"].round(2)
    sector_summary["Total_Turnover"] = sector_summary["Total_Turnover"].round(1)
    sector_summary = compute_sector_momentum(sector_summary, lookback_minutes=lookback_mins)
    sector_summary = sector_summary.sort_values(by="Avg_Chg", ascending=False)

    sector_regime_map = dict(zip(sector_summary["Sector"], sector_summary["Sector Regime"]))
    sector_avg_map = dict(zip(sector_summary["Sector"], sector_summary["Avg_Chg"]))

    df["Sector_Avg_Turnover"] = df.groupby("Sector")["Turnover (₹ Cr)"].transform("mean").replace(0, 1)
    df["Rel_Turnover"] = (df["Turnover (₹ Cr)"] / df["Sector_Avg_Turnover"]).round(2)
    df["Sector_Regime"] = df["Sector"].map(sector_regime_map)
    df["Sector_Avg_%"] = df["Sector"].map(sector_avg_map)

    df_trade_log = process_auto_triggers_and_tracking(df, df_cash, df_preopen, now_ist)

    tab_scanner, tab_cash_pre, tab_tracker = st.tabs([
        "📊 F&O Momentum & Heatmap",
        "🚀 Cash Top 5 Gainers & 9:12 Pre-Open",
        "🧪 10-Day Forward-Test Log (Max 2/Day)"
    ])

    # ==================== TAB 1: F&O SCANNER & HEATMAP ====================
    with tab_scanner:
        st.subheader(f"🏆 Sector Strengthening & Weakening Matrix ({lookback_mins}m Momentum Delta)")
        display_sec = sector_summary[["Sector", "Sector Regime", "Avg_Chg", "Delta %", "Advances", "Declines", "Total_Turnover"]].copy()
        display_sec.columns = ["Sector", "Sector Regime", "Avg vs Open (%)", f"{lookback_mins}m Delta (%)", "Adv (🟢)", "Dec (🔴)", "Turnover (₹ Cr)"]
        st.dataframe(display_sec, use_container_width=True, hide_index=True)

        st.divider()
        st.subheader("🎯 Big-Player F&O Momentum Scanner (Futures OI + RVOL + CVD + 6-TF Sync)")

        call_candidates = df[
            (df["Chg vs Open (%)"] >= min_move_pct) &
            (df["Live LTP"] > df["VWAP"]) &
            (df["Sector_Avg_%"] > 0) &
            (df["Rel_Turnover"] >= 1.1)
        ].copy()
        call_candidates["Momentum Score"] = (
            (call_candidates["Chg vs Open (%)"] * call_candidates["Rel_Turnover"]) +
            (call_candidates["OI Chg (%)"].clip(lower=0) * 0.25) +
            (call_candidates["RVOL"] * 0.5)
        ).round(2)
        call_candidates = call_candidates.sort_values(by="Momentum Score", ascending=False).head(6)

        put_candidates = df[
            (df["Chg vs Open (%)"] <= -min_move_pct) &
            (df["Live LTP"] < df["VWAP"]) &
            (df["Sector_Avg_%"] < 0) &
            (df["Rel_Turnover"] >= 1.1)
        ].copy()
        put_candidates["Momentum Score"] = (
            (put_candidates["Chg vs Open (%)"].abs() * put_candidates["Rel_Turnover"]) +
            (put_candidates["OI Chg (%)"].clip(lower=0) * 0.25) +
            (put_candidates["RVOL"] * 0.5)
        ).round(2)
        put_candidates = put_candidates.sort_values(by="Momentum Score", ascending=False).head(6)

        opt_col1, opt_col2 = st.columns(2)
        with opt_col1:
            st.markdown("#### 🟢 High-Momentum BULLISH (Long / CE) Candidates")
            if call_candidates.empty:
                st.info("No stocks currently meet all Bullish momentum + sector alignment filters.")
            else:
                ce_table = call_candidates[
                    ["Symbol", "Sector", "Live LTP", "VWAP", "Chg vs Open (%)", "OI Chg (%)", "Buildup", "RVOL", "CVD", "6-TF Align", "1D|2H|1H|30m|15m|5m", "Momentum Score"]
                ].copy()
                ce_table.columns = ["Symbol", "Sector", "LTP", "VWAP", "Chg (%)", "OI Chg (%)", "Buildup", "RVOL", "CVD", "6-TF", "1D|2H|1H|30m|15m|5m", "Score"]
                st.dataframe(ce_table, use_container_width=True, hide_index=True)

        with opt_col2:
            st.markdown("#### 🔴 High-Momentum BEARISH (Short / PE) Candidates")
            if put_candidates.empty:
                st.info("No stocks currently meet all Bearish momentum + sector alignment filters.")
            else:
                pe_table = put_candidates[
                    ["Symbol", "Sector", "Live LTP", "VWAP", "Chg vs Open (%)", "OI Chg (%)", "Buildup", "RVOL", "CVD", "6-TF Align", "1D|2H|1H|30m|15m|5m", "Momentum Score"]
                ].copy()
                pe_table.columns = ["Symbol", "Sector", "LTP", "VWAP", "Chg (%)", "OI Chg (%)", "Buildup", "RVOL", "CVD", "6-TF", "1D|2H|1H|30m|15m|5m", "Score"]
                st.dataframe(pe_table, use_container_width=True, hide_index=True)

        all_flagged = pd.concat([call_candidates, put_candidates])["Symbol"].unique().tolist()
        launcher_symbols = all_flagged if all_flagged else df.sort_values(by="Chg vs Open (%)", ascending=False)["Symbol"].tolist()
        l1, l2, l3 = st.columns([2, 1, 1])
        with l1:
            launch_sym = st.selectbox("⚡ Quick-Launch Chart in External Tab:", launcher_symbols)
        with l2:
            st.write("")
            fyers_url = "https://" + f"trade.fyers.in/?symbol=NSE:{launch_sym}-EQ"
            st.link_button("📊 Open in Fyers", fyers_url, use_container_width=True)
        with l3:
            st.write("")
            tv_url = "https://" + f"www.tradingview.com/chart/?symbol=NSE:{launch_sym.replace('-', '_')}"
            st.link_button("🌐 Open in TradingView", tv_url, use_container_width=True)

        st.divider()

        filter_col1, filter_col2 = st.columns([2, 1])
        with filter_col1:
            sector_options = ["All Sectors"] + list(FNO_SECTORS.keys())
            selected_sector = st.selectbox("🔍 Filter Gainers/Losers & Heatmap by Sector:", sector_options, index=0)

        filtered_df = df.copy() if selected_sector == "All Sectors" else df[df["Sector"] == selected_sector].copy()

        with filter_col2:
            avg_sec_move = filtered_df["Chg vs Open (%)"].mean()
            st.metric(f"{selected_sector} Avg Move", f"{avg_sec_move:+.2f}%", f"{len(filtered_df)} Stocks")

        gainer_col, loser_col = st.columns(2)
        with gainer_col:
            st.subheader(f"🚀 Top 5 F&O Gainers ({selected_sector})")
            top_5_gainers = filtered_df.sort_values(by="Chg vs Open (%)", ascending=False).head(5)[
                ["Symbol", "Sector", "Live LTP", "Chg vs Open (%)", "OI Chg (%)", "Buildup", "RVOL", "CVD", "6-TF Align"]
            ].reset_index(drop=True)
            st.dataframe(top_5_gainers, use_container_width=True, hide_index=True)

        with loser_col:
            st.subheader(f"🔻 Top 5 F&O Losers ({selected_sector})")
            top_5_losers = filtered_df.sort_values(by="Chg vs Open (%)", ascending=True).head(5)[
                ["Symbol", "Sector", "Live LTP", "Chg vs Open (%)", "OI Chg (%)", "Buildup", "RVOL", "CVD", "6-TF Align"]
            ].reset_index(drop=True)
            st.dataframe(top_5_losers, use_container_width=True, hide_index=True)

        st.divider()

        st.subheader(f"🗺️ NSE F&O Heatmap — {selected_sector} (vs Today's Open)")
        treemap_path = [px.Constant("NSE F&O"), "Sector", "Symbol"] if selected_sector == "All Sectors" else [px.Constant(selected_sector), "Symbol"]

        fig = px.treemap(
            filtered_df,
            path=treemap_path,
            values="Abs_Move",
            color="Chg vs Open (%)",
            color_continuous_scale=["#8B0000", "#FF4B4B", "#262730", "#00C853", "#006400"],
            color_continuous_midpoint=0,
            custom_data=["Today's Open", "Live LTP", "VWAP", "Chg vs Open (%)", "OI Chg (%)", "Buildup", "RVOL", "6-TF Align"]
        )
        fig.update_traces(
            texttemplate="<b>%{label}</b><br>%{customdata[3]:+.2f}% | OI %{customdata[4]:+.1f}%",
            hovertemplate="<b>%{label}</b><br>Open: ₹%{customdata[0]}<br>LTP: ₹%{customdata[1]}<br>VWAP: ₹%{customdata[2]}<br>Chg: %{customdata[3]:+.2f}%<br>Futures OI Chg: %{customdata[4]:+.2f}% (%{customdata[5]})<br>RVOL: %{customdata[6]}x | 6-TF: %{customdata[7]}<extra></extra>",
            textfont_size=13
        )
        fig.update_layout(margin=dict(t=10, l=5, r=5, b=5), height=520)
        st.plotly_chart(fig, use_container_width=True)

    # ==================== TAB 2: CASH TOP 5 GAINERS & PRE-OPEN HOTLIST ====================
    with tab_cash_pre:
        c1, c2 = st.columns(2)
        with c1:
            st.subheader("🚀 Nifty 500 Cash Top 5 Gainers (≤ 3.0% Gap + 5m Pullback Watchlist)")
            st.caption("Filtered for 0% to +3.0% opening gap-up, above VWAP, and ₹5 Cr+ turnover. Auto-triggers on 5m confirmed pullback breakout (9:30–11:00 AM).")
            if df_cash is None or df_cash.empty:
                st.info("Waiting for Nifty 500 cash market data...")
            else:
                cash_filtered = df_cash[
                    (df_cash["Gap (%)"] > 0.0) &
                    (df_cash["Gap (%)"] <= 3.0) &
                    (df_cash["Live LTP"] > df_cash["VWAP"]) &
                    (df_cash["Turnover (₹ Cr)"] >= 5.0)
                ].sort_values(by="Chg vs Open (%)", ascending=False).head(5)

                if cash_filtered.empty:
                    st.info("No Nifty 500 cash stocks currently meet the ≤3.0% gap-up, above-VWAP & ₹5 Cr liquidity filter.")
                else:
                    st.dataframe(
                        cash_filtered[["Symbol", "Gap (%)", "Live LTP", "VWAP", "Chg vs Open (%)", "RVOL", "CVD", "6-TF Align", "1D|2H|1H|30m|15m|5m", "Turnover (₹ Cr)"]],
                        use_container_width=True,
                        hide_index=True
                    )

        with c2:
            st.subheader("🌅 Pre-Open / Opening Gap Hotlist (vs Prev Close)")
            st.caption("Captures +1.5% to +6.0% gap-ups with strong volume (best checked between 9:10 AM – 9:25 AM).")
            if df_preopen is None or df_preopen.empty:
                st.info("No pre-open data available yet.")
            else:
                pre_top = df_preopen[
                    (df_preopen["Gap (%)"] >= 1.5) &
                    (df_preopen["Gap (%)"] <= 6.0) &
                    (df_preopen["Turnover (₹ Cr)"] >= 1.0)
                ].sort_values(by="Gap (%)", ascending=False).head(8)

                if pre_top.empty:
                    st.info("No stocks currently showing +1.5% to +6.0% gap with ₹1 Cr+ turnover.")
                else:
                    st.dataframe(pre_top, use_container_width=True, hide_index=True)

    # ==================== TAB 3: 10-DAY FORWARD-TEST SCORECARD & LOG ====================
    with tab_tracker:
        st.subheader(f"🧪 Forward-Test Scorecard (₹{capital_rs:,} Capital | ₹{risk_per_trade_rs}/Trade Risk | Max {max_trades_per_day}/Day)")
        today_str = now_ist.strftime("%Y-%m-%d")
        today_count = len(df_trade_log[df_trade_log["Date"] == today_str]) if not df_trade_log.empty else 0

        if df_trade_log.empty:
            st.info(f"No trades triggered yet. Auto-trigger window is **9:30 AM – 11:00 AM IST** (Today: {today_count}/{max_trades_per_day} trades).")
        else:
            closed_df = df_trade_log[df_trade_log["Status"] != "OPEN"].copy()
            total_trades = len(df_trade_log)
            wins = int((closed_df["Net_PnL_Rs"].astype(float) > 0).sum()) if not closed_df.empty else 0
            losses = int((closed_df["Net_PnL_Rs"].astype(float) < 0).sum()) if not closed_df.empty else 0
            win_rate = round((wins / len(closed_df)) * 100, 1) if not closed_df.empty else 0.0
            net_pnl_total = round(closed_df["Net_PnL_Rs"].astype(float).sum(), 2) if not closed_df.empty else 0.0
            net_r_total = round(closed_df["R_Multiple"].astype(float).sum(), 2) if not closed_df.empty else 0.0

            m1, m2, m3, m4, m5 = st.columns(5)
            m1.metric("Today's Triggers", f"{today_count} / {max_trades_per_day}")
            m2.metric("Total Signals Logged", f"{total_trades} (Closed: {len(closed_df)})")
            m3.metric("Win Rate", f"{win_rate}%", f"{wins}W / {losses}L")
            m4.metric("Net R-Multiple", f"{net_r_total:+.2f}R")
            m5.metric("Net P&L (After Fees)", f"₹{net_pnl_total:+,.2f}")

            st.dataframe(df_trade_log.iloc[::-1], use_container_width=True, hide_index=True)

            dl_col1, dl_col2 = st.columns([1, 3])
            with dl_col1:
                st.download_button(
                    "⬇️ Download trade_log.csv",
                    data=df_trade_log.to_csv(index=False).encode("utf-8"),
                    file_name="trade_log.csv",
                    mime="text/csv",
                    use_container_width=True
                )

import os
import time
import hashlib
from datetime import datetime
from io import StringIO
from urllib.parse import urlparse, parse_qs

import pandas as pd
import plotly.express as px
import pytz
import requests
import streamlit as st
from streamlit_autorefresh import st_autorefresh

# 1. Page Configuration & 60-Second Auto-Refresh
st.set_page_config(page_title="NSE F&O + Cash Momentum Scanner", layout="wide")
st_autorefresh(interval=60_000, key="dual_broker_fno_cash_dashboard_v12")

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

# 6. Data Fetcher: Upstox (F&O + Nifty 500 Cash + Pre-Open)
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
        if prev_close > 0 and ref_pre_price > 0:
            gap_pct = ((ref_pre_price - prev_close) / prev_close) * 100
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
                "Turnover (₹ Cr)": turnover_cr,
                "Abs_Move": max(abs(pct_chg), 0.15)
            })
        elif symbol in n500_set:
            cash_rows.append({
                "Symbol": symbol,
                "Today's Open": round(today_open, 2),
                "Live LTP": round(ltp, 2),
                "Day High": round(day_high, 2),
                "Day Low": round(day_low, 2),
                "VWAP": round(vwap, 2),
                "Chg vs Open (%)": round(pct_chg, 2),
                "Turnover (₹ Cr)": turnover_cr
            })

    df_fno = pd.DataFrame(fno_rows)
    df_cash = pd.DataFrame(cash_rows)
    df_preopen = pd.DataFrame(preopen_rows)
    fno_adv = int((df_fno["Pts vs Open"] > 0).sum()) if not df_fno.empty else 0
    fno_dec = int((df_fno["Pts vs Open"] < 0).sum()) if not df_fno.empty else 0
    breadth = {"fno_adv": fno_adv, "fno_dec": fno_dec, "n500_adv": n500_adv, "n500_dec": n500_dec}
    return df_fno, df_cash, df_preopen, indices_info, breadth, None
# 7. Cache Fyers Near-Month Futures Map & Data Fetcher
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
        if prev_close > 0 and ref_pre_price > 0:
            gap_pct = ((ref_pre_price - prev_close) / prev_close) * 100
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
                "Turnover (₹ Cr)": turnover_cr,
                "Abs_Move": max(abs(pct_chg), 0.15)
            })
        elif clean_sym in n500_set:
            cash_rows.append({
                "Symbol": clean_sym,
                "Today's Open": round(today_open, 2),
                "Live LTP": round(ltp, 2),
                "Day High": round(day_high, 2),
                "Day Low": round(day_low, 2),
                "VWAP": round(vwap, 2),
                "Chg vs Open (%)": round(pct_chg, 2),
                "Turnover (₹ Cr)": turnover_cr
            })

    df_fno = pd.DataFrame(fno_rows)
    df_cash = pd.DataFrame(cash_rows)
    df_preopen = pd.DataFrame(preopen_rows)
    fno_adv = int((df_fno["Pts vs Open"] > 0).sum()) if not df_fno.empty else 0
    fno_dec = int((df_fno["Pts vs Open"] < 0).sum()) if not df_fno.empty else 0
    breadth = {"fno_adv": fno_adv, "fno_dec": fno_dec, "n500_adv": n500_adv, "n500_dec": n500_dec}
    return df_fno, df_cash, df_preopen, indices_info, breadth, None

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
# 9. Automated Entry Trigger + 2-Trades/Day Cap + Live Outcome Tracker
def process_auto_triggers_and_tracking(df_fno, df_cash, df_preopen, now_ist):
    today_str = now_ist.strftime("%Y-%m-%d")
    time_str = now_ist.strftime("%H:%M:%S")
    hhmm = now_ist.hour * 100 + now_ist.minute

    df_log = load_trade_log()

    # Step A: Update OPEN trades from today using live prices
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
                    elif hhmm >= 1515:
                        hit_status, exit_px = "EOD_EXIT", ltp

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
                            f"{icon} <b>TRADE CLOSED: {sym} ({row['Segment']})</b>\n"
                            f"Outcome: <b>{hit_status}</b> @ ₹{exit_px:.2f}\n"
                            f"Net P&L: <b>₹{net_pnl:+.2f}</b> ({r_mult:+.2f}R)"
                        )
                        send_telegram_message(tg_bot_token, tg_chat_id, msg)

        if updated:
            save_trade_log(df_log)

    # Step B: 9:08 AM - 9:14 AM Pre-Open Hotlist Telegram Summary (Once per day)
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

    # Step C: New Entry Trigger Engine (9:20 AM to 10:45 AM, Max 2 Trades/Day)
    today_trades = df_log[df_log["Date"] == today_str]
    triggered_count = len(today_trades)
    already_traded_syms = set(today_trades["Symbol"].tolist())

    if not enable_auto_alerts or triggered_count >= max_trades_per_day or not (920 <= hhmm <= 1045):
        return df_log

    candidates = []

    if df_fno is not None and not df_fno.empty and "Sector_Avg_%" in df_fno.columns:
        fno_longs = df_fno[
            (df_fno["Chg vs Open (%)"] >= max(min_move_pct, 1.5)) &
            (df_fno["Live LTP"] > df_fno["VWAP"]) &
            (df_fno["Sector_Avg_%"] >= 0.4) &
            (df_fno["OI Chg (%)"] >= 1.2) &
            (df_fno["Rel_Turnover"] >= 1.2) &
            (~df_fno["Symbol"].isin(already_traded_syms))
        ].sort_values(by="Chg vs Open (%)", ascending=False)

        for _, r in fno_longs.head(2).iterrows():
            candidates.append({
                "Segment": "FNO",
                "Symbol": r["Symbol"],
                "Direction": "LONG",
                "Tag": f"{r['Sector']} | OI {r['OI Chg (%)']:+.1f}%",
                "Entry": float(r["Live LTP"]),
                "VWAP": float(r["VWAP"]),
                "Score": float(r["Chg vs Open (%)"]) + float(r["OI Chg (%)"]) * 0.3
            })

    if df_cash is not None and not df_cash.empty:
        cash_longs = df_cash[
            (df_cash["Chg vs Open (%)"] >= 2.8) &
            (df_cash["Chg vs Open (%)"] <= 6.5) &
            (df_cash["Live LTP"] > df_cash["VWAP"]) &
            (df_cash["Turnover (₹ Cr)"] >= 20.0) &
            (~df_cash["Symbol"].isin(already_traded_syms))
        ].sort_values(by="Chg vs Open (%)", ascending=False)

        for _, r in cash_longs.head(2).iterrows():
            candidates.append({
                "Segment": "CASH_RUNNER",
                "Symbol": r["Symbol"],
                "Direction": "LONG",
                "Tag": f"Cash +{r['Chg vs Open (%)']:.1f}% | ₹{r['Turnover (₹ Cr)']}Cr",
                "Entry": float(r["Live LTP"]),
                "VWAP": float(r["VWAP"]),
                "Score": float(r["Chg vs Open (%)"])
            })

    candidates = sorted(candidates, key=lambda x: x["Score"], reverse=True)

    for cand in candidates:
        if triggered_count >= max_trades_per_day:
            break
        if cand["Symbol"] in already_traded_syms:
            continue

        entry = cand["Entry"]
        max_sl_pct = 0.011 if cand["Segment"] == "CASH_RUNNER" else 0.0085
        raw_sl = max(cand["VWAP"] * 0.9985, entry * (1 - max_sl_pct))
        sl = round(min(raw_sl, entry * 0.995), 2)
        risk_per_share = max(entry - sl, entry * 0.005)
        tgt = round(entry + (2.0 * risk_per_share), 2)

        qty_by_risk = int(risk_per_trade_rs // risk_per_share)
        max_pos_value = capital_rs * 2.2
        qty_by_margin = int(max_pos_value // entry)
        qty = max(1, min(qty_by_risk, qty_by_margin))
        cap_used = round((qty * entry) / 5.0, 2)
        actual_risk = round(qty * risk_per_share, 2)

        new_row = pd.DataFrame([{
            "Date": today_str,
            "Trigger_Time": time_str,
            "Segment": cand["Segment"],
            "Symbol": cand["Symbol"],
            "Direction": cand["Direction"],
            "Sector_Or_Tag": cand["Tag"],
            "Entry": round(entry, 2),
            "Stop_Loss": sl,
            "Target": tgt,
            "Qty": qty,
            "Capital_Used": cap_used,
            "Max_Risk_Rs": actual_risk,
            "Status": "OPEN",
            "Exit_Price": "",
            "Exit_Time": "",
            "Net_PnL_Rs": 0.0,
            "R_Multiple": 0.0
        }])

        df_log = pd.concat([df_log, new_row], ignore_index=True)
        save_trade_log(df_log)
        triggered_count += 1
        already_traded_syms.add(cand["Symbol"])

        alert_msg = (
            f"🚨 <b>TRADE #{triggered_count}/{max_trades_per_day}: {cand['Symbol']} ({cand['Segment']})</b>\n"
            f"Setup: {cand['Tag']}\n"
            f"Entry: <b>₹{entry:.2f}</b>\n"
            f"Stop-Loss: <b>₹{sl:.2f}</b> (-{((entry - sl)/entry)*100:.2f}%)\n"
            f"Target (1:2): <b>₹{tgt:.2f}</b> (+{((tgt - entry)/entry)*100:.2f}%)\n"
            f"MIS Qty: <b>{qty} shares</b> (Risk: ₹{actual_risk:.0f} | Margin: ~₹{cap_used:,.0f})"
        )
        send_telegram_message(tg_bot_token, tg_chat_id, alert_msg)

    return df_log

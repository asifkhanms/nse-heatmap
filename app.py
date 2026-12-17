import streamlit as st
import streamlit.components.v1 as components
import requests
import hashlib
import pandas as pd
import plotly.express as px
from datetime import datetime
import pytz
from urllib.parse import urlparse, parse_qs
from streamlit_autorefresh import st_autorefresh

# 1. Page Configuration & 60-Second Auto-Refresh
st.set_page_config(page_title="NSE F&O Live Open Dashboard", layout="wide")
st_autorefresh(interval=60_000, key="dual_broker_fno_dashboard_v7")

st.title("⚡ NSE F&O Live Dashboard (vs. Today's Open)")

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

# 3. Sidebar: Broker Toggle Switch & Authentication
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
        default_redirect = "https://fyers.in"
        fyers_app_id = st.text_input("Fyers App ID (e.g., XXXXX-100)", value=st.secrets.get("FYERS_APP_ID", ""))
        fyers_secret_id = st.text_input("Fyers Secret ID", value=st.secrets.get("FYERS_SECRET_ID", ""), type="password")
        fyers_redirect_uri = st.text_input("Redirect URI", value=st.secrets.get("FYERS_REDIRECT_URI", default_redirect))

        if fyers_app_id and fyers_redirect_uri:
            login_url = f"https://fyers.in{fyers_app_id}&redirect_uri={fyers_redirect_uri}&response_type=code&state=sample"
            st.link_button("1️⃣ Open Fyers Login Page", login_url, use_container_width=True)

        auth_input = st.text_input("2️⃣ Paste Redirect URL or auth_code here:", placeholder="Paste full URL after login...")
        if st.button("3️⃣ Generate Today's Access Token", use_container_width=True):
            if not (fyers_app_id and fyers_secret_id and auth_input):
                st.error("Please fill App ID, Secret ID, and paste the Redirect URL.")
            else:
                auth_code = parse_qs(urlparse(auth_input).query).get("auth_code", [""])[0] if "auth_code=" in auth_input else auth_input.strip()
                app_id_hash = hashlib.sha256(f"{fyers_app_id}:{fyers_secret_id}".encode()).hexdigest()
                resp = requests.post(
                    "https://fyers.in",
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

# 4. Cache Upstox Instrument Map & Nifty 500 Constituent List
@st.cache_data(ttl=86400)
def get_upstox_instrument_map():
    url = "https://upstox.com"
    df_inst = pd.read_csv(url, compression="gzip")
    eq_df = df_inst[df_inst["exchange"] == "NSE_EQ"]
    return dict(zip(eq_df["tradingsymbol"], eq_df["instrument_key"]))

@st.cache_data(ttl=86400)
def get_nifty500_symbols():
    try:
        url = "https://niftyindices.com"
        headers = {"User-Agent": "Mozilla/5.0"}
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code == 200:
            from io import StringIO
            df_n500 = pd.read_csv(StringIO(resp.text))
            return df_n500["Symbol"].dropna().unique().tolist()
    except Exception:
        pass
    return []

# 5. Data Fetcher: Upstox
def fetch_upstox_data(token):
    symbol_map = get_upstox_instrument_map()
    symbol_to_sector = {sym: sec for sec, syms in FNO_SECTORS.items() for sym in syms}
    n500_syms = get_nifty500_symbols()
    all_target_syms = list(set(list(symbol_to_sector.keys()) + n500_syms))
    stock_keys = [symbol_map[sym] for sym in all_target_syms if sym in symbol_map]
    index_keys = ["NSE_INDEX|Nifty 50", "NSE_INDEX|Nifty Bank", "NSE_INDEX|Nifty 500"]

    url = "https://upstox.com"
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}

    # Batch in chunks of 450 keys so Upstox handles all Nifty 500 + F&O quotes cleanly
    all_keys = index_keys + stock_keys
    combined_data = {}
    for i in range(0, len(all_keys), 450):
        batch = all_keys[i:i + 450]
        resp = requests.get(url, headers=headers, params={"instrument_key": ",".join(batch)}, timeout=15)
        if resp.status_code != 200:
            return None, {}, {}, f"Upstox API Error ({resp.status_code}): {resp.text}"
        combined_data.update(resp.json().get("data", {}))

    indices_info, rows = {}, []
    n500_set = set(n500_syms)
    n500_adv, n500_dec = 0, 0

    for resp_key, quote in combined_data.items():
        inst_token = quote.get("instrument_token", "")
        ltp = float(quote.get("last_price", 0))
        today_open = float(quote.get("ohlc", {}).get("open", 0))
        if today_open <= 0 or ltp <= 0:
            continue

        pts_chg = ltp - today_open
        pct_chg = (pts_chg / today_open) * 100

        if inst_token in index_keys or "Nifty" in resp_key:
            label = "NIFTY 50" if "50" in resp_key and "500" not in resp_key else ("NIFTY 500" if "500" in resp_key else "BANK NIFTY")
            indices_info[label] = {
                "open": round(today_open, 2),
                "ltp": round(ltp, 2),
                "pts_chg": round(pts_chg, 2),
                "pct_chg": round(pct_chg, 2),
                "direction": "🟢 BULLISH" if pts_chg > 0 else ("🔴 BEARISH" if pts_chg < 0 else "⚪ FLAT")
            }
        else:
            symbol = quote.get("symbol", "")
            if symbol in n500_set:
                if pts_chg > 0:
                    n500_adv += 1
                elif pts_chg < 0:
                    n500_dec += 1
            if symbol in symbol_to_sector:
                rows.append({
                    "Symbol": symbol,
                    "Sector": symbol_to_sector[symbol],
                    "Today's Open": round(today_open, 2),
                    "Live LTP": round(ltp, 2),
                    "Pts vs Open": round(pts_chg, 2),
                    "Chg vs Open (%)": round(pct_chg, 2),
                    "Abs_Move": max(abs(pct_chg), 0.15)
                })

    df_fno = pd.DataFrame(rows)
    fno_adv = int((df_fno["Pts vs Open"] > 0).sum()) if not df_fno.empty else 0
    fno_dec = int((df_fno["Pts vs Open"] < 0).sum()) if not df_fno.empty else 0
    breadth = {"fno_adv": fno_adv, "fno_dec": fno_dec, "n500_adv": n500_adv, "n500_dec": n500_dec}
    return df_fno, indices_info, breadth, None

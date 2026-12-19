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
st.set_page_config(page_title="NSE F&O Momentum & Big-Player Scanner", layout="wide")
st_autorefresh(interval=60_000, key="dual_broker_fno_dashboard_v9")

st.title("⚡ NSE F&O Live Momentum & Institutional Scanner")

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

# 3. Sidebar: Broker Selection & Scanner Thresholds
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
    st.subheader("⚙️ Momentum Sensitivity")
    lookback_mins = st.slider("Sector Lookback Window (mins)", min_value=5, max_value=30, value=15, step=5)
    min_move_pct = st.slider("Min Stock Move vs Open (%)", min_value=0.5, max_value=3.0, value=1.2, step=0.1)
# 4. Cache Upstox Equity + Near-Month Futures Maps & Nifty 500 List
@st.cache_data(ttl=86400)
def get_upstox_instrument_maps():
    proto = "https://"
    host = "assets." + "upstox.com"
    path = "/market-quote/instruments/exchange/complete.csv.gz"
    df_inst = pd.read_csv(proto + host + path, compression="gzip", low_memory=False)

    # Equity map
    eq_df = df_inst[df_inst["exchange"] == "NSE_EQ"]
    eq_map = dict(zip(eq_df["tradingsymbol"], eq_df["instrument_key"]))

    # Near-month Stock Futures map (NSE_FO + FUTSTK / FUT)
    fo_df = df_inst[
        (df_inst["exchange"] == "NSE_FO") &
        (df_inst["instrument_type"].astype(str).str.startswith("FUT"))
    ].copy()
    fo_df["expiry_dt"] = pd.to_datetime(fo_df["expiry"], errors="coerce")
    fo_df = fo_df.dropna(subset=["expiry_dt"]).sort_values("expiry_dt")

    # Pick the nearest expiry contract per underlying symbol (name or asset_symbol)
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

# 5. Data Fetcher: Upstox (Equity + Near-Month Futures OI)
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
            return None, {}, {}, f"Upstox API Error ({resp.status_code}): {resp.text}"
        combined_data.update(resp.json().get("data", {}))

    if "baseline_oi" not in st.session_state:
        st.session_state.baseline_oi = {}

    # First pass: Extract Futures OI & OI % Change per F&O symbol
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

    # Second pass: Process Indices & Equities
    indices_info, rows = {}, []
    n500_set = set(n500_syms)
    n500_adv, n500_dec = 0, 0

    for resp_key, quote in combined_data.items():
        inst_token = quote.get("instrument_token", "")
        if inst_token in rev_fut_map:
            continue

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
                vwap = float(quote.get("average_price", 0)) or ltp
                volume = int(quote.get("volume", 0))
                turnover_cr = round((volume * vwap) / 1e7, 2)
                oi_chg_pct = fut_oi_map.get(symbol, 0.0)
                rows.append({
                    "Symbol": symbol,
                    "Sector": symbol_to_sector[symbol],
                    "Today's Open": round(today_open, 2),
                    "Live LTP": round(ltp, 2),
                    "VWAP": round(vwap, 2),
                    "Pts vs Open": round(pts_chg, 2),
                    "Chg vs Open (%)": round(pct_chg, 2),
                    "OI Chg (%)": oi_chg_pct,
                    "Buildup": classify_oi_buildup(pct_chg, oi_chg_pct),
                    "Turnover (₹ Cr)": turnover_cr,
                    "Abs_Move": max(abs(pct_chg), 0.15)
                })

    df_fno = pd.DataFrame(rows)
    fno_adv = int((df_fno["Pts vs Open"] > 0).sum()) if not df_fno.empty else 0
    fno_dec = int((df_fno["Pts vs Open"] < 0).sum()) if not df_fno.empty else 0
    breadth = {"fno_adv": fno_adv, "fno_dec": fno_dec, "n500_adv": n500_adv, "n500_dec": n500_dec}
    return df_fno, indices_info, breadth, None

# 6. Cache Fyers Near-Month Futures Map & Data Fetcher (Equity + Futures OI)
@st.cache_data(ttl=86400)
def get_fyers_futures_map():
    try:
        proto = "https://"
        host = "public." + "fyers.in"
        path = "/sym_details/NSE_FO.csv"
        # Fyers NSE_FO CSV has no header row; col 9 is symbol ticker, col 13 is underlying, col 3 is instrument type
        df_fo = pd.read_csv(proto + host + path, header=None, low_memory=False)
        fut_rows = df_fo[df_fo[9].astype(str).str.endswith("FUT")].copy()
        # Sort by expiry timestamp (col 8) to pick the active near-month contract first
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
            return None, {}, {}, f"Fyers HTTP Error ({resp.status_code}): {resp.text}"

        payload = resp.json()
        if payload.get("s") != "ok":
            return None, {}, {}, f"Fyers API Error: {payload.get('message', payload)}"
        raw_items.extend(payload.get("d", []))

    if "baseline_oi" not in st.session_state:
        st.session_state.baseline_oi = {}

    # First pass: Extract Futures OI & OI % Change per F&O symbol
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

    # Second pass: Process Indices & Equities
    indices_info, rows = {}, []
    n500_set = set(n500_syms)
    n500_adv, n500_dec = 0, 0

    for item in raw_items:
        n = item.get("n", "")
        if n in rev_fyers_fut:
            continue

        v = item.get("v", {})
        ltp = float(v.get("lp", 0))
        today_open = float(v.get("open_price", 0))
        if today_open <= 0 or ltp <= 0:
            continue

        pts_chg = ltp - today_open
        pct_chg = (pts_chg / today_open) * 100

        if n in fyers_index_syms:
            label = "NIFTY 50" if "NIFTY50" in n else ("NIFTY 500" if "NIFTY500" in n else "BANK NIFTY")
            indices_info[label] = {
                "open": round(today_open, 2),
                "ltp": round(ltp, 2),
                "pts_chg": round(pts_chg, 2),
                "pct_chg": round(pct_chg, 2),
                "direction": "🟢 BULLISH" if pts_chg > 0 else ("🔴 BEARISH" if pts_chg < 0 else "⚪ FLAT")
            }
        else:
            clean_sym = n.replace("NSE:", "").replace("-EQ", "")
            if clean_sym in n500_set:
                if pts_chg > 0:
                    n500_adv += 1
                elif pts_chg < 0:
                    n500_dec += 1
            if clean_sym in symbol_to_sector:
                vwap = float(v.get("atp", 0)) or ltp
                volume = int(v.get("volume", 0))
                turnover_cr = round((volume * vwap) / 1e7, 2)
                oi_chg_pct = fut_oi_map.get(clean_sym, 0.0)
                rows.append({
                    "Symbol": clean_sym,
                    "Sector": symbol_to_sector[clean_sym],
                    "Today's Open": round(today_open, 2),
                    "Live LTP": round(ltp, 2),
                    "VWAP": round(vwap, 2),
                    "Pts vs Open": round(pts_chg, 2),
                    "Chg vs Open (%)": round(pct_chg, 2),
                    "OI Chg (%)": oi_chg_pct,
                    "Buildup": classify_oi_buildup(pct_chg, oi_chg_pct),
                    "Turnover (₹ Cr)": turnover_cr,
                    "Abs_Move": max(abs(pct_chg), 0.15)
                })

    df_fno = pd.DataFrame(rows)
    fno_adv = int((df_fno["Pts vs Open"] > 0).sum()) if not df_fno.empty else 0
    fno_dec = int((df_fno["Pts vs Open"] < 0).sum()) if not df_fno.empty else 0
    breadth = {"fno_adv": fno_adv, "fno_dec": fno_dec, "n500_adv": n500_adv, "n500_dec": n500_dec}
    return df_fno, indices_info, breadth, None

# 7. Sector Strengthening & Weakening Engine (4-State Regime Classification)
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

# 8. Execute Selected Broker Feed
df, indices_info, breadth, error_msg = None, {}, {}, None

if broker.startswith("Upstox"):
    if not upstox_token:
        st.warning("👈 Open the sidebar and enter your **Upstox Access / Analytics Token**.")
    else:
        with st.spinner("Fetching live Upstox quotes..."):
            df, indices_info, breadth, error_msg = fetch_upstox_data(upstox_token)
else:
    f_token = st.session_state.get("fyers_daily_token", "")
    if not (fyers_app_id and f_token):
        st.warning("👈 Open the sidebar and complete the **3-step Fyers Daily Login**.")
    else:
        with st.spinner("Fetching live Fyers quotes..."):
            df, indices_info, breadth, error_msg = fetch_fyers_data(fyers_app_id, f_token)

# 9. Render Dashboard
if error_msg:
    st.error(error_msg)
elif df is not None and not df.empty:
    ist = pytz.timezone("Asia/Kolkata")
    active_source = "Upstox" if broker.startswith("Upstox") else "Fyers"
    st.caption(f"🟢 Live via **{active_source}** • Auto-refresh: 60s • Updated: {datetime.now(ist).strftime('%d %b %Y, %I:%M:%S %p IST')} • Measured vs Today's 9:15 AM Open")

    # Top 4-Card Market Pulse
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

    st.divider()

    # --- SECTION 1: SECTOR STRENGTHENING / WEAKENING MATRIX ---
    st.subheader(f"🏆 Sector Strengthening & Weakening Matrix ({lookback_mins}m Momentum Delta)")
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

    display_sec = sector_summary[["Sector", "Sector Regime", "Avg_Chg", "Delta %", "Advances", "Declines", "Total_Turnover"]].copy()
    display_sec.columns = ["Sector", "Sector Regime", "Avg vs Open (%)", f"{lookback_mins}m Delta (%)", "Adv (🟢)", "Dec (🔴)", "Turnover (₹ Cr)"]
    st.dataframe(display_sec, use_container_width=True, hide_index=True)

    st.divider()
    # --- SECTION 2: HIGH-MOMENTUM "BIG PLAYER" F&O OPTION SETUPS ---
    st.subheader("🎯 Big-Player F&O Momentum Scanner (Futures OI + Turnover + VWAP + Sector Sync)")
    st.caption("Ranks stocks with strong sector alignment, institutional cash turnover, VWAP confirmation, and live Futures OI buildup.")

    sector_regime_map = dict(zip(sector_summary["Sector"], sector_summary["Sector Regime"]))
    sector_avg_map = dict(zip(sector_summary["Sector"], sector_summary["Avg_Chg"]))

    df["Sector_Avg_Turnover"] = df.groupby("Sector")["Turnover (₹ Cr)"].transform("mean").replace(0, 1)
    df["Rel_Turnover"] = (df["Turnover (₹ Cr)"] / df["Sector_Avg_Turnover"]).round(2)
    df["Sector_Regime"] = df["Sector"].map(sector_regime_map)
    df["Sector_Avg_%"] = df["Sector"].map(sector_avg_map)

    # Boost score when Futures OI is actively building up alongside price
    call_candidates = df[
        (df["Chg vs Open (%)"] >= min_move_pct) &
        (df["Live LTP"] > df["VWAP"]) &
        (df["Sector_Avg_%"] > 0) &
        (df["Rel_Turnover"] >= 1.1)
    ].copy()
    call_candidates["Momentum Score"] = (
        (call_candidates["Chg vs Open (%)"] * call_candidates["Rel_Turnover"]) +
        (call_candidates["OI Chg (%)"].clip(lower=0) * 0.25)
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
        (put_candidates["OI Chg (%)"].clip(lower=0) * 0.25)
    ).round(2)
    put_candidates = put_candidates.sort_values(by="Momentum Score", ascending=False).head(6)

    opt_col1, opt_col2 = st.columns(2)
    with opt_col1:
        st.markdown("#### 🟢 High-Momentum CALL (CE) Candidates")
        if call_candidates.empty:
            st.info("No stocks currently meet all Call momentum + sector alignment filters.")
        else:
            ce_table = call_candidates[
                ["Symbol", "Sector", "Live LTP", "VWAP", "Chg vs Open (%)", "OI Chg (%)", "Buildup", "Rel_Turnover", "Momentum Score"]
            ].copy()
            ce_table.columns = ["Symbol", "Sector", "LTP", "VWAP", "Chg (%)", "OI Chg (%)", "Buildup", "Turn Ratio", "Score"]
            st.dataframe(ce_table, use_container_width=True, hide_index=True)

    with opt_col2:
        st.markdown("#### 🔴 High-Momentum PUT (PE) Candidates")
        if put_candidates.empty:
            st.info("No stocks currently meet all Put momentum + sector alignment filters.")
        else:
            pe_table = put_candidates[
                ["Symbol", "Sector", "Live LTP", "VWAP", "Chg vs Open (%)", "OI Chg (%)", "Buildup", "Rel_Turnover", "Momentum Score"]
            ].copy()
            pe_table.columns = ["Symbol", "Sector", "LTP", "VWAP", "Chg (%)", "OI Chg (%)", "Buildup", "Turn Ratio", "Score"]
            st.dataframe(pe_table, use_container_width=True, hide_index=True)

    # Quick External Chart Launcher
    all_flagged = pd.concat([call_candidates, put_candidates])["Symbol"].unique().tolist()
    launcher_symbols = all_flagged if all_flagged else df.sort_values(by="Chg vs Open (%)", ascending=False)["Symbol"].tolist()
    l1, l2, l3 = st.columns([2, 1, 1])
    with l1:
        launch_sym = st.selectbox("⚡ Quick-Launch Chart in External Tab:", launcher_symbols)
    with l2:
        st.write("")
        fyers_launch = "https://" + f"trade.fyers.in/?symbol=NSE:{launch_sym}-EQ"
        st.link_button("📊 Open in Fyers", fyers_launch, use_container_width=True)
    with l3:
        st.write("")
        tv_launch = "https://" + f"https://tradingview.com{launch_sym.replace('-', '_')}"
        st.link_button("🌐 Open in TradingView", tv_launch, use_container_width=True)

    st.divider()

    # --- SECTION 3: SECTOR FILTER + TOP 5 GAINERS & LOSERS ---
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
        st.subheader(f"🚀 Top 5 Gainers ({selected_sector})")
        top_5_gainers = filtered_df.sort_values(by="Chg vs Open (%)", ascending=False).head(5)[
            ["Symbol", "Sector", "Live LTP", "VWAP", "Chg vs Open (%)", "OI Chg (%)", "Buildup"]
        ].reset_index(drop=True)
        st.dataframe(top_5_gainers, use_container_width=True, hide_index=True)

    with loser_col:
        st.subheader(f"🔻 Top 5 Losers ({selected_sector})")
        top_5_losers = filtered_df.sort_values(by="Chg vs Open (%)", ascending=True).head(5)[
            ["Symbol", "Sector", "Live LTP", "VWAP", "Chg vs Open (%)", "OI Chg (%)", "Buildup"]
        ].reset_index(drop=True)
        st.dataframe(top_5_losers, use_container_width=True, hide_index=True)

    st.divider()

    # --- SECTION 4: INTERACTIVE NSE F&O SECTOR HEATMAP ---
    st.subheader(f"🗺️ NSE F&O Heatmap — {selected_sector} (vs Today's Open)")
    treemap_path = [px.Constant("NSE F&O"), "Sector", "Symbol"] if selected_sector == "All Sectors" else [px.Constant(selected_sector), "Symbol"]

    fig = px.treemap(
        filtered_df,
        path=treemap_path,
        values="Abs_Move",
        color="Chg vs Open (%)",
        color_continuous_scale=["#8B0000", "#FF4B4B", "#262730", "#00C853", "#006400"],
        color_continuous_midpoint=0,
        custom_data=["Today's Open", "Live LTP", "VWAP", "Chg vs Open (%)", "OI Chg (%)", "Buildup"]
    )
    fig.update_traces(
        texttemplate="<b>%{label}</b><br>%{customdata[3]:+.2f}% | OI %{customdata[4]:+.1f}%",
        hovertemplate="<b>%{label}</b><br>Open: ₹%{customdata[0]}<br>LTP: ₹%{customdata[1]}<br>VWAP: ₹%{customdata[2]}<br>Chg: %{customdata[3]:+.2f}%<br>Futures OI Chg: %{customdata[4]:+.2f}% (%{customdata[5]})<extra></extra>",
        textfont_size=13
    )
    fig.update_layout(margin=dict(t=10, l=5, r=5, b=5), height=520)
    st.plotly_chart(fig, use_container_width=True)

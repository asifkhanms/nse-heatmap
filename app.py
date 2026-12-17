import streamlit as st
import streamlit.components.v1 as components
import requests
import hashlib
import pandas as pd
import plotly.express as px
from datetime import datetime
import pytz
from io import StringIO
from urllib.parse import urlparse, parse_qs
from streamlit_autorefresh import st_autorefresh

# 1. Page Configuration & 60-Second Auto-Refresh
st.set_page_config(page_title="NSE F&O Live Open Dashboard", layout="wide")
st_autorefresh(interval=60_000, key="dual_broker_fno_dashboard_v8")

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

# 4. Cache Upstox Instrument Map & Nifty 500 Constituent List
@st.cache_data(ttl=86400)
def get_upstox_instrument_map():
    proto = "https://"
    host = "assets." + "upstox.com"
    path = "/market-quote/instruments/exchange/complete.csv.gz"
    df_inst = pd.read_csv(proto + host + path, compression="gzip")
    eq_df = df_inst[df_inst["exchange"] == "NSE_EQ"]
    return dict(zip(eq_df["tradingsymbol"], eq_df["instrument_key"]))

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

# 5. Data Fetcher: Upstox
def fetch_upstox_data(token):
    symbol_map = get_upstox_instrument_map()
    symbol_to_sector = {sym: sec for sec, syms in FNO_SECTORS.items() for sym in syms}
    n500_syms = get_nifty500_symbols()
    all_target_syms = list(set(list(symbol_to_sector.keys()) + n500_syms))
    stock_keys = [symbol_map[sym] for sym in all_target_syms if sym in symbol_map]
    index_keys = ["NSE_INDEX|Nifty 50", "NSE_INDEX|Nifty Bank", "NSE_INDEX|Nifty 500"]

        proto = "https://"
    host = "api." + "upstox.com"
    path = "/v2/market-quote/quotes"
    url = proto + host + path
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}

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

# 6. Data Fetcher: Fyers API v3
def fetch_fyers_data(app_id, access_token):
    symbol_to_sector = {sym: sec for sec, syms in FNO_SECTORS.items() for sym in syms}
    n500_syms = get_nifty500_symbols()
    all_target_syms = list(set(list(symbol_to_sector.keys()) + n500_syms))
    fyers_stock_syms = [f"NSE:{sym}-EQ" for sym in all_target_syms]
    fyers_index_syms = ["NSE:NIFTY50-INDEX", "NSE:NIFTYBANK-INDEX", "NSE:NIFTY500-INDEX"]
    all_syms = fyers_index_syms + fyers_stock_syms

    headers = {"Authorization": f"{app_id}:{access_token}"}
    indices_info, rows = {}, []
    n500_set = set(n500_syms)
    n500_adv, n500_dec = 0, 0
    fyers_quotes_url = "https://" + "api-t1.fyers.in/data/quotes"

    for i in range(0, len(all_syms), 50):
        batch = all_syms[i:i + 50]
        resp = requests.get(fyers_quotes_url, headers=headers, params={"symbols": ",".join(batch)}, timeout=10)
        if resp.status_code != 200:
            return None, {}, {}, f"Fyers HTTP Error ({resp.status_code}): {resp.text}"

        payload = resp.json()
        if payload.get("s") != "ok":
            return None, {}, {}, f"Fyers API Error: {payload.get('message', payload)}"

        for item in payload.get("d", []):
            v = item.get("v", {})
            n = item.get("n", "")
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
                    rows.append({
                        "Symbol": clean_sym,
                        "Sector": symbol_to_sector[clean_sym],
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

# 7. Helper: Render Embedded TradingView Chart Preview

def render_tradingview_chart(symbol, interval="5"):
    tv_symbol = f"NSE%3A{symbol.replace('-', '_')}"
    iframe_url = (
        f"https://tradingview.com{tv_symbol}"
        f"&interval={interval}&theme=dark&style=1&timezone=Asia%2FKolkata"
        f"&hide_side_toolbar=0&allow_symbol_change=1"
    )
    components.iframe(iframe_url, height=440)


# 8. Execute Selected Broker Feed
df, indices_info, breadth, error_msg = None, {}, {}, None

if broker.startswith("Upstox"):
    if not upstox_token:
        st.warning("👈 Tap the top-left `>` arrow to open the sidebar and enter your **Upstox Access / Analytics Token**.")
    else:
        with st.spinner("Fetching live Upstox quotes..."):
            df, indices_info, breadth, error_msg = fetch_upstox_data(upstox_token)
else:
    f_token = st.session_state.get("fyers_daily_token", "")
    if not (fyers_app_id and f_token):
        st.warning("👈 Tap the top-left `>` arrow to open the sidebar and complete the **3-step Fyers Daily Login**.")
    else:
        with st.spinner("Fetching live Fyers quotes..."):
            df, indices_info, breadth, error_msg = fetch_fyers_data(fyers_app_id, f_token)

# 9. Render Dashboard (Top 4-Card Banner)
if error_msg:
    st.error(error_msg)
elif df is not None and not df.empty:
    ist = pytz.timezone("Asia/Kolkata")
    active_source = "Upstox" if broker.startswith("Upstox") else "Fyers"
    st.caption(f"🟢 Live via **{active_source}** • Auto-refresh: 60s • Updated: {datetime.now(ist).strftime('%d %b %Y, %I:%M:%S %p IST')} • Measured vs Today's 9:15 AM Open")

    b1, b2, b3, b4 = st.columns(4)

    if "NIFTY 50" in indices_info:
        n = indices_info["NIFTY 50"]
        b1.metric(
            label=f"NIFTY 50 • {n['direction']}",
            value=f"{n['ltp']:,.2f}",
            delta=f"{n['pts_chg']:+.2f} ({n['pct_chg']:+.2f}% vs Open)"
        )

    if "BANK NIFTY" in indices_info:
        bn = indices_info["BANK NIFTY"]
        b2.metric(
            label=f"BANK NIFTY • {bn['direction']}",
            value=f"{bn['ltp']:,.2f}",
            delta=f"{bn['pts_chg']:+.2f} ({bn['pct_chg']:+.2f}% vs Open)"
        )

    fno_adv, fno_dec = breadth.get("fno_adv", 0), breadth.get("fno_dec", 0)
    fno_bias = "🟢 Bullish" if fno_adv > fno_dec else ("🔴 Bearish" if fno_dec > fno_adv else "⚪ Neutral")
    b3.metric(
        label=f"TOTAL F&O ADV/DEC • {fno_bias}",
        value=f"🟢 {fno_adv}  |  🔴 {fno_dec}",
        delta=f"Net {fno_adv - fno_dec:+d} (vs Today's Open)",
        delta_color="off"
    )

    n500_adv, n500_dec = breadth.get("n500_adv", 0), breadth.get("n500_dec", 0)
    n500_bias = "🟢 Bullish" if n500_adv > n500_dec else ("🔴 Bearish" if n500_dec > n500_adv else "⚪ Neutral")
    n500_idx_txt = f" ({indices_info['NIFTY 500']['pct_chg']:+.2f}%)" if "NIFTY 500" in indices_info else ""
    b4.metric(
        label=f"NIFTY 500 ADV/DEC{n500_idx_txt}",
        value=f"🟢 {n500_adv}  |  🔴 {n500_dec}",
        delta=f"{n500_bias} • Net {n500_adv - n500_dec:+d}",
        delta_color="off"
    )

    st.divider()

    # --- SECTION 1 (TOP): SECTOR STRENGTH RANKING TABLE ---
    st.subheader("🏆 Sector Strength Ranking (Avg % vs Today's Open)")
    sector_summary = df.groupby("Sector").agg(
        Avg_Chg=("Chg vs Open (%)", "mean"),
        Advances=("Pts vs Open", lambda x: (x > 0).sum()),
        Declines=("Pts vs Open", lambda x: (x < 0).sum())
    ).reset_index()
    sector_summary = sector_summary.sort_values(by="Avg_Chg", ascending=False)
    sector_summary["Avg_Chg"] = sector_summary["Avg_Chg"].round(2)
    sector_summary.columns = ["Sector", "Avg Chg vs Open (%)", "Advances (🟢)", "Declines (🔴)"]
    st.dataframe(sector_summary, use_container_width=True, hide_index=True)

    st.divider()

    # --- SECTION 2: SECTOR FILTER + TOP 5 GAINERS & TOP 5 LOSERS ---
    filter_col1, filter_col2 = st.columns([2, 1])
    with filter_col1:
        sector_options = ["All Sectors"] + list(FNO_SECTORS.keys())
        selected_sector = st.selectbox("🔍 Filter Gainers/Losers & Heatmap by Sector:", sector_options, index=0)

    filtered_df = df.copy() if selected_sector == "All Sectors" else df[df["Sector"] == selected_sector].copy()

    with filter_col2:
        avg_sec_move = filtered_df["Chg vs Open (%)"].mean()
        st.metric(
            label=f"{selected_sector} Avg Move",
            value=f"{avg_sec_move:+.2f}%",
            delta=f"{len(filtered_df)} Stocks"
        )

    gainer_col, loser_col = st.columns(2)
    with gainer_col:
        st.subheader(f"🚀 Top 5 Gainers ({selected_sector})")
        top_5_gainers = filtered_df.sort_values(by="Chg vs Open (%)", ascending=False).head(5)[
            ["Symbol", "Sector", "Today's Open", "Live LTP", "Chg vs Open (%)"]
        ].reset_index(drop=True)
        gainer_event = st.dataframe(
            top_5_gainers,
            use_container_width=True,
            hide_index=True,
            on_select="rerun",
            selection_mode="single-row",
            key="gainer_table"
        )

    with loser_col:
        st.subheader(f"🔻 Top 5 Losers ({selected_sector})")
        top_5_losers = filtered_df.sort_values(by="Chg vs Open (%)", ascending=True).head(5)[
            ["Symbol", "Sector", "Today's Open", "Live LTP", "Chg vs Open (%)"]
        ].reset_index(drop=True)
        loser_event = st.dataframe(
            top_5_losers,
            use_container_width=True,
            hide_index=True,
            on_select="rerun",
            selection_mode="single-row",
            key="loser_table"
        )

    clicked_symbol = None
    if gainer_event and gainer_event.selection.rows:
        clicked_symbol = top_5_gainers.iloc[gainer_event.selection.rows[0]]["Symbol"]
    elif loser_event and loser_event.selection.rows:
        clicked_symbol = top_5_losers.iloc[loser_event.selection.rows[0]]["Symbol"]

    st.divider()

    # --- SECTION 3: CLICKABLE STOCK CHART PREVIEW ---
    st.subheader("📈 Live Chart Preview & Direct Broker Links")
    sorted_symbols = filtered_df.sort_values(by="Chg vs Open (%)", ascending=False)["Symbol"].tolist()
    default_idx = sorted_symbols.index(clicked_symbol) if clicked_symbol in sorted_symbols else 0

    chart_ctrl1, chart_ctrl2, chart_ctrl3, chart_ctrl4 = st.columns([2, 1, 1, 1])
    with chart_ctrl1:
        preview_symbol = st.selectbox("Select Stock to Preview:", sorted_symbols, index=default_idx)
    with chart_ctrl2:
        tf_label = st.selectbox("Timeframe:", ["5m", "15m", "1H", "1D"], index=0)
        tf_map = {"5m": "5", "15m": "15", "1H": "60", "1D": "D"}
    with chart_ctrl3:
        st.write("")
        fyers_chart_url = "https://" + f"trade.fyers.in/?symbol=NSE:{preview_symbol}-EQ"
        st.link_button("📊 Open in Fyers", fyers_chart_url, use_container_width=True)
    with chart_ctrl4:
        st.write("")
        tv_chart_url = f"https://tradingview.com:{preview_symbol.replace('-', '_')}"
        st.link_button("🌐 TradingView", tv_chart_url, use_container_width=True)


    stock_row = filtered_df[filtered_df["Symbol"] == preview_symbol].iloc[0]
    open_val = stock_row["Today's Open"]
    ltp_val = stock_row["Live LTP"]
    pts_val = stock_row["Pts vs Open"]
    pct_val = stock_row["Chg vs Open (%)"]
    st.info(
        f"**{preview_symbol}** ({stock_row['Sector']}) • "
        f"**Today's Open:** ₹{open_val:,.2f} | "
        f"**Live LTP:** ₹{ltp_val:,.2f} | "
        f"**Change vs Open:** {pts_val:+.2f} pts ({pct_val:+.2f}%)"
    )

    render_tradingview_chart(preview_symbol, interval=tf_map[tf_label])

    st.divider()

    # --- SECTION 4 (BOTTOM): INTERACTIVE NSE F&O SECTOR HEATMAP ---
    st.subheader(f"🗺️ NSE F&O Heatmap — {selected_sector} (vs Today's Open)")
    treemap_path = [px.Constant("NSE F&O"), "Sector", "Symbol"] if selected_sector == "All Sectors" else [px.Constant(selected_sector), "Symbol"]

    fig = px.treemap(
        filtered_df,
        path=treemap_path,
        values="Abs_Move",
        color="Chg vs Open (%)",
        color_continuous_scale=["#8B0000", "#FF4B4B", "#262730", "#00C853", "#006400"],
        color_continuous_midpoint=0,
        custom_data=["Today's Open", "Live LTP", "Chg vs Open (%)"]
    )
    fig.update_traces(
        texttemplate="<b>%{label}</b><br>%{customdata[2]:+.2f}%",
        hovertemplate="<b>%{label}</b><br>Today's Open: ₹%{customdata[0]}<br>Live LTP: ₹%{customdata[1]}<br>Chg vs Open: %{customdata[2]:+.2f}%<extra></extra>",
        textfont_size=13
    )
    fig.update_layout(margin=dict(t=10, l=5, r=5, b=5), height=520)
    st.plotly_chart(fig, use_container_width=True)

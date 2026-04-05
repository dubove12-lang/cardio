import requests
import pandas as pd
import streamlit as st
from datetime import datetime, timedelta, timezone
from typing import Optional

INFO_URL = "https://api.hyperliquid.xyz/info"

# =========================
# NATVRDO NASTAVENÉ
# =========================
WALLET = "0x78067440372b4d37982a9F38D2c27a7cBB09a981"
DEX = "xyz"
MARKET_FILTER = ""

# nič staršie ako toto neber
MIN_HISTORY_START = datetime(2026, 4, 4, 0, 0, 0, tzinfo=timezone.utc)


def hl_info(payload: dict):
    r = requests.post(INFO_URL, json=payload, timeout=20)
    r.raise_for_status()
    return r.json()


def safe_float(x, default=0.0):
    try:
        if x is None or x == "":
            return default
        return float(x)
    except Exception:
        return default


def match_market(val: str, market_filter: Optional[str]) -> bool:
    if market_filter is None or market_filter == "":
        return True
    return market_filter.upper() in str(val).upper()


# =========================
# API CALLS
# =========================
def get_clearinghouse_state(user: str, dex: str):
    return hl_info({
        "type": "clearinghouseState",
        "user": user,
        "dex": dex
    })


def get_user_fills(user: str, start_ms: int, end_ms: int):
    return hl_info({
        "type": "userFillsByTime",
        "user": user,
        "startTime": start_ms,
        "endTime": end_ms,
        "aggregateByTime": False
    })


# =========================
# LIVE POSITIONS
# =========================
def live_positions_df(state: dict, market_filter: Optional[str] = None) -> pd.DataFrame:
    rows = []

    for item in state.get("assetPositions", []):
        pos = item.get("position", {}) or {}
        coin = str(pos.get("coin", ""))

        if not coin.lower().startswith("xyz:"):
            continue

        if not match_market(coin, market_filter):
            continue

        rows.append({
            "coin": coin,
            "size": safe_float(pos.get("szi")),
            "entry_px": safe_float(pos.get("entryPx")),
            "position_value": safe_float(pos.get("positionValue")),
            "unrealized_pnl": safe_float(pos.get("unrealizedPnl")),
            "roe": safe_float(pos.get("returnOnEquity")),
            "liq_px": safe_float(pos.get("liquidationPx")),
            "margin_used": safe_float(pos.get("marginUsed")),
            "leverage": (pos.get("leverage") or {}).get("value"),
        })

    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.sort_values("position_value", ascending=False).reset_index(drop=True)
    return df


def color_pos_neg(val):
    try:
        v = float(val)
    except Exception:
        return ""
    if v > 0:
        return "color: #16a34a; font-weight: 600;"
    if v < 0:
        return "color: #dc2626; font-weight: 600;"
    return ""


def style_live_positions(df: pd.DataFrame):
    if df.empty:
        return df

    styler = df.style
    cols_to_color = [c for c in ["size", "unrealized_pnl"] if c in df.columns]

    for col in cols_to_color:
        styler = styler.applymap(color_pos_neg, subset=[col])

    fmt = {}
    for col in ["size", "entry_px", "position_value", "unrealized_pnl", "roe", "liq_px", "margin_used"]:
        if col in df.columns:
            fmt[col] = "{:,.4f}"
    if "leverage" in df.columns:
        fmt["leverage"] = "{}"

    styler = styler.format(fmt)
    return styler

# =========================
# FILLS / PNL / POSITION HISTORY
# =========================
def fills_df(raw_fills, market_filter: Optional[str] = None) -> pd.DataFrame:
    df = pd.DataFrame(raw_fills)
    if df.empty:
        return df

    if "time" in df.columns:
        df["time"] = pd.to_datetime(df["time"], unit="ms", utc=True)

    for c in ["px", "sz", "closedPnl", "fee", "startPosition"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")

    if "coin" in df.columns:
        df = df[df["coin"].astype(str).str.lower().str.startswith("xyz:")].copy()

    if market_filter and "coin" in df.columns:
        df = df[df["coin"].astype(str).str.contains(market_filter, case=False, na=False)].copy()

    return df.sort_values("time").reset_index(drop=True)


def daily_pnl_from_fills(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=["day", "closedPnl", "fee", "net_pnl", "cum_net_pnl"])

    x = df.copy()
    x["day"] = x["time"].dt.date

    if "closedPnl" not in x.columns:
        x["closedPnl"] = 0.0
    if "fee" not in x.columns:
        x["fee"] = 0.0

    out = (
        x.groupby("day", as_index=False)
         .agg({"closedPnl": "sum", "fee": "sum"})
    )
    out["net_pnl"] = out["closedPnl"] - out["fee"]
    out["cum_net_pnl"] = out["net_pnl"].cumsum()
    return out


def build_position_history(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=[
            "coin", "opened_at", "closed_at", "entry_px_avg", "exit_px_avg",
            "size_opened", "size_closed", "realized_pnl", "fees", "hold_hours"
        ])

    work = df.copy()

    if "side" not in work.columns:
        work["side"] = ""
    if "dir" not in work.columns:
        work["dir"] = ""

    positions = []
    current = {}

    for _, row in work.iterrows():
        coin = str(row.get("coin", "UNKNOWN"))
        side_raw = str(row.get("side", "")).lower()
        dir_raw = str(row.get("dir", "")).lower()
        px = safe_float(row.get("px"))
        sz = safe_float(row.get("sz"))
        fee = safe_float(row.get("fee"))
        closed_pnl = safe_float(row.get("closedPnl"))
        t = row.get("time")

        is_buy = ("buy" in side_raw) or ("buy" in dir_raw) or side_raw in ["b", "long"]
        is_sell = ("sell" in side_raw) or ("sell" in dir_raw) or side_raw in ["a", "short"]

        if coin not in current:
            current[coin] = {
                "qty": 0.0,
                "entry_cost": 0.0,
                "opened_at": None,
                "buy_fees": 0.0,
                "sell_fees": 0.0,
                "realized_pnl": 0.0,
                "sold_value": 0.0,
                "sold_qty": 0.0,
            }

        pos = current[coin]

        if is_buy:
            if abs(pos["qty"]) <= 1e-12:
                pos["opened_at"] = t
            pos["qty"] += sz
            pos["entry_cost"] += px * sz
            pos["buy_fees"] += fee

        elif is_sell:
            pos["qty"] -= sz
            pos["sell_fees"] += fee
            pos["realized_pnl"] += closed_pnl
            pos["sold_value"] += px * sz
            pos["sold_qty"] += sz

            if abs(pos["qty"]) <= 1e-12:
                entry_px_avg = None
                exit_px_avg = None

                if pos["sold_qty"] > 0:
                    entry_px_avg = pos["entry_cost"] / pos["sold_qty"]
                    exit_px_avg = pos["sold_value"] / pos["sold_qty"]

                hold_hours = None
                if pos["opened_at"] is not None and t is not None:
                    hold_hours = (t - pos["opened_at"]).total_seconds() / 3600.0

                positions.append({
                    "coin": coin,
                    "opened_at": pos["opened_at"],
                    "closed_at": t,
                    "entry_px_avg": entry_px_avg,
                    "exit_px_avg": exit_px_avg,
                    "size_opened": pos["sold_qty"],
                    "size_closed": pos["sold_qty"],
                    "realized_pnl": pos["realized_pnl"],
                    "fees": pos["buy_fees"] + pos["sell_fees"],
                    "hold_hours": hold_hours,
                })

                current[coin] = {
                    "qty": 0.0,
                    "entry_cost": 0.0,
                    "opened_at": None,
                    "buy_fees": 0.0,
                    "sell_fees": 0.0,
                    "realized_pnl": 0.0,
                    "sold_value": 0.0,
                    "sold_qty": 0.0,
                }

    return pd.DataFrame(positions)


def get_period_start(period_label: str, now_utc: datetime) -> datetime:
    if period_label == "24h":
        raw_start = now_utc - timedelta(hours=24)
    elif period_label == "7d":
        raw_start = now_utc - timedelta(days=7)
    elif period_label == "30d":
        raw_start = now_utc - timedelta(days=30)
    elif period_label == "90d":
        raw_start = now_utc - timedelta(days=90)
    elif period_label == "all":
        raw_start = MIN_HISTORY_START
    else:
        raw_start = now_utc - timedelta(days=7)

    return max(raw_start, MIN_HISTORY_START)


# =========================
# UI
# =========================
st.set_page_config(page_title="HIP-3 xyz Dashboard", layout="wide")
st.title("HIP-3 xyz Dashboard")
st.caption("Wallet: {} | dex: {}".format(WALLET, DEX))

market_filter = st.sidebar.text_input("Filter market", MARKET_FILTER)

st.subheader("PnL filter")
period = st.radio(
    "Vyber obdobie",
    ["24h", "7d", "30d", "90d", "all"],
    index=1,
    horizontal=True
)

try:
    now_utc = datetime.now(timezone.utc)
    start_dt = get_period_start(period, now_utc)
    end_dt = now_utc

    with st.spinner("Načítavam live positions..."):
        state = get_clearinghouse_state(WALLET, DEX)
        live_df = live_positions_df(state, market_filter=market_filter)

    with st.spinner("Načítavam fills..."):
        raw_fills = get_user_fills(
            WALLET,
            int(start_dt.timestamp() * 1000),
            int(end_dt.timestamp() * 1000)
        )
        fills = fills_df(raw_fills, market_filter=market_filter)
        pnl_df = daily_pnl_from_fills(fills)
        pos_hist_df = build_position_history(fills)

    # =========================
    # PNL HISTORY - PRVÉ
    # =========================
    st.subheader("PnL history")
    st.caption(
        "Obdobie: {} | start: {} UTC".format(
            period,
            start_dt.strftime("%Y-%m-%d %H:%M:%S")
        )
    )

    if pnl_df.empty:
        st.info("Žiadne fills pre xyz dex PnL history.")
    else:
        chart_df = pnl_df.set_index("day")[["net_pnl", "cum_net_pnl"]]
        st.line_chart(chart_df, use_container_width=True)
        st.dataframe(
            pnl_df[["day", "net_pnl", "cum_net_pnl"]],
            use_container_width=True
        )

    # =========================
    # LIVE POSITIONS - DRUHÉ
    # =========================
    st.subheader("Live positions")
    if live_df.empty:
        st.info("Žiadne live xyz dex positions.")
    else:
        c1, c2, c3 = st.columns(3)
        c1.metric("Total position value", "{:,.2f}".format(live_df["position_value"].fillna(0).sum()))
        c2.metric("Total unrealized PnL", "{:,.2f}".format(live_df["unrealized_pnl"].fillna(0).sum()))
        c3.metric("Open positions", str(len(live_df)))

        st.dataframe(
            style_live_positions(live_df),
            use_container_width=True
        )

    # =========================
    # POSITION HISTORY - TRETIE
    # =========================
    st.subheader("Position history")
    if pos_hist_df.empty:
        st.info("Žiadna uzavretá xyz dex position history.")
    else:
        if "closed_at" in pos_hist_df.columns:
            pos_hist_df = pos_hist_df.sort_values("closed_at", ascending=False)
        st.dataframe(pos_hist_df, use_container_width=True)

    with st.expander("Raw fills"):
        raw_display = fills.copy()
        if not raw_display.empty and "time" in raw_display.columns:
            raw_display = raw_display.sort_values("time", ascending=False)
        st.dataframe(raw_display, use_container_width=True)

    with st.expander("Raw clearinghouseState"):
        st.json(state)

except Exception as e:
    st.error("Chyba: {}".format(e))
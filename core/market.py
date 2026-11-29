from __future__ import annotations
from datetime import datetime, timedelta, date
import pandas as pd
import requests
import streamlit as st
from requests.adapters import HTTPAdapter, Retry
import time
from bs4 import BeautifulSoup
import re
import concurrent.futures
import urllib3
from core.config import INDEX_META

ISS_SHARES = "https://iss.moex.com/iss/engines/stock/markets/shares/boards/TQBR/securities.json?iss.meta=off&iss.only=securities,marketdata&limit=1000"
ISS_INDICES = "https://iss.moex.com/iss/engines/stock/markets/index/securities.json?iss.meta=off&iss.only=securities,marketdata"
ISS_CANDLES = "https://iss.moex.com/iss/engines/stock/markets/{market}/securities/{ticker}/candles.json"
ISS_HISTORY = "https://iss.moex.com/iss/history/engines/stock/markets/{market}/securities/{ticker}.json"


@st.cache_resource(show_spinner=False)
def _session() -> requests.Session:
    s = requests.Session()
    s.verify = False
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "Referer": "https://www.moex.com/",
        "Connection": "keep-alive",
    }
    s.headers.update(headers)
    retries = Retry(total=5, backoff_factor=1.0, status_forcelist=[429, 500, 502, 503, 504])
    adapter = HTTPAdapter(max_retries=retries)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s


@st.cache_data(ttl=300, show_spinner=False)
def fetch_moex_stocks() -> pd.DataFrame:
    try:
        r = _session().get(ISS_SHARES, timeout=(10, 30))
        r.raise_for_status()
        js = r.json()
        sec = pd.DataFrame(js["securities"]["data"], columns=js["securities"]["columns"])
        mkt = pd.DataFrame(js["marketdata"]["data"], columns=js["marketdata"]["columns"])
    except Exception as e:
        st.warning(f"ISS недоступен: {e}")
        return pd.DataFrame()
    for col in ["LOTSIZE", "MINSTEP", "PREVPRICE", "LISTLEVEL", "ISSUESIZE", "DECIMALS", "SECID", "SHORTNAME"]:
        if col not in sec.columns:
            sec[col] = 0 if col not in ["SECID", "SHORTNAME"] else ""
    for col in ["LAST", "VALTODAY", "LASTCHANGEPRCNT", "NUMTRADES", "SECID"]:
        if col not in mkt.columns:
            mkt[col] = 0 if col != "SECID" else ""
    df = sec[["SECID", "SHORTNAME", "LOTSIZE", "MINSTEP", "PREVPRICE", "LISTLEVEL", "ISSUESIZE", "DECIMALS"]].merge(
        mkt[["SECID", "LAST", "VALTODAY", "LASTCHANGEPRCNT", "NUMTRADES"]], on="SECID", how="left"
    )
    for c in ["LOTSIZE", "MINSTEP", "PREVPRICE", "LISTLEVEL", "ISSUESIZE", "DECIMALS", "LAST", "VALTODAY", "LASTCHANGEPRCNT", "NUMTRADES"]:
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0)
    df["PRICE"] = df["LAST"].where(df["LAST"] > 0, df["PREVPRICE"])
    df["LOT_VALUE"] = df["PRICE"] * df["LOTSIZE"]
    return df


@st.cache_data(ttl=300, show_spinner=False)
def fetch_moex_indices() -> pd.DataFrame:
    try:
        r = _session().get(ISS_INDICES, timeout=(10, 30))
        r.raise_for_status()
        js = r.json()
        sec = pd.DataFrame(js.get("securities", {}).get("data", []), columns=js.get("securities", {}).get("columns", []))
        mkt = pd.DataFrame(js.get("marketdata", {}).get("data", []), columns=js.get("marketdata", {}).get("columns", []))
    except Exception:
        return pd.DataFrame()
    valid_tickers = ["IMOEX"] + list(INDEX_META.keys())
    if "SECID" not in mkt.columns: mkt["SECID"] = ""
    if "CURRENTVALUE" not in mkt.columns: mkt["CURRENTVALUE"] = 0.0
    if "LASTCHANGEPRCNT" not in mkt.columns: mkt["LASTCHANGEPRCNT"] = 0.0
    if "SECID" not in sec.columns: return pd.DataFrame()
    df = sec[sec["SECID"].isin(valid_tickers)][["SECID", "SHORTNAME"]].merge(
        mkt[["SECID", "CURRENTVALUE", "LASTCHANGEPRCNT"]], on="SECID", how="left"
    )
    df["CURRENTVALUE"] = pd.to_numeric(df["CURRENTVALUE"], errors="coerce").fillna(0)
    df["LASTCHANGEPRCNT"] = pd.to_numeric(df["LASTCHANGEPRCNT"], errors="coerce").fillna(0)
    return df


@st.cache_data(ttl=None, show_spinner=False)
def fetch_extreme_close(ticker: str, date_val, market: str = "index") -> tuple[float, str]:
    try:
        if isinstance(date_val, str): d = datetime.strptime(date_val, "%d.%m.%Y")
        elif isinstance(date_val, datetime): d = date_val
        elif isinstance(date_val, date): d = datetime.combine(date_val, datetime.min.time())
        else: return 0.0, "-"
    except Exception:
        return 0.0, "-"
    monday = d - timedelta(days=d.isoweekday() - 1)
    friday = monday + timedelta(days=4)
    today = datetime.now()
    if friday > today: friday = today
    frm, till = monday.strftime("%Y-%m-%d"), friday.strftime("%Y-%m-%d")
    if market == "index":
        url = ISS_HISTORY.format(market="index", ticker=ticker)
    else:
        url = f"https://iss.moex.com/iss/history/engines/stock/markets/shares/boards/TQBR/securities/{ticker}.json"
    try:
        r = _session().get(url, params={"from": frm, "till": till, "iss.meta": "off"}, timeout=10)
        r.raise_for_status()
        hist = pd.DataFrame(r.json()["history"]["data"], columns=r.json()["history"]["columns"])
        if hist.empty or "CLOSE" not in hist.columns: return 0.0, "-"
        last_row = hist.sort_values("TRADEDATE").iloc[-1]
        return float(last_row["CLOSE"]), str(last_row["TRADEDATE"])
    except Exception:
        return 0.0, "-"


@st.cache_data(ttl=None, show_spinner=False)
def fetch_many_extreme_closes(tickers: list[str], date_val) -> dict[str, float]:
    result = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=15) as executor:
        future_to_ticker = {executor.submit(fetch_extreme_close, t, date_val, "shares"): t for t in tickers}
        try:
            for future in concurrent.futures.as_completed(future_to_ticker, timeout=60):
                t = future_to_ticker[future]
                try:
                    price, _ = future.result(timeout=5)
                    result[t] = price
                except Exception:
                    result[t] = 0.0
        except concurrent.futures.TimeoutError:
            pass
    return result


@st.cache_data(ttl=86400, show_spinner=False)
def fetch_dividends_dohod(ticker: str) -> dict:
    url = f"https://www.dohod.ru/ik/analytics/dividend/{ticker.lower()}"
    result = {"div_12m": 0.0, "dsi": 0.0}
    try:
        r = _session().get(url, timeout=(10, 15))
        if r.status_code != 200: return result
        soup = BeautifulSoup(r.text,

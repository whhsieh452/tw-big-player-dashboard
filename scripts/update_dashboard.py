#!/usr/bin/env python3
"""Fetch latest TWSE/TPEx/TAIFEX post-market data and update data/margin_data.json & index.html.
Uses only Python 3 standard library so no extra pip dependencies are needed in GitHub Actions.
Features:
- Backfills recent estimated/missing margin rows within the last 10 entries.
- Catches up ALL missing weekdays between data[-1]['date'] and today (immune to GitHub Actions cron delay past midnight!).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import urllib.request
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Taipei")
UA = "Mozilla/5.0 (compatible; tw-margin-dashboard/1.2)"
DATA_PATH = "data/margin_data.json"
HTML_PATH = "index.html"
MAX_DAYS = 60
BACKFILL_LOOKBACK = 10
CATCHUP_MAX_CAL_DAYS = 14


def fetch_json(url: str, timeout: int = 20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def parse_num(s) -> float | None:
    if s is None:
        return None
    s = str(s).strip().replace(",", "").replace("%", "")
    if not s or s in ("-", "--", "N/A"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fetch_twse_index(yyyymmdd: str) -> float | None:
    url = f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date={yyyymmdd}&response=json"
    try:
        d = fetch_json(url)
        rows = d.get("data", [])
        if not rows:
            return None
        target_roc = f"{int(yyyymmdd[:4]) - 1911}/{yyyymmdd[4:6]}/{yyyymmdd[6:8]}"
        for r in rows:
            if r[0].strip() == target_roc:
                return parse_num(r[4])
    except Exception as e:
        print(f"[WARN] TWSE index fetch failed ({yyyymmdd}): {e}")
    return None


def fetch_twse_turnover(yyyymmdd: str) -> float | None:
    url = f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date={yyyymmdd}&response=json"
    try:
        d = fetch_json(url)
        target_roc = f"{int(yyyymmdd[:4]) - 1911}/{yyyymmdd[4:6]}/{yyyymmdd[6:8]}"
        for r in d.get("data", []):
            if r[0].strip() == target_roc:
                val = parse_num(r[2])
                return round(val / 1e8, 0) if val is not None else None
    except Exception as e:
        print(f"[WARN] TWSE turnover fetch failed ({yyyymmdd}): {e}")
    return None


def fetch_twse_inst(yyyymmdd: str) -> dict:
    url = f"https://www.twse.com.tw/rwd/zh/fund/BFI82U?type=day&dayDate={yyyymmdd}&response=json"
    out = {}
    try:
        d = fetch_json(url)
        for r in d.get("data", []):
            name = r[0].strip()
            net = parse_num(r[3])
            if net is None:
                continue
            net_yi = round(net / 1e8, 2)
            if "自營商(自行買賣)" in name:
                out["dealerProp"] = net_yi
            elif "自營商(避險)" in name:
                out["dealerHedge"] = net_yi
            elif "投信" in name:
                out["trust"] = net_yi
            elif "外資及陸資(不含外資自營商)" in name:
                out["foreign"] = net_yi
            elif "合計" in name:
                out["instTotal"] = net_yi
        if "dealerProp" in out and "dealerHedge" in out:
            out["dealer"] = round(out["dealerProp"] + out["dealerHedge"], 2)
    except Exception as e:
        print(f"[WARN] TWSE BFI82U fetch failed ({yyyymmdd}): {e}")
    return out


def fetch_twse_margin(yyyymmdd: str) -> dict:
    url = f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={yyyymmdd}&selectType=MS&response=json"
    out = {}
    try:
        d = fetch_json(url)
        tables = d.get("tables", [])
        if not tables:
            return out
        rows = tables[0].get("data", [])
        for r in rows:
            label = str(r[0]).strip()
            if "融券" in label and "交易單位" in label:
                prev_s = parse_num(r[4])
                curr_s = parse_num(r[5])
                if curr_s is not None:
                    out["shortBal"] = int(curr_s)
                if curr_s is not None and prev_s is not None:
                    out["shortDiff"] = int(curr_s - prev_s)
            elif "融資金額" in label:
                prev_m = parse_num(r[4])
                curr_m = parse_num(r[5])
                if curr_m is not None:
                    out["marginBal"] = round(curr_m / 1e5, 2)  # 仟元 -> 億元
                if curr_m is not None and prev_m is not None:
                    out["marginDiff"] = round((curr_m - prev_m) / 1e5, 2)
    except Exception as e:
        print(f"[WARN] TWSE MI_MARGN fetch failed ({yyyymmdd}): {e}")
    return out


def fetch_tpex_index(yyyy_mm_dd: str) -> float | None:
    url = f"https://www.tpex.org.tw/www/zh-tw/afterTrading/indexSummary?date={yyyy_mm_dd}&response=json"
    try:
        d = fetch_json(url)
        row0 = d["tables"][0]["data"][0]
        return parse_num(row0[1])
    except Exception as e:
        print(f"[WARN] TPEx index fetch failed ({yyyy_mm_dd}): {e}")
    return None


def fetch_tpex_margin(yyyy_mm_dd: str) -> dict:
    url = f"https://www.tpex.org.tw/www/zh-tw/margin/balance?date={yyyy_mm_dd}&response=json"
    out = {}
    try:
        d = fetch_json(url)
        summary = d["tables"][0]["summary"]
        r1 = summary[1]  # 融資金(仟元)
        prev_b = parse_num(r1[2])
        curr_b = parse_num(r1[6])
        if curr_b is not None:
            out["otcMarginBal"] = round(curr_b / 1e5, 2)
        if curr_b is not None and prev_b is not None:
            out["otcMarginDiff"] = round((curr_b - prev_b) / 1e5, 2)
    except Exception as e:
        print(f"[WARN] TPEx margin fetch failed ({yyyy_mm_dd}): {e}")
    return out


def build_row(d_obj: dt.date, prev: dict) -> dict | None:
    yyyymmdd = d_obj.strftime("%Y%m%d")
    date_slash = d_obj.strftime("%Y/%m/%d")
    taiex = fetch_twse_index(yyyymmdd)
    if taiex is None:
        return None

    inst = fetch_twse_inst(yyyymmdd)
    margin = fetch_twse_margin(yyyymmdd)
    turnover = fetch_twse_turnover(yyyymmdd)
    otc_idx = fetch_tpex_index(date_slash)
    otc_m = fetch_tpex_margin(date_slash)

    has_official_margin = (margin.get("marginBal") is not None and margin.get("marginDiff") is not None)

    factor = (taiex / prev["taiex"]) if prev.get("taiex") else 1.0
    est_maint = round((prev.get("maintRatio") or 160.0) * factor, 2)
    est_exetf = round((prev.get("exEtfRatio") or 148.0) * factor, 2) if prev.get("exEtfRatio") else None
    otc_factor = (otc_idx / prev["otcIndex"]) if (otc_idx and prev.get("otcIndex")) else factor
    est_otc_ratio = round((prev.get("otcMaintRatio") or 155.0) * otc_factor, 2) if prev.get("otcMaintRatio") else None

    return {
        "date": date_slash,
        "marginDiff": margin.get("marginDiff", 0.0),
        "marginBal": margin.get("marginBal", prev.get("marginBal")),
        "shortDiff": margin.get("shortDiff", 0),
        "shortBal": margin.get("shortBal", prev.get("shortBal")),
        "maintRatio": est_maint,
        "taiex": taiex,
        "foreign": inst.get("foreign", 0.0),
        "trust": inst.get("trust", 0.0),
        "dealer": inst.get("dealer", 0.0),
        "instTotal": inst.get("instTotal", 0.0),
        "exEtfBal": prev.get("exEtfBal"),
        "exEtfDiff": 0.0,
        "exEtfRatio": est_exetf,
        "otcIndex": otc_idx,
        "otcMarginBal": otc_m.get("otcMarginBal"),
        "otcMarginDiff": otc_m.get("otcMarginDiff"),
        "otcMaintRatio": est_otc_ratio,
        "otcShortBal": None,
        "foreignFutOI": None,
        "trustFutOI": None,
        "dealerFutOI": None,
        "instFutNetOI": None,
        "sblSellAmt": None,
        "basis": None,
        "isEst": not has_official_margin,
        "mtxRetail": None,
        "tmfRetail": None,
        "pcRatioVol": None,
        "pcRatioOI": None,
        "turnover": turnover,
        "usdTwd": None,
        "govBank": None,
        "dealerProp": inst.get("dealerProp"),
        "dealerHedge": inst.get("dealerHedge"),
        "upCnt": None,
        "dnCnt": None,
        "limitUp": None,
        "limitDown": None,
        "eventTag": None,
    }


def backfill_recent_rows(data: list[dict]) -> int:
    """Re-fetch official TWSE/TPEx margin data for recent rows that are still estimated or missing."""
    updated = 0
    start_idx = max(0, len(data) - BACKFILL_LOOKBACK)
    for i in range(start_idx, len(data)):
        r = data[i]
        d_slash = r.get("date", "")
        if not d_slash:
            continue
        needs_twse = bool(r.get("isEst")) or r.get("marginBal") is None or (r.get("marginDiff") in (None, 0, 0.0))
        needs_otc = r.get("otcMarginBal") is None
        if not (needs_twse or needs_otc):
            continue

        d_compact = d_slash.replace("/", "")
        row_changed = False

        if needs_twse:
            m = fetch_twse_margin(d_compact)
            if m.get("marginBal") is not None and m.get("marginDiff") is not None:
                r["marginBal"] = m["marginBal"]
                r["marginDiff"] = m["marginDiff"]
                if m.get("shortBal") is not None:
                    r["shortBal"] = m["shortBal"]
                if m.get("shortDiff") is not None:
                    r["shortDiff"] = m["shortDiff"]
                r["isEst"] = False
                row_changed = True
                print(
                    f"[BACKFILL] {d_slash} TWSE margin updated: "
                    f"bal={r['marginBal']}, diff={r['marginDiff']:+.2f}, isEst=False"
                )

        if needs_otc:
            om = fetch_tpex_margin(d_slash)
            if om.get("otcMarginBal") is not None:
                r["otcMarginBal"] = om["otcMarginBal"]
                if om.get("otcMarginDiff") is not None:
                    r["otcMarginDiff"] = om["otcMarginDiff"]
                row_changed = True
                print(f"[BACKFILL] {d_slash} TPEx margin updated: otcMarginBal={r['otcMarginBal']}")

        if row_changed:
            updated += 1
    return updated


def main() -> None:
    now = dt.datetime.now(TZ)
    today = now.date()
    ts_str = now.strftime("%Y/%m/%d %H:%M")

    with open(DATA_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)

    print(f"Run at {ts_str} Asia/Taipei | Current latest row: {data[-1]['date']}")

    backfilled = backfill_recent_rows(data)
    changed = backfilled > 0

    # Catch up ALL missing weekdays between latest row and today
    last_date = dt.datetime.strptime(data[-1]["date"], "%Y/%m/%d").date()
    min_start = today - dt.timedelta(days=CATCHUP_MAX_CAL_DAYS)
    start_date = max(last_date + dt.timedelta(days=1), min_start)

    d_cur = start_date
    added_days = 0
    while d_cur <= today:
        if d_cur.weekday() < 5:
            d_slash = d_cur.strftime("%Y/%m/%d")
            print(f"[CATCHUP] Checking {d_slash}...")
            new_row = build_row(d_cur, data[-1])
            if new_row is not None:
                data.append(new_row)
                data = data[-MAX_DAYS:]
                added_days += 1
                changed = True
                print(
                    f"[ADDED] {d_slash}: taiex={new_row['taiex']}, "
                    f"marginBal={new_row['marginBal']}, marginDiff={new_row['marginDiff']:+.2f}, "
                    f"isEst={new_row['isEst']}"
                )
            else:
                print(f"[SKIP] {d_slash}: no TWSE closing index yet (holiday or before close).")
        d_cur += dt.timedelta(days=1)

    if not changed:
        print("No updates needed. Exiting cleanly.")
        return

    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    with open(HTML_PATH, "r", encoding="utf-8") as f:
        html = f.read()

    m = re.search(r"(const RAW_DATA = )(\[.*?\])(;)", html, re.S)
    if not m:
        raise RuntimeError("RAW_DATA marker not found in index.html")
    html = html[: m.start()] + m.group(1) + json.dumps(data, ensure_ascii=False) + m.group(3) + html[m.end() :]

    html = re.sub(r"資料基準日 \d{4}/\d{2}/\d{2}", f"資料基準日 {data[-1]['date']}", html)
    html = re.sub(
        r'(<strong id="last-updated-time"[^>]*>)[^<]*(</strong>)',
        rf"\g<1>{ts_str}\g<2>",
        html,
    )
    html = re.sub(
        r"\d{4}/\d{2}/\d{2} – \d{4}/\d{2}/\d{2}",
        f"{data[0]['date']} – {data[-1]['date']}",
        html,
    )

    with open(HTML_PATH, "w", encoding="utf-8") as f:
        f.write(html)

    print(
        f"Updated index.html & {DATA_PATH} "
        f"(backfilled={backfilled}, added={added_days}, latest={data[-1]['date']}) at {ts_str}"
    )


if __name__ == "__main__":
    main()

import csv
import io
import json
import re
import datetime
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data" / "dashboard_data.json"
INDEX_PATH = ROOT / "index.html"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; TW-BigPlayer-Dashboard/1.0; +https://github.com/)"
}

TW_TZ = ZoneInfo("Asia/Taipei")

def to_float(v, default=None):
    if v is None:
        return default
    s = str(v).replace(",", "").replace("+", "").replace(" ", "").strip()
    if s in ("", "--", "---", "除息", "除權", "X"):
        return default
    try:
        return float(s)
    except Exception:
        return default

def to_int(v, default=0):
    f = to_float(v, None)
    return int(round(f)) if f is not None else default

def calc_streak(vals):
    if not vals:
        return 0
    last = vals[-1]
    if last == 0:
        return 0
    sign = 1 if last > 0 else -1
    cnt = 0
    for v in reversed(vals):
        if (sign > 0 and v > 0) or (sign < 0 and v < 0):
            cnt += 1
        else:
            break
    return sign * cnt

def get_json(url, timeout=20):
    r = requests.get(url, headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    return r.json()

def fetch_yahoo_20d(symbol):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=2mo&interval=1d"
    try:
        payload = get_json(url, timeout=12)
        res = payload.get("chart", {}).get("result")
        if not res:
            return None
        ts_list = res[0].get("timestamp", [])
        quote = res[0].get("indicators", {}).get("quote", [{}])[0]
        closes = quote.get("close", [])
        vols = quote.get("volume", [])
        bars = []
        for ts, c, v in zip(ts_list, closes, vols):
            if c is None or c <= 0:
                continue
            dt = datetime.datetime.fromtimestamp(ts, tz=TW_TZ)
            bars.append((dt.strftime("%Y-%m-%d"), round(float(c), 2), int(v or 0)))
        return bars if len(bars) >= 20 else None
    except Exception:
        return None

def parse_twse_bfi82u(bfi):
    res = {"foreign": 0.0, "trust": 0.0, "dealer": 0.0, "total": 0.0}
    for row in bfi.get("data", []):
        name = str(row[0])
        net_yi = to_float(row[3], 0.0) / 1e8
        if "自營商" in name:
            res["dealer"] += net_yi
        elif "投信" in name:
            res["trust"] += net_yi
        elif "外資及陸資" in name:
            res["foreign"] += net_yi
        elif "合計" in name:
            res["total"] = net_yi
    return {k: round(v, 2) for k, v in res.items()}

def fetch_taifex_pc_ratio(today_slash):
    # Best effort fetch from TAIFEX CSV download
    try:
        url = "https://www.taifex.com.tw/cht/3/pcRatioDown"
        r = requests.post(url, data={"queryStartDate": today_slash, "queryEndDate": today_slash}, headers=HEADERS, timeout=15)
        text = r.content.decode("big5", errors="ignore")
        lines = [ln.strip() for ln in text.splitlines() if ln.strip() and today_slash in ln]
        if lines:
            parts = [p.strip() for p in lines[0].split(",")]
            if len(parts) >= 7:
                return round(to_float(parts[3], 0.0), 2), round(to_float(parts[6], 0.0), 2)
    except Exception:
        pass
    return None, None

def fetch_tdcc_map():
    url = "https://openapi.tdcc.com.tw/v1/opendata/1-5"
    r = requests.get(url, headers=HEADERS, timeout=45)
    r.raise_for_status()
    rows = r.json()
    agg = {}
    for row in rows:
        code = str(row.get("證券代號", "")).strip()
        if not code:
            continue
        lvl = to_int(row.get("持股分級"), 0)
        people = to_int(row.get("人數"), 0)
        shares = to_int(row.get("股數"), 0)
        pct = to_float(row.get("占集保庫存數比例%"), 0.0) or 0.0
        cur = agg.setdefault(code, {"holders": 0, "totalLots": 0.0, "big400Pct": 0.0, "big1000Pct": 0.0, "big400Lots": 0.0, "big1000Lots": 0.0, "date": str(row.get("\ufeff資料日期", row.get("資料日期", ""))).strip()})
        if 1 <= lvl <= 15:
            cur["holders"] += people
            cur["totalLots"] += shares / 1000.0
        if 12 <= lvl <= 15:
            cur["big400Pct"] += pct
            cur["big400Lots"] += shares / 1000.0
        if lvl == 15:
            cur["big1000Pct"] += pct
            cur["big1000Lots"] += shares / 1000.0
    return agg

def run_for_date(target_date: datetime.date, updated_stamp: str) -> bool:
    today_ymd = target_date.strftime("%Y%m%d")
    today_iso = target_date.strftime("%Y-%m-%d")
    today_md = target_date.strftime("%m/%d")
    today_slash = target_date.strftime("%Y/%m/%d")

    print(f"[{updated_stamp} TW] Checking TWSE BFI82U for {today_iso}...")
    bfi = get_json(f"https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json&dayDate={today_ymd}&type=day")
    if bfi.get("stat") != "OK" or not bfi.get("data"):
        print(f"  -> {today_iso}: market closed or post-market data not published yet. Skipping.")
        return False

    with open(DATA_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)

    prev_latest = data["meta"].get("latestDate", "")
    if prev_latest == today_iso:
        print(f"Data for {today_iso} already exists; refreshing timestamp & Yahoo technicals only.")

    # Fetch TWSE datasets (best-effort: skip unpublished evening endpoints like MI_MARGN when triggered early)
    def safe_get_json(label: str, url: str) -> dict:
        try:
            res = get_json(url)
            if isinstance(res, dict) and res.get("stat") in (None, "OK"):
                return res
            print(f"  [SKIP] TWSE {label}: stat={res.get('stat') if isinstance(res, dict) else 'invalid'}")
        except Exception as e:
            print(f"  [SKIP] TWSE {label} failed: {e}")
        return {}

    t86 = safe_get_json("T86", f"https://www.twse.com.tw/rwd/zh/fund/T86?response=json&date={today_ymd}&selectType=ALLBUT0999")
    mi = safe_get_json("MI_INDEX", f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&date={today_ymd}&type=ALLBUT0999")
    mg = safe_get_json("MI_MARGN", f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?response=json&date={today_ymd}&selectType=ALL")
    sbl = safe_get_json("TWT93U", f"https://www.twse.com.tw/rwd/zh/marginTrading/TWT93U?response=json&date={today_ymd}")
    dt = safe_get_json("TWTB4U", f"https://www.twse.com.tw/rwd/zh/dayTrading/TWTB4U?response=json&date={today_ymd}")

    twse_flow = {}
    for row in t86.get("data", []):
        if len(row) > 11:
            code = row[0].strip()
            twse_flow[code] = (round(to_int(row[4]) / 1000), round(to_int(row[10]) / 1000), round(to_int(row[11]) / 1000), round(to_int(row[-1]) / 1000))

    twse_px = {}
    if mi.get("tables") and len(mi["tables"]) > 8:
        for row in mi["tables"][8].get("data", []):
            if len(row) > 10:
                code = row[0].strip()
                vol_lots = round(to_int(row[2]) / 1000)
                close = to_float(row[8])
                sign_html = str(row[9])
                chg_abs = to_float(row[10], 0.0) or 0.0
                chg = -chg_abs if "-" in sign_html else (chg_abs if "+" in sign_html else 0.0)
                if close and close > 0:
                    prev = close - chg
                    twse_px[code] = (close, round(chg, 2), round(chg / prev * 100.0, 2) if prev > 0 else 0.0, vol_lots)

    twse_margin = {}
    if mg.get("tables") and len(mg["tables"]) > 1:
        for row in mg["tables"][1].get("data", []):
            if len(row) > 12:
                code = row[0].strip()
                mb, mp = to_int(row[6]), to_int(row[5])
                sb, sp = to_int(row[12]), to_int(row[11])
                twse_margin[code] = (mb, mb - mp, sb, sb - sp)

    twse_sbl = {}
    for row in sbl.get("data", []):
        if len(row) > 8:
            code = row[0].strip()
            prev_s = to_int(row[8])
            cur_s = to_int(row[12]) if len(row) > 12 else prev_s
            twse_sbl[code] = (cur_s, cur_s - prev_s)

    twse_dt = {}
    if dt.get("tables") and len(dt["tables"]) > 1:
        for row in dt["tables"][1].get("data", []):
            # Afternoon unpublished TWTB4U returns only 3 columns (eligible list without volume yet)
            if len(row) > 3:
                twse_dt[row[0].strip()] = round(to_int(row[3]) / 1000)

    # Best-effort TPEx OpenAPI
    tpex_flow, tpex_px = {}, {}
    try:
        t3i = get_json("https://www.tpex.org.tw/openapi/v1/tpex_3insti_daily_trading", timeout=20)
        for row in t3i:
            code = str(row.get("SecuritiesCompanyCode", "")).strip()
            fnet = round(to_int(row.get("ForeignInvestorsInclude MainlandAreaInvestors-Difference", row.get("Foreign Investors include Mainland Area Investors (Foreign Dealers excluded)-Difference", 0))) / 1000)
            tnet = round(to_int(row.get("SecuritiesInvestmentTrustCompanies-Difference", 0)) / 1000)
            dnet = round(to_int(row.get("Dealers-Difference", 0)) / 1000)
            tot = round(to_int(row.get("TotalDifference", 0)) / 1000)
            tpex_flow[code] = (fnet, tnet, dnet, tot)
    except Exception as e:
        print(f"TPEx 3i fetch skipped: {e}")

    try:
        tc = get_json("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes", timeout=20)
        for row in tc:
            code = str(row.get("SecuritiesCompanyCode", "")).strip()
            close = to_float(row.get("Close"))
            chg = to_float(row.get("Change"), 0.0) or 0.0
            vol_lots = round(to_int(row.get("TradingShares", 0)) / 1000)
            if close and close > 0:
                prev = close - chg
                tpex_px[code] = (close, round(chg, 2), round(chg / prev * 100.0, 2) if prev > 0 else 0.0, vol_lots)
    except Exception as e:
        print(f"TPEx close fetch skipped (will use Yahoo fallback): {e}")

    # Check TDCC OpenAPI on every run (catches holiday Thursday closings like 12/24 & 12/31 too!)
    tdcc_map = {}
    tdcc_iso = ""
    try:
        cand_map = fetch_tdcc_map()
        sample_dt = next((v.get("date", "") for v in cand_map.values() if v.get("date")), "")
        if len(sample_dt) == 8 and sample_dt.isdigit():
            tdcc_iso = f"{sample_dt[:4]}-{sample_dt[4:6]}-{sample_dt[6:8]}"
        prev_tdcc = data.get("meta", {}).get("tdccDate", "")
        if tdcc_iso and tdcc_iso > prev_tdcc:
            tdcc_map = cand_map
            print(f"  [TDCC NEW] {prev_tdcc} -> {tdcc_iso} ({len(tdcc_map)} codes)")
        else:
            print(f"  [TDCC] latest on API is {tdcc_iso or 'unknown'} (already synced: {prev_tdcc})")
    except Exception as e:
        print(f"TDCC fetch skipped: {e}")

    # Yahoo Finance 20d OHLCV
    twii_bars = fetch_yahoo_20d("^TWII")
    twii_ret20 = round((twii_bars[-1][1] - twii_bars[-20][1]) / twii_bars[-20][1] * 100.0, 2) if twii_bars else data["meta"].get("twiiRet20dPct", 0.0)
    data["meta"]["twiiRet20dPct"] = twii_ret20

    yahoo_results = {}
    with ThreadPoolExecutor(max_workers=10) as ex:
        fut_map = {ex.submit(fetch_yahoo_20d, f"{s['code']}.{'TWO' if s.get('market') == '上櫃' else 'TW'}"): s["code"] for s in data["stocks"]}
        for fut in as_completed(fut_map):
            bars = fut.result()
            if bars:
                yahoo_results[fut_map[fut]] = bars

    # Roll dates5d
    new_dates5d = [d for d in data["meta"]["dates5d"] if d != today_iso]
    new_dates5d.append(today_iso)
    new_dates5d = new_dates5d[-5:]
    data["meta"]["latestDate"] = today_iso
    data["meta"]["dates5d"] = new_dates5d
    data["meta"]["lastUpdated"] = updated_stamp
    sd = data["meta"]["sourceDates"]
    if twse_flow:
        sd["twseFlow"] = today_iso
    if twse_margin:
        sd["twseMargin"] = today_iso
    if twse_dt:
        sd["dayTrade"] = today_iso
    if tpex_flow:
        sd["tpexFlow"] = today_iso

    # Market flow 5d
    bfi_parsed = parse_twse_bfi82u(bfi)
    mf = [x for x in data["marketFlow5d"] if x["date"] != today_iso and x["date"] >= new_dates5d[0]]
    mf.append({"date": today_iso, **bfi_parsed})
    data["marketFlow5d"] = mf[-5:]

    # Best-effort TAIFEX P/C Ratio update
    vol_pcr, oi_pcr = fetch_taifex_pc_ratio(today_slash)
    if vol_pcr is not None and oi_pcr is not None:
        sf = [x for x in data["sentiment5d"] if x["date"] != today_iso and x["date"] >= new_dates5d[0]]
        prev_s = sf[-1] if sf else {}
        taiex_c = twii_bars[-1][1] if twii_bars else prev_s.get("taiexClose", 0)
        sf.append({
            "date": today_iso,
            "volPCR": vol_pcr,
            "oiPCR": oi_pcr,
            "basis": prev_s.get("basis", 0.0),
            "retailMtx": prev_s.get("retailMtx", 0.0),
            "retailLong": prev_s.get("retailLong", 0),
            "retailShort": prev_s.get("retailShort", 0),
            "govBankYi": prev_s.get("govBankYi", 0.0),
            "taiexClose": taiex_c,
            "txfClose": prev_s.get("txfClose", taiex_c),
        })
        data["sentiment5d"] = sf[-5:]
        sd["sentiment"] = today_iso

    # Update stocks
    for s in data["stocks"]:
        code = s["code"]
        mkt = s.get("market")
        bars = yahoo_results.get(code)
        if mkt == "上市" and code in twse_px:
            s["close"], s["change"], s["changePct"], s["volumeLots"] = twse_px[code]
        elif mkt == "上櫃" and code in tpex_px:
            s["close"], s["change"], s["changePct"], s["volumeLots"] = tpex_px[code]
        elif bars and len(bars) >= 2:
            c1, c_prev = bars[-1][1], bars[-2][1]
            chg = round(c1 - c_prev, 2)
            s["close"], s["change"], s["changePct"], s["volumeLots"] = c1, chg, round(chg / c_prev * 100.0, 2) if c_prev > 0 else 0.0, round(bars[-1][2] / 1000)

        fl = twse_flow.get(code) if mkt == "上市" else tpex_flow.get(code)
        if fl:
            fnet, tnet, dnet, tot = fl
            s["foreignNet"], s["trustNet"], s["dealerNet"], s["totalNet"] = fnet, tnet, dnet, tot
            s["estAmountYi"] = round(tot * 1000 * (s.get("close") or 0) / 1e8, 2)
            d5 = [x for x in s.get("daily5d", []) if x["date"] != today_iso and x["date"] >= new_dates5d[0]]
            d5.append({"date": today_iso, "foreign": fnet, "trust": tnet, "dealer": dnet, "total": tot})
            s["daily5d"] = d5[-5:]
            s["foreign5d"] = sum(x["foreign"] for x in s["daily5d"])
            s["trust5d"] = sum(x["trust"] for x in s["daily5d"])
            s["dealer5d"] = sum(x["dealer"] for x in s["daily5d"])
            s["total5d"] = sum(x["total"] for x in s["daily5d"])
            s["estAmount5dYi"] = round(s["total5d"] * 1000 * (s.get("close") or 0) / 1e8, 2)
            s["foreignStreak"] = calc_streak([x["foreign"] for x in s["daily5d"]])
            s["trustStreak"] = calc_streak([x["trust"] for x in s["daily5d"]])
            s["totalStreak"] = calc_streak([x["total"] for x in s["daily5d"]])

        if tdcc_map and code in tdcc_map:
            td = tdcc_map[code]
            old_400 = s.get("big400Pct")
            old_1000 = s.get("big1000Pct")
            old_h = s.get("holders")
            s["big400Pct"] = round(td["big400Pct"], 2)
            s["big1000Pct"] = round(td["big1000Pct"], 2)
            s["holders"] = td["holders"]
            s["big400Lots"] = round(td["big400Lots"], 1)
            s["big1000Lots"] = round(td["big1000Lots"], 1)
            s["totalTdccLots"] = round(td["totalLots"], 1)
            if old_400 is not None:
                s["big400Chg1w"] = round(s["big400Pct"] - old_400, 2)
            if old_1000 is not None:
                s["big1000Chg1w"] = round(s["big1000Pct"] - old_1000, 2)
            if old_h is not None:
                s["holdersChg1w"] = s["holders"] - old_h
            td_key = tdcc_iso or today_iso
            hist = [h for h in s.get("tdccHistory", []) if h["date"] != td_key]
            hist.append({"date": td_key, "big400Pct": s["big400Pct"], "big1000Pct": s["big1000Pct"], "holders": s["holders"]})
            s["tdccHistory"] = hist[-12:]
            sd["tdcc"] = td_key
            data["meta"]["tdccDate"] = td_key

        vol = s.get("volumeLots") or 0
        s["volSharePct"] = round((s.get("totalNet") or 0) / vol * 100.0, 1) if vol > 0 else 0.0
        tot_lots = s.get("totalTdccLots") or 0
        if tot_lots > 0:
            s["inst1dPct"] = round((s.get("totalNet") or 0) / tot_lots * 100.0, 3)
            s["inst5dPct"] = round((s.get("total5d") or 0) / tot_lots * 100.0, 3)
        b1000_lots = s.get("big1000Lots") or 0
        if b1000_lots > 0:
            s["whale1dPct"] = round((s.get("totalNet") or 0) / b1000_lots * 100.0, 3)
            s["whale5dPct"] = round((s.get("total5d") or 0) / b1000_lots * 100.0, 3)

        if mkt == "上市":
            if code in twse_margin:
                mb, mc, sb, sc = twse_margin[code]
                s["marginBal"], s["marginChg"], s["shortBal"], s["shortChg"] = mb, mc, sb, sc
                s["shortMarginRatio"] = round(sb / mb * 100.0, 2) if mb > 0 else 0.0
            if code in twse_sbl:
                s["sblBal"], s["sblChg"] = twse_sbl[code]
            if code in twse_dt and vol > 0:
                s["dayTradePct"] = round(twse_dt[code] / vol * 100.0, 2)

        if bars and len(bars) >= 20:
            last20 = bars[-20:]
            c0, c1, last_vol = last20[0][1], last20[-1][1], last20[-1][2]
            ma20 = sum(c for _, c, _ in last20) / 20.0
            s["ma20"] = round(ma20, 2)
            s["ma20BiasPct"] = round((c1 - ma20) / ma20 * 100.0, 2)
            s["aboveMa20"] = bool(c1 >= ma20)
            prev_vols = [v for _, _, v in last20[-6:-1] if v > 0]
            s["volRatio5d"] = round(last_vol / (sum(prev_vols) / len(prev_vols)), 2) if (last_vol and len(prev_vols) >= 3) else None
            ret20 = round((c1 - c0) / c0 * 100.0, 2)
            s["ret20dPct"] = ret20
            s["rs20d"] = round(ret20 - twii_ret20, 2)
            vol_sum = sum(v for _, _, v in last20 if v > 0)
            if vol_sum > 0:
                vwap = sum(c * v for _, c, v in last20 if v > 0) / vol_sum
                s["vwap20d"] = round(vwap, 2)
                s["vwap20dBiasPct"] = round((c1 - vwap) / vwap * 100.0, 2)
            s["hist20d"] = [[d, c, round(v / 1000)] for d, c, v in last20]

    if tdcc_map and tdcc_iso:
        old_fm = data.get("fullMarketTdcc") or {}
        if old_fm.get("date") and old_fm["date"] != tdcc_iso:
            old_fm["prevDate"] = old_fm["date"]
            old_fm["date"] = tdcc_iso
            data["fullMarketTdcc"] = old_fm

    # Recompute sectorFlow
    sec_map = {}
    for s in data["stocks"]:
        sec = s.get("sector") or "其他"
        cur = sec_map.setdefault(sec, {"sector": sec, "count": 0, "net1dYi": 0.0, "net5dYi": 0.0, "foreign1dYi": 0.0, "trust1dYi": 0.0})
        cur["count"] += 1
        cur["net1dYi"] += s.get("estAmountYi") or 0.0
        cur["net5dYi"] += s.get("estAmount5dYi") or 0.0
        px_c = s.get("close") or 0
        cur["foreign1dYi"] += (s.get("foreignNet") or 0) * 1000 * px_c / 1e8
        cur["trust1dYi"] += (s.get("trustNet") or 0) * 1000 * px_c / 1e8
    sec_list = [{**v, "net1dYi": round(v["net1dYi"], 2), "net5dYi": round(v["net5dYi"], 2), "foreign1dYi": round(v["foreign1dYi"], 2), "trust1dYi": round(v["trust1dYi"], 2)} for v in sec_map.values()]
    sec_list.sort(key=lambda x: x["net1dYi"], reverse=True)
    data["sectorFlow"] = sec_list

    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))

    html = INDEX_PATH.read_text(encoding="utf-8")
    compact = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    m = re.search(r"const MARKET_DATA = \{.*?\};", html, flags=re.S)
    if m:
        html = html[:m.start()] + f"const MARKET_DATA = {compact};" + html[m.end():]
    html = re.sub(r"最新交易日 \d{4}-\d{2}-\d{2}", f"最新交易日 {today_iso}", html)
    html = re.sub(r"當日 \(\d{2}/\d{2}\)", f"當日 ({today_md})", html)
    html = re.sub(r"最後更新：\d{4}-\d{2}-\d{2} \d{2}:\d{2}", f"最後更新：{updated_stamp}", html)
    INDEX_PATH.write_text(html, encoding="utf-8")
    print(f"Successfully updated {today_iso} -> index.html & data/dashboard_data.json at {updated_stamp}!")
    return True


def main():
    now_tw = datetime.datetime.now(TW_TZ)
    today = now_tw.date()
    updated_stamp = now_tw.strftime("%Y-%m-%d %H:%M")

    with open(DATA_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    latest_str = data.get("meta", {}).get("latestDate", "")
    if latest_str:
        latest_date = datetime.date.fromisoformat(latest_str)
    else:
        latest_date = today

    min_start = today - datetime.timedelta(days=10)
    start_date = max(latest_date + datetime.timedelta(days=1), min_start)

    d_cur = start_date
    updated_any = False
    while d_cur <= today:
        if d_cur.weekday() < 5:  # Mon-Fri only
            if run_for_date(d_cur, updated_stamp):
                updated_any = True
        d_cur += datetime.timedelta(days=1)

    if not updated_any:
        print(f"[{updated_stamp} TW] No new trading day data found (latest={latest_str}).")


if __name__ == "__main__":
    main()

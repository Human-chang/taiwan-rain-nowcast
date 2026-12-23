"""過去的雨量：某個地點某一天、某個時刻，附近雨量站量到多少。不用授權碼。

昨天以前用氣象署 CODiS (從設站開始都有)，今天用公開的雨量站歷史檔。
CODiS 查不到時，最近兩週的單日也改用歷史檔。缺的時數一律標出來，不當成 0。
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import numpy as np

from . import cwa

NEAR_KM = 15
STATIONS = 3
WET_MM = 0.5                            # 多數雨量站一次最少記 0.5 mm
KEPT_DAYS = 14                          # 公開的歷史檔保留約 15 天
MAX_DAYS = 366
HOUR = timedelta(hours=1)
SOURCES = {"codis": "中央氣象署 CODiS 氣候觀測資料查詢服務", "open_data": "中央氣象署開放資料"}


def look(client, places, first, last, now):
    """places：[{name, lat, lon, at}]，at 是 None 或 first 那天的某個時刻。first、last 是日期。"""
    today = now.date()
    if last > today:
        raise cwa.CwaError("這一天還沒到。要查接下來會不會下雨，請不要加 --past。")
    if first > last or (last - first).days >= MAX_DAYS:
        raise cwa.CwaError(f"日期要由早到晚，一次最多 {MAX_DAYS} 天。")
    if first < last == today:
        raise cwa.CwaError("一段日期只能查到昨天，今天請另外查。")
    if first < last and any(p["at"] for p in places):
        raise cwa.CwaError("指定時刻（@時:分）只能查一天，不能查一段日期。")
    if last == today:
        return _open_data(client, places, first, now)
    try:
        out = _codis(client, places, first, last)
    except cwa.CwaError as e:
        if first < last or (today - first).days > KEPT_DAYS:
            raise
        try:
            return [{**d, "note": f"{str(e).rstrip('。')}。這次改用公開雨量檔，只有最近約 {KEPT_DAYS} 天。"} for d in _open_data(client, places, first, now)]
        except cwa.CwaError:
            raise e from None                                    # 兩邊都不行，說原本的原因
    if first == last and (today - first).days <= KEPT_DAYS:      # 剛過午夜，昨天的可能還沒上架
        redo = [k for k, d in enumerate(out) if not d["stations"]]
        try:
            for k, d in zip(redo, _open_data(client, [places[k] for k in redo], first, now) if redo else []):
                out[k] = {**d, "note": "CODiS 沒有附近的站這一天的資料，這次改用公開雨量檔。"}
        except cwa.CwaError:
            pass                                                 # 公開檔也沒有，就回答查不到
    return out


def _start(day):
    return datetime(day.year, day.month, day.day, tzinfo=cwa.TZ)


def _km(p, lon, lat):
    return float(np.hypot((lon - p["lon"]) * 111.3 * np.cos(np.radians(p["lat"])), (lat - p["lat"]) * 110.9))


def _hour_end(t):
    """t 在哪一個整點小時裡，回傳那個小時的結尾；剛好整點算後面那個小時。"""
    return t.replace(minute=0, second=0, microsecond=0) + HOUR


# ---- 來源一：CODiS ----
def _codis(client, places, first, last):
    everything = []
    for group in client.codis("station_list")["data"]:
        for s in group["item"]:
            a, b = s.get("stationStartDate") or "", s.get("stationEndDate") or "9999"
            if a <= last.isoformat() and b >= first.isoformat():
                kind = group["stationAttribute"]
                everything.append({"id": s["stationID"], "name": s["stationName"], "lon": float(s["longitude"]), "lat": float(s["latitude"]),
                                   "kind": f"auto_{s['stationID'][:2]}" if kind == "auto" else kind})
    got = {}

    def hours(s):
        if s["id"] not in got:
            found = {}
            a = first
            while a <= last:                                     # 一次一個月
                b = min(a + timedelta(days=30), last)
                reply = client.codis("station", type="report_date", stn_ID=s["id"], stn_type=s["kind"], date=f"{a}T00:00:00.000+08:00",
                                     start=f"{a}T00:00:00", end=f"{b}T23:59:59")
                for row in (reply.get("data") or [{}])[0].get("dts") or []:
                    t = datetime.fromisoformat(row["DataTime"]).replace(tzinfo=cwa.TZ)
                    t += timedelta(minutes=t.minute == 59)       # 一天的最後一筆寫成 23:59
                    found[t] = _codis_mm((row.get("Precipitation") or {}).get("Accumulation"))
                a = b + timedelta(days=1)
            got[s["id"]] = found if any(v[0] is not None for v in found.values()) else {}
        return got[s["id"]]

    out = []
    with ThreadPoolExecutor(STATIONS) as pool:
        for p in places:
            near = sorted(({**s, "km": _km(p, s["lon"], s["lat"])} for s in everything), key=lambda s: s["km"])
            near = [s for s in near if s["km"] <= NEAR_KM][:2 * STATIONS]
            use = [(s, h) for s, h in zip(near[:STATIONS], pool.map(hours, near[:STATIONS])) if h]
            for s in near[STATIONS:]:                            # 有的站那時候沒有雨量，往外再找
                if len(use) < STATIONS and hours(s):
                    use.append((s, hours(s)))
            ends = [_hour_end(p["at"])] if p["at"] else [_start(first) + HOUR * k for k in range(1, 24 * ((last - first).days + 1) + 1)]
            out.append(_result(p, first, last, ends, use, "codis"))
    return out


def _codis_mm(v):
    """(mm, 是不是雨跡)。-9.8 是雨跡，其他負數是故障、缺測或併到後面，都當作不知道。"""
    if v is None:
        return None, False
    v = float(v)
    return (0.0, True) if v == -9.8 else (v, False) if v >= 0 else (None, False)


# ---- 來源二：公開的雨量站歷史檔 ----
def _open_data(client, places, day, now):
    end = _start(day) + 24 * HOUR
    newest = end
    if end > now:                                                # 今天：找最新的一份
        t = now.replace(minute=now.minute // 10 * 10, second=0, microsecond=0)
        newest = next((t - cwa.STEP * k for k in range(6) if _file(client, t - cwa.STEP * k)), None)
        if newest is None:
            raise cwa.CwaError("今天的雨量站資料暫時讀不到，過幾分鐘再試。")
    need = {}
    for n, p in enumerate(places):
        if p["at"] and p["at"] > newest:
            raise cwa.CwaError(f"{p['at']:%H:%M} 還沒有資料，目前到 {newest:%H:%M}。要查接下來會不會下雨，請不要加 --past。")
        need[n] = ([min(_hour_end(p["at"]), newest)] if p["at"]
                   else [t for t in (_start(day) + HOUR * k for k in range(1, 25)) if t <= newest])
    ends = sorted({t for v in need.values() for t in v})
    with ThreadPoolExecutor(6) as pool:
        files = dict(zip(ends, pool.map(lambda t: _file(client, t), ends)))
    if ends and not any(files.values()):
        raise cwa.CwaError("這一天的雨量站資料讀不到，過幾分鐘再試。")
    out = []
    for n, p in enumerate(places):
        near = {}
        for t in need[n]:
            for sid, (name, lon, lat, _, h1) in files[t].items():
                if abs(lat - p["lat"]) < 0.2 and (km := _km(p, lon, lat)) <= NEAR_KM:
                    near.setdefault(sid, ({"id": sid, "name": name, "km": km}, {}))[1][t] = (h1, False)
        use = sorted(near.values(), key=lambda v: v[0]["km"])[:STATIONS]
        out.append(_result(p, day, day, need[n], use, "open_data"))
    return out


def _file(client, t):
    try:
        return client.rain_rows(t)
    except cwa.CwaError:
        return {}


# ---- 整理 ----
def _result(p, first, last, ends, stations, source):
    iso = lambda t: t.isoformat(timespec="minutes")
    rows = []
    for s, mm in stations:
        value = {t: mm.get(t, (None, False)) for t in ends}
        days = []
        if not p["at"]:
            for k in range((last - first).days + 1):
                a = _start(first) + 24 * HOUR * k
                days.append(_day(a, {t: v for t, v in value.items() if a < t <= a + 24 * HOUR}))
        hours = [{"from": iso(t - HOUR), "to": iso(t), "mm": v[0], "trace": v[1]} for t, v in value.items()] if first == last else []
        rows.append({"id": s["id"], "name": s["name"], "km": round(s["km"], 1), "days": days, "hours": hours})
    return {"format": 1, "name": p["name"], "lat": p["lat"], "lon": p["lon"], "from": first.isoformat(), "to": last.isoformat(),
            "asked": p["at"] and iso(p["at"]), "rained": _rained([[v.get(t, (None, False)) for t in ends] for _, v in stations]),
            "stations": rows, "source": source, "note": None}


def _day(a, value):
    iso = lambda t: t.isoformat(timespec="minutes")
    known = {t: v[0] for t, v in value.items() if v[0] is not None}

    def total(keep):
        v = [mm for t, mm in known.items() if keep(t)]
        return round(sum(v), 1) if v else None
    noon = a + 12 * HOUR
    top = max(known, key=known.get) if known and max(known.values()) > 0 else None
    return {"date": a.date().isoformat(), "am": total(lambda t: t <= noon), "pm": total(lambda t: t > noon), "total": total(lambda t: True),
            "max_1h": known[top] if top else 0.0 if known else None, "max_1h_time": top and {"from": iso(top - HOUR), "to": iso(top)},
            "missing_hours": len(value) - len(known), "trace_hours": sum(v[1] for v in value.values())}


def _rained(stations):
    """看最近的、資料完整的站；都不完整才用最近的。"""
    seen = [v for v in stations if any(mm is not None for mm, _ in v)]
    if not seen:
        return "unknown"
    best = next((v for v in seen if all(mm is not None for mm, _ in v)), seen[0])
    amount = lambda v: sum(mm or 0 for mm, _ in v)
    if amount(best) >= WET_MM:
        return "yes"
    if any(amount(v) >= WET_MM for v in seen):
        return "maybe"
    if any(mm is None for mm, _ in best):
        return "unknown"
    return "trace" if amount(best) > 0 or any(t for _, t in best) else "no"


SAY = {"yes": "有下雨", "maybe": "可能有下雨（最近的站沒量到，附近的站有）", "trace": "只有一點點雨，量不到 0.5 mm",
       "no": "沒有量到雨", "unknown": "資料不足，不能確定"}


def text(d):
    hm = lambda s: "24:00" if s["to"][11:16] == "00:00" else s["to"][11:16]
    span = lambda s: f"{s['from'][11:16]}～{hm(s)}"
    mm = lambda v: "缺" if v is None else f"{v:.1f}"
    where = lambda s: f"{s['name']}（{s['km']} 公里）"
    when = d["from"] + (f" {d['asked'][11:16]}" if d["asked"] else f"～{d['to']}" if d["to"] != d["from"] else "")
    if not d["stations"]:
        return f"【{d['name']}】{when} 查不到：{NEAR_KM} 公里內沒有那時候的雨量資料" + (f"\n注意：{d['note']}" if d["note"] else "")
    rows = [f"【{d['name']}】{when} {SAY[d['rained']]}"]
    if d["asked"]:
        rows.append(f"{span(d['stations'][0]['hours'][0])} 的雨量：" + "、".join(
            f"{where(s)}{'缺資料' if s['hours'][0]['mm'] is None else '雨跡' if s['hours'][0]['trace'] else mm(s['hours'][0]['mm']) + ' mm'}" for s in d["stations"]))
    elif d["from"] == d["to"]:
        for s in d["stations"]:
            v = s["days"][0]
            rows.append(f"{where(s)}：全天 {mm(v['total'])} mm（上午 {mm(v['am'])}、下午 {mm(v['pm'])}）"
                        + (f"，最大一小時 {mm(v['max_1h'])} mm（{span(v['max_1h_time'])}）" if v["max_1h_time"] else "")
                        + (f"，缺 {v['missing_hours']} 小時，實際可能更多" if v["missing_hours"] else ""))
            wet = []
            for h in s["hours"]:
                if h["mm"]:
                    if wet and wet[-1]["to"] == h["from"]:
                        wet[-1]["to"] = h["to"]
                    else:
                        wet.append({"from": h["from"], "to": h["to"]})
            if wet:
                rows.append("　有雨的時段：" + "、".join(map(span, wet)))
        if d["stations"][0]["hours"] and len(d["stations"][0]["hours"]) < 24:
            rows.append(f"今天還沒過完，算到 {hm(d['stations'][0]['hours'][-1])}")
    else:
        near, *others = d["stations"]
        wet = sum((v["total"] or 0) >= WET_MM for v in near["days"])
        rows.append(f"{where(near)}，{len(near['days'])} 天中有 {wet} 天量到 {WET_MM} mm 以上")
        for k, v in enumerate(near["days"]):
            rows.append(f"{v['date']}　上午 {mm(v['am'])}、下午 {mm(v['pm'])}、全天 {mm(v['total'])} mm"
                        + (f"，最大一小時 {mm(v['max_1h'])}（{span(v['max_1h_time'])}）" if v["max_1h_time"] else "")
                        + (f"，缺 {v['missing_hours']} 小時" if v["missing_hours"] else "")
                        + "".join(f"；{s['name']} {mm(s['days'][k]['total'])}" + ("（不完整）" if s["days"][k]["missing_hours"] else "") for s in others))
        if others:
            rows.append("後面是附近的站：" + "、".join(map(where, others)))
    rows.append(f"資料來源：{SOURCES[d['source']]}")
    if d["note"]:
        rows.append(f"注意：{d['note']}")
    return "\n".join(rows)

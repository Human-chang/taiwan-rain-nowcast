"""臺灣某個地點現在有沒有雨、幾點開始、幾點停，也能查過去的雨量。不用授權碼。

    python rain.py 24.75,121.75                       一個地點
    python rain.py 24.75,121.75,A工地 25.04,121.51,B工地      多個地點
    python rain.py 24.75,121.75,A工地@14:30           另外問 14:30 前後半小時的機率 (三小時內)
    python rain.py --json 24.75,121.75                給程式讀的格式
    python rain.py --past 2026-12-17 24.75,121.75     過去某一天的雨量；地點加 @14:30 就查那個時刻
    python rain.py --past 2026-12-01~2026-12-17 …     一段日期，每天一列
    python rain.py --check                            拿以前的預測跟雨量站對答案
    python rain.py --log 檔案 …                       紀錄改存到別的地方，--check 也要加同樣的 --log

需要 Python 3.11 以上和 numpy。每次查詢會記在 rain_log.jsonl (只存在這台電腦)，不想記就加 --no-log。
"""
import argparse
import json
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = HERE if os.path.isdir(os.path.join(HERE, "core")) else os.path.dirname(HERE)
PACKAGES = os.path.join(ROOT, "packages")     # 系統不准安裝套件時 (例如 Muse 的雲端電腦)，numpy 裝在這裡
sys.path.insert(0, ROOT)
sys.path.append(PACKAGES)
try:
    import numpy as np
except ImportError:
    sys.exit(f'需要 numpy。請執行下面這行再試一次，它只會裝在這個資料夾，不會動到系統：\n"{sys.executable}" -m pip install --target "{PACKAGES}" numpy')
from core import cwa, grid, ground, nowcast, past, point
from core.public import Public

LOG = os.path.join(HERE, "rain_log.jsonl")
ROWS = 160                                    # 南北各抓幾列 (約 220 公里)，夠推三小時
FRAMES = 6
FORMAT = 1                                    # --json 的格式版本，欄位說明在 SKILL.md。只能加欄位；改名、刪除或改意思就要加 1


def place(text, now):
    body, _, at = text.partition("@")
    part = body.split(",", 2)
    try:
        lat, lon = float(part[0]), float(part[1])
        t = None
        if at:
            h, m = (int(v) for v in at.split(":"))
            t = now.replace(hour=h, minute=m, second=0, microsecond=0)
            if t < now - timedelta(minutes=15):
                t += timedelta(days=1)                        # 半夜查隔天凌晨
    except (ValueError, IndexError):
        sys.exit(f"看不懂「{text}」。格式是 緯度,經度,名稱@時:分，名稱和時間可以省略，例如 24.75,121.75,A工地@14:30")
    if not grid.inside(lon, lat):
        sys.exit(f"「{text}」不在雷達範圍內。只能查臺灣和鄰近海域，而且緯度要寫在前面。")
    return {"lat": lat, "lon": lon, "name": part[2] if len(part) > 2 and part[2] else f"{lat:.4f},{lon:.4f}", "at": t}


def look(places, now, client):
    times = client.list_times()[-FRAMES:]
    if not times:
        raise cwa.CwaError("氣象署最近沒有雷達資料，暫時無法預測。")
    ys = [int(round(float(grid.to_cell(p["lon"], p["lat"])[1]))) for p in places]
    y0, y1 = max(min(ys) - ROWS, 0), min(max(ys) + ROWS + 1, grid.NY)

    def frame(t):
        try:
            return client.band(t, y0, y1)
        except cwa.CwaError as e:
            return e
    with ThreadPoolExecutor(7) as pool:
        g = pool.submit(client.gauges)
        got = dict(zip(times, pool.map(frame, times)))
        try:
            gt, rows, note = *g.result(), None
        except cwa.CwaError as e:
            gt, rows, note = None, [], f"{str(e).rstrip('。')}。這次沒有雨量站資料，只用雷達推估，機率比較不準。"
    lost = [f for f in got.values() if isinstance(f, cwa.CwaError)]
    got = {t: f for t, f in got.items() if not isinstance(f, cwa.CwaError)}
    if lost and len(got) < 3:
        raise cwa.CwaError(f"最近 {len(times)} 張雷達圖有 {len(lost)} 張抓不到。{lost[0]}")
    times = sorted(got)                           # 少一兩張還能算；最新那張抓不到就用前一張，radar_time 會照實寫
    run = [times[-1]]
    while len(run) < 5 and run[0] - cwa.STEP in got:
        run.insert(0, run[0] - cwa.STEP)
    if len(run) < 3:
        raise lost[0] if lost else cwa.CwaError("最近的雷達圖有缺漏，暫時無法預測，過 10 分鐘再試。")
    clean = {t: nowcast.clean(f) for t, f in got.items()}
    motion = nowcast.estimate_motion([got[t] for t in run])
    echo = point.Echo(clean[times[-1]], got[times[-1]])
    hour = [f for t, f in clean.items() if gt and gt - timedelta(hours=1) < t <= gt]
    land = None
    if len(rows) >= 50 and len(hour) >= 3:
        land = ground.Ground([r["lon"] for r in rows], [r["lat"] for r in rows], [r["h1"] for r in rows], hour,
                             [{k: r[k] for k in ("name", "m10", "h1")} for r in rows], gt)
    iso = lambda t: t.isoformat(timespec="minutes")
    span = lambda v: v and {"from": iso(v[0]), "to": iso(v[1])}
    out = []
    for p in places:
        f = point.forecast(echo, motion, times[-1], now, p["lon"], p["lat"], land, [p["at"]] if p["at"] else [])
        w = f.get("times") or {"status": "unknown", "raining": None, "start": None, "stop": None, "sees_until": None}
        d = {"format": FORMAT, "name": p["name"], "lat": p["lat"], "lon": p["lon"], "asked_at": iso(now), "radar_time": iso(times[-1]),
             "status": w["status"], "raining": w["raining"], "chance_1h": None if f["p60"] is None else round(f["p60"], 3),
             "chance_1h_time": span((now, now + timedelta(hours=1))),
             "start_time": span(w["start"]), "stop_time": span(w["stop"]), "sees_until": w["sees_until"] and iso(w["sees_until"]),
             "title": f["title"], "detail": f["detail"], **(f["say"] or {"now": None, "start": None, "stop": None}),
             "later": [{"from": iso(s["time"]), "to": iso(s["end"]), "chance": round(s["p"], 3)} for s in f["slots"]],
             "gauge": f["gauge"] and {k: f["gauge"][k] for k in ("name", "km", "m10", "h1")}, "gauge_time": gt and iso(gt), "note": note}
        if p["at"]:
            d["target"] = {"time": iso(p["at"]), "chance": None if f["asked"][0] is None else round(f["asked"][0], 3)}
        out.append(d)
    return out


def text(d):
    pc, hm = (lambda v: f"{v:.0%}"), (lambda s: s[11:16])
    rows = [f"【{d['name']}】{d['title']}"]
    note = ["注意：" + d["note"]] if d["note"] else []
    if d["chance_1h"] is None:
        return "\n".join(rows + [d["detail"]] + note)
    rows += [f"現在：{d['now']}", f"開始：{d['start']}"] + ([f"停止：{d['stop']}"] if d["stop"] else [])
    rows.append(f"一小時內下雨機率（{hm(d['chance_1h_time']['from'])}～{hm(d['chance_1h_time']['to'])}）：{pc(d['chance_1h'])}")
    if d["later"]:
        rows.append("之後每半小時的機率：" + "、".join(f"{hm(s['from'])}～{hm(s['to'])} {pc(s['chance'])}" for s in d["later"]))
    if "target" in d:
        t = d["target"]
        rows.append(f"{hm(t['time'])} 前後半小時的機率：" + ("超過三小時，雷達推不到，請改查氣象署一般預報" if t["chance"] is None else pc(t["chance"])))
    rows.append(d["detail"])
    g = d["gauge"]
    rows.append(f"資料：雷達 {hm(d['radar_time'])}" + (f"；雨量站 {hm(d['gauge_time'])}（{g['name']}，{g['km']} 公里，過去 10 分鐘 {g['m10']} mm、1 小時 {g['h1']} mm）" if g else "" if d["note"] else "；附近沒有雨量站，比較不準"))
    return "\n".join(rows + note)


def check(client, path):
    """每筆預測找最近的雨量站 (5 公里內)，看接下來一小時量到多少。"""
    try:
        with open(path, encoding="utf-8") as f:
            log = [json.loads(line) for line in f if line.strip()]
    except OSError:
        sys.exit(f"還沒有查詢紀錄（找的是 {path}）。先查幾次，過 80 分鐘再來對答案。")
    old = datetime.now(cwa.TZ) - timedelta(minutes=80)
    todo = {}
    for d in log:
        t = datetime.fromisoformat(d["asked_at"])
        if d.get("chance_1h") is not None and old - timedelta(days=9) < t < old:
            t += timedelta(minutes=5)                          # 取最近的整 10 分
            todo[t - timedelta(minutes=t.minute % 10), d["lat"], d["lon"]] = d
    if not todo:
        sys.exit("還沒有可以對答案的紀錄：查詢後要等 80 分鐘，而且只能查最近 9 天。")
    hours = sorted({k[0] for k in todo})[-150:]                # 每個時刻約 2.5 MB

    def get(t):
        try:
            return t, client.rain_at(t + timedelta(hours=1))
        except cwa.CwaError:
            return t, {}
    with ThreadPoolExecutor(6) as pool:
        truth = dict(pool.map(get, hours))
    pairs = []
    for (t, lat, lon), d in todo.items():
        near = [(float(np.hypot((v[0] - lon) * 101.5, (v[1] - lat) * 110.9)), v[3]) for v in truth.get(t, {}).values()]
        if near and min(near)[0] <= 5:
            pairs.append((d["chance_1h"], min(near)[1] >= ground.WET_MM))
    if not pairs:
        sys.exit("查過的地點 5 公里內沒有雨量站，沒辦法對答案。")
    p, y = np.array([a for a, _ in pairs]), np.array([b for _, b in pairs])
    print(f"{len(pairs)} 筆可以對答案，其中 {y.sum()} 筆一小時內真的下雨（雨量站量到 0.5 mm 以上）。")
    for a, b, name in ((0, .1, "0～10%"), (.1, .3, "10～30%"), (.3, .5, "30～50%"), (.5, 1.01, "50% 以上")):
        q = (p >= a) & (p < b)
        if q.any():
            print(f"  當時說 {name}：{q.sum()} 筆，平均說 {p[q].mean():.0%}，真的下 {y[q].mean():.0%}")
    if len(pairs) < 100 or y.sum() < 10:
        print("筆數還少，先別急著下結論。")


def save(out, path):
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.writelines(json.dumps(d, ensure_ascii=False) + "\n" for d in out)
        return True
    except OSError:
        return False


def days(text):
    try:
        v = [datetime.strptime(s.strip().replace("/", "-"), "%Y-%m-%d").date() for s in text.split("~")]
        return v[0], v[-1]
    except ValueError:
        sys.exit(f"看不懂日期「{text}」。格式是西元 年-月-日，例如 2026-12-17，或 2026-12-01~2026-12-17。")


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("places", nargs="*", metavar="緯度,經度[,名稱][@時:分]")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--past", metavar="日期")
    ap.add_argument("--log", metavar="檔案")
    ap.add_argument("--no-log", action="store_true")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    log = os.path.expanduser(a.log or LOG)
    if os.path.isdir(log):
        log = os.path.join(log, os.path.basename(LOG))
    client = Public(os.path.join(tempfile.gettempdir(), "WingLightRain_public"))
    now = datetime.now(cwa.TZ)
    try:
        if a.check:
            return check(client, log)
        if not a.places:
            ap.error("請給地點，例如 24.75,121.75")
        if a.past:
            first, last = days(a.past)
            t = datetime(first.year, first.month, first.day, tzinfo=cwa.TZ)
            out = past.look(client, [place(p, t) for p in a.places], first, last, now)
            print(json.dumps(out, ensure_ascii=False, indent=1) if a.json else "\n\n".join(past.text(d) for d in out))
            return
        out = look([place(p, now) for p in a.places], now, client)
        client.prune()
    except cwa.CwaError as e:
        sys.exit(str(e))
    if not a.no_log and not save(out, log) and a.log:          # 查詢結果照樣給；沒指定位置時不用提
        print(f"紀錄存不進 {log}，這次沒有記下來。", file=sys.stderr)
    print(json.dumps(out, ensure_ascii=False, indent=1) if a.json else "\n\n".join(text(d) for d in out))


if __name__ == "__main__":
    main()

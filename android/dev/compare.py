"""核對手機版 (Java) 與電腦版 (Python) 算出來的結果一致。改了任何一邊的計算都要重跑。

    python -X utf8 android/dev/compare.py <編譯好的 class 資料夾> <java.exe>

用現在的即時資料，同樣的輸入各算一次；再測只下載部分範圍時差多少。
"""
import atexit, json, os, shutil, subprocess, sys, tempfile
from datetime import datetime, timedelta
import numpy as np
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from core import cwa, grid, ground, nowcast, point, render

classes, java = sys.argv[1:3]
c = cwa.Client(cwa.read_key(ROOT + "/授權碼.txt"), os.path.join(tempfile.gettempdir(), "WingLightRain"))
times = c.list_times(2.2)[-7:]
got = {t: c.frame(t) for t in times}
gt, st = c.gauges()
latest, now = times[-1], times[-1] + timedelta(minutes=9)
rng = np.random.default_rng(1)
pts = [[float(a), float(b)] for a, b in zip(rng.uniform(119.3, 122.3, 700), rng.uniform(21.6, 25.6, 700))]
pts += [[s["lon"], s["lat"]] for s in st[::4]]
print(f"雷達 {times[0]:%H:%M}～{latest:%H:%M}，雨量站 {gt:%H:%M} {len(st)} 站，{len(pts)} 個測試點")

motion = nowcast.estimate_motion([got[t] for t in times[-5:]])
clean = nowcast.clean(got[latest])
echo = point.Echo(clean, got[latest])
hour = [nowcast.clean(f) for t, f in got.items() if gt - timedelta(hours=1) < t <= gt]
land = ground.Ground([r["lon"] for r in st], [r["lat"] for r in st], [r["h1"] for r in st], hour,
                     [{k: r[k] for k in ("name", "m10", "h1")} for r in st], gt)
want = [point.forecast(echo, motion, latest, now, *p, land) for p in pts]
dark = [point.forecast(echo, motion, latest, now, *p, None)["p60"] for p in pts]
future = nowcast.advect(clean, motion, list(range(10, 91, 10)))

def java_run(*rows):
    d = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, d, True)
    for t in times:
        got[t].astype("<f4").tofile(f"{d}/{int(t.timestamp())}.f32")
    json.dump({"times": [int(t.timestamp()) for t in times], "gauges": st, "gauge_time": int(gt.timestamp()),
               "now": int(now.timestamp()), "points": pts}, open(d + "/in.json", "w", encoding="utf-8"))
    subprocess.run([java, "-Dfile.encoding=UTF-8", "-cp", classes, "io.github.humanchang.rain.core.Compare", d, *map(str, rows)], check=True)
    return d, json.load(open(d + "/out.json", encoding="utf-8"))

d, r = java_run()
bad = 0
def check(name, diff, limit):
    global bad
    ok = diff <= limit
    bad += not ok
    print(f"  {'通過' if ok else '不符'}  {name}：最大差 {diff:.2g}（容許 {limit:g}）")
print("整張圖，兩邊用同樣的輸入：")
check("移動場 u、v（格／10 分）", max(np.abs(np.array(r["u"]) - motion.u.ravel()).max(), np.abs(np.array(r["v"]) - motion.v.ravel()).max()), 1e-3)
check("移動場品質", np.abs(np.array(r["q"]) - motion.quality.ravel()).max(), 1e-4)
check("90 分鐘預測圖（dBZ，第 99.9 百分位）", np.percentile(np.abs(np.fromfile(d + "/f90.f32", "<f4") - future[8].ravel()), 99.9), 0.02)
num = lambda v: np.nan if v is None else v
p1, p2 = np.array([num(f["p60"]) for f in want]), np.array([num(f["p60"]) for f in r["points"]])
print(f"  測試點的機率：{np.isnan(p1).sum()} 點無法預測，其餘 {np.nanmin(p1):.0%}～{np.nanmax(p1):.0%}，20% 以上 {(p1 >= .2).sum()} 點")
check("無法預測的點不同的數目", int((np.isnan(p1) != np.isnan(p2)).sum()), 0)
check("地面下雨機率", np.nanmax(np.abs(p1 - p2)), 0.005)
check("沒有雨量站時的機率", np.nanmax(np.abs(np.array([num(v) for v in dark]) - np.array([num(v) for v in r["dark"]]))), 0.005)
for k in ("level", "title", "detail", "say", "heading", "nearest_dir", "motion_ok"):
    diff = [(a[k], b[k]) for a, b in zip(want, r["points"]) if a[k] != b[k]]
    print(f"  {k} 不同：{len(diff)}／{len(pts)}", diff[:2] if diff else "")
    bad += len(diff) > len(pts) * 0.01
gaps = [abs(p["p"] - q["p"]) for a, b in zip(want, r["points"]) for p, q in zip(a["slots"], b["slots"])]
check("半小時格數不同的點數", sum(len(a["slots"]) != len(b["slots"]) for a, b in zip(want, r["points"])), 0)
check(f"一小時後每半小時的機率（{len(gaps)} 格）", max(gaps), 0.005)
check("時速", max(abs(a["speed"] - b["speed"]) for a, b in zip(want, r["points"])), 0.05)
def pixels(b):
    import io
    from PIL import Image
    return np.array(Image.open(io.BytesIO(b) if isinstance(b, bytes) else b))
a, b = pixels(render.png(got[latest], got[latest] < -500)), pixels(d + "/obs.png")
check("實測圖 PNG 不同的像素", int((a != b).sum()) if a.shape == b.shape else 1e9, 0)
a, b = pixels(render.png(future[5])), pixels(d + "/f60.png")
check("60 分鐘預測圖 PNG 不同的像素比例", float((a != b).mean()) if a.shape == b.shape else 1, 0.001)
print(f"  這台電腦上手機版核心：估移動 {r['ms'][0]:.0f} ms、推 9 張圖 {r['ms'][1]:.0f} ms、{len(pts)} 點預測 {r['ms'][2]:.0f} ms")

print("只下載位置南北各 96 列（行動網路時），跟整張圖比：")
gap = []
for lat in (22.6, 23.5, 24.2, 25.0):
    y = int(round((lat - grid.LAT0) / grid.RES))
    _, r = java_run(y - 96, y + 97)
    for (lon, la), f, g in zip(pts, want, r["points"]):
        if abs(la - lat) < 0.02 and f["p60"] is not None:
            gap.append(np.nan if g["p60"] is None else g["p60"] - f["p60"])
gap = np.array(gap)
print(f"  {len(gap)} 點，無法預測 {np.isnan(gap).sum()}，機率差中位數 {np.nanmedian(np.abs(gap)):.1%}，95% 的點在 {np.nanpercentile(np.abs(gap), 95):.1%} 內，最大 {np.nanmax(np.abs(gap)):.1%}")
print("不符" if bad else "全部一致")
sys.exit(bool(bad))

"""用雨量站檢驗「一小時內地面會不會下雨」：假裝回到過去做預測，再看雨量站後來量到多少。

    python tools\\verify_ground.py            檢驗過去 24 小時 (每 2 小時一次)
    python tools\\verify_ground.py --fit      順便重新計算 core/ground.py 的係數

氣象署的雨量站歷史只留 24 小時，所以想檢驗某一場雨，要在當天跑。跑過的時段會存在 --cache，
下次執行會一起算進去，可以把梅雨、午後雷陣雨、颱風慢慢累積起來。每個時段約下載 45 MB。
"""
import argparse
import glob
import os
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime, timedelta

os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import numpy as np

from core import cwa, grid, ground, nowcast, point

HOUR, MIN = timedelta(hours=1), timedelta(minutes=1)
FEATURES = ("rain", "ux", "uy")


def case_path(cache, end):
    return os.path.join(cache, f"case_{end:%Y%m%d%H}.npz")


def radar_times(end):
    obs = end - HOUR - 10 * MIN                       # 預測當下手上最新的雷達圖是 10 分鐘前的
    return [obs - cwa.STEP * k for k in range(4, -1, -1)]


def build(args):
    """整理一個時段：預測當下看得到的東西，和一小時後雨量站的答案。"""
    cache, end, stations = args
    client = cwa.Client("unused", cache)
    now, times = end - HOUR, radar_times(end)
    frames = [client.frame(t) for t in times]
    motion = nowcast.estimate_motion(frames)
    cleaned = [nowcast.clean(f) for f in frames]
    echo = point.Echo(cleaned[-1], frames[-1])
    lon, lat, before, after = stations
    x, y = grid.to_cell(lon, lat)
    ps, rates, path = [], [], []
    px, py = motion.back(x, y, 10)
    for lead in range(10, 71, 5):
        if lead > 10:
            px, py = motion.back(px, py, 5)
        ps.append(echo.probability(px, py, lead))
        rates.append(echo.mean_rate(px, py, lead))
        path.append((px, py))
    np.savez_compressed(case_path(cache, end), lon=lon, lat=lat, before=before, after=after,
                        rain=ground.expected_rain(ps, rates), ux=path[5][0], uy=path[5][1],
                        echo=np.max(ps, axis=0), past=np.stack(cleaned).astype(np.float16))
    return end


def fit(x, y, ridge=1.0):
    x = np.column_stack([np.ones(len(y)), *x])
    b, penalty = np.zeros(x.shape[1]), ridge * np.diag([0.0] + [1.0] * (x.shape[1] - 1))
    for _ in range(40):
        p = ground.logistic(x @ b)
        w = p * (1 - p) + 1e-6
        b = b + np.linalg.solve((x.T * w) @ x + penalty, x.T @ (y - p) - penalty @ b)
    return tuple(float(v) for v in b)


def fit_both(data):
    y = np.concatenate([d["y"] for d in data])
    f = [np.concatenate([d["f"][k] for d in data]) for k in range(3)]
    return fit(f, y), fit(f[:1], y)


def report(name, p, y, threshold):
    hit, wet = p >= threshold, y > 0
    tp, base = (hit & wet).sum(), wet.mean()
    precision, recall = tp / max(hit.sum(), 1), tp / max(wet.sum(), 1)
    print(f"  {name:<24} 抓到 {recall:4.0%}  誤報 {1 - precision:4.0%}"
          f"  F1 {2 * precision * recall / max(precision + recall, 1e-9):.2f}"
          f"  技術得分 {1 - ((p - y) ** 2).mean() / max(base * (1 - base), 1e-9):+.2f}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fit", action="store_true")
    ap.add_argument("--every", type=int, default=2, help="每幾小時取一個時段")
    ap.add_argument("--cache", default=os.path.join(tempfile.gettempdir(), "WingLightRain_verify"))
    args = ap.parse_args()
    client = cwa.Client(cwa.read_key(os.path.join(ROOT, "授權碼.txt")), args.cache)

    last = (datetime.now(cwa.TZ) - 12 * MIN).replace(minute=0, second=0, microsecond=0)
    ends = [last - HOUR * k for k in range(0, 21, args.every)]
    ends = [t for t in ends if not os.path.exists(case_path(args.cache, t))]

    def quiet(call, *a):
        try:
            return call(*a)
        except cwa.CwaError:
            return None

    with ThreadPoolExecutor(4) as pool:
        hours = sorted({t - HOUR * k for t in ends for k in range(3)})
        totals = dict(zip(hours, pool.map(lambda t: quiet(client.day_totals, t), hours)))
        need = sorted({r for t in ends for r in radar_times(t)})
        have = {t for t, f in zip(need, pool.map(lambda t: quiet(client.frame, t) is not None, need)) if f}
    jobs = []
    for end in ends:
        if all(totals[end - HOUR * k] for k in range(3)) and set(radar_times(end)) <= have:
            jobs.append((args.cache, end, cwa.hourly_rain(*(totals[end - HOUR * k] for k in (2, 1, 0)), end)))
        else:
            print(f"{end:%m/%d %H:%M} 資料不齊，略過")
    if jobs:
        with ProcessPoolExecutor(min(len(jobs), max((os.cpu_count() or 2) // 2, 1))) as pool:
            list(pool.map(build, jobs))

    data = []
    for path in sorted(glob.glob(os.path.join(args.cache, "case_*.npz"))):
        with np.load(path) as z:
            d = {k: z[k] for k in z.files}
        g = ground.Ground(d["lon"], d["lat"], d["before"], list(d["past"].astype(np.float32)))
        d.update(name=os.path.basename(path)[5:15], g=g, y=(d["after"] >= ground.WET_MM).astype(float),
                 f=g.features(d["rain"], d["ux"], d["uy"]))
        data.append(d)
    if not data:
        sys.exit("沒有可以檢驗的時段。")
    y = np.concatenate([d["y"] for d in data])
    print(f"{len(data)} 個時段（{data[0]['name']}～{data[-1]['name']}）、{len(y):,} 站次，"
          f"一小時內量到 {ground.WET_MM} mm 以上的占 {y.mean():.1%}")

    def run(coef):
        return np.concatenate([d["g"].probability(d["rain"], d["ux"], d["uy"], *(coef(i) or (None, None)))
                               for i, d in enumerate(data)])

    report("只看回波（未修正）", np.concatenate([point.any_probability(d["echo"]) for d in data]), y, .4)
    report("現在有雨就報有雨", np.concatenate([d["before"] >= ground.WET_MM for d in data]).astype(float), y, .5)
    p = run(lambda i: None)
    report("程式目前的係數", p, y, .25)
    if len(data) > 3:
        fair = [fit_both(data[:i] + data[i + 1:]) for i in range(len(data))]
        p = run(lambda i: fair[i])
        report("重新計算（留一時段驗證）", p, y, .25)
    edges = [0, .02, .05, .1, .2, .35, .5, .7, 1.01]
    print("  預測→實際：", "  ".join(f"{p[q].mean():.0%}→{y[q].mean():.0%}" for a, b in zip(edges, edges[1:])
                                if (q := (p >= a) & (p < b)).sum() >= 20))
    if args.fit:
        full, only = fit_both(data)
        print("\ncore/ground.py 的新係數：")
        print("FULL = (" + ", ".join(f"{v:.3f}" for v in full) + ")")
        print("RADAR_ONLY = (" + ", ".join(f"{v:.3f}" for v in only) + ")")


if __name__ == "__main__":
    main()

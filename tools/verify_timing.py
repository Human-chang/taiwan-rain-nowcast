"""用過去的雨檢驗「幾點開始、幾點停」和每半小時的機率準不準。不用授權碼。

    python tools\\verify_timing.py "2027-07-01 14:00" "2027-07-01 15:30" "2027-07-02 16:00"
    python tools\\verify_timing.py --fit 時間 時間 …      另外算出新的係數

每個時間是一次預測，拿之後三個半小時的雨量站當答案，一次約下載 90 MB (雷達 30、雨量站 60)。
氣象署只保留約 10 天，午後雷陣雨、梅雨、颱風要在發生後 10 天內檢驗。整理好的案例會留在 --cache，
下次加上新的時間會一起算。--fit 至少要有 4 個不同日期的雨，最好 10 個時間點以上。
"""
import argparse
import glob
import os
import re
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime, timedelta

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import numpy as np

from core import cwa, grid, ground, nowcast, point
from core.public import Public

BAND = (216, 696)                       # 臺灣附近的列
BINS = 18                               # 三小時，每 10 分鐘一格


def download(client, obs):
    radar = [obs - cwa.STEP * k for k in range(5, -1, -1)]
    rain = [obs + cwa.STEP * k for k in range(23)]
    with ThreadPoolExecutor(8) as pool:
        a = pool.map(lambda t: client.band(t, *BAND), radar)
        b = pool.map(client.rain_at, rain)
        return list(a), list(b)


def build(args):
    """一半的站當作程式看得到的資料，另一半當答案。"""
    cache, obs, rain = args
    client, now = Public(cache), obs + cwa.STEP          # 實際使用時，手上最新的雷達圖約是 10 分鐘前的
    frames = [client.band(obs - cwa.STEP * k, *BAND) for k in range(5, -1, -1)]
    clean = [nowcast.clean(f) for f in frames]
    motion, echo = nowcast.estimate_motion(frames[-5:]), point.Echo(clean[-1], frames[-1])
    ids = sorted(k for k in rain[0] if all(k in r for r in rain) and grid.inside(*rain[0][k][:2]))
    base = np.array([rain[0][k] for k in ids])
    mm = np.array([[r[k][2] for r in rain[1:]] for k in ids])          # 第 0 欄是「現在」之前 10 分鐘
    seen, asked = np.arange(len(ids)) % 2 == 0, np.arange(len(ids)) % 2 == 1
    land = ground.Ground(base[seen, 0], base[seen, 1], base[seen, 3], clean,
                         [{"name": "", "m10": a, "h1": b} for a, b in base[seen, 2:]], obs)
    out = []
    for i in np.nonzero(asked)[0]:
        f = point.forecast(echo, motion, obs, now, base[i, 0], base[i, 1], land)
        if f["p60"] is None:
            continue
        i0 = f["rows"].index(f["window"][0])
        if len(f["rows"]) < i0 + 2 * BINS + 1:
            continue
        x, y = grid.to_cell(base[i, 0], base[i, 1])
        feats = point._features(f["rows"], range(i0 + 1, i0 + 2 * BINS, 2), float(x), float(y), land)
        out.append((f["p60"], f["say"]["start"], f["say"]["stop"] or "", feats, mm[i], [s["p"] for s in f["slots"]],
                    (f["slots"][0]["time"] - now).total_seconds() / 600 if f["slots"] else 99))
    np.savez_compressed(os.path.join(cache, f"timing_{obs:%Y%m%d%H%M}.npz"), p60=[o[0] for o in out], start=[o[1] for o in out],
                        stop=[o[2] for o in out], f=np.array([o[3] for o in out], np.float32), mm=np.array([o[4] for o in out], np.float32),
                        slots=np.array([(o[5] + [np.nan] * 4)[:4] for o in out], np.float32), first=[o[6] for o in out])
    return obs


def fit(x, y, day, ridge=1.0):
    """每一天的份量用平方根縮小，不讓一場大雨主導。"""
    hits = {d: max(y[day == d].sum(), 1) for d in np.unique(day)}
    weight = np.array([hits[d] ** -0.5 for d in day])
    weight *= len(y) / weight.sum()
    x = np.column_stack([np.ones(len(y)), x])
    b, penalty = np.zeros(x.shape[1]), ridge * np.diag([0.0] + [1.0] * (x.shape[1] - 1))
    for _ in range(30):
        p = ground.logistic(x @ b)
        w = weight * (p * (1 - p) + 1e-6)
        b = b + np.linalg.solve((x.T * w) @ x + penalty, x.T @ (weight * (y - p)) - penalty @ b)
    return b


def columns(f, radar):
    a, landing, upstream, here, t = (f[..., k] for k in range(5))
    return np.stack([a, t, a * t] if radar else [a, landing, upstream, here, t, a * t, here * t, upstream * here], -1)


def share(name, error):
    print(f"  {name}：{len(error)} 次，前後 10 分鐘內 {np.mean(error <= 10):.0%}、20 分鐘內 {np.mean(error <= 20):.0%}") if len(error) else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("times", nargs="*", metavar="年-月-日 時:分")
    ap.add_argument("--fit", action="store_true")
    ap.add_argument("--cache", default=os.path.join(tempfile.gettempdir(), "WingLightRain_verify"))
    args = ap.parse_args()
    client, jobs = Public(args.cache), []
    for text in args.times:
        obs = datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=cwa.TZ)
        obs -= timedelta(minutes=obs.minute % 10)
        if os.path.exists(os.path.join(args.cache, f"timing_{obs:%Y%m%d%H%M}.npz")):
            continue
        try:
            jobs.append((args.cache, obs, download(client, obs)[1]))
            print(f"{obs:%m/%d %H:%M} 下載完成")
        except cwa.CwaError as e:
            print(f"{obs:%m/%d %H:%M} 略過：{e}")
    if jobs:
        with ProcessPoolExecutor(min(len(jobs), max((os.cpu_count() or 2) // 2, 1))) as pool:
            list(pool.map(build, jobs))
    paths = sorted(glob.glob(os.path.join(args.cache, "timing_*.npz")))
    if not paths:
        sys.exit("沒有可以檢驗的案例，請給時間。")
    d, base, day = {}, [], []
    for p in paths:
        with np.load(p) as z:
            for k in z.files:
                d.setdefault(k, []).append(z[k])
            t = re.search(r"timing_(\d{8})(\d\d)(\d\d)", p)
            base += [int(t[2]) * 60 + int(t[3]) + 10] * len(z["p60"])
            day += [t[1]] * len(z["p60"])
    d, base, day = {k: np.concatenate(v) for k, v in d.items()}, np.array(base), np.array(day)
    wet = d["mm"] > 0
    dry, later = ~wet[:, 0], wet[:, 1:]
    begin = np.where(later[:, :BINS].any(1), later[:, :BINS].argmax(1), 99)
    print(f"{len(paths)} 個時間點、{len(set(day))} 天、{len(base):,} 站次；一小時內開始下的 {np.mean(begin[dry] < 6):.1%}")

    def minutes(text, k):
        m = re.search(r"(\d\d):(\d\d)", text)
        return 0 if text.startswith("隨時") else (int(m[1]) * 60 + int(m[2]) - base[k]) % 1440 if m else 999
    said = np.array([minutes(s, k) if s.startswith(("約", "隨時")) else 999 for k, s in enumerate(d["start"])])
    for limit in (.3, .5):
        q = dry & (d["p60"] >= limit) & (said <= 60)
        if q.any():
            print(f"機率 {limit:.0%} 以上說了 {q.sum()} 次，一小時內真的下 {np.mean(begin[q] < 6):.0%}")
            q &= begin < 6
            share("有下的，開始時間", np.abs(said[q] - 10 * begin[q] - 5))
    ends = np.array([minutes(s, k) if "停" in s and "不會" not in s else 999 for k, s in enumerate(d["stop"])])
    first = np.where(dry, begin, 0)
    truth = np.array([next((10 * k for k in range(first[n], BINS) if not later[n, k:k + 3].any()), 999) if first[n] < 6 else -1 for n in range(len(base))])
    q = (ends <= 60) & (truth >= 0)
    share("停止時間", np.abs(ends[q] - truth[q]))
    p, y = [], []
    for j in range(4):
        k = np.rint(d["first"]).astype(int) + 3 * j
        for n in np.nonzero(~np.isnan(d["slots"][:, j]) & (k + 3 <= later.shape[1]))[0]:
            p.append(d["slots"][n, j])
            y.append(later[n, k[n]:k[n] + 3].any())
    p, y = np.array(p), np.array(y)
    print("一到三小時，每半小時：預測→實際 ", "  ".join(f"{p[q].mean():.0%}→{y[q].mean():.0%}" for a, b in ((0, .1), (.1, .3), (.3, .5), (.5, 1.01))
                                                if (q := (p >= a) & (p < b)).sum() >= 20))
    if not args.fit:
        return
    if len(set(day)) < 4:
        sys.exit("--fit 至少要有 4 個不同日期的案例，不然只是記住同一場雨。")
    alive = np.arange(BINS)[None] <= begin[dry][:, None]
    r, c = np.nonzero(alive)
    y1 = (begin[dry][r] == c).astype(float)
    half = d["f"].reshape(len(base), 6, 3, 6)
    mean = half.mean(2)
    mean[..., 4] = half[:, :, 1, 4]
    y2 = later[:, :BINS].reshape(len(base), 6, 3).any(2).astype(float).ravel()
    print("\ncore/point.py 與 android/core/Outlook.java 的新係數：")
    for radar, tail in ((False, ""), (True, "_RADAR")):
        a = fit(columns(d["f"][dry][r, c], radar), y1, day[dry][r])
        b = fit(columns(mean, radar).reshape(len(y2), -1), y2, np.repeat(day, 6))
        for name, v in (("START" + tail, a), ("SLOT" + tail, b)):
            print(f"{name} = ({', '.join(f'{x:.3f}' for x in v)})")


if __name__ == "__main__":
    main()

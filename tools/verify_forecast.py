"""拿過去的雷達圖檢驗預測準不準：假裝回到當時做預測，再跟後來的實測比。

    python tools\\verify_forecast.py                       過去 10 天平均挑 6 段
    python tools\\verify_forecast.py --start "2027-07-01 14:00" --start "2027-07-02 15:00"

每段 14 張圖，要下載約 125 MB；抓過的會留在 --cache 資料夾。氣象署只保留約 10 天，
所以想檢驗午後雷陣雨或颱風，要在發生後 10 天內跑。
"""
import argparse
import os
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime, timedelta

os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import numpy as np

from core import cwa, grid, nowcast, point

FRAMES = 14
LEADS = list(range(10, 91, 10))
EDGES = [0, .02, .1, .25, .4, .55, .7, .85, 1.01]
AREA = (119.2, 21.3, 122.8, 26.0)            # 只看臺灣與近海


def check(args):
    """一段資料 → 每個前置時間的 (機率, 有沒有下雨)，以及一小時內的 (p60, 有沒有下雨)。"""
    cache, start = args
    client = cwa.Client("unused", cache)
    frames = [client.frame(start + cwa.STEP * k) for k in range(FRAMES)]
    x0, y0 = grid.to_cell(AREA[0], AREA[1])
    x1, y1 = grid.to_cell(AREA[2], AREA[3])
    ys, xs = np.mgrid[int(y0):int(y1):3, int(x0):int(x1):3]
    each, hour = [[] for _ in LEADS], []
    for base in (4, 5, 6):
        motion = nowcast.estimate_motion(frames[base - 4: base + 1])
        cleaned = nowcast.clean(frames[base])
        echo = point.Echo(cleaned, frames[base])
        x, y = xs.astype(np.float32), ys.astype(np.float32)
        ps, os_, ok = [], [], frames[base][ys, xs] > -500
        for k, lead in enumerate(LEADS):
            if base + k + 1 >= FRAMES:
                break
            x, y = motion.back(x, y, 10)
            obs = frames[base + k + 1][ys, xs]
            ok = ok & (obs > -500)
            ps.append(echo.probability(x, y, lead))
            os_.append(obs >= nowcast.RAIN_DBZ)
        for k in range(len(ps)):
            each[k].append((ps[k][ok].astype(np.float32), os_[k][ok]))
        # 模擬實際使用：現在 = 觀測後 10 分鐘，看接下來 60 分鐘
        dry = cleaned[ys, xs][ok] < nowcast.RAIN_DBZ
        p60 = point.any_probability(np.max([p[ok] for p in ps[:7]], axis=0))
        hour.append((p60, np.any([o[ok] for o in os_[:7]], axis=0), dry))
    join = lambda rows: tuple(np.concatenate(c) for c in zip(*rows))
    return start, [join(r) for r in each], join(hour)


def table(p, o):
    cells = []
    for a, b in zip(EDGES, EDGES[1:]):
        q = (p >= a) & (p < b)
        cells.append(f"{p[q].mean():4.0%}→{o[q].mean():4.0%}" if q.sum() >= 50 else "    －    ")
    return " ".join(cells)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", action="append", help="時段起點，例如 \"2027-07-01 14:00\"，可以重複")
    ap.add_argument("--cache", default=os.path.join(tempfile.gettempdir(), "WingLightRain_verify"))
    args = ap.parse_args()
    client = cwa.Client(cwa.read_key(os.path.join(ROOT, "授權碼.txt")), args.cache)
    if args.start:
        starts = [datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=cwa.TZ) for s in args.start]
    else:
        end = datetime.now(cwa.TZ).replace(minute=0, second=0, microsecond=0) - timedelta(hours=3)
        starts = [end - timedelta(hours=38 * k) for k in range(6)][::-1]

    def fetch(t):
        try:
            client.frame(t)
            return True
        except cwa.CwaError:
            return False

    with ThreadPoolExecutor(4) as pool:
        got = list(pool.map(fetch, [s + cwa.STEP * k for s in starts for k in range(FRAMES)]))
    complete = [s for i, s in enumerate(starts) if all(got[i * FRAMES:(i + 1) * FRAMES])]
    for s in starts:
        if s not in complete:
            print(f"{s:%m/%d %H:%M} 這段有缺圖，略過")
    starts = complete
    if not starts:
        sys.exit("沒有完整的時段可以檢驗。")
    with ProcessPoolExecutor(min(len(starts), max((os.cpu_count() or 2) // 2, 1))) as pool:
        results = list(pool.map(check, [(args.cache, s) for s in starts]))

    print("各時段（一小時內下雨機率 ≥ 40% 視為「會下」）")
    for start, _, (p, o, dry) in results:
        hit = p >= .4
        print(f"  {start:%m/%d %H:%M}  實際有雨 {o.mean():5.1%}  抓到 {(hit & o).sum() / max(o.sum(), 1):4.0%}"
              f"  誤報 {(hit & ~o).sum() / max(hit.sum(), 1):4.0%}")
    p, o, dry = (np.concatenate([r[2][k] for r in results]) for k in range(3))
    print("\n一小時內下雨機率：預測→實際")
    print("  全部位置    ", table(p, o))
    print("  現在沒雨的  ", table(p[dry], o[dry]))
    for name, sel in (("全部位置", slice(None)), ("現在沒雨的", dry)):
        hit, obs = p[sel] >= .4, o[sel]
        print(f"  {name}：抓到 {(hit & obs).sum() / max(obs.sum(), 1):.0%}，誤報 {(hit & ~obs).sum() / max(hit.sum(), 1):.0%}")
    print("\n單一時刻的下雨機率：預測→實際")
    for k, lead in enumerate(LEADS):
        rows = [r[1][k] for r in results]
        print(f"  {lead:2d} 分後 ", table(*(np.concatenate(c) for c in zip(*rows))))


if __name__ == "__main__":
    main()

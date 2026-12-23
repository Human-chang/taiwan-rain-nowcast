"""某個位置接下來會不會下雨。

分兩步：
1. 雨雲會不會到上空：沿著雲的移動方向倒退回去，看「上游」那一帶現在有多少比例有雨雲。
   看的範圍隨時間放大 (越久越不準)。用 2026-12-17～12-23 的歷史雷達圖校準，
   tools/verify_forecast.py 可以重新檢驗。
2. 到了上空會不會下到地面：用雨量站實況修正，見 ground.py 與 tools/verify_ground.py。

開始和停止的時間見 outlook()：一小時內說到 5 分鐘，一到三小時說到半小時。
"""
from datetime import timedelta

import numpy as np

from . import grid
from .ground import logistic, rain_rate
from .nowcast import RAIN_DBZ

MAX_LEAD = 90                   # 一小時內的預測最多推到觀測後幾分鐘
HORIZON = 180                   # 開始與停止的時間最多推到幾分鐘後
STEP = 5

# 前置時間 (分) → 要看上游附近幾格
_LEAD = [0, 10, 20, 30, 40, 50, 60, 90, 120, 180, 240]
_RADIUS = [1, 2, 4, 6, 8, 11, 11, 13, 16, 22, 28]

# 一小時內各時刻的最大機率 → 一小時內雨雲會到上空的機率 (歷史資料的實際比例)
_MAX_P = [0.0, 0.02, 0.09, 0.22, 0.37, 0.52, 0.67, 0.83, 0.97, 1.0]
_ANY_P = [0.01, 0.08, 0.21, 0.40, 0.60, 0.74, 0.86, 0.93, 0.98, 0.98]

# 邏輯迴歸係數。特徵依序是：ln(雷達推估雨量)、落地比例、上游雨量站、這裡的雨量站、ln(前置時間／30 分)、
# 第 1 與第 5 項相乘、第 4 與第 5 項相乘、
# 第 3 與第 4 項相乘 (上游在下、這裡還乾的時候不能太看重「這裡是乾的」)。_RADAR 給附近沒有雨量站的地方用，只有第 1、5、6 項。
# 2026-12-14～12-23 的 7 場雨、52 個時間點、68,693 站次，每場雨輪流當考題。
# START：現在沒下的地方，每 10 分鐘開始下雨的機率。SLOT：每半小時量得到雨的機率。
START = (-1.676, 0.522, 0.197, -0.569, 0.236, -1.358, 0.007, -0.397, -0.283)
START_RADAR = (-1.891, 0.873, -0.919, -0.126)
SLOT = (0.818, 0.572, 0.123, -0.253, 0.580, -0.391, -0.031, -0.216, -0.193)
SLOT_RADAR = (0.192, 1.090, -0.555, -0.207)
LIKELY = 0.3                    # 一小時後，半小時機率到這裡才說「可能有雨」

DIRS = ["北", "東北", "東", "東南", "南", "西南", "西", "西北"]


def radius(lead):
    return int(round(float(np.interp(lead, _LEAD, _RADIUS))))


def rate_name(mm):
    """只描述雨勢，避開氣象署有法定定義的「大雨、豪雨」。"""
    for limit, name in ((1, "毛毛雨"), (4, "小雨"), (10, "中等雨勢"), (30, "雨勢大")):
        if mm < limit:
            return name
    return "雨勢很大"


def direction(dx, dy):
    """dx 向東、dy 向北 → 八方位。"""
    return DIRS[int(round(np.degrees(np.arctan2(dx, dy)) / 45)) % 8]


class Echo:
    """一張回波圖的累加表，可以很快查任意位置附近的統計。"""

    def __init__(self, cleaned, raw):
        self.image = cleaned
        rain = cleaned >= RAIN_DBZ
        self.rain = self._table(rain)
        self.rate = self._table(np.where(rain, rain_rate(cleaned), 0))
        self.seen = self._table(raw > -500)

    @staticmethod
    def _table(a):
        return np.pad(np.cumsum(np.cumsum(a.astype(np.float64), 0), 1), ((1, 0), (1, 0)))

    @staticmethod
    def _sum(table, x, y, r):
        ix = np.rint(np.asarray(x)).astype(np.int64)
        iy = np.rint(np.asarray(y)).astype(np.int64)
        x0, x1 = np.clip(ix - r, 0, grid.NX), np.clip(ix + r + 1, 0, grid.NX)
        y0, y1 = np.clip(iy - r, 0, grid.NY), np.clip(iy + r + 1, 0, grid.NY)
        return table[y1, x1] - table[y0, x1] - table[y1, x0] + table[y0, x0]

    def probability(self, x, y, lead):
        r = radius(lead)
        return self._sum(self.rain, x, y, r) / (2 * r + 1) ** 2

    def mean_rate(self, x, y, lead):
        """附近有下雨的格子，平均每小時雨量。"""
        r = radius(lead)
        n = self._sum(self.rain, x, y, r)
        return np.where(n > 0.5, self._sum(self.rate, x, y, r) / np.maximum(n, 1), 0)

    def coverage(self, x, y, lead):
        """附近有多少比例在雷達看得到的範圍內。"""
        r = radius(lead)
        return self._sum(self.seen, x, y, r) / (2 * r + 1) ** 2


def any_probability(max_p):
    return np.interp(max_p, _MAX_P, _ANY_P)


def nearest_rain(image, x, y):
    """最近的雨區：(公里, 方位)；沒有就 None。"""
    iy, ix = np.nonzero(image >= RAIN_DBZ)
    if len(iy) == 0:
        return None
    dx = (ix - x) * grid.km_per_cell_x(grid.to_lonlat(x, y)[1])
    dy = (iy - y) * grid.KM_PER_CELL_Y
    d = np.hypot(dx, dy)
    k = int(np.argmin(d))
    return float(d[k]), direction(dx[k], dy[k])


def forecast(echo, motion, obs_time, now, lon, lat, land=None, ask=()):
    """land：ground.Ground，雨量站實況；None 時只能靠雷達。ask：另外想知道哪些時刻前後半小時的機率。"""
    from . import ground
    x, y = grid.to_cell(lon, lat)
    rows = []
    px, py = float(x), float(y)
    late = min(max(int((now - obs_time).total_seconds() // 60), 0), 30)
    for lead in range(0, max(MAX_LEAD, late + HORIZON + STEP) + 1, STEP):
        if lead:
            px, py = (float(v) for v in motion.back(px, py, STEP))
        ulon, ulat = grid.to_lonlat(px, py)
        rows.append({
            "time": obs_time + timedelta(minutes=lead), "lead": lead, "x": px, "y": py,
            "p": float(echo.probability(px, py, lead)),
            "rate": float(echo.mean_rate(px, py, lead)),
            "seen": float(echo.coverage(px, py, lead)),
            "lon": float(ulon), "lat": float(ulat),
        })
    end = now + timedelta(minutes=60)
    window = [r for r in rows if now - timedelta(minutes=STEP) < r["time"] <= end and r["lead"] <= MAX_LEAD]
    result = {"rows": rows, "window": window, "obs_time": obs_time, "say": None, "slots": [], "asked": [None] * len(ask)}

    u, v = (float(a) for a in motion.at(x, y))
    kx, ky = u * float(grid.km_per_cell_x(lat)), v * grid.KM_PER_CELL_Y
    speed = float(np.hypot(kx, ky) * 6)
    near = nearest_rain(echo.image, x, y)
    result["speed"] = speed
    result["heading"] = direction(kx, ky)
    result["bearing"] = float(np.degrees(np.arctan2(kx, ky)) % 360)
    result["motion_ok"] = motion.quality_at(x, y) >= 0.3
    result["nearest_km"], result["nearest_dir"] = near if near else (None, None)

    raining = close = False
    result["gauge"] = None
    if land is not None:
        km, station = land.nearest(x, y)
        if km <= 15:
            cloudy, wet = land.around(x, y)
            result["gauge"] = {"km": round(km, 1), "cloudy": cloudy, "wet": wet, "time": land.time, **station}
            close = km <= 5
            raining = close and bool(station["m10"])

    if not window:
        result.update(level="unknown", p60=None, title="雷達資料太舊，無法預測",
                      detail="氣象署超過半小時沒有更新，恢復後會自動重算。")
        return result
    if min(r["seen"] for r in window) < 0.5:
        result.update(level="unknown", p60=None, title="雷達看不到這附近",
                      detail="這個位置或它的上游在雷達觀測範圍外，不能當作沒有雨。")
        return result

    mm = float(ground.expected_rain([r["p"] for r in window], [r["rate"] for r in window], STEP))
    if land is None:
        p60 = ground.radar_only_probability(mm)
    else:
        up = min(window, key=lambda r: abs(r["time"] - now - timedelta(minutes=25)))
        p60 = float(land.probability(mm, up["x"], up["y"])[0])
    result["p60"] = p60
    result.update(outlook(rows, rows.index(window[0]), float(x), float(y), land, p60, raining, close, ask))
    return result


def outlook(rows, i0, x, y, land, p60, raining, close, ask=()):
    """現在有沒有雨、幾點開始、幾點停。rows 每 5 分鐘一列，rows[i0] 是現在。"""
    last = i0                                       # 雷達看得到上游的最後一列
    while last + 1 < len(rows) and last < i0 + HORIZON // STEP and rows[last + 1]["seen"] >= 0.5:
        last += 1
    centre = range(i0 + 1, last)
    f = _features(rows, centre, x, y, land) if len(centre) else None

    # 開始：一小時內每 10 分鐘「開始下」的機率 → 開始時間的中位數
    begin = None
    hazard = [_chance(START, START_RADAR, f[k]) for k in range(0, min(len(centre), 11), 2)] if f else []
    if p60 >= 0.2 and hazard:
        dry, done = 1.0, [0.0]
        for h in hazard:
            dry *= 1 - h
            done.append(1 - dry)
        half = done[-1] / 2
        k = next(k for k in range(1, len(done)) if done[k] >= half)
        minutes = 10 * (k - 1 + (half - done[k - 1]) / max(done[k] - done[k - 1], 1e-9))
        begin = min(i0 + int(minutes / STEP + 0.5), last)

    def half_hour(s):
        three = [f[k - i0 - 1] for k in (s + 1, s + 3, s + 5)]
        return _chance(SLOT, SLOT_RADAR, tuple(sum(v[n] for v in three) / 3 for n in range(4)) + three[1][4:])

    asked = []
    for t in ask:                                   # 指定時刻的前後 15 分鐘
        k = i0 + round((t - rows[i0]["time"]).total_seconds() / 60 / STEP)
        s = min(max(k - 3, i0), last - 6)
        asked.append(half_hour(s) if i0 <= k <= last and s >= i0 else None)

    # 一小時後：每半小時的機率，對齊整點和半點
    slots = []
    s = i0 + 60 // STEP
    while s > i0 and rows[min(s, len(rows) - 1)]["time"].minute % 30:
        s -= 1
    while s > i0 and s + 6 <= last:
        slots.append({"time": rows[s]["time"], "end": rows[s + 6]["time"], "p": half_hour(s)})
        s += 6

    def stop(i):
        """第 i 列以後，上空的雨雲從哪一列開始散掉；看得到的範圍內都不散就回傳 None。"""
        if rows[last]["p"] >= 0.5:
            return None
        k = last
        while k > i and rows[k - 1]["p"] < 0.5:
            k -= 1
        return k

    def span(k):
        """第 k 列說成什麼時候：一小時內是一個時刻 (頭尾相同)，之後是半小時。"""
        t = rows[k]["time"]
        if k <= i0 + 60 // STEP:
            return t, t
        t -= timedelta(minutes=t.minute % 30)
        return t, t + timedelta(minutes=30)

    def when(k):
        a, b = span(k)
        return f"約 {_clock(a)}" if a == b else f"約 {_clock(a)}～{_clock(b)}"

    until = f"{_clock(rows[last]['time'])} 前可能都不會停"
    above = rows[i0]["p"] >= 0.5
    if raining:
        here = "有雨" if above else "可能有雨（雨量站有量到，雷達不明顯）"
    elif above:
        here = "可能有雨（雷達有，雨量站沒量到）" if close else "可能有雨（雷達有，附近沒有雨量站）"
    else:
        here = "沒有雨"
    window = [r for r in rows[i0: i0 + 60 // STEP + 1] if r["lead"] <= MAX_LEAD]
    best = max(window, key=lambda r: r["p"])
    strength = f"雨雲強度約每小時 {best['rate']:.1f} mm（{rate_name(best['rate'])}）"

    def done(level, title, detail, start, end, status="unlikely", begins=None, ends=None, sees=rows[last]["time"]):
        """say 給人看，times 給程式讀，兩邊說的是同一件事。"""
        return {"level": level, "title": title, "detail": detail, "slots": slots, "asked": asked,
                "say": {"now": here, "start": start, "stop": end},
                "times": {"status": status, "raining": "yes" if raining and above else "maybe" if raining or above else "no",
                          "start": begins, "stop": ends, "sees_until": sees}}

    if raining and p60 >= 0.2:
        k = stop(i0)
        text = until if k is None else "隨時可能停" if k == i0 else f"{when(k)} 停"
        return done("wet", f"現在{'' if above else '可能'}有雨，{text}", strength, "已經在下", text,
                    "raining", None, None if k is None else span(k))
    if raining:
        return done("low", "附近剛下過雨，接下來機會不大", "上游方向的雨不多", "一小時內機會不大", None,
                    sees=rows[min(i0 + 60 // STEP, last)]["time"])
    if begin is not None:
        k = stop(begin)
        k = None if k is None else max(k, min(begin + 2, last))
        text = until if k is None else f"{when(k)} 停"
        soon = begin <= i0 + 1
        title = (("隨時會開始下雨" if soon else f"{when(begin)} 開始下雨") if p60 >= 0.5
                 else ("隨時可能下雨" if soon else f"可能下雨，{when(begin)} 開始"))
        return done("wet" if p60 >= 0.5 else "maybe", title, f"{text}。{strength}", "隨時" if soon else when(begin), text,
                    "soon", span(begin), None if k is None else span(k))

    first = next((n for n, v in enumerate(slots) if v["p"] >= LIKELY), None)
    if first is not None:
        n = first
        while n + 1 < len(slots) and slots[n + 1]["p"] >= LIKELY:
            n += 1
        ends = slots[n]["end"]
        a, b, top = _clock(slots[first]["time"]), _clock(ends), max(v["p"] for v in slots[first: n + 1])
        more = n + 1 < len(slots)                   # 後面還看得到，才知道會停
        return done("low", "一小時內機會不大，之後可能下雨", f"{a}～{b} 之間可能有雨，半小時機率最高 {top:.0%}",
                    f"約 {a}～{_clock(slots[first]['end'])}",
                    f"約 {b} 前後停" if more else f"{b} 前可能都不會停",
                    "later", (slots[first]["time"], slots[first]["end"]), (ends, ends) if more else None,
                    rows[last]["time"] if more else ends)
    none = f"{_clock(rows[last]['time'])} 前機會不大"
    if best["p"] >= 0.5:
        return done("low", "有雨雲經過，但多半不會下到地面" if p60 < 0.1 else "有雨雲經過，下雨機會不大",
                    f"雨雲 {_clock(next(r for r in window if r['p'] >= 0.5)['time'])} 前後在上空，但這一帶的雨量站多半沒量到雨", none, None)
    if p60 >= 0.07:
        return done("low", "下雨機會不大，但附近有雨雲", f"雨雲最可能在 {_clock(best['time'])} 前後經過", none, None)
    if slots and max(v["p"] for v in slots) >= 0.1:
        return done("dry", "一小時內不太會下雨", f"之後到 {_clock(slots[-1]['end'])}，每半小時的機率最高 {max(v['p'] for v in slots):.0%}", none, None)
    return done("dry", "一小時內不太會下雨", "上游方向目前沒有明顯雨區", none, None)


def _features(rows, centre, x, y, land):
    """每一列的特徵，雨量取前後 5 分鐘平均。最後一項是雨量站的可信程度。"""
    mm = [sum(rows[k + d]["p"] * rows[k + d]["rate"] for d in (-1, 0, 1)) / 3 for k in centre]
    t = [float(np.log(rows[k]["lead"] / 30)) for k in centre]
    if land is None:
        return [(float(np.log(max(m, 0.02))), 0.0, 0.0, 0.0, v, 0.0) for m, v in zip(mm, t)]
    a, landing, upstream, support = land.features(np.array(mm), np.array([rows[k]["x"] for k in centre]),
                                                  np.array([rows[k]["y"] for k in centre]))
    here = float(land.features(1.0, x, y)[2][0])
    return [(float(a[n]), float(landing[n]), float(upstream[n]), here, t[n], float(support[n] / (support[n] + 1)))
            for n in range(len(mm))]


def _chance(full, radar, f):
    a, landing, upstream, here, t, trust = f
    z = (full[0] + full[1] * a + full[2] * landing + full[3] * upstream + full[4] * here + full[5] * t
         + full[6] * a * t + full[7] * here * t + full[8] * upstream * here)
    return float(logistic(trust * z + (1 - trust) * (radar[0] + radar[1] * a + radar[2] * t + radar[3] * a * t)))


def _clock(t):
    return t.strftime("%H:%M")

"""把「上空有雨雲」換成「地面真的會下雨」。

氣象署的合成回波取整層大氣的最大值，高空的雨常常沒落到地面 (冬天尤其多)。只看回波，
2026-12-22～23 的雨量站檢驗誤報超過六成。所以用雨量站的即時回報，看這一帶上空有雨雲
的站有多少真的量到雨，再修正。這個比例每 10 分鐘重算，會跟著當天的天氣變。

「地面會下雨」的定義：接下來一小時，雨量站量得到 0.5 mm 以上 (雨量筒的最小刻度)。
係數由 tools/verify_ground.py --fit 產生。
"""
import numpy as np

from . import grid

WET_MM = 0.5
KM = grid.KM_PER_CELL_Y                          # 台灣附近東西、南北每格都約 1.3～1.4 公里

# 邏輯迴歸係數：常數、ln(雷達推估雨量)、落地比例、上游雨量站
# 2026-12-22 13 時～12-23 09 時，11 個時段、9,280 站次
FULL = (1.175, 0.929, 1.315, 0.727)
RADAR_ONLY = (0.012, 1.022)                      # 附近沒有雨量站 (海上) 或雨量站資料中斷時


def logistic(z):
    return 1 / (1 + np.exp(-np.clip(z, -30, 30)))


def rain_rate(dbz):
    """dBZ → 每小時雨量 (mm)，Marshall-Palmer。2026-12-23 上午與氣象署估計的總量比為 0.99。"""
    return (10 ** (np.asarray(dbz, np.float32) / 10) / 200) ** (1 / 1.6)


def expected_rain(p, rate, step_minutes=5):
    """沿路徑累積的雷達推估雨量 (mm)，假設全部落到地面。p、rate 第 0 軸是時間。"""
    return (np.asarray(p) * np.asarray(rate)).sum(axis=0) * step_minutes / 60


class Ground:
    def __init__(self, lon, lat, past_hour_mm, radar_frames, stations=None, time=None):
        """radar_frames：雨量站統計的那一小時內，整理過 (nowcast.clean) 的回波圖。"""
        self.stations, self.time = stations, time
        self.x, self.y = grid.to_cell(np.asarray(lon, float), np.asarray(lat, float))
        self.wet = np.asarray(past_hour_mm, float) >= WET_MM
        xi = np.clip(np.rint(self.x).astype(int), 1, grid.NX - 2)
        yi = np.clip(np.rint(self.y).astype(int), 1, grid.NY - 2)
        rates = []
        for f in radar_frames:                   # 雨會被風吹偏，看站上空 3×3 格的最大值
            top = np.max([f[yi + a, xi + b] for a in (-1, 0, 1) for b in (-1, 0, 1)], axis=0)
            rates.append(np.where(top >= 15, rain_rate(top), 0))
        above = np.mean(rates, axis=0)
        self.cloudy = above > 0.1
        # 照平均關係，上空這樣的回波應該有多少機會量到雨
        self.usual = logistic(-1.0 + 1.6 * np.log(np.maximum(above, 0.02))) * self.cloudy

    def _weights(self, x, y, km):
        dx = (np.atleast_1d(x)[:, None] - self.x[None]) * KM
        dy = (np.atleast_1d(y)[:, None] - self.y[None]) * KM
        return np.exp(-0.5 * (dx ** 2 + dy ** 2) / km ** 2)

    def features(self, rain_mm, ux, uy):
        """rain_mm：雷達推估一小時雨量；(ux, uy)：約半小時後會移過來的上游位置 (格)。"""
        w30, w12 = self._weights(ux, uy, 30.0), self._weights(ux, uy, 12.0)
        landing = np.log(((w30 * self.wet).sum(1) + 1.2) / ((w30 * self.usual).sum(1) + 1.2))
        support = w12.sum(1)
        upstream = np.log((w12 * self.wet).sum(1) / (support + 0.5) + 0.02)
        return np.log(np.maximum(np.atleast_1d(rain_mm), 0.02)), landing, upstream, support

    def probability(self, rain_mm, ux, uy, full=None, radar_only=None):
        full, radar_only = full or FULL, radar_only or RADAR_ONLY
        a, landing, upstream, support = self.features(rain_mm, ux, uy)
        trust = support / (support + 1.0)        # 附近雨量站越多，越相信雨量站
        return logistic(trust * (full[0] + full[1] * a + full[2] * landing + full[3] * upstream)
                        + (1 - trust) * (radar_only[0] + radar_only[1] * a))

    def around(self, x, y, km=30.0):
        """附近上空有雨雲的站數、其中真的量到雨的站數。"""
        near = np.hypot((self.x - x) * KM, (self.y - y) * KM) <= km
        return int((near & self.cloudy).sum()), int((near & self.cloudy & self.wet).sum())


    def nearest(self, x, y):
        """最近的雨量站：(公里, 站的資料)。"""
        d = np.hypot((self.x - x) * KM, (self.y - y) * KM)
        k = int(np.argmin(d))
        return float(d[k]), self.stations[k]


def radar_only_probability(rain_mm):
    return float(logistic(RADAR_ONLY[0] + RADAR_ONLY[1] * np.log(max(float(rain_mm), 0.02))))

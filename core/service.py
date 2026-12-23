"""背景更新：抓雷達圖、估移動、算未來的圖，並回答「這個位置會不會下雨」。"""
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import numpy as np

from . import cwa, grid, ground, nowcast, point, render

PAST = 7                                    # 動畫用幾張實測圖 (含最新共 1 小時)
MOTION_FRAMES = 5                           # 估移動用幾張
LEADS = list(range(10, point.MAX_LEAD + 1, 10))
PUBLISH_DELAY = timedelta(minutes=6, seconds=45)   # 氣象署通常在觀測後約 7 分鐘發布


def iso(t):
    return t.isoformat(timespec="seconds") if t else None


class Service:
    def __init__(self, client, log=lambda s: None):
        self.client = client
        self.log = log
        self.cond = threading.Condition()
        self.version = 0
        self.busy = "啟動中"
        self.error = None
        self.frames = []                    # [{id, time, kind}]
        self.images = {}
        self.obs_time = None                # 目前預測所根據的觀測時間
        self.echo = self.motion = self.land = None
        self.rain = {}                      # dataid → (時間, 格點定義, mm)
        self._wake = threading.Event()
        self._stop = False
        self._done_for = None

    # ---- 給伺服器用 ----
    def start(self):
        threading.Thread(target=self._loop, name="radar", daemon=True).start()

    def stop(self):
        self._stop = True
        self._wake.set()

    def refresh_now(self):
        self._wake.set()

    def _publish(self, **changes):
        with self.cond:
            for k, v in changes.items():
                setattr(self, k, v)
            self.version += 1
            self.cond.notify_all()

    def wait_change(self, version, timeout):
        with self.cond:
            self.cond.wait_for(lambda: self.version != version or self._stop, timeout)
            return self.version

    def state(self):
        with self.cond:
            return {"version": self.version, "busy": self.busy, "error": self.error,
                    "frames": [{"id": f["id"], "time": iso(f["time"]), "kind": f["kind"]}
                               for f in self.frames],
                    "obs_time": iso(self.obs_time), "bounds": grid.bounds(),
                    "arrows": self._arrows()}

    def image(self, frame_id):
        with self.cond:
            return self.images.get(frame_id)

    def _arrows(self):
        """有回波的地方才給移動箭頭。"""
        if self.motion is None or self.echo is None:
            return []
        out = []
        for i in range(0, len(self.motion.ys)):
            for j in range(0, len(self.motion.xs)):
                x, y = float(self.motion.xs[j]), float(self.motion.ys[i])
                if self.motion.quality[i, j] < 0.5 or x >= grid.NX or y >= grid.NY:
                    continue
                if float(self.echo._sum(self.echo.rain, x, y, 12)) < 12:
                    continue
                lon, lat = grid.to_lonlat(x, y)
                kx = float(self.motion.u[i, j]) * float(grid.km_per_cell_x(lat))
                ky = float(self.motion.v[i, j]) * grid.KM_PER_CELL_Y
                out.append({"lon": round(float(lon), 4), "lat": round(float(lat), 4),
                            "deg": round(float(np.degrees(np.arctan2(kx, ky)) % 360), 1),
                            "kmh": round(float(np.hypot(kx, ky) * 6), 1)})
        return out

    def forecast(self, lon, lat):
        """一個位置的預測；資料還沒好時回傳 None。"""
        with self.cond:
            echo, motion, obs, land = self.echo, self.motion, self.obs_time, self.land
            rain = dict(self.rain)
        if echo is None:
            return None
        if not grid.inside(lon, lat):
            return {"level": "unknown", "p60": None, "title": "超出雷達圖範圍",
                    "detail": "請點選臺灣和鄰近海域。", "window": [], "path": [], "say": None, "slots": []}
        f = point.forecast(echo, motion, obs, datetime.now(cwa.TZ), lon, lat, land)
        f["path"] = [{"time": iso(r["time"]), "lon": r["lon"], "lat": r["lat"]}
                     for r in f["window"] if r["time"].minute % 10 == 0]
        f["window"] = [{"time": iso(r["time"]), "p": round(r["p"], 3), "rate": round(r["rate"], 2)}
                       for r in f["window"]]
        f["slots"] = [{"time": iso(r["time"]), "end": iso(r["end"]), "p": round(r["p"], 3)} for r in f["slots"]]
        f["obs_time"] = iso(f["obs_time"])
        if f["gauge"]:
            f["gauge"]["time"] = iso(f["gauge"]["time"])
        del f["rows"], f["asked"]
        f.pop("times", None)
        f["official"] = {name: self._rain_at(rain.get(dataid), lon, lat)
                         for name, dataid in (("past", cwa.QPE), ("next", cwa.QPF))}
        return f

    @staticmethod
    def _rain_at(item, lon, lat):
        if not item:
            return None
        t, (lon0, lat0, res), mm = item
        j, i = int(round((lon - lon0) / res)), int(round((lat - lat0) / res))
        if not (0 <= i < mm.shape[0] and 0 <= j < mm.shape[1]):
            return None
        v = float(mm[i, j])
        return {"time": iso(t), "mm": None if np.isnan(v) else round(v, 2)}

    # ---- 背景工作 ----
    def _loop(self):
        while not self._stop:
            wait = 30.0
            try:
                self._update()
                if self._done_for:
                    due = self._done_for + cwa.STEP + PUBLISH_DELAY
                    wait = max((due - datetime.now(cwa.TZ)).total_seconds(), 20.0)
                self._publish(busy=None, error=None)
            except cwa.CwaError as e:
                self.log(str(e))
                self._publish(busy=None, error=str(e))
            except Exception:
                self.log(traceback.format_exc())
                self._publish(busy=None, error="更新時發生問題，細節寫在記錄檔；稍後會自動再試。")
            # 睡眠喚醒後時鐘會跳，所以每次最多等 60 秒就重新檢查一次
            end = time.monotonic() + wait
            while not self._stop and time.monotonic() < end:
                if self._wake.wait(min(60.0, max(end - time.monotonic(), 0.1))):
                    break
                if self._done_for and datetime.now(cwa.TZ) > self._done_for + cwa.STEP + PUBLISH_DELAY:
                    break
            self._wake.clear()

    def _update(self):
        times = self.client.list_times(hours=2.2)
        if not times:
            raise cwa.CwaError("氣象署最近兩小時沒有雷達資料，稍後會自動再試。")
        latest = times[-1]
        if latest == self._done_for:
            return
        want = [t for t in times if t > latest - cwa.STEP * PAST]
        got = {}
        self._publish(busy=f"讀取雷達圖 0／{len(want)}", error=None)
        first_time = self.echo is None

        def fetch(t):
            try:
                return t, self.client.frame(t)
            except cwa.CwaError as e:                      # 氣象署偶爾會缺一張舊圖，略過就好
                if t == latest:
                    raise
                self.log(f"{t:%m/%d %H:%M} 的雷達圖抓不到，略過：{e}")
                return t, None

        with ThreadPoolExecutor(4) as pool:                # 新的先抓，先看得到
            for t, dbz in pool.map(fetch, reversed(want)):
                if dbz is None:
                    continue
                got[t] = dbz
                self._publish(busy=f"讀取雷達圖 {len(got)}／{len(want)}")
                if first_time:
                    self._show(got, [], None)

        self._publish(busy="估算雲的移動")
        run = [latest]                                     # 時間連續的最近幾張
        while len(run) < MOTION_FRAMES and run[0] - cwa.STEP in got:
            run.insert(0, run[0] - cwa.STEP)
        if len(run) < 3:
            self._show(got, [], None)
            raise cwa.CwaError("最近的雷達圖有缺漏，暫時無法預測；稍後會自動再試。")
        motion = nowcast.estimate_motion([got[t] for t in run])
        cleaned = nowcast.clean(got[latest])
        echo = point.Echo(cleaned, got[latest])
        future = list(zip([latest + timedelta(minutes=m) for m in LEADS],
                          nowcast.advect(cleaned, motion, LEADS)))
        self._show(got, future, latest)
        self._publish(busy="讀取雨量站")
        land = self._ground(got)
        if land is None and self.land and latest - self.land.time <= timedelta(minutes=30):
            land = self.land                               # 偶爾斷線時沿用剛才的
        self._publish(echo=echo, motion=motion, land=land, obs_time=latest)
        self._done_for = latest

        self._publish(busy="讀取氣象署雨量")
        for dataid in (cwa.QPE, cwa.QPF):
            try:                                           # 只是對照用，抓不到不影響預測
                self.rain[dataid] = self.client.rain_grid(dataid)
            except (cwa.CwaError, ValueError, TypeError) as e:
                self.log(f"{dataid}: {e}")
        self.client.prune()

    def _ground(self, got):
        """雨量站實況；抓不到時回傳 None，預測改成只看雷達 (畫面上會註明)。"""
        try:
            t, rows = self.client.gauges()
        except cwa.CwaError as e:
            self.log(f"雨量站：{e}")
            return None
        same_hour = [nowcast.clean(f) for k, f in got.items() if t - timedelta(hours=1) < k <= t]
        if len(rows) < 50 or len(same_hour) < 3:
            self.log(f"雨量站資料不夠用：{len(rows)} 站、同時段雷達圖 {len(same_hour)} 張")
            return None
        return ground.Ground([r["lon"] for r in rows], [r["lat"] for r in rows], [r["h1"] for r in rows],
                             same_hour, [{k: r[k] for k in ("name", "m10", "h1")} for r in rows], t)

    def _show(self, got, future, base):
        frames, images = [], {}
        for t in sorted(got):
            i = "o" + t.strftime("%Y%m%d%H%M")
            images[i] = self.images.get(i) or render.png(got[t], got[t] < -500)
            frames.append({"id": i, "time": t, "kind": "obs"})
        for t, dbz in future:
            i = f"f{base:%Y%m%d%H%M}-{t:%H%M}"
            images[i] = render.png(dbz)
            frames.append({"id": i, "time": t, "kind": "fcst"})
        self._publish(frames=frames, images=images)

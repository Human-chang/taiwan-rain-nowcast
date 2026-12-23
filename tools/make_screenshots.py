"""用程式產生的假雨帶拍 README 的畫面，不連氣象署、不用授權碼。底圖仍是真的開放街圖。

    python -X utf8 tools/make_screenshots.py            拍淺色、深色，存到 docs
    python -X utf8 tools/make_screenshots.py --serve    只開著假資料的畫面，自己用瀏覽器看
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import main
from core import cwa, grid, ground, nowcast

PORT = 47819
PLACE = {"id": "demo", "name": "範例地點", "lat": 24.15, "lon": 120.68}
EAST, NORTH = 5, 2                                  # 雨帶每 10 分鐘移動幾格


def smooth(a, r):
    fy, fx = np.fft.fftfreq(a.shape[0])[:, None], np.fft.rfftfreq(a.shape[1])[None]
    b = np.fft.irfft2(np.fft.rfft2(a) * np.exp(-2 * (np.pi * r) ** 2 * (fx ** 2 + fy ** 2)), a.shape)
    return (b - b.mean()) / b.std()


class FakeClient:
    """長得像 cwa.Client，但每張圖都是亂數做的雨帶。"""
    def __init__(self):
        rng = np.random.default_rng(12)
        size = (grid.NY, grid.NX)
        field = 1.1 * smooth(rng.normal(size=size), 28) + 0.8 * smooth(rng.normal(size=size), 7) + 0.35 * smooth(rng.normal(size=size), 2)
        x, y = (float(v) for v in grid.to_cell(PLACE["lon"], PLACE["lat"]))
        gy, gx = np.mgrid[0:grid.NY, 0:grid.NX].astype(np.float32)
        along = (gx - x) + 0.5 * (gy - y)                       # 斜的雨帶，約 35 分鐘後到範例地點
        near = np.exp(-((gy - y) / 150) ** 2)
        field += 2.3 * np.exp(-((along + 42) / 20) ** 2) * near - 2.6 * np.exp(-((along - 14) / 26) ** 2) * near - 1.2
        self.base = np.where(field > 0.45, np.minimum(12 + 12 * field, 52), grid.NOECHO).astype(np.float32)
        now = datetime.now(cwa.TZ) - timedelta(minutes=8)
        self.latest = now.replace(minute=now.minute // 10 * 10, second=0, microsecond=0)

    def list_times(self, hours=1.5):
        return [self.latest - cwa.STEP * k for k in range(9, -1, -1)]

    def frame(self, t):
        k = round((t - self.latest) / cwa.STEP)
        return np.roll(self.base, (NORTH * k, EAST * k), (0, 1))

    def gauges(self):
        rng = np.random.default_rng(5)
        lon, lat = rng.uniform(120.1, 121.7, 700), rng.uniform(22.6, 25.2, 700)
        x, y = (np.rint(v).astype(int) for v in grid.to_cell(lon, lat))
        rate = [ground.rain_rate(nowcast.clean(self.frame(self.latest - cwa.STEP * k)))[y, x] * (rng.random(700) < 0.75) for k in range(6)]
        return self.latest, [{"name": f"範例站 {n + 1}", "lon": float(lon[n]), "lat": float(lat[n]), "m10": round(float(rate[0][n]) / 6, 1),
                              "h1": round(float(sum(r[n] for r in rate)) / 6, 1)} for n in range(700)]

    def rain_grid(self, dataid):
        raise cwa.CwaError("範例資料沒有這一項")

    def prune(self):
        pass


class Page(main.Handler):
    """Edge 在網頁載入完成時拍照，所以多放一張要等 9 秒的圖，讓地圖和預測先畫好。"""
    def _static(self, path):
        if path == "/wait.png":
            time.sleep(9)
            return self._send(404, {})
        if path != "/":
            return super()._static(path)
        with open(os.path.join(main.WEB, "index.html"), encoding="utf-8") as f:
            page = f.read().replace("</body>", '<img src="/wait.png" style="display:none"></body>')
        self._send(200, page.encode(), "text/html; charset=utf-8", "no-cache")


def edge():
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        exe = os.path.join(base or "", "Microsoft", "Edge", "Application", "msedge.exe")
        if base and os.path.exists(exe):
            return exe
    sys.exit("找不到 Microsoft Edge")


def run():
    work = tempfile.mkdtemp(prefix="rain_demo_")
    main.CONFIG, main.LOG = os.path.join(work, "c.json"), os.path.join(work, "t.log")
    main.place_name = lambda lon, lat: "範例地點"
    main.cwa.read_key = lambda path: "demo"
    main.cwa.Client = lambda key, cache: FakeClient()
    save = lambda theme: json.dump({"places": [PLACE], "last": PLACE, "theme": theme}, open(main.CONFIG, "w", encoding="utf-8"))
    save("light")
    server = main.Server(("127.0.0.1", PORT), main.Handler if "--serve" in sys.argv else Page)
    main.Handler.app = app = main.App(PORT, True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    while app.service.obs_time is None or app.service.busy:
        time.sleep(0.2)
    print(app.service.forecast(PLACE["lon"], PLACE["lat"])["title"], app.service.error or "")
    if "--serve" in sys.argv:
        print(f"http://127.0.0.1:{PORT}/")
        threading.Event().wait()
    os.makedirs(os.path.join(ROOT, "docs"), exist_ok=True)
    for theme in ("light", "dark"):
        app.config.update({"theme": theme})
        out = os.path.join(ROOT, "docs", f"screenshot-{theme}.png")
        subprocess.run([edge(), "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-prefers-reduced-motion", "--no-first-run",
                        f"--user-data-dir={work}/edge", "--window-size=1320,860", f"--screenshot={out}",
                        f"http://127.0.0.1:{PORT}/"], timeout=60, capture_output=True)
        print(out, os.path.getsize(out) if os.path.exists(out) else "沒拍到")


if __name__ == "__main__":
    run()

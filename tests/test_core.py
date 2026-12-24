"""python -X utf8 -m unittest discover tests      只用程式產生的假資料，不連網。"""
import http.server
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from unittest import mock
from datetime import datetime, timedelta

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import main
from core import cwa, grid, ground, nowcast, past, point, public, render

main.LOG = os.path.join(tempfile.mkdtemp(), "test.log")      # 不寫進正式的記錄檔
T0 = datetime(2026, 12, 23, 9, 0, tzinfo=cwa.TZ)


def scene(shift_x, shift_y, seed=3):
    """幾團雨，整體平移 (shift_x, shift_y) 格。"""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:grid.NY, 0:grid.NX].astype(np.float32)
    a = np.zeros((grid.NY, grid.NX), np.float32)
    for cx, cy, r, top in zip(rng.uniform(300, 640, 40), rng.uniform(250, 640, 40),
                              rng.uniform(5, 16, 40), rng.uniform(25, 45, 40)):
        a = np.maximum(a, top * np.exp(-((x - cx - shift_x) ** 2 + (y - cy - shift_y) ** 2) / (2 * r * r)))
    return np.where(a >= 5, a, grid.NOECHO)


class Motion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.frames = [scene(4.0 * k, -2.0 * k) for k in range(5)]        # 往東 4 格、往南 2 格／10 分鐘
        cls.motion = nowcast.estimate_motion(cls.frames)

    def test_correlation_never_exceeds_one(self):
        """單精度 FFT 曾經在回波稀疏的地方算出大於 1 的相關係數。"""
        rng = np.random.default_rng(5)
        imgs = [np.zeros((grid.NY, grid.NX), np.float32) for _ in range(3)]
        for k, im in enumerate(imgs):
            im[300:330, 300 + 3 * k:340 + 3 * k] = 45
            im[380:384, 420:440] = rng.uniform(10, 12, (4, 20))
        ys, xs = np.meshgrid(np.arange(232, 472, 24), np.arange(232, 520, 24), indexing="ij")
        top = nowcast._correlate(imgs, ys.ravel(), xs.ravel()).max()
        self.assertLessEqual(float(top), 1.0 + 1e-6)

    def test_velocity(self):
        good = self.motion.quality > 0.6
        self.assertGreater(good.sum(), 50)
        self.assertAlmostEqual(float(np.median(self.motion.u[good])), 4.0, delta=0.3)
        self.assertAlmostEqual(float(np.median(self.motion.v[good])), -2.0, delta=0.3)

    def test_advect_matches_truth(self):
        out = nowcast.advect(nowcast.clean(self.frames[-1]), self.motion, [30, 60])
        for img, k in zip(out, (7, 10)):
            a, b = img >= 20, scene(4.0 * k, -2.0 * k) >= 20
            self.assertGreater((a & b).sum() / (a | b).sum(), 0.75)

    def test_point_arrival_time(self):
        """小雨團的中心 40 分鐘後會到這個位置：機率的重心應該落在 40 分鐘前後。"""
        img = np.full((grid.NY, grid.NX), grid.NOECHO, np.float32)
        yy, xx = np.mgrid[0:grid.NY, 0:grid.NX]
        img[(xx - 400) ** 2 + (yy - 450) ** 2 <= 7 ** 2] = 35
        cleaned = nowcast.clean(img)
        lon, lat = grid.to_lonlat(400 + 4 * 4, 450 - 2 * 4)              # 每 10 分鐘東 4 格、南 2 格
        f = point.forecast(point.Echo(cleaned, img), self.motion, T0, T0, lon, lat)
        p = np.array([r["p"] for r in f["window"]])
        minutes = np.array([(r["time"] - T0).total_seconds() / 60 for r in f["window"]])
        self.assertAlmostEqual(float((p * minutes).sum() / p.sum()), 40, delta=5)
        self.assertLess(p[0], 0.05)                                      # 現在還沒下
        self.assertEqual(f["heading"], "東南")

    def test_no_echo(self):
        empty = [np.full((grid.NY, grid.NX), grid.NOECHO, np.float32)] * 5
        m = nowcast.estimate_motion(empty)
        f = point.forecast(point.Echo(nowcast.clean(empty[0]), empty[0]), m, T0, T0, 121.0, 24.0)
        self.assertEqual(f["level"], "dry")
        self.assertFalse(f["motion_ok"])
        self.assertIsNone(f["nearest_km"])


class PointCases(unittest.TestCase):
    def setUp(self):
        z = np.zeros((36, 38), np.float32)
        self.still = nowcast.Motion(np.arange(16, grid.NY, 24), np.arange(16, grid.NX, 24), z, z, z + 1)

    def test_unseen_is_not_dry(self):
        img = np.full((grid.NY, grid.NX), grid.NODATA, np.float32)
        f = point.forecast(point.Echo(nowcast.clean(img), img), self.still, T0, T0, 121.0, 24.0)
        self.assertEqual(f["level"], "unknown")
        self.assertIsNone(f["p60"])

    def test_stale_data(self):
        img = np.full((grid.NY, grid.NX), grid.NOECHO, np.float32)
        f = point.forecast(point.Echo(nowcast.clean(img), img), self.still, T0, T0 + timedelta(hours=3), 121.0, 24.0)
        self.assertEqual(f["level"], "unknown")

    def test_directions(self):
        self.assertEqual([point.direction(*d) for d in ((0, 1), (1, 1), (1, 0), (0, -1), (-1, 0))],
                         ["北", "東北", "東", "南", "西"])


class GroundCorrection(unittest.TestCase):
    """同樣的雷達圖，雨量站有沒有量到雨，結論要不一樣。"""
    def run_case(self, wet):
        z = np.zeros((36, 38), np.float32)
        still = nowcast.Motion(np.arange(16, grid.NY, 24), np.arange(16, grid.NX, 24), z, z, z + 1)
        img = np.full((grid.NY, grid.NX), grid.NOECHO, np.float32)
        x, y = (int(v) for v in grid.to_cell(121.0, 24.0))
        img[y - 40:y + 40, x - 40:x + 40] = 30                     # 上空一大片雨雲
        cleaned = nowcast.clean(img)
        lon, lat = (a.ravel() for a in np.meshgrid(np.linspace(120.7, 121.3, 9), np.linspace(23.7, 24.3, 9)))
        mm = 2.5 if wet else 0.0
        land = ground.Ground(lon, lat, np.full(lon.size, mm), [cleaned] * 6,
                             [{"name": "測站", "m10": mm / 5, "h1": mm}] * lon.size, T0)
        return point.forecast(point.Echo(cleaned, img), still, T0, T0, 121.0, 24.0, land)

    def test_rain_reaches_ground(self):
        f = self.run_case(True)
        self.assertGreater(f["p60"], 0.8)
        self.assertTrue(f["title"].startswith("現在有雨"))
        self.assertEqual(f["gauge"]["cloudy"], f["gauge"]["wet"])

    def test_rain_stays_aloft(self):
        f = self.run_case(False)
        self.assertLess(f["p60"], 0.2)
        self.assertGreater(min(r["p"] for r in f["window"]), 0.9)   # 上空確實有雨雲
        self.assertIn("雨雲經過", f["title"])

    def test_no_gauge_nearby_uses_radar(self):
        far = ground.Ground([120.2], [22.6], [0.0], [np.zeros((grid.NY, grid.NX), np.float32)] * 3, [{}], T0)
        x, y = grid.to_cell(122.5, 25.0)
        self.assertAlmostEqual(float(far.probability(2.0, x, y)[0]), ground.radar_only_probability(2.0), places=6)

    def test_hourly_rain_across_midnight(self):
        a, b, c = {"s": (121, 24, 7.0)}, {"s": (121, 24, 9.0)}, {"s": (121, 24, 1.5)}
        end = datetime(2026, 12, 24, 1, 0, tzinfo=cwa.TZ)
        _, _, before, after = cwa.hourly_rain(a, b, c, end)
        self.assertEqual((before[0], after[0]), (2.0, 1.5))


class Outlook(unittest.TestCase):
    """往東每 10 分鐘 6 格 (約時速 46 公里) 的雨帶，抵達和離開的時間要對。"""
    def run_case(self, near, far, wet=False, ask=(), hide=None):
        shape = (36, 38)
        z = np.zeros(shape, np.float32)
        motion = nowcast.Motion(np.arange(16, grid.NY, 24), np.arange(16, grid.NX, 24), z + 6, z, z + 1)
        img = np.full((grid.NY, grid.NX), grid.NOECHO, np.float32)
        x, y = (int(round(float(v))) for v in grid.to_cell(121.0, 24.0))
        img[y - 60:y + 60, x - far:x - near] = 38
        if hide:
            img[:, :x - hide] = -999
        cleaned = nowcast.clean(img)
        lon, lat = (a.ravel() for a in np.meshgrid(np.linspace(119.0, 121.3, 24), np.linspace(23.5, 24.5, 11)))
        gx, _ = grid.to_cell(lon, lat)
        mm = np.where((gx > x - far) & (gx < x - near), 4.0, 0.0)          # 雨帶底下的雨量站都量到雨
        if wet:
            mm[:] = 4.0
        land = ground.Ground(lon, lat, mm, [cleaned] * 6, [{"name": "站", "m10": m / 6, "h1": m} for m in mm], T0)
        return point.forecast(point.Echo(cleaned, img), motion, T0, T0, 121.0, 24.0, land, ask)

    @staticmethod
    def minutes(text):
        h, m = (int(v) for v in re.search(r"(\d\d):(\d\d)", text).groups())
        return (h * 60 + m - T0.hour * 60 - T0.minute) % 1440

    def test_start_and_stop_within_an_hour(self):
        f = self.run_case(18, 33)                                          # 30 分鐘後到，55 分鐘後走
        self.assertGreater(f["p60"], 0.5)
        self.assertAlmostEqual(self.minutes(f["say"]["start"]), 30, delta=10)
        self.assertAlmostEqual(self.minutes(f["say"]["stop"]), 55, delta=10)
        self.assertEqual(self.minutes(f["say"]["start"]) % 5, 0)
        self.assertEqual(f["say"]["now"], "沒有雨")
        self.same(f, "soon", "no")

    def test_rain_after_one_hour_uses_half_hours(self):
        f = self.run_case(60, 90)                                          # 100 分鐘後到，150 分鐘後走
        self.assertLess(f["p60"], 0.2)
        self.assertRegex(f["say"]["start"], r"^約 \d\d:[03]0～\d\d:[03]0$")
        self.assertAlmostEqual(self.minutes(f["say"]["start"]), 100, delta=35)
        self.assertTrue(all(s["time"].minute % 30 == 0 and s["end"] - s["time"] == timedelta(minutes=30) for s in f["slots"]))
        self.assertEqual(len(f["slots"]), 4)
        self.same(f, "later", "no")
        self.assertEqual(f["times"]["start"][1] - f["times"]["start"][0], timedelta(minutes=30))

    def test_raining_now(self):
        f = self.run_case(-30, 24, wet=True)                               # 雨帶蓋在頭上，40 分鐘後走
        self.assertEqual(f["say"]["now"], "有雨")
        self.assertAlmostEqual(self.minutes(f["say"]["stop"]), 40, delta=10)
        self.same(f, "raining", "yes")
        f = self.run_case(-30, 200, wet=True)
        self.assertIn("不會停", f["say"]["stop"])
        self.same(f, "raining", "yes")

    def test_dry(self):
        f = self.run_case(500, 600)
        self.same(f, "unlikely", "no")
        self.assertIsNone(f["times"]["start"] or f["times"]["stop"])

    def same(self, f, status, raining):
        """給程式讀的時間，要跟給人看的文字說的一樣。"""
        t, say = f["times"], f["say"]
        self.assertEqual((t["status"], t["raining"]), (status, raining))
        clocks = lambda v: [f"{x:%H:%M}" for x in (v[:1] if v[0] == v[1] else v)]
        found = lambda s: re.findall(r"\d\d:\d\d", s or "")
        if t["start"] and say["start"] != "隨時":
            self.assertEqual(found(say["start"]), clocks(t["start"]))
        if t["stop"]:
            self.assertEqual(found(say["stop"]), clocks(t["stop"]))
        elif say["stop"]:
            self.assertEqual(found(say["stop"]), [f"{t['sees_until']:%H:%M}"])

    def test_ask_a_time(self):
        at = lambda m: T0 + timedelta(minutes=m)
        a = self.run_case(18, 33, ask=[at(0), at(42), at(130), at(400)])["asked"]
        self.assertGreater(a[1], max(a[0], a[2]))
        self.assertIsNone(a[3])

    def test_stops_where_radar_cannot_see(self):
        f = self.run_case(500, 600, hide=60)                               # 上游 60 格以外看不到 → 約 100 分鐘
        self.assertLess(self.minutes(f["say"]["start"]), 130)
        self.assertLess(len(f["slots"]), 3)

    def test_phone_uses_same_numbers(self):
        with open(os.path.join(ROOT, "android", "core", "Outlook.java"), encoding="utf-8") as f:
            java = f.read()
        for name in ("START", "START_RADAR", "SLOT", "SLOT_RADAR"):
            found = re.search(rf" {name} = \{{([^}}]+)\}}", java)[1]
            self.assertEqual(tuple(float(v) for v in found.split(",")), getattr(point, name))


class AssistantJson(unittest.TestCase):
    """--json 的欄位是對外的約定。這裡失敗時，不要改測試了事：先看 SKILL.md 的規則。"""
    KEYS = {"format": int, "name": str, "lat": float, "lon": float, "asked_at": str, "radar_time": str, "status": str, "raining": str,
            "chance_1h": float, "chance_1h_time": dict, "start_time": dict, "stop_time": dict, "sees_until": str, "title": str, "detail": str, "now": str,
            "start": str, "stop": str, "later": list, "gauge": dict, "gauge_time": str, "note": str, "target": dict}
    NEVER_NULL = {"format", "name", "lat", "lon", "asked_at", "radar_time", "status", "chance_1h_time", "title", "detail", "later"}

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("rain", os.path.join(ROOT, "assistant", "rain.py"))
        cls.rain = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.rain)

        class Fake:
            def list_times(self):
                return [T0 - cwa.STEP * k for k in range(5, -1, -1)]

            def band(self, t, y0, y1):
                k = (t - T0) / cwa.STEP
                img = scene(6 * k, 0)
                img[:, :330] = -999                                        # 西邊看不到
                return img

            def gauges(self):
                lon, lat = (a.ravel() for a in np.meshgrid(np.linspace(120.2, 121.8, 10), np.linspace(22.5, 25, 10)))
                return T0, [{"name": "站", "lon": x, "lat": y, "m10": 0.0, "h1": 0.0} for x, y in zip(lon, lat)]
        cls.Fake = Fake
        west = float(grid.to_lonlat(250, 440)[0])
        cls.places = [cls.rain.place(s, T0) for s in ("24.0,121.0,甲@10:00", f"24.0,{west:.4f},乙", "24.0,121.0")]
        cls.out = json.loads(json.dumps(cls.rain.look(cls.places, T0, Fake()), ensure_ascii=False))

    def check(self, d, target):
        self.assertEqual(list(d), [k for k in self.KEYS if k != "target" or target])
        for k, v in d.items():
            if v is None:
                self.assertNotIn(k, self.NEVER_NULL)
            else:
                self.assertIsInstance(v, self.KEYS[k], k)
        self.assertEqual(d["format"], 1)
        self.assertIn(d["status"], ("raining", "soon", "later", "unlikely", "unknown"))
        self.assertIn(d["raining"], ("yes", "maybe", "no", None))
        a, b = (datetime.fromisoformat(d["chance_1h_time"][k]) for k in ("from", "to"))
        self.assertEqual((a, b - a), (datetime.fromisoformat(d["asked_at"]), timedelta(hours=1)))
        for v in [d["start_time"], d["stop_time"]] + d["later"]:
            if v:
                self.assertLessEqual(datetime.fromisoformat(v["from"]), datetime.fromisoformat(v["to"]))
        self.assertTrue(all(list(v) == ["from", "to", "chance"] for v in d["later"]))
        self.assertTrue(d["gauge"] is None or list(d["gauge"]) == ["name", "km", "m10", "h1"])

    def test_fields(self):
        self.assertEqual([d["name"] for d in self.out[:2]], ["甲", "乙"])
        for d, target in zip(self.out, (True, False, False)):
            self.check(d, target)
        self.assertEqual(self.out[0]["target"]["time"], "2026-12-23T10:00+08:00")
        self.assertIsNotNone(self.out[0]["chance_1h"])

    def test_unseen_is_unknown(self):
        d = self.out[1]
        self.assertEqual(d["status"], "unknown")
        self.assertTrue(all(d[k] is None for k in ("raining", "chance_1h", "start_time", "stop_time", "sees_until")))

    def test_missing_downloads(self):
        """少一兩張雷達圖照算，雨量站抓不到要說；雷達圖太少就不能回答。"""
        def look(lost, gauges=True):
            c = self.Fake()
            band, times = c.band, c.list_times()

            def bad(*_):
                raise cwa.CwaError("讀不到（甲檔）。")
            c.band = lambda t, a, b: bad() if times.index(t) in lost else band(t, a, b)
            if not gauges:
                c.gauges = bad
            return self.rain.look(self.places[:1], T0, c)[0]
        d = look({5})                                                      # 最新那張抓不到
        self.assertEqual((d["radar_time"], d["note"]), ("2026-12-23T08:50+08:00", None))
        d = look((), gauges=False)
        self.check(d, True)
        self.assertIn("讀不到（甲檔）。這次沒有雨量站資料", d["note"])
        self.assertIn("注意：" + d["note"], self.rain.text(d))
        self.assertNotIn("附近沒有雨量站", self.rain.text(d))
        with self.assertRaisesRegex(cwa.CwaError, "最近 6 張雷達圖有 4 張抓不到。讀不到（甲檔）"):
            look({0, 1, 2, 3})
        with self.assertRaisesRegex(cwa.CwaError, "甲檔"):
            look({3})                                                      # 剩 5 張，但最新的不連續

    def run_main(self, *args, client=None):
        """跑一次指令，回傳 (stdout, stderr)。"""
        out, err = (io.TextIOWrapper(io.BytesIO(), encoding="utf-8") for _ in range(2))
        with (mock.patch.object(sys, "argv", ["rain.py", *args]), mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err),
              mock.patch.object(self.rain, "Public", lambda _: client or mock.Mock()), mock.patch.object(self.rain, "look", lambda *_: self.out[:1])):
            self.rain.main()
        return [(f.seek(0), f.read())[1] for f in (out, err)]

    def test_text_says_which_hour(self):
        self.assertIn("一小時內下雨機率（09:00～10:00）：", self.rain.text(self.out[0]))

    def test_log_somewhere_else(self):
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "會保留的資料夾", "a.jsonl")
        with mock.patch.object(self.rain, "LOG", os.path.join(folder, "rain_log.jsonl")):
            self.run_main("24.0,121.0", "--log", path)
            self.assertFalse(os.path.exists(self.rain.LOG))                # 指定了位置，就不寫在程式資料夾
            self.run_main("24.0,121.0", "--log", path)
            self.run_main("24.0,121.0", "--log", folder)                   # 給資料夾也可以
            self.assertTrue(os.path.exists(self.rain.LOG))
            _, err = self.run_main("24.0,121.0", "--log", os.path.join(path, "b.jsonl"))
            self.assertIn("沒有記下來", err)                                # 存不進去要說，但查詢照樣成功
            with self.assertRaisesRegex(SystemExit, "還沒有查詢紀錄.*none.jsonl"):
                self.run_main("--check", "--log", os.path.join(folder, "none.jsonl"))
        with open(path, encoding="utf-8") as f:
            self.assertEqual([json.loads(line)["name"] for line in f], ["甲", "甲"])

    def test_check_reads_that_log(self):
        path = os.path.join(tempfile.mkdtemp(), "a.jsonl")
        t = datetime.now(cwa.TZ) - timedelta(hours=3)
        old = {"asked_at": t.isoformat(timespec="minutes"), "lat": 24.0, "lon": 121.0, "chance_1h": 0.6}       # 舊版的紀錄也要能讀
        self.assertTrue(self.rain.save([old, {**self.out[0], "asked_at": (t - timedelta(hours=1)).isoformat(timespec="minutes")}], path))
        client = mock.Mock(rain_at=lambda _: {"站": (121.0, 24.0, 0.5, 2.0)})
        self.assertIn("2 筆可以對答案，其中 2 筆", self.run_main("--check", "--log", path, client=client)[0])

    def test_example_in_manual(self):
        with open(os.path.join(ROOT, "assistant", "SKILL.md"), encoding="utf-8") as f:
            example = json.loads(re.search(r"```json\n(.+?)```", f.read(), re.S)[1])
        self.check(example[0], True)


class BadNetwork(unittest.TestCase):
    """免授權碼的下載：雲端助理的代理伺服器會少送結束記號，或傳到一半就斷。"""
    LIST = ("<ListBucketResult><Contents><Key>history/Observation/202612230850compref_mosaic.xml</Key></Contents>"
            "<Contents><Key>history/Observation/202612230840compref_mosaic.xml</Key></Contents></ListBucketResult>").encode()

    def setUp(self):
        test = self
        self.asked, self.reply = [], None

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.do_GET()

            def do_GET(self):
                test.asked.append(self.path)
                test.want, test.link = self.headers["Range"], self.headers["Connection"]
                status, body, how, *more = test.reply(self.path, len(test.asked))
                self.send_response(status)
                for k, v in (more[0] if more else {}).items():
                    self.send_header(k, v)
                self.send_header("Connection", "close")
                if how == "no-end":                              # 分段傳送，但沒有最後的結束記號
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(body), body))
                else:                                            # how：宣稱的長度比實際多幾個字
                    self.send_header("Content-Length", str(len(body) + how))
                    self.end_headers()
                    self.wfile.write(body)
                self.close_connection = True
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        for p in (mock.patch.object(public, "BUCKET", f"http://127.0.0.1:{self.server.server_port}/"), mock.patch.object(public.time, "sleep")):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.client = public.Public(tempfile.mkdtemp())

    def times(self):
        return [t.strftime("%H:%M") for t in self.client.list_times(0.5, T0)]

    def test_complete_list_without_end_mark(self):
        self.reply = lambda path, n: (200, self.LIST, "no-end")
        self.assertEqual(self.times(), ["08:40", "08:50"])
        self.assertEqual(len(self.asked), 1)

    def test_cut_list_is_fetched_again(self):
        self.reply = lambda path, n: (200, self.LIST[:150] if n == 1 else self.LIST, "no-end")
        self.assertEqual(self.times(), ["08:40", "08:50"])
        self.assertEqual(len(self.asked), 2)

    def test_no_list_then_try_each_time(self):
        self.reply = lambda path, n: ((200, self.LIST[:150], "no-end") if "list-type" in path
                                      else (206, b"x" * 16, 0) if "0850" in path or "0840" in path else (404, b"", 0))
        self.assertEqual(self.times(), ["08:40", "08:50"])

    def test_cut_piece_is_never_used(self):
        self.reply = lambda path, n: (206, b"12345", 5)
        with self.assertRaisesRegex(cwa.CwaError, "不完整"):
            self.client.fetch("a.xml", 0, 9)
        self.assertEqual(len(self.asked), 5)                             # 收到一點之後，連續四次沒進展

    def cutter(self, files, most, tag='"a"'):
        """像氣象署的伺服器，但每次最多只傳 most 個字就斷線。"""
        def reply(path, n):
            body = files(n) if callable(files) else files
            if not self.want:
                return 200, body[:most], len(body) - len(body[:most]), {"ETag": tag}
            a, b = (int(v) for v in self.want[6:].split("-"))
            part = body[a:b + 1]
            return (206, part[:most], len(part) - len(part[:most]), {"Content-Range": f"bytes {a}-{a + len(part) - 1}/{len(body)}"}) if part else (416, b"", 0)
        self.reply = reply

    def test_cut_piece_continues(self):
        body = bytes(range(256)) * 20
        self.cutter(body, 700)
        self.assertEqual(self.client.fetch("a.xml", 100, 4999), body[100:5000])                 # 4900 個字，每次 700
        self.assertEqual(len(self.asked), 7)

    def test_cut_file_continues(self):
        body = b'{"a":"' + b"0123456789" * 50 + b'"}'
        self.cutter(body, 100)
        self.assertEqual(self.client.fetch("a.json"), body)
        self.assertEqual(len(self.asked), 6)

    def test_tail_always_lost(self):
        """Muse 實際遇到的：每次回應的最後幾千個字都不見，但很短的回應是好的。"""
        body = b'{"a":"' + bytes(48 + k * k % 10 for k in range(300_000)) + b'"}'

        def reply(path, n):
            a, b = (int(v) for v in self.want[6:].split("-")) if self.want else (0, len(body))
            part = body[a:b + 1]
            lose = 8695 if len(part) > 4096 else 0
            return (206 if self.want else 200, part[:max(0, len(part) - lose)], min(lose, len(part)),
                    {"ETag": '"a"', "Content-Range": f"bytes {a}-{a + len(part) - 1}/{len(body)}"})
        self.reply = reply
        self.assertEqual(self.client.fetch("a.xml", 1000, 200_999), body[1000:201_000])
        self.assertEqual(len(self.asked), 1)                             # 多要的那段剛好拿來漏
        self.assertEqual(self.client.fetch("a.json"), body)

    def test_does_not_ask_to_close(self):
        self.reply = lambda path, n: (200, b"{}", 0)
        self.client.fetch("a.json")
        self.assertEqual(self.link, "keep-alive")

    def test_never_joins_two_places(self):
        self.reply = lambda path, n: (206, b"abcde", 5, {"Content-Range": "bytes 0-9/99"})     # 不管要哪一段都給開頭
        with self.assertRaisesRegex(cwa.CwaError, "a.xml 收到 5／10 位元組"):
            self.client.fetch("a.xml", 0, 9)
        self.assertEqual(len(self.asked), 5)                             # 收到一點之後，連續四次沒進展

    def test_never_joins_without_etag(self):
        self.cutter(b'{"a":"' + b"0" * 300 + b'"}', 100, tag="")
        with self.assertRaisesRegex(cwa.CwaError, "不完整"):
            self.client.fetch("a.json")
        self.assertEqual(len(self.asked), 4)

    def test_range_ignored(self):
        self.reply = lambda path, n: (200, b"0123456789", 0)
        self.assertEqual(self.client.fetch("a.xml", 2, 5), b"2345")

    def test_past_rain_uses_the_same_care(self):
        full = b'{"code":200,"data":[]}'
        self.reply = lambda path, n: (200, full[:9] if n == 1 else full, "no-end")
        with mock.patch.object(public, "CODIS", public.BUCKET):
            self.assertEqual(self.client.codis("station", stn_ID="1")["data"], [])
        self.assertEqual(len(self.asked), 2)

    def test_blocked(self):
        self.reply = lambda path, n: (403, b"", 0)
        with self.assertRaisesRegex(cwa.CwaError, "HTTP 403.*不准連到"):
            self.times()


class PastRain(unittest.TestCase):
    """過去的雨量：缺資料不能當成沒下雨，時間不能差一小時。"""
    NOW = datetime(2026, 12, 23, 14, 25, tzinfo=cwa.TZ)
    DAY = datetime(2026, 12, 10).date()

    def client(self, near=None, far=None, codis=True, files=None):
        """near、far：24 個整點小時的 CODiS 數值。files：{時刻: 近站前一小時雨量}。"""
        table = {"N": near, "F": far, "OLD": [9] * 24}
        item = lambda sid, lat, end="": {"stationID": sid, "stationName": sid + "站", "longitude": 121.0, "latitude": lat, "stationStartDate": "2010-01-01", "stationEndDate": end}

        def ask(path, **form):
            if not codis:
                raise cwa.CwaError("連不上")
            if path == "station_list":
                return {"data": [{"stationAttribute": "cwb", "item": [item("N", 24.01), item("OLD", 24.0, "2015-01-01"), item("AWAY", 24.5)]},
                                 {"stationAttribute": "auto", "item": [item("F", 24.05)]}]}
            self.assertEqual(form["stn_type"], "auto_F" if form["stn_ID"] == "F" else "cwb")
            v, out = table[form["stn_ID"]], []
            t, end = (datetime.fromisoformat(form[k]) for k in ("start", "end"))
            while v and t < end:
                out += [{"DataTime": (t + timedelta(hours=k + 1) if k < 23 else t + timedelta(hours=23, minutes=59)).isoformat(),
                         "Precipitation": {"Accumulation": mm}} for k, mm in enumerate(v)]
                t += timedelta(days=1)
            return {"data": [{"dts": out}] if out else []}

        def rows(t):
            if files is None or t not in files:
                raise cwa.CwaError("HTTP 404")
            return {"N": ("N站", 121.0, 24.01, 0.0, files[t])}
        return mock.Mock(codis=mock.Mock(side_effect=ask), rain_rows=mock.Mock(side_effect=rows))

    def look(self, client, at=None, first=None, last=None):
        first = first or self.DAY
        t = at and datetime(first.year, first.month, first.day, *at, tzinfo=cwa.TZ)
        d = past.look(client, [{"name": "甲", "lat": 24.0, "lon": 121.0, "at": t}], first, last or first, self.NOW)[0]
        json.dumps(d)
        past.text(d)
        return d

    def test_day(self):
        v = [0.0] * 24
        v[11], v[12], v[14], v[20], v[23] = 1.0, 2.5, 3.0, -9.8, 0.5       # 11～12 時、12～13 時、14～15 時、雨跡、23～24 時
        d = self.look(self.client(v, [0.0] * 24))
        s = d["stations"][0]
        self.assertEqual([x["id"] for x in d["stations"]], ["N", "F"])      # 停用的、太遠的都不用
        self.assertEqual({k: s["days"][0][k] for k in ("am", "pm", "total", "max_1h", "missing_hours", "trace_hours")},
                         {"am": 1.0, "pm": 6.0, "total": 7.0, "max_1h": 3.0, "missing_hours": 0, "trace_hours": 1})
        self.assertEqual(s["days"][0]["max_1h_time"], {"from": "2026-12-10T14:00+08:00", "to": "2026-12-10T15:00+08:00"})
        self.assertEqual((len(s["hours"]), s["hours"][-1]["to"], s["hours"][-1]["mm"]), (24, "2026-12-11T00:00+08:00", 0.5))
        self.assertIn("有雨的時段：11:00～13:00、14:00～15:00、23:00～24:00", past.text(d))

    def test_moment(self):
        v = [0.0] * 24
        v[14] = 3.0                                                        # 14～15 時
        for at, rained in (((13, 59), "no"), ((14, 0), "yes"), ((14, 59), "yes"), ((15, 0), "no")):
            d = self.look(self.client(v), at)
            self.assertEqual((d["rained"], len(d["stations"][0]["hours"]), d["stations"][0]["days"]), (rained, 1, []), at)
        v[14] = -9.8
        self.assertEqual(self.look(self.client(v), (14, 30))["rained"], "trace")

    def test_missing_is_not_dry(self):
        gap = [0.0] * 20 + [-999.6, -9.5, None, 0.0]
        d = self.look(self.client(gap))
        self.assertEqual((d["rained"], d["stations"][0]["days"][0]["missing_hours"]), ("unknown", 3))
        self.assertIn("缺 3 小時", past.text(d))
        self.assertEqual(self.look(self.client(gap, [0.0] * 24))["rained"], "no")                  # 有另一站是完整的
        self.assertEqual(self.look(self.client([0.0] * 24, [1.0] * 24))["rained"], "maybe")        # 只有附近的站有雨
        d = self.look(self.client([-999.6] * 24))
        self.assertEqual((d["rained"], d["stations"]), ("unknown", []))
        self.assertIn("查不到", past.text(d))

    def test_range(self):
        d = self.look(self.client([0.5] * 24), first=datetime(2026, 10, 1).date(), last=datetime(2026, 12, 10).date())
        s = d["stations"][0]
        self.assertEqual((len(s["days"]), s["hours"], {x["total"] for x in s["days"]}), (71, [], {12.0}))
        self.assertEqual((s["days"][0]["date"], s["days"][-1]["date"]), ("2026-10-01", "2026-12-10"))

    def test_today_and_fallback(self):
        at = lambda d, h, m=0: datetime(2026, 12, d, tzinfo=cwa.TZ) + timedelta(hours=h, minutes=m)
        today = {at(23, h): 0.0 for h in range(1, 15)} | {at(23, 13): 2.0, at(23, 14, 10): 0.5}
        c = self.client([9.0] * 24, files=today)
        d = self.look(c, first=self.NOW.date())
        self.assertEqual((d["source"], len(d["stations"][0]["hours"]), d["stations"][0]["days"][0]["total"]), ("open_data", 14, 2.0))
        c.codis.assert_not_called()
        d = self.look(c, (14, 5), first=self.NOW.date())                   # 這個小時還沒過完，用到最新一份的前 60 分鐘
        self.assertEqual(d["stations"][0]["hours"][0]["to"], "2026-12-23T14:10+08:00")
        with self.assertRaisesRegex(cwa.CwaError, "還沒有資料"):
            self.look(c, (14, 20), first=self.NOW.date())
        files = {at(20, h): 1.0 for h in range(1, 25)}
        d = self.look(self.client(codis=False, files=files), first=at(20, 0).date())       # CODiS 連不上，最近的日子改用公開檔
        self.assertEqual((d["source"], d["stations"][0]["days"][0]["total"]), ("open_data", 24.0))
        self.assertIn("注意：連不上。這次改用公開雨量檔", past.text(d))                      # 換了來源要說原因
        d = self.look(self.client(files=files), first=at(20, 0).date())                    # CODiS 連得上，但沒有這一天
        self.assertEqual(d["source"], "open_data")
        self.assertIn("沒有附近的站", d["note"])
        self.assertIsNone(self.look(self.client([0.0] * 24))["note"])
        with self.assertRaises(cwa.CwaError):
            self.look(self.client(codis=False, files=files), first=datetime(2026, 11, 1).date())

    def test_bad_dates(self):
        d = lambda *v: datetime(2026, *v).date()
        for first, last, at, say in ((d(12, 24), d(12, 24), None, "還沒到"), (d(12, 20), d(12, 23), None, "昨天"), (d(12, 9), d(12, 8), None, "由早到晚"),
                                     (d(12, 8), d(12, 9), (9, 0), "只能查一天")):
            with self.assertRaisesRegex(cwa.CwaError, say):
                self.look(self.client([0.0] * 24), at, first, last)

    def test_example_in_manual(self):
        with open(os.path.join(ROOT, "assistant", "SKILL.md"), encoding="utf-8") as f:
            example = json.loads(re.findall(r"```json\n(.+?)```", f.read(), re.S)[1])[0]
        d = self.look(self.client([1.0] * 24))
        a, b = example["stations"][0], d["stations"][0]
        for x, y in ((example, d), (a, b), (a["days"][0], b["days"][0]), (a["hours"][0], b["hours"][0])):
            self.assertEqual(list(x), list(y))


class Data(unittest.TestCase):
    def test_parse_xml_and_json(self):
        want = [-99.0, 12.5, 3.0]
        self.assertEqual(list(cwa.parse_values(b"<a><content>-9.90E+01,1.25E+01,3.0</content></a>")), want)
        self.assertEqual(list(cwa.parse_values(b'{"contentDescription":"x","content": "-9.90E+01,1.25E+01,3.0"}')), want)

    def test_key_never_in_errors(self):
        c = cwa.Client("CWA-SECRET", tempfile.mkdtemp())
        old, cwa.BASE = cwa.BASE, "https://127.0.0.1:9"
        try:
            with self.assertRaises(cwa.CwaError) as e:
                c.list_times()
        finally:
            cwa.BASE = old
        self.assertNotIn("SECRET", str(e.exception))
        self.assertTrue(e.exception.__suppress_context__)

    def test_datum_shift(self):
        """TWD67 → WGS84 約往東 830 公尺、往南 205 公尺。"""
        lon, lat = grid.to_lonlat(0, 0)
        self.assertAlmostEqual((lon - 115.0) * 111320 * np.cos(np.radians(24)), 836, delta=20)
        self.assertAlmostEqual((lat - 18.0) * 110950, -205, delta=10)

    def test_png_position(self):
        """某一格的回波，畫在地圖上要落在同一個經緯度。"""
        from PIL import Image
        img = np.full((grid.NY, grid.NX), grid.NOECHO, np.float32)
        x, y = (int(round(float(v))) for v in grid.to_cell(121.0, 24.0))
        img[y - 1:y + 2, x - 1:x + 2] = 50
        a = np.array(Image.open(io.BytesIO(render.png(img))).convert("RGBA"))
        rows, cols = np.nonzero(a[..., 3])
        s, w, n, e = grid.bounds()
        merc = lambda v: np.log(np.tan(np.pi / 4 + np.radians(v) / 2))
        m = merc(n) - (rows.mean() + .5) / a.shape[0] * (merc(n) - merc(s))
        self.assertAlmostEqual(np.degrees(2 * np.arctan(np.exp(m)) - np.pi / 2), 24.0, delta=0.013)
        self.assertAlmostEqual(w + (cols.mean() + .5) / a.shape[1] * (e - w), 121.0, delta=0.013)


class Settings(unittest.TestCase):
    def test_round_trip_and_bad_input(self):
        path = os.path.join(tempfile.mkdtemp(), "c.json")
        c = main.Config(path)
        c.update({"places": [{"id": "a", "name": "測試點", "lat": 24, "lon": 121}], "theme": "dark", "x": 1})
        again = main.Config(path).data
        self.assertEqual(again["places"][0]["name"], "測試點")
        self.assertEqual(again["theme"], "dark")
        self.assertNotIn("x", again)
        with self.assertRaises(ValueError):
            c.update({"last": {"lat": 999, "lon": 0}})
        with open(path, "w") as f:
            f.write("{壞掉")
        self.assertEqual(main.Config(path).data["places"], [])
        self.assertTrue(os.path.exists(path + ".bad"))


if __name__ == "__main__":
    unittest.main()

"""向氣象署開放資料平臺抓雷達回波與雨量格點。

授權碼只留在這一層：不寫進記錄、不出現在錯誤訊息、不傳給網頁。
"""
import http.client
import json
import os
import re
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import numpy as np

from . import grid

TZ = timezone(timedelta(hours=8))
STEP = timedelta(minutes=10)
RADAR = "O-A0059-001"            # 雷達合成回波
QPF = "F-B0046-001"              # 未來 1 小時雨量預報
GAUGE = "O-A0002-001"            # 雨量站，每 10 分鐘
QPE = "O-B0045-001"              # 過去 1 小時雨量估計
BASE = "https://opendata.cwa.gov.tw"
KEY_PATTERN = re.compile(r"[A-Z]{2,5}-[0-9A-Fa-f-]{36}")


class CwaError(Exception):
    """訊息可以直接給使用者看。"""


def _ssl_context():
    # Python 3.13 起預設多開 VERIFY_X509_STRICT，會擋掉氣象署的憑證 (缺 Subject Key
    # Identifier)。只拿掉這個額外檢查；憑證鏈與網域名稱仍然照常驗證。
    ctx = ssl.create_default_context()
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    return ctx


def read_key(path):
    try:
        text = open(path, encoding="utf-8-sig", errors="ignore").read()
    except OSError:
        raise CwaError("找不到「授權碼.txt」。請把氣象署的授權碼存成這個檔名，放在程式資料夾裡。")
    m = KEY_PATTERN.search(text)
    if not m:
        raise CwaError("「授權碼.txt」裡沒有授權碼，內容應該像 CWA-XXXXXXXX-XXXX-…。")
    return m.group(0)


def parse_values(raw):
    """JSON 或 XML 的格點檔 → 一維 float32。兩種格式的數值都放在 content 欄位。"""
    i = raw.find(b"<content>")
    if i >= 0:
        text = raw[i + 9: raw.index(b"</content>", i)]
    else:
        m = re.search(rb'"content"\s*:\s*"', raw)
        if not m:
            raise CwaError("氣象署回傳的內容不是格點資料，可能是格式改了。")
        text = raw[m.end(): raw.index(b'"', m.end())]
    return np.array(text.split(b","), dtype="S16").astype(np.float32)


def _param(raw, name):
    m = re.search(rb'(?:<%s>|"%s"\s*:\s*")([^<"]+)' % (name, name), raw)
    return m.group(1).decode() if m else None


def _rain_mm(text):
    """雨量字串 → mm；缺測回傳 None，雨跡 (-98) 當作 0。"""
    v = float(text)
    return 0.0 if v == -98 else v if v >= 0 else None


def hourly_rain(two_before, before, after, end):
    """三個連續整點的當日累積 → (lon, lat, 前一小時雨量, 後一小時雨量)。累積值在 00 時歸零。"""
    def diff(a, b, t):
        return b[2] if (t - timedelta(hours=1)).hour == 0 else b[2] - a[2]
    rows = []
    for k in after.keys() & before.keys() & two_before.keys():
        prev = diff(two_before[k], before[k], end - timedelta(hours=1))
        late = diff(before[k], after[k], end)
        if prev >= 0 and late >= 0:
            rows.append((after[k][0], after[k][1], prev, late))
    return tuple(np.array(c) for c in zip(*rows))


class Client:
    def __init__(self, key, cache_dir):
        self._key = key
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)
        self._ctx = _ssl_context()
        self._locks = {}
        self._guard = threading.Lock()

    # ---- 連線 ----
    def _get(self, path, timeout=45, **query):
        query["Authorization"] = self._key
        url = f"{BASE}{path}?{urllib.parse.urlencode(query)}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self._ctx) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise CwaError("氣象署不接受這組授權碼，請檢查「授權碼.txt」。") from None
            raise CwaError(f"氣象署伺服器回應錯誤（HTTP {e.code}），稍後會自動再試。") from None
        except (urllib.error.URLError, http.client.HTTPException, OSError):
            # 原始例外可能帶著網址 (含授權碼)，不往外傳
            raise CwaError("連不上氣象署，請檢查網路；稍後會自動再試。") from None

    # ---- 雷達回波 ----
    def list_times(self, hours=2.0, until=None):
        """最近幾小時有哪些時刻的雷達圖 (由舊到新)。"""
        until = until or datetime.now(TZ)
        raw = self._get(f"/historyapi/v1/getMetadata/{RADAR}", format="JSON",
                        timeFrom=(until - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S"),
                        timeTo=until.strftime("%Y-%m-%dT%H:%M:%S"))
        try:
            rows = json.loads(raw)["dataset"]["resources"]["resource"]["data"]["time"]
        except (ValueError, KeyError, TypeError):
            raise CwaError("氣象署的雷達時間清單讀不到，稍後會自動再試。") from None
        if isinstance(rows, dict):
            rows = [rows]
        times = sorted({datetime.fromisoformat(r["DateTime"]) for r in rows})
        return [t for t in times if until - timedelta(hours=hours) <= t <= until]

    def frame_path(self, t):
        return os.path.join(self.cache_dir, t.strftime("radar_%Y%m%d%H%M.npz"))

    def frame(self, t):
        """某個時刻的回波 (dBZ)，形狀 (NY, NX)，第 0 列在最南邊。"""
        path = self.frame_path(t)
        with self._guard:
            lock = self._locks.setdefault(path, threading.Lock())
        with lock:
            if os.path.exists(path):
                try:
                    with np.load(path) as z:
                        return z["dbz"].astype(np.float32)
                except Exception:
                    os.remove(path)            # 上次寫到一半，重抓
            raw = self._get(f"/historyapi/v1/getData/{RADAR}/" + t.strftime("%Y/%m/%d/%H/%M/%S"))
            values = parse_values(raw)
            if values.size != grid.NX * grid.NY:
                raise CwaError(f"雷達資料大小不對（{values.size:,} 格），可能是下載不完整。")
            dbz = values.reshape(grid.NY, grid.NX)
            tmp = path + f".{threading.get_ident()}.tmp.npz"
            np.savez_compressed(tmp, dbz=dbz.astype(np.float16))
            os.replace(tmp, path)
            return dbz

    # ---- 氣象署的 1 小時雨量格點 ----
    def rain_grid(self, dataid):
        """回傳 (資料時間, 一維經緯起點與格距, 二維雨量 mm)；無效值為 NaN。"""
        raw = self._get(f"/fileapi/v1/opendataapi/{dataid}", downloadType="WEB", format="JSON")
        nx, ny = int(_param(raw, b"GridDimensionX")), int(_param(raw, b"GridDimensionY"))
        lon0 = float(_param(raw, b"StartPointLongitude")) + grid.D_LON
        lat0 = float(_param(raw, b"StartPointLatitude")) + grid.D_LAT
        res = float(_param(raw, b"GridResolution"))
        t = datetime.fromisoformat(_param(raw, b"DateTime"))
        mm = parse_values(raw).reshape(ny, nx)
        mm[mm < 0] = np.nan
        return t, (lon0, lat0, res), mm

    # ---- 雨量站 ----
    def gauges(self):
        """最新一次雨量站回報：(時間, [{name, lon, lat, m10, h1}])。"""
        raw = self._get(f"/fileapi/v1/opendataapi/{GAUGE}", downloadType="WEB", format="JSON")
        try:
            rows = json.loads(raw)["cwaopendata"]["dataset"]["Station"]
        except (ValueError, KeyError, TypeError):
            raise CwaError("氣象署的雨量站資料讀不到，稍後會自動再試。") from None
        newest = max(r["ObsTime"]["DateTime"] for r in rows)
        out = []
        for r in rows:
            if r["ObsTime"]["DateTime"] != newest:            # 斷線的站會停在舊的時間
                continue
            try:
                place = next(c for c in r["GeoInfo"]["Coordinates"] if c["CoordinateName"] == "WGS84")
                lon, lat = float(place["StationLongitude"]), float(place["StationLatitude"])
                rain = r["RainfallElement"]
                m10, h1 = (_rain_mm(rain[k]["Precipitation"]) for k in ("Past10Min", "Past1hr"))
            except (KeyError, StopIteration, TypeError, ValueError):
                continue
            if h1 is not None and grid.inside(lon, lat):
                out.append({"name": r["StationName"], "lon": lon, "lat": lat, "m10": m10, "h1": h1})
        return datetime.fromisoformat(newest), out

    def day_totals(self, t):
        """某個整點各氣象站的當日累積雨量 {站號: (lon, lat, mm)}；只留 24 小時，抓過的存起來。"""
        path = os.path.join(self.cache_dir, t.strftime("day_%Y%m%d%H.json"))
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        text = self._get("/historyapi/v1/getData/O-A0001-001/" + t.strftime("%Y/%m/%d/%H/%M/%S")).decode("utf-8", "replace")
        out = {}
        for s in re.findall(r"<Station>.*?</Station>", text, re.S):
            sid = re.search(r"<StationId>([^<]*)", s)
            at = re.search(r"WGS84</CoordinateName>.*?<StationLatitude>([^<]+)<.*?<StationLongitude>([^<]+)<", s, re.S)
            mm = re.search(r"<Now>\s*<Precipitation>([^<]+)<", s)
            mm = _rain_mm(mm[1]) if mm else None
            if sid and at and mm is not None and grid.inside(float(at[2]), float(at[1])):
                out[sid[1]] = (float(at[2]), float(at[1]), mm)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f)
        return out

    def prune(self, keep_hours=6):
        """清掉舊的暫存，避免一直長大。"""
        limit = datetime.now(TZ) - timedelta(hours=keep_hours)
        for name in os.listdir(self.cache_dir):
            m = re.match(r"radar_(\d{12})[_.]", name)
            if m and datetime.strptime(m.group(1), "%Y%m%d%H%M").replace(tzinfo=TZ) < limit:
                try:
                    os.remove(os.path.join(self.cache_dir, name))
                except OSError:
                    pass

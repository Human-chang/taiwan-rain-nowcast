"""不用授權碼的資料來源：中央氣象署放在 AWS 的公開資料 (https://registry.opendata.aws/cwa_opendata/)。

只下載需要的緯度範圍：雷達檔每個數值固定 10 個字加一個逗號，算得出每一列在檔案的哪裡。
"""
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta

import numpy as np

from . import cwa, grid

BUCKET = "https://cwaopendata.s3.ap-northeast-1.amazonaws.com/"
WIDTH = 11


class Public(cwa.Client):
    def __init__(self, cache_dir):
        super().__init__(None, cache_dir)
        self.received = 0

    def fetch(self, path, first=None, last=None):
        head = {"User-Agent": "Mozilla/5.0"}
        if first is not None:
            head["Range"] = f"bytes={first}-{last}"
        try:
            with urllib.request.urlopen(urllib.request.Request(BUCKET + path, headers=head), timeout=45, context=self._ctx) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            raise cwa.CwaError(f"氣象署公開資料讀不到（HTTP {e.code}）。") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise cwa.CwaError("連不上氣象署的公開資料（cwaopendata.s3.ap-northeast-1.amazonaws.com），請檢查網路或允許連到這個網址。") from None
        self.received += len(data)
        return data

    def _get(self, path, **_):
        return self.fetch("Observation/" + path.rsplit("/", 1)[1] + ".json")          # gauges() 用

    def list_times(self, hours=1.5, until=None):
        until = until or datetime.now(cwa.TZ)
        first = until - timedelta(hours=hours)
        found = set()
        for day in {first.date(), until.date()}:
            text = self.fetch(f"?list-type=2&prefix=history/Observation/{day:%Y%m%d}"
                              + (f"&start-after=history/Observation/{first:%Y%m%d%H%M}" if day == first.date() else "")).decode()
            found |= set(re.findall(r"/(\d{12})compref_mosaic\.xml<", text))
        return sorted(t for t in (datetime.strptime(s, "%Y%m%d%H%M").replace(tzinfo=cwa.TZ) for s in found) if first <= t <= until)

    def band(self, t, y0, y1):
        """第 y0～y1 列的回波，其他列當作沒有資料。"""
        for name in os.listdir(self.cache_dir):
            m = re.fullmatch(rf"radar_{t:%Y%m%d%H%M}_(\d+)_(\d+)\.npz", name)
            if m and int(m[1]) <= y0 and int(m[2]) >= y1:
                try:
                    with np.load(os.path.join(self.cache_dir, name)) as z:
                        return self._full(z["dbz"].astype(np.float32), int(m[1]))
                except Exception:
                    break                                     # 上次寫到一半，重抓
        path = f"history/Observation/{t:%Y%m%d%H%M}compref_mosaic.xml"
        head = self.fetch(path, 0, 4095)
        start = head.find(b"<content>") + 9
        if start < 9:
            raise cwa.CwaError("氣象署的雷達檔格式改了，讀不到。")
        raw = self.fetch(path, start + y0 * grid.NX * WIDTH, start + y1 * grid.NX * WIDTH - 2)
        values = np.array(raw.split(b","), dtype="S16").astype(np.float32)
        if values.size != (y1 - y0) * grid.NX:
            raise cwa.CwaError("氣象署的雷達檔大小不對，可能是下載不完整或格式改了。")
        part = values.reshape(y1 - y0, grid.NX)
        name = os.path.join(self.cache_dir, f"radar_{t:%Y%m%d%H%M}_{y0}_{y1}.npz")
        np.savez_compressed(f"{name}.{os.getpid()}.tmp.npz", dbz=part.astype(np.float16))
        os.replace(f"{name}.{os.getpid()}.tmp.npz", name)
        return self._full(part, y0)

    @staticmethod
    def _full(part, y0):
        out = np.full((grid.NY, grid.NX), -999, np.float32)
        out[y0: y0 + part.shape[0]] = part
        return out

    def rain_at(self, t):
        """過去某個時刻的雨量站：{站名: (lon, lat, 過去 10 分鐘 mm, 過去 1 小時 mm)}。檔名用世界時間。"""
        text = self.fetch(f"history/Observation/{t - timedelta(hours=8):%Y%m%d%H%M}.QPESUMS_GAUGE.10M.xml")
        out = {}
        for s in text.split(b"<Station>")[1:]:
            if t.strftime("%Y-%m-%dT%H:%M").encode() not in s:
                continue
            name = re.search(rb"<StationId>([^<]+)", s)
            at = re.search(rb"WGS84</CoordinateName>.*?<StationLatitude>([^<]+)<.*?<StationLongitude>([^<]+)<", s, re.S)
            mm = [re.search(rb"<" + k + rb">\s*<Precipitation>([^<]+)<", s) for k in (b"Past10Min", b"Past1hr")]
            if name and at and all(mm):
                a, b = (cwa._rain_mm(v[1].decode()) for v in mm)
                if a is not None and b is not None:
                    out[name[1].decode()] = (float(at[2]), float(at[1]), a, b)
        return out

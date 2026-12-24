"""不用授權碼的資料來源：中央氣象署放在 AWS 的公開資料 (https://registry.opendata.aws/cwa_opendata/)。

只下載需要的緯度範圍：雷達檔每個數值固定 10 個字加一個逗號，算得出每一列在檔案的哪裡。
"""
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import numpy as np

from . import cwa, grid

HOST = "cwaopendata.s3.ap-northeast-1.amazonaws.com"
BUCKET = f"https://{HOST}/"
CODIS_HOST = "codis.cwa.gov.tw"
CODIS = f"https://{CODIS_HOST}/api/"
WIDTH = 11
PIECE = 256 * 1024       # 斷過一次之後，每次只要這麼多位元組
EXTRA = 64 * 1024        # 每次多要這麼多位元組
PATIENCE = 90            # 一個檔案斷斷續續時，最多接著抓幾秒


def whole(data, path, first, last):
    """內容有沒有收完：取一段時長度要剛好；整個檔案時結尾要跟開頭成對。"""
    if first is not None:
        return len(data) == last - first + 1
    if path.endswith(".json"):
        try:
            json.loads(data)
            return True
        except ValueError:
            return False
    end = re.search(rb"</([\w:]+)>\s*$", data[-200:])
    return bool(end) and re.search(rb"<" + end[1] + rb"[\s>]", data[:500]) is not None


def read(r, most=None):
    """收到多少算多少，夠 most 個位元組就停。回傳 (內容, 斷線的原因)。

    用 read1：read 遇到斷線會把斷掉的那一小塊丟掉。有些代理伺服器不送結束記號，這時內容其實是完整的。
    """
    out, n = [], 0
    try:
        while (most is None or n < most) and (part := r.read1(65536)):
            out.append(part)
            n += len(part)
    except (http.client.HTTPException, OSError) as e:
        return b"".join(out)[:most], type(e).__name__
    return b"".join(out)[:most], ""


def _keep(kind):
    """urllib 一定會送「Connection: close」(傳完就關)。有些代理伺服器會關得太快，最後一小段來不及送出，所以改成不要求關閉。"""
    class Kept(kind):
        def request(self, method, url, body=None, headers={}, **more):
            super().request(method, url, body, {**headers, "Connection": "keep-alive"}, **more)
    return Kept


class _Http(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_keep(http.client.HTTPConnection), req)


class _Https(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_keep(http.client.HTTPSConnection), req, context=self._context)


class Public(cwa.Client):
    def __init__(self, cache_dir):
        super().__init__(None, cache_dir)
        self._open = urllib.request.build_opener(_Http, _Https(context=self._ctx)).open      # 一樣會用系統設定的代理伺服器
        self.received = 0

    def fetch(self, path, first=None, last=None):
        """抓一個公開檔案，或其中 first～last 的位元組。"""
        return self.load(BUCKET + path, "氣象署的公開資料", HOST, lambda d: whole(d, path, first, last), first=first, last=last)

    def codis(self, path, **form):
        """氣象署 CODiS 網站查詢用的介面 (https://codis.cwa.gov.tw)，不是正式公開的 API，格式可能會改。"""
        def ok(data):
            try:
                return "data" in json.loads(data)
            except (ValueError, TypeError):
                return False
        return json.loads(self.load(CODIS + path, "氣象署 CODiS ", CODIS_HOST, ok, body=urllib.parse.urlencode(form).encode() if form else None))

    def load(self, url, source, host, ok, body=None, first=None, last=None):
        """只會回傳完整的內容 (ok 說了算)。傳到一半斷線就從斷的地方接著抓，而且改成一次只要一小段。

        要一段時會多要一點再丟掉：有些代理伺服器每次都漏掉回應的最後幾千個位元組，剛好要到底就永遠收不齊。
        """
        began, reached, stuck, tries = time.monotonic(), False, 0, 0
        got, tag, piece, why = b"", None, None, ""
        size = last - first + 1 if first is not None else None
        name = "雷達圖清單" if "?list-type" in url else url.rsplit("/", 1)[1]
        while True:
            head, at = {"User-Agent": "Mozilla/5.0"}, (first or 0) + len(got)
            end = min(last, at + piece - 1) if size and piece else last
            if size:
                head["Range"] = f"bytes={at}-{end + min(EXTRA, piece or EXTRA)}"
            elif piece and tag:                                  # 檔案換新的時候，If-Range 會讓伺服器改給整個新檔
                head.update({"Range": f"bytes={at}-{at + piece - 1}", "If-Range": tag})
            before, tries = len(got), tries + 1
            try:
                with self._open(urllib.request.Request(url, data=body, headers=head), timeout=45) as r:
                    reached = True
                    if r.status == 206:
                        here = re.match(r"bytes (\d+)-", r.headers.get("Content-Range") or "")
                        new, fault = read(r, size and size - len(got))
                        if here and int(here[1]) == at or not here and not got:      # 位置不對的不能接
                            got += new
                    elif size:                                   # 不理會 Range，整個檔案都給了
                        new, fault = read(r, last + 1)
                        got = max(got, new[first:], key=len)
                    else:
                        (got, fault), tag = read(r), r.headers.get("ETag") or ""
                        if body or not tag.startswith('"'):
                            tag = None                           # 沒辦法確定下次拿到的是同一份，不能接著抓
                if ok(got):
                    self.received += len(got)
                    return got
                why = f"下載的內容不完整：{name} 收到 {len(got):,}" + (f"／{size:,}" if size else "") + " 位元組"
            except urllib.error.HTTPError as e:
                reached, why, fault = True, f"HTTP {e.code}", ""
                if e.code == 403:
                    why += f"，可能是這個環境不准連到 {host}"
                if e.code == 416:                                # 已經到檔案結尾，內容卻不對：從頭來
                    got = b""
                elif e.code < 500 and e.code != 429:
                    break
            except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
                why, fault = why if got else "", type(getattr(e, "reason", e)).__name__
            spent = time.monotonic() - began
            if size is None and not tag:
                got = b""
            if len(got) > before and spent < PATIENCE:           # 有進展就繼續
                stuck, piece = 0, min(piece * 2, PIECE) if piece else PIECE
            else:                                                # 沒進展就再要少一點
                stuck, piece = stuck + 1, max(piece // 8, 4096) if piece else PIECE
                if stuck == 4 or spent > (PATIENCE if got else 20):
                    break
                time.sleep(min(stuck, 2))
        if why and reached:
            why += f"，試了 {tries} 次、{time.monotonic() - began:.0f} 秒" + (f"，{fault}" if fault else "")
        error = cwa.CwaError(f"{source}讀不到（{why}）。" if why else f"連不上{source.strip()}（{host}），請檢查網路或允許連到這個網址。")
        error.reached = reached
        raise error

    def _get(self, path, **_):
        return self.fetch("Observation/" + path.rsplit("/", 1)[1] + ".json")          # gauges() 用

    def list_times(self, hours=1.5, until=None):
        until = until or datetime.now(cwa.TZ)
        first = until - timedelta(hours=hours)
        found = set()
        try:
            for day in {first.date(), until.date()}:
                text = self.fetch(f"?list-type=2&prefix=history/Observation/{day:%Y%m%d}"
                                  + (f"&start-after=history/Observation/{first:%Y%m%d%H%M}" if day == first.date() else "")).decode()
                found |= set(re.findall(r"/(\d{12})compref_mosaic\.xml<", text))
        except cwa.CwaError as e:
            if not e.reached:
                raise
            found = self._probe(until, hours)                    # 連得到但拿不到清單：每 10 分鐘一張，直接試
            if not found:
                raise
        return sorted(t for t in (datetime.strptime(s, "%Y%m%d%H%M").replace(tzinfo=cwa.TZ) for s in found) if first <= t <= until)

    def _probe(self, until, hours):
        last = until.replace(minute=until.minute // 10 * 10, second=0, microsecond=0)

        def there(t):
            try:
                self.fetch(f"history/Observation/{t:%Y%m%d%H%M}compref_mosaic.xml", 0, 15)
                return f"{t:%Y%m%d%H%M}"
            except cwa.CwaError:
                return None
        with ThreadPoolExecutor(5) as pool:
            return set(pool.map(there, [last - cwa.STEP * k for k in range(int(hours * 6) + 1)])) - {None}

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
        """過去某個時刻的雨量站：{站號: (lon, lat, 過去 10 分鐘 mm, 過去 1 小時 mm)}。"""
        return {k: v[1:] for k, v in self.rain_rows(t).items()}

    def rain_rows(self, t):
        """同上，但多了站名：{站號: (站名, lon, lat, 過去 10 分鐘 mm, 過去 1 小時 mm)}。檔名用世界時間。"""
        text = self.fetch(f"history/Observation/{t - timedelta(hours=8):%Y%m%d%H%M}.QPESUMS_GAUGE.10M.xml")
        out = {}
        for s in text.split(b"<Station>")[1:]:
            if t.strftime("%Y-%m-%dT%H:%M").encode() not in s:
                continue
            name, sid = (re.search(rb"<" + k + rb">([^<]+)", s) for k in (b"StationName", b"StationId"))
            at = re.search(rb"WGS84</CoordinateName>.*?<StationLatitude>([^<]+)<.*?<StationLongitude>([^<]+)<", s, re.S)
            mm = [re.search(rb"<" + k + rb">\s*<Precipitation>([^<]+)<", s) for k in (b"Past10Min", b"Past1hr")]
            if sid and at and all(mm):
                a, b = (cwa._rain_mm(v[1].decode()) for v in mm)
                if a is not None and b is not None:
                    out[sid[1].decode()] = (name[1].decode() if name else sid[1].decode(), float(at[2]), float(at[1]), a, b)
        return out

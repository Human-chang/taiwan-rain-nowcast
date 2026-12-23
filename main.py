"""下雨預測：用氣象署雷達回波推估某個位置一小時內會不會下雨。

在本機開一個只有自己連得到的小伺服器 (127.0.0.1)，再用 Edge 的應用程式視窗開啟介面。
視窗關掉後，程式會自己結束。

    python main.py                 一般使用
    python main.py --no-window     只開伺服器、不會自動結束 (開發用)
"""
import argparse
import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from core import cwa, render, service

NAME = "WingLightRain"
ROOT = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(ROOT, "web")
CONFIG = os.path.join(ROOT, NAME + ".json")
LOG = os.path.join(ROOT, NAME + ".log")
PORT = 47810                        # 固定埠號，瀏覽器才會記得「允許使用位置」
IDLE_EXIT = 12                      # 視窗關掉幾秒後結束

DEFAULTS = {"places": [], "last": None, "theme": None, "base": "osm",
            "arrows": True, "opacity": 0.7}


def log(text):
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > 300_000:
            os.replace(LOG, LOG + ".old")
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {text}\n")
    except OSError:
        pass


class Config:
    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        self.data = dict(DEFAULTS)
        try:
            with open(path, encoding="utf-8") as f:
                self.data.update(self.check(json.load(f)))
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            log(f"設定檔讀不到，改用預設值：{e}")
            try:                                 # 留著壞掉的那份，不要直接蓋掉
                os.replace(path, path + ".bad")
            except OSError:
                pass

    @staticmethod
    def check(d):
        """只收認得的欄位與合理的值。"""
        def place(p):
            lat, lon = float(p["lat"]), float(p["lon"])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError("座標超出範圍")
            return {"id": str(p.get("id", ""))[:40], "name": str(p.get("name", ""))[:40],
                    "lat": round(lat, 6), "lon": round(lon, 6)}
        out = {}
        if "places" in d:
            out["places"] = [place(p) for p in d["places"]][:50]
        if "last" in d:
            out["last"] = place(d["last"]) if d["last"] else None
        if d.get("theme") in ("light", "dark"):
            out["theme"] = d["theme"]
        if d.get("base") in ("osm", "emap", "photo"):
            out["base"] = d["base"]
        if "arrows" in d:
            out["arrows"] = bool(d["arrows"])
        if "opacity" in d:
            out["opacity"] = min(max(float(d["opacity"]), 0.2), 1.0)
        return out

    def update(self, changes):
        with self.lock:
            self.data.update(self.check(changes))
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
            return dict(self.data)


def place_name(lon, lat):
    """國土測繪中心的鄉鎮村里查詢，拿來當預設名稱；海上或查不到時回傳空字串。"""
    url = f"https://api.nlsc.gov.tw/other/TownVillagePointQuery/{lon:.5f}/{lat:.5f}/4326"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6, context=cwa._ssl_context()) as r:
            text = r.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return "".join(m.group(1) for tag in ("ctyName", "townName", "villageName")
                   if (m := re.search(f"<{tag}>([^<]*)</{tag}>", text)))


class App:
    def __init__(self, port, keep_alive):
        self.port, self.keep_alive = port, keep_alive
        self.config = Config(CONFIG)
        self.service, self.fatal = None, None
        self.viewers, self.last_seen = 0, time.monotonic() + 45    # 開視窗要一點時間
        self.lock = threading.Lock()
        self.start_service()

    def start_service(self):
        try:
            key = cwa.read_key(os.path.join(ROOT, "授權碼.txt"))
        except cwa.CwaError as e:
            self.fatal = str(e)
            return
        self.fatal = None
        cache = os.path.join(tempfile.gettempdir(), NAME)          # 不放專案裡，免得被雲端硬碟同步
        self.service = service.Service(cwa.Client(key, cache), log)
        self.service.start()

    def state(self):
        s = self.service.state() if self.service else {
            "version": 0, "busy": None, "error": self.fatal, "frames": [],
            "obs_time": None, "bounds": None, "arrows": []}
        return s

    def viewer(self, change):
        with self.lock:
            self.viewers += change
            self.last_seen = time.monotonic()

    def idle(self):
        with self.lock:
            return (not self.keep_alive and self.viewers <= 0
                    and time.monotonic() - self.last_seen > IDLE_EXIT)


def number(q, name):
    v = float(q[name][0])
    if v != v or abs(v) > 360:
        raise ValueError(name)
    return v


class Handler(BaseHTTPRequestHandler):
    app = None
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def _allowed(self):
        """只服務自己的視窗：擋掉其他網站借瀏覽器連進來。"""
        ok = {f"127.0.0.1:{self.app.port}", f"localhost:{self.app.port}"}
        origin = self.headers.get("Origin")
        return (self.headers.get("Host") in ok
                and (origin is None or origin.split("//")[-1] in ok))

    def _send(self, code, body, kind="application/json; charset=utf-8", cache="no-store"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._allowed():
            return self._send(403, {"error": "forbidden"})
        url = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(url.query)
        try:
            self._get(url.path, q)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except (KeyError, ValueError, IndexError):
            self._send(400, {"error": "參數不對"})

    def _get(self, path, q):
        app = self.app
        if path == "/api/hello":
            return self._send(200, {"app": NAME})
        if path == "/api/events":
            return self._events()
        if path == "/api/config":
            return self._send(200, app.config.data)
        if path == "/api/scale":
            return self._send(200, {"colors": render.COLORS})
        if path == "/api/point":
            f = app.service and app.service.forecast(number(q, "lon"), number(q, "lat"))
            return self._send(200, f or {"level": "wait"})
        if path == "/api/places":
            rows = []
            for p in app.config.data["places"]:
                f = app.service and app.service.forecast(p["lon"], p["lat"])
                rows.append({"id": p["id"], "p60": f and f.get("p60"), "level": f and f["level"],
                             "title": f and f["title"]})
            return self._send(200, rows)
        if path == "/api/name":
            return self._send(200, {"name": place_name(number(q, "lon"), number(q, "lat"))})
        m = re.fullmatch(r"/frame/([\w-]+)\.png", path)
        if m:
            data = app.service and app.service.image(m.group(1))
            if data:
                return self._send(200, data, "image/png", "max-age=86400")
            return self._send(404, {"error": "這張圖已經過期"})
        return self._static(path)

    def _static(self, path):
        name = "index.html" if path == "/" else urllib.parse.unquote(path).lstrip("/")
        full = os.path.normpath(os.path.join(WEB, name))
        if not full.startswith(WEB + os.sep) or not os.path.isfile(full):
            return self._send(404, {"error": "找不到"})
        kind = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if full.endswith(".js"):
            kind = "text/javascript"             # 有些電腦的登錄檔會把 .js 設成別的類型
        if kind.startswith("text/"):
            kind += "; charset=utf-8"
        with open(full, "rb") as f:
            self._send(200, f.read(), kind, "no-cache")

    def _events(self):
        """一直開著的連線：有新資料就推給視窗；視窗關掉時連線會斷，藉此知道該結束了。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        app, version = self.app, -1
        app.viewer(+1)
        try:
            while True:
                state = app.state()
                if state["version"] != version:
                    version = state["version"]
                    data = json.dumps(state, ensure_ascii=False)
                    self.wfile.write(f"data: {data}\n\n".encode())
                else:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                if app.service:
                    app.service.wait_change(version, 3)
                else:
                    time.sleep(3)
        finally:
            app.viewer(-1)

    def do_POST(self):
        if not self._allowed() or self.headers.get("X-App") != NAME:
            return self._send(403, {"error": "forbidden"})
        size = int(self.headers.get("Content-Length") or 0)
        if size > 100_000:
            return self._send(413, {"error": "內容太大"})
        body = self.rfile.read(size)
        try:
            if self.path == "/api/config":
                return self._send(200, self.app.config.update(json.loads(body)))
            if self.path == "/api/refresh":
                if self.app.service:
                    self.app.service.refresh_now()
                else:
                    self.app.start_service()         # 補上授權碼之後，按重新整理就能用
                return self._send(200, {"ok": True})
        except OSError as e:
            log(f"設定存不進去：{e}")
            return self._send(500, {"error": "設定存不進去，請確認程式資料夾可以寫入。"})
        except (ValueError, KeyError, TypeError, AttributeError):
            return self._send(400, {"error": "內容不對"})
        self._send(404, {"error": "找不到"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False                      # Windows 上設 True 會讓兩份程式搶同一個埠


def already_running(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/hello", timeout=1.5) as r:
            return json.load(r).get("app") == NAME
    except (OSError, ValueError):
        return False


def open_window(port):
    url = f"http://127.0.0.1:{port}/"
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        exe = os.path.join(base or "", "Microsoft", "Edge", "Application", "msedge.exe")
        if base and os.path.exists(exe):
            subprocess.Popen([exe, f"--app={url}", "--window-size=1320,860"])
            return
    webbrowser.open(url)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-window", action="store_true")
    ap.add_argument("--port", type=int, default=PORT)
    args = ap.parse_args()
    try:
        server = Server(("127.0.0.1", args.port), Handler)
    except OSError:
        if already_running(args.port):               # 已經開著：再開一個視窗就好
            open_window(args.port)
            return 0
        log(f"埠號 {args.port} 被別的程式占用")
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            0, f"連接埠 {args.port} 被別的程式占用，下雨預測開不起來。\n重新開機通常就會好。", "下雨預測", 0x30)
        return 1
    Handler.app = app = App(args.port, args.no_window)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if not args.no_window:
        open_window(args.port)
    try:
        while not app.idle():
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    if app.service:
        app.service.stop()
    server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())

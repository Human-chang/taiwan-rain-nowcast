"""做出 Android 安裝檔 (APK)。需要 JDK 17 與 Android SDK 36，放在 D:\\android-tools；放別的地方就設環境變數 RAIN_ANDROID_TOOLS。

    jdk\\<JDK 17 資料夾>\\bin          build-tools\\android-16\\aapt2.exe
    platform\\android-36\\android.jar   路徑不要有中文

    python -X utf8 android/build.py

簽章檔 android/sign.jks 第一次會自動產生。要留著：換了簽章，手機就不能直接更新，只能移除重裝。
"""
import glob, os, re, secrets, shutil, subprocess, sys, xml.etree.ElementTree as ET, zipfile
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SDK = os.environ.get("RAIN_ANDROID_TOOLS", "D:/android-tools").replace("\\", "/")
if not glob.glob(SDK + "/jdk/*/bin"):
    sys.exit(f"{SDK} 裡找不到 JDK，要放的東西寫在這個檔案開頭。")
JDK, BT, LIB = glob.glob(SDK + "/jdk/*/bin")[0].replace("\\", "/") + "/", SDK + "/build-tools/android-16/", SDK + "/platform/android-36/"
W = SDK + "/_build/rain"                                # 工具不一定認得中文路徑，所以在這裡編譯
MIN = 26
OUT = os.path.join(ROOT, "下雨預測.apk")

def run(*a, quiet=False):
    r = subprocess.run(a, cwd=W, capture_output=True, encoding="utf-8", errors="replace")
    if r.returncode:
        sys.exit(f"失敗：{os.path.basename(a[0])}\n{r.stdout}\n{r.stderr}")
    if r.stderr.strip() and not quiet:
        print(r.stderr.strip())
    return r.stdout

def files(d, ext):
    return [os.path.join(p, f).replace("\\", "/") for p, _, fs in os.walk(d) for f in fs if f.endswith(ext)]

def too_new():
    """找出比最低版本 (Android 8) 還新的系統功能；有用到的都要先檢查版本。"""
    api = {}
    for c in ET.parse(LIB + "data/api-versions.xml").getroot().iter("class"):
        up = [(x.get("name"), int(float(x.get("since", 1)))) for x in c if x.tag in ("extends", "implements")]
        since = int(float(c.get("since", 1)))
        api[c.get("name")] = (since, up, {x.get("name"): int(float(x.get("since", since))) for x in c if x.tag in ("method", "field")})
    def since(cls, member):
        if cls not in api:
            return None
        own, up, members = api[cls]
        found = [members[member]] if member in members else []
        for name, s in up:
            v = since(name, member)
            if v is not None:
                found.append(max(v, s))
        return max(min(found), own) if found else None
    used = {}
    text = run(JDK + "javap", "-c", "-p", "-constants", *files(W + "/classes", ".class"))
    here = ""
    for line in text.splitlines():
        if m := re.match(r"(?:\w+ )*(?:class|interface) ([\w.$]+)", line):
            here = m[1].split(".")[-1]
        if m := re.search(r"// (?:Interface)?(Method|Field) ([\w/$]+)\.\"?([\w<>$]+)\"?:(\S+)", line):
            member = m[3] + m[4] if m[1] == "Method" else m[3]
            v = since(m[2], member)
            if v and v > MIN:
                used.setdefault(f"{m[2]}.{m[3]}（Android API {v}）", set()).add(here)
    return used

def unlock(call, path, _):                              # 專案資料夾帶著唯讀屬性，會一起複製過來
    os.chmod(path, 0o700)
    call(path)

if os.path.exists(W):
    shutil.rmtree(W, onexc=unlock)
for d in ("gen", "classes", "dex"):
    os.makedirs(f"{W}/{d}")
shutil.copytree(HERE + "/res", W + "/res")
shutil.copytree(ROOT + "/web", W + "/assets/web")
for d in ("core", "app"):
    shutil.copytree(f"{HERE}/{d}", f"{W}/src/{d}")
shutil.copy(HERE + "/AndroidManifest.xml", W)
run(BT + "aapt2", "compile", "--dir", "res", "-o", "res.zip")
run(BT + "aapt2", "link", "-I", LIB + "android.jar", "--manifest", "AndroidManifest.xml", "-A", "assets", "--java", "gen", "-o", "base.apk", "res.zip")
run(JDK + "javac", "-encoding", "UTF-8", "-Xlint:all,-options,-serial", "-source", "8", "-target", "8", "-bootclasspath",
    LIB + "android.jar;" + BT + "core-lambda-stubs.jar", "-d", "classes", *files(W + "/src", ".java"), *files(W + "/gen", ".java"))
used = too_new()
run(JDK + "java", "-cp", BT + "lib/d8.jar", "com.android.tools.r8.D8", "--release", "--min-api", str(MIN), "--lib", LIB + "android.jar",
    "--output", "dex", *files(W + "/classes", ".class"))
# 重新寫一份，不要直接附加：附加後的檔頭跟 aapt2 寫的對不起來，手機可能拒裝
with zipfile.ZipFile(W + "/base.apk") as old, zipfile.ZipFile(W + "/full.apk", "w", zipfile.ZIP_DEFLATED) as z:
    for n in old.namelist():
        z.writestr(zipfile.ZipInfo(n, (2026, 1, 1, 0, 0, 0)), old.read(n),
                   zipfile.ZIP_STORED if n == "resources.arsc" else zipfile.ZIP_DEFLATED)
    for f in files(W + "/dex", ".dex"):
        z.write(f, os.path.basename(f))
run(BT + "zipalign", "-f", "-p", "4", "full.apk", "aligned.apk")

jks, secret = HERE + "/sign.jks", HERE + "/sign.txt"
if not os.path.exists(jks):
    with open(secret, "w") as f:
        f.write(secrets.token_urlsafe(18))
    word = open(secret).read().strip()
    run(JDK + "keytool", "-genkeypair", "-keystore", W + "/sign.jks", "-alias", "rain", "-keyalg", "RSA", "-keysize", "2048", "-validity", "18250",
        "-dname", "CN=WingLightRain", "-storepass", word, "-keypass", word, quiet=True)
    shutil.copy(W + "/sign.jks", jks)
shutil.copy(jks, W + "/sign.jks")
shutil.copy(secret, W + "/sign.txt")
run(JDK + "java", "-jar", BT + "lib/apksigner.jar", "sign", "--ks", "sign.jks", "--ks-pass", "file:sign.txt", "--out", "app.apk", "aligned.apk", quiet=True)
run(BT + "zipalign", "-c", "-p", "4", "app.apk")
print(run(JDK + "java", "-jar", BT + "lib/apksigner.jar", "verify", "--verbose", "--min-sdk-version", str(MIN), "app.apk", quiet=True).strip().splitlines()[0])
os.remove(W + "/sign.txt")

# 授權碼絕對不能包進去
try:
    key = open(ROOT + "/授權碼.txt", encoding="utf-8-sig").read().strip().encode()
except OSError:
    key = None
with zipfile.ZipFile(W + "/app.apk") as z:
    for n in z.namelist():
        b = z.read(n)
        if key and key in b or re.search(rb"CWA-[0-9A-Fa-f]{8}-", b):
            sys.exit(f"停止：{n} 裡面有授權碼")
    print(len(z.namelist()), "個檔案，沒有授權碼")
shutil.copy(W + "/app.apk", OUT)
print(OUT, f"{os.path.getsize(OUT) / 1024:.0f} KB")
print("比 Android 8 新的系統功能（都要先檢查版本）：", *(f"\n  {k}：{', '.join(sorted(v))}" for k, v in sorted(used.items())) if used else "無")

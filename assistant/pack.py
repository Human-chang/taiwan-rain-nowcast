"""把助理需要的檔案包成一個 zip，解壓縮就能用：python -X utf8 assistant/pack.py"""
import os
import re
import sys
import zipfile
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "下雨預測-助理用.zip")
FILES = {"SKILL.md": "assistant/SKILL.md", "rain.py": "assistant/rain.py",
         **{f"core/{n}.py": f"core/{n}.py" for n in ("__init__", "cwa", "grid", "ground", "nowcast", "past", "point", "public")}}
with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    for name, path in FILES.items():
        with open(os.path.join(ROOT, path), "rb") as f:
            data = f.read()
        if re.search(rb"CWA-[0-9A-Fa-f]{8}-", data):
            sys.exit(f"停止：{path} 裡面有授權碼")
        z.writestr("taiwan-rain-nowcast/" + name, data)
print(OUT, f"{os.path.getsize(OUT) / 1024:.0f} KB，{len(FILES)} 個檔案，沒有授權碼")

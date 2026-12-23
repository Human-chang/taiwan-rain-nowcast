<div align="center">

<img src="web/icon.svg" alt="下雨預測" width="112" />

# taiwan-rain-nowcast — 下雨預測

**點地圖選一個地方，看它現在有沒有雨、幾點開始、幾點停**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-0078D6.svg)](#下載與使用)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](#下載與使用)

</div>

![畫面（淺色）](docs/screenshot-light.png)

<details>
<summary>深色主題的畫面</summary>

![畫面（深色）](docs/screenshot-dark.png)

</details>

<sub>畫面中的雨帶、雨量站和預測都是程式產生的假資料（`tools/make_screenshots.py`），不是真實天氣。底圖 © OpenStreetMap 貢獻者。</sub>

> [!IMPORTANT]
> 這是個人自用和學習用的推估程式，不是氣象預報服務。**氣象預報與警特報請以[中央氣象署](https://www.cwa.gov.tw/)為準。**
> 依[氣象法](https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=K0100003)第 18 條，對外發布氣象預報要先取得許可。請自己看就好，不要拿推估結果架站或公開發布。

## 為什麼做這個

看雷達回波動畫，用眼睛估雲往哪走、多久會到，很直覺，但要對準自己的位置不容易，而且雷達上有顏色不代表地面真的在下雨。

這個程式做同一件事：算出雨雲的移動，往回推哪一塊雲會移到你選的位置，再用附近雨量站的實況修正。

## 功能

| 功能 | 說明 |
| :--- | :--- |
| 現在、開始、停止 | 一小時內說到 5 分鐘，一到三小時說到半小時；每 10 分鐘用新資料重算 |
| 下雨機率 | 一小時內雨量站會不會量到 0.5 mm 以上，以及之後每半小時的機率 |
| 雷達動畫 | 過去一小時的實測，加上未來 90 分鐘的推估，標出雲的移動方向和時速 |
| 記住位置 | 點地圖、偵測目前位置、儲存常用地點 |
| 底圖 | 開放街圖、臺灣通用電子地圖、正射影像 |
| 給 AI 助理用 | 一行指令加一份說明檔，不用授權碼，見下方 |
| Android 版 | 手機自己下載、自己計算，快下雨時通知。只有原始碼，要自己編譯 |

需要連網：向氣象署下載資料，向開放街圖或國土測繪中心下載底圖。點地圖時會把座標送到國土測繪中心查鄉鎮村里名稱。

## 準不準

用 2026/12/14～12/23 的 7 場雨、52 個時間點、約 6.9 萬站次，跟雨量站比對：

| 說的內容 | 實際結果 |
| :--- | :--- |
| 一小時內會下（機率 30% 以上） | 約一半真的下 |
| 幾點開始（真的有下的） | 66% 差 10 分鐘內，86% 差 20 分鐘內 |
| 幾點停（說一小時內會停的） | 31% 差 10 分鐘內，49% 差 20 分鐘內 |
| 一到三小時，每半小時的機率 | 說 19% 實際 31%，說 39% 實際 43%，說 64% 實際 67% |

- 係數也是用這 7 場雨算的，遇到新的雨可能差一點。
- **只驗過冬天的雨。** 午後雷陣雨、梅雨、颱風都還沒驗。
- 強雨正在靠近、但你那裡還沒下時，一到三小時的機率明顯偏低。
- 做法是把現有的雨雲往前推，算不出突然長出來的雷陣雨，也算不出雨區增強或消散。

想自己檢驗，用 `tools/verify_timing.py`（不用授權碼）。氣象署只保留約 10 天的資料，要在下雨後 10 天內執行。

## 下載與使用

1. 安裝 [Python](https://www.python.org/downloads/) 3.11 以上，再執行 `python -m pip install numpy`。
2. 按本頁上方的 **Code → Download ZIP**，解壓縮到任意位置。
3. 到[氣象資料開放平臺](https://opendata.cwa.gov.tw/)免費註冊，取得自己的授權碼，存成程式資料夾裡的 `授權碼.txt`。
4. 點兩下 `啟動下雨預測.bat`。

授權碼只用來向氣象署要資料，不會出現在網頁或記錄檔裡。`授權碼.txt` 和設定檔已經列在 `.gitignore`，不會被提交。詳細說明見[使用說明.txt](使用說明.txt)。

## 給 AI 助理用

把 [`assistant/SKILL.md`](assistant/SKILL.md) 交給會執行 Python 的助理，它就知道怎麼查、怎麼解讀、什麼時候該提醒。不用授權碼，資料來自氣象署在 AWS 的[公開資料](https://registry.opendata.aws/cwa_opendata/)。

```bash
python assistant/rain.py 24.75,121.75,A工地              # 一個地點
python assistant/rain.py 24.75,121.75,A工地@14:30        # 另外問 14:30 前後半小時
python assistant/rain.py --json 24.75,121.75             # 給程式讀的固定格式
python assistant/rain.py --past 2026-12-17 24.75,121.75  # 過去某一天的雨量
python assistant/rain.py --check                         # 拿以前的預測跟雨量站對答案
python assistant/rain.py --log 檔案 24.75,121.75         # 紀錄存到別的地方，--check 也要加
```

`--json` 的欄位是固定的，可以拿去接其他助理或程式，[說明在這裡](assistant/SKILL.md#json-格式--json第-1-版)。

### 查過去有沒有下雨

```bash
python assistant/rain.py --past 2026-12-17 24.75,121.75,A工地@14:30        # 那天 14:30 有沒有下雨
python assistant/rain.py --past 2026-12-01~2026-12-17 24.75,121.75,A工地   # 一段日期，每天一列
```

列出 15 公里內最近三個雨量站實際量到的上午、下午、全天和最大一小時雨量，可以用來整理工地雨量。原則上附近的站哪一年設，就能查到哪一年。

- 昨天以前的資料來自氣象署 [CODiS](https://codis.cwa.gov.tw/StationData) 網站查詢用的介面，不是正式公開的 API，格式改變時可能會查不到。
- 雨量站不等於工地，幾公里內就可能差一倍。缺的時數會標出來，不會當成 0。
- 正式文件請到 CODiS 下載該站的 CSV 當附件，並註明出處。

缺 numpy 時程式會印出安裝指令，只裝在專案資料夾裡；系統不准安裝套件（`externally-managed-environment`）的雲端環境也能用。

`python -X utf8 assistant/pack.py` 會把需要的檔案包成一個 zip，解壓縮就能單獨使用。

## 給開發者

| 資料夾 | 內容 |
| :--- | :--- |
| `core/` | 計算：下載、估移動、往前推、雨量站修正、開始與停止時間 |
| `web/` | 畫面，電腦版和手機版共用 |
| `android/` | Android 版（Java，不用 Gradle），計算和 `core/` 相同 |
| `tools/` | 用歷史資料檢驗準確度、產生截圖 |

```bash
python -X utf8 -m unittest discover tests        # 單元測試，只用假資料，不連網
python -X utf8 android/build.py                  # 編譯 Android 版，需要 JDK 17 和 Android SDK 36
```

Android 工具的位置用環境變數 `RAIN_ANDROID_TOOLS` 指定，資料夾怎麼放寫在 `android/build.py` 開頭。改了 `core/` 的計算，`android/core/` 也要跟著改，再用 `android/dev/compare.py` 確認兩邊結果一致。

## 資料來源

- 過去的雨量：中央氣象署 [CODiS 氣候觀測資料查詢服務](https://codis.cwa.gov.tw/StationData)。
- 雷達回波、雨量站、雨量估計：交通部中央氣象署，依[政府資料開放授權條款](https://data.gov.tw/license)使用。本專案與中央氣象署無關，推估結果也未經其審核。
- 底圖：© [OpenStreetMap](https://www.openstreetmap.org/copyright) 貢獻者；內政部國土測繪中心。
- 地圖元件：[Leaflet](https://leafletjs.com/)（BSD-2-Clause，授權全文在 `web/vendor/LEAFLET-LICENSE.txt`）。

---

## English

**taiwan-rain-nowcast** estimates whether it is raining at a chosen spot in Taiwan, and when rain will start and stop, up to three hours ahead. It tracks radar echoes from Taiwan's Central Weather Administration (CWA) open data, extrapolates them along their motion, and corrects the result with nearby rain gauges.

- Desktop version: a local Python server with a map page (needs Python 3.11+, numpy and your own free CWA API key)
- `assistant/`: a keyless one-line command plus a `SKILL.md`, for AI assistants that can run Python
- `android/`: source code of the Android version; no prebuilt package is provided
- Verified against rain gauges on seven winter rain events only; summer thunderstorms, Mei-yu and typhoons are untested

This is a personal, educational tool, not a forecast service. Refer to the [CWA](https://www.cwa.gov.tw/eng/) for official forecasts and warnings. Under Taiwan's Meteorological Act, publishing weather forecasts to the public requires a permit.

## License

[MIT](LICENSE) © 2026 [Human-chang](https://github.com/Human-chang)。氣象資料、底圖和 Leaflet 依各自的授權。

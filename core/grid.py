"""雷達格點的座標換算。

氣象署 O-A0059-001 的格點是 TWD67 經緯度，左下角 (115.0, 18.0)，每格 0.0125 度，
先由西向東、再由南往北。網路地圖是 WGS84 (跟 TWD97 視為相同)，兩者在台灣差約
東西 830 公尺、南北 205 公尺，超過半格，所以一定要換算。

這裡用固定平移量，在台灣範圍內誤差只有數公尺，遠小於一格 (約 1.3 公里)。
"""
import numpy as np

NX, NY = 921, 881
RES = 0.0125
LON0_67, LAT0_67 = 115.0, 18.0

# TWD67 → WGS84 的平移量 (度)
D_LON, D_LAT = 0.00822, -0.00185

# 第 0 格中心的 WGS84 經緯度
LON0, LAT0 = LON0_67 + D_LON, LAT0_67 + D_LAT

KM_PER_DEG_LAT = 110.95          # 台灣緯度附近的平均值
NODATA = -999.0                  # 雷達觀測範圍外
NOECHO = -99.0                   # 有觀測，沒有回波


def km_per_cell_x(lat):
    return 111.32 * np.cos(np.radians(lat)) * RES


KM_PER_CELL_Y = KM_PER_DEG_LAT * RES


def to_cell(lon, lat):
    """WGS84 經緯度 → (欄 x, 列 y)，可以有小數。"""
    return (lon - LON0) / RES, (lat - LAT0) / RES


def to_lonlat(x, y):
    return LON0 + x * RES, LAT0 + y * RES


def inside(lon, lat, margin=2):
    x, y = to_cell(lon, lat)
    return margin <= x <= NX - 1 - margin and margin <= y <= NY - 1 - margin


def bounds():
    """整張圖的外緣 (南, 西, 北, 東)，WGS84。"""
    h = RES / 2
    return (LAT0 - h, LON0 - h, LAT0 + (NY - 1) * RES + h, LON0 + (NX - 1) * RES + h)

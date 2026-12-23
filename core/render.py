"""回波格點 → 可以直接疊在網路地圖上的 PNG (麥卡托投影、氣象署配色)。"""
import struct
import zlib

import numpy as np

from . import grid

# 氣象署「雷達合成回波圖」的色階，索引就是 dBZ (0～65)
COLORS = """
00FFFF 00ECFF 00DAFF 00C8FF 00B6FF 00A3FF 0091FF 007FFF 006DFF 005BFF 0048FF 0036FF 0024FF 0012FF 0000FF
00FF00 00F400 00E900 00DE00 00D300 00C800 00BE00 00B400 00AA00 00A000 009600 33AB00 66C000 99D500 CCEA00
FFFF00 FFF400 FFE900 FFDE00 FFD300 FFC800 FFB800 FFA800 FF9800 FF8800 FF7800 FF6000 FF4800 FF3000 FF1800
FF0000 F40000 E90000 DE0000 D30000 C80000 BE0000 B40000 AA0000 A00000 960000 AB0033 C00066 D50099 EA00CC
FF00FF EA00FF D500FF C000FF AB00FF 9600FF
""".split()

EMPTY, UNSEEN = 66, 67           # 沒有回波、雷達看不到

_PLTE = bytes.fromhex("".join(COLORS) + "000000" + "7A756C")
_TRNS = bytes([255] * 66 + [0, 70])


def _merc(lat):
    return np.log(np.tan(np.pi / 4 + np.radians(lat) / 2))


def _rows():
    """輸出圖每一列 (由北往南，麥卡托等距) 對應到格點的哪一列。"""
    south, _, north, _ = grid.bounds()
    height = int(round(grid.NY * 1.09))
    m = np.linspace(_merc(north), _merc(south), height * 2 + 1)[1::2]
    lat = np.degrees(2 * np.arctan(np.exp(m)) - np.pi / 2)
    return np.clip(np.rint((lat - grid.LAT0) / grid.RES), 0, grid.NY - 1).astype(np.int64)


ROWS = _rows()


def _chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))


def png(dbz, unseen=None):
    idx = np.full(dbz.shape, EMPTY, np.uint8)
    on = dbz >= 1
    idx[on] = np.clip(dbz[on], 0, 65).astype(np.uint8)
    if unseen is not None:
        idx[unseen & ~on] = UNSEEN
    img = idx[ROWS]
    h, w = img.shape
    body = np.zeros((h, w + 1), np.uint8)       # 每列前面一個 0：不做濾波
    body[:, 1:] = img
    return (b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 3, 0, 0, 0))
            + _chunk(b"PLTE", _PLTE) + _chunk(b"tRNS", _TRNS)
            + _chunk(b"IDAT", zlib.compress(body.tobytes(), 6)) + _chunk(b"IEND", b""))

"""用最近幾張雷達圖推估雲塊移動，再沿著移動方向往前推。

做法 (雷達外延法，跟人眼看動畫猜的方式相同)：
1. 把圖切成約 80 公里的方塊，每塊在下一張圖附近找最像的位置，得到這一塊的位移。
   同時用三組相隔 20 分鐘的圖相加，抵銷單張的雜訊。
2. 剔除跟鄰居差太多的位移，再平滑成一張連續的移動場。
3. 要知道某個位置 N 分鐘後的狀況，就沿著移動場倒退 N 分鐘，看那裡現在有什麼。

只會「搬動」現有的回波，不會預測對流新生、增強或消散，這是外延法的極限。
只用 numpy，打包後比較小。
"""
import numpy as np

from . import grid

BLOCK = 64                 # 方塊邊長 (格)，約 80 公里
HALF = BLOCK // 2
SEARCH = 32                # 最大搜尋位移 (格／20 分鐘)，約 120 公里／小時
SPACING = 24               # 方塊中心間距 (格)
LAG = 2                    # 相隔幾張圖比對 (2 張 = 20 分鐘)
MIN_ECHO = 60              # 方塊裡至少要有幾格回波才估位移
RAIN_DBZ = 20.0            # 視為「下雨」的門檻


def clean(dbz):
    """整理成比對用的圖：沒回波是 0，並拿掉孤立的雜點。"""
    a = np.where(dbz > 0, dbz, 0).astype(np.float32)
    on = np.pad((a >= 10).astype(np.int8), 1)
    neighbours = sum(np.roll(np.roll(on, i, 0), j, 1)
                     for i in (-1, 0, 1) for j in (-1, 0, 1))[1:-1, 1:-1]
    a[(a >= 10) & (neighbours <= 3)] = 0
    return a


def _box_sum(a, n):
    """每個 n×n 視窗的總和 (最後兩軸)。"""
    c = np.cumsum(np.cumsum(np.pad(a, [(0, 0)] * (a.ndim - 2) + [(1, 0), (1, 0)]),
                            axis=-2, dtype=np.float64), axis=-1)
    return c[..., n:, n:] - c[..., :-n, n:] - c[..., n:, :-n] + c[..., :-n, :-n]


def _correlate(frames, ys, xs):
    """每個方塊對各種位移的相關係數，形狀 (方塊數, 2*SEARCH+1, 2*SEARCH+1)。"""
    size = BLOCK + 2 * SEARCH
    pad = HALF + SEARCH
    num = ea = eb = 0
    pairs = [(k, k + LAG) for k in range(len(frames) - LAG)]
    for i, j in pairs:
        # 一定要用倍精度：numpy 2 對 float32 會用單精度算 FFT，回波很少的地方誤差會放大成假的高相關
        fa, fb = (np.pad(frames[k].astype(np.float64), pad) for k in (i, j))
        a = np.stack([fa[y + SEARCH: y + SEARCH + BLOCK, x + SEARCH: x + SEARCH + BLOCK]
                      for y, x in zip(ys, xs)])
        b = np.stack([fb[y: y + size, x: x + size] for y, x in zip(ys, xs)])
        a = a - a.mean(axis=(1, 2), keepdims=True)
        fft_a = np.fft.rfft2(a, s=(size, size))
        fft_b = np.fft.rfft2(b)
        c = np.fft.irfft2(np.conj(fft_a) * fft_b, s=(size, size))
        num = num + c[:, :2 * SEARCH + 1, :2 * SEARCH + 1]
        ea = ea + (a ** 2).sum(axis=(1, 2))
        s1, s2 = _box_sum(b, BLOCK), _box_sum(b ** 2, BLOCK)
        eb = eb + np.maximum(s2 - s1 ** 2 / BLOCK ** 2, 0)
    return num / np.sqrt(np.maximum(ea[:, None, None] * eb, 1e-6))


def _subpixel(c, iy, ix):
    """用峰值左右兩點的拋物線估小數位移。"""
    def off(m, p, q):
        d = m - 2 * p + q
        return 0.0 if abs(d) < 1e-9 else float(np.clip(0.5 * (m - q) / d, -0.5, 0.5))
    n = c.shape[0]
    dy = off(c[iy - 1, ix], c[iy, ix], c[iy + 1, ix]) if 0 < iy < n - 1 else 0.0
    dx = off(c[iy, ix - 1], c[iy, ix], c[iy, ix + 1]) if 0 < ix < n - 1 else 0.0
    return iy + dy - SEARCH, ix + dx - SEARCH


class Motion:
    """移動場：u 向東、v 向北，單位是「格／10 分鐘」。"""

    def __init__(self, ys, xs, u, v, quality):
        self.ys, self.xs, self.u, self.v, self.quality = ys, xs, u, v, quality

    def at(self, x, y):
        fy = np.clip((np.asarray(y, np.float32) - self.ys[0]) / SPACING, 0, len(self.ys) - 1.001)
        fx = np.clip((np.asarray(x, np.float32) - self.xs[0]) / SPACING, 0, len(self.xs) - 1.001)
        iy, ix = fy.astype(np.int32), fx.astype(np.int32)
        wy, wx = fy - iy, fx - ix

        def pick(f):
            return ((f[iy, ix] * (1 - wx) + f[iy, ix + 1] * wx) * (1 - wy)
                    + (f[iy + 1, ix] * (1 - wx) + f[iy + 1, ix + 1] * wx) * wy)
        return pick(self.u), pick(self.v)

    def quality_at(self, x, y):
        iy = int(np.clip(round((y - self.ys[0]) / SPACING), 0, len(self.ys) - 1))
        ix = int(np.clip(round((x - self.xs[0]) / SPACING), 0, len(self.xs) - 1))
        return float(self.quality[iy, ix])

    def back(self, x, y, minutes, step=10.0):
        """從 (x, y) 沿移動場倒退 minutes 分鐘後的位置。"""
        x, y = np.asarray(x, np.float32), np.asarray(y, np.float32)
        left = float(minutes)
        while left > 1e-6:
            h = min(step, left) / 10.0
            u, v = self.at(x, y)
            u, v = self.at(x - u * h / 2, y - v * h / 2)       # 中點法
            x, y = x - u * h, y - v * h
            left -= h * 10.0
        return x, y


def _gauss(field, sigma):
    r = int(np.ceil(sigma * 3))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    for axis in (0, 1):
        field = np.apply_along_axis(lambda m: np.convolve(np.pad(m, r), k, "valid"), axis, field)
    return field


def estimate_motion(frames, sigma=1.5):
    """frames：由舊到新、相隔 10 分鐘的回波圖 (至少 3 張，建議 5 張)。"""
    imgs = [clean(f) for f in frames]
    cy = np.arange(HALF // 2, grid.NY, SPACING)
    cx = np.arange(HALF // 2, grid.NX, SPACING)
    echo = _box_sum(np.pad((imgs[-1] >= 10).astype(np.float32), HALF)[None], BLOCK)[0]
    count = echo[np.ix_(cy, cx)]
    gy, gx = np.nonzero(count >= MIN_ECHO)
    shape = (len(cy), len(cx))
    zero = np.zeros(shape, np.float32)
    if len(gy) == 0:
        return Motion(cy, cx, zero, zero.copy(), zero.copy())

    u, v, w = np.zeros(shape), np.zeros(shape), np.zeros(shape)
    for s in range(0, len(gy), 128):                             # 分批，省記憶體
        by, bx = gy[s:s + 128], gx[s:s + 128]
        corr = _correlate(imgs, cy[by], cx[bx])
        for k, c in enumerate(corr):
            iy, ix = np.unravel_index(int(np.argmax(c)), c.shape)
            peak = float(c[iy, ix])
            if peak < 0.35 or iy in (0, 2 * SEARCH) or ix in (0, 2 * SEARCH):
                continue
            dy, dx = _subpixel(c, iy, ix)
            i, j = by[k], bx[k]
            u[i, j], v[i, j] = dx / LAG, dy / LAG
            w[i, j] = (peak - 0.3) * np.sqrt(count[i, j]) / BLOCK

    # 跟鄰近方塊的中位數差太多的不要；附近沒幾塊可比時，跟整張圖的中位數比 (放寬一點)
    keep = w > 0
    all_u, all_v = np.median(u[keep]) if keep.any() else 0, np.median(v[keep]) if keep.any() else 0
    for i, j in zip(*np.nonzero(w)):
        sl = (slice(max(i - 2, 0), i + 3), slice(max(j - 2, 0), j + 3))
        near = w[sl] > 0
        if near.sum() >= 4:
            mu, mv = np.median(u[sl][near]), np.median(v[sl][near])
            if np.hypot(u[i, j] - mu, v[i, j] - mv) > 1.5 + 0.35 * np.hypot(mu, mv):
                keep[i, j] = False
        elif np.hypot(u[i, j] - all_u, v[i, j] - all_v) > 3 + 0.6 * np.hypot(all_u, all_v):
            keep[i, j] = False
    w = np.where(keep, w, 0)
    if w.sum() == 0:
        return Motion(cy, cx, zero, zero.copy(), zero.copy())

    # 平滑；離回波很遠的地方退回整張圖的平均移動
    mean_u, mean_v = (w * u).sum() / w.sum(), (w * v).sum() / w.sum()
    prior = 0.02
    total = _gauss(w, sigma)
    su = (_gauss(w * u, sigma) + prior * mean_u) / (total + prior)
    sv = (_gauss(w * v, sigma) + prior * mean_v) / (total + prior)
    return Motion(cy, cx, su.astype(np.float32), sv.astype(np.float32),
                  (total / (total + prior)).astype(np.float32))


def sample(field, x, y, fill=0.0):
    """雙線性取樣，圖外回傳 fill。"""
    x, y = np.asarray(x, np.float32), np.asarray(y, np.float32)
    ok = (x >= 0) & (x <= grid.NX - 1) & (y >= 0) & (y <= grid.NY - 1)
    ix = np.clip(x.astype(np.int32), 0, grid.NX - 2)
    iy = np.clip(y.astype(np.int32), 0, grid.NY - 2)
    wx, wy = np.clip(x - ix, 0, 1), np.clip(y - iy, 0, 1)
    top = field[iy + 1, ix] * (1 - wx) + field[iy + 1, ix + 1] * wx
    low = field[iy, ix] * (1 - wx) + field[iy, ix + 1] * wx
    return np.where(ok, low * (1 - wy) + top * wy, fill)


def advect(image, motion, minutes_list):
    """整張圖往前推，依序回傳每個時間的預測圖。minutes_list 要由小到大。"""
    y, x = np.mgrid[0:grid.NY, 0:grid.NX].astype(np.float32)
    done, out = 0.0, []
    for m in minutes_list:
        x, y = motion.back(x, y, m - done)
        done = m
        out.append(sample(image, x, y).astype(np.float32))
    return out

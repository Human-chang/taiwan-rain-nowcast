package io.github.humanchang.rain.core;

/** 移動場：u 向東、v 向北，單位是「格／10 分鐘」。 */
public final class Motion {
    static final int SPACING = 24;
    final int[] ys, xs;
    final double[] u, v, quality;           // [列 * xs.length + 欄]

    Motion(int[] ys, int[] xs, double[] u, double[] v, double[] quality) {
        this.ys = ys;
        this.xs = xs;
        this.u = u;
        this.v = v;
        this.quality = quality;
    }

    /** 結果放在 out[0] (u)、out[1] (v)。 */
    void at(double x, double y, double[] out) {
        double fy = Grid.clip((y - ys[0]) / SPACING, 0, ys.length - 1.001);
        double fx = Grid.clip((x - xs[0]) / SPACING, 0, xs.length - 1.001);
        int iy = (int) fy, ix = (int) fx, k = iy * xs.length + ix, n = xs.length;
        double wy = fy - iy, wx = fx - ix;
        double a = (1 - wx) * (1 - wy), b = wx * (1 - wy), c = (1 - wx) * wy, d = wx * wy;
        out[0] = u[k] * a + u[k + 1] * b + u[k + n] * c + u[k + n + 1] * d;
        out[1] = v[k] * a + v[k + 1] * b + v[k + n] * c + v[k + n + 1] * d;
    }

    double qualityAt(double x, double y) {
        int iy = Grid.clip(Grid.round((y - ys[0]) / SPACING), 0, ys.length - 1);
        int ix = Grid.clip(Grid.round((x - xs[0]) / SPACING), 0, xs.length - 1);
        return quality[iy * xs.length + ix];
    }

    /** p = {x, y}：沿移動場倒退 minutes 分鐘，直接改寫 p。t 是暫存用的兩格陣列。 */
    void back(double[] p, double minutes, double[] t) {
        for (double left = minutes; left > 1e-6; left -= 10) {
            double h = Math.min(10, left) / 10;
            at(p[0], p[1], t);
            at(p[0] - t[0] * h / 2, p[1] - t[1] * h / 2, t);        // 中點法
            p[0] -= t[0] * h;
            p[1] -= t[1] * h;
        }
    }
}

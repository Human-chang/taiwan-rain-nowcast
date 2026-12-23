package io.github.humanchang.rain.core;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

/** 用最近幾張雷達圖推估雲塊移動，再往前推。方法與參數跟電腦版 core/nowcast.py 相同，改一邊要改另一邊。 */
public final class Nowcast {
    private Nowcast() {}

    static final int BLOCK = 64, HALF = 32, SEARCH = 32, SPACING = Motion.SPACING, LAG = 2, MIN_ECHO = 60;
    static final int SPAN = 2 * SEARCH + 1, NX = Grid.NX;
    public static final float RAIN = 20f;

    /** 沒回波是 0，並拿掉孤立的雜點。 */
    public static Frame clean(Frame f) {
        int ny = f.ny;
        float[] a = new float[f.v.length];
        boolean[] on = new boolean[a.length];
        for (int i = 0; i < a.length; i++) {
            a[i] = f.v[i] > 0 ? f.v[i] : 0;
            on[i] = a[i] >= 10;
        }
        for (int y = 0; y < ny; y++) for (int x = 0; x < NX; x++) {
            if (!on[y * NX + x]) continue;
            int n = 0;
            for (int j = Math.max(y - 1, 0); j <= Math.min(y + 1, ny - 1); j++)
                for (int i = Math.max(x - 1, 0); i <= Math.min(x + 1, NX - 1); i++) if (on[j * NX + i]) n++;
            if (n <= 3) a[y * NX + x] = 0;
        }
        return new Frame(f.time, f.y0, ny, a);
    }

    /** 累加表：table[(y)*(NX+1)+x] = 前 y 列、前 x 欄的總和 (y 從這張圖的第一列算)。 */
    interface Cell { double at(int i); }

    static double[] table(int ny, Cell c) {
        double[] t = new double[(ny + 1) * (NX + 1)];
        for (int y = 0; y < ny; y++) {
            double row = 0;
            for (int x = 0; x < NX; x++) {
                row += c.at(y * NX + x);
                t[(y + 1) * (NX + 1) + x + 1] = t[y * (NX + 1) + x + 1] + row;
            }
        }
        return t;
    }

    /** 範圍 [x0,x1)×[y0,y1) 的總和，超出圖外的部分當作 0。 */
    static double sum(double[] t, int ny, int x0, int y0, int x1, int y1) {
        x0 = Grid.clip(x0, 0, NX); x1 = Grid.clip(x1, 0, NX);
        y0 = Grid.clip(y0, 0, ny); y1 = Grid.clip(y1, 0, ny);
        int w = NX + 1;
        return t[y1 * w + x1] - t[y0 * w + x1] - t[y1 * w + x0] + t[y0 * w + x0];
    }

    private static final class Block { int gy, gx; double u, v, w; }

    /** frames：由舊到新、相隔 10 分鐘、範圍相同的回波圖 (至少 3 張)。 */
    public static Motion estimate(List<Frame> frames) {
        final int n = frames.size(), y0 = frames.get(0).y0, ny = frames.get(0).ny;
        final Frame[] img = new Frame[n];
        final double[][] s1 = new double[n][], s2 = new double[n][];
        for (int k = 0; k < n; k++) {
            final float[] a = (img[k] = clean(frames.get(k))).v;
            if (k < LAG) continue;
            s1[k] = table(ny, i -> a[i]);
            s2[k] = table(ny, i -> (double) a[i] * a[i]);
        }
        final int[] ys = lattice(y0, y0 + ny), xs = lattice(0, NX);
        final int gw = xs.length, gn = ys.length * gw;
        final float[] last = img[n - 1].v;
        double[] echo = table(ny, i -> last[i] >= 10 ? 1 : 0);
        final double[] count = new double[gn];
        List<Block> blocks = new ArrayList<>();
        for (int i = 0; i < ys.length; i++) for (int j = 0; j < gw; j++) {
            int y = ys[i] - y0, x = xs[j];
            count[i * gw + j] = sum(echo, ny, x - HALF, y - HALF, x + HALF, y + HALF);
            if (count[i * gw + j] < MIN_ECHO) continue;
            Block b = new Block();
            b.gy = i;
            b.gx = j;
            blocks.add(b);
        }
        double[] u = new double[gn], v = new double[gn], w = new double[gn];
        final int threads = Math.max(1, Math.min(4, Runtime.getRuntime().availableProcessors()));
        parallel(threads, t -> {
            Matcher m = new Matcher();
            for (int k = t; k < blocks.size(); k += threads) {
                Block b = blocks.get(k);
                m.match(b, img, s1, s2, xs[b.gx], ys[b.gy] - y0, count[b.gy * gw + b.gx]);
            }
        });
        for (Block b : blocks) {
            int k = b.gy * gw + b.gx;
            u[k] = b.u; v[k] = b.v; w[k] = b.w;
        }

        boolean[] keep = new boolean[gn];
        for (int k = 0; k < gn; k++) keep[k] = w[k] > 0;
        double allU = median(u, keep), allV = median(v, keep);
        for (int i = 0; i < ys.length; i++) for (int j = 0; j < gw; j++) {
            int k = i * gw + j;
            if (w[k] <= 0) continue;
            double[] nu = new double[25], nv = new double[25];
            int c = 0;
            for (int a = Math.max(i - 2, 0); a < Math.min(i + 3, ys.length); a++)
                for (int b = Math.max(j - 2, 0); b < Math.min(j + 3, gw); b++) {
                    int q = a * gw + b;
                    if (w[q] > 0) { nu[c] = u[q]; nv[c++] = v[q]; }
                }
            if (c >= 4) {
                double mu = median(nu, c), mv = median(nv, c);
                if (Math.hypot(u[k] - mu, v[k] - mv) > 1.5 + 0.35 * Math.hypot(mu, mv)) keep[k] = false;
            } else if (Math.hypot(u[k] - allU, v[k] - allV) > 3 + 0.6 * Math.hypot(allU, allV)) keep[k] = false;
        }
        double total = 0, mu = 0, mv = 0;
        double[] wu = new double[gn], wv = new double[gn];
        for (int k = 0; k < gn; k++) {
            if (!keep[k]) w[k] = 0;
            wu[k] = w[k] * u[k]; wv[k] = w[k] * v[k];
            total += w[k]; mu += wu[k]; mv += wv[k];
        }
        if (total == 0) return new Motion(ys, xs, new double[gn], new double[gn], new double[gn]);
        mu /= total;
        mv /= total;
        final double prior = 0.02;
        double[] sw = gauss(w, ys.length, gw), su = gauss(wu, ys.length, gw), sv = gauss(wv, ys.length, gw);
        for (int k = 0; k < gn; k++) {
            su[k] = (su[k] + prior * mu) / (sw[k] + prior);
            sv[k] = (sv[k] + prior * mv) / (sw[k] + prior);
            sw[k] = sw[k] / (sw[k] + prior);
        }
        return new Motion(ys, xs, su, sv, sw);
    }

    /** 方塊中心：整張圖固定的格子裡，落在 [from, to) 的那些。 */
    private static int[] lattice(int from, int to) {
        int[] a = new int[64];
        int n = 0;
        for (int c = HALF / 2; c < to; c += SPACING) if (c >= from) a[n++] = c;
        if (n < 2) throw new IllegalArgumentException("範圍太窄");
        return Arrays.copyOf(a, n);
    }

    /** 一個方塊在兩張圖之間的位移。每個執行緒一份暫存。 */
    private static final class Matcher {
        final int N = Fft.N;
        final Fft fft = new Fft();
        final double[] re = new double[N * N], im = new double[N * N], pr = new double[N * N], pi = new double[N * N];
        final double[] energy = new double[SPAN * SPAN], c = new double[SPAN * SPAN];

        void match(Block out, Frame[] img, double[][] s1, double[][] s2, int cx, int cy, double count) {
            int ny = img[0].ny;
            Arrays.fill(pr, 0);
            Arrays.fill(pi, 0);
            Arrays.fill(energy, 0);
            double ea = 0;
            for (int j = LAG; j < img.length; j++) {
                float[] a = img[j - LAG].v, b = img[j].v;
                // 兩張實數圖放進一個複數 FFT：實部是前一張的方塊 (減平均)，虛部是後一張的搜尋範圍
                double mean = 0;
                Arrays.fill(re, 0);
                for (int y = 0; y < BLOCK; y++) for (int x = 0; x < BLOCK; x++)
                    mean += re[y * N + x] = pixel(a, ny, cx - HALF + x, cy - HALF + y);
                mean /= BLOCK * BLOCK;
                for (int y = 0; y < BLOCK; y++) for (int x = 0; x < BLOCK; x++) {
                    double d = re[y * N + x] -= mean;
                    ea += d * d;
                }
                for (int y = 0; y < N; y++) for (int x = 0; x < N; x++)
                    im[y * N + x] = pixel(b, ny, cx - BLOCK + x, cy - BLOCK + y);
                fft.run(re, im, false);
                for (int y = 0; y < N; y++) for (int x = 0; x < N; x++) {
                    int k = y * N + x, q = ((N - y) & (N - 1)) * N + ((N - x) & (N - 1));
                    double ar = re[k] + re[q], ai = im[k] - im[q], br = im[k] + im[q], bi = re[q] - re[k];
                    pr[k] += (ar * br + ai * bi) / 4;
                    pi[k] += (ar * bi - ai * br) / 4;
                }
                for (int dy = 0; dy < SPAN; dy++) for (int dx = 0; dx < SPAN; dx++) {
                    int x0 = cx - BLOCK + dx, yy = cy - BLOCK + dy;
                    double p = sum(s1[j], ny, x0, yy, x0 + BLOCK, yy + BLOCK);
                    double q = sum(s2[j], ny, x0, yy, x0 + BLOCK, yy + BLOCK);
                    energy[dy * SPAN + dx] += Math.max(q - p * p / (BLOCK * BLOCK), 0);
                }
            }
            fft.run(pr, pi, true);
            int best = 0;
            for (int dy = 0; dy < SPAN; dy++) for (int dx = 0; dx < SPAN; dx++) {
                int k = dy * SPAN + dx;
                c[k] = pr[dy * N + dx] / (N * N) / Math.sqrt(Math.max(ea * energy[k], 1e-6));
                if (c[k] > c[best]) best = k;
            }
            int iy = best / SPAN, ix = best % SPAN;
            double peak = c[best];
            if (peak < 0.35 || iy == 0 || iy == 2 * SEARCH || ix == 0 || ix == 2 * SEARCH) return;
            out.v = (iy + vertex(c[best - SPAN], peak, c[best + SPAN]) - SEARCH) / LAG;
            out.u = (ix + vertex(c[best - 1], peak, c[best + 1]) - SEARCH) / LAG;
            out.w = (peak - 0.3) * Math.sqrt(count) / BLOCK;
        }

        private static double pixel(float[] a, int ny, int x, int y) {
            return x < 0 || y < 0 || x >= NX || y >= ny ? 0 : a[y * NX + x];
        }

        /** 用峰值左右兩點的拋物線估小數位移。 */
        private static double vertex(double m, double p, double q) {
            double d = m - 2 * p + q;
            return Math.abs(d) < 1e-9 ? 0 : Grid.clip(0.5 * (m - q) / d, -0.5, 0.5);
        }
    }

    private static double median(double[] a, boolean[] use) {
        double[] b = new double[a.length];
        int n = 0;
        for (int i = 0; i < a.length; i++) if (use[i]) b[n++] = a[i];
        return n == 0 ? 0 : median(b, n);
    }

    private static double median(double[] a, int n) {
        double[] b = Arrays.copyOf(a, n);
        Arrays.sort(b);
        return n % 2 == 1 ? b[n / 2] : (b[n / 2 - 1] + b[n / 2]) / 2;
    }

    private static double[] gauss(double[] f, int h, int w) {
        final double sigma = 1.5;
        final int r = 5;
        double[] k = new double[2 * r + 1], t = new double[f.length], out = new double[f.length];
        for (int i = -r; i <= r; i++) k[i + r] = Math.exp(-0.5 * (i / sigma) * (i / sigma));
        for (int y = 0; y < h; y++) for (int x = 0; x < w; x++)
            for (int i = Math.max(-r, -y); i <= Math.min(r, h - 1 - y); i++) t[y * w + x] += f[(y + i) * w + x] * k[i + r];
        for (int y = 0; y < h; y++) for (int x = 0; x < w; x++)
            for (int i = Math.max(-r, -x); i <= Math.min(r, w - 1 - x); i++) out[y * w + x] += t[y * w + x + i] * k[i + r];
        return out;
    }

    /** 每隔 10 分鐘的預測圖，共 count 張。來源在下載範圍外的格子標成 NODATA，不能當作沒有雨。 */
    public static List<Frame> advect(Frame image, Motion motion, int count) {
        final int ny = image.ny, y0 = image.y0;
        final float[][] out = new float[count][ny * NX];
        final int threads = Math.max(1, Math.min(4, Runtime.getRuntime().availableProcessors()));
        parallel(threads, t -> {
            double[] p = new double[2], tmp = new double[2];
            for (int y = t; y < ny; y += threads) for (int x = 0; x < NX; x++) {
                p[0] = x;
                p[1] = y + y0;
                for (int k = 0; k < count; k++) {
                    motion.back(p, 10, tmp);
                    out[k][y * NX + x] = sample(image, p[0], p[1]);
                }
            }
        });
        List<Frame> list = new ArrayList<>();
        for (int k = 0; k < count; k++) list.add(new Frame(image.time + 600L * (k + 1), y0, ny, out[k]));
        return list;
    }

    private static float sample(Frame f, double x, double y) {
        if (x < 0 || x > NX - 1 || y < 0 || y > Grid.NY - 1) return 0;
        y -= f.y0;
        if (y < 0 || y > f.ny - 1) return Grid.NODATA;
        int ix = Math.min((int) x, NX - 2), iy = Math.min((int) y, f.ny - 2), k = iy * NX + ix;
        double wx = x - ix, wy = y - iy;
        return (float) ((f.v[k] * (1 - wx) + f.v[k + 1] * wx) * (1 - wy)
                + (f.v[k + NX] * (1 - wx) + f.v[k + NX + 1] * wx) * wy);
    }

    interface Part { void run(int index); }

    static void parallel(int threads, Part part) {
        ExecutorService pool = Executors.newFixedThreadPool(threads);
        try {
            List<Future<?>> jobs = new ArrayList<>();
            for (int t = 0; t < threads; t++) {
                final int k = t;
                jobs.add(pool.submit(() -> part.run(k)));
            }
            for (Future<?> j : jobs) j.get();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("中斷");
        } catch (ExecutionException e) {
            throw new IllegalStateException(e.getCause());
        } finally {
            pool.shutdownNow();
        }
    }
}

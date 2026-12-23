package io.github.humanchang.rain.core;

/** 128×128 的二維 FFT。 */
final class Fft {
    static final int N = 128;
    private static final double[] COS = new double[N / 2], SIN = new double[N / 2];
    private static final int[] REV = new int[N];
    static {
        for (int i = 0; i < N / 2; i++) {
            COS[i] = Math.cos(2 * Math.PI * i / N);
            SIN[i] = Math.sin(2 * Math.PI * i / N);
        }
        for (int i = 0; i < N; i++) REV[i] = Integer.reverse(i) >>> 25;
    }

    private final double[] cr = new double[N], ci = new double[N];

    /** inverse 時不除以點數，由呼叫的人處理。 */
    void run(double[] re, double[] im, boolean inverse) {
        for (int y = 0; y < N; y++) line(re, im, y * N, inverse);
        for (int x = 0; x < N; x++) {
            for (int y = 0; y < N; y++) { cr[y] = re[y * N + x]; ci[y] = im[y * N + x]; }
            line(cr, ci, 0, inverse);
            for (int y = 0; y < N; y++) { re[y * N + x] = cr[y]; im[y * N + x] = ci[y]; }
        }
    }

    private static void line(double[] re, double[] im, int o, boolean inverse) {
        for (int i = 0; i < N; i++) {
            int j = REV[i];
            if (j > i) {
                double t = re[o + i]; re[o + i] = re[o + j]; re[o + j] = t;
                t = im[o + i]; im[o + i] = im[o + j]; im[o + j] = t;
            }
        }
        for (int half = 1; half < N; half <<= 1) {
            int step = N / (2 * half);
            for (int k = 0; k < half; k++) {
                double wr = COS[k * step], wi = inverse ? SIN[k * step] : -SIN[k * step];
                for (int a = o + k; a < o + N; a += 2 * half) {
                    int b = a + half;
                    double tr = re[b] * wr - im[b] * wi, ti = re[b] * wi + im[b] * wr;
                    re[b] = re[a] - tr; im[b] = im[a] - ti;
                    re[a] += tr; im[a] += ti;
                }
            }
        }
    }
}

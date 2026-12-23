package io.github.humanchang.rain.core;

/** 一張回波圖的累加表，可以很快查任意位置附近的統計。 */
public final class Echo {
    static final double[] LEAD = {0, 10, 20, 30, 40, 50, 60, 90, 120, 180, 240},
            RADIUS = {1, 2, 4, 6, 8, 11, 11, 13, 16, 22, 28};
    final Frame image;
    private final double[] rain, rate, seen;

    public Echo(Frame cleaned, Frame raw) {
        image = cleaned;
        final float[] c = cleaned.v, r = raw.v;
        rain = Nowcast.table(cleaned.ny, i -> c[i] >= Nowcast.RAIN ? 1 : 0);
        rate = Nowcast.table(cleaned.ny, i -> c[i] >= Nowcast.RAIN ? Ground.rainRate(c[i]) : 0);
        seen = Nowcast.table(cleaned.ny, i -> r[i] > -500 ? 1 : 0);
    }

    static int radius(double lead) {
        int k = 1;
        while (k < LEAD.length - 1 && lead > LEAD[k]) k++;
        double t = Grid.clip((lead - LEAD[k - 1]) / (LEAD[k] - LEAD[k - 1]), 0, 1);
        return Grid.round(RADIUS[k - 1] + t * (RADIUS[k] - RADIUS[k - 1]));
    }

    private double sum(double[] t, double x, double y, int r) {
        int ix = Grid.round(x), iy = Grid.round(y) - image.y0;
        return Nowcast.sum(t, image.ny, ix - r, iy - r, ix + r + 1, iy + r + 1);
    }

    private static double area(int r) { return (2 * r + 1) * (2 * r + 1); }
    double count(double x, double y, int r) { return sum(rain, x, y, r); }
    double probability(double x, double y, double lead) { int r = radius(lead); return sum(rain, x, y, r) / area(r); }
    double coverage(double x, double y, double lead) { int r = radius(lead); return sum(seen, x, y, r) / area(r); }

    double meanRate(double x, double y, double lead) {
        int r = radius(lead);
        double n = sum(rain, x, y, r);
        return n > 0.5 ? sum(rate, x, y, r) / Math.max(n, 1) : 0;
    }
}

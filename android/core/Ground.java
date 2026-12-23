package io.github.humanchang.rain.core;

import java.util.List;

/** 用雨量站實況把「上空有雨雲」換成「地面會下雨」。係數與說明見電腦版 core/ground.py。 */
public final class Ground {
    static final double WET_MM = 0.5, KM = Grid.KM_Y;
    static final double[] FULL = {1.175, 0.929, 1.315, 0.727};
    static final double[] RADAR_ONLY = {0.012, 1.022};

    public static final class Station {
        public final String name;
        public final double lon, lat, h1;
        public final Double m10;                    // 沒有資料時是 null
        public Station(String name, double lon, double lat, Double m10, double h1) {
            this.name = name; this.lon = lon; this.lat = lat; this.m10 = m10; this.h1 = h1;
        }
    }

    public final long time;
    final Station[] stations;
    final double[] x, y, usual;
    final boolean[] wet, cloudy;

    /** hour：雨量站統計的那一小時內，整理過 (Nowcast.clean) 的回波圖。範圍外的站不用。 */
    public Ground(List<Station> all, List<Frame> hour, long time) {
        this.time = time;
        Frame f0 = hour.get(0);
        List<Station> in = new java.util.ArrayList<>();
        for (Station s : all) {
            int yi = Grid.round(Grid.y(s.lat));
            if (f0.covers(Math.max(yi - 1, 0), Math.min(yi + 2, Grid.NY))) in.add(s);
        }
        int n = in.size();
        stations = in.toArray(new Station[0]);
        x = new double[n]; y = new double[n]; usual = new double[n];
        wet = new boolean[n]; cloudy = new boolean[n];
        for (int k = 0; k < n; k++) {
            x[k] = Grid.x(stations[k].lon);
            y[k] = Grid.y(stations[k].lat);
            wet[k] = stations[k].h1 >= WET_MM;
            int xi = Grid.clip(Grid.round(x[k]), 1, Grid.NX - 2), yi = Grid.clip(Grid.round(y[k]), 1, Grid.NY - 2);
            double above = 0;
            for (Frame f : hour) {                  // 雨會被風吹偏，看站上空 3×3 格的最大值
                float top = 0;
                for (int a = -1; a <= 1; a++) for (int b = -1; b <= 1; b++)
                    top = Math.max(top, f.v[(yi + a - f.y0) * Grid.NX + xi + b]);
                if (top >= 15) above += rainRate(top);
            }
            above /= hour.size();
            cloudy[k] = above > 0.1;
            usual[k] = cloudy[k] ? logistic(-1.0 + 1.6 * Math.log(Math.max(above, 0.02))) : 0;
        }
    }

    static double rainRate(double dbz) { return Math.pow(Math.pow(10, dbz / 10) / 200, 1 / 1.6); }
    static double logistic(double z) { return 1 / (1 + Math.exp(-Grid.clip(z, -30, 30))); }

    static double radarOnly(double mm) {
        return logistic(RADAR_ONLY[0] + RADAR_ONLY[1] * Math.log(Math.max(mm, 0.02)));
    }

    /** 上游位置附近的雨量站實況：{落地比例, 上游雨量站, 可信程度}。 */
    double[] features(double ux, double uy) {
        double wet30 = 0, usual30 = 0, wet12 = 0, support = 0;
        for (int k = 0; k < x.length; k++) {
            double d2 = sq((ux - x[k]) * KM) + sq((uy - y[k]) * KM);
            double w30 = Math.exp(-0.5 * d2 / 900), w12 = Math.exp(-0.5 * d2 / 144);
            support += w12;
            usual30 += w30 * usual[k];
            if (wet[k]) { wet30 += w30; wet12 += w12; }
        }
        return new double[] {Math.log((wet30 + 1.2) / (usual30 + 1.2)), Math.log(wet12 / (support + 0.5) + 0.02), support / (support + 1)};
    }

    /** mm：雷達推估一小時雨量；(ux, uy)：約半小時後會移過來的上游位置。 */
    double probability(double mm, double ux, double uy) {
        double a = Math.log(Math.max(mm, 0.02));
        double[] f = features(ux, uy);
        return logistic(f[2] * (FULL[0] + FULL[1] * a + FULL[2] * f[0] + FULL[3] * f[1])
                + (1 - f[2]) * (RADAR_ONLY[0] + RADAR_ONLY[1] * a));
    }

    private static double sq(double v) { return v * v; }
    double km(int k, double px, double py) { return Math.hypot((x[k] - px) * KM, (y[k] - py) * KM); }

    int nearest(double px, double py) {
        int best = -1;
        for (int k = 0; k < x.length; k++) if (best < 0 || km(k, px, py) < km(best, px, py)) best = k;
        return best;
    }
}

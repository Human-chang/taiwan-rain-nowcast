package io.github.humanchang.rain.core;

import java.util.ArrayList;
import java.util.List;

/** 現在有沒有雨、幾點開始、幾點停。係數、做法與文字跟電腦版 core/point.py 的 outlook() 相同，改一邊要改另一邊。 */
final class Outlook {
    static final int HORIZON = 180, STEP = Forecast.STEP, HOUR = 60 / STEP;
    static final double LIKELY = 0.3;
    static final double[] START = {-1.676, 0.522, 0.197, -0.569, 0.236, -1.358, 0.007, -0.397, -0.283};
    static final double[] START_RADAR = {-1.891, 0.873, -0.919, -0.126};
    static final double[] SLOT = {0.818, 0.572, 0.123, -0.253, 0.580, -0.391, -0.031, -0.216, -0.193};
    static final double[] SLOT_RADAR = {0.192, 1.090, -0.555, -0.207};

    static final class Slot { long time, end; double p; }

    String level, title, detail, now, start, stop;
    final List<Slot> slots = new ArrayList<>();
    private final List<Forecast.Row> rows;
    private final int i0;
    private int last;                               // 雷達看得到上游的最後一列

    Outlook(List<Forecast.Row> rows, int i0, double x, double y, Ground land, double p60, boolean raining, boolean close) {
        this.rows = rows;
        this.i0 = i0;
        last = i0;
        while (last + 1 < rows.size() && last < i0 + HORIZON / STEP && rows.get(last + 1).seen >= 0.5) last++;
        double[][] f = new double[Math.max(last - i0 - 1, 0)][];
        double at = land == null ? 0 : land.features(x, y)[1];
        for (int n = 0; n < f.length; n++) f[n] = features(i0 + 1 + n, at, land);

        // 開始：一小時內每 10 分鐘「開始下」的機率 → 開始時間的中位數
        int begin = -1;
        if (p60 >= 0.2 && f.length > 0) {
            double dry = 1;
            List<Double> done = new ArrayList<>();
            done.add(0.0);
            for (int k = 0; k < Math.min(f.length, 11); k += 2) {
                dry *= 1 - chance(START, START_RADAR, f[k]);
                done.add(1 - dry);
            }
            double half = done.get(done.size() - 1) / 2;
            int k = 1;
            while (done.get(k) < half) k++;
            double minutes = 10 * (k - 1 + (half - done.get(k - 1)) / Math.max(done.get(k) - done.get(k - 1), 1e-9));
            begin = Math.min(i0 + (int) (minutes / STEP + 0.5), last);
        }

        // 一小時後：每半小時的機率，對齊整點和半點
        int s = i0 + HOUR;
        while (s > i0 && rows.get(Math.min(s, rows.size() - 1)).time % 1800 != 0) s--;
        for (; s > i0 && s + 6 <= last; s += 6) {
            double[] mean = f[s + 3 - i0 - 1].clone();
            for (int n = 0; n < 4; n++) mean[n] = (f[s - i0][n] + f[s + 2 - i0][n] + f[s + 4 - i0][n]) / 3;
            Slot v = new Slot();
            v.time = rows.get(s).time;
            v.end = rows.get(s + 6).time;
            v.p = chance(SLOT, SLOT_RADAR, mean);
            slots.add(v);
        }
        words(begin, p60, raining, close);
    }

    private double[] features(int c, double at, Ground land) {
        double mm = 0;
        for (int d = -1; d <= 1; d++) mm += rows.get(c + d).p * rows.get(c + d).rate;
        Forecast.Row r = rows.get(c);
        double[] g = land == null ? new double[3] : land.features(r.x, r.y);
        return new double[] {Math.log(Math.max(mm / 3, 0.02)), g[0], g[1], at, Math.log(r.lead / 30.0), g[2]};
    }

    private static double chance(double[] full, double[] radar, double[] f) {
        double a = f[0], here = f[3], t = f[4], trust = f[5];
        double z = full[0] + full[1] * a + full[2] * f[1] + full[3] * f[2] + full[4] * here + full[5] * t + full[6] * a * t + full[7] * here * t
                + full[8] * f[2] * here;
        return Ground.logistic(trust * z + (1 - trust) * (radar[0] + radar[1] * a + radar[2] * t + radar[3] * a * t));
    }

    /** 第 i 列以後，上空的雨雲從哪一列開始散掉；看得到的範圍內都不散就回傳 -1。 */
    private int gone(int i) {
        if (rows.get(last).p >= 0.5) return -1;
        int k = last;
        while (k > i && rows.get(k - 1).p < 0.5) k--;
        return k;
    }

    private String when(int k) {
        long t = rows.get(k).time;
        if (k <= i0 + HOUR) return "約 " + Clock.hm(t);
        t -= t % 1800;
        return "約 " + Clock.hm(t) + "～" + Clock.hm(t + 1800);
    }

    private void say(String level, String title, String detail, String start, String stop) {
        this.level = level;
        this.title = title;
        this.detail = detail;
        this.start = start;
        this.stop = stop;
    }

    private static String percent(double p) { return Math.round(p * 100) + "%"; }

    private void words(int begin, double p60, boolean raining, boolean close) {
        boolean above = rows.get(i0).p >= 0.5;
        now = raining ? (above ? "有雨" : "可能有雨（雨量站有量到，雷達不明顯）")
                : above ? (close ? "可能有雨（雷達有，雨量站沒量到）" : "可能有雨（雷達有，附近沒有雨量站）") : "沒有雨";
        Forecast.Row best = rows.get(i0), over = null;
        for (int i = i0; i <= i0 + HOUR && i < rows.size() && rows.get(i).lead <= Forecast.MAX_LEAD; i++) {
            Forecast.Row r = rows.get(i);
            if (r.p > best.p) best = r;
            if (over == null && r.p >= 0.5) over = r;
        }
        String end = Clock.hm(rows.get(last).time), until = end + " 前可能都不會停";
        String strength = String.format(java.util.Locale.ROOT, "雨雲強度約每小時 %.1f mm（%s）", best.rate, Forecast.rateName(best.rate));

        if (raining && p60 >= 0.2) {
            int k = gone(i0);
            String text = k < 0 ? until : k == i0 ? "隨時可能停" : when(k) + " 停";
            say("wet", (above ? "現在有雨，" : "現在可能有雨，") + text, strength, "已經在下", text);
            return;
        }
        if (raining) { say("low", "附近剛下過雨，接下來機會不大", "上游方向的雨不多", "一小時內機會不大", null); return; }
        if (begin >= 0) {
            int k = gone(begin);
            String text = k < 0 ? until : when(Math.max(k, Math.min(begin + 2, last))) + " 停";
            boolean soon = begin <= i0 + 1, sure = p60 >= 0.5;
            say(sure ? "wet" : "maybe", sure ? (soon ? "隨時會開始下雨" : when(begin) + " 開始下雨")
                    : soon ? "隨時可能下雨" : "可能下雨，" + when(begin) + " 開始", text + "。" + strength, soon ? "隨時" : when(begin), text);
            return;
        }
        int first = 0;
        while (first < slots.size() && slots.get(first).p < LIKELY) first++;
        if (first < slots.size()) {
            int n = first;
            double top = slots.get(first).p;
            while (n + 1 < slots.size() && slots.get(n + 1).p >= LIKELY) top = Math.max(top, slots.get(++n).p);
            String a = Clock.hm(slots.get(first).time), b = Clock.hm(slots.get(n).end);
            say("low", "一小時內機會不大，之後可能下雨", a + "～" + b + " 之間可能有雨，半小時機率最高 " + percent(top),
                    "約 " + a + "～" + Clock.hm(slots.get(first).end), n + 1 < slots.size() ? "約 " + b + " 前後停" : b + " 前可能都不會停");
            return;
        }
        String none = end + " 前機會不大";
        double top = 0;
        for (Slot v : slots) top = Math.max(top, v.p);
        if (over != null) say("low", p60 < 0.1 ? "有雨雲經過，但多半不會下到地面" : "有雨雲經過，下雨機會不大",
                "雨雲 " + Clock.hm(over.time) + " 前後在上空，但這一帶的雨量站多半沒量到雨", none, null);
        else if (p60 >= 0.07) say("low", "下雨機會不大，但附近有雨雲", "雨雲最可能在 " + Clock.hm(best.time) + " 前後經過", none, null);
        else say("dry", "一小時內不太會下雨", top >= 0.1 ? "之後到 " + Clock.hm(slots.get(slots.size() - 1).end) + "，每半小時的機率最高 " + percent(top)
                    : "上游方向目前沒有明顯雨區", none, null);
    }
}

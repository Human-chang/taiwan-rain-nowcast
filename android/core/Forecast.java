package io.github.humanchang.rain.core;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/** 某個位置接下來會不會下雨。做法與文字跟電腦版 core/point.py 相同，改一邊要改另一邊。 */
public final class Forecast {
    static final int MAX_LEAD = 90, STEP = 5;
    private static final String[] DIRS = {"北", "東北", "東", "東南", "南", "西南", "西", "西北"};

    static final class Row { long time; int lead; double x, y, p, rate, seen; }

    public String level, title, detail;
    public Double p60;                              // 地面下雨機率；無法預測時是 null
    public boolean raining;
    public long obs;
    final List<Row> window = new ArrayList<>();
    Outlook outlook;                                // 現在、開始、停止；無法預測時是 null
    double speed, bearing;
    String heading, nearestDir;
    boolean motionOk;
    Double nearestKm;
    double rangeKm;                                 // 這個距離內的雷達圖都有下載
    Map<String, Object> gauge;

    public Forecast(Model m, long now, double lon, double lat) {
        obs = m.obs;
        double x = Grid.x(lon), y = Grid.y(lat);
        double[] q = {x, y}, t = new double[2];
        List<Row> rows = new ArrayList<>();
        long late = Math.min(Math.max(Math.floorDiv(now - obs, 60L), 0), 30);
        for (int lead = 0; lead <= Math.max(MAX_LEAD, late + Outlook.HORIZON + STEP); lead += STEP) {
            if (lead > 0) m.motion.back(q, STEP, t);
            Row r = new Row();
            r.time = obs + lead * 60;
            r.lead = lead;
            r.x = q[0];
            r.y = q[1];
            r.p = m.echo.probability(r.x, r.y, lead);
            r.rate = m.echo.meanRate(r.x, r.y, lead);
            r.seen = m.echo.coverage(r.x, r.y, lead);
            rows.add(r);
            if (now - STEP * 60 < r.time && r.time <= now + 3600 && lead <= MAX_LEAD) window.add(r);
        }
        m.motion.at(x, y, t);
        double kx = t[0] * Grid.kmX(lat), ky = t[1] * Grid.KM_Y;
        speed = Math.hypot(kx, ky) * 6;
        heading = direction(kx, ky);
        bearing = (Math.toDegrees(Math.atan2(kx, ky)) + 360) % 360;
        motionOk = m.motion.qualityAt(x, y) >= 0.3;
        nearest(m.echo.image, x, y, lat);

        boolean close = false;
        if (m.land != null) {
            int k = m.land.nearest(x, y);
            double km = k < 0 ? 99 : m.land.km(k, x, y);
            if (km <= 15) {
                int cloudy = 0, wet = 0;
                for (int i = 0; i < m.land.x.length; i++) if (m.land.cloudy[i] && m.land.km(i, x, y) <= 30) {
                    cloudy++;
                    if (m.land.wet[i]) wet++;
                }
                Ground.Station s = m.land.stations[k];
                gauge = Json.of("km", digits(km, 1), "cloudy", cloudy, "wet", wet, "time", Clock.iso(m.land.time),
                        "name", s.name, "m10", s.m10, "h1", s.h1);
                close = km <= 5;
                raining = close && s.m10 != null && s.m10 > 0;
            }
        }
        if (window.isEmpty()) {
            say("unknown", "雷達資料太舊，無法預測", "氣象署超過半小時沒有更新，恢復後會自動重算。");
            return;
        }
        double seen = 1, mm = 0;
        Row up = window.get(0);
        for (Row r : window) {
            seen = Math.min(seen, r.seen);
            mm += r.p * r.rate * STEP / 60;
            if (Math.abs(r.time - now - 1500) < Math.abs(up.time - now - 1500)) up = r;
        }
        if (seen < 0.5) {
            say("unknown", "雷達看不到這附近", "這個位置或它的上游在雷達觀測範圍外，不能當作沒有雨。");
            return;
        }
        p60 = m.land == null ? Ground.radarOnly(mm) : m.land.probability(mm, up.x, up.y);
        outlook = new Outlook(rows, rows.indexOf(window.get(0)), x, y, m.land, p60, raining, close);
        say(outlook.level, outlook.title, outlook.detail);
    }

    private void say(String level, String title, String detail) {
        this.level = level;
        this.title = title;
        this.detail = detail;
    }

    private void nearest(Frame f, double x, double y, double lat) {
        double kx = Grid.kmX(lat), best = Double.MAX_VALUE, bx = 0, by = 0;
        for (int j = 0; j < f.ny; j++) for (int i = 0; i < Grid.NX; i++) {
            if (f.v[j * Grid.NX + i] < Nowcast.RAIN) continue;
            double dx = (i - x) * kx, dy = (j + f.y0 - y) * Grid.KM_Y, d = dx * dx + dy * dy;
            if (d < best) { best = d; bx = dx; by = dy; }
        }
        double south = f.y0 == 0 ? 1e4 : (y - f.y0) * Grid.KM_Y;
        double north = f.y0 + f.ny == Grid.NY ? 1e4 : (f.y0 + f.ny - 1 - y) * Grid.KM_Y;
        rangeKm = Math.max(0, Math.min(south, north));
        if (best == Double.MAX_VALUE || Math.sqrt(best) > rangeKm) return;      // 更近的可能在沒下載的地方
        nearestKm = Math.sqrt(best);
        nearestDir = direction(bx, by);
    }

    static String direction(double dx, double dy) {
        return DIRS[Math.floorMod(Grid.round(Math.toDegrees(Math.atan2(dx, dy)) / 45), 8)];
    }

    /** 只描述雨勢，避開氣象署有法定定義的「大雨、豪雨」。 */
    static String rateName(double mm) {
        return mm < 1 ? "毛毛雨" : mm < 4 ? "小雨" : mm < 10 ? "中等雨勢" : mm < 30 ? "雨勢大" : "雨勢很大";
    }

    static double digits(double v, int n) {
        double k = Math.pow(10, n);
        return Math.rint(v * k) / k;
    }

    public Map<String, Object> toJson() {
        List<Object> rows = new ArrayList<>(), path = new ArrayList<>(), slots = new ArrayList<>();
        for (Row r : window) {
            rows.add(Json.of("time", Clock.iso(r.time), "p", digits(r.p, 3), "rate", digits(r.rate, 2)));
            if (r.time % 600 == 0) path.add(Json.of("time", Clock.iso(r.time), "lon", Grid.lon(r.x), "lat", Grid.lat(r.y)));
        }
        if (outlook != null) for (Outlook.Slot s : outlook.slots)
            slots.add(Json.of("time", Clock.iso(s.time), "end", Clock.iso(s.end), "p", digits(s.p, 3)));
        return Json.of("level", level, "title", title, "detail", detail, "p60", p60, "slots", slots,
                "say", outlook == null ? null : Json.of("now", outlook.now, "start", outlook.start, "stop", outlook.stop), "window", rows, "path", path,
                "obs_time", Clock.iso(obs), "speed", speed, "heading", heading, "bearing", bearing,
                "motion_ok", motionOk, "nearest_km", nearestKm, "nearest_dir", nearestDir,
                "range_km", rangeKm > 5000 ? null : rangeKm, "gauge", gauge,
                "official", Json.of("past", null, "next", null));
    }

    static Map<String, Object> outside() {
        return Json.of("level", "unknown", "p60", null, "title", "超出雷達圖範圍", "detail", "請點選臺灣和鄰近海域。",
                "window", new ArrayList<>(), "path", new ArrayList<>(), "say", null, "slots", new ArrayList<>());
    }
}

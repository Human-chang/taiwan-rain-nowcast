package io.github.humanchang.rain.core;

import java.io.File;
import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * 畫面沒開時的定時檢查。先只抓最新一張、位置南北各 65 公里 (約 1 MB)；附近有雨雲才抓齊資料做預測，省流量。
 */
public final class Alerts {
    public static final class Notice {
        public final String id, title, text;
        Notice(String id, String title, String text) { this.id = id; this.title = title; this.text = text; }
    }

    static final int NEAR = 48, WIDE = 72;                  // 列、欄，各約 65 與 90 公里
    private static final long AGAIN = 3 * 3600;             // 同一陣雨不重複提醒；過了這麼久才再提醒

    private final File file;
    private Map<String, Object> state = Json.of("last", null, "places", Json.of());

    public Alerts(File file) {
        this.file = file;
        try {
            Map<String, Object> s = Json.map(Json.parse(Config.read(file)));
            Json.map(s.get("places"));
            state = s;
        } catch (IOException | RuntimeException e) { /* 第一次檢查，或檔案壞了重新開始 */ }
    }

    /** 上次檢查的時間與結果，給畫面顯示；沒檢查過是 null。 */
    public synchronized Object last() { return state.get("last"); }

    public synchronized List<Notice> check(Config config, Cwa c, long now) {
        List<Notice> out = new ArrayList<>();
        List<Config.Place> places = config.alertPlaces();
        if (places.isEmpty() || c == null || !config.alertHour(Clock.at(now).getHour())) return out;
        List<Object> rows = new ArrayList<>();
        String note = null;
        long before = c.received;
        try {
            Model m = null;
            List<Long> times = c.times(70);
            if (times.isEmpty() || now - times.get(times.size() - 1) > 2100)
                throw new Cwa.CwaError("氣象署的雷達圖超過半小時沒有更新");
            int[] near = Service.around(places, NEAR);
            Frame f = Nowcast.clean(c.frame(times.get(times.size() - 1), near[0], near[1]));
            for (Config.Place p : places) {
                double prob = 0;
                Forecast r = null;
                if (cloudNear(f, p)) {
                    if (m == null) m = model(c, times, Service.around(places, Service.MARGIN));
                    r = new Forecast(m, now, p.lon, p.lat);
                    if (r.p60 == null) { rows.add(Json.of("name", p.name, "p60", null)); continue; }
                    prob = r.p60;
                }
                rows.add(Json.of("name", p.name, "p60", Forecast.digits(prob, 3)));
                if (decide(memory(p.id), r != null && r.raining, prob, config.alertMin(), now))
                    out.add(new Notice(p.id, p.name + "：" + r.title,
                            "一小時內下雨機率 " + Math.round(prob * 100) + "%。" + r.detail));
            }
        } catch (Cwa.CwaError e) {
            note = e.getMessage();
        }
        state.put("last", Json.of("time", Clock.iso(now), "rows", rows, "error", note,
                "mb", Forecast.digits((c.received - before) / 1e6, 1)));
        c.prune();
        try { Config.write(file, Json.write(state)); } catch (IOException e) { /* 下次再存 */ }
        return out;
    }

    private static Model model(Cwa c, List<Long> times, int[] rows) throws Cwa.CwaError {
        List<Long> want = new ArrayList<>(times.subList(Math.max(0, times.size() - 6), times.size()));
        TreeMap<Long, Frame> got = Service.fetch(c, want, rows, s -> { }, null);
        Motion motion = Nowcast.estimate(Model.run(got));
        Frame raw = got.get(got.lastKey());
        Ground land = null;
        try { land = Model.ground(got, c.gauges()); } catch (Cwa.CwaError e) { /* 只靠雷達 */ }
        return new Model(raw.time, new Echo(Nowcast.clean(raw), raw), motion, land);
    }

    static boolean cloudNear(Frame f, Config.Place p) {
        int px = Grid.round(Grid.x(p.lon)), py = Grid.round(Grid.y(p.lat)) - f.y0;
        for (int y = Math.max(py - NEAR, 0); y <= Math.min(py + NEAR, f.ny - 1); y++)
            for (int x = Math.max(px - WIDE, 0); x <= Math.min(px + WIDE, Grid.NX - 1); x++)
                if (f.v[y * Grid.NX + x] >= Nowcast.RAIN) return true;
        return false;
    }

    private Map<String, Object> memory(String id) {
        Map<String, Object> all = Json.map(state.get("places"));
        if (!(all.get(id) instanceof Map)) all.put(id, Json.of("armed", true, "at", 0));
        return Json.map(all.get(id));
    }

    /** 要不要提醒。已經在下就不吵；提醒過之後，機率降下來 (雨過了) 才會再提醒。 */
    static boolean decide(Map<String, Object> s, boolean raining, double p, double min, long now) {
        if (raining) {
            s.put("armed", false);
            s.put("at", now);
            return false;
        }
        if (p < min) {
            if (p < min / 2) s.put("armed", true);
            return false;
        }
        if (!Boolean.TRUE.equals(s.get("armed")) && now - Json.num(s.get("at")) < AGAIN) return false;
        s.put("armed", false);
        s.put("at", now);
        return true;
    }
}

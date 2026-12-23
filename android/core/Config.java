package io.github.humanchang.rain.core;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/** 設定：我的位置、上次選的點、顯示方式、提醒。只收認得的欄位與合理的值。 */
public final class Config {
    public static final class Place {
        public final String id, name;
        public final double lat, lon;
        Place(String id, String name, double lat, double lon) { this.id = id; this.name = name; this.lat = lat; this.lon = lon; }
    }

    private final File file;
    private final Map<String, Object> data = Json.of("places", new ArrayList<>(), "last", null, "theme", null,
            "base", "osm", "arrows", true, "opacity", 0.7,
            "alert", Json.of("ids", new ArrayList<>(), "min", 30.0, "from", 7.0, "to", 22.0));

    public Config(File file) {
        this.file = file;
        try {
            data.putAll(check(Json.map(Json.parse(read(file)))));
        } catch (IOException e) {
            // 第一次使用，還沒有設定檔
        } catch (RuntimeException e) {
            file.renameTo(new File(file.getPath() + ".bad"));       // 留著壞掉的那份，不要直接蓋掉
        }
    }

    static String read(File f) throws IOException { return new String(Cwa.readAll(new FileInputStream(f)), StandardCharsets.UTF_8); }

    static void write(File f, String text) throws IOException {
        File tmp = new File(f.getPath() + ".tmp");
        try (FileOutputStream out = new FileOutputStream(tmp)) { out.write(text.getBytes(StandardCharsets.UTF_8)); }
        if (!tmp.renameTo(f)) {                                     // Windows 不能直接改名蓋過舊檔
            f.delete();
            if (!tmp.renameTo(f)) throw new IOException("rename");
        }
    }

    private static Map<String, Object> place(Object o) {
        Map<String, Object> p = Json.map(o);
        double lat = Json.num(p.get("lat")), lon = Json.num(p.get("lon"));
        if (Math.abs(lat) > 90 || Math.abs(lon) > 180) throw new IllegalArgumentException("座標超出範圍");
        return Json.of("id", cut(p.get("id")), "name", cut(p.get("name")),
                "lat", Forecast.digits(lat, 6), "lon", Forecast.digits(lon, 6));
    }

    private static String cut(Object o) {
        String s = o == null ? "" : String.valueOf(o);
        return s.length() > 40 ? s.substring(0, 40) : s;
    }

    static Map<String, Object> check(Map<String, Object> d) {
        Map<String, Object> out = Json.of();
        if (d.containsKey("places")) {
            List<Object> list = new ArrayList<>();
            for (Object p : Json.list(d.get("places"))) if (list.size() < 50) list.add(place(p));
            out.put("places", list);
        }
        if (d.containsKey("last")) out.put("last", d.get("last") == null ? null : place(d.get("last")));
        if ("light".equals(d.get("theme")) || "dark".equals(d.get("theme"))) out.put("theme", d.get("theme"));
        Object base = d.get("base");
        if ("osm".equals(base) || "emap".equals(base) || "photo".equals(base)) out.put("base", base);
        if (d.get("arrows") instanceof Boolean) out.put("arrows", d.get("arrows"));
        if (d.containsKey("opacity")) out.put("opacity", Grid.clip(Json.num(d.get("opacity")), 0.2, 1));
        if (d.containsKey("alert")) {
            Map<String, Object> a = Json.map(d.get("alert"));
            List<Object> ids = new ArrayList<>();
            for (Object id : Json.list(a.get("ids"))) if (ids.size() < 50) ids.add(cut(id));
            out.put("alert", Json.of("ids", ids, "min", Grid.clip(Json.num(a.get("min")), 20, 90),
                    "from", Grid.clip(Math.floor(Json.num(a.get("from"))), 0, 23),
                    "to", Grid.clip(Math.floor(Json.num(a.get("to"))), 1, 24)));
        }
        return out;
    }

    public synchronized String update(String json) throws IOException {
        data.putAll(check(Json.map(Json.parse(json))));
        String text = Json.write(data);
        write(file, text);
        return text;
    }

    public synchronized String json() { return Json.write(data); }

    public synchronized List<Place> places() {
        List<Place> out = new ArrayList<>();
        for (Object o : Json.list(data.get("places"))) out.add(of(o));
        return out;
    }

    public synchronized Place last() { return data.get("last") == null ? null : of(data.get("last")); }

    private static Place of(Object o) {
        Map<String, Object> p = Json.map(o);
        return new Place((String) p.get("id"), (String) p.get("name"), Json.num(p.get("lat")), Json.num(p.get("lon")));
    }

    // ---- 提醒 ----
    private Map<String, Object> alert() { return Json.map(data.get("alert")); }

    /** 要提醒的位置；沒有就代表提醒是關的。 */
    public synchronized List<Place> alertPlaces() {
        List<Object> ids = Json.list(alert().get("ids"));
        List<Place> out = new ArrayList<>();
        for (Place p : places()) if (ids.contains(p.id) && Grid.inside(p.lon, p.lat)) out.add(p);
        return out;
    }

    public synchronized double alertMin() { return Json.num(alert().get("min")) / 100; }

    /** 這個時刻要不要提醒。起訖可以跨過午夜。 */
    public synchronized boolean alertHour(int hour) {
        int from = (int) Json.num(alert().get("from")), to = (int) Json.num(alert().get("to"));
        return from < to ? from <= hour && hour < to : hour >= from || hour < to;
    }
}

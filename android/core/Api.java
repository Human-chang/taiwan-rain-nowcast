package io.github.humanchang.rain.core;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

/** 網頁介面要的資料。路徑跟電腦版 main.py 相同，所以兩邊用同一份網頁。 */
public final class Api {
    public static final class Reply {
        public final int status;
        public final String type;
        public final byte[] body;
        Reply(int status, String type, byte[] body) { this.status = status; this.type = type; this.body = body; }
        static Reply json(int status, String text) { return new Reply(status, "application/json", text.getBytes(StandardCharsets.UTF_8)); }
        static Reply error(int status, String text) { return json(status, Json.write(Json.of("error", text))); }
    }

    private final Config config;
    private final Service service;

    public Api(Config config, Service service) {
        this.config = config;
        this.service = service;
    }

    /** 不認得的路徑回傳 null，由呼叫的人去找網頁檔案。 */
    public Reply get(String path, Map<String, String> q) {
        try {
            if (path.startsWith("/frame/") && path.endsWith(".png")) {
                byte[] b = service.image(path.substring(7, path.length() - 4));
                return b == null ? Reply.error(404, "這張圖已經過期") : new Reply(200, "image/png", b);
            }
            switch (path) {
                case "/api/config": return Reply.json(200, config.json());
                case "/api/scale": return Reply.json(200, Json.write(Json.of("colors", Arrays.asList(Render.COLORS))));
                case "/api/point": {
                    Map<String, Object> f = service.forecast(Json.num(q.get("lon")), Json.num(q.get("lat")));
                    return Reply.json(200, Json.write(f == null ? Json.of("level", "wait") : f));
                }
                case "/api/places": {
                    List<Object> rows = new ArrayList<>();
                    for (Config.Place p : config.places()) {
                        Map<String, Object> f = service.forecast(p.lon, p.lat);
                        if (f == null) f = Json.of();
                        rows.add(Json.of("id", p.id, "p60", f.get("p60"), "level", f.get("level"), "title", f.get("title")));
                    }
                    return Reply.json(200, Json.write(rows));
                }
                case "/api/name":
                    return Reply.json(200, Json.write(Json.of("name", Cwa.placeName(Json.num(q.get("lon")), Json.num(q.get("lat"))))));
                default: return path.startsWith("/api/") ? Reply.error(404, "找不到") : null;
            }
        } catch (IllegalArgumentException | NullPointerException e) {
            return Reply.error(400, "參數不對");
        }
    }

    public Reply post(String path, String body) {
        try {
            if ("/api/config".equals(path)) {
                String s = config.update(body);
                service.poke();
                return Reply.json(200, s);
            }
            if ("/api/refresh".equals(path)) {
                service.refresh();
                return Reply.json(200, "{\"ok\":true}");
            }
            return Reply.error(404, "找不到");
        } catch (IOException e) {
            return Reply.error(500, "設定存不進去，請確認手機還有空間。");
        } catch (RuntimeException e) {
            return Reply.error(400, "內容不對");
        }
    }
}

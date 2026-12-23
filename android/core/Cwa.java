package io.github.humanchang.rain.core;

import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.zip.GZIPInputStream;
import java.util.zip.InflaterInputStream;

/**
 * 向氣象署開放資料平臺抓資料。授權碼只留在這一層：不寫進記錄、不出現在錯誤訊息、不傳給網頁。
 * 雷達檔每個數值固定 10 個字元加一個逗號，所以算得出某一列在檔案的哪裡，只下載需要的那幾列。
 */
public final class Cwa {
    /** 訊息可以直接給使用者看。 */
    public static final class CwaError extends Exception {
        public CwaError(String message) { super(message); }
    }

    public static final class Gauges {
        final long time;
        final List<Ground.Station> stations;
        public Gauges(long time, List<Ground.Station> stations) { this.time = time; this.stations = stations; }
    }

    private static final class Reply { int code; byte[] body; String range; }

    private static final String BASE = "https://opendata.cwa.gov.tw", RADAR = "O-A0059-001";
    private static final Pattern KEY = Pattern.compile("[A-Z]{2,5}-[0-9A-Fa-f-]{36}");
    private static final int CELL = 11, HEAD = 4096;

    private final String key;
    private final File cache;
    public volatile long received;                  // 下載了多少 bytes

    public Cwa(String key, File cache) {
        this.key = key;
        this.cache = cache;
        cache.mkdirs();
    }

    /** 從貼上的文字裡找出授權碼；沒有就回傳 null。 */
    public static String findKey(String text) {
        Matcher m = KEY.matcher(text == null ? "" : text);
        return m.find() ? m.group() : null;
    }

    // ---- 連線 ----
    private Reply get(String path, String query, int from, int to) throws CwaError {
        String url = BASE + path + "?Authorization=" + key + query;
        for (int tries = 0; ; tries++) {
            try {
                Reply r = open(url, from, to);
                synchronized (this) { received += r.body.length; }
                if (r.code == 401 || r.code == 403) throw new CwaError("氣象署不接受這組授權碼，請重新輸入。");
                if (r.code != 200 && r.code != 206)
                    throw new CwaError("氣象署伺服器回應錯誤（HTTP " + r.code + "），稍後會自動再試。");
                return r;
            } catch (IOException e) {                // 例外訊息可能帶著網址 (含授權碼)，不往外傳
                if (tries >= 1) throw new CwaError("連不上氣象署，請檢查網路；稍後會自動再試。");
            }
        }
    }

    private static Reply open(String url, int from, int to) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        try {
            c.setConnectTimeout(15_000);
            c.setReadTimeout(30_000);
            c.setRequestProperty("User-Agent", "Mozilla/5.0");
            if (to > 0) {
                c.setRequestProperty("Range", "bytes=" + from + "-" + to);
                c.setRequestProperty("Accept-Encoding", "identity");
            } else c.setRequestProperty("Accept-Encoding", "gzip");
            Reply r = new Reply();
            r.code = c.getResponseCode();
            r.range = c.getHeaderField("Content-Range");
            InputStream in = r.code >= 400 ? c.getErrorStream() : c.getInputStream();
            if (in == null) { r.body = new byte[0]; return r; }
            if ("gzip".equalsIgnoreCase(c.getContentEncoding())) in = new GZIPInputStream(in);
            r.body = readAll(in);
            return r;
        } finally {
            c.disconnect();
        }
    }

    static byte[] readAll(InputStream in) throws IOException {
        try (InputStream s = in) {
            ByteArrayOutputStream out = new ByteArrayOutputStream(1 << 16);
            byte[] buf = new byte[1 << 16];
            for (int n; (n = s.read(buf)) > 0; ) out.write(buf, 0, n);
            return out.toByteArray();
        }
    }

    // ---- 雷達回波 ----
    /** 最近 minutes 分鐘有哪些時刻的雷達圖 (由舊到新)。 */
    public List<Long> times(int minutes) throws CwaError {
        long now = Clock.now();
        String f = "yyyy-MM-dd'T'HH:mm:ss";
        Reply r = get("/historyapi/v1/getMetadata/" + RADAR, "&format=JSON&timeFrom=" + Clock.format(now - minutes * 60, f)
                + "&timeTo=" + Clock.format(now, f), 0, 0);
        TreeSet<Long> out = new TreeSet<>();
        try {
            Object o = Json.parse(new String(r.body, StandardCharsets.UTF_8));
            for (String k : new String[] {"dataset", "resources", "resource", "data", "time"}) o = Json.map(o).get(k);
            if (o instanceof Map) out.add(Clock.parse((String) Json.map(o).get("DateTime")));
            else if (o != null) for (Object row : Json.list(o)) out.add(Clock.parse((String) Json.map(row).get("DateTime")));
        } catch (RuntimeException e) {
            throw new CwaError("氣象署的雷達時間清單讀不到，稍後會自動再試。");
        }
        List<Long> list = new ArrayList<>();
        for (long t : out) if (t >= now - minutes * 60 && t <= now + 60) list.add(t);
        return list;
    }

    /** 某個時刻的回波，只要第 from 列到第 to 列之前。 */
    public Frame frame(long t, int from, int to) throws CwaError {
        String name = "radar_" + Clock.format(t, "yyyyMMddHHmm") + "_";
        File[] files = cache.listFiles((d, n) -> n.startsWith(name) && n.endsWith(".bin"));
        if (files != null) for (File f : files) {
            String[] p = f.getName().substring(0, f.getName().length() - 4).split("_");
            int y0 = Integer.parseInt(p[2]), ny = Integer.parseInt(p[3]);
            if (y0 > from || y0 + ny < to) continue;
            try { return load(f, t, y0, ny).crop(from, to); } catch (IOException e) { f.delete(); }     // 寫到一半的，重抓
        }
        Frame f = download(t, from, to);
        try { save(f, new File(cache, name + from + "_" + (to - from) + ".bin")); }
        catch (IOException e) { /* 存不進去就下次再抓 */ }
        return f;
    }

    private Frame download(long t, int from, int to) throws CwaError {
        String path = "/historyapi/v1/getData/" + RADAR + "/" + Clock.format(t, "yyyy/MM/dd/HH/mm/ss");
        Reply head = get(path, "", 0, HEAD - 1);
        int start = content(head.body), n = (to - from) * Grid.NX;
        if (start < 0) throw new CwaError("氣象署回傳的內容不是雷達資料，可能是格式改了。");
        String top = new String(head.body, 0, start, StandardCharsets.UTF_8);
        Matcher m = Pattern.compile("DateTime\\W+(\\d{4}-\\d\\d-\\d\\dT[\\d:]+\\+\\d\\d:\\d\\d)").matcher(top);
        if (m.find() && Clock.parse(m.group(1)) != t) throw new CwaError("氣象署回傳的雷達圖時間不對，稍後會自動再試。");
        float[] v = new float[n];
        if (head.code == 206) {
            int a = start + from * Grid.NX * CELL, b = a + n * CELL - 2;
            Reply part = get(path, "", a, b);
            if (part.code == 206 && part.body.length == b - a + 1 && fixed(part.body, v)) return new Frame(t, from, to - from, v);
            head = get(path, "", 0, 0);             // 格式跟預期不同：整個檔抓下來慢慢讀
            start = content(head.body);
        }
        int i = start, end = head.body.length;
        for (int k = 0; k < Grid.NX * Grid.NY; k++) {
            int j = i;
            while (j < end && ",\"<".indexOf(head.body[j]) < 0) j++;
            if (j >= end || j == i) throw new CwaError("雷達資料不完整，稍後會自動再試。");
            int q = k - from * Grid.NX;
            if (q >= 0 && q < n) v[q] = number(head.body, i, j);
            i = j + 1;
        }
        return new Frame(t, from, to - from, v);
    }

    /** 數值從哪個位元組開始。 */
    static int content(byte[] b) {
        String s = new String(b, 0, Math.min(b.length, HEAD), StandardCharsets.ISO_8859_1);
        Matcher m = Pattern.compile("<content>|\"content\"\\s*:\\s*\"").matcher(s);
        return m.find() ? m.end() : -1;
    }

    static boolean fixed(byte[] b, float[] v) {
        for (int k = 0; k < v.length; k++) {
            int i = k * CELL;
            if (k < v.length - 1 && b[i + CELL - 1] != ',') return false;
            v[k] = number(b, i, i + CELL - 1);
            if (Float.isNaN(v[k])) return false;
        }
        return true;
    }

    /** 讀「-9.900E+01」這種數字；不是數字回傳 NaN。 */
    static float number(byte[] b, int i, int end) {
        boolean neg = false, any = false;
        long m = 0;
        int exp = 0;
        while (i < end && b[i] <= ' ') i++;
        if (i < end && (b[i] == '-' || b[i] == '+')) neg = b[i++] == '-';
        for (boolean dot = false; i < end; i++) {
            if (b[i] == '.' && !dot) dot = true;
            else if (b[i] >= '0' && b[i] <= '9') { m = m * 10 + b[i] - '0'; any = true; if (dot) exp--; }
            else break;
        }
        if (i < end && (b[i] == 'E' || b[i] == 'e')) {
            boolean en = false;
            int e = 0;
            if (++i < end && (b[i] == '-' || b[i] == '+')) en = b[i++] == '-';
            for (; i < end && b[i] >= '0' && b[i] <= '9'; i++) e = e * 10 + b[i] - '0';
            exp += en ? -e : e;
        }
        if (!any || i < end && b[i] > ' ') return Float.NaN;
        double d = exp < 0 ? m / Math.pow(10, -exp) : m * Math.pow(10, exp);
        return (float) (neg ? -d : d);
    }

    // 暫存檔：dBZ × 100 存成 short 再壓縮；-32768 代表觀測範圍外
    private static void save(Frame f, File file) throws IOException {
        byte[] b = new byte[f.v.length * 2];
        for (int i = 0; i < f.v.length; i++) {
            int s = f.v[i] < -300 ? Short.MIN_VALUE : Math.round(f.v[i] * 100);
            b[2 * i] = (byte) (s >> 8);
            b[2 * i + 1] = (byte) s;
        }
        File tmp = new File(file.getPath() + "." + System.nanoTime() + ".tmp");
        try (DataOutputStream out = new DataOutputStream(new FileOutputStream(tmp))) { out.write(Render.deflate(b)); }
        if (!tmp.renameTo(file)) tmp.delete();
    }

    private static Frame load(File file, long t, int y0, int ny) throws IOException {
        byte[] b = new byte[ny * Grid.NX * 2];
        try (DataInputStream in = new DataInputStream(new InflaterInputStream(new FileInputStream(file)))) { in.readFully(b); }
        float[] v = new float[ny * Grid.NX];
        for (int i = 0; i < v.length; i++) {
            short s = (short) ((b[2 * i] & 255) << 8 | b[2 * i + 1] & 255);
            v[i] = s == Short.MIN_VALUE ? Grid.NODATA : s / 100f;
        }
        return new Frame(t, y0, ny, v);
    }

    /** 清掉三小時以前的暫存。 */
    public void prune() {
        long limit = System.currentTimeMillis() - 3 * 3600_000L;
        File[] files = cache.listFiles();
        if (files != null) for (File f : files) if (f.lastModified() < limit) f.delete();
    }

    // ---- 雨量站 ----
    public Gauges gauges() throws CwaError {
        Reply r = get("/api/v1/rest/datastore/O-A0002-001", "&RainfallElement=Past10Min,Past1hr&GeoInfo=Coordinates", 0, 0);
        try {
            return gauges(new String(r.body, StandardCharsets.UTF_8));
        } catch (RuntimeException e) {
            throw new CwaError("氣象署的雨量站資料讀不到，稍後會自動再試。");
        }
    }

    static Gauges gauges(String text) {
        List<Object> rows = Json.list(Json.map(Json.map(Json.parse(text)).get("records")).get("Station"));
        long newest = 0;
        for (Object o : rows) newest = Math.max(newest, observed(o));
        List<Ground.Station> out = new ArrayList<>();
        for (Object o : rows) {
            if (observed(o) != newest) continue;                    // 斷線的站會停在舊的時間
            try {
                Map<String, Object> s = Json.map(o), rain = Json.map(s.get("RainfallElement"));
                double lon = 0, lat = 0;
                for (Object c : Json.list(Json.map(s.get("GeoInfo")).get("Coordinates")))
                    if ("WGS84".equals(Json.map(c).get("CoordinateName"))) {
                        lon = Json.num(Json.map(c).get("StationLongitude"));
                        lat = Json.num(Json.map(c).get("StationLatitude"));
                    }
                Double m10 = millimetres(rain.get("Past10Min")), h1 = millimetres(rain.get("Past1hr"));
                if (h1 != null && Grid.inside(lon, lat))
                    out.add(new Ground.Station(String.valueOf(s.get("StationName")), lon, lat, m10, h1));
            } catch (RuntimeException e) { /* 這一站資料不完整，略過 */ }
        }
        return new Gauges(newest, out);
    }

    private static long observed(Object row) {
        try { return Clock.parse((String) Json.map(Json.map(row).get("ObsTime")).get("DateTime")); }
        catch (RuntimeException e) { return 0; }
    }

    /** 缺測回傳 null，雨跡 (-98) 當作 0。 */
    private static Double millimetres(Object o) {
        double v = Json.num(Json.map(o).get("Precipitation"));
        return v == -98 ? Double.valueOf(0) : v >= 0 ? Double.valueOf(v) : null;
    }

    /** 國土測繪中心的鄉鎮村里查詢，拿來當預設名稱；海上或查不到時回傳空字串。 */
    static String placeName(double lon, double lat) {
        try {
            Reply r = open(String.format(java.util.Locale.ROOT,
                    "https://api.nlsc.gov.tw/other/TownVillagePointQuery/%.5f/%.5f/4326", lon, lat), 0, 0);
            String s = new String(r.body, StandardCharsets.UTF_8);
            StringBuilder out = new StringBuilder();
            for (String tag : new String[] {"ctyName", "townName", "villageName"}) {
                Matcher m = Pattern.compile("<" + tag + ">([^<]*)</" + tag + ">").matcher(s);
                if (m.find()) out.append(m.group(1));
            }
            return out.toString();
        } catch (IOException e) {
            return "";
        }
    }
}

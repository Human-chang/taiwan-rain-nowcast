package io.github.humanchang.rain.core;

import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

/** 畫面開著的時候在背景更新：抓雷達圖、估移動、算未來的圖。流程跟電腦版 core/service.py 相同。 */
public final class Service {
    /** 手機版特有的環境：是不是計費的行動網路、狀態變了要通知誰、記錄寫到哪。 */
    public interface Host {
        boolean metered();
        void changed(String stateJson);
        void log(String text);
    }

    static final int PAST = 7, FUTURE = Forecast.MAX_LEAD / 10;
    static final int LATE = 6 * 60 + 45;                    // 氣象署通常在觀測後約 7 分鐘發布
    private static final int[] TAIWAN = {216, 696};         // 北緯 20.7～26.7 度，含離島
    static final int MARGIN = 96;                           // 行動網路只下載位置南北各約 130 公里

    private final Config config;
    private final Host host;
    private Cwa client;
    private Thread thread;
    private boolean wake, force;

    private int version;
    private String busy, error, hint;               // hint：不是錯誤，只是告訴使用者下一步
    private List<Map<String, Object>> frames = new ArrayList<>();
    private Map<String, byte[]> images = new HashMap<>();
    private double[] bounds;
    private int[] band;                                     // 目前畫面上的列範圍
    private Model model;
    private long doneFor;

    public Service(Config config, Host host) {
        this.config = config;
        this.host = host;
    }

    // ---- 給介面用 ----
    public synchronized void setClient(Cwa c) {
        client = c;
        poke();
    }

    /** 畫面打開時開始、離開時停止，不在背景耗電。 */
    public synchronized void start() {
        if (thread != null) return;
        thread = new Thread(this::loop, "radar");
        thread.start();
    }

    public synchronized void stop() {
        thread = null;
        poke();
    }

    /** 設定變了：看看要不要下載別的範圍，不需要就不連網。 */
    public synchronized void poke() {
        wake = true;
        notifyAll();
    }

    /** 按了重新整理：一定去問氣象署有沒有新資料。 */
    public synchronized void refresh() {
        force = true;
        poke();
    }

    public synchronized byte[] image(String id) { return images.get(id); }

    public synchronized String state() {
        return Json.write(Json.of("version", version, "busy", busy, "error", error, "hint", hint, "frames", frames,
                "obs_time", model == null ? null : Clock.iso(model.obs), "bounds", list(bounds), "arrows", arrows(),
                "partial", band != null && (band[0] > TAIWAN[0] || band[1] < TAIWAN[1])));
    }

    private static List<Object> list(double[] a) {
        if (a == null) return null;
        List<Object> out = new ArrayList<>();
        for (double v : a) out.add(v);
        return out;
    }

    private interface Change { void apply(); }

    private void publish(Change c) {
        String s;
        synchronized (this) {
            c.apply();
            version++;
            s = state();
        }
        host.changed(s);
    }

    /** 有回波的地方才給移動箭頭。 */
    private List<Object> arrows() {
        List<Object> out = new ArrayList<>();
        if (model == null) return out;
        Motion m = model.motion;
        for (int i = 0; i < m.ys.length; i++) for (int j = 0; j < m.xs.length; j++) {
            int k = i * m.xs.length + j;
            if (m.quality[k] < 0.5 || model.echo.count(m.xs[j], m.ys[i], 12) < 12) continue;
            double lat = Grid.lat(m.ys[i]), kx = m.u[k] * Grid.kmX(lat), ky = m.v[k] * Grid.KM_Y;
            out.add(Json.of("lon", Forecast.digits(Grid.lon(m.xs[j]), 4), "lat", Forecast.digits(lat, 4),
                    "deg", Forecast.digits((Math.toDegrees(Math.atan2(kx, ky)) + 360) % 360, 1),
                    "kmh", Forecast.digits(Math.hypot(kx, ky) * 6, 1)));
        }
        return out;
    }

    /** 一個位置的預測；資料還沒好、或這個位置還沒下載到時回傳 null。 */
    public Map<String, Object> forecast(double lon, double lat) {
        Model m;
        synchronized (this) { m = model; }
        if (!Grid.inside(lon, lat)) return Forecast.outside();
        if (m == null) return null;
        Frame f = m.echo.image;
        int y = Grid.round(Grid.y(lat));
        if (!f.covers(Math.max(y - 8, 0), Math.min(y + 8, Grid.NY))) return null;
        return new Forecast(m, Clock.now(), lon, lat).toJson();
    }

    // ---- 要下載哪幾列 ----
    static int[] around(List<Config.Place> places, int margin) {
        int a = Grid.NY, b = 0;
        for (Config.Place p : places) {
            if (!Grid.inside(p.lon, p.lat)) continue;
            int y = Grid.round(Grid.y(p.lat));
            a = Math.min(a, y - margin);
            b = Math.max(b, y + margin + 1);
        }
        return a >= b ? null : new int[] {Math.max(a, 0), Math.min(b, Grid.NY)};
    }

    private int[] need() {
        List<Config.Place> all = config.places();
        Config.Place last = config.last();
        if (last != null) all.add(last);
        int[] near = around(all, MARGIN);
        if (host.metered()) return near;
        return near == null ? TAIWAN : new int[] {Math.min(near[0], TAIWAN[0]), Math.max(near[1], TAIWAN[1])};
    }

    // ---- 背景工作 ----
    private void loop() {
        Thread me = Thread.currentThread();
        while (true) {
            Cwa c;
            synchronized (this) {
                if (thread != me) return;
                wake = false;
                c = client;
            }
            long wait = 30;
            try {
                if (c == null) throw new Cwa.CwaError("還沒輸入氣象署授權碼。");
                int[] need = need();
                if (need != null) {
                    update(c, need);
                    wait = Math.max(doneFor + 600 + LATE - Clock.now(), 20);       // 還沒發布就 20 秒後再問
                }
                publish(() -> {
                    busy = null;
                    error = null;
                    hint = need == null ? "用行動網路時只下載附近的雷達圖，所以要先選位置。" : null;
                });
            } catch (Cwa.CwaError e) {
                host.log(e.getMessage());
                publish(() -> { busy = null; error = e.getMessage(); });
            } catch (RuntimeException | OutOfMemoryError e) {
                java.io.StringWriter w = new java.io.StringWriter();
                e.printStackTrace(new java.io.PrintWriter(w));
                host.log(w.toString());
                publish(() -> { busy = null; error = "更新時發生問題；稍後會自動再試。"; });
            }
            synchronized (this) {
                long end = System.currentTimeMillis() + wait * 1000;
                while (thread == me && !wake && System.currentTimeMillis() < end) {
                    try { wait(Math.min(60_000, Math.max(end - System.currentTimeMillis(), 100))); }
                    catch (InterruptedException e) { return; }
                }
            }
        }
    }

    private void update(Cwa c, int[] need) throws Cwa.CwaError {
        boolean covered = band != null && band[0] <= need[0] && band[1] >= need[1], ask;
        synchronized (this) { ask = force; force = false; }
        if (covered && !ask && Clock.now() < doneFor + 600 + LATE) return;
        List<Long> times = c.times(130);
        if (times.isEmpty()) throw new Cwa.CwaError("氣象署最近兩小時沒有雷達資料，稍後會自動再試。");
        long latest = times.get(times.size() - 1);
        if (latest == doneFor && covered) return;
        List<Long> want = new ArrayList<>();
        for (long t : times) if (t > latest - 600L * PAST) want.add(t);
        publish(() -> { busy = "讀取雷達圖 0／" + want.size(); error = null; });

        boolean first = model == null || !covered;
        TreeMap<Long, Frame> got = fetch(c, want, need, host::log, now -> {
            publish(() -> busy = "讀取雷達圖 " + now.size() + "／" + want.size());
            if (first) show(now, Collections.emptyList(), need);
        });

        publish(() -> busy = "估算雲的移動");
        List<Frame> run = Model.run(got);
        Motion motion = Nowcast.estimate(run);
        Frame raw = got.get(latest), cleaned = Nowcast.clean(raw);
        Echo echo = new Echo(cleaned, raw);
        show(got, Nowcast.advect(cleaned, motion, FUTURE), need);
        publish(() -> busy = "讀取雨量站");
        Ground land = null;
        try { land = Model.ground(got, c.gauges()); } catch (Cwa.CwaError e) { host.log("雨量站：" + e.getMessage()); }
        if (land == null && covered && model != null && model.land != null && latest - model.land.time <= 1800)
            land = model.land;                              // 偶爾斷線時沿用剛才的
        Model m = new Model(latest, echo, motion, land);
        publish(() -> model = m);
        doneFor = latest;
        c.prune();
    }

    interface Progress { void at(TreeMap<Long, Frame> got); }
    interface Log { void add(String text); }

    /** 同時抓好幾張，新的先抓；偶爾缺一張舊圖就略過。 */
    static TreeMap<Long, Frame> fetch(Cwa c, List<Long> want, int[] rows, Log log, Progress progress) throws Cwa.CwaError {
        long latest = want.get(want.size() - 1);
        TreeMap<Long, Frame> got = new TreeMap<>();
        ExecutorService pool = Executors.newFixedThreadPool(4);
        try {
            Map<Long, Future<Frame>> jobs = new LinkedHashMap<>();
            for (int i = want.size() - 1; i >= 0; i--) {
                long t = want.get(i);
                Callable<Frame> job = () -> c.frame(t, rows[0], rows[1]);
                jobs.put(t, pool.submit(job));
            }
            for (Map.Entry<Long, Future<Frame>> j : jobs.entrySet()) {
                try {
                    got.put(j.getKey(), j.getValue().get());
                    if (progress != null) progress.at(got);
                } catch (ExecutionException e) {
                    if (!(e.getCause() instanceof Cwa.CwaError)) throw new IllegalStateException(e.getCause());
                    if (j.getKey() == latest) throw (Cwa.CwaError) e.getCause();
                    log.add(Clock.format(j.getKey(), "MM/dd HH:mm") + " 的雷達圖抓不到，略過：" + e.getCause().getMessage());
                }
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new Cwa.CwaError("更新中斷");
        } finally {
            pool.shutdownNow();
        }
        return got;
    }

    private void show(TreeMap<Long, Frame> got, List<Frame> future, int[] rows) {
        List<Map<String, Object>> list = new ArrayList<>();
        Map<String, byte[]> pics = new HashMap<>();
        String tail = "-" + rows[0] + "-" + rows[1];
        for (Frame f : got.values()) add(list, pics, "o" + Clock.format(f.time, "yyyyMMddHHmm") + tail, f, "obs");
        for (Frame f : future)
            add(list, pics, "f" + Clock.format(got.lastKey(), "yyyyMMddHHmm") + "-" + Clock.format(f.time, "HHmm") + tail, f, "fcst");
        publish(() -> {
            frames = list;
            images = pics;
            bounds = Render.bounds(rows[0], rows[1] - rows[0]);
            band = rows;
        });
    }

    private void add(List<Map<String, Object>> list, Map<String, byte[]> pics, String id, Frame f, String kind) {
        byte[] old = image(id);
        pics.put(id, old != null ? old : Render.png(f));
        list.add(Json.of("id", id, "time", Clock.iso(f.time), "kind", kind));
    }
}

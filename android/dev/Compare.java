package io.github.humanchang.rain.core;

import java.io.*;
import java.nio.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;

/** 讀 compare.py 匯出的同一批輸入，用手機版核心算一次，把結果寫回去讓它比對。 */
public final class Compare {
    public static void main(String[] a) throws Exception {
        Path dir = Paths.get(a[0]);
        Map<String, Object> in = Json.map(Json.parse(new String(Files.readAllBytes(dir.resolve("in.json")), StandardCharsets.UTF_8)));
        int y0 = a.length > 1 ? Integer.parseInt(a[1]) : 0, y1 = a.length > 2 ? Integer.parseInt(a[2]) : Grid.NY;
        TreeMap<Long, Frame> got = new TreeMap<>();
        for (Object o : Json.list(in.get("times"))) {
            long t = (long) Json.num(o);
            float[] v = new float[Grid.NX * Grid.NY];
            ByteBuffer.wrap(Files.readAllBytes(dir.resolve(t + ".f32"))).order(ByteOrder.LITTLE_ENDIAN).asFloatBuffer().get(v);
            got.put(t, new Frame(t, 0, Grid.NY, v).crop(y0, y1));
        }
        List<Ground.Station> st = new ArrayList<>();
        for (Object o : Json.list(in.get("gauges"))) {
            Map<String, Object> g = Json.map(o);
            st.add(new Ground.Station((String) g.get("name"), Json.num(g.get("lon")), Json.num(g.get("lat")),
                    g.get("m10") == null ? null : Json.num(g.get("m10")), Json.num(g.get("h1"))));
        }
        long t0 = System.nanoTime();
        Motion m = Nowcast.estimate(Model.run(got));
        long t1 = System.nanoTime();
        Frame raw = got.get(got.lastKey()), c = Nowcast.clean(raw);
        List<Frame> future = Nowcast.advect(c, m, Service.FUTURE);
        long t2 = System.nanoTime();
        Model model = new Model(raw.time, new Echo(c, raw), m, Model.ground(got, new Cwa.Gauges((long) Json.num(in.get("gauge_time")), st)));
        Model blind = new Model(raw.time, model.echo, m, null);
        long now = (long) Json.num(in.get("now"));
        List<Object> out = new ArrayList<>(), dark = new ArrayList<>();
        for (Object o : Json.list(in.get("points"))) {
            List<Object> p = Json.list(o);
            out.add(new Forecast(model, now, Json.num(p.get(0)), Json.num(p.get(1))).toJson());
            dark.add(new Forecast(blind, now, Json.num(p.get(0)), Json.num(p.get(1))).p60);
        }
        long t3 = System.nanoTime();
        Files.write(dir.resolve("obs.png"), Render.png(raw));
        Files.write(dir.resolve("f60.png"), Render.png(future.get(5)));
        ByteBuffer b = ByteBuffer.allocate(future.get(8).v.length * 4).order(ByteOrder.LITTLE_ENDIAN);
        b.asFloatBuffer().put(future.get(8).v);
        Files.write(dir.resolve("f90.f32"), b.array());
        List<Object> u = new ArrayList<>(), v = new ArrayList<>(), q = new ArrayList<>();
        for (int k = 0; k < m.u.length; k++) { u.add(m.u[k]); v.add(m.v[k]); q.add(m.quality[k]); }
        Files.write(dir.resolve("out.json"), Json.write(Json.of("points", out, "dark", dark, "u", u, "v", v, "q", q,
                "ms", Arrays.asList((t1 - t0) / 1e6, (t2 - t1) / 1e6, (t3 - t2) / 1e6))).getBytes(StandardCharsets.UTF_8));
    }
}

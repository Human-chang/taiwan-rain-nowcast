package io.github.humanchang.rain.core;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/** 一次更新算出來的東西：移動場、回波統計、雨量站修正。 */
public final class Model {
    static final int MOTION_FRAMES = 5;
    public final long obs;
    public final Echo echo;
    public final Motion motion;
    public final Ground land;                       // null：雨量站資料中斷，只靠雷達

    public Model(long obs, Echo echo, Motion motion, Ground land) {
        this.obs = obs;
        this.echo = echo;
        this.motion = motion;
        this.land = land;
    }

    /** 最近幾張時間連續的圖；少於 3 張就沒辦法估移動。 */
    static List<Frame> run(TreeMap<Long, Frame> got) throws Cwa.CwaError {
        List<Frame> run = new ArrayList<>();
        long latest = got.lastKey();
        for (long t = latest; got.containsKey(t) && run.size() < MOTION_FRAMES; t -= 600) run.add(0, got.get(t));
        if (run.size() < 3) throw new Cwa.CwaError("最近的雷達圖有缺漏，暫時無法預測；稍後會自動再試。");
        return run;
    }

    static Ground ground(TreeMap<Long, Frame> got, Cwa.Gauges g) {
        List<Frame> hour = new ArrayList<>();
        for (Map.Entry<Long, Frame> e : got.entrySet())
            if (g.time - 3600 < e.getKey() && e.getKey() <= g.time) hour.add(Nowcast.clean(e.getValue()));
        return g.stations.size() < 50 || hour.size() < 3 ? null : new Ground(g.stations, hour, g.time);
    }
}

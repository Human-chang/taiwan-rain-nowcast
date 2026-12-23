package io.github.humanchang.rain.core;

import java.util.Arrays;

/** 一張回波圖 (dBZ)。手機上只下載需要的那幾列，所以記著從第幾列開始；第 0 列在最南邊。 */
public final class Frame {
    public final long time;                 // 觀測時間 (epoch 秒)
    public final int y0, ny;
    public final float[] v;

    public Frame(long time, int y0, int ny, float[] v) {
        if (v.length != ny * Grid.NX) throw new IllegalArgumentException("size");
        this.time = time;
        this.y0 = y0;
        this.ny = ny;
        this.v = v;
    }

    boolean covers(int from, int to) { return y0 <= from && to <= y0 + ny; }

    public Frame crop(int from, int to) {
        if (from == y0 && to == y0 + ny) return this;
        return new Frame(time, from, to - from,
                Arrays.copyOfRange(v, (from - y0) * Grid.NX, (to - y0) * Grid.NX));
    }
}

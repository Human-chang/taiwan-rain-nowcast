package io.github.humanchang.rain.core;

/** 雷達格點的座標換算，說明見電腦版 core/grid.py。x 向東、y 向北，都是整張圖的格號。 */
public final class Grid {
    private Grid() {}

    public static final int NX = 921, NY = 881;
    public static final double RES = 0.0125;
    static final double D_LON = 0.00822, D_LAT = -0.00185;      // TWD67 → WGS84
    public static final double LON0 = 115.0 + D_LON, LAT0 = 18.0 + D_LAT;
    public static final double KM_Y = 110.95 * RES;
    public static final float NODATA = -999f;

    public static double kmX(double lat) { return 111.32 * Math.cos(Math.toRadians(lat)) * RES; }
    public static double x(double lon) { return (lon - LON0) / RES; }
    public static double y(double lat) { return (lat - LAT0) / RES; }
    public static double lon(double x) { return LON0 + x * RES; }
    public static double lat(double y) { return LAT0 + y * RES; }

    public static boolean inside(double lon, double lat) {
        double x = x(lon), y = y(lat);
        return x >= 2 && x <= NX - 3 && y >= 2 && y <= NY - 3;
    }

    /** 最接近的整數；剛好一半時取偶數，跟 numpy 的 rint 相同。 */
    static int round(double v) { return (int) Math.rint(v); }
    static int clip(int v, int lo, int hi) { return v < lo ? lo : Math.min(v, hi); }
    static double clip(double v, double lo, double hi) { return v < lo ? lo : Math.min(v, hi); }
}

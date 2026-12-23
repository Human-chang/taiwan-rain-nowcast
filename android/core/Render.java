package io.github.humanchang.rain.core;

import java.io.ByteArrayOutputStream;
import java.util.zip.CRC32;
import java.util.zip.Deflater;

/** 回波格點 → 可以直接疊在網路地圖上的 PNG (麥卡托投影、氣象署配色)，跟電腦版 core/render.py 相同。 */
public final class Render {
    private Render() {}

    static final String[] COLORS = ("00FFFF 00ECFF 00DAFF 00C8FF 00B6FF 00A3FF 0091FF 007FFF 006DFF 005BFF 0048FF 0036FF 0024FF 0012FF 0000FF "
            + "00FF00 00F400 00E900 00DE00 00D300 00C800 00BE00 00B400 00AA00 00A000 009600 33AB00 66C000 99D500 CCEA00 "
            + "FFFF00 FFF400 FFE900 FFDE00 FFD300 FFC800 FFB800 FFA800 FF9800 FF8800 FF7800 FF6000 FF4800 FF3000 FF1800 "
            + "FF0000 F40000 E90000 DE0000 D30000 C80000 BE0000 B40000 AA0000 A00000 960000 AB0033 C00066 D50099 EA00CC "
            + "FF00FF EA00FF D500FF C000FF AB00FF 9600FF").split(" ");
    private static final int EMPTY = 66, UNSEEN = 67;

    /** 圖的外緣 {南, 西, 北, 東}。 */
    static double[] bounds(int y0, int ny) {
        double h = Grid.RES / 2;
        return new double[] {Grid.lat(y0) - h, Grid.lon(0) - h, Grid.lat(y0 + ny - 1) + h, Grid.lon(Grid.NX - 1) + h};
    }

    private static double merc(double lat) { return Math.log(Math.tan(Math.PI / 4 + Math.toRadians(lat) / 2)); }

    public static byte[] png(Frame f) {
        double[] b = bounds(f.y0, f.ny);
        double north = merc(b[2]), south = merc(b[0]);
        int h = Grid.round(f.ny * 1.09), w = Grid.NX;
        byte[] body = new byte[h * (w + 1)];                // 每列前面一個 0：不做濾波
        for (int r = 0; r < h; r++) {
            double m = north + (south - north) * (2 * r + 1) / (2 * h);
            double lat = Math.toDegrees(2 * Math.atan(Math.exp(m)) - Math.PI / 2);
            int y = Grid.clip(Grid.round(Grid.y(lat)) - f.y0, 0, f.ny - 1);
            for (int x = 0; x < w; x++) {
                float v = f.v[y * w + x];
                body[r * (w + 1) + 1 + x] = (byte) (v >= 1 ? Math.min((int) v, 65) : v < -500 ? UNSEEN : EMPTY);
            }
        }
        byte[] plte = new byte[68 * 3], trns = new byte[68];
        for (int i = 0; i < 68; i++) {
            int c = Integer.parseInt(i < 66 ? COLORS[i] : i == EMPTY ? "000000" : "7A756C", 16);
            plte[i * 3] = (byte) (c >> 16);
            plte[i * 3 + 1] = (byte) (c >> 8);
            plte[i * 3 + 2] = (byte) c;
            trns[i] = (byte) (i < 66 ? 255 : i == EMPTY ? 0 : 70);
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream(80_000);
        byte[] head = {(byte) 0x89, 'P', 'N', 'G', 13, 10, 26, 10};
        out.write(head, 0, 8);
        byte[] ihdr = {0, 0, (byte) (w >> 8), (byte) w, 0, 0, (byte) (h >> 8), (byte) h, 8, 3, 0, 0, 0};
        chunk(out, "IHDR", ihdr, 13);
        chunk(out, "PLTE", plte, plte.length);
        chunk(out, "tRNS", trns, trns.length);
        byte[] z = deflate(body);
        chunk(out, "IDAT", z, z.length);
        chunk(out, "IEND", new byte[0], 0);
        return out.toByteArray();
    }

    static byte[] deflate(byte[] data) {
        Deflater d = new Deflater(6);
        d.setInput(data);
        d.finish();
        ByteArrayOutputStream out = new ByteArrayOutputStream(80_000);
        byte[] buf = new byte[16384];
        while (!d.finished()) out.write(buf, 0, d.deflate(buf));
        d.end();
        return out.toByteArray();
    }

    private static void chunk(ByteArrayOutputStream out, String tag, byte[] data, int n) {
        int32(out, n);
        byte[] t = {(byte) tag.charAt(0), (byte) tag.charAt(1), (byte) tag.charAt(2), (byte) tag.charAt(3)};
        CRC32 crc = new CRC32();
        crc.update(t);
        crc.update(data, 0, n);
        out.write(t, 0, 4);
        out.write(data, 0, n);
        int32(out, (int) crc.getValue());
    }

    private static void int32(ByteArrayOutputStream out, int v) {
        for (int s = 24; s >= 0; s -= 8) out.write(v >>> s);
    }
}

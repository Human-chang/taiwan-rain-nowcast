package io.github.humanchang.rain.core;

import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;

/** 時間一律用 epoch 秒，顯示用臺灣時間。 */
public final class Clock {
    private Clock() {}
    private static final ZoneOffset TZ = ZoneOffset.ofHours(8);

    public static long now() { return System.currentTimeMillis() / 1000; }
    static OffsetDateTime at(long t) { return Instant.ofEpochSecond(t).atOffset(TZ); }
    public static String iso(long t) { return at(t).format(DateTimeFormatter.ISO_OFFSET_DATE_TIME); }
    static long parse(String s) { return OffsetDateTime.parse(s).toEpochSecond(); }
    public static String format(long t, String pattern) { return at(t).format(DateTimeFormatter.ofPattern(pattern)); }
    public static String hm(long t) { return format(t, "HH:mm"); }
}

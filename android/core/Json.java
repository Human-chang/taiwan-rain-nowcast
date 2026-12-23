package io.github.humanchang.rain.core;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** 很小的 JSON 讀寫，讓核心在電腦和手機上都能跑，不必加函式庫。 */
public final class Json {
    private final String s;
    private int i;

    private Json(String s) { this.s = s; }

    /** 物件是 Map、陣列是 List、數字是 Double。格式不對丟 IllegalArgumentException。 */
    public static Object parse(String text) {
        Json p = new Json(text);
        Object v = p.value(0);
        p.space();
        if (p.i != p.s.length()) throw p.bad();
        return v;
    }

    @SuppressWarnings("unchecked")
    public static Map<String, Object> map(Object o) {
        if (!(o instanceof Map)) throw new IllegalArgumentException("不是物件");
        return (Map<String, Object>) o;
    }

    @SuppressWarnings("unchecked")
    public static List<Object> list(Object o) {
        if (!(o instanceof List)) throw new IllegalArgumentException("不是陣列");
        return (List<Object>) o;
    }

    public static double num(Object o) {
        double v = o instanceof Number ? ((Number) o).doubleValue() : Double.parseDouble(String.valueOf(o));
        if (Double.isNaN(v) || Double.isInfinite(v)) throw new IllegalArgumentException("不是數字");
        return v;
    }

    /** of("鍵", 值, "鍵", 值…) */
    public static Map<String, Object> of(Object... kv) {
        Map<String, Object> m = new LinkedHashMap<>();
        for (int k = 0; k < kv.length; k += 2) m.put((String) kv[k], kv[k + 1]);
        return m;
    }

    private IllegalArgumentException bad() { return new IllegalArgumentException("JSON 格式不對（第 " + i + " 字）"); }
    private void space() { while (i < s.length() && " \t\r\n\uFEFF".indexOf(s.charAt(i)) >= 0) i++; }
    private char peek() { space(); if (i >= s.length()) throw bad(); return s.charAt(i); }
    private void need(char c) { if (peek() != c) throw bad(); i++; }

    private Object value(int depth) {
        if (depth > 60) throw bad();
        char c = peek();
        if (c == '{') {
            Map<String, Object> m = new LinkedHashMap<>();
            i++;
            if (peek() == '}') { i++; return m; }
            while (true) {
                if (peek() != '"') throw bad();
                String k = string();
                need(':');
                m.put(k, value(depth + 1));
                if (peek() == ',') { i++; continue; }
                need('}');
                return m;
            }
        }
        if (c == '[') {
            List<Object> a = new ArrayList<>();
            i++;
            if (peek() == ']') { i++; return a; }
            while (true) {
                a.add(value(depth + 1));
                if (peek() == ',') { i++; continue; }
                need(']');
                return a;
            }
        }
        if (c == '"') return string();
        if (s.startsWith("true", i)) { i += 4; return true; }
        if (s.startsWith("false", i)) { i += 5; return false; }
        if (s.startsWith("null", i)) { i += 4; return null; }
        int from = i;
        while (i < s.length() && "+-.eE0123456789".indexOf(s.charAt(i)) >= 0) i++;
        if (from == i) throw bad();
        try { return Double.valueOf(s.substring(from, i)); } catch (NumberFormatException e) { throw bad(); }
    }

    private String string() {
        StringBuilder b = new StringBuilder();
        for (i++; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '"') { i++; return b.toString(); }
            if (c != '\\') { b.append(c); continue; }
            if (++i >= s.length()) throw bad();
            c = s.charAt(i);
            int k = "nrtbf".indexOf(c);
            if (k >= 0) b.append("\n\r\t\b\f".charAt(k));
            else if (c == 'u') {
                if (i + 4 >= s.length()) throw bad();
                try { b.append((char) Integer.parseInt(s.substring(i + 1, i + 5), 16)); }
                catch (NumberFormatException e) { throw bad(); }
                i += 4;
            } else b.append(c);
        }
        throw bad();
    }

    public static String write(Object o) {
        StringBuilder b = new StringBuilder();
        write(o, b);
        return b.toString();
    }

    private static void write(Object o, StringBuilder b) {
        if (o == null) b.append("null");
        else if (o instanceof Map) {
            b.append('{');
            String sep = "";
            for (Map.Entry<?, ?> e : ((Map<?, ?>) o).entrySet()) {
                b.append(sep);
                write(String.valueOf(e.getKey()), b);
                b.append(':');
                write(e.getValue(), b);
                sep = ",";
            }
            b.append('}');
        } else if (o instanceof Iterable) {
            b.append('[');
            String sep = "";
            for (Object v : (Iterable<?>) o) { b.append(sep); write(v, b); sep = ","; }
            b.append(']');
        } else if (o instanceof Double || o instanceof Float) {
            double d = ((Number) o).doubleValue();
            if (Double.isNaN(d) || Double.isInfinite(d)) b.append("null");
            else if (d == Math.rint(d) && Math.abs(d) < 1e15) b.append((long) d);
            else b.append(d);
        } else if (o instanceof Number || o instanceof Boolean) b.append(o);
        else {
            b.append('"');
            String t = String.valueOf(o);
            for (int k = 0; k < t.length(); k++) {
                char c = t.charAt(k);
                if (c == '"' || c == '\\') b.append('\\').append(c);
                else if (c < 32 || c == '\u2028' || c == '\u2029') b.append(String.format("\\u%04x", (int) c));
                else b.append(c);
            }
            b.append('"');
        }
    }
}

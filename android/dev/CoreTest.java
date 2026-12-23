package io.github.humanchang.rain.core;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.*;

/** 手機版才有的部分：提醒判斷、設定檢查、只下載一段。計算結果由 compare.py 核對。給授權碼檔時會加測真的下載。 */
public final class CoreTest {
    static int done, failed;

    static void check(String name, boolean ok) {
        done++;
        if (!ok) { failed++; System.out.println("  不符  " + name); }
    }

    public static void main(String[] a) throws Exception {
        long t = 1_800_000_000L;
        // 提醒：一陣雨只提醒一次，雨過了再來才會再提醒
        Map<String, Object> s = Json.of("armed", true, "at", 0);
        check("還沒到門檻不提醒", !Alerts.decide(s, false, 0.2, 0.3, t));
        check("到門檻要提醒", Alerts.decide(s, false, 0.5, 0.3, t));
        check("同一陣雨不再提醒", !Alerts.decide(s, false, 0.6, 0.3, t + 900));
        check("小幅下降再上升不提醒", !Alerts.decide(s, false, 0.2, 0.3, t + 1800) && !Alerts.decide(s, false, 0.5, 0.3, t + 2700));
        check("正在下雨不提醒", !Alerts.decide(s, true, 0.9, 0.3, t + 3600));
        check("雨停後機率還高，不提醒", !Alerts.decide(s, false, 0.5, 0.3, t + 4500));
        check("機率降到一半以下，之後再來要提醒", !Alerts.decide(s, false, 0.1, 0.3, t + 5400) && Alerts.decide(s, false, 0.4, 0.3, t + 6300));
        check("一直很高，三小時後再提醒一次", !Alerts.decide(s, false, 0.5, 0.3, t + 6300 + 3 * 3600 - 1) && Alerts.decide(s, false, 0.5, 0.3, t + 6300 + 3 * 3600));
        check("狀態存檔再讀回來還能用", !Alerts.decide(Json.map(Json.parse(Json.write(s))), false, 0.5, 0.3, t + 6300 + 3 * 3600 + 60));

        // 設定
        File dir = Files.createTempDirectory("rain").toFile(), f = new File(dir, "config.json");
        Config c = new Config(f);
        check("預設不提醒", c.alertPlaces().isEmpty());
        c.update("{\"places\":[{\"id\":\"a\",\"name\":\"甲\",\"lat\":24,\"lon\":121},{\"id\":\"b\",\"name\":\"乙\",\"lat\":10,\"lon\":121}],\"evil\":1,"
                + "\"alert\":{\"ids\":[\"a\",\"b\",\"gone\"],\"min\":500,\"from\":22,\"to\":6}}");
        c = new Config(f);
        check("存檔再讀", c.places().size() == 2 && !c.json().contains("evil"));
        check("只提醒存在、而且在雷達範圍內的位置", c.alertPlaces().size() == 1);
        check("門檻有上限", c.alertMin() == 0.9);
        check("時段跨過午夜", c.alertHour(23) && c.alertHour(5) && !c.alertHour(6) && !c.alertHour(12));
        c.update("{\"alert\":{\"ids\":[],\"min\":30,\"from\":7,\"to\":22}}");
        check("時段不跨午夜", c.alertHour(7) && c.alertHour(21) && !c.alertHour(22) && !c.alertHour(3));
        for (String bad : new String[] {"{", "[]", "{\"places\":[{\"lat\":999,\"lon\":1}]}", "{\"opacity\":\"x\"}", "{\"alert\":{}}"})
            try { c.update(bad); check("要拒絕 " + bad, false); } catch (RuntimeException e) { check("拒絕", true); }
        Files.write(f.toPath(), "壞掉".getBytes(StandardCharsets.UTF_8));
        check("設定檔壞掉時用預設值並留下原檔", new Config(f).places().isEmpty() && new File(f + ".bad").exists());

        // 讀數字與 JSON
        String[][] nums = {{"-9.900E+01", "-99"}, {"2.3500E+01", "23.5"}, {"0.000E+00", "0"}, {"+1.25", "1.25"}, {"7E-1", "0.7"}};
        for (String[] n : nums) check("數字 " + n[0], Math.abs(Cwa.number(n[0].getBytes(), 0, n[0].length()) - Float.parseFloat(n[1])) < 1e-6);
        for (String n : new String[] {"abc", "", "1.2x", "--1"}) check("不是數字 " + n, Float.isNaN(Cwa.number(n.getBytes(), 0, n.length())));
        Object j = Json.parse("{\"a\":[1,2.5,null,true,\"\\u96e8\\n\\\"\"]}");
        check("JSON 來回", j.equals(Json.parse(Json.write(j))) && Json.list(Json.map(j).get("a")).get(4).equals("雨\n\""));
        check("找授權碼", "CWA-00000000-0000-0000-0000-000000000000".equals(Cwa.findKey("我的碼：CWA-00000000-0000-0000-0000-000000000000\n")) && Cwa.findKey("CWA-123") == null);
        check("沒有網路的地方不該連網：範圍", Service.around(c.places(), 96)[0] == Grid.round(Grid.y(24)) - 96);

        if (a.length > 0) {                          // 真的下載：只抓一段，要跟整張圖的同一段相同
            Cwa w = new Cwa(Cwa.findKey(new String(Files.readAllBytes(new File(a[0]).toPath()), StandardCharsets.UTF_8)), new File(dir, "x"));
            List<Long> times = w.times(60);
            long last = times.get(times.size() - 1);
            Frame all = w.frame(last, 0, Grid.NY);
            long whole = w.received;
            Cwa w2 = new Cwa(Cwa.findKey(new String(Files.readAllBytes(new File(a[0]).toPath()), StandardCharsets.UTF_8)), new File(dir, "y"));
            Frame part = w2.frame(last, 300, 493), again = w2.frame(last, 310, 400);
            int diff = 0, rain = 0;
            for (int i = 0; i < part.v.length; i++) {
                if (part.v[i] != all.v[300 * Grid.NX + i]) diff++;
                if (part.v[i] >= 20) rain++;
            }
            check("只抓一段跟整張相同", diff == 0);
            float worst = 0;
            for (int i = 0; i < again.v.length; i++) worst = Math.max(worst, Math.abs(again.v[i] - all.v[310 * Grid.NX + i]));
            check("從暫存讀回來相同", worst < 0.006);
            System.out.printf("  下載：整張 %.1f MB，一段 %.1f MB（其中 20 dBZ 以上 %d 格），暫存 %d KB%n", whole / 1e6, w2.received / 1e6, rain, new File(dir, "y").listFiles()[0].length() / 1024);
            try { new Cwa("CWA-00000000-0000-0000-0000-000000000000", dir).times(60); check("錯的授權碼要被拒絕", false); }
            catch (Cwa.CwaError e) { check("錯的授權碼訊息", e.getMessage().contains("不接受這組授權碼")); }
        }
        System.out.println(failed == 0 ? done + " 項全部通過" : failed + " 項不符");
        System.exit(failed == 0 ? 0 : 1);
    }
}

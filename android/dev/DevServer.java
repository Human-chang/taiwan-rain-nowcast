package io.github.humanchang.rain.core;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.*;
import java.net.InetSocketAddress;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.Executors;

/** 在電腦上用手機版核心開同一份網頁，方便看手機版面。只聽 127.0.0.1。參數：專案資料夾 埠號 資料夾 [metered] */
public final class DevServer {
    static volatile String state = "{}";

    public static void main(String[] a) throws Exception {
        Path web = Paths.get(a[0], "web").toAbsolutePath().normalize();
        File data = new File(a[2]);
        data.mkdirs();
        boolean metered = a.length > 3;
        String key = Cwa.findKey(new String(Files.readAllBytes(Paths.get(a[0], "授權碼.txt")), StandardCharsets.UTF_8));
        Config config = new Config(new File(data, "config.json"));
        Alerts alerts = new Alerts(new File(data, "alerts.json"));
        Service service = new Service(config, new Service.Host() {
            public boolean metered() { return metered; }
            public void changed(String s) { state = s; }
            public void log(String t) { System.out.println(t); }
        });
        Cwa cwa = new Cwa(key, new File(data, "cache"));
        service.setClient(cwa);
        service.start();
        Api api = new Api(config, service);
        HttpServer s = HttpServer.create(new InetSocketAddress("127.0.0.1", Integer.parseInt(a[1])), 0);
        s.setExecutor(Executors.newFixedThreadPool(8));
        s.createContext("/", x -> {
            String path = x.getRequestURI().getPath();
            Map<String, String> q = new HashMap<>();
            String raw = x.getRequestURI().getRawQuery();
            if (raw != null) for (String kv : raw.split("&")) {
                String[] p = kv.split("=", 2);
                q.put(p[0], URLDecoder.decode(p[1], "UTF-8"));
            }
            String body = new String(Cwa.readAll(x.getRequestBody()), StandardCharsets.UTF_8);
            if (path.equals("/dev/state")) { send(x, 200, "application/json", state.getBytes(StandardCharsets.UTF_8)); return; }
            if (path.equals("/dev/alert")) {
                List<Object> out = new ArrayList<>();
                for (Alerts.Notice n : alerts.check(config, cwa, Clock.now())) out.add(n.title + "｜" + n.text);
                send(x, 200, "application/json", Json.write(Json.of("notices", out, "last", alerts.last())).getBytes(StandardCharsets.UTF_8));
                return;
            }
            if (path.equals("/dev/status")) {
                send(x, 200, "application/json", Json.write(Json.of("key", true, "notify", true, "battery", false, "last", alerts.last())).getBytes(StandardCharsets.UTF_8));
                return;
            }
            Api.Reply r = x.getRequestMethod().equals("POST") ? api.post(path, body) : api.get(path, q);
            if (r != null) { send(x, r.status, r.type, r.body); return; }
            Path f = web.resolve(path.equals("/") ? "index.html" : path.substring(1)).normalize();
            if (!f.startsWith(web) || !Files.isRegularFile(f)) { send(x, 404, "text/plain", new byte[0]); return; }
            byte[] b = Files.readAllBytes(f);
            String n = f.getFileName().toString();
            if (n.equals("index.html")) b = new String(b, StandardCharsets.UTF_8).replace("<script src=\"vendor", SHIM + "<script src=\"vendor").getBytes(StandardCharsets.UTF_8);
            send(x, 200, n.endsWith(".js") ? "text/javascript; charset=utf-8" : n.endsWith(".css") ? "text/css; charset=utf-8"
                    : n.endsWith(".svg") ? "image/svg+xml" : n.endsWith(".png") ? "image/png" : "text/html; charset=utf-8", b);
        });
        s.start();
        System.out.println("http://127.0.0.1:" + a[1]);
    }

    /** 假裝成手機程式提供的介面。 */
    static final String SHIM = "<script>(()=>{const x=(m,u,b)=>{const r=new XMLHttpRequest();r.open(m,u,false);r.send(b);return r};let old='';"
            + "window.RainPhone={post:(u,b)=>{const r=x('POST',u,b);return JSON.stringify({status:r.status,body:r.responseText})},"
            + "status:()=>x('GET','/dev/status').responseText,setKey:t=>/[A-Z]{2,5}-[0-9A-Fa-f-]{36}/.test(t),dark(){},allowAlerts(){},testAlert(){},"
            + "locate:()=>setTimeout(()=>phoneLocation({lat:24.05,lon:120.70,accuracy:30}),300),"
            + "ready:()=>setInterval(async()=>{const t=await(await fetch('/dev/state')).text();if(t!==old&&t!=='{}'){old=t;phoneState(JSON.parse(t))}},400)}})()</script>";

    static void send(HttpExchange x, int code, String type, byte[] b) throws IOException {
        x.getResponseHeaders().set("Content-Type", type);
        x.getResponseHeaders().set("Cache-Control", "no-store");
        x.sendResponseHeaders(code, b.length == 0 ? -1 : b.length);
        try (OutputStream o = x.getResponseBody()) { o.write(b); }
    }
}

package io.github.humanchang.rain;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.SystemClock;
import android.provider.Settings;
import android.view.View;
import android.webkit.JavascriptInterface;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import io.github.humanchang.rain.core.Api;
import io.github.humanchang.rain.core.Json;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.HashMap;
import java.util.Map;

/** 唯一的畫面：用網頁元件顯示跟電腦版同一份網頁，資料由程式直接供應，不開任何連接埠。 */
public final class MainActivity extends Activity {
    private static final String HOST = "appassets.androidplatform.net";     // Google 保留給程式內建網頁用的網域
    private static final int ASK_LOCATION = 1, ASK_NOTIFY = 2;

    private App app;
    private WebView web;
    private boolean ready;
    private String place;                           // 從通知點進來時要顯示的位置
    private long asked;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        app = (App) getApplication();
        place = getIntent().getStringExtra("place");
        web = new WebView(this);
        web.setBackgroundColor(getColor(R.color.chrome));
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setGeolocationEnabled(false);             // 定位走 Locator，不走網頁
        s.setUserAgentString(s.getUserAgentString() + " WingLightRain/0.2");
        web.addJavascriptInterface(new Bridge(), "RainPhone");
        web.setWebViewClient(new Client());
        setContentView(web);
        web.loadUrl("https://" + HOST + "/index.html");
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        place = intent.getStringExtra("place");
        openPlace();
    }

    @Override
    protected void onStart() {
        super.onStart();
        app.screen = this;
        app.service.start();
    }

    @Override
    protected void onResume() {
        super.onResume();
        web.onResume();
        push();
        call("phoneResume()");                      // 權限可能剛改過
    }

    @Override
    protected void onPause() {
        web.onPause();
        super.onPause();
    }

    @Override
    protected void onStop() {
        if (app.screen == this) {
            app.screen = null;
            app.service.stop();                     // 沒在看就不更新，提醒由 AlertJob 負責
        }
        super.onStop();
    }

    @Override
    protected void onDestroy() {
        ready = false;
        web.destroy();
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        if (!ready) { super.onBackPressed(); return; }
        web.evaluateJavascript("phoneBack()", r -> { if (!"true".equals(r)) moveTaskToBack(true); });
    }

    // ---- 程式 → 網頁 ----
    private void call(String script) { runOnUiThread(() -> { if (ready) web.evaluateJavascript(script, null); }); }

    void push() {
        String s = app.state;
        if (s != null) call("phoneState(" + s + ")");
    }

    private void openPlace() {
        if (place == null || !ready) return;
        call("phoneOpen(" + Json.write(place) + ")");
        place = null;
    }

    private void answer(Object... kv) { call("phoneLocation(" + Json.write(Json.of(kv)) + ")"); }

    // ---- 網頁 → 程式 (在另一條執行緒) ----
    public final class Bridge {
        @JavascriptInterface
        public String post(String path, String body) {
            Api.Reply r = app.api.post(path, body);
            app.schedule();
            return Json.write(Json.of("status", r.status, "body", new String(r.body, java.nio.charset.StandardCharsets.UTF_8)));
        }

        @JavascriptInterface
        public String status() {
            return Json.write(Json.of("key", app.cwa != null, "notify", app.canNotify(), "battery", app.batteryFree(), "last", app.alerts.last()));
        }

        @JavascriptInterface
        public boolean setKey(String text) { return app.setKey(text); }

        @JavascriptInterface
        public void ready() {
            runOnUiThread(() -> {
                ready = true;
                push();
                openPlace();
            });
        }

        @JavascriptInterface
        public void dark(boolean dark) { runOnUiThread(() -> bars(dark)); }

        @JavascriptInterface
        public void allowAlerts() { runOnUiThread(MainActivity.this::askNotify); }

        @JavascriptInterface
        public void testAlert() {
            if (app.canNotify()) app.notify("", "測試：這就是下雨提醒", "看得到這則通知，就代表權限設定好了。");
            else allowAlerts();
        }

        @JavascriptInterface
        public void locate() { runOnUiThread(MainActivity.this::askLocation); }
    }

    @SuppressWarnings("deprecation")
    private void bars(boolean dark) {
        getWindow().setStatusBarColor(dark ? 0xFF141312 : 0xFFEEECE8);
        getWindow().setNavigationBarColor(dark ? 0xFF1C1B1A : 0xFFF6F5F3);
        getWindow().getDecorView().setSystemUiVisibility(dark ? 0
                : View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
    }

    // ---- 權限 ----
    private boolean has(String permission) { return checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED; }

    private void askLocation() {
        if (has(Manifest.permission.ACCESS_COARSE_LOCATION) || has(Manifest.permission.ACCESS_FINE_LOCATION)) locate();
        else requestPermissions(new String[] {Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION}, ASK_LOCATION);
    }

    private void locate() {
        Locator.once(this, has(Manifest.permission.ACCESS_FINE_LOCATION), l -> {
            if (l == null) answer("error", "偵測不到目前位置。請確認手機的定位已開啟，或直接點地圖。");
            else answer("lat", l.getLatitude(), "lon", l.getLongitude(), "accuracy", (double) l.getAccuracy());
        });
    }

    private void askNotify() {
        if (app.canNotify()) { askBattery(); return; }
        asked = SystemClock.elapsedRealtime();
        if (Build.VERSION.SDK_INT >= 33 && !has(Manifest.permission.POST_NOTIFICATIONS))
            requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, ASK_NOTIFY);
        else notifySettings();
    }

    private void notifySettings() {
        open(new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName()));
    }

    @SuppressLint("BatteryLife")
    private void askBattery() {
        if (app.batteryFree()) return;
        if (!open(new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:" + getPackageName()))))
            open(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] names, int[] results) {
        if (code == ASK_LOCATION) {
            if (has(Manifest.permission.ACCESS_COARSE_LOCATION) || has(Manifest.permission.ACCESS_FINE_LOCATION)) locate();
            else answer("error", "沒有位置權限。請到手機「設定 → 應用程式 → 下雨預測 → 權限」允許位置，或直接點地圖。");
        } else if (code == ASK_NOTIFY) {
            if (app.canNotify()) askBattery();
            else if (SystemClock.elapsedRealtime() - asked < 500) notifySettings();     // 之前拒絕過，系統不再詢問
        }
    }

    private boolean open(Intent i) {
        try {
            startActivity(i);
            return true;
        } catch (ActivityNotFoundException | SecurityException e) {
            return false;
        }
    }

    // ---- 網頁檔案與資料 ----
    private final class Client extends WebViewClient {
        @Override
        public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest q) {
            Uri u = q.getUrl();
            String host = String.valueOf(u.getHost()), path = String.valueOf(u.getPath());
            if (!host.equals(HOST)) {               // 除了地圖底圖，網頁不連任何地方
                boolean tile = "https".equals(u.getScheme()) && (host.equals("tile.openstreetmap.org") || host.equals("wmts.nlsc.gov.tw"));
                return tile ? null : reply(403, "Forbidden", "text/plain", new ByteArrayInputStream(new byte[0]));
            }
            Map<String, String> args = new HashMap<>();
            for (String k : u.getQueryParameterNames()) args.put(k, u.getQueryParameter(k));
            Api.Reply r = app.api.get(path, args);
            if (r != null) return reply(r.status, r.status == 200 ? "OK" : "Error", r.type, new ByteArrayInputStream(r.body));
            try {
                return reply(200, "OK", type(path), getAssets().open("web" + path));
            } catch (IOException e) {
                return reply(404, "Not Found", "text/plain", new ByteArrayInputStream(new byte[0]));
            }
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest q) {
            Uri u = q.getUrl();
            if (HOST.equals(u.getHost())) return false;
            if ("https".equals(u.getScheme())) open(new Intent(Intent.ACTION_VIEW, u));     // 外部連結用瀏覽器開
            return true;
        }

        @Override
        public boolean onRenderProcessGone(WebView v, RenderProcessGoneDetail d) {
            ready = false;                          // 系統記憶體不足時會收掉網頁元件，重開畫面就好
            recreate();
            return true;
        }
    }

    private static WebResourceResponse reply(int status, String reason, String type, InputStream body) {
        Map<String, String> h = new HashMap<>();
        h.put("Cache-Control", "no-store");
        return new WebResourceResponse(type, type.startsWith("image/png") ? null : "utf-8", status, reason, h, body);
    }

    private static String type(String path) {
        return path.endsWith(".html") ? "text/html" : path.endsWith(".js") ? "text/javascript" : path.endsWith(".css") ? "text/css"
                : path.endsWith(".svg") ? "image/svg+xml" : path.endsWith(".png") ? "image/png" : "text/plain";
    }
}

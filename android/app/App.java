package io.github.humanchang.rain;

import android.Manifest;
import android.app.Application;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.job.JobInfo;
import android.app.job.JobScheduler;
import android.content.ComponentName;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.net.ConnectivityManager;
import android.os.Build;
import android.os.PowerManager;
import android.util.Log;

import io.github.humanchang.rain.core.Alerts;
import io.github.humanchang.rain.core.Api;
import io.github.humanchang.rain.core.Config;
import io.github.humanchang.rain.core.Cwa;
import io.github.humanchang.rain.core.Service;

import java.io.File;

/** 整個程式共用的東西。畫面和背景檢查都從這裡拿。 */
public final class App extends Application {
    private static final int JOB = 1;
    private static final String CHANNEL = "rain", KEY = "key";

    Config config;
    Alerts alerts;
    Service service;
    Api api;
    volatile Cwa cwa;                               // 還沒輸入授權碼時是 null
    volatile MainActivity screen;
    volatile String state;

    @Override
    public void onCreate() {
        super.onCreate();
        config = new Config(new File(getFilesDir(), "config.json"));
        alerts = new Alerts(new File(getFilesDir(), "alerts.json"));
        service = new Service(config, new Service.Host() {
            @Override public boolean metered() {
                return getSystemService(ConnectivityManager.class).isActiveNetworkMetered();
            }
            @Override public void changed(String s) {
                state = s;
                MainActivity a = screen;
                if (a != null) a.push();
            }
            @Override public void log(String text) { Log.i("rain", text); }
        });
        api = new Api(config, service);
        NotificationChannel c = new NotificationChannel(CHANNEL, "下雨提醒", NotificationManager.IMPORTANCE_HIGH);
        c.setDescription("你存的位置快下雨時通知");
        getSystemService(NotificationManager.class).createNotificationChannel(c);
        String key = secrets().getString(KEY, null);
        if (key != null) use(key);
        schedule();
    }

    // ---- 授權碼：只存在程式自己的資料夾 ----
    private SharedPreferences secrets() { return getSharedPreferences("secret", MODE_PRIVATE); }

    boolean setKey(String text) {
        String key = Cwa.findKey(text);
        if (key == null) return false;
        secrets().edit().putString(KEY, key).apply();
        use(key);
        return true;
    }

    private void use(String key) {
        cwa = new Cwa(key, new File(getCacheDir(), "radar"));
        service.setClient(cwa);
    }

    // ---- 下雨提醒 ----
    /** 有位置要提醒才排定時檢查；15 分鐘是 Android 允許的最短間隔。 */
    void schedule() {
        JobScheduler js = getSystemService(JobScheduler.class);
        if (config.alertPlaces().isEmpty()) { js.cancel(JOB); return; }
        if (js.getPendingJob(JOB) != null) return;
        js.schedule(new JobInfo.Builder(JOB, new ComponentName(this, AlertJob.class))
                .setPeriodic(15 * 60_000L).setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPersisted(true).build());
    }

    boolean canNotify() {
        return getSystemService(NotificationManager.class).areNotificationsEnabled() && (Build.VERSION.SDK_INT < 33
                || checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED);
    }

    boolean batteryFree() { return getSystemService(PowerManager.class).isIgnoringBatteryOptimizations(getPackageName()); }

    void notify(String id, String title, String text) {
        if (!canNotify()) return;
        Intent open = new Intent(this, MainActivity.class).putExtra("place", id);
        PendingIntent tap = PendingIntent.getActivity(this, id.hashCode(), open,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        getSystemService(NotificationManager.class).notify(id, 1, new Notification.Builder(this, CHANNEL)
                .setSmallIcon(R.drawable.ic_stat).setColor(getColor(R.color.icon))
                .setContentTitle(title).setContentText(text).setStyle(new Notification.BigTextStyle().bigText(text))
                .setContentIntent(tap).setAutoCancel(true)
                .setTimeoutAfter(90 * 60_000L)              // 過時的提醒自己消失
                .build());
    }
}

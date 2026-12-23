package io.github.humanchang.rain;

import android.annotation.SuppressLint;
import android.content.Context;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;

import java.util.List;

/** 問一次目前位置：先等到誤差 100 公尺內的；8 秒後有什麼用什麼，15 秒都沒有就放棄。 */
final class Locator implements LocationListener {
    interface Done { void at(Location l); }

    private final LocationManager lm;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Done done;
    private Location best;
    private boolean over;

    @SuppressLint("MissingPermission")
    static void once(Context c, boolean fine, Done done) {
        Locator l = new Locator(c.getSystemService(LocationManager.class), done);
        List<String> on = l.lm.getProviders(true);
        boolean any = false;
        for (String p : on) {
            if (p.equals(LocationManager.PASSIVE_PROVIDER) || p.equals(LocationManager.GPS_PROVIDER) && !fine) continue;
            try {
                l.lm.requestLocationUpdates(p, 0, 0, l, Looper.getMainLooper());
                any = true;
            } catch (SecurityException | IllegalArgumentException e) { /* 這種定位方式不能用，試下一種 */ }
        }
        if (!any) { l.finish(); return; }
        l.handler.postDelayed(() -> { if (l.best != null) l.finish(); }, 8_000);
        l.handler.postDelayed(l::finish, 15_000);
    }

    private Locator(LocationManager lm, Done done) {
        this.lm = lm;
        this.done = done;
    }

    @Override
    public void onLocationChanged(Location l) {
        if (best == null || l.getAccuracy() < best.getAccuracy()) best = l;
        if (best.getAccuracy() <= 100) finish();
    }

    private void finish() {
        if (over) return;
        over = true;
        handler.removeCallbacksAndMessages(null);
        lm.removeUpdates(this);
        done.at(best);
    }

    // 舊版 Android 一定要有這三個，不然會當掉
    @Override public void onStatusChanged(String provider, int status, Bundle extras) {}
    @Override public void onProviderEnabled(String provider) {}
    @Override public void onProviderDisabled(String provider) {}
}

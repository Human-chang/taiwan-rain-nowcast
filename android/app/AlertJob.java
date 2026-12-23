package io.github.humanchang.rain;

import android.app.job.JobParameters;
import android.app.job.JobService;
import android.util.Log;

import io.github.humanchang.rain.core.Alerts;
import io.github.humanchang.rain.core.Clock;

/** 系統大約每 15 分鐘叫一次。 */
public final class AlertJob extends JobService {
    @Override
    public boolean onStartJob(JobParameters job) {
        App app = (App) getApplication();
        new Thread(() -> {
            try {
                for (Alerts.Notice n : app.alerts.check(app.config, app.cwa, Clock.now())) app.notify(n.id, n.title, n.text);
            } catch (RuntimeException | OutOfMemoryError e) {
                Log.w("rain", "背景檢查失敗", e);
            } finally {
                jobFinished(job, false);
            }
        }, "alert").start();
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters job) { return false; }       // 被系統中斷就等下一次
}

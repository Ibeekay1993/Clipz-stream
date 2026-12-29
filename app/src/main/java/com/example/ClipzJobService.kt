package com.example

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder

/**
 * Keeps CPU, Wi-Fi, and DNS sockets alive when the phone screen locks or the user switches apps
 * during on-device video downloading and clipping (prevents EAI_NODATA background drops).
 */
class ClipzJobService : Service() {

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelf()
                return START_NOT_STICKY
            }
            else -> {
                val title = intent?.getStringExtra(EXTRA_TITLE) ?: "Clipz Video Engine"
                val detail = intent?.getStringExtra(EXTRA_DETAIL) ?: "Processing video in background..."
                val pct = intent?.getIntExtra(EXTRA_PCT, 0) ?: 0
                ensureChannel()
                val notification = buildNotification(title, detail, pct)
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    startForeground(
                        NOTIFICATION_ID,
                        notification,
                        ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC,
                    )
                } else {
                    startForeground(NOTIFICATION_ID, notification)
                }
            }
        }
        return START_NOT_STICKY
    }

    private fun ensureChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
        if (nm.getNotificationChannel(CHANNEL_ID) != null) return
        val channel = NotificationChannel(
            CHANNEL_ID,
            "Clipz Background Processing",
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = "Keeps video downloads and clipping active while screen is locked"
            setShowBadge(false)
        }
        nm.createNotificationChannel(channel)
    }

    private fun buildNotification(title: String, detail: String, pct: Int): Notification {
        val launchIntent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val pi = PendingIntent.getActivity(
            this,
            0,
            launchIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
        }
        builder
            .setContentTitle(title)
            .setContentText(detail)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentIntent(pi)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
        if (pct in 1..99) {
            builder.setProgress(100, pct, false)
        } else if (pct <= 0) {
            builder.setProgress(100, 0, true)
        }
        return builder.build()
    }

    companion object {
        private const val CHANNEL_ID = "clipz_bg_jobs"
        private const val NOTIFICATION_ID = 4401
        private const val ACTION_START = "com.example.clipz.START_JOB"
        private const val ACTION_STOP = "com.example.clipz.STOP_JOB"
        private const val EXTRA_TITLE = "title"
        private const val EXTRA_DETAIL = "detail"
        private const val EXTRA_PCT = "pct"

        fun startOrUpdate(context: Context, title: String, detail: String, pct: Int = 0) {
            val intent = Intent(context, ClipzJobService::class.java).apply {
                action = ACTION_START
                putExtra(EXTRA_TITLE, title)
                putExtra(EXTRA_DETAIL, detail)
                putExtra(EXTRA_PCT, pct)
            }
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    context.startForegroundService(intent)
                } else {
                    context.startService(intent)
                }
            } catch (_: Exception) {
                // Non-fatal if background service start is restricted by OEM policy
            }
        }

        fun showCompletedNotification(context: Context, title: String, detail: String) {
            try {
                val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    val doneChannelId = "clipz_bg_done"
                    if (nm.getNotificationChannel(doneChannelId) == null) {
                        val ch = NotificationChannel(
                            doneChannelId,
                            "Clipz Completed Clips",
                            NotificationManager.IMPORTANCE_DEFAULT,
                        ).apply {
                            description = "Alerts when video clipping or download finishes in background"
                        }
                        nm.createNotificationChannel(ch)
                    }
                    val launchIntent = Intent(context, MainActivity::class.java).apply {
                        flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
                    }
                    val pi = PendingIntent.getActivity(
                        context,
                        1,
                        launchIntent,
                        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                    )
                    val notif = Notification.Builder(context, doneChannelId)
                        .setContentTitle(title)
                        .setContentText(detail)
                        .setSmallIcon(R.mipmap.ic_launcher)
                        .setContentIntent(pi)
                        .setAutoCancel(true)
                        .build()
                    nm.notify(NOTIFICATION_DONE_ID, notif)
                }
            } catch (_: Exception) {}
        }

        private const val NOTIFICATION_DONE_ID = 4402

        fun stop(context: Context) {
            val intent = Intent(context, ClipzJobService::class.java).apply {
                action = ACTION_STOP
            }
            try {
                context.startService(intent)
            } catch (_: Exception) {
                try {
                    context.stopService(Intent(context, ClipzJobService::class.java))
                } catch (_: Exception) {}
            }
        }
    }
}

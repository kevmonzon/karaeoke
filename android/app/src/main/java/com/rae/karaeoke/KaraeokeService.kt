package com.rae.karaeoke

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
 * Keeps the process (and so the server) alive while the app is in the background — a quick look
 * at another app mid-party must not drop every guest's phone. Its notification has Stop.
 */
class KaraeokeService : Service() {
    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            KaraeokeServer.stop() // serve.py saves play counts, returns, and onExit closes the app
            return START_NOT_STICKY
        }
        val notification = buildNotification()
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK)
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
        return START_NOT_STICKY
    }

    private fun buildNotification(): Notification {
        val nm = getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= 26 && nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL, "Ka-Rae-oke server", NotificationManager.IMPORTANCE_LOW).apply {
                    description = "Shown while Ka-Rae-oke is running, so guests' phones stay connected"
                    setShowBadge(false)
                },
            )
        }
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
        )
        val stop = PendingIntent.getService(
            this, 1, Intent(this, KaraeokeService::class.java).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE,
        )
        val lan = Net.lanAddress()
        val text = if (lan != null) "Guests' phones: scan the QR on the stage ($lan)" else "Guests' phones need the same Wi-Fi"
        val builder = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, CHANNEL) else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
        }
        return builder
            .setSmallIcon(R.drawable.ic_stat_karaeoke)
            .setContentTitle("Ka-Rae-oke is running")
            .setContentText(text)
            .setContentIntent(open)
            .setOngoing(true)
            .addAction(Notification.Action.Builder(null, "Stop", stop).build())
            .build()
    }

    companion object {
        private const val CHANNEL = "karaeoke_server"
        private const val NOTIFICATION_ID = 1
        private const val ACTION_STOP = "com.rae.karaeoke.STOP"

        fun start(ctx: Context) {
            val intent = Intent(ctx, KaraeokeService::class.java)
            if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(intent) else ctx.startService(intent)
        }

        fun end(ctx: Context) {
            ctx.stopService(Intent(ctx, KaraeokeService::class.java))
        }
    }
}

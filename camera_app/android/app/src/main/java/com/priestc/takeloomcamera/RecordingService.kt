package com.priestc.takeloomcamera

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
import android.util.Log

/**
 * The "Recording" notification, up while a session records: a foreground
 * service of the camera and microphone types, which is what Android needs
 * to let an app keep its camera and microphone off the screen. Without it,
 * some phones take the camera away as soon as the app leaves the screen
 * (and the recording and live video stop). The camera itself stays
 * MainActivity's ([CameraEngine]); this only holds the permission.
 *
 * Started as the recording starts, while the app is on the screen (Android
 * won't start one of these from the background), and stopped when it ends.
 */
class RecordingService : Service() {

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val session = intent?.getStringExtra(EXTRA_SESSION) ?: ""
        val notification = notification(session)
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                startForeground(NOTIFICATION_ID, notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
            } else {
                startForeground(NOTIFICATION_ID, notification)
            }
        } catch (e: Exception) {  // started from the background, or a permission missing
            Log.w(TAG, "Couldn't show the recording notification: ${e.message}")
            stopSelf()
        }
        return START_NOT_STICKY
    }

    private fun notification(session: String): Notification {
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL, "Recording", NotificationManager.IMPORTANCE_LOW).apply {
                description = "Shown while a session records, so the camera keeps going off the screen"
            }
        )
        val open = PendingIntent.getActivity(
            this, 0,
            Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE,
        )
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.presence_video_online)
            .setContentTitle("Recording")
            .setContentText(if (session.isNotEmpty()) "Session $session" else "A session is recording")
            .setContentIntent(open)
            .setOngoing(true)
            .setCategory(Notification.CATEGORY_SERVICE)
            .build()
    }

    companion object {
        private const val TAG = "RecordingService"
        private const val CHANNEL = "recording"
        private const val NOTIFICATION_ID = 1
        private const val EXTRA_SESSION = "session"

        fun start(context: Context, sessionId: String) {
            try {
                context.startForegroundService(
                    Intent(context, RecordingService::class.java).putExtra(EXTRA_SESSION, sessionId)
                )
            } catch (e: Exception) {  // ForegroundServiceStartNotAllowedException, from the background
                Log.w(TAG, "Couldn't start the recording notification: ${e.message}")
            }
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, RecordingService::class.java))
        }
    }
}

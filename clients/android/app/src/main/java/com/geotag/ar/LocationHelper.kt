package com.geotag.ar

import android.annotation.SuppressLint
import android.content.Context
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Build
import android.os.Bundle
import android.os.CancellationSignal
import android.os.Handler
import android.os.Looper
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Strictly acquires a FRESH GPS/GNSS fix (never substitutes cached last-known
 * coordinates or fabricated defaults). Zero external Play Services dependency.
 */
class LocationHelper(private val context: Context) {

    private val manager = context.getSystemService(Context.LOCATION_SERVICE) as LocationManager
    private val mainHandler = Handler(Looper.getMainLooper())
    private val executor = Executors.newSingleThreadExecutor()

    fun isAnyProviderEnabled(): Boolean {
        return manager.isProviderEnabled(LocationManager.GPS_PROVIDER) ||
            manager.isProviderEnabled(LocationManager.NETWORK_PROVIDER)
    }

    @SuppressLint("MissingPermission")
    fun requestFreshFix(
        timeoutMs: Long = 12_000L,
        callback: (Result<GpsFixData>) -> Unit,
    ) {
        if (!isAnyProviderEnabled()) {
            callback(Result.failure(IllegalStateException("Location services are disabled. Turn on GPS.")))
            return
        }

        val done = AtomicBoolean(false)
        val startMs = System.currentTimeMillis()
        var best: Location? = null
        val signals = mutableListOf<CancellationSignal>()
        var legacyListener: LocationListener? = null
        var timeoutRunnable: Runnable? = null

        fun finish(result: Result<GpsFixData>) {
            if (!done.compareAndSet(false, true)) return
            timeoutRunnable?.let { mainHandler.removeCallbacks(it) }
            signals.forEach { runCatching { it.cancel() } }
            legacyListener?.let { runCatching { manager.removeUpdates(it) } }
            mainHandler.post { callback(result) }
        }

        fun consider(loc: Location?) {
            if (loc == null || done.get()) return
            // Reject stale cached fixes older than request start minus 5s
            if (loc.time < startMs - 5_000L) return
            val currentBest = best
            if (currentBest == null || loc.accuracy < currentBest.accuracy) {
                best = loc
            }
            // Return immediately on good fix (< 25 m)
            if (loc.hasAccuracy() && loc.accuracy <= 25f) {
                finish(
                    Result.success(
                        GpsFixData(
                            latitude = loc.latitude,
                            longitude = loc.longitude,
                            accuracyMeters = loc.accuracy,
                            timestampMs = loc.time,
                        ),
                    ),
                )
            }
        }

        val tr = Runnable {
            val fallback = best
            if (fallback != null && fallback.hasAccuracy()) {
                finish(
                    Result.success(
                        GpsFixData(
                            latitude = fallback.latitude,
                            longitude = fallback.longitude,
                            accuracyMeters = fallback.accuracy,
                            timestampMs = fallback.time,
                        ),
                    ),
                )
            } else {
                finish(Result.failure(IllegalStateException("Timed out waiting for fresh GPS fix.")))
            }
        }
        timeoutRunnable = tr
        mainHandler.postDelayed(tr, timeoutMs)

        val providers = buildList {
            if (manager.isProviderEnabled(LocationManager.GPS_PROVIDER)) add(LocationManager.GPS_PROVIDER)
            if (manager.isProviderEnabled(LocationManager.NETWORK_PROVIDER)) add(LocationManager.NETWORK_PROVIDER)
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            for (provider in providers) {
                val signal = CancellationSignal()
                signals.add(signal)
                runCatching {
                    manager.getCurrentLocation(provider, signal, executor) { loc ->
                        consider(loc)
                    }
                }
            }
        } else {
            val listener = object : LocationListener {
                override fun onLocationChanged(location: Location) = consider(location)
                @Deprecated("Deprecated in Java")
                override fun onStatusChanged(provider: String?, status: Int, extras: Bundle?) {}
                override fun onProviderEnabled(provider: String) {}
                override fun onProviderDisabled(provider: String) {}
            }
            legacyListener = listener
            for (provider in providers) {
                runCatching {
                    manager.requestLocationUpdates(provider, 250L, 0f, listener, Looper.getMainLooper())
                }
            }
        }
    }
}

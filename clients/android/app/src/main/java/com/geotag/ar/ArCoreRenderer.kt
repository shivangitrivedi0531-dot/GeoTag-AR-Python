package com.geotag.ar

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.opengl.GLES11Ext
import android.opengl.GLES20
import android.opengl.GLSurfaceView
import android.opengl.GLUtils
import android.opengl.Matrix
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.view.PixelCopy
import android.view.WindowManager
import com.google.ar.core.Anchor
import com.google.ar.core.Coordinates2d
import com.google.ar.core.DepthPoint
import com.google.ar.core.Frame
import com.google.ar.core.Plane
import com.google.ar.core.Point
import com.google.ar.core.Pose
import com.google.ar.core.Session
import com.google.ar.core.TrackingFailureReason
import com.google.ar.core.TrackingState
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.ConcurrentLinkedQueue
import javax.microedition.khronos.egl.EGLConfig
import javax.microedition.khronos.opengles.GL10
import kotlin.math.atan2
import kotlin.math.sqrt

data class FrameTelemetry(
    val trackingState: String, // "idle" | "initializing" | "tracking" | "limited" | "lost"
    val trackingReason: String,
    val confidence: Int,
    val hit: HitSample?,
    val intrinsics: IntrinsicsData?,
    val anchorCount: Int,
)

private class RenderAnchorEntry(
    val anchorId: String,
    var iconId: String,
    var anchor: Anchor,
    var scale: Float,
    var textureId: Int,
)

/**
 * Pure ARCore + OpenGL ES 2.0 renderer:
 *  - Renders full-screen camera passthrough via OES external texture.
 *  - Renders Python's unified 512x768 marker PNGs anchored to true 6DoF ARCore Anchors.
 *  - Pin center pixel (256, 728) sits at exact local (0, 0, 0) on the physical surface.
 *  - Billboards around vertical Y-axis only (strictly upright; never rotates with roll/pitch).
 */
class ArCoreRenderer(
    private val context: Context,
    private val onTelemetry: (FrameTelemetry) -> Unit,
) : GLSurfaceView.Renderer {

    @Volatile
    var session: Session? = null

    @Volatile
    var focusNormX: Float = 0.5f

    @Volatile
    var focusNormY: Float = 0.45f

    @Volatile
    private var viewportWidth: Int = 1

    @Volatile
    private var viewportHeight: Int = 1

    private var cameraTextureId: Int = 0
    private var bgProgram: Int = 0
    private var bgPosLoc: Int = 0
    private var bgUvLoc: Int = 0
    private var bgTexLoc: Int = 0
    private var bgUvInitialized: Boolean = false

    private var quadProgram: Int = 0
    private var quadPosLoc: Int = 0
    private var quadUvLoc: Int = 0
    private var quadMvpLoc: Int = 0
    private var quadTexLoc: Int = 0

    private val ndcQuadCoords = floatArrayOf(
        -1f, -1f,
        +1f, -1f,
        -1f, +1f,
        +1f, +1f,
    )
    private val bgPosBuf: FloatBuffer = makeFloatBuffer(ndcQuadCoords)
    private val bgUvBuf: FloatBuffer = makeFloatBuffer(FloatArray(8))

    // Exact 512x768 unified marker quad geometry (matches placement.py ICON_QUAD_LOCAL_WIDTH = 0.96)
    private val markerW = 0.96f
    private val markerH = markerW * (768f / 512f) // 1.44f
    private val pinBottomOffset = -(40f / 768f) * markerH // pin center (y=728) -> local y=0
    private val pinTopOffset = (728f / 768f) * markerH
    private val markerVerts = floatArrayOf(
        -markerW / 2f, pinBottomOffset, 0f,
        +markerW / 2f, pinBottomOffset, 0f,
        -markerW / 2f, pinTopOffset, 0f,
        +markerW / 2f, pinTopOffset, 0f,
    )
    private val markerUvs = floatArrayOf(
        0f, 1f,
        1f, 1f,
        0f, 0f,
        1f, 0f,
    )
    private val markerPosBuf: FloatBuffer = makeFloatBuffer(markerVerts)
    private val markerUvBuf: FloatBuffer = makeFloatBuffer(markerUvs)

    private val projMatrix = FloatArray(16)
    private val viewMatrix = FloatArray(16)
    private val anchorMatrix = FloatArray(16)
    private val modelMatrix = FloatArray(16)
    private val vpMatrix = FloatArray(16)
    private val mvpMatrix = FloatArray(16)
    private val yawMatrix = FloatArray(16)

    private val anchorLock = Any()
    private val anchors = LinkedHashMap<String, RenderAnchorEntry>()
    private val textureCache = ConcurrentHashMap<String, Int>()
    private val glQueue = ConcurrentLinkedQueue<() -> Unit>()

    @Volatile
    private var lastHitPose: Pose? = null

    @Volatile
    private var lastTelemetryMs: Long = 0L

    @Volatile
    private var lastTrackingKey: String = ""

    private var hasHadTracking = false
    private var lastDisplayRotation: Int = -1
    private val mainHandler = Handler(Looper.getMainLooper())

    fun placeAnchorOnGl(
        anchorId: String,
        iconId: String,
        pngBytes: ByteArray,
        worldX: Float,
        worldY: Float,
        worldZ: Float,
        scale: Float,
        onComplete: (Boolean) -> Unit,
    ) {
        glQueue.add {
            val s = session
            if (s == null) {
                mainHandler.post { onComplete(false) }
                return@add
            }
            val ok = runCatching {
                val pose = Pose.makeTranslation(worldX, worldY, worldZ)
                val anchor = s.createAnchor(pose)
                val texId = getOrUploadTexture(iconId, pngBytes)
                synchronized(anchorLock) {
                    anchors[anchorId]?.anchor?.detach()
                    anchors[anchorId] = RenderAnchorEntry(anchorId, iconId, anchor, scale, texId)
                }
                true
            }.getOrDefault(false)
            mainHandler.post { onComplete(ok) }
        }
    }

    fun repositionAnchorOnGl(
        anchorId: String,
        worldX: Float,
        worldY: Float,
        worldZ: Float,
        scale: Float,
        onComplete: (Boolean) -> Unit,
    ) {
        glQueue.add {
            val s = session
            val existing = synchronized(anchorLock) { anchors[anchorId] }
            if (s == null || existing == null) {
                mainHandler.post { onComplete(false) }
                return@add
            }
            val ok = runCatching {
                val newAnchor = s.createAnchor(Pose.makeTranslation(worldX, worldY, worldZ))
                synchronized(anchorLock) {
                    existing.anchor.detach()
                    existing.anchor = newAnchor
                    existing.scale = scale
                }
                true
            }.getOrDefault(false)
            mainHandler.post { onComplete(ok) }
        }
    }

    fun removeAnchorOnGl(anchorId: String) {
        glQueue.add {
            synchronized(anchorLock) {
                anchors.remove(anchorId)?.anchor?.detach()
            }
        }
    }

    fun clearAllAnchorsOnGl() {
        glQueue.add {
            synchronized(anchorLock) {
                anchors.values.forEach { runCatching { it.anchor.detach() } }
                anchors.clear()
            }
        }
    }

    fun releaseOnPause() {
        synchronized(anchorLock) {
            anchors.values.forEach { runCatching { it.anchor.detach() } }
            anchors.clear()
        }
        textureCache.clear()
        hasHadTracking = false
        lastTrackingKey = ""
        lastHitPose = null
        bgUvInitialized = false
    }

    fun captureCompositeBitmap(surfaceView: GLSurfaceView, callback: (Result<Bitmap>) -> Unit) {
        val w = surfaceView.width
        val h = surfaceView.height
        if (w <= 0 || h <= 0) {
            callback(Result.failure(IllegalStateException("AR surface is not ready.")))
            return
        }
        val bitmap = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            PixelCopy.request(
                surfaceView,
                bitmap,
                { copyResult ->
                    if (copyResult == PixelCopy.SUCCESS) {
                        callback(Result.success(bitmap))
                    } else {
                        bitmap.recycle()
                        callback(Result.failure(IllegalStateException("PixelCopy failed (code=$copyResult).")))
                    }
                },
                mainHandler,
            )
        } else {
            bitmap.recycle()
            callback(Result.failure(UnsupportedOperationException("PixelCopy requires Android 7.0+.")))
        }
    }

    override fun onSurfaceCreated(gl: GL10?, config: EGLConfig?) {
        GLES20.glClearColor(0f, 0f, 0f, 1f)

        val textures = IntArray(1)
        GLES20.glGenTextures(1, textures, 0)
        cameraTextureId = textures[0]
        GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, cameraTextureId)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_WRAP_S, GLES20.GL_CLAMP_TO_EDGE)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_WRAP_T, GLES20.GL_CLAMP_TO_EDGE)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_MIN_FILTER, GLES20.GL_LINEAR)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_MAG_FILTER, GLES20.GL_LINEAR)

        bgProgram = createProgram(BG_VERT_SHADER, BG_FRAG_SHADER)
        bgPosLoc = GLES20.glGetAttribLocation(bgProgram, "a_Position")
        bgUvLoc = GLES20.glGetAttribLocation(bgProgram, "a_TexCoord")
        bgTexLoc = GLES20.glGetUniformLocation(bgProgram, "sTexture")
        bgUvInitialized = false

        quadProgram = createProgram(QUAD_VERT_SHADER, QUAD_FRAG_SHADER)
        quadPosLoc = GLES20.glGetAttribLocation(quadProgram, "a_Position")
        quadUvLoc = GLES20.glGetAttribLocation(quadProgram, "a_TexCoord")
        quadMvpLoc = GLES20.glGetUniformLocation(quadProgram, "u_MVP")
        quadTexLoc = GLES20.glGetUniformLocation(quadProgram, "u_Texture")

        textureCache.clear()
    }

    override fun onSurfaceChanged(gl: GL10?, width: Int, height: Int) {
        viewportWidth = width.coerceAtLeast(1)
        viewportHeight = height.coerceAtLeast(1)
        GLES20.glViewport(0, 0, viewportWidth, viewportHeight)
        bgUvInitialized = false
        updateDisplayGeometry(force = true)
    }

    private fun updateDisplayGeometry(force: Boolean = false) {
        val s = session ?: return
        val wm = context.getSystemService(Context.WINDOW_SERVICE) as WindowManager
        @Suppress("DEPRECATION")
        val rotation = wm.defaultDisplay.rotation
        if (force || rotation != lastDisplayRotation) {
            lastDisplayRotation = rotation
            runCatching { s.setDisplayGeometry(rotation, viewportWidth, viewportHeight) }
        }
    }

    override fun onDrawFrame(gl: GL10?) {
        GLES20.glClear(GLES20.GL_COLOR_BUFFER_BIT or GLES20.GL_DEPTH_BUFFER_BIT)

        // Drain GL mutations posted from UI/network threads
        while (true) {
            val task = glQueue.poll() ?: break
            runCatching(task)
        }

        val s = session ?: return
        runCatching {
            s.setCameraTextureName(cameraTextureId)
            updateDisplayGeometry()
            val frame = s.update()
            drawCameraBackground(frame)

            val camera = frame.camera
            camera.getProjectionMatrix(projMatrix, 0, 0.1f, 50f)
            camera.getViewMatrix(viewMatrix, 0)
            Matrix.multiplyMM(vpMatrix, 0, projMatrix, 0, viewMatrix, 0)

            val camPose = camera.pose
            drawWorldAnchors(camPose)

            dispatchTelemetryIfNeeded(frame)
        }
    }

    private fun drawCameraBackground(frame: Frame) {
        if (!bgUvInitialized || frame.hasDisplayGeometryChanged()) {
            val uvOut = FloatArray(8)
            frame.transformCoordinates2d(
                Coordinates2d.OPENGL_NORMALIZED_DEVICE_COORDINATES,
                ndcQuadCoords,
                Coordinates2d.TEXTURE_NORMALIZED,
                uvOut,
            )
            bgUvBuf.clear()
            bgUvBuf.put(uvOut)
            bgUvBuf.position(0)
            bgUvInitialized = true
        }

        GLES20.glDisable(GLES20.GL_DEPTH_TEST)
        GLES20.glDepthMask(false)
        GLES20.glDisable(GLES20.GL_BLEND)

        GLES20.glUseProgram(bgProgram)
        GLES20.glUniform1i(bgTexLoc, 0)
        GLES20.glActiveTexture(GLES20.GL_TEXTURE0)
        GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, cameraTextureId)

        GLES20.glVertexAttribPointer(bgPosLoc, 2, GLES20.GL_FLOAT, false, 0, bgPosBuf)
        GLES20.glEnableVertexAttribArray(bgPosLoc)
        GLES20.glVertexAttribPointer(bgUvLoc, 2, GLES20.GL_FLOAT, false, 0, bgUvBuf)
        GLES20.glEnableVertexAttribArray(bgUvLoc)

        GLES20.glDrawArrays(GLES20.GL_TRIANGLE_STRIP, 0, 4)

        GLES20.glDisableVertexAttribArray(bgPosLoc)
        GLES20.glDisableVertexAttribArray(bgUvLoc)
        GLES20.glDepthMask(true)
    }

    private fun drawWorldAnchors(camPose: Pose) {
        val snapshot = synchronized(anchorLock) {
            if (anchors.isEmpty()) return
            anchors.values.toList()
        }

        GLES20.glEnable(GLES20.GL_BLEND)
        // Android BitmapFactory produces premultiplied alpha -> avoids dark edge halos
        GLES20.glBlendFunc(GLES20.GL_ONE, GLES20.GL_ONE_MINUS_SRC_ALPHA)
        GLES20.glDisable(GLES20.GL_DEPTH_TEST)

        GLES20.glUseProgram(quadProgram)
        GLES20.glUniform1i(quadTexLoc, 0)
        GLES20.glVertexAttribPointer(quadPosLoc, 3, GLES20.GL_FLOAT, false, 0, markerPosBuf)
        GLES20.glEnableVertexAttribArray(quadPosLoc)
        GLES20.glVertexAttribPointer(quadUvLoc, 2, GLES20.GL_FLOAT, false, 0, markerUvBuf)
        GLES20.glEnableVertexAttribArray(quadUvLoc)

        val camX = camPose.tx()
        val camZ = camPose.tz()

        // Painter's sort back-to-front so overlapping badges composite cleanly
        val sorted = snapshot
            .filter { it.anchor.trackingState == TrackingState.TRACKING }
            .sortedByDescending { entry ->
                val p = entry.anchor.pose
                val dx = p.tx() - camX
                val dy = p.ty() - camPose.ty()
                val dz = p.tz() - camZ
                dx * dx + dy * dy + dz * dz
            }

        for (entry in sorted) {
            val pose = entry.anchor.pose
            Matrix.setIdentityM(anchorMatrix, 0)
            Matrix.translateM(anchorMatrix, 0, pose.tx(), pose.ty(), pose.tz())

            // Upright Y-axis billboard only: faces camera horizontally, NEVER tilts/rolls
            val dx = camX - pose.tx()
            val dz = camZ - pose.tz()
            val yawDeg = Math.toDegrees(atan2(dx.toDouble(), dz.toDouble())).toFloat()
            Matrix.setRotateM(yawMatrix, 0, yawDeg, 0f, 1f, 0f)
            Matrix.multiplyMM(modelMatrix, 0, anchorMatrix, 0, yawMatrix, 0)
            Matrix.scaleM(modelMatrix, 0, entry.scale, entry.scale, entry.scale)

            Matrix.multiplyMM(mvpMatrix, 0, vpMatrix, 0, modelMatrix, 0)
            GLES20.glUniformMatrix4fv(quadMvpLoc, 1, false, mvpMatrix, 0)

            GLES20.glActiveTexture(GLES20.GL_TEXTURE0)
            GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, entry.textureId)
            GLES20.glDrawArrays(GLES20.GL_TRIANGLE_STRIP, 0, 4)
        }

        GLES20.glDisableVertexAttribArray(quadPosLoc)
        GLES20.glDisableVertexAttribArray(quadUvLoc)
        GLES20.glDisable(GLES20.GL_BLEND)
    }

    private fun dispatchTelemetryIfNeeded(frame: Frame) {
        val nowMs = System.currentTimeMillis()
        val camera = frame.camera
        val (state, reason, conf) = mapTrackingState(camera.trackingState, camera.trackingFailureReason)
        val trackingKey = "$state|$reason|$conf"
        val shouldEmit = trackingKey != lastTrackingKey || (nowMs - lastTelemetryMs) >= 240L
        if (!shouldEmit) return

        lastTrackingKey = trackingKey
        lastTelemetryMs = nowMs

        val hit = if (state == "tracking") performReticleHitTest(frame) else null
        val intrinsics = extractIntrinsics(frame)

        val anchorCount = synchronized(anchorLock) { anchors.size }
        val telemetry = FrameTelemetry(
            trackingState = state,
            trackingReason = reason,
            confidence = conf,
            hit = hit,
            intrinsics = intrinsics,
            anchorCount = anchorCount,
        )
        mainHandler.post { onTelemetry(telemetry) }
    }

    private fun mapTrackingState(ts: TrackingState, fr: TrackingFailureReason): Triple<String, String, Int> {
        return when (ts) {
            TrackingState.TRACKING -> {
                hasHadTracking = true
                Triple("tracking", "none", 3)
            }
            TrackingState.STOPPED -> Triple("idle", "none", 0)
            TrackingState.PAUSED -> {
                val mappedReason = when (fr) {
                    TrackingFailureReason.EXCESSIVE_MOTION -> "excessive-motion"
                    TrackingFailureReason.INSUFFICIENT_FEATURES -> "insufficient-features"
                    TrackingFailureReason.INSUFFICIENT_LIGHT -> "insufficient-light"
                    TrackingFailureReason.NONE -> if (hasHadTracking) "relocalizing" else "initializing"
                    TrackingFailureReason.BAD_STATE, TrackingFailureReason.CAMERA_UNAVAILABLE -> "unknown"
                }
                val mappedState = if (hasHadTracking) "limited" else "initializing"
                val conf = if (mappedState == "limited") 1 else 0
                Triple(mappedState, mappedReason, conf)
            }
        }
    }

    private fun performReticleHitTest(frame: Frame): HitSample? {
        val px = focusNormX * viewportWidth
        val py = focusNormY * viewportHeight
        val camPose = frame.camera.pose
        val hits = frame.hitTest(px, py)
        if (hits.isEmpty()) return null

        var bestPlane: HitSample? = null
        var bestDepth: HitSample? = null
        var bestPoint: HitSample? = null
        val nowMs = System.currentTimeMillis()

        for (hit in hits) {
            val trackable = hit.trackable
            val pose = hit.hitPose
            val dist = distance(camPose, pose)
            if (dist < 0.4f || dist > 15.0f) continue

            when (trackable) {
                is Plane -> {
                    if (trackable.trackingState == TrackingState.TRACKING && trackable.isPoseInPolygon(pose)) {
                        if (bestPlane == null || dist < bestPlane.distanceMeters) {
                            bestPlane = HitSample("plane", pose.tx(), pose.ty(), pose.tz(), dist, nowMs)
                        }
                    }
                }
                is DepthPoint -> {
                    if (bestDepth == null || dist < bestDepth.distanceMeters) {
                        bestDepth = HitSample("estimated-surface", pose.tx(), pose.ty(), pose.tz(), dist, nowMs)
                    }
                }
                is Point -> {
                    if (trackable.orientationMode == Point.OrientationMode.ESTIMATED_SURFACE_NORMAL) {
                        if (bestPoint == null || dist < bestPoint.distanceMeters) {
                            bestPoint = HitSample("feature-point", pose.tx(), pose.ty(), pose.tz(), dist, nowMs)
                        }
                    }
                }
            }
        }
        return bestPlane ?: bestDepth ?: bestPoint
    }

    private fun extractIntrinsics(frame: Frame): IntrinsicsData? {
        return runCatching {
            // Derive viewport-matched fx/fy directly from ARCore's exact display projection matrix
            // so portrait/landscape rotation & aspect crop match rendered world markers identically.
            val m0 = projMatrix[0]
            val m5 = projMatrix[5]
            if (m0 <= 0f || m5 <= 0f) return null
            val fx = viewportWidth.toFloat() * m0 * 0.5f
            val fy = viewportHeight.toFloat() * m5 * 0.5f
            IntrinsicsData(
                fx = fx,
                fy = fy,
                cx = viewportWidth.toFloat() * 0.5f,
                cy = viewportHeight.toFloat() * 0.5f,
                viewportWidth = viewportWidth,
                viewportHeight = viewportHeight,
                source = "calibrated",
            )
        }.getOrNull()
    }

    private fun getOrUploadTexture(iconId: String, pngBytes: ByteArray): Int {
        textureCache[iconId]?.let { return it }
        val bmp = BitmapFactory.decodeByteArray(pngBytes, 0, pngBytes.size)
            ?: throw IllegalArgumentException("Failed to decode marker PNG for $iconId")
        val ids = IntArray(1)
        GLES20.glGenTextures(1, ids, 0)
        val texId = ids[0]
        GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, texId)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_MIN_FILTER, GLES20.GL_LINEAR_MIPMAP_LINEAR)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_MAG_FILTER, GLES20.GL_LINEAR)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_WRAP_S, GLES20.GL_CLAMP_TO_EDGE)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_WRAP_T, GLES20.GL_CLAMP_TO_EDGE)
        GLUtils.texImage2D(GLES20.GL_TEXTURE_2D, 0, bmp, 0)
        GLES20.glGenerateMipmap(GLES20.GL_TEXTURE_2D)
        bmp.recycle()
        textureCache[iconId] = texId
        return texId
    }

    private fun distance(a: Pose, b: Pose): Float {
        val dx = a.tx() - b.tx()
        val dy = a.ty() - b.ty()
        val dz = a.tz() - b.tz()
        return sqrt(dx * dx + dy * dy + dz * dz)
    }

    private fun makeFloatBuffer(data: FloatArray): FloatBuffer =
        ByteBuffer.allocateDirect(data.size * 4)
            .order(ByteOrder.nativeOrder())
            .asFloatBuffer()
            .apply { put(data); position(0) }

    private fun createProgram(vertSrc: String, fragSrc: String): Int {
        val vs = compileShader(GLES20.GL_VERTEX_SHADER, vertSrc)
        val fs = compileShader(GLES20.GL_FRAGMENT_SHADER, fragSrc)
        val prog = GLES20.glCreateProgram()
        GLES20.glAttachShader(prog, vs)
        GLES20.glAttachShader(prog, fs)
        GLES20.glLinkProgram(prog)
        val linkStatus = IntArray(1)
        GLES20.glGetProgramiv(prog, GLES20.GL_LINK_STATUS, linkStatus, 0)
        if (linkStatus[0] == 0) {
            android.util.Log.e("GeoTagAR", "GL link error: ${GLES20.glGetProgramInfoLog(prog)}")
        }
        return prog
    }

    private fun compileShader(type: Int, src: String): Int {
        val shader = GLES20.glCreateShader(type)
        GLES20.glShaderSource(shader, src)
        GLES20.glCompileShader(shader)
        val status = IntArray(1)
        GLES20.glGetShaderiv(shader, GLES20.GL_COMPILE_STATUS, status, 0)
        if (status[0] == 0) {
            android.util.Log.e("GeoTagAR", "GL shader error: ${GLES20.glGetShaderInfoLog(shader)}")
        }
        return shader
    }

    companion object {
        private const val BG_VERT_SHADER = """
            attribute vec4 a_Position;
            attribute vec2 a_TexCoord;
            varying vec2 v_TexCoord;
            void main() {
                gl_Position = a_Position;
                v_TexCoord = a_TexCoord;
            }
        """

        private const val BG_FRAG_SHADER = """
            #extension GL_OES_EGL_image_external : require
            precision mediump float;
            varying vec2 v_TexCoord;
            uniform samplerExternalOES sTexture;
            void main() {
                gl_FragColor = texture2D(sTexture, v_TexCoord);
            }
        """

        private const val QUAD_VERT_SHADER = """
            uniform mat4 u_MVP;
            attribute vec4 a_Position;
            attribute vec2 a_TexCoord;
            varying vec2 v_TexCoord;
            void main() {
                gl_Position = u_MVP * a_Position;
                v_TexCoord = a_TexCoord;
            }
        """

        private const val QUAD_FRAG_SHADER = """
            precision mediump float;
            varying vec2 v_TexCoord;
            uniform sampler2D u_Texture;
            void main() {
                vec4 c = texture2D(u_Texture, v_TexCoord);
                if (c.a < 0.01) discard;
                gl_FragColor = c;
            }
        """
    }
}

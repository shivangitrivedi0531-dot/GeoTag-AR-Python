package com.geotag.ar

import android.Manifest
import android.content.ContentValues
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.opengl.GLSurfaceView
import android.os.Build
import android.os.Bundle
import android.provider.MediaStore
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.HorizontalScrollView
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import com.google.ar.core.ArCoreApk
import com.google.ar.core.Config
import com.google.ar.core.Session
import java.io.ByteArrayOutputStream
import java.util.TimeZone
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {

    private lateinit var glSurfaceView: GLSurfaceView
    private lateinit var renderer: ArCoreRenderer
    private lateinit var reticleContainer: FrameLayout
    private lateinit var reticleRing: View
    private lateinit var reticleDot: View
    private lateinit var trackingBadge: TextView
    private lateinit var focusBadge: TextView
    private lateinit var anchorStripScroll: HorizontalScrollView
    private lateinit var anchorStrip: LinearLayout
    private lateinit var assetDrawer: LinearLayout
    private lateinit var categorySpinner: Spinner
    private lateinit var subcategorySpinner: Spinner
    private lateinit var iconStrip: LinearLayout
    private lateinit var applyBtn: Button
    private lateinit var moveBtn: Button
    private lateinit var removeBtn: Button
    private lateinit var captureBtn: Button
    private lateinit var clearBtn: Button
    private lateinit var assetsBtn: Button
    private lateinit var serverBtn: Button
    private lateinit var selectedAssetLabel: TextView
    private lateinit var capturePreviewOverlay: LinearLayout
    private lateinit var capturePreviewImage: ImageView
    private lateinit var captureMetaText: TextView
    private lateinit var saveGalleryBtn: Button
    private lateinit var closePreviewBtn: Button

    private lateinit var api: GeoTagApiClient
    private lateinit var locationHelper: LocationHelper

    private val netPool = Executors.newFixedThreadPool(3)
    private val markerPngCache = ConcurrentHashMap<String, ByteArray>()
    private val thumbCache = ConcurrentHashMap<String, Bitmap>()

    private var arSession: Session? = null
    private var installRequested = false
    private var backendSessionId: String? = null
    private var latestIntrinsics: IntrinsicsData? = null
    private var lastSyncedTrackingKey: String = ""
    private var focusState: String = "unavailable"
    private var focusBusy = false
    private var isPlacing = false

    private var catalog: CatalogData? = null
    private var selectedCategory: CategoryItem? = null
    private var selectedSubcategory: SubcategoryItem? = null
    private var selectedIcon: IconItem? = null

    private val placedAnchors = LinkedHashMap<String, AnchorRecord>()
    private var activeAnchorId: String? = null
    private var latestCaptureResponse: CaptureResponse? = null

    private val focusNormX = 0.5f
    private val focusNormY = 0.45f

    private val permissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions(),
    ) { grants ->
        val camOk = grants[Manifest.permission.CAMERA] == true || hasPermission(Manifest.permission.CAMERA)
        if (camOk) {
            resumeArSession()
        } else {
            trackingBadge.text = "Camera permission denied"
            Toast.makeText(this, "Camera permission is required for AR.", Toast.LENGTH_LONG).show()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        val prefs = getSharedPreferences(PREFS_NAME, MODE_PRIVATE)
        val savedUrl = prefs.getString(KEY_SERVER_URL, DEFAULT_SERVER_URL) ?: DEFAULT_SERVER_URL
        api = GeoTagApiClient(savedUrl)
        locationHelper = LocationHelper(this)

        bindViews()
        setupSurface()
        wireControls()
        positionReticle()
        loadCatalogAsync()
    }

    private fun bindViews() {
        glSurfaceView = findViewById(R.id.arSurfaceView)
        reticleContainer = findViewById(R.id.reticleContainer)
        reticleRing = findViewById(R.id.reticleRing)
        reticleDot = findViewById(R.id.reticleDot)
        trackingBadge = findViewById(R.id.trackingBadge)
        focusBadge = findViewById(R.id.focusBadge)
        anchorStripScroll = findViewById(R.id.anchorStripScroll)
        anchorStrip = findViewById(R.id.anchorStrip)
        assetDrawer = findViewById(R.id.assetDrawer)
        categorySpinner = findViewById(R.id.categorySpinner)
        subcategorySpinner = findViewById(R.id.subcategorySpinner)
        iconStrip = findViewById(R.id.iconStrip)
        applyBtn = findViewById(R.id.applyBtn)
        moveBtn = findViewById(R.id.moveBtn)
        removeBtn = findViewById(R.id.removeBtn)
        captureBtn = findViewById(R.id.captureBtn)
        clearBtn = findViewById(R.id.clearBtn)
        assetsBtn = findViewById(R.id.assetsBtn)
        serverBtn = findViewById(R.id.serverBtn)
        selectedAssetLabel = findViewById(R.id.selectedAssetLabel)
        capturePreviewOverlay = findViewById(R.id.capturePreviewOverlay)
        capturePreviewImage = findViewById(R.id.capturePreviewImage)
        captureMetaText = findViewById(R.id.captureMetaText)
        saveGalleryBtn = findViewById(R.id.saveGalleryBtn)
        closePreviewBtn = findViewById(R.id.closePreviewBtn)
    }

    private fun setupSurface() {
        renderer = ArCoreRenderer(this) { telemetry ->
            handleFrameTelemetry(telemetry)
        }
        renderer.focusNormX = focusNormX
        renderer.focusNormY = focusNormY

        glSurfaceView.preserveEGLContextOnPause = true
        glSurfaceView.setEGLContextClientVersion(2)
        glSurfaceView.setEGLConfigChooser(8, 8, 8, 8, 16, 0)
        glSurfaceView.setRenderer(renderer)
        glSurfaceView.renderMode = GLSurfaceView.RENDERMODE_CONTINUOUSLY
    }

    private fun positionReticle() {
        val root = findViewById<FrameLayout>(R.id.rootContainer)
        root.post {
            val lp = reticleContainer.layoutParams as FrameLayout.LayoutParams
            lp.leftMargin = (root.width * focusNormX - reticleContainer.width / 2f).toInt().coerceAtLeast(0)
            lp.topMargin = (root.height * focusNormY - reticleContainer.height / 2f).toInt().coerceAtLeast(0)
            reticleContainer.layoutParams = lp
        }
    }

    private fun wireControls() {
        assetsBtn.setOnClickListener {
            assetDrawer.visibility = if (assetDrawer.visibility == View.VISIBLE) View.GONE else View.VISIBLE
        }

        serverBtn.setOnClickListener { showServerDialog() }

        applyBtn.setOnClickListener { applySelectedAsset() }
        moveBtn.setOnClickListener { moveSelectedAnchor() }
        removeBtn.setOnClickListener { removeSelectedAnchor() }
        clearBtn.setOnClickListener { clearAllAnchors() }
        captureBtn.setOnClickListener { captureAndStamp() }

        saveGalleryBtn.setOnClickListener { saveLatestCaptureToGallery() }
        closePreviewBtn.setOnClickListener { capturePreviewOverlay.visibility = View.GONE }
    }

    private fun showServerDialog() {
        val input = EditText(this).apply {
            inputType = InputType.TYPE_TEXT_VARIATION_URI
            setText(api.baseUrl)
            hint = "https://your-backend.example.com"
        }
        AlertDialog.Builder(this)
            .setTitle("FastAPI Backend URL")
            .setMessage("Enter the HTTPS or LAN URL of GeoTag-AR-Python (without /api/v1).")
            .setView(input)
            .setPositiveButton("Save & Reload") { _, _ ->
                val clean = input.text.toString().trim().trimEnd('/')
                if (clean.startsWith("http://") || clean.startsWith("https://")) {
                    api.baseUrl = clean
                    getSharedPreferences(PREFS_NAME, MODE_PRIVATE)
                        .edit()
                        .putString(KEY_SERVER_URL, clean)
                        .apply()
                    markerPngCache.clear()
                    thumbCache.clear()
                    restartBackendSession()
                    loadCatalogAsync()
                } else {
                    Toast.makeText(this, "URL must start with http:// or https://", Toast.LENGTH_SHORT).show()
                }
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    override fun onResume() {
        super.onResume()
        if (!hasPermission(Manifest.permission.CAMERA)) {
            permissionLauncher.launch(
                arrayOf(
                    Manifest.permission.CAMERA,
                    Manifest.permission.ACCESS_FINE_LOCATION,
                ),
            )
            return
        }
        resumeArSession()
    }

    override fun onPause() {
        super.onPause()
        // Official ARCore order: pause GLSurfaceView BEFORE detaching anchors and pausing Session
        glSurfaceView.onPause()
        renderer.releaseOnPause()
        arSession?.let { runCatching { it.pause() } }
        placedAnchors.clear()
        activeAnchorId = null
        refreshAnchorStrip()
        val oldSid = backendSessionId
        backendSessionId = null
        lastSyncedTrackingKey = ""
        if (oldSid != null) {
            netPool.execute { api.stopSession(oldSid) }
        }
    }

    override fun onDestroy() {
        super.onDestroy()
        arSession?.let { runCatching { it.close() } }
        arSession = null
        netPool.shutdownNow()
    }

    private fun resumeArSession() {
        if (arSession == null) {
            val availability = ArCoreApk.getInstance().checkAvailability(this)
            if (availability.isUnsupported) {
                trackingBadge.text = "ARCore unsupported on this device"
                focusBadge.text = "6DoF world tracking requires an ARCore-supported phone."
                return
            }
            try {
                when (ArCoreApk.getInstance().requestInstall(this, !installRequested)) {
                    ArCoreApk.InstallStatus.INSTALL_REQUESTED -> {
                        installRequested = true
                        return
                    }
                    ArCoreApk.InstallStatus.INSTALLED -> Unit
                }
                val s = Session(this)
                val cfg = Config(s).apply {
                    updateMode = Config.UpdateMode.LATEST_CAMERA_IMAGE
                    planeFindingMode = Config.PlaneFindingMode.HORIZONTAL_AND_VERTICAL
                    focusMode = Config.FocusMode.AUTO
                    depthMode = if (s.isDepthModeSupported(Config.DepthMode.AUTOMATIC)) {
                        Config.DepthMode.AUTOMATIC
                    } else {
                        Config.DepthMode.DISABLED
                    }
                }
                s.configure(cfg)
                arSession = s
                renderer.session = s
            } catch (e: Exception) {
                trackingBadge.text = "ARCore init error: ${e.message}"
                return
            }
        }

        try {
            arSession?.resume()
            glSurfaceView.onResume()
            ensureBackendSession()
        } catch (e: Exception) {
            trackingBadge.text = "ARCore resume error: ${e.message}"
        }
    }

    private fun restartBackendSession() {
        val oldSid = backendSessionId
        backendSessionId = null
        lastSyncedTrackingKey = ""
        placedAnchors.clear()
        activeAnchorId = null
        renderer.clearAllAnchorsOnGl()
        refreshAnchorStrip()
        if (oldSid != null) {
            netPool.execute { api.stopSession(oldSid) }
        }
        ensureBackendSession()
    }

    private fun ensureBackendSession() {
        if (backendSessionId != null) return
        val iconId = selectedIcon?.id
        val intr = latestIntrinsics
        netPool.execute {
            runCatching {
                val (supported, reason) = api.evaluateAndroidCapability(
                    hasCamera = hasPermission(Manifest.permission.CAMERA),
                    hasArCore = arSession != null,
                )
                if (!supported) {
                    runOnUiThread {
                        trackingBadge.text = reason ?: "AR unsupported by backend"
                    }
                    return@execute
                }
                val sid = api.createSession(iconId, intr)
                backendSessionId = sid
                lastSyncedTrackingKey = ""
            }.onFailure { err ->
                runOnUiThread {
                    selectedAssetLabel.text = "API offline: ${err.message} (tap API to configure)"
                }
            }
        }
    }

    private fun loadCatalogAsync() {
        selectedAssetLabel.text = "Loading 358 assets from API…"
        netPool.execute {
            runCatching { api.fetchCatalog() }
                .onSuccess { data ->
                    runOnUiThread {
                        catalog = data
                        bindCatalogPickers(data)
                        assetsBtn.text = "Assets (${data.icons.size})"
                    }
                }
                .onFailure { err ->
                    runOnUiThread {
                        selectedAssetLabel.text = "Catalog error: ${err.message} — tap API"
                    }
                }
        }
    }

    private fun bindCatalogPickers(data: CatalogData) {
        val catAdapter = ArrayAdapter(
            this,
            android.R.layout.simple_spinner_dropdown_item,
            data.categories.map { it.name },
        )
        categorySpinner.adapter = catAdapter
        categorySpinner.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                val cat = data.categories[position]
                selectedCategory = cat
                val subAdapter = ArrayAdapter(
                    this@MainActivity,
                    android.R.layout.simple_spinner_dropdown_item,
                    cat.subcategories.map { it.name },
                )
                subcategorySpinner.adapter = subAdapter
                subcategorySpinner.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                    override fun onItemSelected(p2: AdapterView<*>?, v2: View?, pos2: Int, id2: Long) {
                        val sub = cat.subcategories[pos2]
                        selectedSubcategory = sub
                        renderIconStrip(cat.id, sub.id)
                    }

                    override fun onNothingSelected(p2: AdapterView<*>?) {}
                }
            }

            override fun onNothingSelected(parent: AdapterView<*>?) {}
        }
    }

    private fun renderIconStrip(categoryId: String, subcategoryId: String) {
        iconStrip.removeAllViews()
        val items = catalog?.icons?.filter {
            it.categoryId == categoryId && it.subcategoryId == subcategoryId
        }.orEmpty()

        if (selectedIcon == null && items.isNotEmpty()) {
            selectIcon(items.first())
        }

        val density = resources.displayMetrics.density
        for (icon in items) {
            val card = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                gravity = Gravity.CENTER_HORIZONTAL
                val pad = (6 * density).toInt()
                setPadding(pad, pad, pad, pad)
                layoutParams = LinearLayout.LayoutParams(
                    (86 * density).toInt(),
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                ).apply { rightMargin = (6 * density).toInt() }
                background = GradientDrawable().apply {
                    cornerRadius = 10 * density
                    setColor(if (selectedIcon?.id == icon.id) Color.parseColor("#0EA5E9") else Color.parseColor("#1E293B"))
                }
                setOnClickListener {
                    selectIcon(icon)
                    renderIconStrip(categoryId, subcategoryId)
                }
            }

            val iv = ImageView(this).apply {
                layoutParams = LinearLayout.LayoutParams((52 * density).toInt(), (52 * density).toInt())
                scaleType = ImageView.ScaleType.FIT_CENTER
            }
            val tv = TextView(this).apply {
                text = icon.name
                textSize = 10f
                setTextColor(Color.WHITE)
                gravity = Gravity.CENTER
                maxLines = 2
                setPadding(0, (4 * density).toInt(), 0, 0)
            }
            card.addView(iv)
            card.addView(tv)
            iconStrip.addView(card)

            val cached = thumbCache[icon.id]
            if (cached != null) {
                iv.setImageBitmap(cached)
            } else {
                netPool.execute {
                    runCatching {
                        val bytes = api.fetchBytes(api.iconRawUrl(icon.id))
                        BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
                    }.onSuccess { bmp ->
                        if (bmp != null) {
                            thumbCache[icon.id] = bmp
                            runOnUiThread { iv.setImageBitmap(bmp) }
                        }
                    }
                }
            }
        }
    }

    private fun selectIcon(icon: IconItem) {
        selectedIcon = icon
        selectedAssetLabel.text = "Selected: ${icon.name} (${icon.subcategoryName})"
    }

    private fun handleFrameTelemetry(t: FrameTelemetry) {
        if (t.intrinsics != null) latestIntrinsics = t.intrinsics

        trackingBadge.text = when (t.trackingState) {
            "tracking" -> "ARCore 6DoF • tracking (${t.anchorCount} anchored)"
            "initializing" -> "ARCore: initializing (${t.trackingReason})"
            "limited" -> "ARCore: limited (${t.trackingReason})"
            else -> "ARCore: ${t.trackingState}"
        }

        val sid = backendSessionId ?: return
        val trackingKey = "${t.trackingState}|${t.trackingReason}|${t.confidence}"

        if (trackingKey != lastSyncedTrackingKey) {
            lastSyncedTrackingKey = trackingKey
            netPool.execute {
                runCatching {
                    api.updateTracking(sid, t.trackingState, t.trackingReason, t.confidence)
                }
            }
        }

        if (focusBusy) return
        focusBusy = true
        netPool.execute {
            try {
                val res = api.updateFocus(sid, focusNormX, focusNormY, t.hit, t.intrinsics)
                runOnUiThread {
                    focusState = res.focusState
                    val ready = res.focusState == "ready" && res.hasHit
                    applyBtn.isEnabled = ready && selectedIcon != null && !isPlacing
                    moveBtn.isEnabled = ready && activeAnchorId != null && !isPlacing
                    updateReticleVisual(ready, t.trackingState == "tracking")
                    focusBadge.text = when {
                        ready -> String.format(
                            "Surface ready (%s) • %.2f m • %.0f ms",
                            res.surfaceType ?: "surface",
                            res.distanceMeters ?: 0f,
                            res.latencyMs,
                        )
                        t.trackingState != "tracking" -> "Move phone slowly to lock 6DoF tracking…"
                        else -> "Surface: searching • Aim reticle at floor/wall/object"
                    }
                }
            } catch (_: Exception) {
                runOnUiThread {
                    focusState = "unavailable"
                    applyBtn.isEnabled = false
                    moveBtn.isEnabled = false
                    updateReticleVisual(ready = false, tracking = false)
                }
            } finally {
                focusBusy = false
            }
        }
    }

    private fun updateReticleVisual(ready: Boolean, tracking: Boolean) {
        val color = when {
            ready -> Color.parseColor("#22C55E")
            tracking -> Color.parseColor("#F59E0B")
            else -> Color.WHITE
        }
        (reticleRing.background as? GradientDrawable)?.setStroke(
            (2.5f * resources.displayMetrics.density).toInt(),
            color,
        )
        reticleDot.setBackgroundColor(color)
    }

    private fun applySelectedAsset() {
        if (isPlacing) return
        val sid = backendSessionId ?: return
        val icon = selectedIcon ?: run {
            Toast.makeText(this, "Select an asset first.", Toast.LENGTH_SHORT).show()
            return
        }
        isPlacing = true
        applyBtn.isEnabled = false
        netPool.execute {
            runCatching {
                val anchor = api.createAnchor(sid, icon.id, latestIntrinsics)
                val pngBytes = markerPngCache[icon.id] ?: api.fetchBytes(api.markerCompositeUrl(icon.id)).also {
                    markerPngCache[icon.id] = it
                }
                anchor to pngBytes
            }.onSuccess { (anchor, pngBytes) ->
                renderer.placeAnchorOnGl(
                    anchorId = anchor.anchorId,
                    iconId = anchor.iconId,
                    pngBytes = pngBytes,
                    worldX = anchor.x,
                    worldY = anchor.y,
                    worldZ = anchor.z,
                    scale = anchor.scale,
                ) { ok ->
                    isPlacing = false
                    if (ok) {
                        placedAnchors[anchor.anchorId] = anchor
                        activeAnchorId = anchor.anchorId
                        refreshAnchorStrip()
                        assetDrawer.visibility = View.GONE
                    } else {
                        // Keep backend and ARCore strictly synchronized
                        netPool.execute { runCatching { api.removeAnchor(sid, anchor.anchorId) } }
                        Toast.makeText(this, "ARCore failed to create native anchor.", Toast.LENGTH_SHORT).show()
                    }
                }
            }.onFailure { err ->
                runOnUiThread {
                    isPlacing = false
                    Toast.makeText(this, err.message ?: "Placement failed", Toast.LENGTH_SHORT).show()
                }
            }
        }
    }

    private fun moveSelectedAnchor() {
        if (isPlacing) return
        val sid = backendSessionId ?: return
        val targetId = activeAnchorId ?: return
        isPlacing = true
        moveBtn.isEnabled = false
        netPool.execute {
            runCatching { api.repositionAnchor(sid, targetId) }
                .onSuccess { updated ->
                    renderer.repositionAnchorOnGl(
                        updated.anchorId,
                        updated.x,
                        updated.y,
                        updated.z,
                        updated.scale,
                    ) { ok ->
                        isPlacing = false
                        if (ok) {
                            placedAnchors[updated.anchorId] = updated
                            refreshAnchorStrip()
                            Toast.makeText(this, "Moved ${updated.iconName}", Toast.LENGTH_SHORT).show()
                        } else {
                            Toast.makeText(this, "Failed to update native anchor.", Toast.LENGTH_SHORT).show()
                        }
                    }
                }
                .onFailure { err ->
                    runOnUiThread {
                        isPlacing = false
                        Toast.makeText(this, err.message, Toast.LENGTH_SHORT).show()
                    }
                }
        }
    }

    private fun removeSelectedAnchor() {
        val sid = backendSessionId ?: return
        val targetId = activeAnchorId ?: return
        renderer.removeAnchorOnGl(targetId)
        placedAnchors.remove(targetId)
        activeAnchorId = placedAnchors.keys.lastOrNull()
        refreshAnchorStrip()
        netPool.execute { runCatching { api.removeAnchor(sid, targetId) } }
    }

    private fun clearAllAnchors() {
        val sid = backendSessionId
        renderer.clearAllAnchorsOnGl()
        placedAnchors.clear()
        activeAnchorId = null
        refreshAnchorStrip()
        if (sid != null) {
            netPool.execute { runCatching { api.clearAnchors(sid) } }
        }
    }

    private fun refreshAnchorStrip() {
        anchorStrip.removeAllViews()
        if (placedAnchors.isEmpty()) {
            anchorStripScroll.visibility = View.GONE
            moveBtn.visibility = View.GONE
            removeBtn.visibility = View.GONE
            return
        }
        anchorStripScroll.visibility = View.VISIBLE
        moveBtn.visibility = View.VISIBLE
        removeBtn.visibility = View.VISIBLE

        val density = resources.displayMetrics.density
        for (anchor in placedAnchors.values) {
            val chip = Button(this).apply {
                text = anchor.iconName
                textSize = 11f
                isAllCaps = false
                setTextColor(Color.WHITE)
                minWidth = 0
                minimumHeight = 0
                setPadding((10 * density).toInt(), (4 * density).toInt(), (10 * density).toInt(), (4 * density).toInt())
                backgroundTintList = android.content.res.ColorStateList.valueOf(
                    if (anchor.anchorId == activeAnchorId) Color.parseColor("#F59E0B") else Color.parseColor("#334155"),
                )
                setOnClickListener {
                    activeAnchorId = anchor.anchorId
                    refreshAnchorStrip()
                }
            }
            anchorStrip.addView(chip)
        }
    }

    private fun captureAndStamp() {
        val sid = backendSessionId ?: run {
            Toast.makeText(this, "Backend session is not active yet.", Toast.LENGTH_SHORT).show()
            return
        }
        if (!hasPermission(Manifest.permission.ACCESS_FINE_LOCATION)) {
            permissionLauncher.launch(arrayOf(Manifest.permission.ACCESS_FINE_LOCATION))
            return
        }
        captureBtn.isEnabled = false
        captureBtn.text = "GPS…"

        val snapshotAnchors = placedAnchors.values.toList()
        renderer.captureCompositeBitmap(glSurfaceView) { bmpResult ->
            bmpResult.onFailure { err ->
                captureBtn.isEnabled = true
                captureBtn.text = "Capture"
                Toast.makeText(this, err.message ?: "Capture failed", Toast.LENGTH_SHORT).show()
            }.onSuccess { bmp ->
                val jpegBytes = ByteArrayOutputStream().use { bos ->
                    bmp.compress(Bitmap.CompressFormat.JPEG, 92, bos)
                    bos.toByteArray()
                }
                bmp.recycle()

                locationHelper.requestFreshFix { gpsResult ->
                    gpsResult.onFailure { err ->
                        captureBtn.isEnabled = true
                        captureBtn.text = "Capture"
                        Toast.makeText(this, err.message ?: "Fresh GPS unavailable", Toast.LENGTH_LONG).show()
                    }.onSuccess { gps ->
                        captureBtn.text = "Stamp…"
                        val tzId = TimeZone.getDefault().id
                        netPool.execute {
                            runCatching {
                                api.uploadCapture(sid, jpegBytes, snapshotAnchors, gps, tzId)
                            }.onSuccess { resp ->
                                runOnUiThread {
                                    captureBtn.isEnabled = true
                                    captureBtn.text = "Capture"
                                    latestCaptureResponse = resp
                                    val preview = BitmapFactory.decodeByteArray(resp.imageBytes, 0, resp.imageBytes.size)
                                    capturePreviewImage.setImageBitmap(preview)
                                    captureMetaText.text = resp.locationSummary
                                    capturePreviewOverlay.visibility = View.VISIBLE
                                }
                            }.onFailure { err ->
                                runOnUiThread {
                                    captureBtn.isEnabled = true
                                    captureBtn.text = "Capture"
                                    Toast.makeText(this, "Stamp failed: ${err.message}", Toast.LENGTH_LONG).show()
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    private fun saveLatestCaptureToGallery() {
        val resp = latestCaptureResponse ?: return
        val name = "${resp.fileName}.jpg"
        val values = ContentValues().apply {
            put(MediaStore.Images.Media.DISPLAY_NAME, name)
            put(MediaStore.Images.Media.MIME_TYPE, resp.mimeType)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                put(MediaStore.Images.Media.RELATIVE_PATH, "Pictures/GeoTagAR")
                put(MediaStore.Images.Media.IS_PENDING, 1)
            }
        }
        val uri = contentResolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values)
        if (uri == null) {
            Toast.makeText(this, "Failed to create gallery entry.", Toast.LENGTH_SHORT).show()
            return
        }
        runCatching {
            contentResolver.openOutputStream(uri)?.use { it.write(resp.imageBytes) }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                values.clear()
                values.put(MediaStore.Images.Media.IS_PENDING, 0)
                contentResolver.update(uri, values, null, null)
            }
        }.onSuccess {
            Toast.makeText(this, "Saved permanently stamped photo to Pictures/GeoTagAR!", Toast.LENGTH_LONG).show()
        }.onFailure { err ->
            Toast.makeText(this, "Save failed: ${err.message}", Toast.LENGTH_LONG).show()
        }
    }

    private fun hasPermission(permission: String): Boolean =
        ContextCompat.checkSelfPermission(this, permission) == PackageManager.PERMISSION_GRANTED

    companion object {
        private const val PREFS_NAME = "geotag_ar_prefs"
        private const val KEY_SERVER_URL = "server_url"
        private const val DEFAULT_SERVER_URL = "http://10.0.2.2:8000"
    }
}

package com.geotag.ar

import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.DataOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.util.UUID

data class SubcategoryItem(val id: String, val name: String)
data class CategoryItem(val id: String, val name: String, val subcategories: List<SubcategoryItem>)

data class IconItem(
    val id: String,
    val name: String,
    val subtitle: String?,
    val label: String,
    val categoryId: String,
    val categoryName: String,
    val subcategoryId: String,
    val subcategoryName: String,
    val rawUrl: String?,
    val markerUrl: String?,
)

data class CatalogData(val categories: List<CategoryItem>, val icons: List<IconItem>)

data class IntrinsicsData(
    val fx: Float,
    val fy: Float,
    val cx: Float,
    val cy: Float,
    val viewportWidth: Int,
    val viewportHeight: Int,
    val source: String = "calibrated",
) {
    fun toJson(): JSONObject = JSONObject().apply {
        put("fx", fx.toDouble())
        put("fy", fy.toDouble())
        put("cx", cx.toDouble())
        put("cy", cy.toDouble())
        put("viewport_width", viewportWidth.toDouble())
        put("viewport_height", viewportHeight.toDouble())
        put("source", source)
    }
}

data class HitSample(
    val type: String, // "plane" | "feature-point" | "estimated-surface"
    val x: Float,
    val y: Float,
    val z: Float,
    val distanceMeters: Float,
    val acquiredAtMs: Long,
) {
    fun toJson(): JSONObject = JSONObject().apply {
        put("type", type)
        put("position", JSONArray(listOf(x.toDouble(), y.toDouble(), z.toDouble())))
        put("rotation", JSONArray(listOf(0.0, 0.0, 0.0)))
        put("distance_meters", distanceMeters.toDouble())
        put("acquired_at_ms", acquiredAtMs)
    }
}

data class FocusResponse(
    val focusState: String,
    val hasHit: Boolean,
    val distanceMeters: Float?,
    val surfaceType: String?,
    val latencyMs: Double,
)

data class AnchorRecord(
    val anchorId: String,
    val iconId: String,
    val iconName: String,
    val x: Float,
    val y: Float,
    val z: Float,
    val scale: Float,
    val surfaceType: String,
    val isVerified6dof: Boolean,
    val rawJson: JSONObject,
)

data class GpsFixData(
    val latitude: Double,
    val longitude: Double,
    val accuracyMeters: Float,
    val timestampMs: Long,
) {
    fun toJson(): JSONObject = JSONObject().apply {
        put("latitude", latitude)
        put("longitude", longitude)
        put("accuracy_meters", accuracyMeters.toDouble())
        put("timestamp_ms", timestampMs)
    }
}

data class CaptureResponse(
    val imageBytes: ByteArray,
    val mimeType: String,
    val fileName: String,
    val width: Int,
    val height: Int,
    val stamped: Boolean,
    val isVerified6dof: Boolean,
    val locationSummary: String,
)

class ApiException(val code: String, override val message: String, val httpStatus: Int) : Exception(message)

class GeoTagApiClient(var baseUrl: String) {

    private fun normalizeBase(): String = baseUrl.trim().trimEnd('/')

    fun markerCompositeUrl(iconId: String): String {
        val clean = iconId.trimStart('/').removeSuffix(".png")
        return "${normalizeBase()}/api/v1/markers/$clean.png?variant=composite"
    }

    fun iconRawUrl(iconId: String): String {
        val clean = iconId.trimStart('/').removeSuffix(".png")
        return "${normalizeBase()}/api/v1/markers/$clean.png?variant=raw"
    }

    fun fetchBytes(urlStr: String, timeoutMs: Int = 15000): ByteArray {
        val conn = (URL(urlStr).openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = timeoutMs
            readTimeout = timeoutMs
            setRequestProperty("Accept", "image/png,*/*")
        }
        try {
            val code = conn.responseCode
            if (code !in 200..299) {
                throw ApiException("HTTP_$code", "Failed to download $urlStr (HTTP $code)", code)
            }
            return conn.inputStream.use { it.readBytes() }
        } finally {
            conn.disconnect()
        }
    }

    private fun requestJson(
        method: String,
        path: String,
        body: JSONObject? = null,
        timeoutMs: Int = 12000,
    ): JSONObject {
        val url = URL("${normalizeBase()}$path")
        val conn = (url.openConnection() as HttpURLConnection).apply {
            requestMethod = method
            connectTimeout = timeoutMs
            readTimeout = timeoutMs
            setRequestProperty("Accept", "application/json")
            if (body != null) {
                doOutput = true
                setRequestProperty("Content-Type", "application/json; charset=utf-8")
            }
        }
        try {
            if (body != null) {
                conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            }
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: ""
            if (code !in 200..299) {
                throw parseError(code, text)
            }
            return if (text.isBlank()) JSONObject() else JSONObject(text)
        } finally {
            conn.disconnect()
        }
    }

    private fun parseError(httpCode: Int, text: String): ApiException {
        return try {
            val root = JSONObject(text)
            val err = root.optJSONObject("error")
            if (err != null) {
                ApiException(
                    err.optString("code", "ADAPTER_ERROR"),
                    err.optString("message", "Request failed (HTTP $httpCode)"),
                    httpCode,
                )
            } else {
                ApiException("HTTP_$httpCode", root.optString("detail", "HTTP $httpCode"), httpCode)
            }
        } catch (_: Exception) {
            ApiException("HTTP_$httpCode", "HTTP $httpCode: ${text.take(200)}", httpCode)
        }
    }

    fun evaluateAndroidCapability(hasCamera: Boolean, hasArCore: Boolean): Pair<Boolean, String?> {
        val payload = JSONObject().apply {
            put("platform", "android")
            put("has_camera", hasCamera)
            put("has_arcore_or_arkit", hasArCore)
        }
        val res = requestJson("POST", "/api/v1/capabilities/evaluate", payload)
        return res.optBoolean("supported", false) to res.optString("reason").takeIf { it.isNotBlank() && it != "null" }
    }

    fun fetchCatalog(): CatalogData {
        val res = requestJson("GET", "/api/v1/catalog", timeoutMs = 20000)
        val catsArr = res.getJSONArray("categories")
        val categories = ArrayList<CategoryItem>(catsArr.length())
        for (i in 0 until catsArr.length()) {
            val c = catsArr.getJSONObject(i)
            val subsArr = c.getJSONArray("subcategories")
            val subs = ArrayList<SubcategoryItem>(subsArr.length())
            for (j in 0 until subsArr.length()) {
                val s = subsArr.getJSONObject(j)
                subs.add(SubcategoryItem(s.getString("id"), s.getString("name")))
            }
            categories.add(CategoryItem(c.getString("id"), c.getString("name"), subs))
        }

        val iconsArr = res.getJSONArray("icons")
        val icons = ArrayList<IconItem>(iconsArr.length())
        for (i in 0 until iconsArr.length()) {
            val ic = iconsArr.getJSONObject(i)
            icons.add(
                IconItem(
                    id = ic.getString("id"),
                    name = ic.getString("name"),
                    subtitle = ic.optString("subtitle").takeIf { it.isNotBlank() && it != "null" },
                    label = ic.optString("label", ic.getString("name")),
                    categoryId = ic.getString("category_id"),
                    categoryName = ic.getString("category_name"),
                    subcategoryId = ic.getString("subcategory_id"),
                    subcategoryName = ic.getString("subcategory_name"),
                    rawUrl = ic.optString("raw_url").takeIf { it.isNotBlank() && it != "null" },
                    markerUrl = ic.optString("marker_url").takeIf { it.isNotBlank() && it != "null" },
                ),
            )
        }
        return CatalogData(categories, icons)
    }

    fun createSession(initialIconId: String?, intrinsics: IntrinsicsData?): String {
        val payload = JSONObject().apply {
            put("platform", "android")
            put("tracking_source", "arcore")
            put("require_full_world_tracking", true)
            if (initialIconId != null) put("initial_icon_id", initialIconId)
            if (intrinsics != null) put("intrinsics", intrinsics.toJson())
        }
        val res = requestJson("POST", "/api/v1/sessions", payload)
        return res.getString("session_id")
    }

    fun updateTracking(sessionId: String, state: String, reason: String, confidence: Int) {
        val payload = JSONObject().apply {
            put("state", state)
            put("reason", reason)
            put("confidence", confidence.coerceIn(0, 3))
            put("tracking_source", "arcore")
        }
        requestJson("POST", "/api/v1/sessions/$sessionId/tracking", payload, timeoutMs = 6000)
    }

    fun updateFocus(
        sessionId: String,
        normX: Float,
        normY: Float,
        hit: HitSample?,
        intrinsics: IntrinsicsData?,
    ): FocusResponse {
        val payload = JSONObject().apply {
            put("screen_point", JSONObject().apply {
                put("x", normX.toDouble())
                put("y", normY.toDouble())
                put("space", "normalized")
            })
            if (hit != null) put("hit", hit.toJson()) else put("hit", JSONObject.NULL)
            if (intrinsics != null) put("intrinsics", intrinsics.toJson())
        }
        val res = requestJson("POST", "/api/v1/sessions/$sessionId/focus", payload, timeoutMs = 5000)
        val focusedHit = res.optJSONObject("focused_hit")
        return FocusResponse(
            focusState = res.optString("focus_state", "unavailable"),
            hasHit = focusedHit != null,
            distanceMeters = focusedHit?.optDouble("distance_meters")?.takeIf { !it.isNaN() }?.toFloat(),
            surfaceType = focusedHit?.optString("type")?.takeIf { it.isNotBlank() && it != "null" },
            latencyMs = res.optDouble("latency_ms", 0.0),
        )
    }

    fun createAnchor(sessionId: String, iconId: String, intrinsics: IntrinsicsData?): AnchorRecord {
        val payload = JSONObject().apply {
            put("icon_id", iconId)
            put("use_focused_hit", true)
            if (intrinsics != null) put("intrinsics", intrinsics.toJson())
        }
        val res = requestJson("POST", "/api/v1/sessions/$sessionId/anchors", payload)
        return parseAnchor(res)
    }

    fun repositionAnchor(sessionId: String, anchorId: String): AnchorRecord {
        val payload = JSONObject().apply {
            put("use_focused_hit", true)
        }
        val res = requestJson("PATCH", "/api/v1/sessions/$sessionId/anchors/$anchorId", payload)
        return parseAnchor(res)
    }

    fun removeAnchor(sessionId: String, anchorId: String) {
        requestJson("DELETE", "/api/v1/sessions/$sessionId/anchors/$anchorId")
    }

    fun clearAnchors(sessionId: String) {
        requestJson("DELETE", "/api/v1/sessions/$sessionId/anchors")
    }

    fun stopSession(sessionId: String) {
        try {
            requestJson("DELETE", "/api/v1/sessions/$sessionId", timeoutMs = 5000)
        } catch (_: Exception) {
            // Session may already be expired/stopped
        }
    }

    fun uploadCapture(
        sessionId: String,
        imageBytes: ByteArray,
        anchors: List<AnchorRecord>,
        gps: GpsFixData,
        timezoneId: String,
    ): CaptureResponse {
        val boundary = "----GeoTagAR-${UUID.randomUUID()}"
        val crlf = "\r\n"
        val url = URL("${normalizeBase()}/api/v1/captures")
        val conn = (url.openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            doOutput = true
            connectTimeout = 15000
            readTimeout = 30000
            setRequestProperty("Content-Type", "multipart/form-data; boundary=$boundary")
            setRequestProperty("Accept", "application/json")
        }

        val anchorsArray = JSONArray().apply { anchors.forEach { put(it.rawJson) } }
        val bodyBuf = ByteArrayOutputStream()
        DataOutputStream(bodyBuf).use { out ->
            fun addField(name: String, value: String) {
                out.writeBytes("--$boundary$crlf")
                out.writeBytes("Content-Disposition: form-data; name=\"$name\"$crlf$crlf")
                out.write(value.toByteArray(Charsets.UTF_8))
                out.writeBytes(crlf)
            }
            addField("session_id", sessionId)
            addField("anchors_json", anchorsArray.toString())
            addField("gps_json", gps.toJson().toString())
            addField("timezone", timezoneId)
            addField("tracking_source", "arcore")
            addField("require_location", "true")
            addField("require_stamp", "true")
            addField("geocode", "true")
            addField("output_format", "jpeg")

            out.writeBytes("--$boundary$crlf")
            out.writeBytes("Content-Disposition: form-data; name=\"image\"; filename=\"ar_capture.jpg\"$crlf")
            out.writeBytes("Content-Type: image/jpeg$crlf$crlf")
            out.write(imageBytes)
            out.writeBytes(crlf)
            out.writeBytes("--$boundary--$crlf")
        }

        try {
            val payload = bodyBuf.toByteArray()
            conn.setFixedLengthStreamingMode(payload.size)
            conn.outputStream.use { it.write(payload) }

            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: ""
            if (code !in 200..299) {
                throw parseError(code, text)
            }
            val root = JSONObject(text)
            val dataUri = root.getString("image_uri")
            val b64 = dataUri.substringAfter("base64,", "")
            val decoded = android.util.Base64.decode(b64, android.util.Base64.DEFAULT)
            val stamp = root.optJSONObject("location_stamp")
            val summary = buildString {
                if (stamp != null) {
                    val lat = stamp.optDouble("latitude")
                    val lon = stamp.optDouble("longitude")
                    val acc = stamp.optDouble("accuracy_meters")
                    val locName = stamp.optString("location_name").takeIf { it.isNotBlank() && it != "null" }
                    val addr = stamp.optString("address").takeIf { it.isNotBlank() && it != "null" }
                    val local = stamp.optString("local_captured_at").takeIf { it.isNotBlank() && it != "null" }
                    val geoStatus = stamp.optString("geocoding_status", "")
                    append(String.format("%.6f, %.6f (±%.1f m)", lat, lon, acc))
                    if (locName != null) append("\n$locName")
                    if (addr != null) append("\n$addr") else append("\nAddress: $geoStatus")
                    if (local != null) append("\n$local")
                }
                append("\n6DoF verified: ${root.optBoolean("is_verified_6dof", false)} (arcore)")
                append(" • Assets: ${root.optJSONArray("assets")?.length() ?: 0}")
            }
            return CaptureResponse(
                imageBytes = decoded,
                mimeType = root.optString("mime_type", "image/jpeg"),
                fileName = root.optString("file_name", "geotag_ar_${System.currentTimeMillis()}"),
                width = root.optInt("width", 0),
                height = root.optInt("height", 0),
                stamped = root.optBoolean("stamped", false),
                isVerified6dof = root.optBoolean("is_verified_6dof", false),
                locationSummary = summary,
            )
        } finally {
            conn.disconnect()
        }
    }

    private fun parseAnchor(obj: JSONObject): AnchorRecord {
        val pos = obj.getJSONArray("position")
        val scl = obj.getJSONArray("scale")
        return AnchorRecord(
            anchorId = obj.getString("anchor_id"),
            iconId = obj.getString("icon_id"),
            iconName = obj.getString("icon_name"),
            x = pos.getDouble(0).toFloat(),
            y = pos.getDouble(1).toFloat(),
            z = pos.getDouble(2).toFloat(),
            scale = scl.getDouble(0).toFloat(),
            surfaceType = obj.optString("surface_type", "plane"),
            isVerified6dof = obj.optBoolean("is_verified_6dof", false),
            rawJson = obj,
        )
    }
}

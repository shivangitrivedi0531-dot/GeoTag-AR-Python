import Foundation
import UIKit

struct SubcategoryDTO: Decodable, Identifiable, Hashable {
    let id: String
    let name: String
}

struct CategoryDTO: Decodable, Identifiable, Hashable {
    let id: String
    let name: String
    let subcategories: [SubcategoryDTO]
}

struct IconDTO: Decodable, Identifiable, Hashable {
    let id: String
    let name: String
    let subtitle: String?
    let label: String
    let category_id: String
    let category_name: String
    let subcategory_id: String
    let subcategory_name: String
    let raw_url: String?
    let marker_url: String?
}

struct CatalogDTO: Decodable {
    let categories: [CategoryDTO]
    let icons: [IconDTO]
}

struct IntrinsicsDTO: Encodable {
    let fx: Double
    let fy: Double
    let cx: Double
    let cy: Double
    let viewport_width: Double
    let viewport_height: Double
    let source: String = "calibrated"
}

struct HitSampleDTO: Encodable {
    let type: String // "plane" | "feature-point" | "estimated-surface"
    let position: [Double]
    let rotation: [Double]
    let distance_meters: Double
    let acquired_at_ms: Int64
}

struct FocusResponseDTO: Decodable {
    let focus_state: String
    let focused_hit: FocusedHitDTO?
    let latency_ms: Double
}

struct FocusedHitDTO: Decodable {
    let type: String
    let position: [Double]
    let distance_meters: Double?
}

struct AnchorDTO: Decodable, Identifiable {
    var id: String { anchor_id }
    let anchor_id: String
    let icon_id: String
    let icon_name: String
    let icon_subtitle: String?
    let category_id: String
    let category_name: String
    let subcategory_id: String
    let subcategory_name: String
    let position: [Double]
    let rotation: [Double]
    let scale: [Double]
    let surface_type: String
    let tracking_source: String
    let is_verified_6dof: Bool
    let created_at_iso: String
    let updated_at_iso: String
}

private struct AnchorUploadDTO: Encodable {
    let anchor_id: String
    let icon_id: String
    let icon_name: String
    let icon_subtitle: String?
    let category_id: String
    let category_name: String
    let subcategory_id: String
    let subcategory_name: String
    let position: [Double]
    let rotation: [Double]
    let scale: [Double]
    let surface_type: String
    let tracking_source: String
    let is_verified_6dof: Bool
    let created_at_iso: String
    let updated_at_iso: String

    init(_ a: AnchorDTO) {
        self.anchor_id = a.anchor_id
        self.icon_id = a.icon_id
        self.icon_name = a.icon_name
        self.icon_subtitle = a.icon_subtitle
        self.category_id = a.category_id
        self.category_name = a.category_name
        self.subcategory_id = a.subcategory_id
        self.subcategory_name = a.subcategory_name
        self.position = a.position
        self.rotation = a.rotation
        self.scale = a.scale
        self.surface_type = a.surface_type
        self.tracking_source = a.tracking_source
        self.is_verified_6dof = a.is_verified_6dof
        self.created_at_iso = a.created_at_iso
        self.updated_at_iso = a.updated_at_iso
    }
}

struct CaptureResultViewData {
    let image: UIImage
    let summary: String
    let mimeType: String
}

private struct ErrorEnvelope: Decodable {
    struct Inner: Decodable {
        let code: String
        let message: String
    }
    let error: Inner
}

final class GeoTagApiClient {
    var baseUrl: String

    init(baseUrl: String) {
        self.baseUrl = baseUrl.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
    }

    private func cleanBase() -> String {
        baseUrl.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
    }

    func markerUrl(iconId: String, variant: String) -> URL? {
        let stripped = iconId.hasSuffix(".png") ? String(iconId.dropLast(4)) : iconId
        return URL(string: "\(cleanBase())/api/v1/markers/\(stripped).png?variant=\(variant)")
    }

    private func request<T: Decodable>(
        method: String,
        path: String,
        bodyData: Data? = nil,
        contentType: String = "application/json",
        timeout: TimeInterval = 12
    ) async throws -> T {
        guard let url = URL(string: "\(cleanBase())\(path)") else {
            throw URLError(.badURL)
        }
        var req = URLRequest(url: url, timeoutInterval: timeout)
        req.httpMethod = method
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        if let bodyData {
            req.httpBody = bodyData
            req.setValue(contentType, forHTTPHeaderField: "Content-Type")
        }
        let (data, resp) = try await URLSession.shared.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200...299).contains(code) else {
            if let env = try? JSONDecoder().decode(ErrorEnvelope.self, from: data) {
                throw NSError(domain: "GeoTagAR", code: code, userInfo: [NSLocalizedDescriptionKey: "\(env.error.code): \(env.error.message)"])
            }
            let text = String(data: data, encoding: .utf8) ?? "HTTP \(code)"
            throw NSError(domain: "GeoTagAR", code: code, userInfo: [NSLocalizedDescriptionKey: text])
        }
        return try JSONDecoder().decode(T.self, from: data)
    }

    func evaluateIosCapability(hasCamera: Bool, hasARKit: Bool) async throws -> (supported: Bool, reason: String?) {
        struct Req: Encodable {
            let platform = "ios"
            let has_camera: Bool
            let has_arcore_or_arkit: Bool
        }
        struct Resp: Decodable {
            let supported: Bool
            let reason: String?
        }
        let body = try JSONEncoder().encode(Req(has_camera: hasCamera, has_arcore_or_arkit: hasARKit))
        let res: Resp = try await request(method: "POST", path: "/api/v1/capabilities/evaluate", bodyData: body)
        return (res.supported, res.reason)
    }

    func fetchCatalog() async throws -> CatalogDTO {
        try await request(method: "GET", path: "/api/v1/catalog", timeout: 20)
    }

    func createSession(initialIconId: String?, intrinsics: IntrinsicsDTO?) async throws -> String {
        struct Req: Encodable {
            let platform = "ios"
            let tracking_source = "arkit"
            let require_full_world_tracking = true
            let initial_icon_id: String?
            let intrinsics: IntrinsicsDTO?
        }
        struct Resp: Decodable { let session_id: String }
        let body = try JSONEncoder().encode(Req(initial_icon_id: initialIconId, intrinsics: intrinsics))
        let res: Resp = try await request(method: "POST", path: "/api/v1/sessions", bodyData: body)
        return res.session_id
    }

    func updateTracking(sessionId: String, state: String, reason: String, confidence: Int) async throws {
        struct Req: Encodable {
            let state: String
            let reason: String
            let confidence: Int
            let tracking_source = "arkit"
        }
        struct Empty: Decodable {}
        let body = try JSONEncoder().encode(Req(state: state, reason: reason, confidence: confidence))
        let _: Empty = try await request(method: "POST", path: "/api/v1/sessions/\(sessionId)/tracking", bodyData: body, timeout: 6)
    }

    func updateFocus(sessionId: String, normX: Double, normY: Double, hit: HitSampleDTO?, intrinsics: IntrinsicsDTO?) async throws -> FocusResponseDTO {
        struct ScreenPt: Encodable {
            let x: Double
            let y: Double
            let space = "normalized"
        }
        struct Req: Encodable {
            let screen_point: ScreenPt
            let hit: HitSampleDTO?
            let intrinsics: IntrinsicsDTO?
        }
        let body = try JSONEncoder().encode(Req(screen_point: ScreenPt(x: normX, y: normY), hit: hit, intrinsics: intrinsics))
        return try await request(method: "POST", path: "/api/v1/sessions/\(sessionId)/focus", bodyData: body, timeout: 5)
    }

    func createAnchor(sessionId: String, iconId: String, intrinsics: IntrinsicsDTO?) async throws -> AnchorDTO {
        struct Req: Encodable {
            let icon_id: String
            let use_focused_hit = true
            let intrinsics: IntrinsicsDTO?
        }
        let body = try JSONEncoder().encode(Req(icon_id: iconId, intrinsics: intrinsics))
        return try await request(method: "POST", path: "/api/v1/sessions/\(sessionId)/anchors", bodyData: body)
    }

    func repositionAnchor(sessionId: String, anchorId: String) async throws -> AnchorDTO {
        struct Req: Encodable { let use_focused_hit = true }
        let body = try JSONEncoder().encode(Req())
        return try await request(method: "PATCH", path: "/api/v1/sessions/\(sessionId)/anchors/\(anchorId)", bodyData: body)
    }

    func removeAnchor(sessionId: String, anchorId: String) async {
        guard let url = URL(string: "\(cleanBase())/api/v1/sessions/\(sessionId)/anchors/\(anchorId)") else { return }
        var req = URLRequest(url: url, timeoutInterval: 6)
        req.httpMethod = "DELETE"
        _ = try? await URLSession.shared.data(for: req)
    }

    func clearAnchors(sessionId: String) async {
        guard let url = URL(string: "\(cleanBase())/api/v1/sessions/\(sessionId)/anchors") else { return }
        var req = URLRequest(url: url, timeoutInterval: 6)
        req.httpMethod = "DELETE"
        _ = try? await URLSession.shared.data(for: req)
    }

    func stopSession(sessionId: String) async {
        guard let url = URL(string: "\(cleanBase())/api/v1/sessions/\(sessionId)") else { return }
        var req = URLRequest(url: url, timeoutInterval: 5)
        req.httpMethod = "DELETE"
        _ = try? await URLSession.shared.data(for: req)
    }

    func downloadImageData(iconId: String, variant: String) async throws -> Data {
        guard let url = markerUrl(iconId: iconId, variant: variant) else { throw URLError(.badURL) }
        let (data, resp) = try await URLSession.shared.data(from: url)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200...299).contains(code) else {
            throw NSError(domain: "GeoTagAR", code: code, userInfo: [NSLocalizedDescriptionKey: "Failed to load marker PNG (HTTP \(code))."])
        }
        return data
    }

    func uploadCapture(
        sessionId: String,
        jpegData: Data,
        anchors: [AnchorDTO],
        gps: GpsFixPayload,
        timezoneId: String
    ) async throws -> CaptureResultViewData {
        let boundary = "----GeoTagAR-\(UUID().uuidString)"
        guard let url = URL(string: "\(cleanBase())/api/v1/captures") else { throw URLError(.badURL) }

        let encoder = JSONEncoder()
        let gpsStr = String(data: try encoder.encode(gps), encoding: .utf8) ?? "{}"
        let anchorsStr = String(data: try encoder.encode(anchors.map(AnchorUploadDTO.init)), encoding: .utf8) ?? "[]"

        var body = Data()
        func field(_ name: String, _ value: String) {
            body.append("--\(boundary)\r\n".data(using: .utf8)!)
            body.append("Content-Disposition: form-data; name=\"\(name)\"\r\n\r\n".data(using: .utf8)!)
            body.append("\(value)\r\n".data(using: .utf8)!)
        }

        field("session_id", sessionId)
        field("anchors_json", anchorsStr)
        field("gps_json", gpsStr)
        field("timezone", timezoneId)
        field("tracking_source", "arkit")
        field("require_location", "true")
        field("require_stamp", "true")
        field("geocode", "true")
        field("output_format", "jpeg")

        body.append("--\(boundary)\r\n".data(using: .utf8)!)
        body.append("Content-Disposition: form-data; name=\"image\"; filename=\"ar_capture.jpg\"\r\n".data(using: .utf8)!)
        body.append("Content-Type: image/jpeg\r\n\r\n".data(using: .utf8)!)
        body.append(jpegData)
        body.append("\r\n--\(boundary)--\r\n".data(using: .utf8)!)

        var req = URLRequest(url: url, timeoutInterval: 30)
        req.httpMethod = "POST"
        req.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        req.httpBody = body

        let (data, resp) = try await URLSession.shared.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200...299).contains(code) else {
            if let env = try? JSONDecoder().decode(ErrorEnvelope.self, from: data) {
                throw NSError(domain: "GeoTagAR", code: code, userInfo: [NSLocalizedDescriptionKey: "\(env.error.code): \(env.error.message)"])
            }
            throw NSError(domain: "GeoTagAR", code: code, userInfo: [NSLocalizedDescriptionKey: "Capture HTTP \(code)"])
        }

        struct StampDTO: Decodable {
            let latitude: Double
            let longitude: Double
            let accuracy_meters: Double
            let location_name: String?
            let address: String?
            let local_captured_at: String?
            let geocoding_status: String
        }
        struct CapResp: Decodable {
            let image_uri: String
            let mime_type: String
            let is_verified_6dof: Bool
            let location_stamp: StampDTO?
        }
        let parsed = try JSONDecoder().decode(CapResp.self, from: data)
        let b64 = parsed.image_uri.components(separatedBy: "base64,").last ?? ""
        guard let imgData = Data(base64Encoded: b64), let img = UIImage(data: imgData) else {
            throw NSError(domain: "GeoTagAR", code: 500, userInfo: [NSLocalizedDescriptionKey: "Failed to decode stamped image."])
        }

        var lines: [String] = []
        if let st = parsed.location_stamp {
            lines.append(String(format: "%.6f, %.6f (±%.1f m)", st.latitude, st.longitude, st.accuracy_meters))
            if let name = st.location_name, !name.isEmpty { lines.append(name) }
            lines.append(st.address ?? "Address: \(st.geocoding_status)")
            if let local = st.local_captured_at { lines.append(local) }
        }
        lines.append("6DoF verified: \(parsed.is_verified_6dof) (arkit) • Assets: \(anchors.count)")
        return CaptureResultViewData(image: img, summary: lines.joined(separator: "\n"), mimeType: parsed.mime_type)
    }
}

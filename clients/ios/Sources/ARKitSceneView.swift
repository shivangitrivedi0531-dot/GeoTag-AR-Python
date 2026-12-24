import SwiftUI
import ARKit
import SceneKit
import simd

struct ARFrameTelemetry {
    let trackingState: String
    let trackingReason: String
    let confidence: Int
    let hit: HitSampleDTO?
    let intrinsics: IntrinsicsDTO?
    let anchorCount: Int
}

final class ARKitController: NSObject, ARSCNViewDelegate, ARSessionDelegate {
    weak var scnView: ARSCNView?
    var onTelemetry: ((ARFrameTelemetry) -> Void)?

    private let focusNormX: CGFloat = 0.5
    private let focusNormY: CGFloat = 0.45

    private var anchorObjects: [String: ARAnchor] = [:]
    private var anchorNodes: [String: SCNNode] = [:]
    private var anchorIdByUUID: [UUID: String] = [:]
    private var lastTelemetryAt: TimeInterval = 0
    private var lastTrackingKey: String = ""
    private var hasHadNormal = false

    var isWorldTrackingSupported: Bool {
        ARWorldTrackingConfiguration.isSupported
    }

    func startSession() {
        guard let view = scnView else { return }
        guard ARWorldTrackingConfiguration.isSupported else {
            onTelemetry?(ARFrameTelemetry(
                trackingState: "idle",
                trackingReason: "unknown",
                confidence: 0,
                hit: nil,
                intrinsics: nil,
                anchorCount: 0
            ))
            return
        }
        let config = ARWorldTrackingConfiguration()
        config.planeDetection = [.horizontal, .vertical]
        config.isAutoFocusEnabled = true
        if ARWorldTrackingConfiguration.supportsSceneReconstruction(.mesh) {
            config.sceneReconstruction = .mesh
        }
        if ARWorldTrackingConfiguration.supportsFrameSemantics(.sceneDepth) {
            config.frameSemantics.insert(.sceneDepth)
        }
        view.session.run(config, options: [.resetTracking, .removeExistingAnchors])
    }

    func stopAndClearSession() {
        clearAllAnchors()
        hasHadNormal = false
        lastTrackingKey = ""
        scnView?.session.pause()
    }

    func placeAnchor(anchorId: String, position: [Double], scale: Float, image: UIImage) -> Bool {
        guard let view = scnView, position.count == 3 else { return false }
        removeAnchor(anchorId: anchorId)

        var transform = matrix_identity_float4x4
        transform.columns.3 = SIMD4<Float>(Float(position[0]), Float(position[1]), Float(position[2]), 1)
        let arAnchor = ARAnchor(name: anchorId, transform: transform)
        anchorObjects[anchorId] = arAnchor
        anchorIdByUUID[arAnchor.identifier] = anchorId

        let node = buildMarkerNode(image: image, scale: scale)
        anchorNodes[anchorId] = node
        view.session.add(anchor: arAnchor)
        return true
    }

    func repositionAnchor(anchorId: String, position: [Double], scale: Float) -> Bool {
        guard let view = scnView, let existingNode = anchorNodes[anchorId], position.count == 3 else { return false }
        existingNode.removeFromParentNode()
        if let old = anchorObjects[anchorId] {
            view.session.remove(anchor: old)
            anchorIdByUUID.removeValue(forKey: old.identifier)
        }
        var transform = matrix_identity_float4x4
        transform.columns.3 = SIMD4<Float>(Float(position[0]), Float(position[1]), Float(position[2]), 1)
        let newAnchor = ARAnchor(name: anchorId, transform: transform)
        anchorObjects[anchorId] = newAnchor
        anchorIdByUUID[newAnchor.identifier] = anchorId
        existingNode.scale = SCNVector3(scale, scale, scale)
        view.session.add(anchor: newAnchor)
        return true
    }

    func removeAnchor(anchorId: String) {
        if let old = anchorObjects.removeValue(forKey: anchorId) {
            anchorIdByUUID.removeValue(forKey: old.identifier)
            scnView?.session.remove(anchor: old)
        }
        if let node = anchorNodes.removeValue(forKey: anchorId) {
            node.removeFromParentNode()
        }
    }

    func clearAllAnchors() {
        for (_, old) in anchorObjects {
            scnView?.session.remove(anchor: old)
        }
        anchorObjects.removeAll()
        anchorIdByUUID.removeAll()
        for (_, node) in anchorNodes {
            node.removeFromParentNode()
        }
        anchorNodes.removeAll()
    }

    /// Captures clean native AR camera + world-anchored markers (SwiftUI reticle/HUD excluded).
    func snapshotCompositeImage() -> UIImage? {
        scnView?.snapshot()
    }

    /// Exact 512x768 unified marker quad with green pin center (256, 728) at local (0, 0, 0),
    /// billboarded around vertical Y-axis only (strictly upright).
    private func buildMarkerNode(image: UIImage, scale: Float) -> SCNNode {
        let markerW: CGFloat = 0.96
        let markerH: CGFloat = markerW * (768.0 / 512.0) // 1.44
        let plane = SCNPlane(width: markerW, height: markerH)
        let mat = SCNMaterial()
        mat.diffuse.contents = image
        mat.lightingModel = .constant
        mat.isDoubleSided = true
        mat.writesToDepthBuffer = false
        mat.readsFromDepthBuffer = false
        plane.materials = [mat]

        let planeNode = SCNNode(geometry: plane)
        // Pin center is 40 px above the bottom edge of 768 px image
        let pinOffsetY = Float(markerH * (0.5 - 40.0 / 768.0))
        planeNode.position = SCNVector3(0, pinOffsetY, 0)

        let container = SCNNode()
        container.scale = SCNVector3(scale, scale, scale)
        let billboard = SCNBillboardConstraint()
        billboard.freeAxes = .Y
        container.constraints = [billboard]
        container.addChildNode(planeNode)
        return container
    }

    func renderer(_ renderer: SCNSceneRenderer, didAdd node: SCNNode, for anchor: ARAnchor) {
        guard let id = anchorIdByUUID[anchor.identifier], let markerNode = anchorNodes[id] else { return }
        DispatchQueue.main.async {
            node.addChildNode(markerNode)
        }
    }

    func session(_ session: ARSession, didUpdate frame: ARFrame) {
        let now = Date().timeIntervalSince1970
        let mapped = mapTracking(frame.camera.trackingState)
        let key = "\(mapped.state)|\(mapped.reason)|\(mapped.conf)"
        guard key != lastTrackingKey || (now - lastTelemetryAt) >= 0.24 else { return }
        lastTrackingKey = key
        lastTelemetryAt = now

        // Perform UIView-bound raycast & viewport projection strictly on Main Thread
        // to satisfy UIKit/Main Thread Checker and match the visible SwiftUI reticle.
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            let hit = mapped.state == "tracking" ? self.performRaycast(frame: frame) : nil
            let intrinsics = self.extractIntrinsics(frame: frame)
            let telemetry = ARFrameTelemetry(
                trackingState: mapped.state,
                trackingReason: mapped.reason,
                confidence: mapped.conf,
                hit: hit,
                intrinsics: intrinsics,
                anchorCount: self.anchorObjects.count
            )
            self.onTelemetry?(telemetry)
        }
    }

    private func mapTracking(_ ts: ARCamera.TrackingState) -> (state: String, reason: String, conf: Int) {
        switch ts {
        case .normal:
            hasHadNormal = true
            return ("tracking", "none", 3)
        case .notAvailable:
            return ("lost", "unknown", 0)
        case .limited(let reason):
            switch reason {
            case .initializing:
                return (hasHadNormal ? "limited" : "initializing", "initializing", hasHadNormal ? 1 : 0)
            case .excessiveMotion:
                return ("limited", "excessive-motion", 1)
            case .insufficientFeatures:
                return ("limited", "insufficient-features", 1)
            case .relocalizing:
                return ("limited", "relocalizing", 1)
            @unknown default:
                return ("limited", "unknown", 1)
            }
        }
    }

    private func performRaycast(frame: ARFrame) -> HitSampleDTO? {
        guard let view = scnView else { return nil }
        let pt = CGPoint(x: view.bounds.width * focusNormX, y: view.bounds.height * focusNormY)
        let camCol = frame.camera.transform.columns.3
        let camPos = SIMD3<Float>(camCol.x, camCol.y, camCol.z)
        let nowMs = Int64(Date().timeIntervalSince1970 * 1000)

        let planeQuery = view.raycastQuery(from: pt, allowing: .existingPlaneGeometry, alignment: .any)
        if let q = planeQuery, let first = view.session.raycast(q).first {
            let pCol = first.worldTransform.columns.3
            let pos = SIMD3<Float>(pCol.x, pCol.y, pCol.z)
            let dist = simd_distance(camPos, pos)
            if dist >= 0.4 && dist <= 15.0 {
                return HitSampleDTO(
                    type: "plane",
                    position: [Double(pos.x), Double(pos.y), Double(pos.z)],
                    rotation: [0, 0, 0],
                    distance_meters: Double(dist),
                    acquired_at_ms: nowMs
                )
            }
        }

        let estQuery = view.raycastQuery(from: pt, allowing: .estimatedPlane, alignment: .any)
        if let q = estQuery, let first = view.session.raycast(q).first {
            let pCol = first.worldTransform.columns.3
            let pos = SIMD3<Float>(pCol.x, pCol.y, pCol.z)
            let dist = simd_distance(camPos, pos)
            if dist >= 0.4 && dist <= 15.0 {
                return HitSampleDTO(
                    type: "estimated-surface",
                    position: [Double(pos.x), Double(pos.y), Double(pos.z)],
                    rotation: [0, 0, 0],
                    distance_meters: Double(dist),
                    acquired_at_ms: nowMs
                )
            }
        }
        return nil
    }

    private func extractIntrinsics(frame: ARFrame) -> IntrinsicsDTO? {
        guard let view = scnView else { return nil }
        let vw = view.bounds.width
        let vh = view.bounds.height
        guard vw > 0 && vh > 0 else { return nil }
        // Derive viewport-matched fx/fy from ARKit's exact portrait projection matrix
        // so crop & rotation match rendered markers identically.
        let proj = frame.camera.projectionMatrix(for: .portrait, viewportSize: view.bounds.size, zNear: 0.1, zFar: 50.0)
        let m0 = Double(proj.columns.0.x)
        let m5 = Double(proj.columns.1.y)
        guard m0 > 0 && m5 > 0 else { return nil }
        return IntrinsicsDTO(
            fx: Double(vw) * m0 * 0.5,
            fy: Double(vh) * m5 * 0.5,
            cx: Double(vw) * 0.5,
            cy: Double(vh) * 0.5,
            viewport_width: Double(vw),
            viewport_height: Double(vh)
        )
    }
}

struct ARKitSceneView: UIViewRepresentable {
    let controller: ARKitController

    func makeUIView(context: Context) -> ARSCNView {
        let view = ARSCNView(frame: .zero)
        view.automaticallyUpdatesLighting = true
        view.autoenablesDefaultLighting = true
        view.delegate = controller
        view.session.delegate = controller
        controller.scnView = view
        controller.startSession()
        return view
    }

    func updateUIView(_ uiView: ARSCNView, context: Context) {}

    static func dismantleUIView(_ uiView: ARSCNView, coordinator: ()) {
        uiView.session.pause()
    }
}

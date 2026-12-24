import SwiftUI
import AVFoundation
import Photos

struct ContentView: View {
    @StateObject private var vm = GeoTagARViewModel()
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        ZStack {
            ARKitSceneView(controller: vm.arController)
                .ignoresSafeArea()

            // Focus reticle at normalized (0.5, 0.45) — excluded from ARSCNView.snapshot()
            GeometryReader { geo in
                ZStack {
                    Circle()
                        .stroke(vm.reticleColor, lineWidth: 2.5)
                        .frame(width: 44, height: 44)
                    Circle()
                        .fill(vm.reticleColor)
                        .frame(width: 6, height: 6)
                }
                .position(x: geo.size.width * 0.5, y: geo.size.height * 0.45)
                .allowsHitTesting(false)
            }
            .ignoresSafeArea()

            VStack(spacing: 8) {
                HStack(spacing: 8) {
                    Text(vm.trackingText)
                        .font(.caption.bold())
                        .padding(.horizontal, 12)
                        .padding(.vertical, 7)
                        .background(Color.black.opacity(0.68))
                        .clipShape(Capsule())
                    Spacer()
                    Button("API") { vm.showServerAlert = true }
                        .font(.caption.bold())
                        .padding(.horizontal, 12)
                        .padding(.vertical, 7)
                        .background(Color.gray.opacity(0.75))
                        .clipShape(Capsule())
                    Button("Assets (\(vm.allIcons.count))") { vm.showCatalogSheet = true }
                        .font(.caption.bold())
                        .padding(.horizontal, 12)
                        .padding(.vertical, 7)
                        .background(Color.blue)
                        .clipShape(Capsule())
                }

                HStack {
                    Text(vm.focusText)
                        .font(.caption2)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 4)
                        .background(Color.black.opacity(0.65))
                        .clipShape(Capsule())
                    Spacer()
                }

                if !vm.placedAnchors.isEmpty {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(vm.placedAnchors) { anchor in
                                Button(anchor.icon_name) {
                                    vm.activeAnchorId = anchor.anchor_id
                                }
                                .font(.caption2.bold())
                                .padding(.horizontal, 10)
                                .padding(.vertical, 5)
                                .background(vm.activeAnchorId == anchor.anchor_id ? Color.orange : Color.black.opacity(0.65))
                                .foregroundColor(.white)
                                .clipShape(Capsule())
                            }
                        }
                    }
                }

                Spacer()

                HStack(spacing: 6) {
                    Button("Apply Asset") { Task { await vm.applySelectedAsset() } }
                        .disabled(!vm.canPlace)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 10)
                        .background(vm.canPlace ? Color.green : Color.gray.opacity(0.5))
                        .foregroundColor(.black)
                        .font(.caption.bold())
                        .clipShape(RoundedRectangle(cornerRadius: 10))

                    if vm.activeAnchorId != nil {
                        Button("Move") { Task { await vm.moveSelectedAnchor() } }
                            .disabled(!vm.canMove)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 10)
                            .background(vm.canMove ? Color.orange : Color.gray.opacity(0.5))
                            .foregroundColor(.black)
                            .font(.caption.bold())
                            .clipShape(RoundedRectangle(cornerRadius: 10))

                        Button("Remove") { Task { await vm.removeSelectedAnchor() } }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 10)
                            .background(Color.red)
                            .foregroundColor(.white)
                            .font(.caption.bold())
                            .clipShape(RoundedRectangle(cornerRadius: 10))
                    }

                    Button(vm.captureButtonLabel) { vm.captureAndStamp() }
                        .disabled(vm.isCapturing)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 10)
                        .background(Color.cyan)
                        .foregroundColor(.black)
                        .font(.caption.bold())
                        .clipShape(RoundedRectangle(cornerRadius: 10))

                    Button("Clear") { Task { await vm.clearAll() } }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 10)
                        .background(Color.gray.opacity(0.75))
                        .foregroundColor(.white)
                        .font(.caption.bold())
                        .clipShape(RoundedRectangle(cornerRadius: 10))
                }
                .padding(8)
                .background(Color.black.opacity(0.72))
                .clipShape(RoundedRectangle(cornerRadius: 14))

                Text(vm.selectedLabel)
                    .font(.caption2)
                    .foregroundColor(.white.opacity(0.9))
            }
            .padding(12)

            if let capture = vm.capturePreview {
                ZStack {
                    Color.black.opacity(0.92).ignoresSafeArea()
                    VStack(spacing: 12) {
                        Image(uiImage: capture.image)
                            .resizable()
                            .scaledToFit()
                        Text(capture.summary)
                            .font(.caption)
                            .padding(10)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(Color.gray.opacity(0.25))
                            .clipShape(RoundedRectangle(cornerRadius: 10))
                        HStack(spacing: 12) {
                            Button("Save to Photos") { vm.saveCaptureToPhotos(capture.image) }
                                .padding()
                                .frame(maxWidth: .infinity)
                                .background(Color.green)
                                .foregroundColor(.black)
                                .font(.subheadline.bold())
                                .clipShape(RoundedRectangle(cornerRadius: 12))
                            Button("Close") { vm.capturePreview = nil }
                                .padding()
                                .frame(maxWidth: .infinity)
                                .background(Color.gray.opacity(0.6))
                                .foregroundColor(.white)
                                .font(.subheadline.bold())
                                .clipShape(RoundedRectangle(cornerRadius: 12))
                        }
                    }
                    .padding(16)
                }
            }
        }
        .sheet(isPresented: $vm.showCatalogSheet) {
            CatalogSheetView(vm: vm)
        }
        .alert("FastAPI Backend URL", isPresented: $vm.showServerAlert) {
            TextField("https://your-backend.example.com", text: $vm.draftServerUrl)
            Button("Save") { Task { await vm.applyServerUrl() } }
            Button("Cancel", role: .cancel) {}
        }
        .alert("Notice", isPresented: Binding(
            get: { vm.toastMessage != nil },
            set: { if !$0 { vm.toastMessage = nil } }
        )) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(vm.toastMessage ?? "")
        }
        .onAppear { vm.onAppear() }
        .onChange(of: scenePhase) { phase in
            if phase != .active {
                Task { await vm.stopSessionAndClear() }
            } else {
                vm.arController.startSession()
                Task { await vm.ensureBackendSession() }
            }
        }
    }
}

private struct CatalogSheetView: View {
    @ObservedObject var vm: GeoTagARViewModel
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationView {
            VStack(spacing: 10) {
                if !vm.categories.isEmpty {
                    Picker("Category", selection: $vm.selectedCategoryId) {
                        ForEach(vm.categories) { cat in
                            Text(cat.name).tag(cat.id)
                        }
                    }
                    .pickerStyle(.menu)

                    if let cat = vm.categories.first(where: { $0.id == vm.selectedCategoryId }) {
                        Picker("Subcategory", selection: $vm.selectedSubcategoryId) {
                            ForEach(cat.subcategories) { sub in
                                Text(sub.name).tag(sub.id)
                            }
                        }
                        .pickerStyle(.menu)
                    }
                }

                List(vm.filteredIcons) { icon in
                    Button {
                        vm.selectIcon(icon)
                        dismiss()
                    } label: {
                        HStack(spacing: 12) {
                            AsyncImage(url: vm.api.markerUrl(iconId: icon.id, variant: "raw")) { img in
                                img.resizable().scaledToFit()
                            } placeholder: {
                                Color.gray.opacity(0.2)
                            }
                            .frame(width: 44, height: 44)
                            VStack(alignment: .leading) {
                                Text(icon.name).font(.subheadline.bold()).foregroundColor(.primary)
                                Text(icon.subcategory_name).font(.caption).foregroundColor(.secondary)
                            }
                            Spacer()
                            if vm.selectedIcon?.id == icon.id {
                                Image(systemName: "checkmark.circle.fill").foregroundColor(.green)
                            }
                        }
                    }
                }
            }
            .navigationTitle("Engineering Assets (\(vm.allIcons.count))")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close") { dismiss() }
                }
            }
        }
    }
}

@MainActor
final class GeoTagARViewModel: ObservableObject {
    let arController = ARKitController()
    let locationHelper = LocationHelper()
    let api: GeoTagApiClient

    @Published var categories: [CategoryDTO] = []
    @Published var allIcons: [IconDTO] = []
    @Published var selectedCategoryId: String = "" {
        didSet {
            if let cat = categories.first(where: { $0.id == selectedCategoryId }),
               let firstSub = cat.subcategories.first {
                selectedSubcategoryId = firstSub.id
            }
        }
    }
    @Published var selectedSubcategoryId: String = ""
    @Published var selectedIcon: IconDTO?

    @Published var trackingText = "ARKit: initializing…"
    @Published var focusText = "Surface: searching • Move phone gently"
    @Published var reticleColor: Color = .white
    @Published var canFocusReady = false
    @Published var placedAnchors: [AnchorDTO] = []
    @Published var activeAnchorId: String?

    @Published var showCatalogSheet = false
    @Published var showServerAlert = false
    @Published var draftServerUrl: String
    @Published var toastMessage: String?
    @Published var isCapturing = false
    @Published var isPlacing = false
    @Published var captureButtonLabel = "Capture"
    @Published var capturePreview: CaptureResultViewData?

    private var backendSessionId: String?
    private var latestIntrinsics: IntrinsicsDTO?
    private var lastSyncedTrackingKey = ""
    private var focusBusy = false
    private var markerCache: [String: UIImage] = [:]

    private static let prefsKey = "geotag_ar_server_url"
    private static let defaultUrl = "https://your-fastapi-server.example.com"

    init() {
        let saved = UserDefaults.standard.string(forKey: Self.prefsKey) ?? Self.defaultUrl
        self.api = GeoTagApiClient(baseUrl: saved)
        self.draftServerUrl = saved
    }

    var canPlace: Bool { canFocusReady && selectedIcon != nil && !isPlacing }
    var canMove: Bool { canFocusReady && activeAnchorId != nil && !isPlacing }
    var selectedLabel: String {
        if let ic = selectedIcon {
            return "Selected: \(ic.name) (\(ic.subcategory_name))"
        }
        return allIcons.isEmpty ? "Tap API to set FastAPI backend URL" : "Select an asset"
    }

    var filteredIcons: [IconDTO] {
        allIcons.filter { $0.category_id == selectedCategoryId && $0.subcategory_id == selectedSubcategoryId }
    }

    func onAppear() {
        locationHelper.requestPermissionIfNeeded()
        arController.onTelemetry = { [weak self] t in
            self?.handleTelemetry(t)
        }
        Task {
            await loadCatalog()
            await ensureBackendSession()
        }
    }

    func applyServerUrl() async {
        let clean = draftServerUrl.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard clean.hasPrefix("http://") || clean.hasPrefix("https://") else {
            toastMessage = "URL must start with http:// or https://"
            return
        }
        UserDefaults.standard.set(clean, forKey: Self.prefsKey)
        api.baseUrl = clean
        markerCache.removeAll()
        await stopSessionAndClear()
        arController.startSession()
        await loadCatalog()
        await ensureBackendSession()
    }

    func loadCatalog() async {
        do {
            let data = try await api.fetchCatalog()
            categories = data.categories
            allIcons = data.icons
            if let firstCat = data.categories.first {
                selectedCategoryId = firstCat.id
                if let firstSub = firstCat.subcategories.first {
                    selectedSubcategoryId = firstSub.id
                }
            }
            if selectedIcon == nil { selectedIcon = data.icons.first }
        } catch {
            toastMessage = "Catalog load failed: \(error.localizedDescription)"
        }
    }

    func selectIcon(_ icon: IconDTO) {
        selectedIcon = icon
    }

    func ensureBackendSession() async {
        guard backendSessionId == nil else { return }
        let camStatus = AVCaptureDevice.authorizationStatus(for: .video)
        let hasCam = camStatus != .denied && camStatus != .restricted
        do {
            let cap = try await api.evaluateIosCapability(hasCamera: hasCam, hasARKit: arController.isWorldTrackingSupported)
            guard cap.supported else {
                trackingText = cap.reason ?? "ARKit unsupported"
                return
            }
            let sid = try await api.createSession(initialIconId: selectedIcon?.id, intrinsics: latestIntrinsics)
            backendSessionId = sid
            lastSyncedTrackingKey = ""
        } catch {
            trackingText = "API offline (tap API)"
        }
    }

    private func handleTelemetry(_ t: ARFrameTelemetry) {
        if let intr = t.intrinsics { latestIntrinsics = intr }
        trackingText = t.trackingState == "tracking"
            ? "ARKit 6DoF • tracking (\(t.anchorCount) anchored)"
            : "ARKit: \(t.trackingState) (\(t.trackingReason))"

        guard let sid = backendSessionId else { return }
        let key = "\(t.trackingState)|\(t.trackingReason)|\(t.confidence)"
        if key != lastSyncedTrackingKey {
            lastSyncedTrackingKey = key
            Task {
                try? await api.updateTracking(sessionId: sid, state: t.trackingState, reason: t.trackingReason, confidence: t.confidence)
            }
        }

        guard !focusBusy else { return }
        focusBusy = true
        Task {
            defer { focusBusy = false }
            do {
                let res = try await api.updateFocus(sessionId: sid, normX: 0.5, normY: 0.45, hit: t.hit, intrinsics: t.intrinsics)
                let ready = res.focus_state == "ready" && res.focused_hit != nil
                canFocusReady = ready
                reticleColor = ready ? .green : (t.trackingState == "tracking" ? .orange : .white)
                if ready, let h = res.focused_hit {
                    focusText = String(format: "Surface ready (%@) • %.2f m • %.0f ms", h.type, h.distance_meters ?? 0, res.latency_ms)
                } else if t.trackingState != "tracking" {
                    focusText = "Move phone slowly to lock 6DoF tracking…"
                } else {
                    focusText = "Surface: searching • Aim reticle at floor/wall/object"
                }
            } catch {
                canFocusReady = false
                reticleColor = .white
            }
        }
    }

    func applySelectedAsset() async {
        guard !isPlacing, let sid = backendSessionId, let icon = selectedIcon else { return }
        isPlacing = true
        defer { isPlacing = false }
        do {
            let anchor = try await api.createAnchor(sessionId: sid, iconId: icon.id, intrinsics: latestIntrinsics)
            let img: UIImage
            if let cached = markerCache[icon.id] {
                img = cached
            } else {
                let data = try await api.downloadImageData(iconId: icon.id, variant: "composite")
                guard let decoded = UIImage(data: data) else {
                    await api.removeAnchor(sessionId: sid, anchorId: anchor.anchor_id)
                    throw NSError(domain: "GeoTagAR", code: 500, userInfo: [NSLocalizedDescriptionKey: "Invalid marker PNG."])
                }
                markerCache[icon.id] = decoded
                img = decoded
            }
            let scale = Float(anchor.scale.first ?? 0.3)
            let ok = arController.placeAnchor(anchorId: anchor.anchor_id, position: anchor.position, scale: scale, image: img)
            if ok {
                placedAnchors.append(anchor)
                activeAnchorId = anchor.anchor_id
            } else {
                await api.removeAnchor(sessionId: sid, anchorId: anchor.anchor_id)
                toastMessage = "ARKit failed to create native anchor."
            }
        } catch {
            toastMessage = error.localizedDescription
        }
    }

    func moveSelectedAnchor() async {
        guard !isPlacing, let sid = backendSessionId, let id = activeAnchorId else { return }
        isPlacing = true
        defer { isPlacing = false }
        do {
            let updated = try await api.repositionAnchor(sessionId: sid, anchorId: id)
            let scale = Float(updated.scale.first ?? 0.3)
            if arController.repositionAnchor(anchorId: id, position: updated.position, scale: scale),
               let idx = placedAnchors.firstIndex(where: { $0.anchor_id == id }) {
                placedAnchors[idx] = updated
            }
        } catch {
            toastMessage = error.localizedDescription
        }
    }

    func removeSelectedAnchor() async {
        guard let sid = backendSessionId, let id = activeAnchorId else { return }
        arController.removeAnchor(anchorId: id)
        placedAnchors.removeAll { $0.anchor_id == id }
        activeAnchorId = placedAnchors.last?.anchor_id
        await api.removeAnchor(sessionId: sid, anchorId: id)
    }

    func clearAll() async {
        arController.clearAllAnchors()
        placedAnchors.removeAll()
        activeAnchorId = nil
        if let sid = backendSessionId {
            await api.clearAnchors(sessionId: sid)
        }
    }

    func stopSessionAndClear() async {
        arController.stopAndClearSession()
        placedAnchors.removeAll()
        activeAnchorId = nil
        lastSyncedTrackingKey = ""
        if let sid = backendSessionId {
            backendSessionId = nil
            await api.stopSession(sessionId: sid)
        }
    }

    func captureAndStamp() {
        guard let sid = backendSessionId else {
            toastMessage = "Backend session not active."
            return
        }
        guard let composite = arController.snapshotCompositeImage(),
              let jpegData = composite.jpegData(compressionQuality: 0.92) else {
            toastMessage = "Composite AR snapshot failed."
            return
        }
        let snapshotAnchors = placedAnchors
        isCapturing = true
        captureButtonLabel = "GPS…"
        locationHelper.requestFreshFix { [weak self] gpsResult in
            guard let self else { return }
            switch gpsResult {
            case .failure(let err):
                self.isCapturing = false
                self.captureButtonLabel = "Capture"
                self.toastMessage = err.localizedDescription
            case .success(let gps):
                self.captureButtonLabel = "Stamp…"
                Task {
                    defer {
                        self.isCapturing = false
                        self.captureButtonLabel = "Capture"
                    }
                    do {
                        let res = try await self.api.uploadCapture(
                            sessionId: sid,
                            jpegData: jpegData,
                            anchors: snapshotAnchors,
                            gps: gps,
                            timezoneId: TimeZone.current.identifier
                        )
                        self.capturePreview = res
                    } catch {
                        self.toastMessage = "Stamp failed: \(error.localizedDescription)"
                    }
                }
            }
        }
    }

    func saveCaptureToPhotos(_ image: UIImage) {
        PHPhotoLibrary.requestAuthorization(for: .addOnly) { status in
            guard status == .authorized || status == .limited else {
                DispatchQueue.main.async { self.toastMessage = "Photos permission denied." }
                return
            }
            PHPhotoLibrary.shared().performChanges({
                PHAssetChangeRequest.creationRequestForAsset(from: image)
            }) { ok, err in
                DispatchQueue.main.async {
                    self.toastMessage = ok ? "Saved permanently stamped photo to Photos!" : (err?.localizedDescription ?? "Save failed.")
                }
            }
        }
    }
}

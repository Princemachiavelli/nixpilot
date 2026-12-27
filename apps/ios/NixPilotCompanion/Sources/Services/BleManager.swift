import CoreBluetooth
import Foundation
import UIKit

public enum BleConnectionState: Equatable {
    case poweredOff
    case unauthorized
    case unsupported
    case scanning
    case connecting(String)
    case connected(String)

    public var label: String {
        switch self {
        case .poweredOff: return "BT Off"
        case .unauthorized: return "BT Denied"
        case .unsupported: return "No BLE"
        case .scanning: return "Scanning"
        case .connecting(let name): return "Linking \(name)"
        case .connected(let name): return "BLE · \(name)"
        }
    }

    public var isConnected: Bool {
        if case .connected = self { return true }
        return false
    }
}

/// CoreBluetooth central manager that auto-connects to `nixpilot` (`7a6e0001-...`),
/// reassembles 3-byte framed telemetry notifications at 4 Hz, syncs destination history,
/// and sends chunked JSON commands over BLE with optional Tailscale HTTPS fallback.
@MainActor
public final class BleManager: NSObject, ObservableObject {
    public static let shared = BleManager()

    @Published public private(set) var connectionState: BleConnectionState = .scanning
    @Published public private(set) var latestFrame: TelemetryFrame?
    @Published public private(set) var latestRawJSON: String = ""
    @Published public private(set) var framesReceived: Int = 0
    @Published public private(set) var packetsReceived: Int = 0
    @Published public private(set) var lastFrameDate: Date?
    @Published public private(set) var measuredHz: Double = 0
    @Published public private(set) var statusBanner: String?
    @Published public private(set) var peripheralRSSI: Int?

    public let historyStore = HistoryStore()

    @Published public var keepScreenAwake: Bool {
        didSet {
            UserDefaults.standard.set(keepScreenAwake, forKey: "nixpilot.keepScreenAwake")
            UIApplication.shared.isIdleTimerDisabled = keepScreenAwake
        }
    }

    @Published public var tailscaleBaseURL: String {
        didSet {
            UserDefaults.standard.set(tailscaleBaseURL, forKey: "nixpilot.tailscaleBaseURL")
        }
    }

    private var central: CBCentralManager!
    private var peripheral: CBPeripheral?
    private var telemetryChar: CBCharacteristic?
    private var commandChar: CBCharacteristic?
    private var historyChar: CBCharacteristic?

    private var assembler = BleChunkAssembler()
    private var outboundMsgId: UInt8 = 1
    private var pendingCommandQueue: [Data] = []
    private var frameTimestamps: [Date] = []
    private var reconnectWorkItem: DispatchWorkItem?
    private var rssiTimer: Timer?
    private let decoder = JSONDecoder()

    private let serviceUUID = CBUUID(string: NixPilotBleUUID.service)
    private let telemetryUUID = CBUUID(string: NixPilotBleUUID.telemetryChar)
    private let commandUUID = CBUUID(string: NixPilotBleUUID.commandChar)
    private let historyUUID = CBUUID(string: NixPilotBleUUID.historyChar)
    private let lastPeripheralKey = "nixpilot.lastPeripheralUUID"

    public override init() {
        self.keepScreenAwake = UserDefaults.standard.object(forKey: "nixpilot.keepScreenAwake") as? Bool ?? true
        self.tailscaleBaseURL = UserDefaults.standard.string(forKey: "nixpilot.tailscaleBaseURL")
            ?? "https://comma-f5cd3186.ratfish-morpho.ts.net"
        super.init()
        UIApplication.shared.isIdleTimerDisabled = keepScreenAwake
        var cbOptions: [String: Any] = [
            CBCentralManagerOptionShowPowerAlertKey: true,
        ]
        #if !targetEnvironment(simulator)
        if let bgModes = Bundle.main.object(forInfoDictionaryKey: "UIBackgroundModes") as? [String],
           bgModes.contains("bluetooth-central") {
            cbOptions[CBCentralManagerOptionRestoreIdentifierKey] = "com.nixpilot.companion.ble.central"
        }
        #endif
        central = CBCentralManager(
            delegate: self,
            queue: nil,
            options: cbOptions
        )
    }

    public func reconnectNow() {
        reconnectWorkItem?.cancel()
        if let p = peripheral {
            central.cancelPeripheralConnection(p)
        }
        peripheral = nil
        telemetryChar = nil
        commandChar = nil
        historyChar = nil
        assembler.reset()
        startScanningOrRetrieve()
    }

    public func disconnect() {
        reconnectWorkItem?.cancel()
        stopRSSITimer()
        if let p = peripheral {
            central.cancelPeripheralConnection(p)
        }
        peripheral = nil
        connectionState = .scanning
    }

    // MARK: - Destination Commands

    @discardableResult
    public func sendDestination(
        latitude: Double,
        longitude: Double,
        name: String? = nil,
        details: String? = nil
    ) -> Bool {
        guard CoordsParser.isValid(lat: latitude, lon: longitude) else {
            setBanner("Invalid coordinates")
            return false
        }
        var payload: [String: Any] = [
            "cmd": "nav",
            "lat": latitude,
            "lon": longitude,
        ]
        if let n = name?.trimmingCharacters(in: .whitespacesAndNewlines), !n.isEmpty {
            payload["name"] = String(n.prefix(120))
        }
        if let d = details?.trimmingCharacters(in: .whitespacesAndNewlines), !d.isEmpty {
            payload["details"] = String(d.prefix(200))
        }

        let dest = NavDestination(
            latitude: latitude,
            longitude: longitude,
            placeName: payload["name"] as? String,
            placeDetails: payload["details"] as? String
        )
        historyStore.recordLocal(dest)

        if sendJsonCommand(payload) {
            setBanner("Sent \"\(dest.displayTitle)\" via BLE")
            return true
        }
        // Fallback to Tailscale HTTPS if BLE isn't connected right now
        Task {
            await sendDestinationViaHTTP(payload, title: dest.displayTitle)
        }
        return false
    }

    @discardableResult
    public func sendDestinationFromInput(_ input: String, customName: String? = nil) -> Bool {
        guard let parsed = CoordsParser.parse(input) else {
            setBanner("Could not parse coordinates from link")
            return false
        }
        let finalName = (customName?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false)
            ? customName
            : parsed.placeName
        return sendDestination(latitude: parsed.latitude, longitude: parsed.longitude, name: finalName)
    }

    public func clearDestination() {
        if sendJsonCommand(["cmd": "clear"]) {
            setBanner("Destination cleared (BLE)")
        } else {
            Task { await clearDestinationViaHTTP() }
        }
    }

    public func deleteHistory(latitude: Double, longitude: Double) {
        historyStore.delete(latitude: latitude, longitude: longitude)
        _ = sendJsonCommand(["cmd": "hist_del", "lat": latitude, "lon": longitude])
    }

    public func requestSync() {
        _ = sendJsonCommand(["cmd": "sync"])
        if let p = peripheral, let hc = historyChar {
            p.readValue(for: hc)
        }
    }

    // MARK: - BLE Transport

    private func sendJsonCommand(_ dict: [String: Any]) -> Bool {
        guard let jsonData = try? JSONSerialization.data(withJSONObject: dict) else { return false }
        guard let p = peripheral, p.state == .connected, let char = commandChar else {
            // Queue latest nav/clear command so it flushes the instant BLE connects
            if pendingCommandQueue.count < 4 {
                pendingCommandQueue.append(jsonData)
            }
            return false
        }
        writeCommandData(jsonData, to: char, on: p)
        return true
    }

    private func writeCommandData(_ data: Data, to char: CBCharacteristic, on p: CBPeripheral) {
        let mtuPayload = max(20, min(NixPilotBleUUID.defaultChunkPayloadMax, p.maximumWriteValueLength(for: .withResponse) - 3))
        let writeType: CBCharacteristicWriteType = char.properties.contains(.write) ? .withResponse : .withoutResponse

        if data.count <= mtuPayload && data.first == UInt8(ascii: "{") {
            p.writeValue(data, for: char, type: writeType)
            return
        }
        outboundMsgId &+= 1
        let chunks = BleChunkCodec.encode(payload: data, msgId: outboundMsgId, maxPayload: mtuPayload)
        for chunk in chunks {
            p.writeValue(chunk, for: char, type: writeType)
        }
    }

    private func flushPendingCommands() {
        guard let p = peripheral, p.state == .connected, let char = commandChar else { return }
        let queued = pendingCommandQueue
        pendingCommandQueue.removeAll()
        for data in queued {
            writeCommandData(data, to: char, on: p)
        }
    }

    private func startScanningOrRetrieve() {
        guard central.state == .poweredOn else { return }
        connectionState = .scanning

        // Fast reconnect if we already know the comma four's peripheral UUID
        if let uuidStr = UserDefaults.standard.string(forKey: lastPeripheralKey),
           let uuid = UUID(uuidString: uuidStr) {
            let known = central.retrievePeripherals(withIdentifiers: [uuid])
            if let target = known.first {
                connect(to: target)
                return
            }
        }

        // Also check already-connected peripherals exposing our GATT service
        let connected = central.retrieveConnectedPeripherals(withServices: [serviceUUID])
        if let existing = connected.first {
            connect(to: existing)
            return
        }

        central.scanForPeripherals(
            withServices: [serviceUUID],
            options: [CBCentralManagerScanOptionAllowDuplicatesKey: false]
        )
    }

    private func connect(to target: CBPeripheral) {
        central.stopScan()
        peripheral = target
        target.delegate = self
        connectionState = .connecting(target.name ?? NixPilotBleUUID.localName)
        central.connect(target, options: [
            CBConnectPeripheralOptionNotifyOnDisconnectionKey: false,
        ])
    }

    private func scheduleReconnect(after seconds: TimeInterval = 1.5) {
        reconnectWorkItem?.cancel()
        let work = DispatchWorkItem { [weak self] in
            Task { @MainActor in
                self?.startScanningOrRetrieve()
            }
        }
        reconnectWorkItem = work
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: work)
    }

    private func startRSSITimer() {
        stopRSSITimer()
        rssiTimer = Timer.scheduledTimer(withTimeInterval: 5.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.peripheral?.readRSSI()
            }
        }
    }

    private func stopRSSITimer() {
        rssiTimer?.invalidate()
        rssiTimer = nil
    }

    private func handleCompleteTelemetry(_ payload: Data) {
        if let text = String(data: payload, encoding: .utf8) {
            latestRawJSON = text
        }
        do {
            let frame = try decoder.decode(TelemetryFrame.self, from: payload)
            latestFrame = frame
            framesReceived += 1
            let now = Date()
            lastFrameDate = now
            frameTimestamps.append(now)
            frameTimestamps.removeAll { now.timeIntervalSince($0) > 4.0 }
            if frameTimestamps.count >= 2,
               let first = frameTimestamps.first {
                let dt = now.timeIntervalSince(first)
                measuredHz = dt > 0.2 ? Double(frameTimestamps.count - 1) / dt : 0
            }
        } catch {
            // Keep running cleanly even if a future firmware adds unknown fields
            setBanner("Telemetry decode error: \(error.localizedDescription)")
        }
    }

    private func setBanner(_ message: String) {
        statusBanner = message
        DispatchQueue.main.asyncAfter(deadline: .now() + 4.0) { [weak self] in
            if self?.statusBanner == message {
                self?.statusBanner = nil
            }
        }
    }

    // MARK: - Optional Tailscale HTTPS Fallback

    private func sendDestinationViaHTTP(_ payload: [String: Any], title: String) async {
        guard let url = URL(string: "\(tailscaleBaseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/")))/nav"),
              let body = try? JSONSerialization.data(withJSONObject: payload)
        else {
            setBanner("Queued for BLE (offline)")
            return
        }
        var req = URLRequest(url: url, timeoutInterval: 5.0)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (_, resp) = try await URLSession.shared.data(for: req)
            if let http = resp as? HTTPURLResponse, (200..<300).contains(http.statusCode) {
                pendingCommandQueue.removeAll()
                setBanner("Sent \"\(title)\" via Tailscale")
            } else {
                setBanner("Queued for BLE (will send on connect)")
            }
        } catch {
            setBanner("Queued for BLE (will send on connect)")
        }
    }

    private func clearDestinationViaHTTP() async {
        guard let url = URL(string: "\(tailscaleBaseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/")))/nav/clear") else {
            return
        }
        var req = URLRequest(url: url, timeoutInterval: 5.0)
        req.httpMethod = "POST"
        if let (_, resp) = try? await URLSession.shared.data(for: req),
           let http = resp as? HTTPURLResponse, (200..<300).contains(http.statusCode) {
            pendingCommandQueue.removeAll()
            setBanner("Destination cleared (Tailscale)")
        } else {
            setBanner("Clear queued for BLE")
        }
    }
}

// MARK: - CBCentralManagerDelegate

extension BleManager: CBCentralManagerDelegate {
    nonisolated public func centralManagerDidUpdateState(_ central: CBCentralManager) {
        Task { @MainActor in
            switch central.state {
            case .poweredOn:
                startScanningOrRetrieve()
            case .poweredOff:
                stopRSSITimer()
                connectionState = .poweredOff
            case .unauthorized:
                connectionState = .unauthorized
            case .unsupported:
                connectionState = .unsupported
            default:
                connectionState = .scanning
            }
        }
    }

    nonisolated public func centralManager(_ central: CBCentralManager, willRestoreState dict: [String: Any]) {
        if let peripherals = dict[CBCentralManagerRestoredStatePeripheralsKey] as? [CBPeripheral],
           let restored = peripherals.first {
            Task { @MainActor in
                self.peripheral = restored
                restored.delegate = self
                if restored.state == .connected {
                    self.connectionState = .connected(restored.name ?? NixPilotBleUUID.localName)
                    restored.discoverServices([self.serviceUUID])
                }
            }
        }
    }

    nonisolated public func centralManager(
        _ central: CBCentralManager,
        didDiscover peripheral: CBPeripheral,
        advertisementData: [String: Any],
        rssi RSSI: NSNumber
    ) {
        Task { @MainActor in
            self.peripheralRSSI = RSSI.intValue
            UserDefaults.standard.set(peripheral.identifier.uuidString, forKey: self.lastPeripheralKey)
            self.connect(to: peripheral)
        }
    }

    nonisolated public func centralManager(_ central: CBCentralManager, didConnect peripheral: CBPeripheral) {
        Task { @MainActor in
            self.assembler.reset()
            self.connectionState = .connected(peripheral.name ?? NixPilotBleUUID.localName)
            UserDefaults.standard.set(peripheral.identifier.uuidString, forKey: self.lastPeripheralKey)
            peripheral.discoverServices([self.serviceUUID])
            self.startRSSITimer()
        }
    }

    nonisolated public func centralManager(
        _ central: CBCentralManager,
        didFailToConnect peripheral: CBPeripheral,
        error: Error?
    ) {
        Task { @MainActor in
            UserDefaults.standard.removeObject(forKey: self.lastPeripheralKey)
            self.connectionState = .scanning
            self.scheduleReconnect(after: 1.5)
        }
    }

    nonisolated public func centralManager(
        _ central: CBCentralManager,
        didDisconnectPeripheral peripheral: CBPeripheral,
        error: Error?
    ) {
        Task { @MainActor in
            self.stopRSSITimer()
            self.telemetryChar = nil
            self.commandChar = nil
            self.historyChar = nil
            self.assembler.reset()
            self.measuredHz = 0
            self.connectionState = .scanning
            self.scheduleReconnect(after: 1.2)
        }
    }
}

// MARK: - CBPeripheralDelegate

extension BleManager: CBPeripheralDelegate {
    nonisolated public func peripheral(_ peripheral: CBPeripheral, didReadRSSI RSSI: NSNumber, error: Error?) {
        guard error == nil else { return }
        Task { @MainActor in
            self.peripheralRSSI = RSSI.intValue
        }
    }

    nonisolated public func peripheral(_ peripheral: CBPeripheral, didDiscoverServices error: Error?) {
        guard error == nil, let services = peripheral.services else { return }
        for svc in services where svc.uuid == serviceUUID {
            peripheral.discoverCharacteristics([telemetryUUID, commandUUID, historyUUID], for: svc)
        }
    }

    nonisolated public func peripheral(
        _ peripheral: CBPeripheral,
        didDiscoverCharacteristicsFor service: CBService,
        error: Error?
    ) {
        guard error == nil, let chars = service.characteristics else { return }
        Task { @MainActor in
            for ch in chars {
                switch ch.uuid {
                case self.telemetryUUID:
                    self.telemetryChar = ch
                    peripheral.setNotifyValue(true, for: ch)
                case self.commandUUID:
                    self.commandChar = ch
                    self.flushPendingCommands()
                case self.historyUUID:
                    self.historyChar = ch
                    peripheral.readValue(for: ch)
                default:
                    break
                }
            }
        }
    }

    nonisolated public func peripheral(
        _ peripheral: CBPeripheral,
        didUpdateValueFor characteristic: CBCharacteristic,
        error: Error?
    ) {
        guard error == nil, let data = characteristic.value else { return }
        Task { @MainActor in
            if characteristic.uuid == self.telemetryUUID {
                self.packetsReceived += 1
                if let full = self.assembler.feed(data) {
                    self.handleCompleteTelemetry(full)
                }
            } else if characteristic.uuid == self.historyUUID {
                if let payload = try? self.decoder.decode(HistoryPayload.self, from: data) {
                    self.historyStore.mergeRemote(payload.history)
                }
            }
        }
    }
}

import Foundation

/// Constants & 3-byte chunk framing matching `pkgs/nixpilot-nav-bridge/nav_bridge.py`.
public enum NixPilotBleUUID {
    public static let service = "7a6e0001-4e69-7850-696c-6f744e617600"
    public static let telemetryChar = "7a6e0002-4e69-7850-696c-6f744e617600"
    public static let commandChar = "7a6e0003-4e69-7850-696c-6f744e617600"
    public static let historyChar = "7a6e0004-4e69-7850-696c-6f744e617600"
    public static let localName = "nixpilot"
    public static let defaultChunkPayloadMax = 175
}

/// Encodes a payload into `[msg_id_u8, idx_u8, total_u8] + slice` chunks for BLE GATT transport.
public enum BleChunkCodec {
    public static func encode(
        payload: Data,
        msgId: UInt8,
        maxPayload: Int = NixPilotBleUUID.defaultChunkPayloadMax
    ) -> [Data] {
        let limit = max(1, maxPayload)
        if payload.isEmpty {
            return [Data([msgId, 0, 1])]
        }
        let total = (payload.count + limit - 1) / limit
        guard total <= 255 else {
            return []
        }
        var chunks: [Data] = []
        chunks.reserveCapacity(total)
        for idx in 0..<total {
            let start = idx * limit
            let end = min(payload.count, start + limit)
            var frame = Data(capacity: 3 + (end - start))
            frame.append(msgId)
            frame.append(UInt8(idx))
            frame.append(UInt8(total))
            frame.append(payload.subdata(in: start..<end))
            chunks.append(frame)
        }
        return chunks
    }
}

/// Stateful reassembler for 3-byte framed BLE notifications or direct JSON payloads (`{...}`).
public struct BleChunkAssembler {
    private var currentMsgId: UInt8?
    private var currentTotal: Int = 0
    private var parts: [Int: Data] = [:]

    public init() {}

    public mutating func reset() {
        currentMsgId = nil
        currentTotal = 0
        parts.removeAll(keepingCapacity: true)
    }

    /// Feed one BLE packet; returns the reassembled payload once all chunks arrive.
    public mutating func feed(_ data: Data) -> Data? {
        guard !data.isEmpty else { return nil }
        if data[data.startIndex] == UInt8(ascii: "{") {
            reset()
            return data
        }
        guard data.count >= 3 else { return nil }

        let base = data.startIndex
        let mid = data[base]
        let idx = Int(data[base + 1])
        let total = Int(data[base + 2])
        guard total > 0, idx < total else { return nil }

        if currentMsgId != mid || currentTotal != total {
            currentMsgId = mid
            currentTotal = total
            parts.removeAll(keepingCapacity: true)
        }

        let slice = data.subdata(in: (base + 3)..<data.endIndex)
        parts[idx] = slice

        if parts.count == total {
            var full = Data()
            for i in 0..<total {
                if let p = parts[i] {
                    full.append(p)
                }
            }
            reset()
            return full
        }
        return nil
    }
}

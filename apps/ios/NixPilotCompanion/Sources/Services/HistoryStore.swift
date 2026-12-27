import Foundation

/// Offline persistent destination history store (synced with comma four over BLE + local cache).
@MainActor
public final class HistoryStore: ObservableObject {
    @Published public private(set) var entries: [HistoryEntry] = []

    private let storageKey = "nixpilot.companion.history.v1"
    private let dedupRadiusM = 50.0

    public init() {
        loadFromDisk()
    }

    public func mergeRemote(_ remote: [HistoryEntry]) {
        var merged = entries
        for item in remote {
            upsert(item, into: &merged)
        }
        merged.sort { ($0.lastUsed ?? 0) > ($1.lastUsed ?? 0) }
        entries = merged
        saveToDisk()
    }

    public func replaceRemote(_ remote: [HistoryEntry]) {
        var sorted = remote
        sorted.sort { ($0.lastUsed ?? 0) > ($1.lastUsed ?? 0) }
        entries = sorted
        saveToDisk()
    }

    public func recordLocal(_ dest: NavDestination) {
        let entry = HistoryEntry(
            latitude: dest.latitude,
            longitude: dest.longitude,
            placeName: dest.placeName,
            placeDetails: dest.placeDetails,
            lastUsed: Date().timeIntervalSince1970,
            useCount: 1
        )
        var copy = entries
        upsert(entry, into: &copy)
        copy.sort { ($0.lastUsed ?? 0) > ($1.lastUsed ?? 0) }
        entries = copy
        saveToDisk()
    }

    public func delete(latitude: Double, longitude: Double) {
        entries.removeAll { Self.haversineMeters($0.latitude, $0.longitude, latitude, longitude) <= dedupRadiusM }
        saveToDisk()
    }

    private func upsert(_ item: HistoryEntry, into list: inout [HistoryEntry]) {
        if let idx = list.firstIndex(where: {
            Self.haversineMeters($0.latitude, $0.longitude, item.latitude, item.longitude) <= dedupRadiusM
        }) {
            let prev = list.remove(at: idx)
            let name = (item.placeName?.isEmpty == false ? item.placeName : prev.placeName)
            let details = (item.placeDetails?.isEmpty == false ? item.placeDetails : prev.placeDetails)
            let updated = HistoryEntry(
                latitude: item.latitude,
                longitude: item.longitude,
                placeName: name,
                placeDetails: details,
                lastUsed: max(item.lastUsed ?? 0, prev.lastUsed ?? 0),
                useCount: max(item.useCount ?? 1, (prev.useCount ?? 1) + 1)
            )
            list.insert(updated, at: 0)
        } else {
            list.insert(item, at: 0)
        }
    }

    private func loadFromDisk() {
        guard let data = UserDefaults.standard.data(forKey: storageKey),
              let decoded = try? JSONDecoder().decode([HistoryEntry].self, from: data)
        else { return }
        entries = decoded
    }

    private func saveToDisk() {
        guard let data = try? JSONEncoder().encode(entries) else { return }
        UserDefaults.standard.set(data, forKey: storageKey)
    }

    public static func haversineMeters(_ lat1: Double, _ lon1: Double, _ lat2: Double, _ lon2: Double) -> Double {
        let r = 6_371_000.0
        let dLat = (lat2 - lat1) * .pi / 180.0
        let dLon = (lon2 - lon1) * .pi / 180.0
        let a = sin(dLat / 2) * sin(dLat / 2)
            + cos(lat1 * .pi / 180.0) * cos(lat2 * .pi / 180.0)
            * sin(dLon / 2) * sin(dLon / 2)
        return 2 * r * asin(min(1.0, sqrt(a)))
    }
}

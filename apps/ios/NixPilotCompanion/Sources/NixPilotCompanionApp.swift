import SwiftUI

@main
struct NixPilotCompanionApp: App {
    @StateObject private var ble = BleManager.shared

    var body: some Scene {
        WindowGroup {
            RootTabView()
                .environmentObject(ble)
                .environmentObject(ble.historyStore)
                .preferredColorScheme(.dark)
                .onOpenURL { url in
                    handleIncomingURL(url)
                }
        }
    }

    private func handleIncomingURL(_ url: URL) {
        // Supports nixpilot://nav?url=...&name=... or nixpilot://nav?lat=...&lon=...&name=... or nixpilot://clear
        guard url.scheme?.lowercased() == "nixpilot" else { return }
        let host = (url.host ?? "").lowercased()
        if host == "clear" {
            ble.clearDestination()
            return
        }
        guard let comps = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return }
        let items = comps.queryItems ?? []
        let name = items.first(where: { $0.name == "name" })?.value
        if let latStr = items.first(where: { $0.name == "lat" || $0.name == "latitude" })?.value,
           let lonStr = items.first(where: { $0.name == "lon" || $0.name == "longitude" || $0.name == "lng" })?.value,
           let lat = Double(latStr),
           let lon = Double(lonStr) {
            ble.sendDestination(latitude: lat, longitude: lon, name: name)
            return
        }
        if let rawURL = items.first(where: { $0.name == "url" || $0.name == "q" })?.value {
            ble.sendDestinationFromInput(rawURL, customName: name)
        }
    }
}

import AppIntents
import Foundation

/// iOS Shortcuts / Share Sheet AppIntent: send an Apple Maps or Google Maps URL (or lat, lon)
/// directly to the comma four over Bluetooth LE (zero LTE required!).
@available(iOS 16.0, *)
struct SendDestinationToNixPilotIntent: AppIntent {
    static var title: LocalizedStringResource = "Send Destination to NixPilot"
    static var description = IntentDescription(
        "Parses an Apple Maps / Google Maps link or coordinates and sends it to your comma device over Bluetooth LE."
    )
    static var openAppWhenRun: Bool = false

    @Parameter(title: "Maps Link or Coordinates")
    var locationInput: String

    @Parameter(title: "Place Name (Optional)")
    var placeName: String?

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        guard let parsed = CoordsParser.parse(locationInput) else {
            return .result(dialog: "Could not find coordinates in that link.")
        }
        let finalName = (placeName?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false)
            ? placeName
            : parsed.placeName
        let sentBLE = BleManager.shared.sendDestination(
            latitude: parsed.latitude,
            longitude: parsed.longitude,
            name: finalName
        )
        let label = finalName ?? String(format: "%.4f, %.4f", parsed.latitude, parsed.longitude)
        if sentBLE {
            return .result(dialog: "Sent \(label) to NixPilot over Bluetooth.")
        }
        return .result(dialog: "Queued \(label) for NixPilot.")
    }
}

@available(iOS 16.0, *)
struct ClearNixPilotDestinationIntent: AppIntent {
    static var title: LocalizedStringResource = "Clear NixPilot Destination"
    static var description = IntentDescription("Clears the active navigation destination on your comma device.")
    static var openAppWhenRun: Bool = false

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        BleManager.shared.clearDestination()
        return .result(dialog: "Cleared NixPilot destination.")
    }
}

@available(iOS 16.0, *)
struct NixPilotShortcutsProvider: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(
            intent: ClearNixPilotDestinationIntent(),
            phrases: ["Clear destination in \(.applicationName)"],
            shortTitle: "Clear Destination",
            systemImageName: "xmark.circle"
        )
    }
}

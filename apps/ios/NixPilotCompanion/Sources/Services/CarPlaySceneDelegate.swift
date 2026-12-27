#if canImport(CarPlay)
import CarPlay
import Combine
import Foundation
import UIKit

/// Optional CarPlay Driving Task scene delegate.
/// Displays live comma four E2E Turn Gate status and one-tap recent destinations directly
/// on the vehicle's CarPlay touchscreen over Bluetooth LE (zero LTE).
///
/// Activated automatically once Apple approves `com.apple.developer.carplay-driving-task`
/// and the app is built with `CARPLAY_ENTITLEMENT=true` in `.github/workflows/ios-companion.yml`.
@MainActor
final class CarPlaySceneDelegate: UIResponder, CPTemplateApplicationSceneDelegate {
    private var interfaceController: CPInterfaceController?
    private var statusTemplate: CPListTemplate?
    private var recentsTemplate: CPListTemplate?
    private var cancellables: Set<AnyCancellable> = []

    nonisolated func templateApplicationScene(
        _ templateApplicationScene: CPTemplateApplicationScene,
        didConnect interfaceController: CPInterfaceController
    ) {
        Task { @MainActor in
            self.interfaceController = interfaceController

            let status = CPListTemplate(title: "NixPilot", sections: [self.buildStatusSection()])
            status.tabTitle = "Status"
            status.tabImage = UIImage(systemName: "gauge.with.dots.needle.67percent")

            let recents = CPListTemplate(title: "Recents", sections: [self.buildRecentsSection()])
            recents.tabTitle = "Recents"
            recents.tabImage = UIImage(systemName: "clock.arrow.circlepath")

            self.statusTemplate = status
            self.recentsTemplate = recents

            let tabBar = CPTabBarTemplate(templates: [status, recents])
            try? await interfaceController.setRootTemplate(tabBar, animated: false)
            self.subscribeUpdates()
        }
    }

    nonisolated func templateApplicationScene(
        _ templateApplicationScene: CPTemplateApplicationScene,
        didDisconnectInterfaceController interfaceController: CPInterfaceController
    ) {
        Task { @MainActor in
            self.cancellables.removeAll()
            self.statusTemplate = nil
            self.recentsTemplate = nil
            self.interfaceController = nil
        }
    }

    private func subscribeUpdates() {
        cancellables.removeAll()
        BleManager.shared.$latestFrame
            .throttle(for: .seconds(1), scheduler: DispatchQueue.main, latest: true)
            .sink { [weak self] _ in
                guard let self else { return }
                self.statusTemplate?.updateSections([self.buildStatusSection()])
            }
            .store(in: &cancellables)

        BleManager.shared.$connectionState
            .sink { [weak self] _ in
                guard let self else { return }
                self.statusTemplate?.updateSections([self.buildStatusSection()])
            }
            .store(in: &cancellables)

        BleManager.shared.historyStore.$entries
            .sink { [weak self] _ in
                guard let self else { return }
                self.recentsTemplate?.updateSections([self.buildRecentsSection()])
            }
            .store(in: &cancellables)
    }

    private func buildStatusSection() -> CPListSection {
        let ble = BleManager.shared
        let frame = ble.latestFrame

        let linkDetail = ble.connectionState.isConnected
            ? String(format: "%.1f Hz · %d frames", ble.measuredHz, ble.framesReceived)
            : "Waiting for comma four BLE..."
        let linkItem = CPListItem(text: ble.connectionState.label, detailText: linkDetail)

        let speedMph = frame?.car?.vMph.map { String(format: "%.0f mph", $0) } ?? "-- mph"
        let badge = frame?.e2eBadge?.label ?? "OFFROAD"
        let modeItem = CPListItem(
            text: "\(speedMph) · \(badge)",
            detailText: frame?.e2eDebug?.turnGate?.summary ?? "No active turn gate"
        )

        var items: [CPListItem] = [linkItem, modeItem]

        if let dest = frame?.destination {
            let eta = DistanceFormatter.eta(frame?.instruction?.timeRemainingS)
            let rem = DistanceFormatter.imperial(frame?.instruction?.distanceRemainingM)
            let destItem = CPListItem(
                text: "Dest: \(dest.displayTitle)",
                detailText: "\(rem) · \(eta) — tap to clear"
            )
            destItem.handler = { _, completion in
                Task { @MainActor in
                    BleManager.shared.clearDestination()
                    completion()
                }
            }
            items.append(destItem)
        }

        return CPListSection(items: items, header: "NixPilot Live", sectionIndexTitle: nil)
    }

    private func buildRecentsSection() -> CPListSection {
        let recents = Array(BleManager.shared.historyStore.entries.prefix(12))
        let items: [CPListItem] = recents.map { entry in
            let item = CPListItem(
                text: entry.displayTitle,
                detailText: entry.placeDetails ?? String(format: "%.4f, %.4f", entry.latitude, entry.longitude)
            )
            item.handler = { _, completion in
                Task { @MainActor in
                    BleManager.shared.sendDestination(
                        latitude: entry.latitude,
                        longitude: entry.longitude,
                        name: entry.placeName,
                        details: entry.placeDetails
                    )
                    completion()
                }
            }
            return item
        }
        return CPListSection(
            items: items.isEmpty ? [CPListItem(text: "No saved destinations yet", detailText: "Send from iPhone to sync")] : items,
            header: "Tap to Route via BLE",
            sectionIndexTitle: nil
        )
    }
}
#endif

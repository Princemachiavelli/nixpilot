import SwiftUI

struct RootTabView: View {
    @EnvironmentObject var ble: BleManager
    @State private var selectedTab = 0

    var body: some View {
        VStack(spacing: 0) {
            topStatusBar
            if let banner = ble.statusBanner {
                Text(banner)
                    .font(.caption.weight(.semibold))
                    .foregroundColor(.white)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 6)
                    .frame(maxWidth: .infinity)
                    .background(NPTheme.blue)
            }
            TabView(selection: $selectedTab) {
                HudView()
                    .tabItem {
                        Label("HUD", systemImage: "road.lanes")
                    }
                    .tag(0)

                DebugView()
                    .tabItem {
                        Label("Model", systemImage: "waveform.path.ecg")
                    }
                    .tag(1)

                NavigateView()
                    .tabItem {
                        Label("Navigate", systemImage: "location.north.circle.fill")
                    }
                    .tag(2)

                SettingsView()
                    .tabItem {
                        Label("Link", systemImage: "antenna.radiowaves.left.and.right")
                    }
                    .tag(3)
            }
            .tint(NPTheme.emerald)
        }
        .background(NPTheme.bg.ignoresSafeArea())
    }

    private var topStatusBar: some View {
        HStack(spacing: 10) {
            Circle()
                .fill(statusDotColor)
                .frame(width: 9, height: 9)

            Text(ble.connectionState.label)
                .font(.caption.weight(.bold))
                .foregroundColor(NPTheme.textPrimary)

            if ble.connectionState.isConnected {
                Text(String(format: "%.1f Hz", ble.measuredHz))
                    .font(.caption2.monospacedDigit())
                    .foregroundColor(NPTheme.textSecondary)
                if let rssi = ble.peripheralRSSI {
                    Text("\(rssi) dBm")
                        .font(.caption2.monospacedDigit())
                        .foregroundColor(NPTheme.textSecondary)
                }
            }

            Spacer()

            if let badge = ble.latestFrame?.e2eBadge {
                Text(badge.label)
                    .font(.caption2.weight(.heavy))
                    .foregroundColor(.white)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(NPTheme.color(forTone: badge.tone))
                    .clipShape(Capsule())
            }

            Button {
                ble.reconnectNow()
            } label: {
                Image(systemName: "arrow.clockwise")
                    .font(.caption.weight(.bold))
                    .foregroundColor(NPTheme.textSecondary)
                    .padding(6)
                    .background(NPTheme.card)
                    .clipShape(Circle())
            }
            .accessibilityLabel("Reconnect BLE")
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .background(NPTheme.bg)
    }

    private var statusDotColor: Color {
        switch ble.connectionState {
        case .connected: return NPTheme.emerald
        case .connecting, .scanning: return NPTheme.amber
        case .poweredOff, .unauthorized, .unsupported: return NPTheme.red
        }
    }
}

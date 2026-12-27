import SwiftUI

struct SettingsView: View {
    @EnvironmentObject var ble: BleManager

    var body: some View {
        Form {
            Section("Bluetooth LE Link") {
                LabeledContent("State", value: ble.connectionState.label)
                LabeledContent("Service UUID", value: "7a6e0001-...7600")
                LabeledContent("Frames / Packets", value: "\(ble.framesReceived) / \(ble.packetsReceived)")
                LabeledContent("Rate", value: String(format: "%.1f Hz", ble.measuredHz))
                if let rssi = ble.peripheralRSSI {
                    LabeledContent("RSSI", value: "\(rssi) dBm")
                }

                HStack {
                    Button("Reconnect") { ble.reconnectNow() }
                        .buttonStyle(.borderedProminent)
                        .tint(NPTheme.emerald)
                    Button("Sync History") { ble.requestSync() }
                        .buttonStyle(.bordered)
                    Spacer()
                    Button("Disconnect", role: .destructive) { ble.disconnect() }
                        .buttonStyle(.bordered)
                }
            }
            .listRowBackground(NPTheme.card)

            Section("Display & Fallback") {
                Toggle("Keep Screen Awake", isOn: $ble.keepScreenAwake)
                VStack(alignment: .leading, spacing: 4) {
                    Text("Tailscale HTTPS Fallback URL")
                        .font(.caption)
                        .foregroundColor(NPTheme.textSecondary)
                    TextField("https://comma-xxxx.ts.net", text: $ble.tailscaleBaseURL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .font(.footnote.monospaced())
                }
            }
            .listRowBackground(NPTheme.card)

            Section("Apple Maps Share Sheet Shortcut") {
                VStack(alignment: .leading, spacing: 6) {
                    Text("1. Open Apple Shortcuts → tap + → enable \"Show in Share Sheet\" (accepts URLs & Locations).")
                    Text("2. Add action \"Send Destination to NixPilot\" (built into this app).")
                    Text("3. Pass Shortcut Input into \"Maps Link or Coordinates\".")
                    Text("4. In Apple Maps or Google Maps, tap Share → your Shortcut. Works over Bluetooth with zero LTE!")
                }
                .font(.caption)
                .foregroundColor(NPTheme.textSecondary)
            }
            .listRowBackground(NPTheme.card)
        }
        .scrollContentBackground(.hidden)
        .background(NPTheme.bg)
    }
}

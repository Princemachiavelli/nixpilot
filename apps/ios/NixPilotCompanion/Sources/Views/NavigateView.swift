import MapKit
import SwiftUI
import UIKit

/// Offline-first destination sender: clipboard paste, MapKit search (when online),
/// raw Apple/Google Maps URL or coordinates, and synced BLE history with swipe-to-delete.
struct NavigateView: View {
    @EnvironmentObject var ble: BleManager
    @EnvironmentObject var history: HistoryStore

    @State private var urlInput = ""
    @State private var nameInput = ""
    @State private var searchQuery = ""
    @State private var searchResults: [MKMapItem] = []
    @State private var isSearching = false

    var body: some View {
        List {
            if let active = ble.latestFrame?.destination {
                Section("Active Destination") {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(active.displayTitle)
                            .font(.headline)
                            .foregroundColor(NPTheme.textPrimary)
                        if let details = active.placeDetails, !details.isEmpty {
                            Text(details)
                                .font(.caption)
                                .foregroundColor(NPTheme.textSecondary)
                        }
                        HStack(spacing: 8) {
                            Button {
                                openInGoogleMaps(lat: active.latitude, lon: active.longitude)
                            } label: {
                                Label("Google Maps", systemImage: "map")
                                    .font(.caption.weight(.bold))
                            }
                            .buttonStyle(.borderedProminent)
                            .tint(NPTheme.blue)

                            Button {
                                openInAppleMaps(lat: active.latitude, lon: active.longitude, name: active.displayTitle)
                            } label: {
                                Label("Apple Maps", systemImage: "location.fill")
                                    .font(.caption.weight(.bold))
                            }
                            .buttonStyle(.bordered)

                            Spacer()

                            Button(role: .destructive) {
                                ble.clearDestination()
                            } label: {
                                Label("Clear", systemImage: "xmark.circle")
                                    .font(.caption.weight(.bold))
                            }
                            .buttonStyle(.bordered)
                        }
                    }
                    .listRowBackground(NPTheme.card)
                }
            }

            Section("Quick Send (BLE · Zero LTE)") {
                Button {
                    pasteAndSend()
                } label: {
                    Label("Paste Maps Link or Coords from Clipboard", systemImage: "doc.on.clipboard.fill")
                        .font(.subheadline.weight(.semibold))
                        .foregroundColor(NPTheme.emerald)
                }
                .listRowBackground(NPTheme.card)

                VStack(spacing: 8) {
                    TextField("Apple/Google Maps URL or lat, lon", text: $urlInput)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .font(.subheadline)
                    TextField("Optional place name", text: $nameInput)
                        .font(.subheadline)
                    Button {
                        if ble.sendDestinationFromInput(urlInput, customName: nameInput) {
                            urlInput = ""
                            nameInput = ""
                        }
                    } label: {
                        Text("Send Destination to Comma")
                            .font(.subheadline.weight(.bold))
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(NPTheme.emerald)
                    .disabled(urlInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
                .padding(.vertical, 4)
                .listRowBackground(NPTheme.card)
            }

            Section("Search Places (Online MapKit)") {
                HStack {
                    TextField("Search address or business...", text: $searchQuery)
                        .onSubmit { runSearch() }
                    if isSearching {
                        ProgressView()
                    } else {
                        Button("Search") { runSearch() }
                            .disabled(searchQuery.trimmingCharacters(in: .whitespaces).isEmpty)
                    }
                }
                .listRowBackground(NPTheme.card)

                ForEach(Array(searchResults.enumerated()), id: \.offset) { _, item in
                    Button {
                        let coord = item.placemark.coordinate
                        let title = item.name ?? item.placemark.title
                        let details = item.placemark.title
                        ble.sendDestination(
                            latitude: coord.latitude,
                            longitude: coord.longitude,
                            name: title,
                            details: details
                        )
                        searchResults = []
                        searchQuery = ""
                    } label: {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.name ?? "Pinned Location")
                                .font(.subheadline.weight(.semibold))
                                .foregroundColor(NPTheme.textPrimary)
                            if let subtitle = item.placemark.title {
                                Text(subtitle)
                                    .font(.caption)
                                    .foregroundColor(NPTheme.textSecondary)
                                    .lineLimit(1)
                            }
                        }
                    }
                    .listRowBackground(NPTheme.card)
                }
            }

            Section("Recent Destinations (Offline BLE Cache)") {
                if history.entries.isEmpty {
                    Text("No saved destinations yet. Tap Sync once connected to pull history from comma four.")
                        .font(.caption)
                        .foregroundColor(NPTheme.textSecondary)
                        .listRowBackground(NPTheme.card)
                } else {
                    ForEach(history.entries) { entry in
                        Button {
                            ble.sendDestination(
                                latitude: entry.latitude,
                                longitude: entry.longitude,
                                name: entry.placeName,
                                details: entry.placeDetails
                            )
                        } label: {
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(entry.displayTitle)
                                        .font(.subheadline.weight(.semibold))
                                        .foregroundColor(NPTheme.textPrimary)
                                    Text(entry.placeDetails ?? String(format: "%.4f, %.4f", entry.latitude, entry.longitude))
                                        .font(.caption)
                                        .foregroundColor(NPTheme.textSecondary)
                                        .lineLimit(1)
                                }
                                Spacer()
                                Image(systemName: "arrow.up.right.circle.fill")
                                    .foregroundColor(NPTheme.emerald)
                            }
                        }
                        .listRowBackground(NPTheme.card)
                        .swipeActions(edge: .trailing, allowsFullSwipe: true) {
                            Button(role: .destructive) {
                                ble.deleteHistory(latitude: entry.latitude, longitude: entry.longitude)
                            } label: {
                                Label("Delete", systemImage: "trash")
                            }
                        }
                    }
                }
            }
        }
        .scrollContentBackground(.hidden)
        .background(NPTheme.bg)
    }

    private func pasteAndSend() {
        guard let str = UIPasteboard.general.string, !str.isEmpty else { return }
        if !ble.sendDestinationFromInput(str) {
            urlInput = str
        }
    }

    private func runSearch() {
        let q = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return }
        isSearching = true
        let req = MKLocalSearch.Request()
        req.naturalLanguageQuery = q
        if let gps = ble.latestFrame?.gps {
            req.region = MKCoordinateRegion(
                center: CLLocationCoordinate2D(latitude: gps.latitude, longitude: gps.longitude),
                span: MKCoordinateSpan(latitudeDelta: 0.4, longitudeDelta: 0.4)
            )
        }
        MKLocalSearch(request: req).start { resp, _ in
            Task { @MainActor in
                isSearching = false
                searchResults = Array((resp?.mapItems ?? []).prefix(6))
            }
        }
    }

    private func openInGoogleMaps(lat: Double, lon: Double) {
        let str = "https://www.google.com/maps/dir/?api=1&destination=\(lat),\(lon)&travelmode=driving"
        if let url = URL(string: str) {
            UIApplication.shared.open(url)
        }
    }

    private func openInAppleMaps(lat: Double, lon: Double, name: String) {
        let encoded = name.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? "Destination"
        if let url = URL(string: "maps://?daddr=\(lat),\(lon)&q=\(encoded)&dirflg=d") {
            UIApplication.shared.open(url)
        }
    }
}

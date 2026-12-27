import Foundation

public struct ParsedDestination: Equatable, Sendable {
    public let latitude: Double
    public let longitude: Double
    public let placeName: String?

    public init(latitude: Double, longitude: Double, placeName: String? = nil) {
        self.latitude = latitude
        self.longitude = longitude
        self.placeName = placeName
    }
}

/// Parses Apple Maps URLs, Google Maps URLs (`@lat,lon`, `!3dlat!4dlon`, `?q=`), or raw `"lat, lon"` text.
/// Mirrors `parse_coords_from_url` in `pkgs/nixpilot-nav-bridge/nav_bridge.py`.
public enum CoordsParser {
    private static let coordPairRegex = try! NSRegularExpression(
        pattern: #"(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)"#
    )
    private static let atCoordRegex = try! NSRegularExpression(
        pattern: #"@(-?\d{1,2}\.\d+),(-?\d{1,3}\.\d+)"#
    )
    private static let bangCoordRegex = try! NSRegularExpression(
        pattern: #"!3d(-?\d{1,2}\.\d+)!4d(-?\d{1,3}\.\d+)"#
    )

    public static func isValid(lat: Double, lon: Double) -> Bool {
        lat.isFinite && lon.isFinite && (-90.0...90.0).contains(lat) && (-180.0...180.0).contains(lon)
    }

    public static func parse(_ input: String) -> ParsedDestination? {
        let trimmed = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }

        var placeName: String?
        if let components = URLComponents(string: trimmed), let items = components.queryItems {
            for key in ["q", "name", "address"] {
                if let val = items.first(where: { $0.name == key })?.value?
                    .replacingOccurrences(of: "+", with: " ")
                    .trimmingCharacters(in: .whitespacesAndNewlines),
                   !val.isEmpty,
                   !isFullCoordPair(val) {
                    placeName = val
                    break
                }
            }
            for key in ["ll", "daddr", "destination", "sll", "center", "q", "query"] {
                for item in items where item.name == key {
                    if let raw = item.value, let pair = firstMatch(coordPairRegex, in: raw) {
                        return ParsedDestination(
                            latitude: pair.0,
                            longitude: pair.1,
                            placeName: placeName
                        )
                    }
                }
            }
        }

        for regex in [bangCoordRegex, atCoordRegex, coordPairRegex] {
            if let pair = firstMatch(regex, in: trimmed) {
                return ParsedDestination(
                    latitude: pair.0,
                    longitude: pair.1,
                    placeName: placeName
                )
            }
        }
        return nil
    }

    private static func isFullCoordPair(_ text: String) -> Bool {
        let range = NSRange(text.startIndex..<text.endIndex, in: text)
        guard let m = coordPairRegex.firstMatch(in: text, range: range) else { return false }
        return m.range.location == 0 && m.range.length == range.length
    }

    private static func firstMatch(_ regex: NSRegularExpression, in text: String) -> (Double, Double)? {
        let range = NSRange(text.startIndex..<text.endIndex, in: text)
        guard let m = regex.firstMatch(in: text, range: range),
              m.numberOfRanges >= 3,
              let r1 = Range(m.range(at: 1), in: text),
              let r2 = Range(m.range(at: 2), in: text),
              let lat = Double(text[r1]),
              let lon = Double(text[r2]),
              isValid(lat: lat, lon: lon)
        else { return nil }
        return (lat, lon)
    }
}

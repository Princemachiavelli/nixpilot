import SwiftUI

enum NPTheme {
    static let bg = Color(red: 0.043, green: 0.059, blue: 0.078)
    static let card = Color(red: 0.078, green: 0.106, blue: 0.141)
    static let cardBorder = Color(red: 0.141, green: 0.188, blue: 0.251)
    static let textPrimary = Color(red: 0.945, green: 0.961, blue: 0.976)
    static let textSecondary = Color(red: 0.580, green: 0.639, blue: 0.722)

    static let emerald = Color(red: 0.133, green: 0.773, blue: 0.369)
    static let teal = Color(red: 0.078, green: 0.722, blue: 0.651)
    static let amber = Color(red: 0.961, green: 0.620, blue: 0.043)
    static let red = Color(red: 0.937, green: 0.267, blue: 0.267)
    static let blue = Color(red: 0.231, green: 0.510, blue: 0.965)
    static let indigo = Color(red: 0.388, green: 0.400, blue: 0.945)
    static let slate = Color(red: 0.278, green: 0.333, blue: 0.412)

    static func color(forTone tone: String?) -> Color {
        switch (tone ?? "").lowercased() {
        case "green": return emerald
        case "teal": return teal
        case "amber": return amber
        case "red": return red
        case "blue": return blue
        case "indigo": return indigo
        case "slate": return slate
        default: return Color(red: 0.20, green: 0.25, blue: 0.33)
        }
    }
}

struct NPCard<Content: View>: View {
    let border: Color
    @ViewBuilder let content: Content

    init(border: Color = NPTheme.cardBorder, @ViewBuilder content: () -> Content) {
        self.border = border
        self.content = content()
    }

    var body: some View {
        content
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(NPTheme.card)
            .overlay(
                RoundedRectangle(cornerRadius: 14)
                    .stroke(border, lineWidth: 1)
            )
            .clipShape(RoundedRectangle(cornerRadius: 14))
    }
}

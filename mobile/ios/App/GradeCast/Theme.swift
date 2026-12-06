import SwiftUI
import UIKit

/// Slab Night tokens (DESIGN.md / DESIGN.light.md, as in Android's generated SlabColors.kt), dark and light.
/// Teal is the only action colour; the grade bands are only ever used to show a grade, printed beside it.
enum Slab {
    static let page = dynamic(0x0F1215, 0xF3F4F6)
    static let surface = dynamic(0x171B20, 0xFFFFFF)
    static let raised = dynamic(0x20252C, 0xEEF0F2)
    static let text = dynamic(0xE9ECEF, 0x14181D)
    static let textSecondary = dynamic(0xB4BCC6, 0x434B56)
    static let muted = dynamic(0x8F99A5, 0x5C6570)
    static let accent = dynamic(0x3FC8B4, 0x006F66)
    static let onAccent = dynamic(0x06201C, 0xFFFFFF)
    static let border = dynamic(0x363D46, 0xD5D9DE)
    static let danger = dynamic(0xF07A7F, 0xC0303A)

    /// The six grade bands, best first; `band(for:)` picks one from a numeric grade.
    static let bands: [(Color, Color)] = [
        (dynamic(0xF7E08A, 0xA68000), dynamic(0x0D1013, 0x0D1013)),
        (dynamic(0xB7DEFF, 0x2588C1), dynamic(0x0D1013, 0x0D1013)),
        (dynamic(0x5F9CF5, 0x2B50BD), dynamic(0x0D1013, 0xFFFFFF)),
        (dynamic(0xEE9443, 0x9C520D), dynamic(0x0D1013, 0xFFFFFF)),
        (dynamic(0xDF5F8C, 0x8E1A58), dynamic(0x0D1013, 0xFFFFFF)),
        (dynamic(0xAAA3BC, 0x6A677C), dynamic(0x0D1013, 0xFFFFFF)),
    ]

    /// Band edges from DESIGN.md "Grade bands": Top 9.8-10, Near Mint 9.0-9.6, Very Fine 8.0-8.5, Fine 6.0-7.5,
    /// Very Good 4.0-5.5, Low 0.5-3.5.
    static func band(for grade: Double) -> (Color, Color) {
        switch grade {
        case 9.75...: return bands[0]
        case 8.95..<9.75: return bands[1]
        case 7.95..<8.95: return bands[2]
        case 5.95..<7.95: return bands[3]
        case 3.95..<5.95: return bands[4]
        default: return bands[5]
        }
    }

    private static func dynamic(_ dark: UInt32, _ light: UInt32) -> Color {
        Color(UIColor { $0.userInterfaceStyle == .light ? rgb(light) : rgb(dark) })
    }

    private static func rgb(_ hex: UInt32) -> UIColor {
        UIColor(red: CGFloat((hex >> 16) & 0xFF) / 255, green: CGFloat((hex >> 8) & 0xFF) / 255,
                blue: CGFloat(hex & 0xFF) / 255, alpha: 1)
    }
}

/// The one primary action on a screen: teal, full width.
struct PrimaryButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var enabled
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.headline)
            .frame(maxWidth: .infinity, minHeight: 48)
            .foregroundStyle(Slab.onAccent)
            .background(Slab.accent.opacity(enabled ? (configuration.isPressed ? 0.8 : 1) : 0.35))
            .clipShape(RoundedRectangle(cornerRadius: 10))
    }
}

struct FieldStyle: ViewModifier {
    func body(content: Content) -> some View {
        content
            .padding(12)
            .background(Slab.surface)
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Slab.border))
            .clipShape(RoundedRectangle(cornerRadius: 8))
    }
}

extension View {
    func slabField() -> some View { modifier(FieldStyle()) }
}

extension View {
    /// A readable column on a wide screen (the iPhone Duo open, 15 Nov), centred, the page around it.
    func readableColumn(_ maxWidth: CGFloat = 620) -> some View {
        frame(maxWidth: maxWidth).frame(maxWidth: .infinity)
    }
}

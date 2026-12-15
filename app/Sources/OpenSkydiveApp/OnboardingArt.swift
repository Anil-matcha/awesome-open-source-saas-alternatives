import AppKit
import OpenSkydiveClient
import OpenSkydiveCore
import SwiftUI

// Decorative art for the onboarding sky band (720 x 176) and the welcome.
// All of it is hidden from VoiceOver; every fact it shows is also in text.

private let paper = Color(nsColor: NSColor(hex: 0xFFFFFF))
private let paperInk = Color(nsColor: NSColor(hex: 0x15171C))
private let paperInk2 = Color(nsColor: NSColor(hex: 0x50555F))
private let paperLine = Color(nsColor: NSColor(hex: 0xD5D8DE))
private let orange = Color(nsColor: NSColor(hex: 0xC93C12))

/// White chip on the sky, with an optional selected ring and check.
private struct SkyChip: View {
    let text: String
    var icon: String?
    var on = false
    var body: some View {
        HStack(spacing: 6) {
            if let icon { Image(systemName: icon).font(.system(size: 12, weight: .semibold)) }
            Text(text).font(.system(size: 13, weight: .semibold))
            if on { Image(systemName: "checkmark.circle.fill").font(.system(size: 12, weight: .bold)).foregroundStyle(orange) }
        }
        .foregroundStyle(paperInk)
        .padding(.horizontal, 13).frame(height: 32)
        .background(Capsule().fill(paper.opacity(on ? 1 : 0.88)))
        .overlay(Capsule().stroke(on ? orange : Color.clear, lineWidth: 2))
        .shadow(color: .black.opacity(0.12), radius: 6, y: 3)
        .fixedSize()
    }
}

/// A small app window on the sky.
private struct MiniWindow<Content: View>: View {
    var width: CGFloat
    var height: CGFloat
    @ViewBuilder var content: Content
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 5) {
                ForEach([0xFF5F57, 0xFEBC2E, 0x28C840] as [UInt32], id: \.self) {
                    Circle().fill(Color(nsColor: NSColor(hex: $0))).frame(width: 8, height: 8)
                }
            }
            .padding(.leading, 10).padding(.top, 9)
            content.frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
        .frame(width: width, height: height)
        .background(RoundedRectangle(cornerRadius: 10).fill(paper))
        .shadow(color: .black.opacity(0.16), radius: 14, y: 8)
    }
}

private func lines(_ widths: [CGFloat]) -> some View {
    VStack(alignment: .leading, spacing: 7) {
        ForEach(widths.indices, id: \.self) { i in Capsule().fill(Color.black.opacity(0.10)).frame(width: widths[i], height: 5) }
    }
}

struct WelcomeArt: View {
    let reduceMotion: Bool
    @State private var float = false
    var body: some View {
        ZStack {
            ForEach(0..<3) { i in
                Circle().stroke(Color.white.opacity(0.35 - Double(i) * 0.1), lineWidth: 1.5)
                    .frame(width: 150 + CGFloat(i) * 70, height: 150 + CGFloat(i) * 70)
            }
            BuddyView(state: .idle).scaleEffect(3.4)
                .offset(y: float ? -6 : 6)
        }
        .offset(y: -150)
        .onAppear {
            guard !reduceMotion else { return }
            withAnimation(.easeInOut(duration: 2.4).repeatForever(autoreverses: true)) { float = true }
        }
    }
}

struct ModelArt: View {
    let selected: String
    func on(_ names: [String]) -> Bool { names.contains(selected) }
    var body: some View {
        ZStack {
            SkyChip(text: "ChatGPT plan", icon: "bubble.left.fill", on: on([ChatGPTPlan.providerName])).offset(x: -205, y: -24)
            SkyChip(text: "OpenAI", icon: "key.fill", on: on(["OpenAI"])).offset(x: -95, y: 22)
            SkyChip(text: "Ollama, on this Mac", icon: "desktopcomputer", on: on(["Local"])).offset(x: -255, y: 28)
            SkyChip(text: "OpenRouter", on: selected == "OpenRouter").offset(x: 118, y: -26)
            SkyChip(text: "Anthropic", on: selected == "Anthropic").offset(x: 235, y: 10)
            SkyChip(text: "Gemini", on: selected == "Gemini").offset(x: 112, y: 30)
            BuddyView(state: .thinking).scaleEffect(2.0)
        }
        .environment(\.colorScheme, .light)
    }
}

struct ShareArt: View {
    let recipients: [String]
    let privateApp: String?
    var body: some View {
        HStack(spacing: 22) {
            ZStack {
                if privateApp != nil {
                    // Every other window is blacked out before anything is sent.
                    RoundedRectangle(cornerRadius: 10).fill(Color.black.opacity(0.82))
                        .frame(width: 150, height: 96).offset(x: -46, y: -18)
                    RoundedRectangle(cornerRadius: 10).fill(Color.black.opacity(0.82))
                        .frame(width: 120, height: 80).offset(x: 62, y: 26)
                }
                MiniWindow(width: 190, height: 112) {
                    HStack(alignment: .top, spacing: 8) {
                        RoundedRectangle(cornerRadius: 5).fill(Color.black.opacity(0.06)).frame(width: 56, height: 72)
                        lines([96, 80, 104, 60])
                    }
                    .padding(10)
                }
                Text(privateApp.map { "Only \($0)" } ?? "Your screen")
                    .font(.system(size: 12, weight: .bold)).foregroundStyle(paperInk)
                    .padding(.horizontal, 9).frame(height: 22)
                    .background(Capsule().fill(paper)).overlay(Capsule().stroke(paperLine))
                    .offset(y: 64)
            }
            HStack(spacing: 6) {
                ForEach(0..<5) { _ in Circle().fill(Color.white.opacity(0.9)).frame(width: 5, height: 5) }
                Image(systemName: "arrowtriangle.right.fill").font(.system(size: 12)).foregroundStyle(.white)
            }
            VStack(alignment: .leading, spacing: 8) {
                if recipients.isEmpty {
                    SkyChip(text: "This Mac only", icon: "desktopcomputer", on: true)
                } else {
                    ForEach(recipients.prefix(3), id: \.self) { SkyChip(text: $0, icon: "building.2.fill") }
                }
            }
        }
        .environment(\.colorScheme, .light)
    }
}

struct PermissionsArt: View {
    let granted: [Bool]
    var body: some View {
        HStack(spacing: 26) {
            tile("hand.tap.fill", "Act", granted[0])
            tile("rectangle.dashed.badge.record", "See", granted[1])
            tile("mic.fill", "Hear", granted[2])
        }
        .environment(\.colorScheme, .light)
    }

    func tile(_ icon: String, _ word: String, _ on: Bool) -> some View {
        VStack(spacing: 8) {
            Image(systemName: icon).font(.system(size: 30, weight: .semibold)).foregroundStyle(paperInk)
                .frame(width: 78, height: 78)
                .background(RoundedRectangle(cornerRadius: 20).fill(paper))
                .overlay(alignment: .topTrailing) {
                    Image(systemName: on ? "checkmark.circle.fill" : "circle.dashed")
                        .font(.system(size: 20, weight: .bold))
                        .foregroundStyle(on ? Color(nsColor: NSColor(hex: 0x137A50)) : paperInk2)
                        .background(Circle().fill(paper))
                        .offset(x: 7, y: -7)
                }
                .shadow(color: .black.opacity(0.14), radius: 10, y: 5)
            Text(word).font(.system(size: 13, weight: .bold)).foregroundStyle(paperInk)
                .padding(.horizontal, 9).frame(height: 22).background(Capsule().fill(paper.opacity(0.9)))
        }
    }
}

/// You speak (wave), OpenSkydive answers in writing (the card).
struct VoiceArt: View {
    var body: some View {
        ZStack {
            ForEach(0..<3) { i in
                Circle().stroke(Color.white.opacity(0.5 - Double(i) * 0.14), lineWidth: 2)
                    .frame(width: 84 + CGFloat(i) * 38, height: 84 + CGFloat(i) * 38)
            }
            BuddyView(state: .listening, micLevel: 0.55).scaleEffect(2.4)
            HStack(spacing: 4) {
                ForEach([10, 22, 34, 18, 28, 12, 24] as [CGFloat], id: \.self) { h in
                    Capsule().fill(Color.white.opacity(0.95)).frame(width: 5, height: h)
                }
            }
            .offset(x: -190)
            VStack(alignment: .leading, spacing: 5) {
                Text("Found one result").font(.system(size: 14, weight: .bold)).foregroundStyle(paperInk)
                Text("Jev Lindqvist, Design. Opened in Directory.")
                    .font(.system(size: 12)).foregroundStyle(paperInk2)
                lines([150, 110])
            }
            .padding(12)
            .frame(width: 210, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 12).fill(paper))
            .shadow(color: .black.opacity(0.14), radius: 10, y: 5)
            .offset(x: 205, y: 0)
        }
        .environment(\.colorScheme, .light)
    }
}

struct ModesArt: View {
    var body: some View {
        HStack(spacing: 44) {
            ZStack(alignment: .topLeading) {
                MiniWindow(width: 170, height: 104) { lines([110, 80, 120]).padding(12) }
                BuddyView(state: .working).scaleEffect(1.7).offset(x: 120, y: 62)
            }
            ZStack(alignment: .topLeading) {
                MiniWindow(width: 170, height: 104) {
                    Text("Search").font(.system(size: 12, weight: .semibold)).foregroundStyle(paperInk)
                        .padding(.horizontal, 10).frame(height: 24)
                        .background(RoundedRectangle(cornerRadius: 6).fill(Color.black.opacity(0.06)))
                        .overlay(RoundedRectangle(cornerRadius: 9).stroke(orange, lineWidth: 2).padding(-5))
                        .padding(16)
                }
                BuddyView(state: .idle).scaleEffect(1.7).offset(x: 92, y: 64)
            }
            HStack(spacing: 6) {
                ForEach(0..<2) { _ in
                    Text("esc").font(.system(size: 17, weight: .semibold, design: .rounded)).foregroundStyle(paperInk)
                        .frame(width: 54, height: 46)
                        .background(RoundedRectangle(cornerRadius: 10).fill(paper))
                        .shadow(color: .black.opacity(0.16), radius: 0, y: 3)
                }
            }
        }
        .environment(\.colorScheme, .light)
    }
}

/// The practice directory with the Drop doing the search (first try).
struct PracticeStage: View {
    let phase: GuidePhase

    // Stage coordinates (720 x 168): the card's search field and button
    // (header 14 + 17, gap 10, field 28 high).
    static let card = CGRect(x: 150, y: 22, width: 380, height: 126)
    static let field = CGPoint(x: 150 + 16 + 150, y: 22 + 14 + 17 + 10 + 14)
    /// Near the button's right edge, so the Drop does not hide its label.
    static let search = CGPoint(x: 150 + 16 + 230 + 8 + 66, y: 22 + 14 + 17 + 10 + 20)
    static let rest = CGPoint(x: 610, y: 116)

    var query: String { phase.rawValue >= GuidePhase.typing.rawValue ? "Jev" : "" }
    var result: String { phase == .done ? "Results for Jev: Jev Lindqvist" : "No search yet" }

    var target: CGPoint {
        switch phase {
        case .idle, .asked: return Self.rest
        case .clickField, .typing: return Self.field
        case .pressSearch, .done: return Self.search
        }
    }

    var buddy: BuddyState {
        switch phase {
        case .idle: return .idle
        case .asked: return .thinking
        case .clickField, .typing, .pressSearch: return .working
        case .done: return .done
        }
    }

    var body: some View {
        ZStack(alignment: .topLeading) {
            Color.clear
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 5) {
                    ForEach([0xFF5F57, 0xFEBC2E, 0x28C840] as [UInt32], id: \.self) {
                        Circle().fill(Color(nsColor: NSColor(hex: $0))).frame(width: 9, height: 9)
                    }
                    Text("Practice: Directory").font(.system(size: 13, weight: .semibold)).foregroundStyle(paperInk).padding(.leading, 8)
                }
                HStack(spacing: 8) {
                    HStack(spacing: 6) {
                        Image(systemName: "magnifyingglass").font(.system(size: 11)).foregroundStyle(paperInk2)
                        Text(query.isEmpty ? "Search people" : query).font(.system(size: 13))
                            .foregroundStyle(query.isEmpty ? paperInk2 : paperInk)
                        Spacer()
                    }
                    .padding(.horizontal, 9).frame(width: 230, height: 28)
                    .background(RoundedRectangle(cornerRadius: 7).fill(paper))
                    .overlay(RoundedRectangle(cornerRadius: 7).stroke(phase == .clickField || phase == .typing ? orange : paperLine,
                                                                      lineWidth: phase == .clickField || phase == .typing ? 2 : 1))
                    Text("Search").font(.system(size: 13, weight: .semibold)).foregroundStyle(paperInk)
                        .frame(width: 76, height: 28)
                        .background(RoundedRectangle(cornerRadius: 7).fill(Color(nsColor: NSColor(hex: 0xEEF0F3))))
                        .overlay(RoundedRectangle(cornerRadius: 7).stroke(phase == .pressSearch ? orange : paperLine,
                                                                          lineWidth: phase == .pressSearch ? 2 : 1))
                }
                HStack(spacing: 6) {
                    if phase == .done {
                        Image(systemName: "checkmark.circle.fill").foregroundStyle(Color(nsColor: NSColor(hex: 0x137A50)))
                    }
                    Text(result).font(.system(size: 12, design: .monospaced)).foregroundStyle(paperInk2)
                }
            }
            .padding(.horizontal, 16).padding(.top, 14)
            .frame(width: Self.card.width, height: Self.card.height, alignment: .topLeading)
            .background(RoundedRectangle(cornerRadius: 12).fill(paper))
            .shadow(color: .black.opacity(0.18), radius: 18, y: 10)
            .offset(x: Self.card.minX, y: Self.card.minY)

            if phase == .asked {
                Text("\u{201C}Search the directory for Jev\u{201D}")
                    .font(.system(size: 13, weight: .semibold)).foregroundStyle(paperInk)
                    .padding(.horizontal, 12).frame(height: 32)
                    .background(Capsule().fill(paper))
                    .shadow(color: .black.opacity(0.14), radius: 8, y: 4)
                    .fixedSize()
                    .offset(x: 470, y: 64)
            }
            // The Drop's tip sits on the target.
            BuddyView(state: buddy).scaleEffect(1.4)
                .frame(width: 28, height: 28)
                .offset(x: target.x - 4, y: target.y - 4)
            if phase.running && phase != .asked {
                Text(phase.caption).font(.system(size: 12, weight: .semibold)).foregroundStyle(.white)
                    .padding(.horizontal, 10).frame(height: 26)
                    .background(Capsule().fill(orange))
                    .fixedSize()
                    .offset(x: target.x + 30, y: target.y + 22)
            }
        }
        .frame(width: 720, height: OnboardingView.heroHeight)
        .environment(\.colorScheme, .light)
    }
}

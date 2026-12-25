import Charts
import SwiftUI

extension Color {
    init(light: UInt32, dark: UInt32) {
        self.init(uiColor: UIColor { t in
            let v = t.userInterfaceStyle == .dark ? dark : light
            return UIColor(red: CGFloat(v >> 16 & 255) / 255, green: CGFloat(v >> 8 & 255) / 255, blue: CGFloat(v & 255) / 255, alpha: 1)
        })
    }
    // the same colours as the web page
    static let page = Color("Background")
    static let card = Color(light: 0xFAF9F6, dark: 0x1B1B1A)
    static let ink = Color(light: 0x171717, dark: 0xEBE9E4)
    static let ink2 = Color(light: 0x4F4D48, dark: 0xAAA79F)
    static let ink3 = Color(light: 0x6B6860, dark: 0x8F8C84)
    static let rule = Color(light: 0xDEDAD1, dark: 0x2C2B29)
    static let accent = Color("AccentColor")
    static let onAccent = Color(light: 0xFFFFFF, dark: 0x111110)
    static let cool = Color(light: 0x2C6B8A, dark: 0x6EB0CF)
    static let good = Color(light: 0x3B7A39, dark: 0x7FBF6A)
    static let bad = Color(light: 0xC0301C, dark: 0xFF5A43)
}

extension Tone {
    var color: Color { switch self { case .ok: .good; case .warn: .accent; case .bad: .bad; case .quiet: .ink3 } }
}

struct Card<Content: View>: View {
    var title: String?
    @ViewBuilder var content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if let title { Text(title).font(.headline).accessibilityAddTraits(.isHeader) }
            content
        }
        .padding(18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.card, in: .rect(cornerRadius: 16))
    }
}

struct Pill: View {
    let status: Status
    var body: some View {
        HStack(spacing: 7) {
            Circle().frame(width: 7, height: 7)
            Text(status.text).font(.subheadline.weight(.semibold))
        }
        .foregroundStyle(status.tone.color)
        .padding(.horizontal, 11).padding(.vertical, 5)
        .background(status.tone.color.opacity(0.13), in: .capsule)
        .accessibilityElement(children: .combine)
    }
}

/// A large value under its name.
struct Readout: View {
    let label: String
    let value: String
    var sub: String?
    var hot = false
    var size: CGFloat = 44

    var body: some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(label).font(.footnote).foregroundStyle(Color.ink2).lineLimit(1)
            Text(value).font(.system(size: size, weight: .regular).width(.condensed).monospacedDigit()).foregroundStyle(hot ? Color.accent : .ink).lineLimit(1).minimumScaleFactor(0.6)
            if let sub { Text(sub).font(.footnote).foregroundStyle(Color.ink3).lineLimit(2) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}

/// In percent, or in turns where the server only tells those.
struct FanReadout: View {
    let s: Server
    var size: CGFloat = 44
    var body: some View {
        if s.fanPct == nil, let rpm = s.fanRpm { Readout(label: "Fans, RPM", value: "\(Int(rpm))", size: size) } else { Readout(label: "Fans", value: pct(s.fanPct), size: size) }
    }
}

struct Notice: View {
    let text: String
    var tone = Tone.bad
    var body: some View {
        Text(text).font(.subheadline).foregroundStyle(Color.ink).padding(14).frame(maxWidth: .infinity, alignment: .leading)
            .background(tone.color.opacity(0.13), in: .rect(cornerRadius: 12))
    }
}

/// Puts its children side by side and starts a new line when they no longer fit.
struct Flow: Layout {
    var gap: CGFloat = 8

    private func place(_ width: CGFloat, _ views: Subviews) -> ([CGPoint], CGSize) {
        var at = CGPoint.zero, row: CGFloat = 0, widest: CGFloat = 0, out: [CGPoint] = []
        for v in views {
            let s = v.sizeThatFits(.unspecified)
            if at.x > 0, at.x + s.width > width { at = CGPoint(x: 0, y: at.y + row + gap); row = 0 }
            out.append(at)
            at.x += s.width + gap
            row = max(row, s.height)
            widest = max(widest, at.x - gap)
        }
        return (out, CGSize(width: widest, height: at.y + row))
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize { place(proposal.width ?? .infinity, subviews).1 }
    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (v, p) in zip(subviews, place(bounds.width, subviews).0) { v.place(at: CGPoint(x: bounds.minX + p.x, y: bounds.minY + p.y), proposal: .unspecified) }
    }
}

struct Choices<T: Hashable>: View {
    let options: [(T, String)]
    let selected: T
    let choose: (T) -> Void

    var body: some View {
        Flow {
            ForEach(options, id: \.0) { value, label in
                Button { choose(value) } label: {
                    Text(label).font(.subheadline.weight(.medium)).padding(.horizontal, 14).frame(height: 38)
                        .foregroundStyle(value == selected ? Color.page : .ink2)
                        .background(value == selected ? Color.ink : .clear, in: .capsule)
                        .overlay(Capsule().strokeBorder(value == selected ? .clear : Color.rule))
                        .contentShape(.capsule)
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(value == selected ? .isSelected : [])
            }
        }
    }
}

struct Main: ButtonStyle {
    @Environment(\.isEnabled) private var enabled
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.font(.body.weight(.semibold)).frame(maxWidth: .infinity).frame(height: 50).foregroundStyle(Color.onAccent)
            .background(Color.accent.opacity(enabled ? (configuration.isPressed ? 0.8 : 1) : 0.4), in: .capsule)
    }
}

/// A slider that says its value, with steps of one for the last bit.
struct Dial: View {
    let label: String
    let value: Double
    let range: ClosedRange<Double>
    let unit: String
    let change: (Double) -> Void

    var body: some View {
        VStack(spacing: 4) {
            HStack {
                Text(label).font(.subheadline)
                Spacer()
                Step(symbol: "minus", says: "Lower: \(label)") { change(max(range.lowerBound, value.rounded() - 1)) }
                Text("\(Int(value.rounded()))\(unit)").font(.headline.monospacedDigit()).frame(minWidth: 52)
                Step(symbol: "plus", says: "Raise: \(label)") { change(min(range.upperBound, value.rounded() + 1)) }
            }
            Slider(value: Binding(get: { min(max(value, range.lowerBound), range.upperBound) }, set: { change($0.rounded()) }), in: range).accessibilityLabel(label)
        }
    }
}

struct Step: View {
    let symbol: String
    let says: String
    let run: () -> Void
    var body: some View {
        Button(action: run) { Image(systemName: symbol).font(.body.weight(.semibold)).frame(width: 44, height: 40).contentShape(.rect) }
            .buttonStyle(.plain).foregroundStyle(Color.accent).accessibilityLabel(says)
    }
}

/// CPU temperature (°C) and fan speed (%), which share one scale from 0 to 100. A gap in the readings stays a gap.
struct HistoryChart: View {
    let points: [Point]
    let hours: Int

    private struct Mark: Identifiable { let id: String; let date: Date; let value: Double; let series: String; let run: Int }
    private var marks: [Mark] {
        var out: [Mark] = []
        for (series, value) in [("CPU °C", \Point.cpu), ("Fans %", \Point.fan)] {
            var run = 0, last: Double?
            for p in points {
                guard let v = p[keyPath: value] else { last = nil; continue }
                if let l = last, p.t - l <= 900 {} else { run += 1 }
                last = p.t
                out.append(Mark(id: "\(series)\(p.t)", date: p.date, value: v, series: series, run: run))
            }
        }
        return out
    }

    var body: some View {
        Chart(marks) { m in
            LineMark(x: .value("Time", m.date), y: .value("Value", m.value), series: .value("Line", "\(m.series)\(m.run)")).foregroundStyle(by: .value("What", m.series))
                .lineStyle(StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
        }
        .chartForegroundStyleScale(["CPU °C": Color.accent, "Fans %": Color.cool])
        .chartYScale(domain: 0...100)
        .chartXScale(domain: Date.now.addingTimeInterval(-Double(hours) * 3600)...Date.now)
        .chartXAxis { AxisMarks(values: .automatic(desiredCount: 4)) { _ in AxisGridLine(); AxisValueLabel(format: hours > 24 ? .dateTime.weekday() : .dateTime.hour().minute()) } }
        .frame(height: 190)
    }
}

struct Spark: View {
    let points: [Point]
    var body: some View {
        Canvas { c, size in
            var path = Path(), last: Double?
            let now = Date.now.timeIntervalSince1970
            for p in points where p.t > now - 3600 {
                guard let v = p.cpu else { last = nil; continue }
                let q = CGPoint(x: (p.t - now + 3600) / 3600 * size.width, y: size.height * (1 - min(max((v - 20) / 75, 0), 1)))
                if let l = last, p.t - l < 300 { path.addLine(to: q) } else { path.move(to: q) }
                last = p.t
            }
            c.stroke(path, with: .color(.accent), style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
        }
        .frame(height: 34).accessibilityHidden(true)
    }
}

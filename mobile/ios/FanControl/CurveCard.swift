import SwiftUI

/// The curves of a profile, with points to drag as in a PC's fan tool.
struct CurveCard: View {
    let m: AppModel
    let f: Floor
    let admin: Bool
    @State private var shown: String?
    @State private var which = 0
    @State private var picked: Int?

    var body: some View {
        if let saved = f.profiles.first(where: { $0.id == shown ?? f.profile }) ?? f.profiles.first {
            let p = m.draft.flatMap { $0.id == saved.id ? $0 : nil } ?? saved
            Card(title: "Fan curve") {
                // stays in its place while there is something to save: the graph must not move under the finger
                Choices(options: f.profiles.map { ($0.id, $0.id == f.profile ? "\($0.name) · in use" : $0.name) }, selected: saved.id) { shown = $0; which = 0; picked = nil }
                    .disabled(m.draft != nil).opacity(m.draft == nil ? 1 : 0.5)
                if p.curves.count > 1 { Choices(options: p.curves.enumerated().map { ($0.offset, $0.element.name) }, selected: which) { which = $0; picked = nil } }
                if p.curves.indices.contains(which) { curve(p, p.curves[which]) }
                if admin { limits(p) } else {
                    Text("From \(pct(p.least)) to \(pct(p.most))" + (p.target.map { ", keeping the CPU under \(deg($0))C" } ?? "")).font(.footnote).foregroundStyle(Color.ink2)
                }
            }
        }
    }

    private func put(_ p: Profile, _ c: Curve) {
        var p = p
        p.curves[which] = c
        m.edit(p)
    }

    @ViewBuilder private func curve(_ p: Profile, _ c: Curve) -> some View {
        Graph(curve: c, profile: p, now: f.now(c.source)?.value, emergency: c.source == "cpu" ? f.cpuEmergency : nil, editable: admin, picked: $picked) { put(p, $0) }
        if admin, let i = picked, c.points.indices.contains(i) {
            let q = c.points[i]
            HStack(spacing: 0) {
                Step(symbol: "minus", says: "Cooler") { put(p, c.moved(i, q.celsius - 1, q.percent)) }
                Text("\(Int(q.celsius))°C").monospacedDigit().frame(minWidth: 48)
                Step(symbol: "plus", says: "Warmer") { put(p, c.moved(i, q.celsius + 1, q.percent)) }
                Spacer()
                Step(symbol: "minus", says: "Slower") { put(p, c.moved(i, q.celsius, q.percent - 1)) }
                Text("\(Int(q.percent))%").monospacedDigit().frame(minWidth: 48)
                Step(symbol: "plus", says: "Faster") { put(p, c.moved(i, q.celsius, q.percent + 1)) }
            }
            if c.points.count > 2 { Button("Remove this point", role: .destructive) { picked = nil; put(p, c.removed(i)) }.font(.subheadline).buttonStyle(.borderless) }
        } else if admin { Text("Drag a point, or tap the graph to add one.").font(.footnote).foregroundStyle(Color.ink3) }
    }

    @ViewBuilder private func limits(_ p: Profile) -> some View {
        Dial(label: "Never below", value: p.least, range: 0...100, unit: "%") { v in var q = p; q.least = v; q.most = max(q.most, v, 10); m.edit(q) }
        Dial(label: "Never ask above", value: p.most, range: 10...100, unit: "%") { v in var q = p; q.most = v; q.least = min(q.least, v); m.edit(q) }
        Text("The limit gives way close to the emergency temperature, and the server can always go faster on its own.").font(.footnote).foregroundStyle(Color.ink3)
        Toggle("Hold a CPU temperature", isOn: Binding(get: { p.target != nil }, set: { on in var q = p; q.target = on ? 65 : nil; m.edit(q) })).font(.subheadline).tint(.accent)
        if let t = p.target { Dial(label: "Keep the CPU under", value: t, range: 40...f.targetTop, unit: "°C") { v in var q = p; q.target = v; m.edit(q) } }
        if m.draft != nil {
            if let says = m.draftSays { Text(says).font(.footnote).foregroundStyle(Color.ink2) }
            HStack(spacing: 10) {
                Button { picked = nil; m.edit(nil) } label: { Text("Discard").fontWeight(.semibold).frame(maxWidth: .infinity).frame(height: 50).overlay(Capsule().strokeBorder(Color.rule)).contentShape(.capsule) }
                    .buttonStyle(.plain)
                Button("Save") { m.save() }.buttonStyle(Main()).disabled(m.busy)
            }
        }
    }
}

private struct Graph: View {
    let curve: Curve
    let profile: Profile
    let now: Double?
    let emergency: Double?
    let editable: Bool
    @Binding var picked: Int?
    let change: (Curve) -> Void

    var body: some View {
        GeometryReader { g in
            let a = Area(size: g.size)
            Canvas { c, _ in draw(c, a) }
                .contentShape(.rect)
                .onTapGesture { at in
                    let t = a.celsius(at.x)
                    guard editable, (16...99).contains(t) else { return }
                    let grown = curve.added(t)
                    guard grown.points.count > curve.points.count else { return }
                    change(grown)
                    picked = grown.points.firstIndex { $0.celsius == t.rounded() }
                }
                .accessibilityHidden(true)
            ForEach(curve.points.indices, id: \.self) { i in
                let q = curve.points[i], chosen = i == picked && editable
                Circle().fill(chosen ? Color.accent : .ink).frame(width: chosen ? 18 : 13).padding(3).background(Color.card, in: .circle)
                    .frame(width: 44, height: 44).contentShape(.circle)
                    .position(a.at(q))
                    .gesture(DragGesture(minimumDistance: 0, coordinateSpace: .named("graph")).onChanged { d in
                        picked = i
                        if abs(d.translation.width) + abs(d.translation.height) > 2 { change(curve.moved(i, a.celsius(d.location.x), a.percent(d.location.y))) }
                    }, isEnabled: editable)
                    .accessibilityElement()
                    .accessibilityLabel("Curve point \(i + 1)")
                    .accessibilityIdentifier("point-\(i + 1)")
                    .accessibilityValue("\(Int(q.celsius)) degrees, \(Int(q.percent)) percent")
                    .accessibilityAdjustableAction { change(curve.moved(i, q.celsius, q.percent + ($0 == .increment ? 5 : -5))) }
            }
        }
        .coordinateSpace(.named("graph"))
        .frame(height: 230)
    }

    private func draw(_ c: GraphicsContext, _ a: Area) {
        let small = { (s: String, color: Color) in Text(s).font(.caption2.monospacedDigit()).foregroundStyle(color) }
        for v in stride(from: 0.0, through: 100, by: 25) {
            c.stroke(Path { $0.move(to: CGPoint(x: a.left, y: a.y(v))); $0.addLine(to: CGPoint(x: a.right, y: a.y(v))) }, with: .color(.rule), lineWidth: 1)
            c.draw(small("\(Int(v))%", .ink3), at: CGPoint(x: a.left - 6, y: a.y(v)), anchor: .trailing)
        }
        for t in stride(from: 20.0, through: 100, by: 20) { c.draw(small("\(Int(t))°", .ink3), at: CGPoint(x: a.x(t), y: a.bottom + 5), anchor: t == 100 ? .topTrailing : .top) }
        let shade = GraphicsContext.Shading.color(.ink.opacity(0.07))
        if profile.least > 0 { c.fill(Path(CGRect(x: a.left, y: a.y(profile.least), width: a.right - a.left, height: a.bottom - a.y(profile.least))), with: shade) }
        if profile.most < 100 { c.fill(Path(CGRect(x: a.left, y: a.top, width: a.right - a.left, height: a.y(profile.most) - a.top)), with: shade) }
        if let e = emergency { c.stroke(Path { $0.move(to: CGPoint(x: a.x(e), y: a.top)); $0.addLine(to: CGPoint(x: a.x(e), y: a.bottom)) }, with: .color(.bad.opacity(0.6)), lineWidth: 1.5) }
        c.stroke(Path {
            $0.move(to: CGPoint(x: a.left, y: a.y(curve.points[0].percent)))
            for q in curve.points { $0.addLine(to: a.at(q)) }
            $0.addLine(to: CGPoint(x: a.right, y: a.y(curve.points.last!.percent)))
        }, with: .color(.ink), style: StrokeStyle(lineWidth: 2.5, lineCap: .round, lineJoin: .round))
        if let now {
            let here = CGPoint(x: a.x(now), y: a.y(curve.at(now)))
            c.stroke(Path { $0.move(to: here); $0.addLine(to: CGPoint(x: here.x, y: a.bottom)) }, with: .color(.accent), lineWidth: 1.5)
            c.fill(Path(ellipseIn: CGRect(x: here.x - 5, y: here.y - 5, width: 10, height: 10)), with: .color(.accent))
            c.draw(small("\(Int(now))° now", .accent), at: CGPoint(x: here.x + (now > 75 ? -6 : 6), y: a.bottom - 3), anchor: now > 75 ? .bottomTrailing : .bottomLeading)
        }
    }
}

/// Where temperatures and percents are on the graph.
private struct Area {
    static let cold = 15.0, hot = 100.0
    let left = 38.0, top = 12.0, right, bottom: Double
    init(size: CGSize) { right = size.width - 12; bottom = size.height - 24 }
    func x(_ t: Double) -> Double { left + (min(max(t, Area.cold), Area.hot) - Area.cold) / (Area.hot - Area.cold) * (right - left) }
    func y(_ v: Double) -> Double { bottom - v / 100 * (bottom - top) }
    func at(_ p: CurvePoint) -> CGPoint { CGPoint(x: x(p.celsius), y: y(p.percent)) }
    func celsius(_ x: Double) -> Double { Area.cold + (x - left) / (right - left) * (Area.hot - Area.cold) }
    func percent(_ y: Double) -> Double { (bottom - y) / (bottom - top) * 100 }
}

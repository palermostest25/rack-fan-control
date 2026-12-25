import SwiftUI

struct ServerScreen: View {
    let m: AppModel
    let id: String

    var body: some View {
        let s = m.server(id)
        ScrollView {
            VStack(spacing: 14) {
                if let e = m.error { Notice(text: "\(e) These are the last readings.") }
                if let s {
                    if !s.floors { PlainPage(m: m, s: s) } else if let f = m.floor { FloorPage(m: m, s: s, f: f) } else { ProgressView().padding(60) }
                } else { Text("This server is gone.") }
            }
            .frame(maxWidth: 720).padding(.horizontal, 16).padding(.bottom, 30).frame(maxWidth: .infinity)
        }
        .background(Color.page)
        .navigationTitle(s?.name ?? "").navigationBarTitleDisplayMode(.inline)
        .onAppear { m.open(id) }
        .overlay(alignment: .bottom) {
            if let text = m.message {
                Text(text).font(.subheadline.weight(.medium)).foregroundStyle(Color.page).padding(.horizontal, 18).padding(.vertical, 12)
                    .background(Color.ink, in: .rect(cornerRadius: 14)).padding().transition(.move(edge: .bottom).combined(with: .opacity))
                    .task(id: text) {
                        UIAccessibility.post(notification: .announcement, argument: text)
                        try? await Task.sleep(for: .seconds(3))
                        if m.message == text { m.message = nil }
                    }
            }
        }
        .animation(.snappy, value: m.message)
    }
}

private struct FloorPage: View {
    let m: AppModel
    let s: Server
    let f: Floor
    private var admin: Bool { m.overview?.admin == true && !s.stale }

    var body: some View {
        if s.stale { Notice(text: s.error ?? "Offline: these are the last readings.") } else if let e = s.error { Notice(text: e) }
        if let a = f.alert { Notice(text: a, tone: f.status.tone == .bad ? .bad : .warn) }
        Card {
            HStack {
                Text(f.model ?? "").font(.subheadline).foregroundStyle(Color.ink2)
                Spacer()
                Pill(status: s.stale ? s.status : f.status)
            }
            HStack(alignment: .top, spacing: 12) {
                Readout(label: "Hottest CPU", value: deg(f.cpu), hot: (f.cpu ?? 0) >= f.cpuEmergency - 8, size: 58)
                Readout(label: "Fans", value: pct(s.fanPct), size: 58)
            }
            HStack(alignment: .top, spacing: 12) {
                Readout(label: f.mode == "control" ? "Asked: at least" : "Would ask", value: pct(f.requested),
                        sub: f.mode != "control" ? "nothing is sent" : f.confirmed.map { "confirmed \(pct($0))" } ?? "being confirmed", size: 28)
                if let inlet = f.inlet { Readout(label: "Inlet air", value: deg(inlet), sub: f.watts.map { "\(Int($0)) W" }, size: 28) } else {
                    Readout(label: "Hottest drive", value: deg(f.now("storage")?.value), sub: f.now("storage")?.name, size: 28)
                }
            }
            if let why = f.reason { Text(why.prefix(1).uppercased() + why.dropFirst()).font(.subheadline).foregroundStyle(Color.ink2) }
        }
        if !f.runtime.isEmpty { InForce(m: m, f: f, admin: admin) }
        if admin { AskCard(m: m, f: f) }
        CurveCard(m: m, f: f, admin: admin)
        HistoryCard(m: m)
        Fans(f: f)
        Temperatures(f: f)
        if admin { ModeCard(m: m, f: f) }
    }
}

private struct InForce: View {
    let m: AppModel
    let f: Floor
    let admin: Bool
    var body: some View {
        Card(title: "Now") {
            ForEach(f.runtime) { r in
                VStack(alignment: .leading, spacing: 4) {
                    Text(r.text)
                    TimelineView(.periodic(from: .now, by: 1)) { t in
                        Text(r.left.map { "\(left($0 - t.date.timeIntervalSince(m.floorAt))) left" } ?? "until cancelled").font(.footnote).foregroundStyle(Color.ink2)
                    }
                    if admin {
                        HStack(spacing: 22) {
                            Button("Cancel") { m.cancel(r.id) }.accessibilityIdentifier("cancel-\(r.id)")
                            if r.left != nil { Button("+30 min") { m.extend(r.id) } }
                        }
                        .font(.subheadline.weight(.semibold)).buttonStyle(.borderless).frame(minHeight: 40).disabled(m.busy)
                    }
                }
            }
        }
    }
}

private struct AskCard: View {
    private enum Kind: String, CaseIterable { case minimum = "Minimum", hold = "Hold a temperature", more = "More cooling", profile = "Profile", full = "Full speed" }
    let m: AppModel
    let f: Floor
    @State private var kind = Kind.minimum
    @State private var least: Double
    @State private var celsius: Double
    @State private var points = 10
    @State private var profile: String
    @State private var minutes: Int? = 30

    init(m: AppModel, f: Floor) {
        self.m = m; self.f = f
        _least = State(initialValue: (f.requested ?? 40).rounded())
        _celsius = State(initialValue: f.target ?? 65)
        _profile = State(initialValue: f.profile ?? f.profiles.first?.id ?? "")
    }

    private var ask: Ask {
        switch kind {
        case .minimum: .minimum(Int(max(1, least)))
        case .hold: .hold(Int(celsius))
        case .more: .more(points)
        case .profile: .profile(profile)
        case .full: .full
        }
    }
    private struct Key: Equatable { let ask: Ask; let minutes: Int? }

    var body: some View {
        Card(title: "Right now") {
            Choices(options: Kind.allCases.map { ($0, $0.rawValue) }, selected: kind) { kind = $0 }
            switch kind {
            case .minimum: Dial(label: "Fans at least", value: least, range: 5...100, unit: "%") { least = $0 }
            case .hold: Dial(label: "Keep the CPU under", value: celsius, range: 40...f.targetTop, unit: "°C") { celsius = $0 }
            case .more: Choices(options: [5, 10, 20, 30, 40].map { ($0, "+\($0) points") }, selected: points) { points = $0 }
            case .profile:
                Choices(options: f.profiles.map { ($0.id, $0.name) }, selected: profile) { profile = $0 }
                if let note = f.profiles.first(where: { $0.id == profile })?.note { Text(note).font(.footnote).foregroundStyle(Color.ink2) }
            case .full: Text("Every fan at its fastest. Loud.").foregroundStyle(Color.ink2)
            }
            Text("For").font(.footnote).foregroundStyle(Color.ink2)
            Choices(options: [(15, "15 min"), (30, "30 min"), (60, "1 h"), (120, "2 h"), (nil, "Until cancelled")] as [(Int?, String)], selected: minutes) { minutes = $0 }
            if let p = m.preview {
                VStack(alignment: .leading) {
                    Text([p.text, p.floor.map { "now at least \(pct($0))" }].compactMap { $0 }.joined(separator: " · ")).foregroundStyle(Color.ink2).accessibilityIdentifier("preview")
                    ForEach(p.warnings, id: \.self) { Text($0).foregroundStyle(Color.accent) }
                }
                .font(.footnote)
            }
            Button("Apply") { m.ask(ask.json(minutes: minutes)) }.buttonStyle(Main()).disabled(m.busy)
        }
        .onChange(of: Key(ask: ask, minutes: minutes), initial: true) { m.preview(ask.json(minutes: minutes)) }
    }
}

private struct HistoryCard: View {
    let m: AppModel
    var body: some View {
        Card(title: "History") {
            Choices(options: [(6, "6 h"), (24, "24 h"), (168, "7 days")], selected: m.hours) { m.show(hours: $0) }
            HistoryChart(points: m.history, hours: m.hours)
        }
    }
}

private struct Fans: View {
    let f: Floor
    var body: some View {
        Card(title: "Fans") {
            if f.fans.isEmpty { Text("No fan readings").foregroundStyle(Color.ink2) }
            ForEach(f.fans) { fan in
                VStack(spacing: 6) {
                    HStack {
                        Text(fan.name)
                        Spacer()
                        Text(fan.ok ? [pct(fan.pct), fan.rpm.map { "\(Int($0)) RPM" }].compactMap { $0 }.joined(separator: " · ") : "Fault").foregroundStyle(fan.ok ? Color.ink : .bad).monospacedDigit()
                    }
                    .font(.subheadline)
                    GeometryReader { g in
                        ZStack(alignment: .leading) {
                            Capsule().fill(Color.rule)
                            Capsule().fill(!fan.ok ? Color.bad : fan.fresh ? .cool : .ink3).frame(width: g.size.width * min(max((fan.pct ?? 0) / 100, 0), 1))
                            if let least = fan.minimum { Rectangle().fill(Color.ink).frame(width: 3).offset(x: (g.size.width - 3) * min(max(least / 100, 0), 1)) }
                        }
                    }
                    .frame(height: 8)
                }
                .accessibilityElement(children: .combine)
            }
            if f.fans.contains(where: { $0.minimum != nil }) {
                Text("The mark is the confirmed minimum. The server can always go faster on its own.").font(.footnote).foregroundStyle(Color.ink3)
            }
        }
    }
}

private struct Temperatures: View {
    let f: Floor
    @State private var all = false
    var body: some View {
        let rows = f.readings.filter { $0.kind != "cpu_core" && $0.ok && $0.value != nil }.sorted { $0.value! > $1.value! }
        if !rows.isEmpty {
            Card(title: "Temperatures") {
                ForEach(all ? rows : Array(rows.prefix(6))) { r in
                    HStack { Text(r.name).lineLimit(1); Spacer(); Text(deg(r.value)).monospacedDigit() }.font(.subheadline).accessibilityElement(children: .combine)
                }
                if rows.count > 6 { Button(all ? "Fewer" : "All \(rows.count)") { all.toggle() }.font(.subheadline.weight(.semibold)).buttonStyle(.borderless) }
            }
        }
    }
}

private struct ModeCard: View {
    let m: AppModel
    let f: Floor
    @State private var asked: String?

    var body: some View {
        let on = asked == "control"
        Card(title: "Mode") {
            Choices(options: [("monitor", "Monitor"), ("dry_run", "Dry run"), ("control", "Control")], selected: f.mode) { to in
                guard to != f.mode else { return }
                if to == "control" || f.mode == "control" { asked = to } else { m.set(mode: to) }
            }
            .disabled(m.busy)
            if f.mode != "control", !f.openChecks.isEmpty { Text("Before Control: " + f.openChecks.joined(separator: "; ")).font(.footnote).foregroundStyle(Color.ink2) }
        }
        .alert(on ? "Turn control on?" : "Stop controlling?", isPresented: Binding(get: { asked != nil }, set: { if !$0 { asked = nil } }), presenting: asked) { to in
            Button(to == "control" ? "Turn on" : "Stop", role: to == "control" ? nil : .destructive) { m.set(mode: to) }
            Button("Cancel", role: .cancel) {}
        } message: { to in
            Text(to == "control" ? "The profile raises the fans' minimum speeds from now on. The server can always go faster on its own."
                : "The native minimums are restored first if the server is cool; otherwise the raised ones stay.")
        }
    }
}

/// A server that is driven by set speeds: its readings, with the web page for its settings.
private struct PlainPage: View {
    let m: AppModel
    let s: Server
    var body: some View {
        if let e = s.error { Notice(text: e) }
        Card {
            HStack { Text(s.model ?? "").foregroundStyle(Color.ink2); Spacer(); Pill(status: s.status) }
            HStack(alignment: .top, spacing: 12) {
                Readout(label: "Hottest CPU", value: deg(s.cpu), size: 58)
                Readout(label: "Fans", value: pct(s.fanPct), sub: s.fanRpm.map { "\(Int($0)) RPM" }, size: 58)
            }
            if let why = s.reason { Text(why).font(.subheadline).foregroundStyle(Color.ink2) }
        }
        HistoryCard(m: m)
        Card {
            Text("This server's fan settings are on its web page.").foregroundStyle(Color.ink2)
            if let u = URL(string: "\(m.address)/#/server/\(s.id)") { Link("Open the web page", destination: u).fontWeight(.semibold) }
        }
    }
}

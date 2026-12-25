import Foundation

/// What the server's API says, read leniently: a field that is missing or null is nil here, never zero.
typealias JSON = [String: Any]

extension Dictionary where Key == String, Value == Any {
    func num(_ k: String) -> Double? { (self[k] as? NSNumber)?.doubleValue }
    func str(_ k: String) -> String? { (self[k] as? String).flatMap { $0.isEmpty ? nil : $0 } }
    func flag(_ k: String, _ other: Bool = false) -> Bool { self[k] as? Bool ?? other }
    func obj(_ k: String) -> JSON? { self[k] as? JSON }
    func list(_ k: String) -> [JSON] { self[k] as? [JSON] ?? [] }
}

struct Unreadable: LocalizedError { var errorDescription: String? { "The answer could not be read. The server may be older than 3.0." } }

enum Tone { case ok, warn, bad, quiet }

struct Status: Equatable {
    let text: String
    let tone: Tone

    static func of(_ phase: String?, profile: String? = nil) -> Status {
        switch phase {
        case "monitoring": Status(text: "Monitoring", tone: .ok)
        case "dry run": Status(text: "Dry run", tone: .warn)
        case "active": Status(text: profile ?? "Active", tone: .ok)
        case "testing": Status(text: "Testing", tone: .warn)
        case "handover": Status(text: "Handing back", tone: .warn)
        case "emergency": Status(text: "Emergency cooling", tone: .bad)
        case "failsafe": Status(text: "Failsafe", tone: .warn)
        case "degraded": Status(text: "Degraded", tone: .bad)
        case "reconnecting": Status(text: "Reconnecting", tone: .warn)
        case "security": Status(text: "Security stop", tone: .bad)
        default: Status(text: "Starting", tone: .quiet)
        }
    }
}

struct Point: Identifiable {
    let t: Double
    let cpu: Double?
    let fan: Double?
    var id: Double { t }
    var date: Date { Date(timeIntervalSince1970: t) }

    static func parse(_ o: JSON) -> [Point] { o.list("points").map { Point(t: $0.num("t") ?? 0, cpu: $0.num("cpu"), fan: $0.num("fanpct") ?? $0.num("speed")) } }
}

struct Server: Identifiable {
    let id: String
    let name: String
    let model, system, phase, effective, error, profile, reason: String?
    let cpu, inlet, watts, fanPct, fanRpm, requested, confirmed: Double?
    let failsafe, stale, floors: Bool
    let spark: [Point]

    init(_ o: JSON) throws {
        guard let id = o.str("id") else { throw Unreadable() }
        self.id = id
        name = o.str("name") ?? id
        model = o.str("model"); system = o.str("agent_name"); phase = o.str("phase"); effective = o.str("effective")
        error = o.str("error"); profile = o.str("profile"); reason = o.str("reason")
        cpu = o.num("cpu_temp"); inlet = o.num("inlet"); watts = o.num("watts"); fanPct = o.num("fan_pct"); fanRpm = o.num("fan_rpm")
        requested = o.num("requested"); confirmed = o.num("confirmed")
        failsafe = o.flag("failsafe"); stale = o.flag("stale"); floors = o.str("semantics") == "minimum_floor"
        spark = (o["spark"] as? [[Any]] ?? []).compactMap { p in
            guard p.count > 1, let t = p[0] as? NSNumber else { return nil }
            return Point(t: t.doubleValue, cpu: (p[1] as? NSNumber)?.doubleValue, fan: nil)
        }
    }

    var status: Status {
        if stale { return Status(text: "Offline", tone: .bad) }
        if error != nil { return Status(text: "No reading", tone: .bad) }
        if floors { return .of(phase, profile: profile) }
        if failsafe { return Status(text: "Failsafe", tone: .warn) }
        guard let effective else { return Status(text: "Starting", tone: .quiet) }
        return Status(text: effective == "monitor" ? "Monitoring" : effective.prefix(1).uppercased() + effective.dropFirst(), tone: .ok)
    }
}

struct Overview {
    let servers: [Server]
    let admin: Bool
    let version: String

    init(_ o: JSON) throws {
        guard o["servers"] is [Any] else { throw Unreadable() }
        servers = try o.list("servers").map(Server.init)
        admin = o.str("role") == "admin" || !o.flag("auth", true)
        version = o.str("version") ?? "?"
    }
}

/// A point of a curve: at this temperature, at least this percent.
struct CurvePoint: Equatable {
    var celsius: Double
    var percent: Double
}

struct Curve {
    let name: String
    let source: String
    var points: [CurvePoint]
    private let raw: JSON

    init(_ o: JSON) throws {
        points = (o["points"] as? [[NSNumber]] ?? []).filter { $0.count == 2 }.map { CurvePoint(celsius: $0[0].doubleValue, percent: $0[1].doubleValue) }
        guard points.count >= 2 else { throw Unreadable() }
        name = o.str("name") ?? "Curve"
        source = o.str("source") ?? "cpu"
        raw = o
    }

    func at(_ t: Double) -> Double {
        if t <= points[0].celsius { return points[0].percent }
        for (a, b) in zip(points, points.dropFirst()) where t <= b.celsius {
            return a.percent + (b.percent - a.percent) * (t - a.celsius) / (b.celsius - a.celsius)
        }
        return points.last!.percent
    }

    /// A point stays between its neighbours: temperatures rise, and a floor never falls as it gets hotter.
    func moved(_ i: Int, _ t: Double, _ v: Double) -> Curve {
        let lo = i > 0 ? points[i - 1] : nil, hi = i + 1 < points.count ? points[i + 1] : nil
        var c = self
        c.points[i] = CurvePoint(celsius: min(max(t.rounded(), (lo?.celsius ?? 9) + 1), (hi?.celsius ?? 111) - 1),
                                 percent: min(max(v.rounded(), lo?.percent ?? 0), hi?.percent ?? 100))
        return c
    }

    func added(_ t: Double) -> Curve {
        let t = t.rounded()
        guard points.count < 20, !points.contains(where: { $0.celsius == t }) else { return self }
        var c = self
        c.points.append(CurvePoint(celsius: t, percent: at(t).rounded()))
        c.points.sort { $0.celsius < $1.celsius }
        return c
    }

    func removed(_ i: Int) -> Curve {
        guard points.count > 2 else { return self }
        var c = self
        c.points.remove(at: i)
        return c
    }

    var json: JSON { raw.merging(["points": points.map { [$0.celsius, $0.percent] }]) { $1 } }
}

struct Profile: Identifiable {
    let id: String
    let name: String
    let note: String?
    var least, most: Double
    var target: Double?
    var curves: [Curve]
    private let raw: JSON

    init(id: String, _ o: JSON) throws {
        self.id = id
        name = o.str("name") ?? id
        note = o.str("note")
        least = o.num("min_floor") ?? 0
        most = o.num("max_floor") ?? 100
        target = o.num("target")
        curves = try o.list("curves").map(Curve.init)
        raw = o
    }

    /// The whole profile as the server keeps it, with what was edited: what the app does not know stays as it was.
    var json: JSON {
        raw.merging(["min_floor": least, "max_floor": most, "target": target.map { $0 as Any } ?? NSNull(), "curves": curves.map(\.json)]) { $1 }
    }
}

struct Fan: Identifiable {
    let id: Int
    let name: String
    let pct, rpm, minimum: Double?
    let ok, fresh: Bool
}

struct Reading: Identifiable {
    let id, name, kind: String
    let value: Double?
    let ok: Bool
}

struct Running: Identifiable {
    let id, text: String
    let left: Double?
}

struct Floor {
    var phase, phaseWhy, model, reason, profile, leftRaised: String?
    let mode: String
    let cpu, inlet, watts, requested, confirmed, target: Double?
    let targetUnmet: Bool
    let fans: [Fan]
    let readings: [Reading]
    let runtime: [Running]
    let profiles: [Profile]
    let badSupplies: [String]
    let openChecks: [String]
    let cpuEmergency, inletAlert: Double

    init(_ o: JSON) throws {
        guard let config = o.obj("config") else { throw Unreadable() }
        phase = o.str("phase"); phaseWhy = o.str("phase_why"); model = o.str("model"); reason = o.str("reason"); profile = o.str("profile")
        leftRaised = o.obj("left_raised")?.str("why")
        mode = o.str("mode") ?? "monitor"
        cpu = o.num("cpu"); inlet = o.num("inlet"); watts = o.num("watts"); requested = o.num("requested"); confirmed = o.num("confirmed")
        target = o.obj("target")?.num("celsius")
        targetUnmet = o.obj("target")?.flag("unmet") ?? false
        fans = o.list("fans").enumerated().map { i, f in
            Fan(id: f.num("n").map(Int.init) ?? i, name: f.str("name") ?? "Fan", pct: f.num("pct"), rpm: f.num("rpm"), minimum: f.num("minimum"), ok: f.flag("ok", true), fresh: f.str("quality") == "ok")
        }
        readings = o.list("readings").map { Reading(id: $0.str("key") ?? UUID().uuidString, name: $0.str("name") ?? "", kind: $0.str("kind") ?? "", value: $0.num("value"), ok: $0.str("quality") == "ok") }
        runtime = (o.obj("runtime") ?? [:]).compactMap { k, v in (v as? JSON).map { Running(id: k, text: $0.str("text") ?? k, left: $0.num("left")) } }.sorted { $0.id < $1.id }
        // a JSON object has no order here: the names' own, with the starting profile first
        profiles = try (config.obj("profiles") ?? [:]).compactMap { k, v in try (v as? JSON).map { try Profile(id: k, $0) } }
            .sorted { ($0.id == "balanced" ? 0 : 1, $0.name) < ($1.id == "balanced" ? 0 : 1, $1.name) }
        badSupplies = o.list("supplies").filter { !$0.flag("ok", true) }.map { "\($0.str("name") ?? "Power supply"): \($0.str("state") ?? "")" }
        openChecks = o.list("checks").filter { !$0.flag("ok") }.map { [$0.str("label"), $0.str("detail")].compactMap { $0 }.joined(separator: ": ") }
        cpuEmergency = config.obj("safety")?.num("cpu_emergency") ?? 85
        inletAlert = config.obj("safety")?.num("inlet_alert") ?? 35
    }

    var status: Status { .of(phase, profile: profiles.first { $0.id == profile }?.name) }
    var targetTop: Double { min(90, cpuEmergency - 3) }

    /// The one thing to say on top, or nil.
    var alert: String? {
        if let phase, ["emergency", "failsafe", "degraded", "security", "reconnecting"].contains(phase) { return phaseWhy ?? status.text }
        if targetUnmet { return "The target of \(deg(target))C cannot be reached: the fans are at their most and it is still warmer." }
        if let inlet, inlet >= inletAlert { return "The air going in is \(deg(inlet))C. Fans cannot cool the room." }
        if let leftRaised { return "Raised minimums were left in place: \(leftRaised)" }
        return badSupplies.isEmpty ? nil : badSupplies.joined(separator: "; ")
    }

    /// What a curve follows, now.
    func now(_ source: String) -> Reading? {
        let kind = ["cpu": "cpu_package", "storage": "storage", "inlet": "inlet"][source]
        return readings.filter { $0.ok && $0.value != nil && (kind != nil ? $0.kind == kind : $0.id == source) }.max { $0.value! < $1.value! }
    }

    /// Every profile, with the edited one in the place of the one it came from.
    func with(_ edited: Profile) -> JSON { Dictionary(uniqueKeysWithValues: profiles.map { ($0.id, ($0.id == edited.id ? edited : $0).json) }) }
}

struct Preview {
    let text: String
    let floor: Double?
    let warnings: [String]
    init(_ o: JSON) { text = o.str("text") ?? ""; floor = o.num("floor"); warnings = o["warnings"] as? [String] ?? [] }
}

/// What can be asked for, for a while. No minutes: until cancelled.
enum Ask: Equatable {
    case minimum(Int), hold(Int), more(Int), profile(String), full

    func json(minutes: Int?) -> JSON {
        var o: JSON = switch self {
        case .minimum(let p): ["key": "absolute", "pct": p, "scope": "all"]
        case .hold(let c): ["key": "target", "celsius": c, "scope": "all"]
        case .more(let p): ["key": "boost", "points": p, "scope": "all"]
        case .profile(let id): ["key": "override", "profile": id]
        case .full: ["key": "full"]
        }
        o["minutes"] = minutes.map { $0 as Any } ?? NSNull()
        return o
    }
}

func deg(_ v: Double?) -> String { v.map { "\(Int($0.rounded()))°" } ?? "—" }
func pct(_ v: Double?) -> String { v.map { "\(Int($0.rounded()))%" } ?? "—" }

func left(_ seconds: Double) -> String {
    let s = max(0, Int(seconds))
    if s >= 86400 { return "\(s / 86400) d \(s % 86400 / 3600) h" }
    if s >= 3600 { return "\(s / 3600) h \(s % 3600 / 60) min" }
    return s >= 60 ? "\(s / 60) min" : "\(s) s"
}

/// Whether version a is newer than b; anything that is no version never is.
func newer(_ a: String, _ b: String) -> Bool {
    func parts(_ v: String) -> [Int]? {
        let p = v.drop { $0 == "v" }.split(separator: "-")[...].first?.split(separator: ".").map { Int($0) } ?? []
        return p.isEmpty || p.contains(nil) ? nil : p.compactMap { $0 }
    }
    guard let x = parts(a), let y = parts(b) else { return false }
    for i in 0..<max(x.count, y.count) {
        let d = (i < x.count ? x[i] : 0) - (i < y.count ? y[i] : 0)
        if d != 0 { return d > 0 }
    }
    return false
}

/// "192.168.1.20:8444" and "https://fans.lan/#/x" both become a base address; nil when it is none.
func baseURL(_ typed: String) -> URL? {
    let t = typed.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !t.isEmpty, !t.contains(" "), let u = URLComponents(string: t.contains("://") ? t : "https://" + t), let scheme = u.scheme?.lowercased(),
          ["http", "https"].contains(scheme), let host = u.host, !host.isEmpty, u.user == nil else { return nil }
    var c = URLComponents()
    c.scheme = scheme; c.host = host; c.port = u.port
    return c.url
}

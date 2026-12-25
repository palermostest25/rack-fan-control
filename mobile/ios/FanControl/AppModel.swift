import Foundation
import Observation

struct Question {
    let base: URL
    let fingerprint: String
    let authority: Data
    let password: String
}

@MainActor @Observable
final class AppModel {
    var address = Store.base ?? ""
    private(set) var signedIn = false
    var question: Question?
    private(set) var busy = false
    private(set) var signInError: String?

    private(set) var overview: Overview?
    private(set) var error: String?
    private(set) var openId: String?
    private(set) var floor: Floor?
    private(set) var floorAt = Date.now
    private(set) var history: [Point] = []
    private(set) var hours = 6
    private(set) var preview: Preview?
    private(set) var draft: Profile?
    private(set) var draftSays: String?
    var message: String?
    private(set) var update: String?

    static let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0.0.0"

    @ObservationIgnored private var client: Client?
    @ObservationIgnored private var accepted: (URL, Data)?  // trusted, but not signed in yet
    @ObservationIgnored private var previewing: Task<Void, Never>?
    @ObservationIgnored private var checking: Task<Void, Never>?

    init() {
        if let b = Store.base.flatMap(baseURL), let s = Store.session {
            client = Client(base: b, authority: Store.authority, cookie: s)
            signedIn = true
        }
    }

    // MARK: signing in

    func connect(password: String) {
        guard let base = baseURL(address) else { signInError = "Write the address of your Fan Control, like 192.168.1.20:8444"; return }
        attempt(base, accepted?.0 == base ? accepted?.1 : Store.base == base.absoluteString ? Store.authority : nil, password)
    }

    func accept(_ q: Question) {
        question = nil
        accepted = (q.base, q.authority)
        attempt(q.base, q.authority, q.password)
    }

    private func attempt(_ base: URL, _ authority: Data?, _ password: String) {
        guard !busy else { return }
        busy = true
        signInError = nil
        Task {
            defer { busy = false }
            do {
                let c = Client(base: base, authority: authority, cookie: nil)
                try await c.check()
                let session = try await c.signIn(password) ?? ""  // "" for a page without a password
                Store.base = base.absoluteString
                Store.authority = authority
                Store.session = session
                address = base.absoluteString
                client = Client(base: base, authority: authority, cookie: session)
                overview = nil; error = nil; signedIn = true
            } catch let e as Untrusted {
                question = Question(base: base, fingerprint: e.fingerprint, authority: e.authority, password: password)
            } catch { signInError = explain(error) }
        }
    }

    func signOut() {
        let old = client
        Task { await old?.signOut() }
        Store.forget()
        accepted = nil
        leave()
        signedIn = false; overview = nil; error = nil; signInError = nil
    }

    private func failed(_ e: Error) -> String {
        if (e as? APIError)?.status == 401 {  // the session ended, or the password was changed
            Store.session = nil
            signedIn = false
            signInError = "Sign in again: the session has ended."
        }
        return explain(e)
    }

    // MARK: reading

    /// Runs while the app is on screen.
    func poll() async {
        while !Task.isCancelled {
            await refresh()
            try? await Task.sleep(for: .seconds(openId == nil ? 10 : 5))
        }
    }

    func refresh() async {
        guard signedIn, let c = client else { return }
        let id = openId
        do {
            overview = try await c.overview()
            error = nil
            if let id, server(id)?.floors == true { take(id, try await c.floor(id)) }
        } catch is CancellationError {} catch let e as URLError where e.code == .cancelled {} catch { if c === client { self.error = failed(error) } }
    }

    func server(_ id: String?) -> Server? { overview?.servers.first { $0.id == id } }

    private func take(_ id: String, _ f: Floor) {
        guard openId == id else { return }
        floor = f
        floorAt = .now
    }

    func open(_ id: String) {
        guard openId != id else { return }
        leave()
        openId = id
        Task { await refresh() }
        show(hours: hours)
    }

    func leave() { openId = nil; floor = nil; history = []; preview = nil; draft = nil }

    func show(hours h: Int) {
        guard let id = openId, let c = client else { return }
        hours = h
        Task { if let p = try? await c.history(id, hours: h), openId == id, hours == h { history = p } }
    }

    // MARK: asking

    func preview(_ ask: JSON) {
        guard let id = openId, let c = client else { return }
        previewing?.cancel()
        previewing = Task {
            try? await Task.sleep(for: .milliseconds(250))
            guard !Task.isCancelled else { return }
            let p = try? await c.preview(id, ask)
            if !Task.isCancelled { preview = p }
        }
    }

    /// The profile being edited, and what it would ask for now.
    func edit(_ p: Profile?) {
        draft = p
        checking?.cancel()
        guard let p, let id = openId, let f = floor, let c = client else { draftSays = nil; return }
        checking = Task {
            try? await Task.sleep(for: .milliseconds(300))
            guard !Task.isCancelled else { return }
            let says: String
            do { says = "\(p.name): now at least \(pct(try await c.preview(id, ["config": ["profiles": f.with(p)], "key": "override", "profile": p.id, "minutes": NSNull()]).floor))" } catch { says = explain(error) }
            if !Task.isCancelled { draftSays = says }
        }
    }

    func save() {
        guard let draft, let floor else { return }
        change("config", ["profiles": floor.with(draft)]) { _ in self.edit(nil); return "Saved" }
    }

    func ask(_ ask: JSON) { change("ask", ask) { $0.mode == "control" ? "Applied" : "Saved. Nothing is sent to the fans in this mode" } }
    func cancel(_ key: String) { change("cancel", ["keys": [key]]) { _ in "Back to the profile" } }
    func extend(_ key: String) { change("extend", ["key": key, "minutes": 30]) { _ in "Extended by 30 minutes" } }
    func set(mode: String) {
        change("mode", ["mode": mode]) { f in
            if mode == "monitor", let why = f.leftRaised { return "Raised minimums were left in place: \(why)" }
            return ["control": "Control is on", "dry_run": "Dry run"][mode] ?? "Monitoring only"
        }
    }

    private func change(_ what: String, _ body: JSON, done: @escaping (Floor) -> String) {
        guard let id = openId, let c = client, !busy else { return }
        busy = true
        Task {
            defer { busy = false }
            do {
                let f = try await c.change(id, what, body)
                take(id, f)
                message = done(f)
            } catch { message = failed(error) }
        }
    }

    // MARK: a newer app

    func lookForUpdate() async {
        if Store.checkedAt.timeIntervalSinceNow < -86400, let v = await latestRelease() { Store.latest = v; Store.checkedAt = .now }
        update = Store.latest.flatMap { AppModel.version != "0.0.0" && newer($0, AppModel.version) ? $0 : nil }
    }
}

import CryptoKit
import Foundation
import Security

struct APIError: LocalizedError {
    let message: String
    var status = 0
    var errorDescription: String? { message }
}

/// The page answered with a certificate nobody vouches for; the fingerprint is what its owner can compare.
struct Untrusted: Error {
    let fingerprint: String
    let authority: Data
}

/// Checks the server's certificate: against the owner's accepted authority when there is one, else the phone's own list.
private final class Gate: NSObject, URLSessionDelegate, URLSessionTaskDelegate, @unchecked Sendable {
    let authority: SecCertificate?
    let recording: Bool
    private(set) var seen: SecCertificate?

    init(authority: SecCertificate?, recording: Bool = false) { self.authority = authority; self.recording = recording }

    func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge) async -> (URLSession.AuthChallengeDisposition, URLCredential?) {
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust, let trust = challenge.protectionSpace.serverTrust else { return (.performDefaultHandling, nil) }
        if recording {  // only for fetching the certificate to ask about: nothing of the owner's is sent over it
            seen = (SecTrustCopyCertificateChain(trust) as? [SecCertificate])?.first
            return (.useCredential, URLCredential(trust: trust))
        }
        guard let authority else { return (.performDefaultHandling, nil) }
        SecTrustSetAnchorCertificates(trust, [authority] as CFArray)
        SecTrustSetAnchorCertificatesOnly(trust, true)
        return SecTrustEvaluateWithError(trust, nil) ? (.useCredential, URLCredential(trust: trust)) : (.cancelAuthenticationChallenge, nil)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest) async -> URLRequest? { nil }
}

final class Client: Sendable {
    let base: URL
    private let cookie: String?
    private let pinned: Bool
    private let session: URLSession

    init(base: URL, authority: Data?, cookie: String?) {
        self.base = base
        self.cookie = cookie
        let certificate = authority.flatMap { SecCertificateCreateWithData(nil, $0 as CFData) }
        pinned = certificate != nil
        session = Client.session(Gate(authority: certificate))
    }

    deinit { session.finishTasksAndInvalidate() }

    private static func session(_ gate: Gate) -> URLSession {
        let c = URLSessionConfiguration.ephemeral
        c.httpShouldSetCookies = false
        c.httpCookieAcceptPolicy = .never
        c.requestCachePolicy = .reloadIgnoringLocalCacheData
        c.timeoutIntervalForRequest = 20
        return URLSession(configuration: c, delegate: gate, delegateQueue: nil)
    }

    private func call(_ path: String, _ query: [String: String] = [:], body: JSON? = nil) async throws -> (JSON, String?) {
        var u = URLComponents(url: base, resolvingAgainstBaseURL: false)!
        u.path = path
        if !query.isEmpty { u.queryItems = query.map { URLQueryItem(name: $0.key, value: $0.value) } }
        var r = URLRequest(url: u.url!)
        r.setValue("application/json", forHTTPHeaderField: "Accept")
        if let cookie { r.setValue("session=\(cookie)", forHTTPHeaderField: "Cookie") }
        if let body {
            r.httpMethod = "POST"
            r.setValue("application/json", forHTTPHeaderField: "Content-Type")
            r.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let data: Data, answer: URLResponse
        do { (data, answer) = try await session.data(for: r) } catch let e as URLError where pinned && e.code == .cancelled && !Task.isCancelled {
            throw APIError(message: "The certificate is not the one you accepted. Nothing was sent. If you replaced it yourself, sign out and connect again.")
        }
        let http = answer as! HTTPURLResponse
        let json = (try? JSONSerialization.jsonObject(with: data)) as? JSON
        guard (200..<300).contains(http.statusCode) else { throw APIError(message: json?.str("error") ?? "The server answered HTTP \(http.statusCode)", status: http.statusCode) }
        guard let json else { throw APIError(message: "This is not a Fan Control page") }
        let set = http.value(forHTTPHeaderField: "Set-Cookie").flatMap { $0.firstMatch(of: /(?:^|, )session=([^;]+)/).map { String($0.1) } }
        return (json, set)
    }

    /// Returns when this address is a Fan Control that is trusted; throws Untrusted with what to ask the owner.
    func check() async throws {
        do {
            var alive: JSON
            do { alive = try await call("/livez").0 } catch let e as APIError where e.status == 503 { alive = ["stalled": e.message] }
            guard alive["stalled"] != nil else { throw APIError(message: "There is something at this address, but it is not Fan Control") }
        } catch let e as URLError where [.serverCertificateUntrusted, .serverCertificateHasBadDate, .serverCertificateHasUnknownRoot, .serverCertificateNotYetValid, .secureConnectionFailed].contains(e.code) {
            throw try await look()
        }
    }

    /// Fetches the certificate and the authority that signed it. Sends nothing, and what it returns is only a question for the owner.
    private func look() async throws -> Untrusted {
        let gate = Gate(authority: nil, recording: true), s = Client.session(gate)
        defer { s.finishTasksAndInvalidate() }
        let data: Data, answer: URLResponse
        do { (data, answer) = try await s.data(from: base.appending(path: "ca.crt")) } catch {
            throw APIError(message: "No secure connection: \(error.localizedDescription) If this page has no https, write http:// in front.")
        }
        guard (answer as? HTTPURLResponse)?.statusCode == 200, let leaf = gate.seen, let der = pemBody(data), let authority = SecCertificateCreateWithData(nil, der as CFData) else {
            throw APIError(message: "The certificate of this page is not trusted by the phone, and it is not one that Fan Control made.")
        }
        var trust: SecTrust?, why: CFError?  // the certificate just seen has to be this authority's
        guard SecTrustCreateWithCertificates(leaf, SecPolicyCreateSSL(true, base.host() as CFString?), &trust) == errSecSuccess, let trust else { throw APIError(message: "The certificate of this page could not be read.") }
        SecTrustSetAnchorCertificates(trust, [authority] as CFArray)
        SecTrustSetAnchorCertificatesOnly(trust, true)
        guard SecTrustEvaluateWithError(trust, &why) else {
            throw APIError(message: "The certificate of this page does not fit: \(why.map { CFErrorCopyDescription($0) as String } ?? "unknown reason"). Is this address in TLS_NAMES on the server?")
        }
        return Untrusted(fingerprint: fingerprint(SecCertificateCopyData(leaf) as Data), authority: der)
    }

    /// The session, or nil when the server asks for no password.
    func signIn(_ password: String) async throws -> String? { try await call("/api/login", body: ["password": password, "remember": true]).1 }
    func signOut() async { _ = try? await call("/api/logout", body: [:]) }
    func overview() async throws -> Overview { try Overview(try await call("/api/overview").0) }
    func floor(_ id: String) async throws -> Floor { try Floor(try await call("/api/floor", ["server": id]).0) }
    func history(_ id: String, hours: Int) async throws -> [Point] { Point.parse(try await call("/api/history", ["server": id, "seconds": "\(hours * 3600)"]).0) }
    func preview(_ id: String, _ ask: JSON) async throws -> Preview { Preview(try await call("/api/floor/preview", ["server": id], body: ask).0) }

    /// A change, with an id of its own so that a repeated tap is done once. The answer is the server as it is afterwards.
    func change(_ id: String, _ what: String, _ body: JSON) async throws -> Floor {
        try Floor(try await call("/api/floor/" + what, ["server": id], body: body.merging(["id": UUID().uuidString]) { $1 }).0)
    }
}

func fingerprint(_ der: Data) -> String { SHA256.hash(data: der).map { String(format: "%02X", $0) }.joined(separator: ":") }

func pemBody(_ pem: Data) -> Data? {
    guard let text = String(data: pem, encoding: .ascii), let a = text.range(of: "-----BEGIN CERTIFICATE-----"), let b = text.range(of: "-----END CERTIFICATE-----"),
          a.upperBound < b.lowerBound else { return nil }
    return Data(base64Encoded: String(text[a.upperBound..<b.lowerBound]), options: .ignoreUnknownCharacters)
}

/// What went wrong, in words for a person.
func explain(_ e: Error) -> String {
    guard let u = e as? URLError else { return e.localizedDescription }
    switch u.code {
    case .cannotFindHost, .dnsLookupFailed: return "There is no such address on this network."
    case .timedOut, .cannotConnectToHost, .networkConnectionLost, .notConnectedToInternet:
        return "It does not answer. Is the phone on your home network or VPN, and may the app use the local network (Settings, Fan Control)?"
    default: return u.localizedDescription
    }
}

/// The newest released version of the app, or nil when GitHub cannot be asked.
func latestRelease() async -> String? {
    var r = URLRequest(url: URL(string: "https://api.github.com/repos/palermostest25/rack-fan-control/releases/latest")!, timeoutInterval: 8)
    r.setValue("fan-control-app", forHTTPHeaderField: "User-Agent")
    guard let (data, _) = try? await URLSession.shared.data(for: r), let o = (try? JSONSerialization.jsonObject(with: data)) as? JSON else { return nil }
    return o.str("tag_name")
}

/// The address and the accepted authority in the settings, the session in the keychain. The password is never kept.
enum Store {
    private static let d = UserDefaults.standard
    static var base: String? { get { d.string(forKey: "base") } set { d.set(newValue, forKey: "base") } }
    static var authority: Data? { get { d.data(forKey: "authority") } set { d.set(newValue, forKey: "authority") } }
    static var latest: String? { get { d.string(forKey: "latest") } set { d.set(newValue, forKey: "latest") } }
    static var checkedAt: Date { get { d.object(forKey: "checked") as? Date ?? .distantPast } set { d.set(newValue, forKey: "checked") } }

    private static let item: [CFString: Any] = [kSecClass: kSecClassGenericPassword, kSecAttrService: "fan-control", kSecAttrAccount: "session"]
    static var session: String? {
        get {
            var out: CFTypeRef?
            guard SecItemCopyMatching(item.merging([kSecReturnData: true]) { $1 } as CFDictionary, &out) == errSecSuccess, let data = out as? Data else { return nil }
            return String(data: data, encoding: .utf8)
        }
        set {
            SecItemDelete(item as CFDictionary)
            guard let newValue else { return }
            SecItemAdd(item.merging([kSecValueData: Data(newValue.utf8), kSecAttrAccessible: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]) { $1 } as CFDictionary, nil)
        }
    }

    static func forget() { base = nil; authority = nil; session = nil }
}

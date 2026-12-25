import SwiftUI

struct SignInScreen: View {
    @Bindable var m: AppModel
    @State private var password = ""
    @State private var plain = false
    @FocusState private var writing: Bool

    private func go() {
        writing = false
        if baseURL(m.address)?.scheme == "http" { plain = true } else { m.connect(password: password) }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text("Fan Control").font(.largeTitle.bold()).accessibilityAddTraits(.isHeader)
                Text("The address and password of your Fan Control page. The central page shows every machine.").foregroundStyle(Color.ink2)
                Group {
                    TextField("Address, like 192.168.1.20:8444", text: $m.address).keyboardType(.URL).textContentType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled()
                        .submitLabel(.next).accessibilityIdentifier("address")
                    SecureField("Password", text: $password).textContentType(.password).submitLabel(.go).onSubmit(go).accessibilityIdentifier("password")
                }
                .focused($writing)
                .padding(14).background(Color.card, in: .rect(cornerRadius: 12)).overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Color.rule))
                if let e = m.signInError { Notice(text: e) }
                Button(m.busy ? "Connecting…" : "Sign in", action: go).buttonStyle(Main()).disabled(m.busy || m.address.isEmpty)
            }
            .frame(maxWidth: 440).padding(24).padding(.top, 60).frame(maxWidth: .infinity)
        }
        .background(Color.page)
        .alert("Is this your Fan Control?", isPresented: Binding(get: { m.question != nil }, set: { if !$0 { m.question = nil } }), presenting: m.question) { q in
            Button("Trust and sign in") { m.accept(q) }
            Button("Cancel", role: .cancel) {}
        } message: { q in
            Text("\(q.base.absoluteString) made its own certificate, as Fan Control does. Your password has not been sent yet. The same fingerprint is on its web page, under Systems:\n\n\(q.fingerprint)\n\nTrust it once, and from then on the app only talks to this installation.")
        }
        .alert("Not encrypted", isPresented: $plain) {
            Button("Continue") { m.connect(password: password) }
            Button("Cancel", role: .cancel) {}
        } message: { Text("Over http, anyone on the network can read the password. Use it at home only, or set TLS=auto on the server.") }
    }
}

import SwiftUI

struct OverviewScreen: View {
    let m: AppModel
    @State private var path: [String] = []
    @State private var account = false

    var body: some View {
        NavigationStack(path: $path) {
            ScrollView {
                VStack(spacing: 14) {
                    if let e = m.error { Notice(text: m.overview == nil ? e : "\(e) These are the last readings.") }
                    if let v = m.update {
                        HStack {
                            Text("App version \(v.drop { $0 == "v" }) is out").foregroundStyle(Color.ink2)
                            Spacer()
                            Link("Get it", destination: URL(string: "https://github.com/palermostest25/rack-fan-control/releases/latest")!)
                        }
                    }
                    if m.overview == nil, m.error == nil { ProgressView().padding(60) }
                    if m.overview?.servers.isEmpty == true { Text("No servers yet. Add them on the web page, under Systems.").padding(.vertical, 40) }
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 320), spacing: 14)], spacing: 14) {
                        ForEach(m.overview?.servers ?? []) { s in
                            NavigationLink(value: s.id) { ServerCard(s: s) }.buttonStyle(.plain).accessibilityIdentifier("server-\(s.name)")
                        }
                    }
                }
                .padding(.horizontal, 16).padding(.bottom, 30)
            }
            .refreshable { await m.refresh() }
            .background(Color.page)
            .navigationTitle("Fan Control")
            .navigationDestination(for: String.self) { ServerScreen(m: m, id: $0) }
            .toolbar { Button("Account") { account = true } }
            .sheet(isPresented: $account) { Account(m: m) }
        }
        .onChange(of: path) { if path.isEmpty { m.leave() } }
    }
}

private struct ServerCard: View {
    let s: Server
    var body: some View {
        Card {
            HStack(alignment: .top) {
                VStack(alignment: .leading) {
                    Text(s.name).font(.headline)
                    if let model = s.model { Text(model).font(.footnote).foregroundStyle(Color.ink3).lineLimit(1) }
                }
                Spacer()
                Pill(status: s.status)
            }
            HStack(spacing: 12) {
                Readout(label: "Hottest CPU", value: deg(s.cpu))
                Readout(label: "Fans", value: pct(s.fanPct))
                if s.floors { Readout(label: s.effective == "floor" ? "At least" : "Would ask", value: pct(s.confirmed ?? s.requested)) } else { Readout(label: "Inlet", value: deg(s.inlet)) }
            }
            Spark(points: s.spark)
            if let why = s.error ?? s.reason { Text(why.prefix(1).uppercased() + why.dropFirst()).font(.footnote).foregroundStyle(s.error == nil ? Color.ink2 : .bad).lineLimit(2) }
        }
        .contentShape(.rect)
    }
}

private struct Account: View {
    let m: AppModel
    @Environment(\.dismiss) private var dismiss
    var body: some View {
        NavigationStack {
            List {
                LabeledContent("Address", value: m.address)
                LabeledContent("Access", value: m.overview?.admin == true ? "Admin" : "Looking only")
                LabeledContent("App", value: AppModel.version)
                LabeledContent("Server", value: m.overview?.version ?? "—")
                if let u = URL(string: m.address) { Link("Open the web page", destination: u) }
                Button("Sign out", role: .destructive) { dismiss(); m.signOut() }
            }
            .navigationTitle("Account").navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("Done") { dismiss() } }
        }
        .presentationDetents([.medium, .large])
    }
}

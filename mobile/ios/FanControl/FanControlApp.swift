import SwiftUI

@main
struct FanControlApp: App {
    @State private var model = AppModel()
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            Group { if model.signedIn { OverviewScreen(m: model) } else { SignInScreen(m: model) } }
                .task { await model.lookForUpdate() }
                .task(id: [phase == .active, model.signedIn]) { if phase == .active, model.signedIn { await model.poll() } }
        }
    }
}

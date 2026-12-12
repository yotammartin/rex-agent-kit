// Rex Markdown: the default app for Markdown files while the kit's markdown-viewer feature is installed. A file opened
// while Rex is the frontmost app (a ⌘-click on a path in a Rex terminal) is shown in a pane beside the focused one; any
// other open goes to the app that was the default before the install. The installer bakes that app, the opener script
// and Rex's CLI into Info.plist.
//
// With --default-handler or --set-default <bundle id> it only reads or changes the default Markdown app and exits: the
// installer uses the built binary for that, so no second tool is compiled.
import AppKit
import UniformTypeIdentifiers

let rexBundleID = "com.superlogical.rex"
// Info.plist imports this type, but the helper runs outside the bundle and a Mac may not know it yet.
let markdownType = UTType("net.daringfireball.markdown")
    ?? UTType(importedAs: "net.daringfireball.markdown", conformingTo: .plainText)

func plistString(_ key: String) -> String? {
    Bundle.main.object(forInfoDictionaryKey: key) as? String
}

/// Exit 3 means no installed app has that bundle id, so there is nothing to restore.
func runCommandLine(_ arguments: [String]) -> Never {
    let workspace = NSWorkspace.shared
    switch arguments.first {
    case "--default-handler":
        let url = workspace.urlForApplication(toOpen: markdownType)
        print(url.flatMap { Bundle(url: $0)?.bundleIdentifier } ?? "")
        exit(0)
    case "--set-default" where arguments.count == 2:
        guard let url = workspace.urlForApplication(withBundleIdentifier: arguments[1]) else { exit(3) }
        workspace.setDefaultApplication(at: url, toOpen: markdownType) { error in
            if let error { FileHandle.standardError.write("\(error.localizedDescription)\n".data(using: .utf8)!); exit(1) }
            exit(0)
        }
        RunLoop.main.run()
        exit(1)
    default:
        FileHandle.standardError.write("usage: rex-markdown [--default-handler | --set-default <bundle id>]\n".data(using: .utf8)!)
        exit(2)
    }
}

final class Delegate: NSObject, NSApplicationDelegate {
    func application(_ application: NSApplication, open urls: [URL]) {
        if NSWorkspace.shared.frontmostApplication?.bundleIdentifier == rexBundleID, plistString("RexAgentKitOpener") != nil {
            openInRex(urls)
        } else {
            openInFallback(urls)
        }
    }

    func openInRex(_ urls: [URL]) {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: plistString("RexAgentKitOpener")!)
        process.arguments = urls.map(\.path)
        if let rexCLI = plistString("RexAgentKitRexCLI") {
            process.environment = ProcessInfo.processInfo.environment.merging(["REX_CLI": rexCLI]) { _, new in new }
        }
        process.terminationHandler = { finished in
            DispatchQueue.main.async {
                if finished.terminationStatus != 0 { self.openInFallback(urls) } else { NSApp.terminate(nil) }
            }
        }
        do { try process.run() } catch { openInFallback(urls) }
    }

    /// The app that was the default at install first, then every other app that opens Markdown.
    func fallbackApps() -> [URL] {
        let workspace = NSWorkspace.shared
        var apps = plistString("RexAgentKitFallbackBundleID")
            .flatMap { workspace.urlForApplication(withBundleIdentifier: $0) }.map { [$0] } ?? []
        for url in workspace.urlsForApplications(toOpen: markdownType)
        where Bundle(url: url)?.bundleIdentifier != Bundle.main.bundleIdentifier && !apps.contains(url) {
            apps.append(url)
        }
        return apps
    }

    func openInFallback(_ urls: [URL]) {
        open(urls, using: fallbackApps()[...])
    }

    func open(_ urls: [URL], using apps: ArraySlice<URL>) {
        guard let app = apps.first else { return report(urls) }
        NSWorkspace.shared.open(urls, withApplicationAt: app, configuration: NSWorkspace.OpenConfiguration()) { _, error in
            DispatchQueue.main.async {
                if error == nil { NSApp.terminate(nil) } else { self.open(urls, using: apps.dropFirst()) }
            }
        }
    }

    func report(_ urls: [URL]) {
        NSApp.setActivationPolicy(.accessory)
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = "Rex Markdown could not open the file"
        alert.informativeText = "No app that opens Markdown accepted:\n" + urls.map(\.path).joined(separator: "\n")
        alert.runModal()
        NSApp.terminate(nil)
    }
}

if CommandLine.arguments.count > 1, CommandLine.arguments[1].hasPrefix("--") {
    runCommandLine(Array(CommandLine.arguments.dropFirst()))
}
let app = NSApplication.shared
let delegate = Delegate()
app.delegate = delegate
app.setActivationPolicy(.prohibited)
DispatchQueue.main.asyncAfter(deadline: .now() + 30) { NSApp.terminate(nil) }
app.run()

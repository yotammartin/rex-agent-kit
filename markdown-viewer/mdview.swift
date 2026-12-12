// rex-mdview FILE: show a Markdown file in the Rex pane this program runs in, rendered by QLMarkdown.
//
// A Rex pane can only hold terminal output, so the page is a WKWebView in a borderless, non-activating panel laid
// exactly over the pane. The program prints a marker line into its own pane, finds that pane's text area through the
// accessibility API (only panes on screen are in the tree), and keeps the panel on the pane's frame, directly above
// the Rex window. The panel hides whenever the pane isn't on screen: another tab or session, a zoomed sibling, another
// Space, Rex hidden or minimised. Closing the pane ends the program and the panel with it.
//
// Keys while the pane has focus: j/k or arrows scroll, space/b page, g/G top/bottom, r reload, q quit, Esc asks
// whether to close (Enter or y closes, Esc or n keeps it). The wheel, text selection and Esc work in the page itself. The page re-renders when the file changes.
import AppKit
import ApplicationServices
import WebKit

let qlmarkdownCLI = ["/Applications", NSString(string: "~/Applications").expandingTildeInPath]
    .map { $0 + "/QLMarkdown.app/Contents/Resources/qlmarkdown_cli" }
    .first { FileManager.default.isExecutableFile(atPath: $0) } ?? ""
let rexBundleID = "com.superlogical.rex"

/// With REX_MDVIEW_LOG set to a file path, tracking decisions are appended there.
let logPath = ProcessInfo.processInfo.environment["REX_MDVIEW_LOG"]

func log(_ message: String) {
    guard let logPath, let handle = FileHandle(forWritingAtPath: logPath) ?? {
        FileManager.default.createFile(atPath: logPath, contents: nil)
        return FileHandle(forWritingAtPath: logPath)
    }() else { return }
    handle.seekToEndOfFile()
    handle.write("\(Date()) \(message)\n".data(using: .utf8)!)
    try? handle.close()
}

func fail(_ message: String) -> Never {
    FileHandle.standardError.write("rex-mdview: \(message)\r\n".data(using: .utf8)!)
    exit(1)
}

// MARK: Accessibility

func attribute(_ element: AXUIElement, _ name: String) -> AnyObject? {
    var value: AnyObject?
    return AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success ? value : nil
}

func frame(of element: AXUIElement) -> CGRect? {
    var values: CFArray?
    let names = [kAXPositionAttribute, kAXSizeAttribute] as CFArray
    guard AXUIElementCopyMultipleAttributeValues(element, names, .stopOnError, &values) == .success,
          let pair = values as? [AXValue], pair.count == 2 else { return nil }
    var origin = CGPoint.zero, extent = CGSize.zero
    guard AXValueGetValue(pair[0], .cgPoint, &origin), AXValueGetValue(pair[1], .cgSize, &extent) else { return nil }
    return CGRect(origin: origin, size: extent)
}

/// The terminal text area whose text contains `marker`, searched in every Rex window.
func findTextArea(in app: AXUIElement, marker: String) -> AXUIElement? {
    func walk(_ element: AXUIElement, _ depth: Int) -> AXUIElement? {
        if depth > 14 { return nil }
        if (attribute(element, kAXRoleAttribute) as? String) == kAXTextAreaRole {
            return ((attribute(element, kAXValueAttribute) as? String) ?? "").contains(marker) ? element : nil
        }
        for child in (attribute(element, kAXChildrenAttribute) as? [AXUIElement]) ?? [] {
            if let found = walk(child, depth + 1) { return found }
        }
        return nil
    }
    for window in (attribute(app, kAXWindowsAttribute) as? [AXUIElement]) ?? [] {
        if (attribute(window, kAXMinimizedAttribute) as? Bool) == true { continue }
        if let found = walk(window, 0) { return found }
    }
    return nil
}

// MARK: Rendering

/// The close confirmation shown over the page. It runs in its own content world, so the page's scripts and content
/// security policy don't touch it, and reports back through the "rexmdview" message handler.
let confirmScript = """
(() => {
  const post = message => window.webkit.messageHandlers.rexmdview.postMessage(message);
  let modal = null;
  const style = document.createElement("style");
  style.textContent = `
    #rex-mdview-confirm { position: fixed; inset: 0; z-index: 2147483647; display: flex; align-items: center;
      justify-content: center; background: rgba(0,0,0,.28); font: 13px -apple-system, system-ui, sans-serif; }
    #rex-mdview-confirm .card { background: #fff; color: #1f2328; border-radius: 12px; padding: 20px 22px 16px;
      min-width: 240px; box-shadow: 0 12px 40px rgba(0,0,0,.25); text-align: center; }
    #rex-mdview-confirm .title { font-weight: 600; font-size: 14px; margin-bottom: 4px; }
    #rex-mdview-confirm .file { color: #59636e; margin-bottom: 16px; word-break: break-all; }
    #rex-mdview-confirm .buttons { display: flex; gap: 8px; justify-content: center; }
    #rex-mdview-confirm button { font: inherit; padding: 5px 14px; border-radius: 6px; border: 1px solid #d1d9e0;
      background: #f6f8fa; color: inherit; cursor: pointer; }
    #rex-mdview-confirm button.close { background: #0969da; border-color: #0969da; color: #fff; }
    @media (prefers-color-scheme: dark) {
      #rex-mdview-confirm .card { background: #262a30; color: #e6edf3; }
      #rex-mdview-confirm .file { color: #9198a1; }
      #rex-mdview-confirm button { background: #31363d; border-color: #3d444d; }
    }`;
  document.documentElement.appendChild(style);
  window.rexAskClose = (name) => {
    if (modal) return;
    modal = document.createElement("div");
    modal.id = "rex-mdview-confirm";
    modal.innerHTML = '<div class="card"><div class="title">Close this preview?</div><div class="file"></div>' +
      '<div class="buttons"><button class="keep">Keep open (Esc)</button><button class="close">Close (↩)</button></div></div>';
    modal.querySelector(".file").textContent = name;
    modal.querySelector(".keep").onclick = () => window.rexCancelClose();
    modal.querySelector(".close").onclick = () => post("close");
    modal.onclick = (event) => { if (event.target === modal) window.rexCancelClose(); };
    document.body.appendChild(modal);
    post("asking");
  };
  window.rexCancelClose = () => {
    if (!modal) return;
    modal.remove();
    modal = null;
    post("cancelled");
  };
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      modal ? window.rexCancelClose() : window.rexAskClose(document.title || "");
    } else if (modal && (event.key === "Enter" || event.key === "y")) {
      event.preventDefault();
      post("close");
    } else if (modal && event.key === "n") {
      window.rexCancelClose();
    }
  }, true);
})();
"""

final class Page: NSObject, WKNavigationDelegate, WKScriptMessageHandler {
    let file: URL
    let html: URL
    let web: WKWebView
    var modified: Date?
    var restoreScroll: Double?
    var confirming = false

    init(file: URL, workdir: URL) {
        self.file = file
        html = workdir.appendingPathComponent("page.html")
        let configuration = WKWebViewConfiguration()
        configuration.userContentController.addUserScript(WKUserScript(
            source: confirmScript, injectionTime: .atDocumentEnd, forMainFrameOnly: true, in: .defaultClient))
        web = WKWebView(frame: .zero, configuration: configuration)
        super.init()
        configuration.userContentController.add(self, contentWorld: .defaultClient, name: "rexmdview")
        web.navigationDelegate = self
        web.setValue(false, forKey: "drawsBackground")
    }

    func render(keepingScroll: Bool) {
        modified = try? file.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate
        let convert = Process()
        convert.executableURL = URL(fileURLWithPath: qlmarkdownCLI)
        convert.arguments = ["-o", html.path, file.path]
        convert.standardOutput = FileHandle.nullDevice
        convert.standardError = FileHandle.nullDevice
        do { try convert.run() } catch { fail("can't run qlmarkdown_cli: \(error.localizedDescription)") }
        convert.waitUntilExit()
        guard convert.terminationStatus == 0, var page = try? String(contentsOf: html, encoding: .utf8) else {
            fail("qlmarkdown_cli couldn't convert \(file.path)")
        }
        // Relative links and images resolve against the Markdown file's folder, not the temporary HTML file's.
        let base = "<base href=\"\(file.deletingLastPathComponent().absoluteString)\">"
        if let head = page.range(of: "<head>", options: .caseInsensitive) {
            page.insert(contentsOf: base, at: head.upperBound)
        }
        try? page.write(to: html, atomically: true, encoding: .utf8)
        if keepingScroll {
            web.evaluateJavaScript("window.scrollY") { value, _ in
                self.restoreScroll = value as? Double
                self.web.loadFileURL(self.html, allowingReadAccessTo: URL(fileURLWithPath: "/"))
            }
        } else {
            web.loadFileURL(html, allowingReadAccessTo: URL(fileURLWithPath: "/"))
        }
    }

    func reloadIfChanged() {
        let current = try? file.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate
        if current != nil && current != modified { render(keepingScroll: true) }
    }

    func scroll(_ script: String) { web.evaluateJavaScript(script, completionHandler: nil) }

    func askClose() {
        let name = (try? JSONSerialization.data(withJSONObject: [file.lastPathComponent]))
            .flatMap { String(data: $0, encoding: .utf8) } ?? "[\"\"]"
        web.evaluateJavaScript("window.rexAskClose(\(name)[0])", in: nil, in: .defaultClient, completionHandler: nil)
    }

    func cancelClose() {
        web.evaluateJavaScript("window.rexCancelClose()", in: nil, in: .defaultClient, completionHandler: nil)
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        switch message.body as? String {
        case "asking": confirming = true
        case "cancelled": confirming = false
        case "close": exit(0)
        default: break
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if let y = restoreScroll { scroll("window.scrollTo(0, \(y))") }
        restoreScroll = nil
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard action.navigationType == .linkActivated, let url = action.request.url else {
            decisionHandler(.allow)
            return
        }
        let samePage = url.fragment != nil
            && url.absoluteString.hasPrefix(file.deletingLastPathComponent().absoluteString)
            && url.lastPathComponent == html.lastPathComponent
        if samePage {
            decisionHandler(.allow)
        } else {
            decisionHandler(.cancel)
            NSWorkspace.shared.open(url)
        }
    }
}

// MARK: Overlay

// The panel never takes the keyboard: keys must reach Rex, which applies its own (zoom, splits) and forwards the rest to
// this pane's tty. A click on the panel never reaches Rex either, so it focuses this pane itself.
final class OverlayPanel: NSPanel {
    override var canBecomeKey: Bool { false }

    override func sendEvent(_ event: NSEvent) {
        if event.type == .leftMouseDown {
            if level == .normal { NSApp.preventWindowOrdering() }
            focusOwnPane()
        }
        super.sendEvent(event)
    }
}

func focusOwnPane() {
    log("mouse down: focusing own pane")
    guard let block = ProcessInfo.processInfo.environment["REX_BLOCK"] else { return log("no REX_BLOCK to focus") }
    let process = Process()
    process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
    process.arguments = [ProcessInfo.processInfo.environment["REX_CLI"] ?? "rex", "focus", block]
    process.standardOutput = FileHandle.nullDevice
    process.standardError = FileHandle.nullDevice
    try? process.run()
}

final class Overlay {
    let page: Page
    let marker: String
    let panel: OverlayPanel
    let rex: NSRunningApplication
    let rexElement: AXUIElement
    var observer: AXObserver?
    var mouseMonitor: Any?
    var textArea: AXUIElement?
    var rexWindow: AXUIElement?
    var rexWindowNumber: Int?
    var lastFrame: NSRect?
    var motionTimer: Timer?
    var followUntil: TimeInterval = 0
    var refreshPending = false
    var misses = 0

    init(page: Page, marker: String, rex: NSRunningApplication) {
        self.page = page
        self.marker = marker
        self.rex = rex
        rexElement = AXUIElementCreateApplication(rex.processIdentifier)
        panel = OverlayPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                             backing: .buffered, defer: false)
        panel.hasShadow = false
        panel.animationBehavior = .none
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.collectionBehavior = [.fullScreenAuxiliary, .moveToActiveSpace]
        panel.backgroundColor = .textBackgroundColor
        page.web.autoresizingMask = [.width, .height]
        panel.contentView = page.web
    }

    func start() {
        observeRex()
        let workspace = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.didActivateApplicationNotification, NSWorkspace.didDeactivateApplicationNotification,
                     NSWorkspace.didHideApplicationNotification, NSWorkspace.didUnhideApplicationNotification,
                     NSWorkspace.activeSpaceDidChangeNotification] {
            workspace.addObserver(forName: name, object: nil, queue: .main) { self.workspaceChanged($0) }
        }
        mouseMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .leftMouseDragged, .leftMouseUp]) { event in
            guard self.rex.isActive else { return }
            if event.type == .leftMouseUp { self.requestRefresh() }
            self.followMotion()
        }
        let safety = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { _ in
            self.requestRefresh()
            self.page.reloadIfChanged()
        }
        safety.tolerance = 0.1
        refresh()
    }

    func workspaceChanged(_ note: Notification) {
        if note.name == NSWorkspace.activeSpaceDidChangeNotification {
            if !panel.isOnActiveSpace { hide() }
            return requestRefresh()
        }
        let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
        guard app?.processIdentifier == rex.processIdentifier else {
            if note.name == NSWorkspace.didActivateApplicationNotification { lowerPanel() }
            return
        }
        if note.name == NSWorkspace.didHideApplicationNotification { return hide() }
        if note.name == NSWorkspace.didDeactivateApplicationNotification { lowerPanel() }
        requestRefresh()
    }

    func observeRex() {
        let result = AXObserverCreate(rex.processIdentifier, { _, element, name, context in
            guard let context else { return }
            let overlay = Unmanaged<Overlay>.fromOpaque(context).takeUnretainedValue()
            overlay.changed(element, name as String)
        }, &observer)
        guard let observer else { return log("AX observer unavailable: \(result.rawValue)") }
        CFRunLoopAddSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(observer), .commonModes)
        for name in [kAXWindowMovedNotification, kAXWindowResizedNotification, kAXMovedNotification,
                     kAXResizedNotification, kAXLayoutChangedNotification, kAXSelectedChildrenChangedNotification,
                     kAXFocusedUIElementChangedNotification, kAXFocusedWindowChangedNotification,
                     kAXWindowCreatedNotification, kAXUIElementDestroyedNotification,
                     kAXWindowMiniaturizedNotification, kAXWindowDeminiaturizedNotification] {
            let status = AXObserverAddNotification(observer, rexElement, name as CFString,
                                                   Unmanaged.passUnretained(self).toOpaque())
            if status != .success { log("AX notification \(name) unavailable: \(status.rawValue)") }
        }
    }

    func changed(_ element: AXUIElement, _ name: String) {
        switch name {
        case kAXWindowMiniaturizedNotification, kAXUIElementDestroyedNotification:
            if element == rexWindow { hide() }
            else if element == textArea { textArea = nil }
            else { return }
        case kAXWindowMovedNotification, kAXWindowResizedNotification, kAXMovedNotification, kAXResizedNotification:
            if panel.isVisible { return followMotion() }
        case kAXLayoutChangedNotification:
            if panel.isVisible { return followMotion() }
        case kAXFocusedUIElementChangedNotification, kAXSelectedChildrenChangedNotification:
            textArea = nil
        default: break
        }
        requestRefresh()
    }

    func followMotion() {
        guard panel.isVisible, textArea != nil else { return }
        followUntil = ProcessInfo.processInfo.systemUptime + 0.08
        guard motionTimer == nil else { return }
        let timer = Timer(timeInterval: 1.0 / 60, repeats: true) { timer in
            guard ProcessInfo.processInfo.systemUptime < self.followUntil,
                  let area = self.textArea, let rect = frame(of: area), rect.width > 20, rect.height > 20 else {
                timer.invalidate()
                self.motionTimer = nil
                return self.requestRefresh()
            }
            self.place(rect)
        }
        motionTimer = timer
        RunLoop.main.add(timer, forMode: .common)
    }

    func requestRefresh(after delay: TimeInterval = 0) {
        guard !refreshPending else { return }
        refreshPending = true
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) {
            self.refreshPending = false
            self.refresh()
        }
    }

    func refresh() {
        if rex.isTerminated { exit(0) }
        if rex.isHidden { return hide() }
        if !rex.isActive { lowerPanel() }
        if !(textArea.map(showsMarker) ?? false) {
            textArea = findTextArea(in: rexElement, marker: marker)
            log("search: \(textArea == nil ? "pane not on screen" : "found pane")")
        }
        guard let area = textArea, let rect = frame(of: area), rect.width > 20, rect.height > 20,
              let parent = attribute(area, kAXWindowAttribute) else { return missed() }
        let window = parent as! AXUIElement
        guard let match = onScreenRexWindow(window, pane: rect) else {
            log("no on-screen Rex window for pane \(rect)")
            return missed()
        }
        misses = 0
        rexWindow = window
        let number = match.number
        let level: NSWindow.Level = rex.isActive && match.front ? .floating : .normal
        let changedLevel = panel.level != level
        if changedLevel { panel.level = level }
        let changedWindow = number != rexWindowNumber
        rexWindowNumber = number
        place(rect)
        let needsOrder = changedWindow || changedLevel || (level == .normal && !match.above)
        if !panel.isVisible || !panel.isOnActiveSpace || needsOrder {
            log("order above \(number) (visible \(panel.isVisible))")
            panel.order(.above, relativeTo: level == .normal ? number : 0)
        }
    }

    func place(_ rect: CGRect) {
        guard let number = rexWindowNumber, let primaryHeight = NSScreen.screens.first?.frame.height else { return }
        let cocoa = NSRect(x: rect.minX, y: primaryHeight - rect.maxY, width: rect.width, height: rect.height)
        if lastFrame != cocoa {
            lastFrame = cocoa
            panel.setFrame(cocoa, display: true)
            log("placed at \(rect) above window \(number)")
            if motionTimer != nil { followMotion() }
        }
    }

    func lowerPanel() {
        guard panel.level != .normal else { return }
        panel.level = .normal
        if panel.isVisible, let number = rexWindowNumber {
            log("order above \(number) (Rex inactive)")
            panel.order(.above, relativeTo: number)
        }
    }

    func missed() {
        textArea = nil
        misses += 1
        if panel.isVisible && misses < 3 { requestRefresh(after: 0.05) }
        else { hide() }
    }

    func showsMarker(_ area: AXUIElement) -> Bool {
        ((attribute(area, kAXValueAttribute) as? String) ?? "").contains(marker)
    }

    func hide() {
        motionTimer?.invalidate()
        motionTimer = nil
        if panel.isVisible { log("hide"); panel.orderOut(nil) }
        if panel.level != .normal { panel.level = .normal }
        lastFrame = nil
        textArea = nil
        rexWindow = nil
        rexWindowNumber = nil
        misses = 0
    }

    func onScreenRexWindow(_ window: AXUIElement, pane: CGRect) -> (number: Int, front: Bool, above: Bool)? {
        let knownNumber = window == rexWindow ? rexWindowNumber : nil
        let axFrame = knownNumber == nil ? frame(of: window) : nil
        let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
            as? [[String: Any]] ?? []
        var front = true, above = false
        for info in windows where (info[kCGWindowLayer as String] as? Int) == 0 {
            guard let number = info[kCGWindowNumber as String] as? Int else { continue }
            if number == panel.windowNumber { above = true; continue }
            let isRex = (info[kCGWindowOwnerPID as String] as? Int32) == rex.processIdentifier
            if isRex && number == knownNumber { return (number, front, above) }
            if above || (isRex && axFrame != nil), let bounds = info[kCGWindowBounds as String] as? NSDictionary,
               let rect = CGRect(dictionaryRepresentation: bounds) {
                if isRex, let axFrame, abs(rect.minX - axFrame.minX) < 2, abs(rect.minY - axFrame.minY) < 2,
                   abs(rect.width - axFrame.width) < 2 {
                    return (number, front, above)
                }
                if rect.intersects(pane) { above = false }
            }
            if isRex { front = false }
        }
        return nil
    }
}

// MARK: Keys from the pane

func readKeys(page: Page) {
    var saved = termios()
    tcgetattr(0, &saved)
    var raw = saved
    cfmakeraw(&raw)
    tcsetattr(0, TCSANOW, &raw)
    atexit { restoreTerminal() }
    savedTerminal = saved
    Thread.detachNewThread {
        var buffer = [UInt8](repeating: 0, count: 64)
        while true {
            let count = read(0, &buffer, buffer.count)
            if count <= 0 { DispatchQueue.main.async { exit(0) } ; return }
            let input = String(decoding: buffer[0..<count], as: UTF8.self)
            DispatchQueue.main.async { handle(input, page: page) }
        }
    }
}

var savedTerminal: termios?

func restoreTerminal() {
    if var saved = savedTerminal { tcsetattr(0, TCSANOW, &saved) }
    print("\u{1b}[?25h", terminator: "")
}

func handle(_ input: String, page: Page) {
    let line = "window.scrollBy(0, 60)", lineUp = "window.scrollBy(0, -60)"
    let pageDown = "window.scrollBy(0, window.innerHeight - 60)", pageUp = "window.scrollBy(0, -(window.innerHeight - 60))"
    if page.confirming {
        switch input {
        case "\r", "y", "q": exit(0)
        case "\u{1b}", "n": page.cancelClose()
        default: break
        }
        return
    }
    switch input {
    case "q", "\u{03}": exit(0)
    case "\u{1b}": page.askClose()
    case "j", "\u{1b}[B", "\u{1b}OB": page.scroll(line)
    case "k", "\u{1b}[A", "\u{1b}OA": page.scroll(lineUp)
    case " ", "f", "\u{1b}[6~": page.scroll(pageDown)
    case "b", "\u{1b}[5~": page.scroll(pageUp)
    case "g", "\u{1b}[H": page.scroll("window.scrollTo(0, 0)")
    case "G", "\u{1b}[F": page.scroll("window.scrollTo(0, document.documentElement.scrollHeight)")
    case "r": page.render(keepingScroll: true)
    default: break
    }
}

// MARK: Main

guard CommandLine.arguments.count == 2 else { fail("usage: rex-mdview FILE") }
let file = URL(fileURLWithPath: CommandLine.arguments[1]).standardizedFileURL
guard FileManager.default.isReadableFile(atPath: file.path) else { fail("can't read \(file.path)") }
guard !qlmarkdownCLI.isEmpty else { fail("QLMarkdown isn't installed in /Applications or ~/Applications") }
guard let rex = NSRunningApplication.runningApplications(withBundleIdentifier: rexBundleID).first else {
    fail("Rex isn't running")
}
guard AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue(): true] as CFDictionary) else {
    fail("needs Accessibility access to find its pane (System Settings > Privacy & Security > Accessibility)")
}

let marker = "rex-mdview:" + UUID().uuidString.prefix(8).lowercased()
print("\u{1b}[2J\u{1b}[H\u{1b}[?25l\(file.lastPathComponent)  \u{1b}[2m\(marker)\u{1b}[0m\r\n", terminator: "")
fflush(stdout)
for sig in [SIGHUP, SIGTERM, SIGINT] { signal(sig) { _ in exit(0) } }

let workdir = FileManager.default.temporaryDirectory.appendingPathComponent(marker)
try? FileManager.default.createDirectory(at: workdir, withIntermediateDirectories: true)
atexit { try? FileManager.default.removeItem(at: FileManager.default.temporaryDirectory.appendingPathComponent(marker)) }

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let page = Page(file: file, workdir: workdir)
let overlay = Overlay(page: page, marker: marker, rex: rex)
page.render(keepingScroll: false)
readKeys(page: page)
overlay.start()
app.run()

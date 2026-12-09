// Draws the sub-agents panel's agent icons from Rex's own block glyphs, as tiles like the ones in Rex's sidebar.
// usage: swift agent_icons.swift <output folder> <Rex.app's SuperBlockIcons bundle>   (rex-panel runs it once and
// caches the PNGs)
import AppKit

let glyphs = Bundle(path: CommandLine.arguments[2])
let out = CommandLine.arguments[1]
let size = 96.0

// kind -> (glyph, tile colour, glyph colours top to bottom)
let tiles: [(String, String, NSColor, [NSColor])] = [
    ("claude", "block-glyph-claude", NSColor(srgbRed: 0.85, green: 0.47, blue: 0.34, alpha: 1), [.white]),
    ("codex", "block-glyph-codex", .white, [NSColor(white: 0.08, alpha: 1)]),
    ("gemini", "block-glyph-antigravity", .white,
     [NSColor(srgbRed: 0.26, green: 0.52, blue: 0.96, alpha: 1), NSColor(srgbRed: 0.61, green: 0.36, blue: 0.90, alpha: 1),
      NSColor(srgbRed: 0.92, green: 0.30, blue: 0.40, alpha: 1)]),
    ("copilot", "block-glyph-copilot", NSColor(white: 0.1, alpha: 1), [.white]),
]

for (kind, name, tile, colours) in tiles {
    guard let glyph = glyphs?.image(forResource: name) else { print("missing \(name)"); continue }
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(size), pixelsHigh: Int(size), bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                               bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let frame = NSRect(x: 4, y: 4, width: size - 8, height: size - 8)
    let shape = NSBezierPath(roundedRect: frame, xRadius: 20, yRadius: 20)
    tile.setFill()
    shape.fill()
    NSColor(white: 0, alpha: 0.14).setStroke()
    shape.lineWidth = 2
    shape.stroke()
    // The glyph is a template image: fill its shape with the colours.
    let inset = frame.insetBy(dx: size * 0.2, dy: size * 0.2)
    let masked = NSImage(size: inset.size)
    masked.lockFocus()
    glyph.draw(in: NSRect(origin: .zero, size: inset.size))
    NSGraphicsContext.current?.compositingOperation = .sourceIn
    NSGradient(colors: colours.count > 1 ? colours : colours + colours)!.draw(in: NSRect(origin: .zero, size: inset.size), angle: -90)
    masked.unlockFocus()
    masked.draw(in: inset)
    NSGraphicsContext.restoreGraphicsState()
    try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: "\(out)/\(kind).png"))
}

// jarvis-input: Jarvis's hands for screen control. It moves the real mouse, clicks, drags and scrolls with CGEvent,
// and says what is under a point (from the Accessibility tree) so Jarvis can ask before it clicks Send, Delete or
// Pay. Built on your Mac the first time it's needed (python -m assistant builds it with swiftc, like the others).
//
//   stdin, one command a line (X and Y in points from the top-left of the main display):
//     at X Y                       what is there: AT <role> | <title> | <description>
//     find NAME                    the best match for NAME among the front app's buttons, links, tabs, menu items
//                                  and text: FOUND <x> <y> <w> <h> <role> | <title> | <description>, or NOTFOUND
//     move X Y
//     click X Y BUTTON COUNT       BUTTON: left | right | middle, COUNT: 1 to 3
//     drag X1 Y1 X2 Y2
//     scroll X Y DX DY             DY > 0 scrolls down, DX > 0 right, by about that many pixels
//   stdout: READY <width> <height> <accessibility 1|0> <screen recording 1|0> once at start, then OK | AT ... | ERR <text> for each command.
// It exits when Jarvis closes its stdin. Clicks need Accessibility for the app that runs Jarvis (Terminal).
//
// The approach (CGEvent at the HID tap, click state for double clicks, small steps for drags) follows Freefall's
// macOS input layer, https://github.com/walidboulanouar/freefall, MIT License, Copyright (c) 2026 Freefall
// contributors.

import ApplicationServices
import CoreGraphics
import Foundation

func reply(_ line: String) {
    print(line)
    fflush(stdout)
}

let source = CGEventSource(stateID: .hidSystemState)
let bounds = CGDisplayBounds(CGMainDisplayID())

func clamp(_ p: CGPoint) -> CGPoint {
    let x = min(max(p.x, bounds.minX), bounds.maxX - 1)
    let y = min(max(p.y, bounds.minY), bounds.maxY - 1)
    return CGPoint(x: x, y: y)
}

func post(_ type: CGEventType, _ p: CGPoint, _ button: CGMouseButton, clicks: Int64 = 1) {
    guard let e = CGEvent(mouseEventSource: source, mouseType: type, mouseCursorPosition: p, mouseButton: button) else {
        return
    }
    e.setIntegerValueField(.mouseEventClickState, value: clicks)
    e.post(tap: .cghidEventTap)
}

func pause(_ seconds: Double) {
    usleep(useconds_t(seconds * 1_000_000))
}

func move(_ p: CGPoint) {
    post(.mouseMoved, p, .left)
    pause(0.04)
}

func click(_ p: CGPoint, _ name: String, _ count: Int) {
    var down = CGEventType.leftMouseDown
    var up = CGEventType.leftMouseUp
    var button = CGMouseButton.left
    if name == "right" {
        down = .rightMouseDown
        up = .rightMouseUp
        button = .right
    } else if name == "middle" {
        down = .otherMouseDown
        up = .otherMouseUp
        button = .center
    }
    move(p)
    for i in 1...max(1, min(count, 3)) {
        post(down, p, button, clicks: Int64(i))
        pause(0.03)
        post(up, p, button, clicks: Int64(i))
        pause(0.06)
    }
}

func drag(_ a: CGPoint, _ b: CGPoint) {
    move(a)
    post(.leftMouseDown, a, .left)
    pause(0.08)
    let steps = 20
    for i in 1...steps {
        let t = CGFloat(i) / CGFloat(steps)
        post(.leftMouseDragged, CGPoint(x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t), .left)
        pause(0.012)
    }
    pause(0.05)
    post(.leftMouseUp, b, .left)
}

func scroll(_ p: CGPoint, _ dx: Int32, _ dy: Int32) {
    move(p)
    // Positive wheel values scroll up and left, so the signs flip.
    if let e = CGEvent(scrollWheelEvent2Source: source, units: .pixel, wheelCount: 2, wheel1: -dy, wheel2: -dx,
                       wheel3: 0) {
        e.post(tap: .cghidEventTap)
    }
}

func text(_ element: AXUIElement, _ attribute: String) -> String {
    var value: CFTypeRef?
    if AXUIElementCopyAttributeValue(element, attribute as CFString, &value) == .success, let s = value as? String {
        return s.replacingOccurrences(of: "\n", with: " ").replacingOccurrences(of: "|", with: "/")
    }
    return ""
}

func describe(_ p: CGPoint) -> String {
    let system = AXUIElementCreateSystemWide()
    var found: AXUIElement?
    guard AXUIElementCopyElementAtPosition(system, Float(p.x), Float(p.y), &found) == .success, let el = found else {
        return "AT  |  | "
    }
    var title = text(el, kAXTitleAttribute)
    let desc = text(el, kAXDescriptionAttribute)
    if title.isEmpty {
        // A button's label is often its child text, or its parent's title (a link around some words).
        var parent: CFTypeRef?
        if AXUIElementCopyAttributeValue(el, kAXParentAttribute as CFString, &parent) == .success, let up = parent {
            title = text(up as! AXUIElement, kAXTitleAttribute)
        }
    }
    if title.isEmpty {
        let value = text(el, kAXValueAttribute)
        title = String(value.prefix(80))
    }
    return "AT \(text(el, kAXRoleAttribute)) | \(String(title.prefix(120))) | \(String(desc.prefix(120)))"
}

func cgPoint(_ el: AXUIElement, _ attr: String) -> CGPoint? {
    var v: CFTypeRef?
    guard AXUIElementCopyAttributeValue(el, attr as CFString, &v) == .success, let val = v,
          CFGetTypeID(val) == AXValueGetTypeID() else { return nil }
    var p = CGPoint.zero
    return AXValueGetValue(val as! AXValue, .cgPoint, &p) ? p : nil
}

func cgSize(_ el: AXUIElement, _ attr: String) -> CGSize? {
    var v: CFTypeRef?
    guard AXUIElementCopyAttributeValue(el, attr as CFString, &v) == .success, let val = v,
          CFGetTypeID(val) == AXValueGetTypeID() else { return nil }
    var s = CGSize.zero
    return AXValueGetValue(val as! AXValue, .cgSize, &s) ? s : nil
}

func elements(_ el: AXUIElement, _ attr: String) -> [AXUIElement] {
    var v: CFTypeRef?
    guard AXUIElementCopyAttributeValue(el, attr as CFString, &v) == .success, let list = v as? [AXUIElement] else {
        return []
    }
    return list
}

let clickable: Set<String> = ["AXButton", "AXLink", "AXMenuItem", "AXMenuButton", "AXCheckBox", "AXRadioButton",
                              "AXPopUpButton", "AXCell", "AXRow", "AXTab", "AXDisclosureTriangle", "AXTextField",
                              "AXSearchField", "AXComboBox", "AXImage"]

// Breadth-first through the front app's windows (the focused one first), at most 3000 elements, scoring each one
// whose title, description or value matches: the whole name beats its start, which beats a part of it, and
// something that can be clicked beats plain text.
func find(_ wanted: String) -> String {
    let name = wanted.trimmingCharacters(in: .whitespaces).lowercased()
    if name.isEmpty { return "NOTFOUND" }
    let system = AXUIElementCreateSystemWide()
    var appRef: CFTypeRef?
    guard AXUIElementCopyAttributeValue(system, kAXFocusedApplicationAttribute as CFString, &appRef) == .success,
          let appValue = appRef else { return "NOTFOUND" }
    let app = appValue as! AXUIElement
    var queue: [AXUIElement] = []
    var focused: CFTypeRef?
    var front: AXUIElement?
    if AXUIElementCopyAttributeValue(app, kAXFocusedWindowAttribute as CFString, &focused) == .success,
       let f = focused {
        front = (f as! AXUIElement)
        queue.append(f as! AXUIElement)
    }
    for w in elements(app, kAXWindowsAttribute) where front == nil || !CFEqual(w, front!) {
        queue.append(w)
    }
    var best = ""
    var bestScore = 0
    var seen = 0
    var i = 0
    while i < queue.count && seen < 3000 {
        let el = queue[i]
        i += 1
        seen += 1
        let role = text(el, kAXRoleAttribute)
        let title = text(el, kAXTitleAttribute)
        let desc = text(el, kAXDescriptionAttribute)
        let value = role == "AXStaticText" || role == "AXButton" ? text(el, kAXValueAttribute) : ""
        var score = 0
        for candidate in [title, desc, value] {
            let c = candidate.trimmingCharacters(in: .whitespaces).lowercased()
            if c.isEmpty { continue }
            if c == name { score = max(score, 30) } else if c.hasPrefix(name) { score = max(score, 20) } else if c.contains(name) { score = max(score, 10) }
        }
        if score > 0 {
            if clickable.contains(role) { score += 5 }
            if score > bestScore, let p = cgPoint(el, kAXPositionAttribute), let s = cgSize(el, kAXSizeAttribute),
               s.width > 1, s.height > 1, bounds.contains(CGPoint(x: p.x + s.width / 2, y: p.y + s.height / 2)) {
                bestScore = score
                let shown = title.isEmpty ? (desc.isEmpty ? value : desc) : title
                best = "FOUND \(Int(p.x)) \(Int(p.y)) \(Int(s.width)) \(Int(s.height)) \(role) | \(String(shown.prefix(120))) | \(String(desc.prefix(120)))"
            }
        }
        queue.append(contentsOf: elements(el, kAXChildrenAttribute))
    }
    return best.isEmpty ? "NOTFOUND" : best
}

func number(_ s: Substring) -> CGFloat? {
    guard let d = Double(s) else { return nil }
    return CGFloat(d)
}

reply("READY \(Int(bounds.width)) \(Int(bounds.height)) \(AXIsProcessTrusted() ? 1 : 0) \(CGPreflightScreenCaptureAccess() ? 1 : 0)")

while let line = readLine() {
    let parts = line.split(separator: " ")
    guard let verb = parts.first else { continue }
    let nums = parts.dropFirst().compactMap { number($0) }
    switch verb {
    case "find":
        reply(find(String(line.dropFirst(4))))
    case "at" where nums.count >= 2:
        reply(describe(clamp(CGPoint(x: nums[0], y: nums[1]))))
    case "move" where nums.count >= 2:
        move(clamp(CGPoint(x: nums[0], y: nums[1])))
        reply("OK")
    case "click" where nums.count >= 2:
        let name = parts.count > 3 ? String(parts[3]) : "left"
        let count = parts.count > 4 ? Int(parts[4]) ?? 1 : 1
        click(clamp(CGPoint(x: nums[0], y: nums[1])), name, count)
        reply("OK")
    case "drag" where nums.count >= 4:
        drag(clamp(CGPoint(x: nums[0], y: nums[1])), clamp(CGPoint(x: nums[2], y: nums[3])))
        reply("OK")
    case "scroll" where nums.count >= 4:
        scroll(clamp(CGPoint(x: nums[0], y: nums[1])), Int32(nums[2]), Int32(nums[3]))
        reply("OK")
    default:
        reply("ERR unknown command: \(line.prefix(60))")
    }
}

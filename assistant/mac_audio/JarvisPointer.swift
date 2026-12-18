// jarvis-pointer: a pointer of Jarvis's own on screen, so you can see where it is about to act and what it is doing,
// one step at a time. It glides to the spot (the Chrome address bar, a page it is reading, WhatsApp's message box),
// leaves a short dotted trail, shows a ring where it acts and a small label with the step. Your own mouse is never
// moved: the pointer is drawn on a see-through layer that clicks pass straight through.
//
// Built on your Mac the first time it's needed (python -m assistant builds it with swiftc, like jarvis-audio).
//   stdin, one command a line (x and y in points from the top-left of the main display, as System Events gives them):
//     go X Y [label]     glide there and show the label
//     tap X Y [label]    glide there, then a ring where it acts
//     say [label]        change the label (shows the pointer where it last was)
//     hide               fade out
//   stdout: READY | ERROR <text>
// It fades out by itself after a few quiet seconds, and exits when Jarvis closes its stdin.
//
// The idea and the window setup (a click-through panel above everything, on every Space, kept out of screenshots)
// follow Freefall's on-screen buddy, https://github.com/walidboulanouar/freefall, MIT License, Copyright (c) 2026
// Freefall contributors.

import AppKit
import QuartzCore

func say(_ line: String) {
    print(line)
    fflush(stdout)
}

@MainActor
final class Overlay {
    let panel: NSPanel
    let root: CALayer
    let buddy = CALayer()
    let arrow = CAShapeLayer()
    let bubble = CALayer()
    let text = CATextLayer()
    let accent = CGColor(red: 0.20, green: 0.52, blue: 1.0, alpha: 1.0)
    let font = NSFont.systemFont(ofSize: 13, weight: .medium)
    let primaryHeight: CGFloat
    let area: NSRect
    var shown = false
    var hideWork: DispatchWorkItem?

    init?() {
        guard let primary = NSScreen.screens.first else { return nil }
        var all = primary.frame
        for s in NSScreen.screens { all = all.union(s.frame) }
        area = all
        primaryHeight = primary.frame.height
        let p = NSPanel(contentRect: all, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = false
        p.level = .screenSaver
        p.ignoresMouseEvents = true
        p.hidesOnDeactivate = false
        p.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        p.sharingType = .none                           // kept out of screenshots, as Freefall does
        let view = NSView(frame: NSRect(origin: .zero, size: all.size))
        view.wantsLayer = true
        p.contentView = view
        p.setFrame(all, display: true)
        guard let layer = view.layer else { return nil }
        panel = p
        root = layer
        let scale = NSScreen.screens.map { $0.backingScaleFactor }.max() ?? 2.0

        buddy.bounds = .zero
        buddy.opacity = 0
        buddy.position = home()
        root.addSublayer(buddy)

        let path = CGMutablePath()                       // an arrow pointer, its tip at (0, 0)
        path.move(to: .zero)
        path.addLine(to: CGPoint(x: 0, y: -21))
        path.addLine(to: CGPoint(x: 5.5, y: -16))
        path.addLine(to: CGPoint(x: 9.5, y: -25))
        path.addLine(to: CGPoint(x: 13, y: -23.5))
        path.addLine(to: CGPoint(x: 9, y: -14.5))
        path.addLine(to: CGPoint(x: 16, y: -14.5))
        path.closeSubpath()
        arrow.path = path
        arrow.fillColor = accent
        arrow.strokeColor = CGColor(gray: 1, alpha: 1)
        arrow.lineWidth = 1.5
        arrow.lineJoin = .round
        arrow.shadowColor = CGColor(gray: 0, alpha: 1)
        arrow.shadowOpacity = 0.35
        arrow.shadowRadius = 3
        arrow.shadowOffset = CGSize(width: 0, height: -1)
        buddy.addSublayer(arrow)

        bubble.backgroundColor = CGColor(red: 0.08, green: 0.09, blue: 0.12, alpha: 0.9)
        bubble.cornerRadius = 9
        bubble.borderColor = accent
        bubble.borderWidth = 1
        bubble.anchorPoint = CGPoint(x: 0, y: 1)
        bubble.isHidden = true
        text.contentsScale = scale
        text.font = font
        text.fontSize = 13
        text.foregroundColor = CGColor(gray: 1, alpha: 1)
        text.alignmentMode = .left
        text.truncationMode = .end
        text.isWrapped = false
        bubble.addSublayer(text)
        buddy.addSublayer(bubble)
        panel.orderFrontRegardless()
    }

    /// A point from System Events (top-left of the main display) in this layer's space (bottom-left of all displays).
    func local(_ x: Double, _ y: Double) -> CGPoint {
        CGPoint(x: CGFloat(x) - area.minX, y: (primaryHeight - CGFloat(y)) - area.minY)
    }

    /// Where the pointer waits when it has nowhere to be: top middle of the main display.
    func home() -> CGPoint {
        local(Double(NSScreen.screens.first?.frame.width ?? 1440) / 2, 90)
    }

    func quietly(_ change: () -> Void) {
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        change()
        CATransaction.commit()
    }

    func setLabel(_ s: String) {
        quietly {
            let label = s.trimmingCharacters(in: .whitespaces)
            if label.isEmpty {
                bubble.isHidden = true
                return
            }
            let w = min(ceil((label as NSString).size(withAttributes: [.font: font]).width), 460)
            text.string = label
            text.frame = CGRect(x: 10, y: 5, width: w, height: 18)
            bubble.bounds = CGRect(x: 0, y: 0, width: w + 20, height: 28)
            bubble.isHidden = false
            placeBubble(at: buddy.position)
        }
    }

    /// The label sits below and to the right of the tip, or to the left near the right edge of the screen.
    func placeBubble(at p: CGPoint) {
        let w = bubble.bounds.width
        let x: CGFloat = p.x + 18 + w > root.bounds.width ? -w - 6 : 18
        let y: CGFloat = p.y - 26 - 28 < 0 ? 34 : -26
        bubble.position = CGPoint(x: x, y: y)
    }

    func show() {
        keepAlive()
        guard !shown else { return }
        shown = true
        let fade = CABasicAnimation(keyPath: "opacity")
        fade.fromValue = buddy.presentation()?.opacity ?? 0
        fade.toValue = 1
        fade.duration = 0.2
        quietly { buddy.opacity = 1 }
        buddy.add(fade, forKey: "fade")
    }

    func hide() {
        hideWork?.cancel()
        guard shown else { return }
        shown = false
        let fade = CABasicAnimation(keyPath: "opacity")
        fade.fromValue = buddy.presentation()?.opacity ?? 1
        fade.toValue = 0
        fade.duration = 0.4
        quietly { buddy.opacity = 0 }
        buddy.add(fade, forKey: "fade")
    }

    func keepAlive(_ seconds: Double = 7) {
        hideWork?.cancel()
        let work = DispatchWorkItem { [weak self] in self?.hide() }
        hideWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: work)
    }

    /// Glide to p with an ease in and out, a dotted trail behind; returns how long the glide takes.
    @discardableResult
    func glide(to p: CGPoint, label: String?) -> Double {
        let wasShown = shown
        let from = wasShown ? (buddy.presentation()?.position ?? buddy.position) : home()
        let distance = Double(hypot(p.x - from.x, p.y - from.y))
        let duration = min(0.75, max(0.25, distance / 1600))
        quietly { buddy.position = p }
        if let label = label { setLabel(label) } else { quietly { placeBubble(at: p) } }
        show()
        let move = CABasicAnimation(keyPath: "position")
        move.fromValue = NSValue(point: from)
        move.toValue = NSValue(point: p)
        move.duration = duration
        move.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
        buddy.add(move, forKey: "glide")
        trail(from: from, to: p, duration: duration)
        return duration
    }

    func trail(from a: CGPoint, to b: CGPoint, duration: Double) {
        guard hypot(b.x - a.x, b.y - a.y) > 40 else { return }
        let line = CAShapeLayer()
        let path = CGMutablePath()
        path.move(to: a)
        path.addLine(to: b)
        line.path = path
        line.fillColor = nil
        line.strokeColor = accent.copy(alpha: 0.55) ?? accent
        line.lineWidth = 2
        line.lineCap = .round
        line.lineDashPattern = [3, 7]
        quietly { root.insertSublayer(line, below: buddy) }
        let draw = CABasicAnimation(keyPath: "strokeEnd")
        draw.fromValue = 0
        draw.toValue = 1
        draw.duration = duration
        draw.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
        let fade = CABasicAnimation(keyPath: "opacity")
        fade.fromValue = 1
        fade.toValue = 0
        fade.beginTime = duration
        fade.duration = 0.6
        let both = CAAnimationGroup()
        both.animations = [draw, fade]
        both.duration = duration + 0.6
        both.fillMode = .forwards
        both.isRemovedOnCompletion = false
        CATransaction.begin()
        CATransaction.setCompletionBlock { line.removeFromSuperlayer() }
        line.add(both, forKey: "trail")
        CATransaction.commit()
    }

    func ripple(at p: CGPoint) {
        let ring = CAShapeLayer()
        ring.path = CGPath(ellipseIn: CGRect(x: -14, y: -14, width: 28, height: 28), transform: nil)
        ring.fillColor = accent.copy(alpha: 0.18) ?? accent
        ring.strokeColor = accent
        ring.lineWidth = 2.5
        ring.opacity = 0
        quietly {
            ring.position = p
            root.insertSublayer(ring, below: buddy)
        }
        let grow = CABasicAnimation(keyPath: "transform.scale")
        grow.fromValue = 0.4
        grow.toValue = 2.4
        let fade = CABasicAnimation(keyPath: "opacity")
        fade.fromValue = 1
        fade.toValue = 0
        let both = CAAnimationGroup()
        both.animations = [grow, fade]
        both.duration = 0.7
        both.timingFunction = CAMediaTimingFunction(name: .easeOut)
        both.fillMode = .forwards
        both.isRemovedOnCompletion = false
        CATransaction.begin()
        CATransaction.setCompletionBlock { ring.removeFromSuperlayer() }
        ring.add(both, forKey: "ripple")
        CATransaction.commit()
    }

    func handle(_ line: String) {
        let parts = line.split(separator: " ", maxSplits: 3, omittingEmptySubsequences: false).map(String.init)
        guard let command = parts.first else { return }
        switch command {
        case "go", "tap":
            guard parts.count >= 3, let x = Double(parts[1]), let y = Double(parts[2]) else { return }
            let p = local(x, y)
            let took = glide(to: p, label: parts.count > 3 ? parts[3] : nil)
            if command == "tap" {
                DispatchQueue.main.asyncAfter(deadline: .now() + took) { [weak self] in self?.ripple(at: p) }
            }
        case "say":
            let label = line.count > 4 ? String(line.dropFirst(4)) : ""
            if !shown { quietly { buddy.position = home() } }
            setLabel(label)
            show()
        case "hide":
            hide()
        default:
            break
        }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)                      // no Dock icon, no menu, never takes the focus
guard let overlay = Overlay() else {
    say("ERROR no screen to draw on")
    exit(2)
}
say("READY")

// Jarvis closes our stdin when it quits (or dies): go with it.
Thread.detachNewThread {
    while let line = readLine() {
        DispatchQueue.main.async { overlay.handle(line) }
    }
    exit(0)
}
app.run()

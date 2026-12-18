// jarvis-hotkey: push to talk for Jarvis. Tells Jarvis when you press and release one keyboard shortcut
// (Control+Space unless PTT_KEY says otherwise), from any app, so Jarvis can listen only while you hold it.
//
// Built on your Mac the first time it's needed (python -m assistant builds it with swiftc, like jarvis-audio).
//   usage:  jarvis-hotkey <macOS key code> <Carbon modifier bits>
//   stdout, one line each:  READY | DOWN | UP | ERROR <text>
// It exits when Jarvis closes its stdin. It uses the system's hotkey registration (RegisterEventHotKey), which only
// ever sees this one shortcut: it needs no Accessibility or Input Monitoring permission and can't read other typing.
//
// The approach (Carbon RegisterEventHotKey with a pressed and a released handler, run under NSApplication) follows
// Freefall's push to talk, https://github.com/walidboulanouar/freefall, MIT License, Copyright (c) 2026 Freefall
// contributors.

import AppKit
import Carbon

func say(_ line: String) {
    print(line)
    fflush(stdout)
}

let args = CommandLine.arguments
guard args.count >= 3, let keyCode = UInt32(args[1]), let modifiers = UInt32(args[2]) else {
    say("ERROR usage: jarvis-hotkey <key code> <modifier bits>")
    exit(64)
}

let app = NSApplication.shared
// .accessory (no Dock icon, no menu), as Freefall does. .prohibited makes it a background-only process, which
// macOS may not hand hotkey presses to.
app.setActivationPolicy(.accessory)

var types = [EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed)),
             EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyReleased))]
var handler: EventHandlerRef?
let installed = InstallEventHandler(GetApplicationEventTarget(), { _, event, _ in
    guard let event else { return OSStatus(eventNotHandledErr) }
    say(GetEventKind(event) == UInt32(kEventHotKeyPressed) ? "DOWN" : "UP")
    return noErr
}, 2, &types, nil, &handler)
guard installed == noErr else {
    say("ERROR macOS wouldn't let me listen for the shortcut (code \(installed))")
    exit(2)
}

var ref: EventHotKeyRef?
let status = RegisterEventHotKey(keyCode, modifiers, EventHotKeyID(signature: OSType(0x4A52_5653), id: 1),  // 'JRVS'
                                 GetApplicationEventTarget(), 0, &ref)
guard status == noErr else {
    say("ERROR another app already uses that shortcut (code \(status)); pick another with PTT_KEY in .env")
    exit(3)
}
say("READY")

// Jarvis closes our stdin when it quits (or dies): go with it, so no stray helper keeps the shortcut.
Thread.detachNewThread {
    while readLine() != nil {}
    exit(0)
}
app.run()

// jarvis-audio: plays Jarvis's speech and hears the microphone through macOS's own voice processing
// (the echo cancellation FaceTime uses), so while Jarvis talks the mic hears you, not Jarvis.
//
// Built on your Mac the first time it's needed (python -m assistant builds it with swiftc). It is a small
// helper process that Jarvis talks to over pipes:
//   stdin, one command per line:   begin | play <id> <wav path> | pause | resume | stop | end | quit
//   stdout: the microphone, echo removed, as 16 kHz mono float32 samples (little endian), between begin and end
// The audio engine and voice processing only run between "begin" and "end" (while Jarvis is answering): voice
// processing turns other sounds such as music down while it runs, and can turn the microphone down for Jarvis's
// ordinary listening, so both are off the rest of the time.
//   stderr: one event per line:    READY <rate> | PLAYING <id> | DONE <id> | ENDED | ERROR <text>
// It only plays the files it's told to and only sends the mic to Jarvis through stdout; it opens no
// network connection and writes no files.

import AVFoundation
import Foundation

func event(_ s: String) {
    FileHandle.standardError.write((s + "\n").data(using: .utf8)!)
}

let engine = AVAudioEngine()
let input = engine.inputNode
// Check once at launch that this Mac has voice processing, then switch it off again: it is only switched on between
// "begin" and "end". Left on all the time it can turn the microphone down for Jarvis's ordinary listening too.
do {
    try input.setVoiceProcessingEnabled(true)
    try input.setVoiceProcessingEnabled(false)
} catch {
    event("ERROR voice processing is not available: \(error.localizedDescription)")
    exit(2)
}

var current = 0   // which play command is running, so a stopped file's late "done" isn't reported
let player = AVAudioPlayerNode()
engine.attach(player)
var playerFormat: AVAudioFormat? = nil
engine.connect(player, to: engine.mainMixerNode, format: nil)

let out16k = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16000, channels: 1, interleaved: false)!
let micOut = FileHandle.standardOutput
let writeQueue = DispatchQueue(label: "jarvis.audio.out")
var tapped = false

// Voice processing on, the microphone tap in place, engine prepared. Returns why not, or nil.
func setUp() -> String? {
    do {
        if !input.isVoiceProcessingEnabled {
            try input.setVoiceProcessingEnabled(true)
        }
    } catch {
        return "voice processing wouldn't switch on (error \((error as NSError).code))"
    }
    let hwFormat = input.outputFormat(forBus: 0)
    guard hwFormat.sampleRate > 0 else {
        return "the microphone has no usable format (is microphone access allowed?)"
    }
    // Voice processing can report more than one input channel; the first one is the processed voice.
    let monoIn = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: hwFormat.sampleRate, channels: 1, interleaved: false)!
    guard let converter = AVAudioConverter(from: monoIn, to: out16k) else {
        return "can't convert the microphone's \(Int(hwFormat.sampleRate)) Hz sound to 16 kHz"
    }
    if tapped {
        input.removeTap(onBus: 0)
    }
    input.installTap(onBus: 0, bufferSize: 4096, format: hwFormat) { buffer, _ in
        let frames = buffer.frameLength
        guard frames > 0, let src = buffer.floatChannelData,
              let mono = AVAudioPCMBuffer(pcmFormat: monoIn, frameCapacity: frames) else { return }
        mono.frameLength = frames
        memcpy(mono.floatChannelData![0], src[0], Int(frames) * MemoryLayout<Float>.size)
        let capacity = AVAudioFrameCount(Double(frames) * 16000.0 / hwFormat.sampleRate) + 64
        guard let out = AVAudioPCMBuffer(pcmFormat: out16k, frameCapacity: capacity) else { return }
        var given = false
        var err: NSError?
        converter.convert(to: out, error: &err) { _, status in
            if given {
                status.pointee = .noDataNow
                return nil
            }
            given = true
            status.pointee = .haveData
            return mono
        }
        if err != nil || out.frameLength == 0 { return }
        let data = Data(bytes: out.floatChannelData![0], count: Int(out.frameLength) * MemoryLayout<Float>.size)
        writeQueue.async {
            micOut.write(data)        // if Jarvis has gone away this raises SIGPIPE and the helper ends, as it should
        }
    }
    tapped = true
    engine.prepare()
    return nil
}

// Voice processing off and the tap removed, so the microphone is plain again for ordinary listening.
func tearDown() {
    engine.stop()
    if tapped {
        input.removeTap(onBus: 0)
        tapped = false
    }
    try? input.setVoiceProcessingEnabled(false)
}

// The microphone's and the speakers' sample rates: error -10875 (the audio unit failed to set up) usually comes with
// a microphone and speakers that don't match (Bluetooth headphones, a display's speakers), so the log should show them.
func devices() -> String {
    let inRate = Int(input.inputFormat(forBus: 0).sampleRate)
    let outRate = Int(engine.outputNode.outputFormat(forBus: 0).sampleRate)
    return "microphone \(inRate) Hz, speakers \(outRate) Hz"
}

// Three tries: as it is; after a reset; after switching voice processing off and on again (a fresh voice
// processing unit clears the -10875 error macOS gives now and then). The error numbers go in the message.
func startEngine() -> String? {
    var codes: [Int] = []
    for attempt in 0..<3 {
        if attempt == 1 {
            engine.stop()
            engine.reset()
            engine.prepare()
        } else if attempt == 2 {
            tearDown()
            engine.reset()
        }
        if !tapped || !input.isVoiceProcessingEnabled {
            if let why = setUp() {
                return "\(why); \(devices())"
            }
        }
        do {
            try engine.start()
            return nil
        } catch {
            codes.append((error as NSError).code)
        }
    }
    tearDown()
    let list = codes.map { String($0) }.joined(separator: ", ")
    return "the audio engine wouldn't start (error \(codes.last ?? 0); tries: \(list)); \(devices())"
}

var wanted = false   // between "begin" and "end"

func begin() {
    wanted = true
    if engine.isRunning { event("READY 16000"); return }
    if let why = startEngine() {
        event("ERROR couldn't start audio: \(why)")
    } else {
        event("READY 16000")
    }
}

func end() {
    wanted = false
    current += 1
    player.stop()
    tearDown()
    event("ENDED")
}


func play(_ id: String, _ path: String) {
    let url = URL(fileURLWithPath: path)
    let file: AVAudioFile
    do {
        file = try AVAudioFile(forReading: url)
    } catch {
        event("ERROR can't open \(path): \(error.localizedDescription)")
        event("DONE \(id)")
        return
    }
    player.stop()
    if playerFormat == nil || playerFormat! != file.processingFormat {
        engine.disconnectNodeOutput(player)
        engine.connect(player, to: engine.mainMixerNode, format: file.processingFormat)
        playerFormat = file.processingFormat
    }
    if !engine.isRunning {
        if let why = startEngine() {
            event("ERROR couldn't restart audio: \(why)")
            event("DONE \(id)")
            return
        }
    }
    current += 1
    let mine = current
    player.scheduleFile(file, at: nil, completionCallbackType: .dataPlayedBack) { _ in
        DispatchQueue.main.async {
            if mine == current { event("DONE \(id)") }
        }
    }
    player.play()
    event("PLAYING \(id)")
}

// Audio devices change (headphones plugged in, the Mac woke up): restart the engine so the mic keeps working.
NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main) { _ in
    if !wanted { return }
    if let why = startEngine() {
        event("ERROR audio devices changed and the engine couldn't restart: \(why)")
        exit(5)
    }
    event("READY 16000")
}

DispatchQueue.global().async {
    while let line = readLine(strippingNewline: true) {
        let parts = line.split(separator: " ", maxSplits: 2).map(String.init)
        guard let cmd = parts.first else { continue }
        DispatchQueue.main.async {
            switch cmd {
            case "begin": begin()
            case "end": end()
            case "play" where parts.count == 3: play(parts[1], parts[2])
            case "pause": player.pause()
            case "resume": player.play()
            case "stop":
                current += 1
                player.stop()
            case "quit":
                engine.stop()
                exit(0)
            default:
                event("ERROR unknown command: \(cmd)")
            }
        }
    }
    DispatchQueue.main.async {                // Jarvis closed the pipe: it has gone, so go too
        engine.stop()
        exit(0)
    }
}

RunLoop.main.run()

// susurro-mac-audio: what `pactl` and `parec` are to the Linux backend.
//
//   susurro-mac-audio list
//       JSON on stdout: input devices, the default output, and every process
//       Core Audio knows, with whether it is playing right now.
//   susurro-mac-audio mic <uid|default> [--stats]
//   susurro-mac-audio tap (--system | --bundle <prefix>... | --pid <pid>) [--stats]
//       16 kHz mono s16le PCM on stdout until SIGINT/SIGTERM, the same contract
//       as `parec --format=s16le --rate=16000 --channels=1 --raw`.
//
// The far lane is a Core Audio process tap (macOS 14.2+): it hears what an
// application plays before it reaches any device, so the call is captured
// whatever the user plays it through.
//
// Exit codes: 0 stopped by a signal, 1 failure, 2 usage, 3 no such device,
// 75 the device under the stream changed (default output switched, the input
// went away, the rate changed): the caller reopens, as it does a parec that
// died. --stats prints the level once a second on stderr; it is off by
// default because nobody drains stderr during a call.
//
// Build: tools/macos/build.sh

import AVFoundation
import CoreAudio
import Foundation

// --------------------------------------------------------------------------- //
// Plumbing
// --------------------------------------------------------------------------- //

func say(_ s: String) { FileHandle.standardError.write(Data((s + "\n").utf8)) }

var cleanups: [() -> Void] = []

func finish(_ code: Int32) -> Never {
    for cleanup in cleanups.reversed() { cleanup() }
    exit(code)
}

func die(_ s: String, code: Int32 = 1) -> Never {
    say("error: " + s)
    finish(code)
}

func describe(_ status: OSStatus) -> String {
    let n = UInt32(bitPattern: status)
    let bytes = [UInt8((n >> 24) & 0xff), UInt8((n >> 16) & 0xff), UInt8((n >> 8) & 0xff), UInt8(n & 0xff)]
    if bytes.allSatisfy({ $0 >= 32 && $0 < 127 }), let text = String(bytes: bytes, encoding: .ascii) {
        return "\(status) '\(text)'"
    }
    return "\(status)"
}

func check(_ status: OSStatus, _ what: String) {
    if status != noErr { die("\(what): \(describe(status))") }
}

func address(
    _ selector: AudioObjectPropertySelector,
    _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal
) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: kAudioObjectPropertyElementMain)
}

let system = AudioObjectID(kAudioObjectSystemObject)

/// A plain-data property. Only used with numbers and C structs.
func scalar<T>(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector, _ initial: T) -> T? {
    var addr = address(selector)
    var size = UInt32(MemoryLayout<T>.size)
    var value = initial
    let status = withUnsafeMutableBytes(of: &value) {
        AudioObjectGetPropertyData(object, &addr, 0, nil, &size, $0.baseAddress!)
    }
    return status == noErr ? value : nil
}

func string(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector) -> String? {
    var addr = address(selector)
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    var value: Unmanaged<CFString>? = nil
    let status = withUnsafeMutablePointer(to: &value) {
        AudioObjectGetPropertyData(object, &addr, 0, nil, &size, $0)
    }
    guard status == noErr, let value else { return nil }
    return value.takeRetainedValue() as String
}

func objects(
    _ object: AudioObjectID,
    _ selector: AudioObjectPropertySelector,
    _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal
) -> [AudioObjectID] {
    var addr = address(selector, scope)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(object, &addr, 0, nil, &size) == noErr, size > 0 else { return [] }
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    guard AudioObjectGetPropertyData(object, &addr, 0, nil, &size, &ids) == noErr else { return [] }
    return ids
}

/// Exit with 75 when a property changes: the stream no longer matches it.
func exitWhenChanged(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector, _ why: String) {
    var addr = address(selector)
    let status = AudioObjectAddPropertyListenerBlock(object, &addr, DispatchQueue.main) { _, _ in
        say(why)
        finish(75)
    }
    if status != noErr { say("warning: cannot watch \(why): \(describe(status))") }
}

// --------------------------------------------------------------------------- //
// Inventory
// --------------------------------------------------------------------------- //

struct AudioProcess {
    let id: AudioObjectID
    let pid: pid_t
    let bundle: String
    let playing: Bool
}

func processes() -> [AudioProcess] {
    objects(system, kAudioHardwarePropertyProcessObjectList).map { id in
        AudioProcess(
            id: id,
            pid: scalar(id, kAudioProcessPropertyPID, pid_t(0)) ?? 0,
            bundle: string(id, kAudioProcessPropertyBundleID) ?? "",
            playing: (scalar(id, kAudioProcessPropertyIsRunningOutput, UInt32(0)) ?? 0) != 0)
    }
}

func defaultDevice(_ selector: AudioObjectPropertySelector) -> AudioObjectID {
    scalar(system, selector, AudioObjectID(0)) ?? 0
}

func inputStreams(_ device: AudioObjectID) -> [AudioObjectID] {
    objects(device, kAudioDevicePropertyStreams, kAudioObjectPropertyScopeInput)
}

func list() -> Never {
    let defaultInput = defaultDevice(kAudioHardwarePropertyDefaultInputDevice)
    var inputs: [[String: Any]] = []
    for device in objects(system, kAudioHardwarePropertyDevices) where !inputStreams(device).isEmpty {
        guard let uid = string(device, kAudioDevicePropertyDeviceUID) else { continue }
        inputs.append([
            "uid": uid,
            "name": string(device, kAudioObjectPropertyName) ?? uid,
            "default": device == defaultInput,
        ])
    }
    let output = defaultDevice(kAudioHardwarePropertyDefaultOutputDevice)
    let document: [String: Any] = [
        "inputs": inputs,
        "output": [
            "uid": string(output, kAudioDevicePropertyDeviceUID) ?? "",
            "name": string(output, kAudioObjectPropertyName) ?? "",
        ],
        "processes": processes().map { ["pid": Int($0.pid), "bundle": $0.bundle, "playing": $0.playing] },
    ]
    guard let data = try? JSONSerialization.data(withJSONObject: document, options: [.sortedKeys]) else {
        die("cannot encode the inventory")
    }
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data("\n".utf8))
    exit(0)
}

// --------------------------------------------------------------------------- //
// Streaming
// --------------------------------------------------------------------------- //

let outFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!

/// Converts whatever the device delivers to 16 kHz mono s16le on stdout.
final class Pump {
    let ioFormat: AVAudioFormat
    let converter: AVAudioConverter
    let out = FileHandle.standardOutput
    var frames = 0
    var sumSquares = 0.0
    var peak: Int32 = 0
    var callbacks = 0
    var seconds = 0
    var warnedLayout = false

    init(_ ioFormat: AVAudioFormat) {
        self.ioFormat = ioFormat
        guard let converter = AVAudioConverter(from: ioFormat, to: outFormat) else {
            die("no converter from \(ioFormat) to 16 kHz mono")
        }
        converter.downmix = true
        self.converter = converter
    }

    func feed(_ input: UnsafePointer<AudioBufferList>) {
        callbacks += 1
        var buffer = AVAudioPCMBuffer(pcmFormat: ioFormat, bufferListNoCopy: input, deallocator: nil)
        // A device with several input streams: take the first.
        let first = UnsafeMutablePointer<AudioBufferList>.allocate(capacity: 1)
        defer { first.deallocate() }
        if buffer == nil, input.pointee.mNumberBuffers > 1 {
            first.initialize(to: AudioBufferList(mNumberBuffers: 1, mBuffers: input.pointee.mBuffers))
            buffer = AVAudioPCMBuffer(pcmFormat: ioFormat, bufferListNoCopy: first, deallocator: nil)
        }
        guard let inBuffer = buffer else {
            if !warnedLayout {
                warnedLayout = true
                say("warning: \(input.pointee.mNumberBuffers) input buffers do not match \(ioFormat)")
            }
            return
        }
        let capacity = AVAudioFrameCount(Double(inBuffer.frameLength) * 16000 / ioFormat.sampleRate) + 64
        guard let outBuffer = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: capacity) else { return }
        var given = false
        var error: NSError?
        _ = converter.convert(to: outBuffer, error: &error) { _, status in
            if given {
                status.pointee = .noDataNow
                return nil
            }
            given = true
            status.pointee = .haveData
            return inBuffer
        }
        if let error { say("warning: conversion: \(error)"); return }
        let n = Int(outBuffer.frameLength)
        guard n > 0, let samples = outBuffer.int16ChannelData?[0] else { return }
        for i in 0..<n {
            let v = Int32(samples[i])
            sumSquares += Double(v * v)
            peak = max(peak, abs(v))
        }
        frames += n
        out.write(Data(bytes: samples, count: n * 2))
    }

    func report() {
        seconds += 1
        func dbfs(_ value: Double) -> String {
            value > 0 ? String(format: "%.1f dBFS", 20 * log10(value / 32768)) : "-inf"
        }
        var line = "\(seconds) s: \(callbacks) callbacks, \(frames) samples"
        if frames > 0 {
            line += ", rms \(dbfs((sumSquares / Double(frames)).squareRoot())), peak \(dbfs(Double(peak)))"
            if peak == 0 { line += "  <- EXACT ZEROS" }
        }
        say(line)
        frames = 0; sumSquares = 0; peak = 0; callbacks = 0
    }
}

let ioQueue = DispatchQueue(label: "susurro.audio")
var statsTimer: DispatchSourceTimer?

/// Run the device's IO into a pump until a signal or a change ends it.
func stream(_ device: AudioObjectID, _ pump: Pump, stats: Bool) -> Never {
    var proc: AudioDeviceIOProcID?
    check(AudioDeviceCreateIOProcIDWithBlock(&proc, device, ioQueue) { _, input, _, _, _ in
        pump.feed(input)
    }, "AudioDeviceCreateIOProcIDWithBlock")
    cleanups.append {
        AudioDeviceStop(device, proc)
        if let proc { AudioDeviceDestroyIOProcID(device, proc) }
    }
    if stats {
        let timer = DispatchSource.makeTimerSource(queue: ioQueue)
        timer.schedule(deadline: .now() + 1, repeating: 1)
        timer.setEventHandler { pump.report() }
        timer.resume()
        statsTimer = timer
    }
    check(AudioDeviceStart(device, proc), "AudioDeviceStart")
    exitWhenChanged(device, kAudioDevicePropertyNominalSampleRate, "device sample rate changed")
    exitWhenChanged(device, kAudioDevicePropertyDeviceIsAlive, "device went away")
    if stats { say("capturing at \(pump.ioFormat); Ctrl-C to stop") }
    dispatchMain()
}

/// The format the IO actually runs at. A tap reports its own rate, but its
/// buffers arrive at the device's clock: 44.1 kHz from a tap that said 48 kHz
/// on the Mac mini's speakers (2026-12-17).
func ioFormat(_ base: AudioStreamBasicDescription, device: AudioObjectID) -> AVAudioFormat {
    var description = base
    if let rate = scalar(device, kAudioDevicePropertyNominalSampleRate, Float64(0)), rate > 0 {
        description.mSampleRate = rate
    }
    guard let format = AVAudioFormat(streamDescription: &description) else {
        die("unsupported stream format \(description)")
    }
    return format
}

func mic(_ uid: String, stats: Bool) -> Never {
    let device: AudioObjectID
    if uid == "default" {
        device = defaultDevice(kAudioHardwarePropertyDefaultInputDevice)
    } else {
        device = objects(system, kAudioHardwarePropertyDevices).first {
            string($0, kAudioDevicePropertyDeviceUID) == uid && !inputStreams($0).isEmpty
        } ?? 0
    }
    if device == 0 { die("no input device with uid \(uid)", code: 3) }
    guard let firstStream = inputStreams(device).first,
          let format = scalar(firstStream, kAudioStreamPropertyVirtualFormat, AudioStreamBasicDescription())
    else { die("cannot read the input format of \(uid)") }
    stream(device, Pump(ioFormat(format, device: device)), stats: stats)
}

func tap(_ description: CATapDescription, stats: Bool) -> Never {
    description.uuid = UUID()
    description.muteBehavior = .unmuted
    description.name = "susurro"

    var tap = AudioObjectID(kAudioObjectUnknown)
    check(AudioHardwareCreateProcessTap(description, &tap), "AudioHardwareCreateProcessTap")
    cleanups.append { AudioHardwareDestroyProcessTap(tap) }

    guard let format = scalar(tap, kAudioTapPropertyFormat, AudioStreamBasicDescription()) else {
        die("cannot read the tap's format")
    }
    let output = defaultDevice(kAudioHardwarePropertyDefaultOutputDevice)
    guard let outputUID = string(output, kAudioDevicePropertyDeviceUID) else { die("no output device", code: 3) }

    // The tap is read through a private aggregate device clocked by the
    // current output. When the output changes the clock is stale: exit and be
    // reopened on the new one.
    let aggregateDescription: [String: Any] = [
        kAudioAggregateDeviceNameKey: "susurro",
        kAudioAggregateDeviceUIDKey: UUID().uuidString,
        kAudioAggregateDeviceMainSubDeviceKey: outputUID,
        kAudioAggregateDeviceIsPrivateKey: true,
        kAudioAggregateDeviceIsStackedKey: false,
        kAudioAggregateDeviceTapAutoStartKey: true,
        kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: outputUID]],
        kAudioAggregateDeviceTapListKey: [[
            kAudioSubTapDriftCompensationKey: true,
            kAudioSubTapUIDKey: description.uuid.uuidString,
        ]],
    ]
    var aggregate = AudioObjectID(kAudioObjectUnknown)
    check(AudioHardwareCreateAggregateDevice(aggregateDescription as CFDictionary, &aggregate),
          "AudioHardwareCreateAggregateDevice")
    cleanups.append { AudioHardwareDestroyAggregateDevice(aggregate) }
    exitWhenChanged(system, kAudioHardwarePropertyDefaultOutputDevice, "default output changed")

    stream(aggregate, Pump(ioFormat(format, device: aggregate)), stats: stats)
}

// --------------------------------------------------------------------------- //
// Permission
// --------------------------------------------------------------------------- //

// Private, but stable since macOS 10.14 and used by Chromium and LLDB for the
// same reason. Declared in XNU's spawn_private.h.
@_silgen_name("responsibility_spawnattrs_setdisclaim")
func responsibility_spawnattrs_setdisclaim(
    _ attrs: UnsafeMutablePointer<posix_spawnattr_t?>, _ disclaim: Int32
) -> Int32

let disclaimedVariable = "SUSURRO_MAC_AUDIO_DISCLAIMED"
var child: pid_t = 0

/// Run this program again as its own *responsible* process, and wait for it.
///
/// macOS asks for the microphone and system-audio permissions on behalf of
/// the responsible process: the terminal app the helper was started from, or
/// sshd. Warp has no NSAudioCaptureUsageDescription, so the request was
/// refused without a prompt and the tap delivered exact zeros; sshd may not
/// prompt at all (Mac mini, 2026-12-17, from the TCC log). Disclaimed, the
/// request carries this binary's own Info.plist instead.
///
/// Returns only when respawning is impossible; then the caller runs as is.
func runDisclaimed() {
    if getenv(disclaimedVariable) != nil { return }
    let path = Bundle.main.executablePath ?? CommandLine.arguments[0]
    var attr: posix_spawnattr_t? = nil
    posix_spawnattr_init(&attr)
    defer { posix_spawnattr_destroy(&attr) }
    if responsibility_spawnattrs_setdisclaim(&attr, 1) != 0 {
        say("warning: cannot disclaim responsibility; permissions go to the terminal")
        return
    }
    setenv(disclaimedVariable, "1", 1)
    let argv: [UnsafeMutablePointer<CChar>?] = CommandLine.arguments.map { strdup($0) } + [nil]
    let status = posix_spawn(&child, path, nil, &attr, argv, environ)
    if status != 0 {
        unsetenv(disclaimedVariable)
        say("warning: cannot respawn (\(status)); permissions go to the terminal")
        return
    }
    signal(SIGINT) { sig in kill(child, sig) }
    signal(SIGTERM) { sig in kill(child, sig) }
    var result: Int32 = 0
    while waitpid(child, &result, 0) == -1 && errno == EINTR {}
    if result & 0x7f == 0 { exit((result >> 8) & 0xff) }
    exit(128 + (result & 0x7f))
}

// --------------------------------------------------------------------------- //
// Command line
// --------------------------------------------------------------------------- //

func usage() -> Never {
    say("""
    usage: susurro-mac-audio list
           susurro-mac-audio mic <uid|default> [--stats]
           susurro-mac-audio tap (--system | --bundle <prefix>... | --pid <pid>) [--stats]
    """)
    exit(2)
}

if let mode = CommandLine.arguments.dropFirst().first, mode == "mic" || mode == "tap" {
    runDisclaimed()
}

var signalSources: [DispatchSourceSignal] = []
for sig in [SIGINT, SIGTERM] {
    signal(sig, SIG_IGN)
    let source = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    source.setEventHandler { finish(0) }
    source.resume()
    signalSources.append(source)
}

var args = Array(CommandLine.arguments.dropFirst())
let stats = args.contains("--stats")
args.removeAll { $0 == "--stats" }
guard let mode = args.first else { usage() }
args.removeFirst()

if mode != "list" && isatty(STDOUT_FILENO) != 0 {
    die("stdout is a terminal; redirect it: susurro-mac-audio \(mode) ... > out.raw", code: 2)
}

switch mode {
case "list":
    list()
case "mic":
    guard args.count == 1 else { usage() }
    mic(args[0], stats: stats)
case "tap":
    if args == ["--system"] {
        tap(CATapDescription(stereoGlobalTapButExcludeProcesses: []), stats: stats)
    }
    var bundles: [String] = []
    var pids: [pid_t] = []
    var rest = args[...]
    while let flag = rest.popFirst() {
        guard let value = rest.popFirst() else { usage() }
        switch flag {
        case "--bundle": bundles.append(value)
        case "--pid":
            guard let pid = pid_t(value) else { usage() }
            pids.append(pid)
        default: usage()
        }
    }
    if bundles.isEmpty && pids.isEmpty { usage() }
    let chosen = processes().filter { p in
        pids.contains(p.pid) || bundles.contains { !$0.isEmpty && p.bundle.hasPrefix($0) }
    }
    if chosen.isEmpty { die("no audio process matches \(bundles + pids.map(String.init))", code: 3) }
    if stats { for p in chosen { say("tap: pid \(p.pid) \(p.bundle)\(p.playing ? " (playing)" : "")") } }
    tap(CATapDescription(stereoMixdownOfProcesses: chosen.map { $0.id }), stats: stats)
default:
    usage()
}

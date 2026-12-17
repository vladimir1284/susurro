// tap_spike.swift: macOS 14.2+ spike for the far lane on macOS.
//
// Captures one application's audio output (or the whole system's) with a Core
// Audio process tap and writes 16 kHz mono s16le PCM to stdout: the same
// contract as `parec` in capture/backends/pulse.py, so the future backend can
// be a subprocess exactly like PulseSource. Once a second it prints the level
// to stderr, so a tap that delivers exact zeros (no permission?) shows at once.
//
//   swiftc -O tap_spike.swift -o tap_spike \
//     -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker Info.plist
//   ./tap_spike list
//   ./tap_spike tap com.google.Chrome > far.raw
//   ./tap_spike tap --system > far.raw
//
// Written without a Mac to compile it on: untested.

import AVFoundation
import CoreAudio
import Foundation

func say(_ s: String) { FileHandle.standardError.write(Data((s + "\n").utf8)) }
func die(_ s: String) -> Never { say("error: " + s); exit(1) }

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

func address(_ selector: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(
        mSelector: selector,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain)
}

let system = AudioObjectID(kAudioObjectSystemObject)

func scalar<T>(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector, _ initial: T) -> T? {
    var addr = address(selector)
    var size = UInt32(MemoryLayout<T>.size)
    var value = initial
    let status = AudioObjectGetPropertyData(object, &addr, 0, nil, &size, &value)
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

func objects(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector) -> [AudioObjectID] {
    var addr = address(selector)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(object, &addr, 0, nil, &size) == noErr, size > 0 else { return [] }
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    guard AudioObjectGetPropertyData(object, &addr, 0, nil, &size, &ids) == noErr else { return [] }
    return ids
}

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

func defaultOutput() -> AudioObjectID {
    scalar(system, kAudioHardwarePropertyDefaultOutputDevice, AudioObjectID(0)) ?? 0
}

func usage() -> Never {
    say("uso: tap_spike list | tap_spike tap <prefijo de bundle id> | tap_spike tap --pid <pid> | tap_spike tap --system")
    exit(2)
}

let args = Array(CommandLine.arguments.dropFirst())
guard let mode = args.first else { usage() }

if mode == "list" {
    for p in processes() {
        print("\(p.playing ? "SONANDO" : "       ")  pid \(p.pid)\t\(p.bundle.isEmpty ? "(sin bundle id)" : p.bundle)")
    }
    let out = defaultOutput()
    print("salida por defecto: \(string(out, kAudioObjectPropertyName) ?? "?") [\(string(out, kAudioDevicePropertyDeviceUID) ?? "?")]")
    exit(0)
}

guard mode == "tap", args.count >= 2 else { usage() }
if isatty(STDOUT_FILENO) != 0 { die("redirige stdout a un fichero: ./tap_spike tap ... > far.raw") }

let target = args[1]
let tapDescription: CATapDescription
if target == "--system" {
    tapDescription = CATapDescription(stereoGlobalTapButExcludeProcesses: [])
    say("tap: todo el sistema")
} else if target == "--pid" {
    guard args.count == 3, let pid = pid_t(args[2]) else { usage() }
    let chosen = processes().filter { $0.pid == pid }
    if chosen.isEmpty { die("el pid \(pid) no tiene objeto de audio; mira `./tap_spike list`") }
    say("tap: pid \(pid)")
    tapDescription = CATapDescription(stereoMixdownOfProcesses: chosen.map { $0.id })
} else {
    let chosen = processes().filter { $0.bundle.hasPrefix(target) }
    if chosen.isEmpty { die("ningún proceso de audio con bundle id que empiece por \(target); mira `./tap_spike list`") }
    for p in chosen { say("tap: pid \(p.pid) \(p.bundle)\(p.playing ? " (sonando)" : "")") }
    tapDescription = CATapDescription(stereoMixdownOfProcesses: chosen.map { $0.id })
}
tapDescription.uuid = UUID()
tapDescription.muteBehavior = .unmuted
tapDescription.name = "susurro-spike"

var tap = AudioObjectID(kAudioObjectUnknown)
check(AudioHardwareCreateProcessTap(tapDescription, &tap), "AudioHardwareCreateProcessTap")

guard var tapFormat = scalar(tap, kAudioTapPropertyFormat, AudioStreamBasicDescription()) else {
    die("no pude leer el formato del tap")
}
guard let inFormat = AVAudioFormat(streamDescription: &tapFormat) else { die("formato del tap no soportado") }
say("formato del tap: \(inFormat)")

let output = defaultOutput()
guard let outputUID = string(output, kAudioDevicePropertyDeviceUID) else { die("no hay dispositivo de salida") }
say("salida por defecto: \(string(output, kAudioObjectPropertyName) ?? "?")")

let aggregateDescription: [String: Any] = [
    kAudioAggregateDeviceNameKey: "susurro-spike",
    kAudioAggregateDeviceUIDKey: UUID().uuidString,
    kAudioAggregateDeviceMainSubDeviceKey: outputUID,
    kAudioAggregateDeviceIsPrivateKey: true,
    kAudioAggregateDeviceIsStackedKey: false,
    kAudioAggregateDeviceTapAutoStartKey: true,
    kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: outputUID]],
    kAudioAggregateDeviceTapListKey: [[
        kAudioSubTapDriftCompensationKey: true,
        kAudioSubTapUIDKey: tapDescription.uuid.uuidString,
    ]],
]
var aggregate = AudioObjectID(kAudioObjectUnknown)
check(AudioHardwareCreateAggregateDevice(aggregateDescription as CFDictionary, &aggregate),
      "AudioHardwareCreateAggregateDevice")

// The IO runs on the aggregate's clock, its main sub-device (the output), not
// at the rate the tap reports: speakers at 44.1 kHz delivered 44.1 kHz buffers
// from a tap that said 48 kHz (Mac mini, 2026-12-17).
let deviceRate = scalar(aggregate, kAudioDevicePropertyNominalSampleRate, Float64(0)) ?? 0
if deviceRate <= 0 { die("no pude leer la frecuencia del dispositivo agregado") }
var ioDescription = tapFormat
ioDescription.mSampleRate = deviceRate
guard let ioFormat = AVAudioFormat(streamDescription: &ioDescription) else { die("formato de IO no soportado") }
say("frecuencia del agregado: \(deviceRate) Hz (el tap dice \(tapFormat.mSampleRate) Hz)")

let outFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!
guard let converter = AVAudioConverter(from: ioFormat, to: outFormat) else { die("no hay conversor a 16 kHz mono") }

let queue = DispatchQueue(label: "susurro.tap")
let stdoutHandle = FileHandle.standardOutput
var frames = 0
var sumSquares = 0.0
var peak: Int32 = 0
var callbacks = 0
var warnedLayout = false
var seconds = 0

var ioProc: AudioDeviceIOProcID?
check(AudioDeviceCreateIOProcIDWithBlock(&ioProc, aggregate, queue) { _, input, _, _, _ in
    callbacks += 1
    if callbacks == 1 && seconds == 0 { say("primer callback: \(input.pointee.mBuffers.mDataByteSize) bytes") }
    guard let inBuffer = AVAudioPCMBuffer(pcmFormat: ioFormat, bufferListNoCopy: input, deallocator: nil) else {
        if !warnedLayout {
            warnedLayout = true
            say("la entrada trae \(input.pointee.mNumberBuffers) buffers y no encaja con el formato del tap")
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
    if let error { say("conversión: \(error)"); return }
    let n = Int(outBuffer.frameLength)
    guard n > 0, let samples = outBuffer.int16ChannelData?[0] else { return }
    for i in 0..<n {
        let v = Int32(samples[i])
        sumSquares += Double(v * v)
        peak = max(peak, abs(v))
    }
    frames += n
    stdoutHandle.write(Data(bytes: samples, count: n * 2))
}, "AudioDeviceCreateIOProcIDWithBlock")

func dbfs(_ value: Double) -> String {
    value > 0 ? String(format: "%.1f dBFS", 20 * log10(value / 32768)) : "-inf"
}

let timer = DispatchSource.makeTimerSource(queue: queue)
timer.schedule(deadline: .now() + 1, repeating: 1)
timer.setEventHandler {
    seconds += 1
    var line = "\(seconds) s: \(callbacks) callbacks, \(frames) muestras"
    if frames > 0 {
        line += ", rms \(dbfs((sumSquares / Double(frames)).squareRoot())), pico \(dbfs(Double(peak)))"
        if peak == 0 { line += "  <- CEROS EXACTOS" }
    }
    say(line)
    frames = 0; sumSquares = 0; peak = 0; callbacks = 0
}
timer.resume()

check(AudioDeviceStart(aggregate, ioProc), "AudioDeviceStart")
say("capturando; Ctrl-C para parar")

func cleanup() {
    AudioDeviceStop(aggregate, ioProc)
    if let ioProc { AudioDeviceDestroyIOProcID(aggregate, ioProc) }
    AudioHardwareDestroyAggregateDevice(aggregate)
    AudioHardwareDestroyProcessTap(tap)
}

var signalSources: [DispatchSourceSignal] = []
for sig in [SIGINT, SIGTERM] {
    signal(sig, SIG_IGN)
    let source = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    source.setEventHandler {
        cleanup()
        say("parado")
        exit(0)
    }
    source.resume()
    signalSources.append(source)
}

dispatchMain()

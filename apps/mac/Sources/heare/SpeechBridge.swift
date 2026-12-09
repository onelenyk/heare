import AVFoundation
import Foundation
import Speech
import WebKit

/// Native macOS speech recognition bridge for WKWebView (`window.webkit.messageHandlers.heareMic`).
/// WKWebView on macOS does not expose Web Speech API (`SpeechRecognition`), so the Mac app
/// provides `SFSpeechRecognizer` + `AVAudioEngine` and streams interim/final text and audio levels.
final class SpeechBridge: NSObject, WKScriptMessageHandler {
    weak var web: WKWebView?

    private var engine: AVAudioEngine?
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var silenceTimer: Timer?
    private var flushTimer: Timer?
    private var running = false
    private var finishing = false
    private var latestText = ""
    private var sentFinal = false
    private var lastLevelSent: CFAbsoluteTime = 0

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any],
              let action = body["action"] as? String else { return }
        switch action {
        case "start":
            let lang = body["lang"] as? String ?? "uk-UA"
            start(lang: lang)
        case "stop":
            finishAndStop()
        default:
            break
        }
    }

    func stop() {
        DispatchQueue.main.async { [weak self] in
            self?.teardown(emitEnd: true)
        }
    }

    private func start(lang: String) {
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            if self.running {
                self.finishAndStop()
                return
            }
            self.requestPermissions { [weak self] granted, reason in
                guard let self else { return }
                guard granted else {
                    NSLog("heare.speech: permission denied: %@", reason ?? "unknown")
                    self.emit(["type": "error", "message": reason ?? "Microphone or speech permission denied"])
                    self.emit(["type": "end"])
                    return
                }
                self.beginSession(lang: lang)
            }
        }
    }

    private func requestPermissions(_ done: @escaping (Bool, String?) -> Void) {
        AVCaptureDevice.requestAccess(for: .audio) { micOk in
            guard micOk else {
                DispatchQueue.main.async { done(false, "Microphone permission denied") }
                return
            }
            SFSpeechRecognizer.requestAuthorization { status in
                DispatchQueue.main.async {
                    switch status {
                    case .authorized:
                        done(true, nil)
                    case .denied, .restricted:
                        done(false, "Speech recognition permission denied")
                    case .notDetermined:
                        done(false, "Speech recognition not determined")
                    @unknown default:
                        done(false, "Speech recognition unavailable")
                    }
                }
            }
        }
    }

    private func beginSession(lang: String) {
        teardown(emitEnd: false)

        let recognizer = SFSpeechRecognizer(locale: Locale(identifier: lang)) ?? SFSpeechRecognizer()
        guard let recognizer, recognizer.isAvailable else {
            NSLog("heare.speech: recognizer unavailable for %@", lang)
            emit(["type": "error", "message": "Speech recognizer unavailable"])
            emit(["type": "end"])
            return
        }

        let audioEngine = AVAudioEngine()
        let req = SFSpeechAudioBufferRecognitionRequest()
        req.shouldReportPartialResults = true
        req.taskHint = .dictation
        if recognizer.supportsOnDeviceRecognition {
            req.requiresOnDeviceRecognition = false
        }

        let inputNode = audioEngine.inputNode
        let outFormat = inputNode.outputFormat(forBus: 0)
        let tapFormat: AVAudioFormat? = (outFormat.sampleRate > 0 && outFormat.channelCount > 0) ? outFormat : nil
        inputNode.removeTap(onBus: 0)
        inputNode.installTap(onBus: 0, bufferSize: 1024, format: tapFormat) { [weak self, weak req] buffer, _ in
            req?.append(buffer)
            self?.sendLevel(from: buffer)
        }

        do {
            audioEngine.prepare()
            try audioEngine.start()
        } catch {
            inputNode.removeTap(onBus: 0)
            NSLog("heare.speech: engine start failed: %@", error.localizedDescription)
            emit(["type": "error", "message": error.localizedDescription])
            emit(["type": "end"])
            return
        }

        engine = audioEngine
        request = req
        running = true
        finishing = false
        latestText = ""
        sentFinal = false
        emit(["type": "start"])

        task = recognizer.recognitionTask(with: req) { [weak self] result, error in
            DispatchQueue.main.async {
                guard let self, self.running else { return }
                if let result {
                    let text = result.bestTranscription.formattedString
                    if !text.isEmpty {
                        self.latestText = text
                    }
                    if result.isFinal {
                        self.sendFinalIfNeeded()
                        self.teardown(emitEnd: true)
                        return
                    }
                    if !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        self.emit(["type": "interim", "text": text])
                        if !self.finishing {
                            self.armSilenceTimer()
                        }
                    }
                }
                if let error {
                    self.sendFinalIfNeeded()
                    let nsErr = error as NSError
                    NSLog("heare.speech: task error (%ld): %@", nsErr.code, error.localizedDescription)
                    // Ignore normal cancellation / no-speech codes (1110 = no speech, 216 = cancelled).
                    if nsErr.code != 1110 && nsErr.code != 216 && nsErr.code != 301 {
                        self.emit(["type": "error", "message": error.localizedDescription])
                    }
                    self.teardown(emitEnd: true)
                }
            }
        }
    }

    private func armSilenceTimer() {
        silenceTimer?.invalidate()
        silenceTimer = Timer.scheduledTimer(withTimeInterval: 1.6, repeats: false) { [weak self] _ in
            self?.finishAndStop()
        }
    }

    private func finishAndStop() {
        DispatchQueue.main.async { [weak self] in
            guard let self, self.running, !self.finishing else { return }
            self.finishing = true
            self.silenceTimer?.invalidate()
            self.silenceTimer = nil
            if let engine = self.engine {
                engine.stop()
                engine.inputNode.removeTap(onBus: 0)
                self.engine = nil
            }
            self.request?.endAudio()
            self.task?.finish()
            self.flushTimer?.invalidate()
            self.flushTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: false) { [weak self] _ in
                guard let self, self.running else { return }
                self.sendFinalIfNeeded()
                self.teardown(emitEnd: true)
            }
        }
    }

    private func sendFinalIfNeeded() {
        guard !sentFinal else { return }
        let clean = latestText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        sentFinal = true
        emit(["type": "final", "text": clean])
    }

    private func teardown(emitEnd: Bool) {
        silenceTimer?.invalidate()
        silenceTimer = nil
        flushTimer?.invalidate()
        flushTimer = nil
        if let engine {
            engine.stop()
            engine.inputNode.removeTap(onBus: 0)
        }
        request?.endAudio()
        task?.cancel()
        engine = nil
        request = nil
        task = nil
        let wasRunning = running
        running = false
        finishing = false
        if emitEnd && wasRunning {
            emit(["type": "end"])
        }
    }

    private func sendLevel(from buffer: AVAudioPCMBuffer) {
        let now = CFAbsoluteTimeGetCurrent()
        if now - lastLevelSent < 0.05 { return }
        lastLevelSent = now
        guard let data = buffer.floatChannelData?[0] else { return }
        let count = Int(buffer.frameLength)
        guard count > 0 else { return }
        var sum: Float = 0
        for i in 0..<count {
            let s = data[i]
            sum += s * s
        }
        let rms = sqrtf(sum / Float(count))
        let level = min(1.0, Double(rms) * 12.0)
        DispatchQueue.main.async { [weak self] in
            guard let self, self.running else { return }
            self.emit(["type": "level", "value": level])
        }
    }

    private func emit(_ payload: [String: Any]) {
        guard let web,
              let data = try? JSONSerialization.data(withJSONObject: payload),
              let json = String(data: data, encoding: .utf8) else { return }
        web.evaluateJavaScript("window.__heareMicEvent && window.__heareMicEvent(\(json))", completionHandler: nil)
    }
}

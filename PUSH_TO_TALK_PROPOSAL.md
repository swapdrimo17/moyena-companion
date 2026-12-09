# Phase 5D proposal: voice (push-to-talk and spoken replies)

Status: proposal only, revision 2. Separate from the conversation design ([CONVERSATION_ARCHITECTURE.md](CONVERSATION_ARCHITECTURE.md)) and separately approved. Moyena does not use the microphone or play speech. No microphone code, audio output code, permission string or speech dependency gets added until the approvals in section 12 are given. Typed conversation (5C.1–5C.2) has to ship and be judged first.

Research date: 9 December 2026. Each external fact has a link. Anything I could not confirm is marked **(unverified)**; figures I worked out are marked **(estimate)**.

## Changes in this revision

1. **Now the Phase 5D proposal,** not 5C.4. It covers four parts from Rimo's brief: push-to-talk speech recognition, text-to-speech, expression sync with speech, and voice interruption and cancellation.
2. **Text-to-speech added** (section 6). Revision 1 excluded spoken replies.
3. **Expression sync** (section 7) and **interruption** (section 8) added.
4. **Facts re-checked:**
   - `SpeechAnalyzer` is a Swift `final actor`, so calling it from Python needs a Swift helper.
   - `requiresOnDeviceRecognition` is honoured only when `supportsOnDeviceRecognition` is true.
   - `AVSpeechSynthesizer` is an Objective-C class with word markers.
   - PyObjC is at 13.1.1.
   - Piper's current repository embeds GPL-3.0-or-later espeak-ng.
5. **States** now use the conversation design's phases (LISTENING, RESPONDING) and its single model slot.

## 1. What it is, and what it is not

**Push-to-talk:** the user holds a button and speaks. When they release it, the audio is transcribed on the Mac. The text goes into the chat box, exactly as if typed, and the user sends it.

**Spoken replies:** when the user turns it on, Moyena reads its reply aloud with an on-device voice, and its mouth moves while it speaks.

It is **not**:

- always listening, a wake word, or voice activity detection that starts recording by itself;
- background listening while the chat window is closed;
- interruption by speaking over Moyena. That would need the microphone open while it talks. Interruption is by pressing a button (section 8).
- cloud speech recognition or cloud voices;
- recording, or storing audio;
- voice identification, emotion or tone detection;
- speech for unsolicited moments. Greetings and break offers stay silent.

## 2. Push-to-talk interaction

| Step | Behaviour |
|---|---|
| Start | Press and hold the **Hold to talk** button in the chat window, or hold Space while the chat window has focus and the text box is empty. There is no global hotkey: a system-wide key would need a global event monitor, which the privacy rules forbid. |
| While held | If Moyena is speaking, speech stops first (section 8). Then the microphone opens. Three indicators show it (section 5). Volatile transcript text appears greyed in the box. |
| Release | The microphone closes at once. Recognition is finalised. The text appears in the box for editing. **Nothing is sent automatically.** An auto-send option could come later and would be off by default. |
| Limits | 30 s maximum hold, then the microphone closes and a note appears. It also closes if the chat window loses focus, the app is paused or hidden, the character is dragged, or the button's release event is lost. A watchdog closes it if no key or mouse-up arrives within the limit. |
| Cancel | Esc while holding, or dragging the pointer off the button before release: the audio is discarded and no text is produced. |

The character uses the conversation design's `CONVERSING` state, phase LISTENING, with the `curious` face, while the button is held. Ambient behaviours yield to it as they do for any INTERACTING-mode state.

## 3. Permission flow (macOS)

1. Moyena never asks for microphone permission at launch or ahead of time. It asks on the **first press** of Hold to talk, after a one-time sheet that explains:
   - what will happen;
   - that audio stays on the Mac;
   - that audio is never saved;
   - how to turn the feature off.
2. The packaged app needs `NSMicrophoneUsageDescription` in its Info.plist. macOS shows that text in the system prompt. Without the key a bundled app can't get microphone access **(unverified for this PyInstaller setup; standard macOS behaviour for bundled apps)**.
3. When Moyena runs from Terminal with `uv run`, macOS attributes the request to the terminal app, the same as the camera behaviour documented in the README. The setting then covers everything run from that terminal, so the sheet says so.
4. If the user denies access, the button shows "Microphone access denied" with the path to System Settings, Privacy & Security, Microphone. Moyena doesn't ask again on its own.
5. Push-to-talk and spoken replies each have their own setting, **both off by default**, separate from the camera and the conversation provider. Turning push-to-talk off removes the button. It can't change the system permission, so the settings text explains how to revoke it.

Speech-recognition authorisation: `SFSpeechRecognizer` needs `NSSpeechRecognitionUsageDescription` and its own prompt (standard Speech framework behaviour, not re-checked today). The WWDC25 session on `SpeechAnalyzer` shows only a microphone authorisation check before recording ([WWDC25 session 277](https://developer.apple.com/videos/play/wwdc2025/277/?time=321)). Whether `SpeechTranscriber` needs a separate speech-recognition prompt is **(unverified)**.

Spoken replies need no permission. A personal voice would need `requestPersonalVoiceAuthorization` ([AVSpeechSynthesizer](https://developer.apple.com/documentation/avfaudio/avspeechsynthesizer.md)); this proposal doesn't use personal voices.

## 4. On-device speech-to-text options

| Option | Size and memory | Accuracy and speed | Licence and fit | Against |
|---|---|---|---|---|
| **Apple `SpeechAnalyzer` / `SpeechTranscriber`** (macOS 26+, [docs](https://developer.apple.com/documentation/speech/speechanalyzer.md)) | Model assets come through `AssetInventory`. Apple says the model "operates outside of your application's memory space" and adds nothing to app size or run-time memory ([WWDC25 session 277](https://developer.apple.com/videos/play/wwdc2025/277/?time=321)). | English LibriSpeech: word error rate 2.12 % clean and 4.56 % noisy, about 3 times faster than Whisper Small, on an M2 Pro with 32 GB ([GIGAZINE, July 2026](https://www.gigazine.net/gsc_news/en/20260714-apple-speech-analyzer-benchmark/)). Volatile results arrive while speaking. | System framework, nothing to bundle | Declared as a Swift `final actor` with `AsyncSequence` input and output ([docs](https://developer.apple.com/documentation/speech/speechanalyzer.md)). PyObjC bridges Objective-C, so a direct Python call is unlikely to work **(unverified)**. That means a small signed Swift helper, a new build artefact. Limited to Apple's listed languages; assets download on first use. The system limits simultaneous analyses. |
| **Apple `SFSpeechRecognizer`**, on-device | System | Same test: 9.02 % clean, 16.25 % noisy | Objective-C API, reachable through PyObjC's Speech bindings (PyObjC 13.1.1, bindings updated for the macOS 26 and 27 SDKs, [changelog](https://pyobjc.readthedocs.io/en/latest/changelog.html)) | Clearly worse than the replacement. Audio stays local only if `requiresOnDeviceRecognition` is set **and** `supportsOnDeviceRecognition` is true; Apple says the request honours the first only when the second holds ([docs](https://developer.apple.com/documentation/speech/sfspeechrecognitionrequest/requiresondevicerecognition.md)). Moyena refuses to start if on-device support is false. |
| **whisper.cpp** `tiny` / `base` / `small` | 75 MiB / 142 MiB / 466 MiB on disk; about 273 / 388 / 852 MB in memory ([README](https://github.com/ggml-org/whisper.cpp)) | Same test: tiny 7.88 %, base 5.42 %, small 3.74 % (small via WhisperKit Core ML). Metal on Apple Silicon; the project says a Core ML encoder is "more than x3 faster" than CPU only ([README](https://github.com/ggml-org/whisper.cpp)). | MIT. Multilingual models. Same pin-and-hash handling as the face model. Python bindings are third-party. | A native dependency and 0.3–0.9 GB while loaded. It takes the model slot (section 9). |
| **Moonshine** | "Tiny" models; about 5 times less compute than Whisper tiny.en for a 10 s clip at no worse word error rate ([paper](https://arxiv.org/abs/2410.15608)) | Built for live, low-latency use. Python package `moonshine-voice`; macOS supported ([repo](https://github.com/usefulsensors/moonshine)). | MIT, including English models. Legacy non-streaming non-English models use a non-commercial licence ([repo](https://github.com/usefulsensors/moonshine)). | Memory on macOS **(unverified)** |

**Recommendation:**

1. **Apple `SpeechTranscriber`** through a small Swift helper process. It has the best accuracy in the test I found, and its memory sits outside Moyena's process, which matters most on this Mac.
2. **`SFSpeechRecognizer` on-device** through PyObjC, if the Swift helper is rejected. No new artefact, lower accuracy.
3. **whisper.cpp `base.en`** where neither Apple path is available, and only when the model slot is free.

**Latency target:** 1.0 s or less from release to final text for an utterance of 10 s or less. Volatile text shows while the user speaks.

## 5. Indicators

| Indicator | Where | Notes |
|---|---|---|
| macOS microphone dot (orange) | menu bar, by the Control Centre icon | Shown by macOS while the microphone is in use; Moyena can't hide it. Apple notes that only one privacy dot shows at a time, so the **green camera dot can hide the orange microphone dot** ([Apple: Control Centre](https://support.apple.com/en-au/guide/mac-help/mchl50f94f8f)). |
| Moyena's own microphone badge | on the character | Needed because of the dot rule above. Shown while the microphone is open, alongside the camera badge when both are on. Driven by the audio engine's actual running state, not by the button state. |
| Button state | chat window | "Listening… release to stop", with a level meter computed from the buffer in memory |
| Speaking mark | chat window, beside the reply being spoken | A small speaker mark and a Stop speaking button |

Control Centre lists which app is using the microphone ([same page](https://support.apple.com/en-au/guide/mac-help/mchl50f94f8f)). That listing is the user's independent check.

## 6. Text-to-speech options

| Option | Size and memory | Licence and fit | Against |
|---|---|---|---|
| **`AVSpeechSynthesizer`** (macOS 10.14+) | System voices; nothing to bundle. Memory while speaking **(unverified)**. | Objective-C class ([docs](https://developer.apple.com/documentation/avfaudio/avspeechsynthesizer.md)), so reachable through PyObjC's AVFoundation bindings. `stopSpeaking(at:)` stops at once or at a word boundary. `write(_:toBufferCallback:toMarkerCallback:)` returns audio buffers with markers, and the delegate reports which range of text is being spoken. | Voice quality depends on the voices installed in System Settings. Whether synthesis ever uses the network is **(unverified)**; Apple's page doesn't say. |
| **Kokoro-82M** | 82M parameters; file size not stated on the card **(unverified)** | Apache-2.0 model ([card](https://huggingface.co/hexgrad/Kokoro-82M)). 8 languages, 54 voices in v1.0. | Needs the `kokoro` and `misaki` packages and, in the card's example, `espeak-ng`, which is GPL-3.0-or-later ([espeak-ng](https://github.com/espeak-ng/espeak-ng/)). Whether Kokoro works for English without espeak-ng is **(unverified)**. Adds a model to the slot. |
| **Piper** (`piper-tts`) | Small voice models | The current repository is `piper1-gpl` and "embeds espeak-ng for phonemization" ([README](https://raw.githubusercontent.com/OHF-Voice/piper1-gpl/main/README.md)); espeak-ng is GPL-3.0-or-later. | GPL obligations for the packaged app. Not recommended without a licence decision. |

**Recommendation: `AVSpeechSynthesizer`.** No download, no model in our process, an Objective-C API with word-range callbacks for mouth sync, and immediate stop. A downloadable neural voice is only worth considering if Rimo finds the system voices unacceptable, and then Kokoro after a licence check of its dependencies.

Rules for spoken replies:

- Off by default. When on, only replies to the user's own messages are spoken.
- Predefined replies are spoken too, but the chat window keeps the "Predefined reply" label (conversation design, section 17).
- Speech starts once the reply has finished streaming and passed validation. It never speaks text the validator has not cleaned.
- Quiet mode mutes speech (proposal; approval item 3 in section 12).
- Volume follows the system. Moyena adds only a mute toggle in the chat window.

## 7. Expression sync with speech

- The reply's validated expression is held for the whole time Moyena speaks, then released as in the conversation design.
- A talking mouth layers on top of the expression. 5A's `Face` has `mouth_open`; while speaking it is modulated between the expression's own value and a little more open.
- The driver is the synthesizer's word-range callback or buffer markers ([docs](https://developer.apple.com/documentation/avfaudio/avspeechsynthesizer.md)): each spoken word opens and closes the mouth once, eased like a blink. This avoids analysing the audio signal, and the callbacks carry no user data.
- If markers turn out unreliable, the fallback is a fixed open-close rhythm for the estimated duration of the text.
- The mouth stops at once on any interruption. The face then follows the next state's rules.
- The overlay runs at the active frame rate only while speaking.

## 8. Voice interruption and cancellation

"Voice interruption" here means the user can always cut Moyena off. It does not mean Moyena listens while it speaks.

| User action while Moyena speaks | Effect |
|---|---|
| Press Hold to talk | Speech stops immediately (`stopSpeaking(at: .immediate)`), generation is cancelled if still running, then the microphone opens. The microphone never opens while speech is playing, so Moyena can't transcribe itself. |
| Stop speaking button, or Esc in the chat window | Speech stops; the text stays in the transcript |
| Send a new typed message | Speech stops; the new turn starts |
| Click the bubble, drag, pause, hide, quit | Speech stops; the same rules as cancelling a reply |
| Turn on quiet mode | Speech stops (proposal) |

Cancellation target: 100 ms or less from the action to silence **(estimate; measured in the spike)**.

## 9. Memory and the model slot

- Apple STT and `AVSpeechSynthesizer`: nothing in Moyena's process. The spike measures the system-wide increase as swap and pressure. Target 300 MB or less while running **(estimate)**.
- whisper.cpp, or a downloaded TTS voice: these use the conversation design's single model slot ([CONVERSATION_ARCHITECTURE.md](CONVERSATION_ARCHITECTURE.md), section 14). They are never loaded at the same time as tier A of the language model, and they pass the same memory gate. whisper.cpp loads only while the button is held and unloads 30 s after release.
- The camera is never turned off to make room.

## 10. Audio retention and interaction with other modes

**Retention.**

- Audio goes only into a bounded in-memory buffer: 30 s at 16 kHz mono, about 1 MB as 16-bit samples. It is handed to the recogniser, then zeroed and dropped when recognition ends or is cancelled.
- **No audio is ever written to disk:** no temporary files, no caches, no debug recordings, and no flag to turn this on. Synthesised speech goes straight to the output device and is not saved. A test checks that the speech module never opens a file for writing.
- **No audio, and no transcript, is sent anywhere.** The transcript is ordinary user text, and the conversation provider rules apply to it once the user presses Send. If the user has opted into an OpenAI-compatible endpoint, the *text* they send goes there like typed text. The consent sheet says so.
- Logs record only durations, the outcome (final, cancelled, timed out or denied) and the engine kind. No transcript text and no audio statistics beyond duration are logged.

**Other modes.**

| Situation | Push-to-talk | Spoken replies |
|---|---|---|
| Quiet mode | Allowed: the user started it. The listening pose is subdued. | Muted (proposal) |
| Calm mode | Allowed; no body actions | Allowed; mouth only |
| Paused or hidden | Unavailable. If paused while listening, the microphone closes at once and the audio is discarded. | Stops |
| Being dragged | The microphone closes and the audio is discarded | Stops |
| Camera on | Independent. Moyena's badges show both. Engine choice follows the model slot. | Independent |
| A reply is streaming | Pressing Hold to talk cancels it, the same as typing a new message | Not yet speaking (speech starts after validation) |
| Screen locked or computer asleep | The microphone closes. macOS may also stop delivering audio. | Stops |
| Conversation provider Off | Button still works; replies are predefined and labelled | Predefined replies may be spoken |
| Conversation turned off entirely | Button hidden | Off |

## 11. Risks

| Risk | Mitigation |
|---|---|
| Microphone stuck open (lost release event, crash in a helper) | 30 s cap. Watchdog on focus loss. The helper process exits when its parent does. Moyena's badge follows the real audio-engine state. |
| User doesn't realise the microphone is on | Three indicators, one of them from macOS. Hold-only, never a toggle. |
| The green camera dot hides the orange microphone dot | Moyena's own badge (section 5) |
| Moyena transcribes its own voice | The microphone never opens while speech plays |
| Spoken replies overheard in a shared space | Off by default; one click to stop; muted in quiet mode |
| Permission attributed to Terminal during development | Explained in the sheet and README. The packaged app has its own entry. |
| Bluetooth headsets switching to a lower-quality audio profile while the microphone is open | Commonly reported macOS behaviour **(unverified here)**. It lasts only while the button is held. Noted in the help text. |
| Speech asset download (Apple) or model download (whisper, Kokoro) | Explicit, with a size disclosure. Never in the background. |
| Misrecognised text sent by mistake | Auto-send off. The user always sees and can edit the text first. |
| GPL dependency pulled in by a TTS option | Licence check before any non-system voice is proposed for approval |
| Scope creep towards always listening | This document is the scope. Any wake word, voice activity trigger, barge-in or background mode needs a new design and approval. |
| A Swift helper process is a new artefact to sign and ship | Measured and reviewed in its own step. Fallback to `SFSpeechRecognizer` through PyObjC. |

## 12. Approvals needed before any microphone or speech code

1. The architect approves this proposal, including "hold only, no auto-send, no global hotkey, no barge-in, no speech for unsolicited moments".
2. Rimo approves push-to-talk and spoken replies as features, and their defaults (both off).
3. Whether quiet mode mutes spoken replies.
4. A choice of STT engine after a measurement spike on Rimo's Mac (`SpeechTranscriber` helper against `SFSpeechRecognizer` on-device against whisper.cpp `base.en`), measuring:
   - accuracy on a short scripted set Rimo reads;
   - release-to-text latency;
   - memory with the camera on and off.
5. A TTS check on the same Mac: `AVSpeechSynthesizer` voice quality, marker timing for mouth sync, stop latency, memory.
6. Approval of the user-facing texts:
   - the explanation sheet;
   - the `NSMicrophoneUsageDescription` string (and `NSSpeechRecognitionUsageDescription` if needed);
   - the denied-access message.
7. Approval of any new dependency or helper: PyObjC Speech and AVFoundation bindings, a Swift helper, `whisper.cpp` bindings, or a TTS package.
8. The privacy test additions:
   - no file writes in the speech module;
   - no network in the speech module;
   - the audio engine stopped in every exit path, covered by tests that pause, hide, drag, quit and crash the helper while listening;
   - speech output stopped in every exit path.
9. Typed conversation (5C.1 and the on-device provider) shipped and judged useful first. Voice on top of a conversation nobody uses would add risk for nothing.

## Sources

All accessed 9 December 2026.

- Apple speech recognition: [WWDC25 session 277](https://developer.apple.com/videos/play/wwdc2025/277/?time=321), [SpeechAnalyzer](https://developer.apple.com/documentation/speech/speechanalyzer.md), [requiresOnDeviceRecognition](https://developer.apple.com/documentation/speech/sfspeechrecognitionrequest/requiresondevicerecognition.md)
- Apple speech synthesis: [AVSpeechSynthesizer](https://developer.apple.com/documentation/avfaudio/avspeechsynthesizer.md)
- Apple privacy indicators: [Control Centre](https://support.apple.com/en-au/guide/mac-help/mchl50f94f8f)
- Benchmarks: [GIGAZINE SpeechAnalyzer benchmark](https://www.gigazine.net/gsc_news/en/20260714-apple-speech-analyzer-benchmark/), [Moonshine paper](https://arxiv.org/abs/2410.15608)
- Libraries: [PyObjC changelog](https://pyobjc.readthedocs.io/en/latest/changelog.html), [whisper.cpp](https://github.com/ggml-org/whisper.cpp), [Moonshine](https://github.com/usefulsensors/moonshine), [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M), [piper1-gpl README](https://raw.githubusercontent.com/OHF-Voice/piper1-gpl/main/README.md), [espeak-ng](https://github.com/espeak-ng/espeak-ng/)

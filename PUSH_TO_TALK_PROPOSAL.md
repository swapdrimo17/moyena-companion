# Proposal: optional push-to-talk

Status: proposal only, separate from the conversation design ([CONVERSATION_ARCHITECTURE.md](CONVERSATION_ARCHITECTURE.md)). Moyena does not use the microphone, and no microphone code, permission string or speech dependency gets added until the approvals in section 9 are given. Typed conversation (5C.1–5C.2) has to ship and be judged first.

Research date: 9 December 2026. Anything I could not confirm is marked **(unverified)**.

## 1. What it is, and what it is not

**Push-to-talk:** the user holds a button and speaks. When they release it, the audio is transcribed on the Mac. The text goes into the chat box, exactly as if typed, and the user sends it.

It is **not**:

- always listening;
- a wake word;
- voice activity detection that starts recording by itself;
- background listening while the chat window is closed;
- cloud speech recognition;
- recording;
- voice identification;
- emotion or tone detection;
- spoken replies (text-to-speech is a separate question, and not proposed here).

## 2. Interaction

| Step | Behaviour |
|---|---|
| Start | Press and hold the **Hold to talk** button in the chat window, or hold Space while the chat window has focus and the text box is empty. There is no global hotkey: a system-wide key would need a global event monitor, which the conversation design forbids. |
| While held | The microphone is open. Three indicators show it (section 4). Volatile transcript text appears greyed in the box. |
| Release | The microphone closes at once. Recognition is finalised. The text appears in the box for editing. **Nothing is sent automatically.** An auto-send option could come later and would be off by default. |
| Limits | 30 s maximum hold, then the microphone closes and a note appears. It also closes if the chat window loses focus, the app is paused or hidden, the character is dragged, or the button's release event is lost. A watchdog closes it if no key or mouse-up arrives within the limit. |
| Cancel | Esc while holding, or dragging the pointer off the button before release: the audio is discarded and no text is produced. |

The character shows a "listening" pose (the 5A `curious` expression) while the button is held, through the same `CONVERSING` state, phase LISTENING. Ambient behaviours still yield to it as they do for any INTERACTING-mode state.

## 3. Permission flow (macOS)

1. Moyena never asks for microphone permission at launch or ahead of time. It asks on the **first press** of Hold to talk, after a one-time sheet that explains:
   - what will happen;
   - that audio stays on the Mac;
   - that audio is never saved;
   - how to turn the feature off.
2. The packaged app needs `NSMicrophoneUsageDescription` in its Info.plist. macOS shows that text in the system prompt. Without the key, a bundled app can't get microphone access at all **(unverified for this PyInstaller setup; standard macOS behaviour for bundled apps)**.
3. When Moyena runs from Terminal with `uv run`, macOS attributes the request to the terminal app. This is the same as the camera behaviour already documented in the README. The setting then covers everything run from that terminal, so the sheet says so.
4. If the user denies access, the button shows "Microphone access denied" with the path to System Settings, Privacy & Security, Microphone. Moyena doesn't ask again on its own.
5. Push-to-talk has its own setting, **off by default**, separate from the camera and the conversation provider. Turning it off removes the button. It can't change the system permission, so the settings text explains how to revoke it in System Settings.

If Apple's speech framework is used (section 5), it may also need speech-recognition authorisation (`NSSpeechRecognitionUsageDescription`). The WWDC25 session shows an `isAuthorized()` check before recording ([WWDC25 session 277](https://developer.apple.com/videos/play/wwdc2025/277/?time=321)). Whether `SpeechTranscriber` itself needs a separate speech-recognition prompt is **(unverified)**.

## 4. Indicators

| Indicator | Where | Notes |
|---|---|---|
| macOS microphone dot (orange) | menu bar, by the Control Centre icon | Shown by macOS while the microphone is in use; Moyena can't hide it. Apple notes that only one privacy dot shows at a time, so the **green camera dot can hide the orange microphone dot** ([Apple: Control Centre](https://support.apple.com/en-au/guide/mac-help/mchl50f94f8f)). |
| Moyena's own microphone badge | on the character | Needed because of the dot rule above. Shown while the microphone is open, alongside the green camera badge when both are on. Driven by the audio engine's actual running state, not by the button state. |
| Button state | chat window | "Listening… release to stop", with a level meter. The meter is computed from the buffer in memory. |

Control Centre lists which app is using the microphone ([same page](https://support.apple.com/en-au/guide/mac-help/mchl50f94f8f)). That listing is the user's independent check.

## 5. On-device speech-to-text options

| Option | Size and memory | Accuracy and speed | Licence and fit | Against |
|---|---|---|---|---|
| **Apple `SpeechAnalyzer` / `SpeechTranscriber`** (macOS 26+) | Model assets are downloaded through `AssetInventory`. Apple says the model runs outside the app's memory space and adds nothing to app size or run-time memory ([WWDC25 session 277](https://developer.apple.com/videos/play/wwdc2025/277/?time=321)). | One English LibriSpeech test: word error rate 2.12 % clean and 4.56 % noisy, about 3 times faster than Whisper Small, on an M2 Pro ([GIGAZINE, July 2026](https://www.gigazine.net/gsc_news/en/20260714-apple-speech-analyzer-benchmark/)). Volatile results arrive while speaking. | System framework, nothing to bundle | A Swift async API. Calling it from Python would need either PyObjC support for the new API **(unverified)** or a small signed Swift helper, which is a new build artefact. Limited to the languages Apple lists. Asset download on first use. |
| **Apple `SFSpeechRecognizer`**, on-device | System | Word error rate 9.02 % clean and 16.25 % noisy in the same test | System framework; older API | Clearly worse than the replacement. On-device mode must be forced (`requiresOnDeviceRecognition`) so audio never goes to Apple's servers. |
| **whisper.cpp** `tiny` / `base` / `small` | 75 MiB / 142 MiB / 466 MiB on disk; about 273 / 388 / 852 MB in memory ([README](https://github.com/ggml-org/whisper.cpp)) | Same test: tiny 7.88 %, base 5.42 %, small 3.74 % word error rate. Metal on Apple Silicon; a Core ML encoder is "more than x3 faster" than CPU ([README](https://github.com/ggml-org/whisper.cpp)). | MIT. Multilingual models available. Same pin-and-hash model handling as the face model. | Adds a native dependency and 0.3–0.9 GB while loaded. With the camera and a language model also loaded, that's too much for 8 GB. |
| **Moonshine** | "Tiny" models; about 5 times less compute than Whisper tiny.en for a 10 s clip at no worse word error rate ([paper](https://arxiv.org/abs/2410.15608)) | Built for live, low-latency use ([repo](https://github.com/usefulsensors/moonshine)) | MIT for streaming models and English; the legacy non-English models use a non-commercial licence ([repo](https://github.com/usefulsensors/moonshine)) | Memory on macOS and Python packaging size **(unverified)** |

**Recommendation:**

1. **Apple `SpeechTranscriber`.** It has the best accuracy in the test I found, and its memory sits outside Moyena's process, which matters most on this Mac. It runs on macOS 26, which Rimo's Mac already has.
2. **whisper.cpp `base.en`** as the fallback where Apple's assets or languages are unavailable, and only with the camera off or the language model unloaded.
3. Moonshine is worth a measurement if 1 and 2 disappoint.

**Latency target:** 1.0 s or less from release to final text for an utterance of 10 s or less. Volatile text shows while the user speaks.

**Memory budget:**

- Apple STT: 0 MB in Moyena's process, plus a system-wide increase of 300 MB or less while it runs, measured as swap and pressure.
- whisper.cpp: 400 MB or less, loaded only while the button is held and unloaded 30 s after release.
- Never loaded at the same time as tier A of the language model (see the conversation design, section 11).

## 6. Audio retention

- Audio goes only into a bounded in-memory buffer: 30 s at 16 kHz mono, about 1 MB as 16-bit samples. It is handed to the recogniser, then zeroed and dropped when recognition ends or is cancelled.
- **No audio is ever written to disk:** no temporary files, no caches, no debug recordings, and no flag to turn this on. A test checks that the speech module never opens a file for writing.
- **No audio, and no transcript, is sent anywhere.** The transcript is ordinary user text, and the conversation provider rules apply to it once the user presses Send. If the user has opted into a cloud provider, the *text* they send goes to that provider like typed text. The consent sheet says so.
- Logs record only durations, the outcome (final, cancelled, timed out or denied) and the recogniser kind. No transcript text and no audio statistics beyond duration are logged.

## 7. Interaction with other modes

| Situation | Push-to-talk |
|---|---|
| Quiet mode | Allowed: the user started it. The listening pose is subdued. |
| Calm mode | Allowed; no body actions |
| Paused | Unavailable. If paused while listening, the microphone closes at once and the audio is discarded. |
| Hidden | Unavailable; same as paused |
| Being dragged | The microphone closes and the audio is discarded |
| Camera on | Independent. Moyena's own badges show both. The STT engine choice follows the memory rules in section 5. |
| A reply is streaming | Pressing Hold to talk cancels the current reply, the same as typing a new message |
| Screen locked or computer asleep | The microphone closes. macOS may also stop delivering audio. |
| Conversation provider "Off" | The button is hidden |

## 8. Risks

| Risk | Mitigation |
|---|---|
| Microphone stuck open (lost release event, crash in a helper) | 30 s cap. Watchdog on focus loss. The helper process exits when its parent does. Moyena's badge follows the real audio-engine state. |
| User doesn't realise the microphone is on | Three indicators, one of them from macOS. Hold-only, never a toggle. |
| The green camera dot hides the orange microphone dot | Moyena's own badge (section 4) |
| Permission attributed to Terminal during development | Explained in the sheet and README. The packaged app has its own entry. |
| Bluetooth headsets switching to a lower-quality audio profile while the microphone is open | Commonly reported macOS behaviour **(unverified here)**. It lasts only while the button is held. Noted in the help text. |
| Speech asset download (Apple) or model download (whisper) | Explicit, with a size disclosure. Never in the background. |
| Misrecognised text sent by mistake | Auto-send off. The user always sees and can edit the text first. |
| Scope creep towards always listening | This document is the scope. Any wake word, voice activity trigger or background mode needs a new design and approval. |
| A Swift helper process is a new artefact to sign and ship | Measured and reviewed in its own step. Fallback to whisper.cpp in Python. |

## 9. Approvals needed before any microphone code

1. The architect approves this proposal, including the "hold only, no auto-send, no global hotkey" rules.
2. Rimo approves push-to-talk as a feature at all, and its default (off).
3. A choice of STT engine after a measurement spike on Rimo's Mac (Apple `SpeechTranscriber` against whisper.cpp `base.en`), measuring:
   - accuracy on a short scripted set Rimo reads;
   - release-to-text latency;
   - memory with the camera on and off.
4. Approval of the user-facing texts:
   - the explanation sheet;
   - the `NSMicrophoneUsageDescription` string;
   - the denied-access message.
5. Approval of any new dependency or helper: PyObjC Speech bindings, a Swift helper, or `whisper.cpp` bindings.
6. The privacy test additions:
   - no file writes in the speech module;
   - no network in the speech module;
   - the audio engine stopped in every exit path, covered by tests that pause, hide, drag, quit and crash the helper while listening.
7. Typed conversation (5C.1 and the on-device provider) shipped and judged useful first. Voice on top of a conversation nobody uses would add risk for nothing.

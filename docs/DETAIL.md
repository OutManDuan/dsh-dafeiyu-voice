# Dafeiyu voice wake word

A Host-only local voice wake-word bundle for DeepSeek Harness (DSH) Desktop. Say “大肥鱼” to open a dialogue; finish each utterance with **over / OVER** so the assistant can reply; say **“退下吧”** to end the whole dialogue and leave only wake-word listening active. It adds no DSH page; a small desktop mascot shows the current voice phase.

## What it does

- **Hands-free wake word**: While DSH Desktop is running, a local KWS model listens in the background for “大肥鱼”.
- **End each utterance with over**: After waking, you can speak several utterances. Each one ends with over or OVER; the question is sent only after that terminator is heard. Nothing is submitted without over.
- **Continuous dialogue**: After a reply has been played, simply say the next utterance (ending with over) — no need to repeat “大肥鱼”.
- **One-step option**: You can also wake and ask in one sentence, e.g. “大肥鱼, what is the weather today, over.”
- **“退下吧” interrupts anything**: Whether the assistant is waiting for you, DSH is generating a reply, or the reply is already being synthesized or spoken, saying “退下吧” immediately stops the wait/playback, plays the low tone and returns to wake-word-only standby. No over is needed; only a new “大肥鱼” starts a dialogue again.
- **Automatic dismissal**: About 30 seconds without new speech also ends the dialogue and returns to wake-word-only standby (configurable).
- **Short voice, full text**: The detailed reply stays untouched in the session transcript (Markdown, lists, tables, and code are preserved); the voice reads only the first **one or two summary sentences**, at most about 120 characters by default. Every reply leads with a self-contained summary paragraph, then expands into the details.
- **Dedicated voice session**: Questions go to the DSH session “大肥鱼 · 语音助手”, created or reused automatically by default. An existing session can be selected instead.
- **Spoken replies**: By default only the first 1–2 summary sentences are read, via DSH `textToSpeech`; if unavailable, Windows Chinese SAPI is used. With `conciseReplies: false`, the full-read chain `readAloud → textToSpeech → SAPI` is used again.
- **Desktop mascot**: Plays seven transparent mini-animations of the DeepSeek whale-girl “blue-haired little maid” (dsh-pet / aboutme-pets), one per phase: idle breathing, looking around, thinking bubbles, happy hop with hearts, big stretch, slumped sigh with sweat, and a nap. It is not redrawn and has no white background/fringe. It keeps one small white status pill (about 126×39, no dot) with dark bold text overlapping only the bottom quarter of the character, plus a state-coloured border and halo; the window is 196×136 DIP with a character about 118 DIP. It is draggable, remembers its position, and has a right-click reset to the bottom-right corner.
- **Local recognition**: Wake-word detection and SenseVoice transcription run offline on this machine.
- **Follows DSH**: Listening stops when the plugin is disabled or DSH exits; the bundle does not run as a separate persistent service.

## How to use it

### Confirm and toggle

1. Open the **Plugins** page in DSH Desktop, find “Dafeiyu voice wake word”, and make sure it is enabled.
2. While enabled, the plugin listens in the background. Disable it to stop listening.
3. The first model load takes about 3–10 seconds and ends with a soft readiness tone; wait for it (or about 10 seconds after startup) before speaking.

### One-step

Say at a normal volume:

> 大肥鱼，今天天气怎么样，**over**.

A short confirmation tone follows; the assistant then replies and the reply is spoken.

### Continuous dialogue (recommended)

1. Say “**大肥鱼**” and wait for the prompt tone.
2. Say “今天天气怎么样，**over**。” and wait for the confirmation tone and the reply.
3. After the reply finishes, say “那明天呢，**over**。” directly — no wake word needed.
4. To stop, say “**退下吧**” (optionally with over). After a low tone the plugin stops treating your speech as commands; say “大肥鱼” to start again.

Rules:

- **Only the short summary is spoken**: The full detailed answer is displayed in the “大肥鱼 · 语音助手” session; audio reads just the first 1–2 sentence paragraph (at most about 120 characters by default). Read the session text for the complete answer.
- **Only a trailing over counts** (case-insensitive). If you say “大肥鱼，今天天气怎么样。” without over, nothing is submitted; the content is kept in the current dialogue, and saying “over” submits it.
- **Pauses are allowed**, but about 30 seconds without new speech dismisses the dialogue automatically. A single utterance may accumulate up to 45 seconds; exceeding that prompts you to repeat it.
- **“退下吧” interrupts at any time**: Say it while waiting, while DSH is generating the reply, or while the reply is being synthesized/spoken — no over is needed and no need to wait for the reply to finish. Hearing those three characters anywhere in an utterance immediately cancels the request/playback and dismisses; the one exception is a reply whose own spoken text contains “退下吧”, where keyword hits are ignored for that playback to avoid self-echo. After dismissal, only “大肥鱼” wakes the assistant again.
- **One question at a time**: Ordinary microphone capture is paused during processing and playback. Say “退下吧” at any time to abort.

### Desktop mascot

When the plugin is enabled, a small mascot appears at the bottom-right of the primary screen (enabled by default):

- **待命中 / Idle** (blue-grey halo): plays “待机呼吸休闲” (idle breathing); not working, only waiting for the wake phrase — `state=listening`.
- **等待中 / Waiting** (cyan halo): plays “东张西望” (looking around); the dialogue is awake and listening for your utterance / trailing `over` — `state=active`.
- **工作中 / Working** (amber halo): plays “工作状态-思考冒泡” (thinking bubbles); the question is submitted and DSH is generating the reply — `state=processing`.
- **回复中 / Replying** (green halo): plays “点击回应-开心跃动” (happy hop with little hearts); the reply is being synthesized/spoken — `state=speaking`.
- **启动中 / Starting** (purple): plays “超大伸懒腰” (big stretch); **出错了 / Error** (red): plays “工作状态-垂头叹气冒汗” (slump, ✖ and sweat); **已暂停 / Paused** (grey): plays “原地小憩沉眠” (nap).
- The animations are 144 px transparent frame strips at 12 fps: 60 frames (5 s loop) for each state except error, which is 30 frames (2.5 s loop). Only the animated character and one floating status pill are shown — no top bubble. The pill is white with dark bold text (main title 13 / note 9.5, avoiding the blurry 8.5 px translucent white text of the previous version), a 1 px state-coloured border, and no dot; it is about 126×39 and auto-sized to the text. It overlaps only the bottom quarter of the character (measured about 30/118 px, ~25%); the window is 196×136 DIP with a character about 118 DIP. Drag the mascot to move it; the position is saved in `runtime/pet-position.json`. Right-click it →「回到右下角」to reset. Set `desktopPet: false` to hide it; it closes automatically when the plugin is disabled. State changes are logged in `runtime/pet.log`.
- Attribution and terms: the animation series comes from [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet) (converted to transparent WebP spritesheets by [hunmer/aboutme-pets](https://github.com/hunmer/aboutme-pets)); see `pet/assets/sheets/README.md`. The material is non-commercial and requires upstream attribution for public derivatives; the “溟月 / whale-girl” character design is CC BY-NC-SA 4.0 and is not covered by this project's MIT licence.

## Defaults and configuration

By default, listening is enabled, the wake phrase is “大肥鱼”, the session title is “大肥鱼 · 语音助手”, that session is created or reused automatically, and the final reply is played aloud. Advanced users can override these keys in the DSH plugin configuration (the profile's `cordis.patch.yml`); the defaults work without changes.

| Key | Default | Description |
| --- | --- | --- |
| `enabled` | `true` | Whether listening is enabled. Set to `false` to skip starting speech wake-up; the whole plugin can also be disabled on the Plugins page. |
| `keyword` | `"大肥鱼"` | Wake phrase text. Only Chinese is currently supported (spaces are allowed). After changing it, use the new phrase to wake the assistant. |
| `inputDevice` | unset | Optional. Microphone input device index or name fragment. Uses the system default input when unset. |
| `outputDevice` | unset | Optional. Output device index or name fragment for tones and spoken replies. Uses the system default output when unset. |
| `sessionId` | unset | Optional. Existing DSH session ID to use. When unset, the dedicated “大肥鱼 · 语音助手” session is created or reused automatically. |
| `workspacePath` | unset | Optional. Workspace directory that owns the voice session. Defaults to DSH's current first workspace. |
| `sessionTitle` | `"大肥鱼 · 语音助手"` | Title used when the dedicated session is created or reused. |
| `replyTimeoutMs` | `180000` | Maximum wait for the final reply, in milliseconds (180 seconds by default). |
| `overSilence` | `0.7` | Seconds of silence after speech before the helper checks for a trailing over, in seconds. |
| `sessionIdleTimeout` | `30` | Seconds without new speech before an active dialogue dismisses itself and returns to wake-word standby. |
| `maxUtteranceSeconds` | `45` | Maximum accumulated seconds for one utterance (up to over); exceeding it asks you to repeat. |
| `agentPreset` | unset | Optional. Agent preset for the voice session. |
| `speakReplies` | `true` | Whether to speak the final reply. Set to `false` to leave replies as session text without playing them aloud. |
| `conciseReplies` | `true` | Whether to speak only the concise summary. Default `true`: show the full reply but read only the opening 1–2 sentences. Set to `false` to read the entire reply (not recommended; slow). |
| `voiceSummaryMaxChars` | `120` | Maximum characters in the spoken summary (30–500); still at most two sentences. |
| `desktopPet` | `true` | Whether to show the desktop status mascot. Set to `false` to keep only the voice features. |
| `petScale` | `1` | Mascot scale from 0.6 to 2.0. |
| `petX` / `petY` | unset | Optional initial top-left coordinates (WPF device-independent pixels); both must be set to take effect. Otherwise the last dragged position is restored, or the bottom-right corner is used. |

## Privacy and resources

- **Recognition stays on this machine**: Wake-word detection, over/“退下吧” checks, and transcription use the bundled local models (about 233 MB total, under `models/`). Runtime dependencies live in `.venv/`.
- **No audio upload**: The plugin does not upload microphone audio to third parties. The local models only pass recognized text to the DSH session on this machine. How that session then reaches a model depends on the existing DSH configuration and account state. If DSH read-aloud uses cloud synthesis under its own settings, it handles the reply text to be spoken, not microphone recordings; the Windows SAPI fallback synthesizes locally.
- **Runtime resources**: Models are loaded, the microphone is listened to, and the output device is used only while DSH Desktop is running and the plugin is enabled.
- **Desktop mascot**: Runs locally in Windows PowerShell 5.1 + WPF. It only reads `runtime/status.json` and the bundled local transparent animation frames (`pet/assets/states`); it does not access the network, screen contents, or keyboard input. The animations come from the public dsh-pet / aboutme-pets blue-haired little maid transparent series and are not redrawn; see `pet/assets/sheets/README.md` for attribution and terms.
- **Session history**: Questions submitted with over and final replies appear as ordinary content in “大肥鱼 · 语音助手”; draft utterances without over and dismiss commands are not sent to the assistant.

## Known limitations

- **DSH must stay running**: Listening happens only while DSH Desktop is open and the plugin is enabled. It stops when DSH exits.
- **Microphone and permission required**: A working input device and Windows microphone access are required; playback also needs a working output device. If another program holds the microphone exclusively, capture may be unavailable.
- **First load takes time**: Initial model loading takes roughly 3–10 seconds, so speech may not be handled before the helper is ready.
- **Recognition has limits**: The terminator “over” is an English word; accent, background noise, microphone quality, and enunciation matter. If over is never recognized, the dialogue waits or eventually times out. Say it clearly, possibly as a separate final word. While engaged, the dismiss phrase triggers whenever it appears in recognized speech (including from other people); if the reply's own spoken text contains it, keyword monitoring is muted for that playback; very loud playback that masks the user's voice can still miss it.
- **Interface scope**: This Host-only bundle has no DSH page or panel; the desktop mascot is a separate transparent topmost window. Exclusive full-screen games or some full-screen apps can cover it. With multiple monitors it initially appears at the bottom-right of the primary screen.

## Troubleshooting

- **No response**: Check the pinned “大肥鱼 · 语音助手” session in the sidebar. If no new message appears, the wake phrase may not have been heard or recognized; move closer and try again at normal volume. After starting DSH or enabling the plugin, wait for the soft readiness tone.
- **Question spoken but no reply**: Check that you ended with over; try saying “over” by itself clearly. If about 30 seconds have passed, the dialogue auto-dismissed — say “大肥鱼” again.
- **Wrong transcription**: The dedicated session shows the submitted text. Wake the assistant again and repeat the question.
- **The spoken reply seems short**: That is expected — the complete answer stays in the session text and only the first 1–2 summary sentences are spoken. `runtime/status.json` → `lastSpokenText` shows exactly what was read; increase `voiceSummaryMaxChars` if you want a slightly longer summary (still capped at two sentences).
- **No sound or diagnostics**: From the DSH workspace root, run `powershell -NoProfile -ExecutionPolicy Bypass -File dafeiyu-voice\tools\status.ps1`, or read `dafeiyu-voice\runtime\status.json` and `events.jsonl`. `state=active` means the dialogue is waiting for an over-terminated utterance; `state=listening` means only “大肥鱼” is being watched. `lastSpeakEngine` reports `readAloud`, `textToSpeech`, or `sapi`; `lastError` / `detail` explain failures.
- **The mascot is missing**: Check that `desktopPet` is not `false` and the plugin is enabled; inspect `runtime/pet.log` for startup errors. If it was dragged somewhere unreachable, delete `runtime/pet-position.json` and re-enable the plugin, or right-click it →「回到右下角」when visible. Exclusive full-screen apps can cover topmost windows; return to the desktop to see it.
- **End the dialogue now**: While waiting, processing, or replying, say “退下吧” at any time (with or without over). It stops the current action immediately and returns to standby; after that ordinary speech is already ignored.

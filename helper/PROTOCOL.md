# voice_helper 协议与实现说明

`helper/voice_helper.py` 是本地 Python 语音子进程；`helper/audio_core.py` 提供纯函数（唤醒音节匹配、`over` 结束词/“退下吧”解析、文本清理、重采样、RMS、提示音）。helper 不访问网络，不读写 DSH 插件的 runtime 文件（`status.json` / `events.jsonl` / `bridge.log` 均由插件负责）。

## 环境与启动

- Python 环境：`dafeiyu-voice\.venv`（由 `tools/setup.ps1` 创建，含 numpy、sounddevice、sherpa-onnx 2.0.4、pypinyin）。
- **默认用 `.venv/pyvenv.cfg` 中记录的基础 Python 启动 helper**（`lib/config.js` 自动探测，`pythonPath` 可覆盖）：helper 启动时会自动把 `..\.venv\Lib\site-packages` 加入 `sys.path`，不需要激活 venv 或改 `PYTHONPATH`。这样在 Windows 工作区带 Low 完整性标签时，可避免 `.venv\Scripts\python.exe` 继承 Low 标签而无法调用 Windows SAPI `say`；Low 模式下 `speak` PCM 与监听仍正常，`say` 会非致命失败。手动启动示例：`.venv\Scripts\python.exe helper\voice_helper.py --models-dir models`（普通环境）；受限环境改用 `pythonPath` 指向的基础 Python 或 `DAFEIYU_PYTHON`。
- 设备：默认系统输入/输出；可由 `--input-device` / `--output-device` 覆盖。`tools/status.ps1` 与 `runtime/status.json` 会显示实际选中的设备。
- 模型：`models/kws-wenetspeech/`（KWS）与 `models/sensevoice-int8/`（SenseVoice int8）。`models/kws-wenetspeech/keywords.txt` 为无 BOM UTF-8：`d à f éi y ú @大肥鱼\n`。
- 启动时先加载模型、打开输入流、校准底噪；在开始 KWS 监听并发出 `ready` **之前**播放 0.12 s 轻就绪音（`--no-playback` 跳过）。因此听到就绪音后就可以说话。
- stdout 只用于 NDJSON 协议输出；启动时 fd 1 被重定向到 stderr，原生库日志不会污染协议。

### CLI 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--models-dir` | 脚本上级的 `models` | 模型根目录 |
| `--keyword` | `大肥鱼` | 唤醒词（仅中文、可含空格；拼音单元必须存在于 KWS `tokens.txt`） |
| `--input-device` | 系统默认 | 输入设备索引或名称片段 |
| `--output-device` | 系统默认 | 输出设备索引或名称片段 |
| `--no-playback` | 关 | 跳过所有实际音频输出/SAPI 合成与提示音，但仍发协议事件与 `speak_done` |
| `--debug` | 关 | 详细日志写 stderr（或环境变量 `DAFEIYU_VOICE_DEBUG=1`） |
| `--kws-threshold` | `0.18` | KWS 唤醒阈值；命中后还会经 SenseVoice 校验 |
| `--over-silence` | `0.7` | 一段话后连续静音多少秒做一次 ASR 检查（检查末尾是否 over） |
| `--session-idle-timeout` | `30` | 对话模式中无新语音多少秒后自动退下 |
| `--max-utterance-seconds` | `45` | 单段发言（到 over 为止）累计音频上限 |

## 通信：NDJSON（UTF-8，一行一个 JSON 对象）

- stdin：插件 → helper 指令；stdout：helper → 插件事件（每条 flush）。日志、异常、原生库输出全部在 stderr。
- stdin EOF 等同于优雅关闭。

### helper → 插件 事件

| type | 示例 payload | 说明 |
|---|---|---|
| `ready` | `{"type":"ready","input_device":"麦克风 ... (index 1)","output_device":"扬声器 ... (index 5)","wake":"大肥鱼"}` | 模型加载、输入流启动、噪声校准完成且就绪音结束后发一次；此时开始被动 KWS 监听 |
| `status` | `{"type":"status","state":"listening","detail":"ready"}` | 可选状态提示；`state` ∈ `listening`（被动等唤醒）/ `awake`（唤醒词命中后收集）/ `session`（对话中，等带 over 的发言）/ `muted` / `processing` / `speaking` |
| `wake` | `{"type":"wake","mode":"session"}` 或 `{"type":"wake","mode":"one_shot"}` | 唤醒词经 ASR 校验成功。`session`：纯唤醒、只说了部分内容未带 over、或空 over；`one_shot`：唤醒+内容+over 在同一段，随后立即发 `query(mode="one_shot")` |
| `query` | `{"type":"query","text":"今天天气怎么样？","raw":"大肥鱼今天天气怎么样？over.","mode":"one_shot"}` | **只在听到末尾 over/OVER 后发**。`text` 是去掉唤醒词、over 和多余标点后的最终问题；`raw` 是完整 ASR 原文；`mode` 为 `one_shot`（唤醒后一次说完）或 `followup`（对话模式中的一段，含补说 over 的累计内容）。发出后进入 `processing`；普通语音收集暂停，但**全局“退下吧”打断监听仍开启** |
| `sleep` | `{"type":"sleep","reason":"dismissed"}` | 本次对话结束。`dismissed`：全局打断监听在任意已唤醒阶段（等待、处理中、播报中）确认听到“退下吧”；或普通会话检查点确认完整退下指令；`idle_timeout`：静默超时自动退下。发出前已停止正在进行的播报/播报等待，发出后 helper 处于只等“大肥鱼”的被动监听（同时会发 `status listening detail=sleep`）。**不会发 query**。被打断的 `speak`/`say` 不再发 `speak_done`，插件必须取消对应等待 |
| `speak_done` | `{"type":"speak_done","id":"utt-1"}` | 对应播报已结束（成功或失败后用于解除等待，见下） |
| `error` | `{"type":"error","message":"empty_utterance: over 前没有识别到内容，请重新说","fatal":false}` | 非致命：空 over、无 over 超过 45 s、ASR 失败、非法指令、播报失败等；致命：模型/启动错误，随后进程退出 |

常见 `status.detail`：`ready`、`keyword_detected`、`prompt_tone`、`waiting_for_over`、`listen_session`、`query_one_shot`、`query_followup`、`awaiting_listen`、`sleep`、`speak id=...`、`say id=...`、`mute` 的 reason 等。

### 插件 → helper 指令

| type | 字段 | 行为 |
|---|---|---|
| `speak` | `id`（非空字符串）、`pcm`（base64 s16le 单声道 PCM）、`sample_rate`（8000..96000 整数，默认 24000）、`spoken_text`（可选字符串） | 立刻进入 `speaking`；普通语音收集暂停，但全局“退下吧”打断监听继续。PCM 转 float32/int16 经 sounddevice 播放；播完发对应 `speak_done`。空 PCM 合法（立即完成）。输出设备不接受采样率时自动重采样到设备默认采样率重试。`spoken_text` 是本次朗读文本，仅用于自回声保护：若其中含“退下吧”，本次播报期间忽略关键词命中（避免朗读到该词时把自己退下）；不含时用户可在播报中随时用“退下吧”打断 |
| `say` | `id`、`text`（非空字符串）、`voice`（默认 `zh-CN`） | 离线兜底：把文本写入临时 UTF-8 文件，由固定 PowerShell 脚本通过环境变量路径读取，用 `System.Speech` 合成 WAV 后播放，完成发 `speak_done`。用户文本不拼入命令行。失败发非致命 `error`（`say_failed:`）并仍发对应 `speak_done(id)`。`--no-playback` 下跳过合成与播放但仍发 `speak_done`。 |
| `mute` | `reason`（可选字符串） | 清空采集缓冲，取消当前端点收集，状态 `muted`；普通语音被忽略，但全局“退下吧”打断监听仍开启，不会打断正在进行的播报。 |
| `listen` | `mode` 可选：`"wake"`（默认）或 `"session"` | `wake`：清空缓冲并新建 KWS 流，约 180 ms settle 后回到被动等待“大肥鱼”。`session`：进入/恢复对话模式（不需要唤醒词；每段发言以 over 结束），约 180 ms settle。若正在播报，则延后到播报完成、`speak_done` 之后执行。未知 mode 发非致命 error 并按 `wake` 处理。 |
| `shutdown` | 无 | 取消播报、关闭输入流并退出（exit 0）。 |

**播报替换与状态细节：**

- 新的 `speak`/`say` 会让旧播报代数失效并取消旧播报；**只给最新请求发 `speak_done`**，被替换的旧 `id` 不会收到迟到的 `speak_done`。插件若在等待旧 `id`，应自行取消等待。
- 播报后若未收到 `listen`，helper 停在 `processing`（不误听自己的回声）；收到 `listen` 才恢复被动监听或对话模式。
- 带合法 `id` 的 `speak`/`say` 参数非法时会发非致命 `error` 并再发 `speak_done(id)`，避免插件永久等待；缺少合法 `id` 时只发 `error`。坏 JSON/未知类型只发非致命 `error`，不崩溃。

## 文本规则（`over` 与“退下吧”）

`audio_core.parse_utterance(raw, wake)` 严格执行以下顺序：

1. **末尾 over**：去掉末尾空白/标点后，检查不区分大小写的 `over`（也兼容常见音译：`欧文`、`欧弗`、`奥弗`、`欧沃`、`欧维`）。SenseVoice 常在中文和 over 间不写空格（如 `今天天气怎么样over。`），所以允许前面是中文；但如果 `over` 前紧挨着 ASCII 字母（例如 `discover`、`moreover`），不算结束词。句中的 over（如“over the river”）不会被当作结束词。
2. **可选前导唤醒词**：按无声调音节匹配开头附近的“大肥鱼/同音字”（最多约 3 个音节/token）；去掉后得到内容。
3. **清理**并判断普通会话检查点的“退下吧”：去掉空白和标点后**完全等于**以下之一才算退下指令：`退下`、`退下吧`、`先退下吧`、`你先退下吧`、`请你退下吧`、`你可以退下吧`、`好了退下吧`、`没事了退下吧`、`不用了退下吧`、`退下吧退下`。这条规则用于会话检查点的 ASR 结果；全局打断监听则只要听到三个字“退下吧”（可出现在更长的句子里）就会触发，详见下一节。“退下吧”可以在末尾带 over，也可以不带 over。
4. `had_over` 只表示检测到末尾 over；`sleep` 表示内容是退下指令。

## 全局“退下吧”打断监听

- helper 启动时额外加载一个独立的 `KeywordSpotter`，关键词为 `t uì x ià b a @退下吧`（复用同一个 KWS 模型与 tokens；`audio_core.build_keyword_line(core.DISMISS_KEYWORD)`）。
- 当处于**已唤醒/已接管**阶段（`awake`、`session`、`processing`、`muted`、`speaking` 或存在播报 job）时，每 100 ms 麦克风音频在进入普通状态机前先送入该 KWS；纯 `listening`（只等唤醒词）阶段不处理，避免日常说话误触。
- 命中后用最近 3.0 s 的 pre-roll 跑一次 SenseVoice 校验：`core.contains_dismiss_phrase(raw)`（归一化空白/标点后包含“退下吧”）或 `core.is_sleep_command(raw)` 即确认；ASR 异常时按 KWS 命中执行。校验不通过则重置 KWS 流，不打断。
- **自回声保护**：如果当前正在播报，且 job 的 `spoken_text`/`say` 文本本身含“退下吧”，本次播报中忽略关键词命中（避免回复里念到这个词时误退下）；普通回复不含这个词，监听照常，所以用户可以在播报过程中直接打断。提示音、就绪音、确认音不含语音，也不会触发。
- 确认后立即 `_go_to_sleep("dismissed", raw)`：停止当前播报 job（取消输出、清空 `speak_done` 等待——被打断的播报不发 `speak_done`）、取消待执行 `listen`、清空采集缓冲、恢复被动 `listening`，并发送 `sleep(reason="dismissed")` 与 `status listening detail=sleep`。插件收到后中止等待中的 DSH 请求/回复合成，不再补发 `listen(session)`。
- 该路径不等待 `over`，也不等待 0.7 s 尾静音；实测从开始播放“退下吧。”到收到 `sleep(dismissed)` 约 2.3 s（其中测试语音本身 1.4 s），并能在 5.0 s 回复播报中途立即打断。
- 退出/重新进入 `listening`、唤醒 KWS 命中或一次打断后会重建打断 KWS 流，避免尾音重复触发。

## 监听、over 结束与对话状态机

1. **被动 KWS**：`listening` 状态下按 1600 samples（100 ms）把 16 kHz 音频送入 `KeywordSpotter`（`keywords_score=1.0`、阈值默认 0.18、2 线程），同时维护 3.0 s pre-roll。KWS 命中后进入 `awake`：停止喂 KWS，pre-roll+后续音频继续收集；若命中后已有语音，累计 0.8 s 尾静音收尾；若命中后一直无声，约 1.0 s 后收尾；最长 12 s。
2. **唤醒校验与容错**：对收集音频跑 SenseVoice。`parse_utterance` 后若开头附近有唤醒音节，按下面的分支处理。若没有唤醒音节（例如真实口音/噪声导致 ASR 没转写出“大肥鱼”），**不再静默丢弃 KWS 命中**：KWS 是专用唤醒检测器，ASR 只用来提取一句式内容；helper 会发 `wake(mode=session)`、播放提示音并进入对话 `session`，让用户重新说带 over 的问题。stderr 会记录 `KWS hit but ASR did not confirm wake (raw=...)` 供诊断。唯一的例外是 raw 本身是“退下吧”类指令：此时说明并非有效唤醒，忽略该次命中并回到被动 `listening`。
3. **唤醒分支**：
   - 内容是退下指令 → `sleep(dismissed)`，低提示音，直接回被动 `listening`，不提交。
   - 有 over 且有内容 → 发 `wake(mode=one_shot)` → `query(mode=one_shot)` → `processing`，短确认音，等插件 `listen`。
   - 有内容但**没有 over** → 发 `wake(mode=session)`，保留已说内容进入对话 `session`（不重播提示音，也不提交）；等补齐 over。
   - 只有唤醒词，或唤醒词+over 但无内容 → 发 `wake(mode=session)`；空 over 额外发非致命 `empty_utterance`；播放 0.34 s 提示音后进入 `session`，等待第一段带 over 的发言。
4. **对话模式 `session`**：不需要再喊“大肥鱼”。按 RMS 自适应阈值做语音端点检测；说话结束后累计到 `--over-silence`（默认 0.7 s）做一次 SenseVoice 检查。**没检查到末尾 over 时不提交**：保留累计音频并继续等；下次说话后连同之前的内容一起再识别。检查期间音频线程继续缓冲，返回对话后不会丢字。
   - 检查到 over 且有内容 → `query(mode=followup)` → `processing`，短确认音，等插件 `listen`。
   - 有 over 但内容为空 → 非致命 `empty_utterance`，播放提示音，清空后重开 `session`。
   - 是退下指令（可无 over）→ `sleep(dismissed)`，低提示音，回被动 `listening`。
   - 单段累计音频到 `--max-utterance-seconds`（默认 45 s）仍无 over → 非致命 `over_timeout`，播放提示音并清空重开 `session`。
5. **自动退下**：`session` 中若超过 `--session-idle-timeout`（默认 30 s）没有语音/新指令，则 `sleep(idle_timeout)`，低提示音后回到被动 `listening`；未提交的草稿音频丢弃。下次必须重新说“大肥鱼”。
6. **插件在回复后**：发 `{"type":"listen","mode":"session"}` 继续同一对话；收到 `sleep`（包括处理中/播报中收到全局打断）后不再发送 `listen(session)`，直接回到唤醒待命。
7. **RMS 自适应阈值**：启动用约 0.4 s 静音做噪声校准（20 ms 帧 RMS 第 30 百分位，限制 0.0003..0.04），`threshold = clamp(noise_floor * 3.5, 0.003, 0.015)`；语音收集时只用明显安静的帧缓慢更新底噪。把上限压低到 0.015 可避免长时间等待后阈值漂高、漏检轻声语音。会话中开始一段新发言要求在 100 ms 块内至少 2 个 20 ms 帧超过阈值，减少孤立噪声误触。
8. **防自触发**：每次进入 `listening` 都丢弃缓冲并新建 KWS 流，settle 约 180 ms；提示音、确认音、播报期间不收集普通语音；播报结束后 `listen` 等 180 ms settle。独立的“退下吧”打断 KWS 在播报中仍工作，但只对不在 `spoken_text` 中的关键词及经 ASR 校验的命中生效。

## 提示音（全部在 `--no-playback` 下跳过）

| 时机 | 波形 | 说明 |
|---|---|---|
| 就绪 | 单音 E5 659.25 Hz，0.12 s，峰值 0.055 | 在开始 KWS 和发送 `ready` **之前同步**播放，避免盖住用户马上说的第一句 |
| 纯唤醒/空 over 后 | 双音 E5 0.14 s → A5 0.20 s，峰值 0.085 | 提示可以开始说，播放完再进入 `session`（`settle 0.20 s`） |
| 听到 over 并发出 query 后 | 单音 A5 880 Hz，0.11 s，峰值 0.060 | 非阻塞提示“已收到，正在处理”；若正式 `speak`/`say` 随即到来会取消它 |
| 退下 | 单音 G4 392 Hz，0.16 s，峰值 0.050 | 在发 `sleep` 和进入被动监听**之前同步**播放 |

## 测试

所有测试脚本与 WAV 都在 `dafeiyu-voice\tests\audio\`；音频 fixtures 在 `tests\audio\fixtures\`（`sapi_wake_weather_22k.wav` 为早期参考音频；其余由 `make_fixtures.py` 用 SAPI 生成，含 over/退下吧/无 over 场景）。测试会真实使用默认输入 index 1、输出 index 5，需要安静环境并保持系统音量；不会留下常驻进程。

```powershell
# 项目根目录下；完整套件（约 2.5 分钟，含真实扬声器→麦克风回环）
.\.venv\Scripts\python.exe -X utf8 tests\audio\run_tests.py

# 无扬声器/麦克风依赖（纯函数、离线模型、协议 --no-playback）
.\.venv\Scripts\python.exe -X utf8 tests\audio\run_tests.py --no-device

# 单项
.\.venv\Scripts\python.exe -X utf8 tests\audio\test_playback.py
.\.venv\Scripts\python.exe -X utf8 tests\audio\test_loopback.py
```

- `test_core.py`：唤醒音节、同音词、句尾拒绝、文本清理、`parse_utterance`（over 大小写、无空格、`discover` 不误判、空 over、退下吧指令）、重采样、提示音与全部单测（**12 项**）。
- `test_offline_pipeline.py`：真实 KWS/SenseVoice 的离线流水线、fixture 与 over/退下吧转写解析（**4 项**）。
- `test_protocol.py`：`--no-playback` 下 NDJSON 纯净性、参数校验、`listen`/`listen mode=session`、错误处理、EOF/shutdown（**7 项**）。
- `test_playback.py`：真实扬声器播放 PCM 与 SAPI `say`、`speak_done` 时机、新播报取消旧播报、播报中 `listen` 延后、播报中 `shutdown`（**1 项**）。
- `test_loopback.py`：真实外放→麦克风回环（**4 项**）——一句式带 over、纯唤醒→对话→over→回复→退下→自动空闲退下、空 over 重试与“大肥鱼，退下吧”、Low 集成下监听/PCM 与 `say` 优雅失败。
- 最近一次完整运行：5 组 / **28 项**全部通过（exit 0）。详见 [TEST_REPORT.md](../tests/audio/TEST_REPORT.md)。

## 已知限制

- `--keyword` 仅支持中文词语，且拼音单元需存在于 KWS `tokens.txt`，否则启动即 fatal（不影响默认“大肥鱼”）。
- over 是英语词，实测本机 Huihui 合成语音可被 SenseVoice 识别为 `over`/`Over`，也支持少量音译变体；真实人声口音/噪声下可能识别失败，此时会停在对话中或最终空闲退下。
- 没有声学回声消除（AEC）。helper 通过状态门控、settle 与对自身提示音的避开避免自触发；如果外部应用在 `listening` 或 `session` 状态大声播放含“大肥鱼”/“over”或“退下吧”的音频，仍可能被当作输入。
- 冷启动约 6–9 秒（加载 KWS 与 SenseVoice），就绪音后开始响应。
- Low 完整性下 SAPI `say` 被 Windows 拒绝；本机插件已通过 base Python 解决。`--no-playback` 仅用于测试，不会验证真实出声。

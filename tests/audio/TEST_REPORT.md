# voice_helper 实测报告（over / 退下吧 对话协议）

日期：2026-12-17（Asia/Shanghai）  
环境：Windows 64 位；Python 3.13.1；numpy 2.5.5、sounddevice 0.5.6、sherpa-onnx 2.0.4、pypinyin 0.55.0；输入设备为 Realtek 麦克风，输出设备为 Realtek 扬声器；SAPI 中文声音 `Microsoft Huihui Desktop`。  
全量日志由 `run_tests.py` 在本地生成（`test_run_latest.log` 已加入 `.gitignore`，不随仓库提交）。

## 运行命令

```powershell
# 用项目 .venv 的 Python（或任意已安装依赖的 Python）启动 runner；约 2.5 分钟，会真实占用扬声器/麦克风
.\.venv\Scripts\python.exe -X utf8 tests\audio\run_tests.py

# 无设备软件测试（core + offline + protocol --no-playback）
.\.venv\Scripts\python.exe -X utf8 tests\audio\run_tests.py --no-device
```

## 最新一次完整运行（0.4.0，21:01–21:03；日志已刷新）

```
PASS     0.9s  core 纯函数单测                     （13 tests）
PASS    11.9s  offline KWS+SenseVoice               （4 tests）
PASS    44.3s  NDJSON 协议                          （7 tests，--no-playback）
PASS    17.4s  真实播放 + SAPI say + 取消             （1 test）
PASS   118.5s  真实扬声器→麦克风回环                   （5 tests）
全部通过                                           （共 30 tests，SUITE_EXIT=0）
```

> 0.4.0 在原 28 项基础上增加 `contains_dismiss_phrase`/关键词构造纯函数测试与“处理中/播报中‘退下吧’立即打断”回环测试，共 30 项。

## 关键证据

### 1. 文本解析（纯函数，13 项）

- `大肥鱼今天天气怎么样？over.` → `had_over=True`、`content='今天天气怎么样？'`
- `大肥鱼请帮我查一下明天北京的天气over。` → `content='请帮我查一下明天北京的天气'`
- `帮我讲个笑话over。`（无唤醒词）→ `had_over=True`、`content='帮我讲个笑话'`
- `大肥鱼，今天天气怎么样？` / `大肥鱼，帮我讲个故事。` / `大肥鱼。` → `had_over=False`
- `discover.`、`moreover.` 不当作 over；`OVER！` 字尾有效。
- `大肥鱼over。` → 唤醒成功、有 over、内容为空（空 over 重提示）。
- `退下吧。`、`退下吧，over。`、`大肥鱼退下吧。`、`大肥鱼，退下吧，over。`、`你先退下吧` → `sleep=True`；`他让我退下吧。`、`不要退下吧。`、`退下吧然后呢？` → 不算退下。
- 提示音测试：既有 0.34 s 唤醒提示音，新增就绪/确认/退下三种短音均为 float32、峰值 < 0.08、首尾渐入渐出。

### 2. 离线模型（真实 KWS + SenseVoice，4 项）

- 参考 `sapi_wake_weather_22k.wav`：KWS 在 1.20 s 命中“大肥鱼”；SenseVoice `raw='大肥鱼今天天气怎么样？'`、decode 184 ms。
- `wake_weather_over.wav`（“大肥鱼，今天天气怎么样，over。”）→ SenseVoice `raw='大肥鱼今天天气怎么样？over.'`，解析出 over 与问题“今天天气怎么样？”。
- `followup_weather_over.wav` → `raw='今天天气怎么样？over.'`，无唤醒词、有 over、内容正确。
- `sleep_only_over.wav` → `raw='退下吧over.'`，sleep=True；`sleep_only.wav` → `raw='退下吧。'`，无 over 但 sleep=True；`wake_sleep.wav` → `raw='大肥鱼退下吧。'`，wake+sleep=True。

### 3. NDJSON 协议（--no-playback，7 项）

- 6 个旧场景保持通过：坏 JSON/未知指令仅非致命 error、纯 JSON stdout、speak/say 校验与取消、缺模型/非法关键词 fatal、stdin EOF 优雅退出、自定义关键词和设备参数。启动到 `ready` 约 5.7 s。
- 新增 `listen` 模式：`{"type":"listen","mode":"session"}` → `status session detail=listen_session`；非法 mode → 非致命 error 并按默认 `wake` 回到 `status listening`。

### 4. 真实播放 + SAPI（base Python Medium，1 项）

- `say(real SAPI Huihui) -> speak_done`: 2.72 s；`speak` 0.80 s PCM → 1.17 s；新 `speak` 取消旧播报后新请求 0.76 s 完成且旧 id 无迟到 `speak_done`；播报中 `shutdown` 0.66 s 内退出 0。

### 5. 真实扬声器→麦克风回环（5 项）

**A. 一句式带 over（base Python）**

- 播放 `wake_weather_over.wav`（4.34 s）→ 事件 `wake(mode=one_shot)` + `query(mode=one_shot, text='今天天气怎么样？', raw='大肥鱼今天天气怎么样？over.')`；从播出开始 5.01 s、播出结束后 0.29 s 得到 query。
- 播 3.69 s PCM 回复 → `speak_done` 4.19 s；`listen(mode=session)` 后静置 2.2 s 无 wake/query 自触发。

**B. 连续对话、over、退下吧与自动空闲（base Python，`--session-idle-timeout 4`）**

- 仅播放“大肥鱼。”→ `wake(mode=session)` 2.86 s 后到达，提示音后 3.58 s 到达 `status session waiting_for_over`。
- 播放“今天天气怎么样，over。”→ `query(mode=followup)` 3.75 s 达到（播出结束后 0.08 s），`raw='今天天气怎么样over.'`。
- 插件侧 `say` 真实 SAPI 合成+播放 → `speak_done` 4.92 s；`listen(session)` 后静置 1.2 s 无自触发。
- **未说 over**：播放“请帮我仔细想一想。”后只出现检查点 `status session waiting_for_over`，没有 `query`；再单独播放“over。”→ `query(mode=followup, text='请帮我仔细想一想', raw='请帮我仔细想一想over。')` 提交累计内容。
- 对话模式（无需唤醒词）播放“退下吧。”→ `sleep(reason=dismissed)`，无 query，`status listening detail=sleep`；之后静置无异常。re-enable 后又在真实插件中验证到 `events.jsonl` 记录 `sleep(reason=dismissed)`。
- 再次播放“大肥鱼。”→ 进入对话；无新语音，约 4.8 s 后（参数 4 s）收到 `sleep(reason=idle_timeout)`，回到 `listening`，无 query。
- 整个 stdout 全程纯 JSON。

**C. 空 over 重试与“大肥鱼，退下吧”（base Python）**

- `wake_only_over.wav`（“大肥鱼，over。”）→ 非致命 `empty_utterance`，无 query；提示音后重新进入 session。
- 重试“今天天气怎么样，over。”→ `query(mode=followup)` 正常。
- 对话中播放 `wake_sleep.wav`（“大肥鱼，退下吧。”，无 over）→ `sleep(dismissed)`，无 query，回到只等唤醒词的 `listening`。

**D. Low 完整性下的监听/PCM（`.venv` Python）**

- 带 over 的一句式 query 正常；0.50 s PCM `speak_done` 0.99 s；`listen(session)` 后 1.8 s 静默无自触发。
- `say` 在 Low 下按预期发出非致命 `say_failed` error + 对应 `speak_done`（不崩溃），之后 `listen` 回被动监听。

**F. 全局“退下吧”打断（base Python）**

- 唤醒进入 session 后发送 `mute(reason=processing)` 模拟插件等待回复；播放 `sleep_only.wav`（“退下吧。”）→ 从开始播放到收到 `sleep(reason=dismissed)` 约 2.32 s（含测试语音本身约 1.4 s），无 query，随后 `status listening detail=sleep`。
- 再次唤醒，发送 5.0 s 静音调 `speak` 进入 `speaking`；播放“退下吧。”→ 约 2.29 s 收到 `sleep(dismissed)`，5.0 s 播报被提前取消且不产生 `speak_done`，回到 `listening`。
- 打断关键词由独立的 `KeywordSpotter`（`t uì x ià b a @退下吧`）触发，命中后用最近 3.0 s 音频的 SenseVoice 原文确认（`contains_dismiss_phrase`）；播报文本含“退下吧”时通过 `spoken_text` 开启自回声保护。

## 环境问题与处理

- 工作区目录带 `Mandatory Label\Low Mandatory Level:(OI)(CI)(NW)`；`.venv\Scripts\python.exe` 继承 Low 标签，Windows SAPI 在 Low 下被拒绝。helper 已内置把 `dafeiyu-voice\.venv\Lib\site-packages` 加入 `sys.path`；插件现在默认从 `.venv\pyvenv.cfg` 自动读取基础 Python 作为 `pythonPath`，以 Medium 完整性启动 helper，SAPI 实测成功（也可用 `pythonPath` 或 `DAFEIYU_PYTHON` 覆盖）。
- 通过真实回环发现并修复：尾静音累计跨 100 ms 块、stdin 守护线程阻塞、就绪音与首句重叠、空 over 后状态残留等问题。短确认音是独立非阻塞播放，会被随即到来的 `speak` 取消，不会阻塞回复。

## 已知限制

见 [helper/PROTOCOL.md](../../helper/PROTOCOL.md) 的“已知限制”。摘要：`--keyword` 仅中文且受 KWS tokens 限制；over 为英语词，真实口音/噪声可能漏识别；无声学回声消除（AEC），外部应用在监听状态大声播放含“大肥鱼”/“over”/“退下吧”的音频仍可能触发；冷启动约 6–9 s。

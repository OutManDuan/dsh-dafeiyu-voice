# 验证记录

日期：2026-12-17（Asia/Shanghai）。环境：Windows 64 位，DSH Desktop `0.3.0-rc.2`（profile `desktop`），本项目本地目录 bundle。麦克风为 Realtek 内置麦克风阵列，输出为 Realtek 扬声器；测试语音由 Windows SAPI `Microsoft Huihui Desktop` 合成并通过真实扬声器播放（不是真人录音）。

本页记录发布到 GitHub 前的最终验证结果。完整的 helper 测试细节见 [tests/audio/TEST_REPORT.md](../tests/audio/TEST_REPORT.md)。

## 1. 自动测试（0.4.0：Node 93/93；音频 30/30 于 21:01–21:03 通过）

| 套件 | 结果 | 说明 |
| --- | --- | --- |
| `node --test tests/plugin/*.test.mjs` | **93/93 通过** | 配置归一化、摘要提取预算、简洁口播、`lastReply` 原文保留、prompt 段范围与注销、回复期 `state=speaking`、处理中/合成中/播报中“退下吧”取消路径、桌面小人状态映射/进程参数/停用关闭/意外退出重启、会话路由、回复等待、朗读回退、桥接进程等 |
| `tests/audio/run_tests.py` | **30/30 通过，`SUITE_EXIT=0`** | core 13、离线 KWS+SenseVoice 4、NDJSON 协议 7、真实播放/SAPI/取消 1、真实扬声器→麦克风回环 5；分组用时 0.9 / 11.9 / 44.3 / 17.4 / 118.5 秒 |

> 真实回环测试依赖现场声学环境，运行时需要先禁用 DSH 里的语音插件，避免争用麦克风。安静环境下最终全量运行通过；日常改动建议同时跑 `--no-device` 作为不依赖声卡的稳定子集。

## 2. 短摘要口播（核心新增功能）的实机验证

在已加载新代码的插件中，通过真实扬声器播放以下两句（前一句唤醒、后一句等提示音结束后再说）：

1. `大肥鱼。` → `wake(mode=session)`，helper 进入 `session/waiting_for_over`，状态 `active`。
2. `请给我一份杭州两日游攻略，over。` → 18:24:59 记录 `query(followup, text='请给我一份杭州两日游攻略')`。

结果（18:26:32 完成播报）：

- 助手返回的完整最终消息为 **4,142 个字符**，以「杭州两日游推荐第一天环西湖经典线……」的 1–2 句摘要开头，空一行后是包含标题、表格、列表、链接和代码示例的详细攻略。插件没有改写它；`runtime/status.json` 的 `lastReply` 与会话中显示的原文一致，DSH 会话保留完整 Markdown。
- 插件实际朗读的 `lastSpokenText` 为 **78 个字符**：

  > 杭州两日游推荐第一天环西湖经典线，第二天走灵隐飞来峰、龙井村和九溪，住龙翔桥或湖滨最方便。近期阴雨湿冷还有雨雪大风，记得带伞穿厚衣服，灵隐飞来峰要提前预约。

- `lastSpeakEngine` 为 `textToSpeech`；`runtime/events.jsonl` 记录 `{"type":"speak","concise":true,"spokenChars":78,"engine":"textToSpeech"}`，随后状态回到 `active` 等待下一段 `over`，没有重读全文。
- 说明插件追加给语音会话的 `systemPrompt` 段已生效：模型按「先 1–2 句口播摘要、再完整展开」的格式组织回答；本地提取器又强制了最多 2 句、默认 120 字符的预算。

同一流程的更早版本实测中，整条回复的全文朗读一次耗时约 63 秒；改为摘要后，本次从收到完整回复（18:26:13）到播报完成（18:26:32）用了约 19 秒（TTS 时长取决于语音服务），详细文字始终留在会话中。

## 3. 对话协议（此前轮次实测，最终代码保留并通过回环）

- **一句式**：真实回环播放「大肥鱼，今天天气怎么样，over。」→ `wake(mode=one_shot)` + `query(mode=one_shot)`，文本为「今天天气怎么样」。
- **连续对话**：只说「大肥鱼。」→ `wake(session)` → 提示音 → `session`；此时说「今天天气怎么样，over。」无需唤醒词，得到 `query(followup)`。
- **必须末尾 over**：播放不带 over 的「请帮我仔细想一想。」不会产生 `query`；随后单独播放「over。」会把之前保留的音频以 `mode=followup` 提交，文本为「请帮我仔细想一想」。
- **退下**：在对话中说「退下吧。」或「退下吧，over。」→ 本地返回 `sleep(reason=dismissed)`，不提交给模型，播退下提示音后回到 `listening`（只等唤醒词）。退下后无唤醒词的问题被忽略。
- **空闲退下**：把 `sessionIdleTimeout` 缩短为 4 秒做回环测试，等待后得到 `sleep(reason=idle_timeout)` 并回 `listening`。
- **空 over**：唤醒词/对话中只说「over」→ 收到非致命 `empty_utterance` 提示并重新等待，不产生 `query`。
- **唤醒回退**：KWS 命中但 ASR 未确认唤醒词时，helper 记录 `WARN`，仍发 `wake(mode=session)` 并播唤醒提示音进入对话，不再静默丢弃；若 ASR 识别为「退下吧」类指令，则忽略此次误唤醒。
- **提示音**：就绪单音、唤醒双音、query 短确认音、退下低音均实测；查询与回复期间 `mute`，播报完成后 `listen(session)`。

## 4. 本轮额外修复与验证

- **自适应 VAD 阈值稳定化**：此前 `noise_floor × 4`、上限 0.06 会在长时间等待时把阈值抬得过高，轻/小声语音被漏检。现改为 `floor × 3.5`、0.003–0.015 钳制；会话开始说话要求 100 ms 块内至少 2 个 20 ms 帧过阈，降低单帧噪声误触。真实 TTS 回环下短句与多停顿长句均验证过（小声时也能触发）。
- **ASR 检查点后的排队音频**：`_drain_audio` 改为逐块读取当前时钟，修复 ASR 同步检查期间排队的后续音频因旧时间戳早于新 `settle_until` 而被丢弃的问题；带多个内部停顿、末尾才说 `over` 的长句可提交。
- **退出清理**：跟踪并等待提示音线程结束后再关闭 PortAudio，修复关闭瞬间偶发堆损坏（`0xC0000374`）退出码异常。
- **简洁口播的降级路径**：`textToSpeech` 不可用时回退到 helper SAPI，同样只朗读摘要文本（不再是全文）；插件停用/`dispose()` 时会注销 prompt 段并停止 helper。

## 5. 桌面小人接入（0.3.0 初版，18:44–18:45 实机验证；0.4.0 已改用原图）

- **形象（历史）**：0.3.0 曾根据参考图重新绘制 Q 版角色；用户反馈重绘不好看后，0.4.0 已删除所有重绘精灵和生成脚本，改为直接使用原图（见第 6 节）。
- **接入**：插件启用时由 `lib/desktop-pet.js` 启动 `pet/desktop_pet.ps1`（Windows PowerShell 5.1 + WPF，无需新依赖）。实测 PowerShell 进程父进程为 DSH Host，窗口出现在主屏右下角，透明无边框、不显示在任务栏；`runtime/pet.log` 记录 `state -> starting` → `idle (listening)`。插件停用后 `desktop_pet.ps1` 与 `voice_helper.py` 进程均消失，无残留。
- **真实语音状态链路**：18:44:54 唤醒 → `waiting (active)`；18:45:01 提交问题 → `working (processing)`；18:45:02 收到回复开始朗读 → `replying (speaking)`；18:45:05 播报完毕 → `waiting (active)`。期间截图确认画面分别为「等待中 / 在听 · 说完请带 over」「回复中 / 正在为你朗读回复」，待命截图为「待命中 / 不工作 · 喊“大肥鱼”唤醒」。
- **显式 speaking 阶段**：收到最终 `assistant/message` 后、开始合成/播放前，插件把 `runtime/status.json` 的 `state` 写为 `speaking`，播完在 `finally` 回到 `active`；新增单元测试在合成 Promise 暂停时断言 `state=speaking`，释放后回到 `active`。
- **小人自身状态**：用模拟 `status.json` 将状态依次设为 `listening/active/processing/speaking/fatal`，`pet.log` 在 1 秒内依次记录 `idle/waiting/working/replying/error`；截取桌面右下角画面并目视核对四种主要状态与错误状态。
- **已有测试**：新增 `desktop-pet.test.mjs`（状态映射、PowerShell 参数、`desktopPet=false`/非 Windows/缺脚本跳过、隐藏启动与 stdout 事件、停用 kill、异常退出自动重启）和 `speaking` 阶段测试，共使 Node 测试从 84 增至 90，全部通过。

## 6. 0.4.0：原图桌面小人与全局“退下吧”打断（20:49–21:03 实机）

### 6.1 桌面小人直接使用参考图

- 按用户要求，不再自行绘制角色。用户提供的 600×600 BMP 原图保存为 `pet/assets/reference.png`；`tools/make_pet_art.py` 仅去除白色背景（清除 7 个 RGB≥250 的连通近白区域，包括呆毛环内与发丝间的封闭白洞；再清理 2 像素抗锯齿亮边），生成透明背景 `pet/assets/character.png`。旧 `make_pet_sprites.py` 与 8 张重绘表情帧已删除。
- `pet/desktop_pet.ps1` 直接显示 `character.png`；状态切换改为不同颜色的柔光晕、气泡、呼吸/轻快摆动与回复中气泡声波条。预览截图确认待命中（蓝灰）、等待中（青）、工作中（琥珀）、回复中（绿）均显示的是用户的原图。
- 截图仍由真实桌面窗口裁剪：模拟 `status.json` 驱动 `listening → active → processing → speaking`，`pet.log` 记录同步切换；随后插件启用时由 DSH Host 启动的 pet 进程（父进程为 DSH Host）在右下角显示原图版本。

### 6.2 全局“退下吧”打断

- helper 加载第二个独立 KWS 关键词 `t uì x ià b a @退下吧`，在任何已接管阶段（`awake`、`session`、`processing`、`muted`、`speaking`）持续监听；命中后用最近 3.0 s pre-roll 跑 SenseVoice 确认（`contains_dismiss_phrase`/`is_sleep_command`），确认后 `sleep(dismissed)`，同时取消当前播报 job、`listen_pending` 与采集状态，立即播放退下音并回 `listening`。纯待命 `listening` 阶段不响应“退下吧”。
- **自回声保护**：插件发送 `speak` 时附带 `spoken_text`（本次朗读文本）；helper 若发现该文本含“退下吧”，仅在该次播报期间忽略关键词命中，避免朗读该词时自己退下。不含该词的普通回复仍可被用户中途打断。
- **插件取消**：`sleep(dismissed)` 在 `processing` 时进入新增的 `#interruptForDismiss()`：取消回复 waiter、abort DSH 请求与语音合成控制器、`bridge.rejectAllPending()` 解除 `speak_done` 等待、立刻把状态置为 `listening`；`finally` 不再发送 `listen(session)`，不写 error、不播失败提示。若在 TTS 合成阶段被取消，直接抛出 dismissed，不回退 SAPI。
- **Node 单测**：新增处理中取消（不重入 session、不播报、不报 error）、TTS 合成中止（不回退/不发音频）、播报等待被拒（`rejectAllPending` 清空等待、speak 带 `spoken_text`）三组测试；Node 测试从 90 增至 93，全部通过。
- **音频回环**：新增 `test_dismiss_interrupts_busy_and_speaking_loopback`（base Python）：(1) 唤醒后发送 `mute(processing)` 再播放“退下吧。”→ **2.32 s** 后收到 `sleep(dismissed)`（含语音播放本身约 1.4 s），无 query，随后 `status listening detail=sleep`；(2) 发送 5.0 s 静音调 `speak` 进入播报，播放“退下吧。”→ **2.29 s** 被打断，5.0 s 播报提前结束、不产生 `speak_done`，回 `listening`。core 新增加关键词短语/拼音构造测试，音频测试从 28 增至 30，21:01–21:03 全量通过 `SUITE_EXIT=0`。
- **实机（真实插件）**：
  - 20:57:29 唤醒；20:57:36 提交“请写一篇大约五百字的短文”，状态 `processing`；随即通过真实扬声器说“退下吧。”→ 20:57:40 记录 `sleep(dismissed)` 与 `query/dismissed`；状态 `listening`、`processing=false`，`lastErrorCode` 为空，`lastReply` 为空（没等回复也没朗读）；桌面小人日志 `working → idle`。
  - 20:57:51 再次唤醒；20:57:59 提交“请写一篇三百字左右的杭州介绍”；20:58:08 收到 407 字符回复并进入 `state=speaking`（正在合成）；此时播放“退下吧。”→ 20:58:12 记录 `sleep(dismissed)`/`query/dismissed`，回到 `listening`；`lastSpokenAt`、`lastSpeakEngine` 仍为空，没有 `speak` 事件（未等合成/播报完成即取消）；小人日志 `replying → idle`。

### 6.3 外观精修（0.4.1，21:15–21:18）

- **抠图边缘**：`tools/make_pet_art.py` 在去除纯白底与封闭白洞之后，新增边界颜色净化：对紧邻透明区的浅色描边像素，优先取最近深色内部像素的颜色填充；仍无法解析的浅色边界像素设透明，从而消除深色桌面上的白边/白点。`character.png` 重新生成；在深色预览与真实窗口截图中确认 `待命中/等待中/工作中/回复中` 四态沿用同一张用户原图、没有重画。
- **只留一个提示框 + 缩小**：移除顶部气泡、声波条等元素，只保留底部一条状态胶囊（主标题 + 一行说明）；窗口基础尺寸由 264×338 DIP 改为 196×172 DIP，角色显示尺寸由约 224 DIP 改为约 118 DIP（约为一半）；相应气泡/声波条相关 WPF 元素与动画已删除，保留彩色光晕、呼吸起伏和回复中的轻微摆动。
- 重新截图生成 `docs/pet-states-preview.png`；插件重新启用后桌面出现紧凑版原图小人（`runtime/pet.log` 正常过渡 `starting → idle`）。Node 93/93 测试仍通过；音频测试逻辑未变（仍为 30/30，21:01–21:03 的全量结果）。

### 6.4 透明动画差分（0.5.0，21:50–22:00）

- **换用 B 系列**：用户提供的蓝发女仆参考图未在公开图库找到精确原图；确认角色是社区同人 **DeepSeek 鲸鱼娘 / 蓝色大肥鱼**。在找到的系列中，用户选了 B：`PC2005-cloud/dsh-pet` 的「蓝毛小女仆」透明动画（经 `hunmer/aboutme-pets` 转成透明 WebP 精灵表）。7 张源精灵表保存在 `pet/assets/sheets/`，各有署名/许可说明。
- **7 个状态各一段差分动画**：`tools/make_pet_animations.py` 从上游 8 列精灵表抽帧（每隔一帧），统一裁出方形 `(150,10,490,350)`，缩放到 144×144 RGBA，排成 60 帧横向 PNG 帧条（出错 30 帧），输出 `pet/assets/states/{idle,waiting,working,replying,starting,error,paused}.png` 与 `manifest.json`。映射：待命中=待机呼吸休闲；等待中=东张西望；工作中=思考冒泡；回复中=点击回应-开心跃动；启动中=超大伸懒腰；出错了=垂头叹气冒汗；已暂停=原地小憩沉眠。
- **WPF 播放**：`desktop_pet.ps1` 的 `Load-PetAnimations` 读 manifest，把每条帧条用 `CroppedBitmap` 切成 144 px 帧；50 ms 的动画计时器按 12 fps 推进帧，状态切换时重置到第 0 帧；不再使用上一版的静态 `character.png` 与平移/旋转叠加。日志显示 `animations loaded: error, idle, paused, replying, starting, waiting, working (frames=60, fps=12)`。
- **预览验收**：独立 mock 状态依次切 7 个状态并截图到 `_pet_preview6`，确认画面分别为呼吸、张望、问号、爱心跃动、伸懒腰、红叉叹气、打盹，均透明无白底；同一 idle 状态间隔 250 ms 的两张截图哈希不同（`2406CA…` vs `E8FB24…`），证明帧动画在推进。重拼 `docs/pet-states-preview.png`（7 状态 + 说明卡）。文本/逻辑测试不影响；Node 93/93 通过（版本号更新到 0.5.0）。

### 6.5 状态胶囊清晰度、大小与位置微调（0.5.1，22:00–22:10）

- **字不清晰的原因**：旧版是 8.5 号、半透明白字放在彩色胶囊上，而且透明分层窗口里的文字走灰阶抗锯齿；在 196 px 窗口里看起来发虚。改为 **白底 `#F9FBFF` + 深海军蓝粗体字**（`#142645` / `#24395E`）：最终主标题 13、说明 9.5，两个都 Bold；加 `UseLayoutRounding`、`SnapsToDevicePixels`、`TextOptions.TextFormattingMode=Display`。状态色只用于 1 px 描边和光晕，不再牺牲文字对比度；100% 截图查看主副标题清晰可读。
- **大小/位置反馈迭代**：第一版放大到 220×136、胶囊约 160×63，用户说「提示框太大」；缩到窗口 196×128、胶囊 146×44，用户说「挡的有点太多」；窗口加高到 196×140，重叠约 31/118 px，用户说「框可以再小一点」；最终去掉胶囊里的圆点、收紧 Padding 为 `8,2,8,3`、圆角 12、边框 1 px、字号 13 / 9.5，得到约 **126×39 px** 的小胶囊，窗口加高到 **196×136**、胶囊底边距 4 px，向上只遮住人物下约 **30 / 118 px（25.4%，约四分之一）**。角色仍为 118 DIP，待机/等待/工作/回复/启动/出错/暂停 7 段 12 fps 透明动画及拖动/右键复位不变。
- `_pet_preview7/8/9/10/11/12` 逐次截图对比（白底胶囊 bbox 实测：146×44 → 126×39，重叠 41 → 31 → 30 px）；最终以 `_pet_preview12` 重拼 `docs/pet-states-preview.png`。Node 93/93 通过（版本 0.5.1）；音频/helper 逻辑未改，沿用 30/30 结果。

### 6.6 WorkBuddy 版「小肥鱼」独立桥接（2026-12-18）

- 用户要求给普通版 WorkBuddy（5.13.1）也加上同样的唤醒词/朗读/退下吧/桌宠体验；内置语音输入没有唤醒词、不自动发送也不朗读，不满足要求。新增独立桥接 `workbuddy/voice_bridge.py`：复用 `helper/voice_helper.py`、模型和 `pet/desktop_pet.ps1`；语音问题通过 WorkBuddy 官方 CLI 无头模式（`codebuddy-lite-wb.mjs -p --output-format json --tools ""`）交给 WorkBuddy，沿用“第一段 1–2 句口播摘要 + 完整回答”的指导；完整回复写入 `workbuddy/runtime/last_reply.txt`；状态文件供小人显示 7 段透明动画。**WorkBuddy 版唤醒词为「小肥鱼」**（`--keyword`，默认值），与 DSH 版的「大肥鱼」区分；状态文件带 `wakeWord`，桌面小人待命提示显示当前后端的唤醒词。
- **单元测试**：`C:\Python313\python.exe -X utf8 -m unittest discover -s workbuddy -p 'test_*.py'` 14 项通过（摘要/Markdown、CLI JSON/嵌套输出/错误解析、默认关闭工具、历史提示词、mock 取消、路径探测、默认唤醒词「小肥鱼」）。
- **真实声学回环（mock 后端，小肥鱼）**：默认唤醒词「小肥鱼」下播放旧的 `wake_only.wav`（大肥鱼。）后保持 `listening/ready`，没有误唤醒；播放 SAPI 合成的「小肥鱼。」→ `active/keyword_detected → active/waiting_for_over`；`followup_weather_over.wav` → `processing/query_followup → speaking（SAPI 朗读 mock 摘要）→ active/listen_session`；`sleep_only.wav` → `listening/已退下，等待唤醒词`；日志/状态序列与 DSH 版一致。另跑了带桌宠的 `--no-playback` 桥接，`pet.log` 显示 `animations loaded`、`starting → idle`；截图确认小人待命副标题为「不工作 · 喊“小肥鱼”唤醒」，并随桥接退出清理。
- **真实 WorkBuddy CLI（已登录并验证，2026-12-18 11:41–11:43）**：`--check-workbuddy` → `测试成功`。登录方式：把官方完整版 zip 解压到 `_wb_cli_full`（`codebuddy.exe` 2.191.3），用 node-pty 运行 `/login` → Chinese Site 扫码，登录配置保存在 `workbuddy/cli-home`（已 gitignore）；`voice_bridge.py` 默认优先使用 `_wb_cli_full\codebuddy.exe` 并传 `CODEBUDDY_CONFIG_DIR=workbuddy/cli-home`。桥接单元测试 **17 项通过**（新增 `.exe` 直调与完整 CLI 事件数组解析测试）。
- **真实声学回环（非 mock，11:43）**：真实麦克风/扬声器播放「小肥鱼。」→ `active/keyword_detected` → `waiting_for_over`；播放「今天天气怎么样，over」→ `processing/query_followup` → `speaking` → `active/listen_session`；真实 WorkBuddy 返回 162 字回答，摘要正确抽取并 SAPI 朗读；播放「退下吧」→ `listening/已退下，等待唤醒词`。日志见 `workbuddy/runtime/workbuddy-voice.log` 11:43 段，回答保留在 `runtime/last_reply.txt`。桥接 PID 12440、helper PID 2596、桌宠 PID 9104，监听词「小肥鱼」。
- **历史故障（10:55）**：唤醒与收音正常，但 CLI 未登录返回 `Authentication required...`；随包的 `codebuddy-lite-wb.mjs` 是 headless bundle 无 `/login`，npm/原生安装尝试未完成。最终用官方完整版 zip 扫码登录解决。工作目录期间已迁至 `D:\dsh-workspace`，C 旧路径只留 junction，实际文件 0 MB。

### 6.6.1 WorkBuddy 本地插件（2026-12-18）

- 新建官方 Agent Plugins 1.0 插件 `workbuddy/plugin/xiaofeiyu-voice/`（申请类型：技能 `xiaofeiyu-voice` + 本地 MCP 连接器 `xiaofeiyu`，图标 `ai.workbuddy/assets/icon.svg`，无 token/OAuth）。官方 `validate_plugin.py` 通过（仅提示 local-process 审核），`register_plugin.py` 已注册到 `~/.workbuddy/plugins/marketplaces/workbuddy-plugins-local`，并同步注册到 `~/.workbuddy-ai/plugins/marketplaces/workbuddy-plugins-local`。
- MCP 服务 `server/voice_mcp_server.py`（stdio JSON-RPC 2.0；无第三方 MCP 依赖）提供 `xiaofeiyu_listen`、`xiaofeiyu_speak`、`xiaofeiyu_status`；自动启动时通过 `launch_auto_bridge()` 运行 `voice_bridge.py --backend cli --watch-workbuddy`（DETACHED 进程，`--watch-workbuddy` 在 WorkBuddy 桌面进程退出后自动停止），并用 `workbuddy/runtime/mcp-voice.lock` 限制对话内工具语音会话。
- **实测 A（只开 WorkBuddy，零消息触发）**：WorkBuddy 升级到 5.13.2 并重启后，其 daemon 日志 `[MCP-AuthDiag] stdio-connected connector:xiaofeiyu-voice.xiaofeiyu` 自动拉起插件的 MCP 服务；MCP 启动后自动拉起 `voice_bridge.py` + helper + 桌宠。未向 WorkBuddy 发任何消息，真实声学回环状态：`listening/ready` → `active/keyword_detected` → `active/waiting_for_over` → `processing` → `speaking/正在朗读 WorkBuddy 的回复` → `active/listen_session` → `listening/已退下，等待唤醒词`，脚本输出 `PLUGIN_AUDIO_OK`（`_wb_plugin_audio_test.py` 临时脚本已删）。
- **实测 B（对话内工具循环）**：先发「开启小肥鱼语音」，WorkBuddy 智能体经内置连接器重连后（日志 `stdio-connected`），第 2 条「继续」触发 `xiaofeiyu_listen`；真实「小肥鱼」→「今天天气怎么样，over」→ WorkBuddy 在当前对话回答天气（含搜索/表格）→ 调用 `xiaofeiyu_speak` 朗读 1–2 句摘要 → 自动再次调用 `xiaofeiyu_listen`；用户说「退下吧」或 KWS 识别到后返回 DISMISSED，智能体回应「小肥鱼已经退下了」。**全程无鼠标/键盘自动化**（旧的 `desktop_backend.py` 已停止作为默认路径，`--backend` 默认已恢复为 `cli`）。
- **WorkBuddy AI 5.12.5 国际版**：插件及 workbuddy-plugins-local marketplace 已复制/注册到 `~/.workbuddy-ai`，`enabledPlugins` 已置 true；AI 启动日志显示成功安装插件缓存 `plugins/cache/workbuddy-plugins-local/xiaofeiyu-voice/1.0.0`、`.in_use/20608`。AI 端未取得 Computer Use 授权（APP_ACCESS_TIMED_OUT），无法在界面里发触发语，因此 **AI 端仅完成安装/注册，未做端到端实测**；其 5.12.5 本地插件模型/连接器规则与普通版 5.13.2 基本同构，预期兼容。
- **自动后台首测故障与修复（12:29–12:31）**：用户实测说「小肥鱼」→ 问天气时，自动桥接日志在 `WorkBuddyCLI.ask` 报 `Authentication required`（12:22、12:29 各一次）。排查：`voice_bridge.py` 由插件 MCP 服务继承 WorkBuddy 桌面环境（实测 `CODEBUDDY_AUTH_FILE_PATH=C:\Users\OutMan\.workbuddy\auth\workbuddy-desktop.info`、`WORKBUDDY_CONFIG_DIR`、`CODEBUDDY_CONFIG_DIR`），导致完整版 CLI 去读桌面加密凭据而忽略 `workbuddy/cli-home` 的独立登录。修复：新增 `cli_environment()`，在启动 CLI 前清除 `CODEBUDDY_AUTH_FILE_PATH` / `WORKBUDDY_CONFIG_DIR` / `CODEBUDDY_AUTH_TOKEN` / `CODEBUDDY_API_KEY` 等宿主覆盖，只保留 `CODEBUDDY_CONFIG_DIR=workbuddy/cli-home`；新增单元测试（24 项全过）。重启自动桥接后用真实音频重测：`小肥鱼` → `今天天气怎么样，over` → 真实 CLI 回复 584 字节 → `speaking` 摘要朗读 → `active/listen_session` → `退下吧` → `listening/已退下，等待唤醒词`，输出 `FIX_TEST_OK`。

## 7. 安装/启用状态

- 本地以目录 bundle 方式安装到 DSH profile `desktop`，`plugin_manager install_bundle` 返回 `application: applied`、无 warnings；重新启用后 helper 以基础 Python 启动、`ready: true`、状态 `listening`。
- 最终配置 `cordis.patch.yml` 的 `config` 为 `{}`；helper 的 Python 可执行文件由 `.venv/pyvenv.cfg` 中的基础解释器自动探测（也可用 `pythonPath` 或 `DAFEIYU_PYTHON` 覆盖）。
- 本机验证结束后，插件已重新启用，helper 等待下一次「大肥鱼」唤醒；`runtime/` 是本地运行产物，不随 Git 仓库提交。

## 8. 未覆盖与注意事项

- 没有完整退出并重启 DSH Desktop 后再验证；也没有在其它 Windows 机器、Linux 或 macOS 上验证。
- 没有用真人录音机器批量抽测口音、距离、噪声；回环测试使用合成语音。实际识别受麦克风增益和环境影响。
- 模型、Python 依赖与 DSH 账号登录状态不在仓库内；换机器需要重新运行 `tools/setup.ps1` 并完成 DSH 登录/插件安装。
- `conciseReplies: false` 的全文朗读回退链由单元测试覆盖，默认简洁模式的实机验证如上。
- 桌面小人的拖动保存位置与右键「回到右下角」由 WPF 事件实现；本轮没有通过自动化指针实际拖拽/右键点击（CUA 系统输入在本会话不可用），只验证了窗口渲染、状态切换、关闭清理和单元测试。全屏独占应用覆盖置顶窗口的行为未测试。
- 全局“退下吧”监听需要用户语音能被麦克风拾取；若播报音量盖住人声可能漏检。ASR 异常时按 KWS 命中直接执行；待命 `listening` 阶段不响应，只响应唤醒词。正在朗读的回复自身包含“退下吧”时，该次播报会暂停关键词打断以防自回声。

### 6.6.2 最终收敛（2026-12-18 12:36）：纯桌面插件，删除 CLI 路线

- 用户明确不要 CLI、只要 WorkBuddy 桌面端。已删除 `_wb_cli_full/`、`workbuddy/cli-home/`、`workbuddy/voice_bridge.py`、`workbuddy/desktop_backend.py`、`workbuddy/start_voice.ps1`、`workbuddy/login_cli.ps1`、`workbuddy/test_voice_bridge.py` 以及自动后台日志；插件 MCP 服务不再启动任何 CLI/后台桥接，也不再做 mouse UI 自动化。
- 现在的唯一工作方式：WorkBuddy 对话里发「开启小肥鱼语音」→ WorkBuddy 智能体使用本地连接器 `xiaofeiyu` 的 `xiaofeiyu_listen` / `xiaofeiyu_speak` → 回答来自 **当前桌面 WorkBuddy 对话的智能体**（界面可见）→ 朗读摘要 → 自动继续。需要触发一次是因为本地插件没有常驻触发器。
- 实测（WorkBuddy 5.13.2，2026-12-18 12:35–12:36）：触发后 `xiaofeiyu_listen` 启动 helper+桌宠（helper pid 16880，pet pid 20036，MCP server pid 24788）；真实音频「小肥鱼」→「今天天气怎么样，over」→ 状态 `processing → speaking → active (在听)`，WorkBuddy 截图确认答案显示在当前对话（武汉雨雪天气表格与建议），结尾「好的，小肥鱼先退下了」；播放「退下吧」后状态停止、helper/pet 退出。测试脚本输出 `DESKTOP_PLUGIN_TEST_OK`。期间无任何 `voice_bridge.py` / CLI 进程。
- WorkBuddy AI：桌面只插件已同步 copied/registered/enabled，未实测（CUA 访问 AI 窗口超时，不重试）。普通版 5.13.2 的插件缓存/marketplace 已同步为纯桌面版本。

### 6.6.3 修复第二次语音会话“helper 已退出”误报（2026-12-18 12:40）

- 现象：12:37 用户在桌面插件里第二次触发「开启小肥鱼语音」时，helper 已启动（pid 25188）但 `xiaofeiyu_listen` 立即报“语音 helper 已退出”。原因：上一轮 helper 的 reader 线程在结束时把 `_eof` 放入了共享的 `self.events`；`_drop_children()` 换成新队列后旧线程才结束，EOF 污染了新会话队列。修复：`_start_helper()` 为每个 helper 建独立 queue 并作为参数传给 `_helper_reader(helper, events)`，旧线程只写旧队列。同步到 WorkBuddy 5.13.2 普通版与 WorkBuddy AI 的缓存/市场副本；旧 MCP server 被杀后 WorkBuddy 自动重连新 server（pid 19976）。
- 复测（纯桌面插件、无 CLI）：新 helper pid 11748 就绪后真实音频「小肥鱼」→「今天天气怎么样，over」→ WorkBuddy 当前对话回答（界面可见）→ `speaking` 摘要朗读 → `active/在听` → `退下吧` → `stopped/已退下，等待唤醒词` → `RETEST_OK`。之后再次通过对话触发「开启小肥鱼语音」，helper pid 20972、桌宠 pid 23416 正常 `listening/ready`，等待用户直接语音。
- 当前无任何 CLI 进程、`voice_bridge.py`、`desktop_backend.py` 或 CLI 配置目录；普通版 WorkBuddy 5.13.2 窗口里「开启小肥鱼语音」会话正由插件等待语音。

### 6.6.4 修复：说「退下吧」后不能再次唤醒（2026-12-18 12:46）

- 用户反馈：说「退下吧」后说「小肥鱼」无法重新开启。旧语义把 DISMISSED 返回给智能体，技能要求停止循环；实际应像 DSH 版一样「退下」只回到待命并保留唤醒监听。
- 修复：`xiaofeiyu_listen` 收到 sleep/dismissed 后不返回，清空 need_listen_after_query、写状态 `listening/已退下，等待唤醒词`，并在**同一次工具调用内继续等待下一次「小肥鱼」唤醒**；`xiaofeiyu_speak` 朗读中听到退下则返回 `XIAOFEIYU:STANDBY`，技能要求立即再调用 `xiaofeiyu_listen` 回到待命。默认等待超时改为 1800 秒；只有超时/关闭 WorkBuddy 才释放监听。
- 同步更新技能 `SKILL.md`（退下不再结束循环）与插件/根 README；同步到普通版与 WorkBuddy AI 的缓存和市场副本。重启插件 MCP 服务（pid 11872）后实测：第一轮「小肥鱼」→「今天天气怎么样，over」→ 回答 → 朗读 → 「退下吧」→ `listening/已退下` → **直接再说「小肥鱼」** → 第二轮提问 → 回答 → 朗读 → 退下待命，输出 `STANDBY_TEST_OK`；期间无新触发消息、无 CLI、无鼠标自动化。当前 helper pid 18200 存活，状态 `listening/已退下，等待唤醒词`，用户可直接再说「小肥鱼」。

### 6.6.5 全语音控制：外部监控自动进入/恢复（2026-12-18 12:50）

- 用户要求去掉手动打字触发，由外部监控监听并控制进入/退出对话。新增 `workbuddy/monitor.py`（独立 pythonw 后台，HKCU Run `XiaofeiyuVoiceMonitor` 登录自启，runtime/monitor.log）：只在 WorkBuddy 窗口可见、非最小化、空闲且输入框为空时，通过 **UIA 无障碍键盘**（聚焦输入框→粘贴「开启小肥鱼语音」→Enter，无鼠标移动/点击）发出一次启动触发；WorkBuddy 正在生成其他回答或输入框有草稿时不动作，也不强行恢复最小化窗口。语音 helper 存活时监控睡眠，不碰麦克风。
- 语义：触发一次后插件 `xiaofeiyu_listen` 在同一调用内跨「退下吧/再唤醒」保持等待（默认 30 分钟超时）；超时或关闭/重开 WorkBuddy 后 monitor 自动重新触发，无需用户打字。实测：12:49 重启 WorkBuddy 后，monitor 在 12:49:15 自动发送触发（界面出现用户气泡），12:49:44 MCP server 启动、12:49:54 helper+桌宠启动、12:50:07 listening/ready，monitor 于 12:50:24 重启后保持 idle。全程无 CLI、无鼠标控制。
- 仍限制：WorkBuddy 官方插件不能直接向对话注入消息，自动启动由外部无障碍键盘监控完成；外部监控仅控制启动触发，不参与问答内容/退出（退出仍由语音「退下吧」→ 待命）。WorkBuddy AI 端未测。

### 6.6.6 固定语音对话，不再每次新开会话（2026-12-18 12:53）

- 用户要求固定一个对话，避免每次重启/重新武装都新建对话、重新加载。新增 `workbuddy/voice-conversation.json`，固定 `sessionId=1f853510-9de2-4431-b284-597fb27bfe59`（标题「开启小肥鱼语音」，当前包含全部语音历史）。
- `monitor.py` 增加 `fixed_conversation_id()` / `open_fixed_conversation()`：仅在当前 WorkBuddy 页面空闲且输入框为空时，先通过官方 `workbuddy://chat/<sessionId>` 深链重新打开固定对话，再通过 UIA 键盘粘贴触发语。实测：点击「新建任务」到首页后调用 `open_fixed_conversation()`，WorkBuddy 立即回到固定对话（系统对话历史/正在进行的 xiaofeiyu_listen 仍在）；不会再产生新会话。深链启动时必须清除 `ELECTRON_RUN_AS_NODE`（monitor 已临时 pop 该 env）。
- 若新会话被手动删除，需要更新 `voice-conversation.json`；WorkBuddy AI 使用的 id 不同，AI 端目前未固定/未实测。
- 当前状态：普通版 WorkBuddy 5.13.2 固定对话，`listening/ready`，helper pid 19628，桌宠 pid 8148，monitor pid 24588，均运行中；无 CLI。

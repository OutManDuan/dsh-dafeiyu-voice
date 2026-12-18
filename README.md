<div align="center">
  <img src="icon.svg" width="96" alt="大肥鱼语音唤醒图标">
  <h1>大肥鱼语音唤醒</h1>
  <p>给 DeepSeek Harness Desktop 装上一双会听话的耳朵和一个桌面小人：离线唤醒、连续对话、<code>over</code> 结束发言，<strong>详细回答完整显示，语音只读一两句摘要</strong>；桌面上的小人一眼告诉你它在待命、等待、工作还是回复中。</p>
</div>

![version](https://img.shields.io/badge/version-0.5.1-22b8cf) ![DSH](https://img.shields.io/badge/DSH-0.3.0--rc.2-0ea5e9) ![platform](https://img.shields.io/badge/platform-Windows%20x64-475569) ![license](https://img.shields.io/badge/license-MIT-22c55e)

> 当前仓库验证环境：Windows + DeepSeek Harness Desktop `0.3.0-rc.2`（profile `desktop`）。Linux 目前不在支持范围内。

---

## 目录

- [它能做什么](#它能做什么)
- [对话规则](#对话规则)
- [简短口播、完整显示](#简短口播完整显示)
- [桌面小人：一眼看出在不在忙](#桌面小人一眼看出在不在忙)
- [安装与启用](#安装与启用)
- [配置项](#配置项)
- [运行状态与诊断](#运行状态与诊断)
- [项目结构](#项目结构)
- [测试与验证](#测试与验证)
- [模型、来源与许可](#模型来源与许可)
- [已知限制](#已知限制)

## 它能做什么

- **离线唤醒**：用 [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) 在本机运行 WenetSpeech KWS + SenseVoice，唤醒词默认是「大肥鱼」。KWS 命中后再做一次 ASR 校验；校验未确认唤醒时由唤醒命中的回退路径继续进入对话，不会静默丢掉。
- **两种对话方式**：
  - 一句式：边唤醒边问，如「大肥鱼，今天天气怎么样，over。」→ `wake(one_shot)` + `query(one_shot)`。
  - 连续对话：先说「大肥鱼」进入对话；每段发言以末尾的 `over` 结束，提交后自动进入下一轮，不需要重复唤醒词。
- **`over` 才会提交**：没有 `over` 的发言不会发给助手；音频保留，补说一声 `over` 后会连同前面的内容一起提交。
- **「退下吧」是随时生效的打断词**：不管它正在等你说话、正在思考生成，还是已经在朗读回复，只要听到「退下吧」三个字就立刻停止等待/朗读、本地播放退下提示音并回到只响应「大肥鱼」的待命状态；不把这句话交给模型，不需要说 `over`。静默超时也会自动退下。
- **完整回答留在会话里**：详细回答按原始 Markdown 保存在专用的「大肥鱼 · 语音助手」会话中，标题、列表、表格、代码块都不会被删减。语音只朗读开头 **1–2 句、默认 ≤120 字符** 的摘要。
- **三层朗读回退**：简洁模式用 DSH `textToSpeech` 朗读摘要；失败时回退到本机 Windows SAPI。把 `conciseReplies` 设为 `false` 可以恢复「读全文」的 `readAloud → textToSpeech → SAPI` 链。
- **桌面小人实时状态**：右下角常驻一个透明置顶的 Q 版小人，使用 **DeepSeek 鲸鱼娘「蓝毛小女仆」透明动画系列**（`dsh-pet` / `aboutme-pets`，同一角色，不重画、无白底白边）：待机呼吸、东张西望、思考冒泡、开心跃动、伸懒腰、叹气冒汗、打盹 **7 个状态各播一段透明小动画**，跟着 `runtime/status.json` 切换；只保留**一条白底深色粗体小状态胶囊**（没有上方气泡、没有圆点），向上悬浮只盖住人物下约四分之一，窗口 196×136、角色约 118 DIP，配不同颜色光晕；可拖动并记住位置。
- **可诊断**：提示音、状态文件、事件记录、桥接日志、手动发音脚本与在线/离线测试都随项目提供。

更完整的使用说明和配置解释见 [docs/DETAIL.zh.md](docs/DETAIL.zh.md)（英文：[docs/DETAIL.md](docs/DETAIL.md)）。

## 对话规则

```text
说「大肥鱼」
  └─ 唤醒提示音 → 进入连续对话
        ├─ 说一段话（不用唤醒词）→ 必须以末尾 over / OVER 结束才会提交
        │     ├─ 忘了 over → 保留音频；补说 over 即提交累计的发言
        │     └─ 空 over → 提示重新说，不提交
        ├─ 收到完整回答 → 会话中显示全文；只朗读开头 1–2 句摘要
        └─ 随时说「退下吧」/ 约 30 秒没有新语音 → 退下，只保留唤醒监听
```

- `over` 大小写均可，必须在发言末尾。ASR 可能把它写成 `over.`、`OVER` 或常见音译，识别层会做归一化；过于模糊的发音仍可能失败。
- 连续对话中每段发言最长约 45 秒，超时会提示重说并回到等待状态。
- 默认约 30 秒无新语音自动退下（`idle_timeout`）；说「退下吧」立即退下（`dismissed`）。
- **说「退下吧」随时打断**：等待你发言、DSH 正在思考、正在合成或播放回复时都可以直接说「退下吧」；helper 有独立的“退下吧”关键词监听，确认后立刻取消当前等待/播报并退下，不用等回复说完、不用等 30 秒、不用加 `over`。正在朗读的回复如果文字本身包含“退下吧”，该次播报会忽略关键词命中以免自触发；普通回复不受影响。
- 专用会话默认自动创建或复用，标题为「大肥鱼 · 语音助手」。也可以指定已有会话。
- 想换唤醒词、麦克风/扬声器或时长限制，见[配置项](#配置项)。

## 简短口播、完整显示

这是本项目的默认回复方式：

1. 插件通过 DSH 的 `systemPrompt` 服务只对**语音会话**追加一段格式要求：先写 1–2 句可以独立回答问题的口播摘要（不用 Markdown 标记、尽量不超过约 80 个汉字），空一行后再展开完整详细的回答。其它聊天会话不受影响；插件停用时该提示段会注销。
2. 助手最终回复的**原文**照常进入 DSH 会话并原样显示，插件不会改写、截断或替换它。
3. 插件从回复中取第一段非标题、非代码块的正文，去掉 Markdown 标记作为口播文本，并强制最多 **2 句**、默认最多 **120 个字符**（`voiceSummaryMaxChars`，30–500）；过长会以 `…` 截断。即使模型没有完全遵循格式要求，播报也不会超过这个预算。
4. 摘要优先用 DSH `textToSpeech` 合成；失败时回退到 helper 的 Windows SAPI `say`（同样只读摘要）。`runtime/status.json` 的 `lastReply` 是完整回复，`lastSpokenText` 是本次实际朗读的文字，方便核对。

```jsonc
// runtime/status.json 中的一次真实结果（字段说明）
{
  "lastReply": "杭州两日游推荐…… # 杭州两日游攻略……",  // 完整 4142 字符，原样在会话中显示
  "lastSpokenText": "杭州两日游推荐第一天环西湖经典线，第二天走灵隐飞来峰、龙井村和九溪，住龙翔桥或湖滨最方便。近期阴雨湿冷还有雨雪大风，记得带伞穿厚衣服，灵隐飞来峰要提前预约。", // 78 字符
  "lastSpeakEngine": "textToSpeech"
}
```

> 如果回答很短（例如一句话就能答完），摘要是它的前 1–2 句，详细内容可能就只有这一两句；想让语音更长可以调大 `voiceSummaryMaxChars`，但仍最多 2 句。完整回答始终以会话文字为准。若你需要原先的全文朗读，把 `conciseReplies` 设为 `false`（耗时长，不建议日常使用）。

## 桌面小人：一眼看出在不在忙

![桌面小人状态预览：待命中、等待中、工作中、回复中、启动中、出错了、已暂停](docs/pet-states-preview.png)

桌面上显示 **DeepSeek 鲸鱼娘「蓝毛小女仆」透明动画差分**——同一角色的 7 段透明小动画，不再重画角色，也不用再抠白底/白边。素材来自 [`PC2005-cloud/dsh-pet`](https://github.com/PC2005-cloud/dsh-pet) 的「蓝毛小女仆」动画，经 [`hunmer/aboutme-pets`](https://github.com/hunmer/aboutme-pets) 转成透明 WebP 精灵表：待机呼吸、东张西望、思考冒泡、开心跃动、伸懒腰、垂头叹气冒汗、原地小憩。原图自带透明通道，在深色桌面上没有白边。窗口透明、无边框、**不抢焦点、始终置顶、不显示在任务栏**，默认停在主屏右下角（系统工作区上方）。**只保留一条小号状态胶囊**：白底、深色粗体字（主标题 13 / 说明 9.5，清晰抗模糊）、状态色描边；去掉圆点以减宽，胶囊约 126×39（随文字自适应），向上悬浮只盖住人物下约四分之一（实测 30/118 px，约 25%），窗口 196×136，角色约 118 DIP：

| 小人状态 | 什么时候出现 | 画面 | 状态条文字 |
| --- | --- | --- | --- |
| **待命中** | 插件 `state=listening`：已就绪但不工作，只等唤醒词，或刚自动退下 | 透明动画「待机呼吸休闲」 + 蓝灰色柔光晕 | `待命中` / `不工作 · 喊“大肥鱼”唤醒`（已退下时显示 `已退下`） |
| **等待中** | `state=active`：对话已唤醒，等你说话 / 补说 `over` | 透明动画「东张西望」 + 青色光晕 | `等待中` / `在听 · 说完请带 over` |
| **工作中** | `state=processing`：问题已提交，DSH 正在生成回复 | 透明动画「工作状态-思考冒泡」 + 琥珀色光晕 | `工作中` / `正在思考，请稍等` |
| **回复中** | `state=speaking`：已收到最终回复，正在合成并朗读 | 透明动画「点击回应-开心跃动」 + 绿色光晕 | `回复中` / `正在为你朗读回复` |
| **启动中** | 插件刚启用、helper 还没就绪 | 透明动画「超大伸懒腰」 + 紫色光晕 | `启动中` / `语音助手正在准备` |
| **出错了** | `state=fatal`：helper 致命错误 | 透明动画「工作状态-垂头叹气冒汗」 + 红色光晕 | `出错了` / `看看 DSH 里的提示` |
| **已暂停** | `state=stopped` / `muted` | 透明动画「原地小憩沉眠」 + 灰色光晕 | `已暂停` / `桌面小人休息中` |

工作原理：

- 插件侧的 `lib/desktop-pet.js` 在启用时启动 `pet/desktop_pet.ps1`（Windows PowerShell 5.1 + WPF，**不需要额外安装依赖**），插件停用/退出时自动关闭小人。传入 `-ParentPid`，即使宿主异常退出，小人约 1 秒内也会自行关闭，不留孤儿窗口。
- 小人每 120 ms 读取 `runtime/status.json`；状态变化时切换对应的透明动画、光晕与**唯一一条悬浮状态胶囊**的描边配色（正文始终深色粗体，保证可读）。动画由 12 fps 的透明帧序列驱动：待机、等待、工作、回复、启动、暂停各 60 帧（5 秒循环），出错 30 帧（2.5 秒循环）；不再额外叠加摆动，也不再显示上方气泡。
- `state=speaking` 由插件在收到最终 `assistant/message`、开始合成/播放回复时显式写入，因此「工作中 → 回复中 → 等待中」不会混在一起。
- **拖动移动**：按住小人（或状态胶囊）拖到任意位置，松手后位置保存到 `runtime/pet-position.json`，下次启用恢复。**右键 →「回到右下角」** 可复位。
- 诊断：`runtime/pet.log` 记录小人启动、状态切换与动画加载；`desktopPet: false` 可完全关闭。动画处理脚本为 `tools/make_pet_animations.py`：从 `pet/assets/sheets/*.webp`（7 张上游透明精灵表）抽帧、统一裁切并缩放为 144 px 透明帧，生成 `pet/assets/states/*.png` 横向序列和 `states/manifest.json`，不改画角色。素材来源、作者署名与授权说明见 [`pet/assets/sheets/README.md`](pet/assets/sheets/README.md)。
- 小人的状态**只读本地 `status.json`**，不会访问网络，也不会读取屏幕内容或键盘输入。

## WorkBuddy 版语音助手（独立桥接）

同类语音助手也可以接到 **普通版 WorkBuddy**：`workbuddy/voice_bridge.py` 复用本项目已有的离线唤醒词/识别/「over」/「退下吧」打断/播报 helper、模型和桌面小人，把识别出的问题交给 **WorkBuddy 官方 CLI 的无头模式**（`codebuddy-lite-wb.mjs -p`），再按同一套“1–2 句口播摘要 + 完整回复”约定朗读第一段，完整回复保存到 `workbuddy/runtime/last_reply.txt`。默认关闭工具调用，不操作 WorkBuddy 桌面窗口、不模拟键鼠。**WorkBuddy 版默认唤醒词是「小肥鱼」，DSH 版仍是「大肥鱼」**，小人的待命提示会按当前后端显示对应唤醒词；可用 `--keyword` 修改。

**现在优先用 WorkBuddy 桌面插件，只开 WorkBuddy 就能用**：`workbuddy/plugin/xiaofeiyu-voice/`（官方 Agent Plugins 1.0：技能 + 本地 MCP 连接器）已注册安装到 `~/.workbuddy/plugins/marketplaces/workbuddy-plugins-local/`；WorkBuddy 启动时自动探活本地连接器 → 插件 MCP 服务自动拉起 `voice_bridge.py --backend cli --watch-workbuddy` 和桌宠（无需 DSH、无需点击/输入，直接说「小肥鱼」；关闭 WorkBuddy 自动退出）。也可以在 WorkBuddy 对话里发「开启小肥鱼语音」，WorkBuddy 智能体会调用 MCP 工具在当前对话回答并朗读摘要。插件同步安装/注册到了 WorkBuddy AI 的 `~/.workbuddy-ai` 本地插件目录（AI 端界面尚未实测）。后台语音仍使用已登录的完整版官方 CLI（`_wb_cli_full\codebuddy.exe`，登录配置 `workbuddy/cli-home`）；`workbuddy/start_voice.ps1` 仍作为手动备用入口（默认 `--backend cli`，实验性 `--backend desktop` 的 UI 自动化需要鼠标、不推荐）。详见 [`workbuddy/README.md`](workbuddy/README.md)。

测试：**24 项**桥接单元测试（含桌面事件解析、宿主环境变量隔离；`voice_bridge` 默认 CLI 后端）、真实声学回环的 mock 冒烟、真实 CLI 回复全链路，以及插件自动启动链路：重启 WorkBuddy 后未发送任何消息，插件连接器自动探活 → `voice_bridge.py --backend cli --watch-workbuddy` 自动启动 → 真实音频「小肥鱼」→「今天天气怎么样，over」→ 真实回答摘要朗读 → 自动再听 →「退下吧」。自动后台首测发现并修复：插件继承的 `CODEBUDDY_AUTH_FILE_PATH` 等会覆盖独立 CLI 登录，`cli_environment()` 已清除这些宿主环境变量。

## 安装与启用

### 环境要求

- Windows 10/11 x64，能访问麦克风与扬声器（外放和麦克风能听到彼此，或配置正确）。
- Python 3.11+ x64（安装时建议勾选 “Add python.exe to PATH”；`tools/setup.ps1` 默认用 `python`，也可以用 `-Python` 指定路径）。
- DeepSeek Harness Desktop `0.3.0-rc.2`，profile 使用默认的 `desktop` 即可。
- 首次安装需要网络：从 PyPI/清华镜像安装 Python 包，从 ModelScope 下载两个模型。

### 1. 获取代码并安装本地模型

```powershell
git clone https://github.com/OutManDuan/dsh-dafeiyu-voice.git
cd dsh-dafeiyu-voice
powershell -NoProfile -ExecutionPolicy Bypass -File tools\setup.ps1 -Python 'C:\Path\To\python.exe'
```

`-Python` 请换成你机器上的 Python 解释器路径（也可以省略，脚本会使用 `python`）。脚本会：

1. 在项目根目录创建 `.venv` 并安装 `numpy`、`sounddevice`、`sherpa-onnx`、`pypinyin`（清华镜像失败时自动重试默认 PyPI）。
2. 从 ModelScope 下载 KWS 与 SenseVoice 模型到 `models/`（布局与来源见 [models/README.md](models/README.md)）。
3. 不修改任何 DSH profile 文件。

> 模型文件、`.venv`、`runtime/`、测试音频均不进入 Git；仓库只保留 [`models/README.md`](models/README.md) 说明与安装脚本。
>
> **关于 Python 路径**：DSH 插件会自动读取 `.venv/pyvenv.cfg` 中记录的基础解释器作为 `pythonPath`，再由 helper 把 `.venv` 的 `site-packages` 加入 `sys.path`。这样在 Windows 上即使工作区带有 Low 完整性标签，也不会因为直接启动 `.venv\Scripts\python.exe` 而无法调用 SAPI。普通情况下不需要手动设置 `pythonPath`；可通过 `DAFEIYU_PYTHON` 环境变量或配置项覆盖。

### 2. 在 DSH Desktop 中启用

在 DSH Desktop 的插件页面添加本地 bundle，选择本项目目录（含 `package.json` 和 `cordis.patch.yml` 的 `dafeiyu-voice` 目录），启用「大肥鱼语音唤醒」。插件是 Host-only：只在 DSH Desktop 里运行，不需要浏览器。

插件启动后会先播一个短促的就绪单音，然后 `runtime/status.json` 显示 `state: "listening"`、`helper.ready: true`。此时说「大肥鱼」应听到双音提示并进入 `active` 会话。

默认启用桌面小人：启用插件后，主屏右下角会出现闭眼待命的小人和 `待命中` 状态条（`desktopPet: true`）。如果只想听声音，把 `desktopPet` 设为 `false`。

> 本机修改代码后，先禁用再启用插件才能重载新版本 helper。**不要在插件运行时同时跑音频回环测试**：两者会争用麦克风，先禁用插件，测试完再启用。

### 3. 手工试一句

```powershell
# 先启用插件并等待就绪；建议分成两步，等提示音结束后再问
powershell -NoProfile -ExecutionPolicy Bypass -File tools\test_voice.ps1 -Phrase '大肥鱼。'
# 听到提示音、状态进入 active 后：
powershell -NoProfile -ExecutionPolicy Bypass -File tools\test_voice.ps1 -Phrase '请给我一份杭州两日游攻略，over。'
```

`test_voice.ps1` 用 Windows SAPI 合成一段 22.05 kHz WAV，再通过真实扬声器播放，让 helper 走真实的麦克风收音→KWS→ASR 流程。它只是测试工具；平时直接对麦克风说话即可。

## 配置项

配置位于 DSH profile 的 `cordis.patch.yml`（针对 `dafeiyu-voice` 这一行）。例如：

```yaml
- id: dafeiyu-voice
  config:
    conciseReplies: true
    voiceSummaryMaxChars: 120
    sessionIdleTimeout: 30
    desktopPet: true
```

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 是否启用语音插件。也可以在插件页直接停用整个插件。 |
| `keyword` | `"大肥鱼"` | 唤醒词文本；目前面向中文，修改后需要用新词唤醒。 |
| `inputDevice` | 未设置 | 可选：麦克风设备索引或名称片段；默认系统默认输入。 |
| `outputDevice` | 未设置 | 可选：提示音与播报的设备索引或名称片段；默认系统默认输出。 |
| `sessionId` | 未设置 | 可选：指定已有的 DSH 会话；不设置则自动创建/复用语音专用会话。 |
| `sessionTitle` | `"大肥鱼 · 语音助手"` | 自动创建或复用专用会话时使用的标题。 |
| `workspacePath` | 未设置 | 可选：语音会话所属的工作区目录；默认使用 DSH 当前的第一个工作区。 |
| `agentPreset` | 未设置 | 可选：语音会话使用的 agent preset。 |
| `replyTimeoutMs` | `180000` | 等待助手最终回复的最长时间（毫秒），默认 3 分钟。 |
| `overSilence` | `0.7` | 说完一段后连续静音多少秒做一次末尾 `over` 检查（0.2–5 秒）。 |
| `sessionIdleTimeout` | `30` | 连续对话中多少秒没有新语音就自动退下（3–3600 秒）。 |
| `maxUtteranceSeconds` | `45` | 单段发言累计音频上限（5–600 秒）；超过后提示重说。 |
| `speakReplies` | `true` | 是否播报最终回复；设为 `false` 时只显示不朗读。 |
| `conciseReplies` | `true` | 默认只播报开头 1–2 句摘要；设为 `false` 时朗读整段回复（`readAloud → textToSpeech → SAPI`，耗时长）。 |
| `voiceSummaryMaxChars` | `120` | 口播摘要最大字符数（30–500），且始终最多 2 句。 |
| `pythonPath` | 自动检测 | 可选：覆盖 helper 使用的 Python。默认从 `.venv/pyvenv.cfg` 取基础解释器，避免 Low 完整性标签；也可用环境变量 `DAFEIYU_PYTHON`。 |
| `debugHelper` | `false` | 把 helper 的 `--debug` 诊断日志写入 `runtime/bridge.log`，排查识别问题时使用。 |
| `desktopPet` | `true` | 是否在桌面上显示状态小人。设为 `false` 只保留语音功能。 |
| `petScale` | `1` | 桌面小人缩放（0.6–2.0）。 |
| `petX`, `petY` | 未设置 | 可选：指定小人窗口的初始左上角坐标（WPF 逻辑像素）；不设置时恢复上次拖动位置，否则在右下角。两者需同时给出才生效，拖动后仍可移动。 |

其余内部路径（`helperScript`、`modelsDir`、`runtimeDir`）与超时常量有默认值，一般无需修改。

## 运行状态与诊断

每次运行时，插件只在项目目录下写入 `runtime/`（已在 `.gitignore` 中排除）：

| 文件 | 内容 |
| --- | --- |
| `runtime/status.json` | 当前状态（`state`、`detail`、`processing`）、最近一次问题/回复、口播文字 `lastSpokenText`、引擎 `lastSpeakEngine`、错误、helper 设备与 PID 等。 |
| `runtime/events.jsonl` | 最近的事件流水：`plugin/start`、`wake`、`query`、`reply`、`speak`、`sleep`、`error` 等。 |
| `runtime/bridge.log` | helper 启动/退出、播放完成、回退与错误记录；`debugHelper: true` 时还包含 ASR/VAD 调试信息。 |
| `runtime/state.json` | 语音专用会话 id 等持久状态。 |
| `runtime/pet.log` | 桌面小人的启动/状态切换记录（`state -> replying (speaking)` 等）。 |
| `runtime/pet-position.json` | 桌面小人拖动后保存的位置；删除它或右键「回到右下角」即可复位。 |

常用命令：

```powershell
# 查看状态、最近事件与 bridge.log 尾部
powershell -NoProfile -ExecutionPolicy Bypass -File tools\status.ps1

# 向真实扬声器播放一段测试语音（也可用 -GapMs 一次播多段，见脚本说明）
powershell -NoProfile -ExecutionPolicy Bypass -File tools\test_voice.ps1 -Phrase '大肥鱼。'

# 如果从未导入/想手动启动 helper，用项目 .venv Python（需先禁用插件避免麦克风冲突）
.\.venv\Scripts\python.exe helper\voice_helper.py --models-dir models
```

常见问题与语义约定见 [docs/DETAIL.zh.md](docs/DETAIL.zh.md) 和 [helper/PROTOCOL.md](helper/PROTOCOL.md)。几个最常见的：

- **喊了没反应**：确认 `tools/status.ps1` 显示 helper 为 `ready`；查看 `runtime/bridge.log` 是否有 `KWS hit` 或 `WARN`。KWS 命中但 ASR 未确认唤醒时，helper 会记录 WARN 并按唤醒回退进入对话，不再静默丢弃。
- **语音太短/好像没读完**：这是设计行为——完整回答在会话文字里，`lastSpokenText` 是实际朗读的摘要。想更长请调大 `voiceSummaryMaxChars`（最多 2 句）或设 `conciseReplies: false`。
- **总是读成“嗯”“哦”或识别不出 `over`**：可能麦克风音量偏小或环境噪声大；调高系统输入/输出音量，必要时换 `inputDevice`/`outputDevice`，并打开 `debugHelper` 看 VAD/ASR 日志。ASR 会把 `over` 做常见音译归一化，但过轻或含糊的发音仍会失败。
- **麦克风/扬声器选错**：用 `inputDevice`/`outputDevice` 指定索引或名称片段；helper 启动日志会打印实际选中的设备。

## 项目结构

```text
dafeiyu-voice/
├─ index.js                 DSH 插件入口：注册 VoiceAssistant / HelperBridge / RuntimeStore
├─ cordis.patch.yml         DSH bundle 声明（默认配置为空，按需覆盖）
├─ lib/
│  ├─ assistant.js          查询串行状态机、prompt 段注册、摘要口播与 SAPI 回退
│  ├─ speech.js             朗读链：简洁 textToSpeech / 完整 readAloud→textToSpeech
│  ├─ text.js               Markdown 清理、摘要提取（最多 2 句/字符预算）、失败提示
│  ├─ voice-prompt.js       只在语音会话注入的“短摘要 + 完整回答”格式提示
│  ├─ config.js             配置归一化、默认 Python 自动探测、helper argv
│  ├─ desktop-pet.js        桌面小人进程管理、状态映射、退出重启
│  ├─ helper-bridge.js      helper 子进程、NDJSON 协议、重启退避、speak_done 等待
│  ├─ reply-waiters.js      按 rpcId 等待最终 assistant/message
│  ├─ session-router.js     创建/复用/重命名/置顶语音会话
│  ├─ runtime-store.js      原子写入 status/state 与事件日志
│  └─ ndjson.js, errors.js, log.js
├─ helper/
│  ├─ voice_helper.py       KWS/ASR/提示音/over 会话状态机/全局退下吧打断/播报与退出
│  ├─ audio_core.py         语音解析、WAV、Markdown→口播文本、VAD、退下吧关键词等纯函数
│  └─ PROTOCOL.md           helper 指令与事件协议
├─ pet/
│  ├─ desktop_pet.ps1       透明置顶 WPF 小人窗口：透明动画帧播放/状态光晕/拖动/右键复位
│  └─ assets/
│     ├─ sheets/            7 张上游透明 WebP 精灵表 + README（来源/署名/许可）
│     └─ states/            由 sheets 生成的 7 张 144 px 透明帧条 PNG + manifest.json
├─ docs/
│  ├─ DETAIL.zh.md / DETAIL.md   用户手册（中/英）
│  ├─ pet-states-preview.png     小人状态总览图
│  └─ VERIFICATION.zh.md         本机验证记录
├─ tools/
│  ├─ setup.ps1             创建 .venv、安装依赖、下载模型
│  ├─ status.ps1            查看运行状态与日志
│  ├─ test_voice.ps1        用 SAPI + 真实扬声器测试语音流程
│  ├─ make_pet_animations.py 从 sheets/*.webp 生成 states/*.png 帧条与 manifest（不改画）
│  └─ play_wav.py           WAV 播放小工具
├─ tests/
│  ├─ plugin/*.test.mjs     Node 单元测试 + 伪会话/伪 helper 集成测试
│  └─ audio/                Python 音频/协议/播放/回环测试与 TEST_REPORT.md
├─ models/README.md         模型布局、来源与下载说明（二进制不入库）
├─ locale/                  插件页文案（中/英）
├─ icon.svg                 原创图标（青蓝鱼 + 橙色声波）
├─ LICENSE                  MIT（只覆盖本项目原创代码）
└─ package.json
```

**数据流**：麦克风 → helper（KWS 唤醒 / SenseVoice 转写 / `over` 端点 / 全程“退下吧”打断关键词）→ NDJSON stdout → `HelperBridge` → `VoiceAssistant` → `SessionController.prompt` → DSH 会话（完整回答显示）→ `ReplyWaiter` 捕获最终 `assistant/message` → 本地提取摘要 → DSH `textToSpeech`（失败回退 SAPI）→ helper `speak` 播放 → `listen(session)` 继续对话。收到“退下吧”时 helper 直接 `sleep(dismissed)`，插件取消 DSH 等待/朗读并回 `listening`。每个阶段写入 `runtime/status.json`，桌面小人轮询它并切换状态。

## 测试与验证

### 自动测试

```powershell
# 插件侧（Node 20+）：93 项
node --test tests/plugin/*.test.mjs

# helper 侧（真实设备回环；需要麦克风+扬声器，且先禁用 DSH 里的语音插件）
.\.venv\Scripts\python.exe -X utf8 tests\audio\run_tests.py

# 仅无设备测试：core / offline / protocol，不占用声卡
.\.venv\Scripts\python.exe -X utf8 tests\audio\run_tests.py --no-device
```

- **Node 测试 93/93 通过**：摘要提取与字符/句数预算、只朗读摘要、完整 `lastReply` 不变、prompt 段仅对语音会话生效并在停用时注销、回复期 `state=speaking`、处理中/合成中/播报中“退下吧”取消路径、桌面小人状态映射/进程参数/停用关闭/意外退出重启、配置默认值、会话路由、回复等待、回退链、桥接进程等。
- **音频测试 30/30 通过**（5 组，含真实设备回环）：core 纯函数 13、离线 KWS+SenseVoice 4、NDJSON 协议 7、真实播放/SAPI/取消 1、真实扬声器→麦克风回环 5（新增“处理中/播报中退下吧立即打断”回环）。详细结果与环境见 [tests/audio/TEST_REPORT.md](tests/audio/TEST_REPORT.md)。
- 回环测试依赖真实声学环境，请在安静房间运行，避免同时播放/说话或其他程序占用麦克风；不同声卡/音量下识别结果可能波动。`--no-device` 是不依赖声卡的稳定子集。
- `tests/audio/make_fixtures.py` 可重新生成测试 WAV（需要 Windows SAPI Huihui 中文语音）。fixtures 随仓库作为小型测试音频提交（约 1.5 MB）。

### 已完成的实机验证

2026-12-17 在本机 Windows + DSH Desktop `0.3.0-rc.2` 实际验证过以下流程，详见 [docs/VERIFICATION.zh.md](docs/VERIFICATION.zh.md)：

- 一句式唤醒 `wake(one_shot)`、连续对话 `wake(session)` + `followup`、不带 `over` 保留、补说 `over` 提交、`退下吧` 本地退下、静默 `idle_timeout`、空 `over` 重提示；
- 真实语音提问「请给我一份杭州两日游攻略，over。」：模型按提示先写摘要再展开，**会话保留完整 4,142 字符回答**，实际只通过 `textToSpeech` 朗读 **78 字符**的摘要（`runtime/status.json` 的 `lastReply` / `lastSpokenText` / `lastSpeakEngine` 可核对），播完后自动回到连续对话；
- 插件提示段注册/注销、三组提示音、KWS 回退容错、完整朗读回退链与 SAPI 备选均有测试覆盖；
- 桌面小人（0.5.1 实机）：DeepSeek 鲸鱼娘「蓝毛小女仆」的 7 段**透明动画差分**（待机呼吸、东张西望、思考冒泡、开心跃动、伸懒腰、叹气冒汗、打盹）；截图确认待命中/等待中/工作中/回复中/启动中/出错了/已暂停七态画面不同且动画帧在 12 fps 切换，深色桌面上无白底白边；唯一一条白底深色粗体状态胶囊约 126×39，向上悬浮只盖住人物下约 1/4，窗口 196×136，角色约 118 DIP；
- **“退下吧”全局打断（0.4.0 实机）**：在 DSH 正在生成 500 字短文时播放“退下吧。”→ `query/dismissed` + `sleep(dismissed)`，状态立即回 `listening`，没有等待回复、没有朗读，桌面小人回到“待命中”；在回复已进入 `state=speaking`、正在合成朗读 407 字介绍时播放“退下吧。”→ 同样立即取消，`lastSpokenAt` 保持为空（未完成朗读），没有报错。真实回环中正在播报 5 秒音频时也被打断，约 2.3 秒（含测试语音本身 1.4 秒）收到 `sleep(dismissed)`；
- 2026-12-17 21:01–21:03 最终重跑：Node 93/93、音频 30/30、`SUITE_EXIT=0`（详见 [docs/VERIFICATION.zh.md](docs/VERIFICATION.zh.md)）。

## 模型、来源与许可

- **KWS**：ModelScope [`pkufool/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01`](https://www.modelscope.cn/models/pkufool/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01)，Apache-2.0；断网离线运行，需要 `tools/setup.ps1` 下载的 4 个文件。
- **ASR**：ModelScope [`pengzhendong/sherpa-onnx-sense-voice-zh-en-ja-ko-yue`](https://www.modelscope.cn/models/pengzhendong/sherpa-onnx-sense-voice-zh-en-ja-ko-yue)，Apache-2.0；离线中英粤混合识别。
- **运行时**：[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)、sounddevice/PortAudio、NumPy、pypinyin；许可证随各自发行包。
- **本项目原创代码与文档**：MIT，见 [LICENSE](LICENSE)。上游模型与依赖的许可证独立于本项目；本仓库**不重新分发**模型二进制文件。
- **桌面小人动图素材**：`pet/assets/sheets/*.webp`、`pet/assets/states/*.png` 来自 **PC2005-cloud/dsh-pet**（经 hunmer/aboutme-pets 转为透明 WebP 精灵图）；上游说明素材**禁止商用、公开渠道二创须署名上游仓库**，角色原型「溟月」/ 鲸鱼娘形象为 CC BY-NC-SA 4.0 社区同人设定；这些素材**不适用本项目的 MIT 许可**，仅按用户要求用于本项目个人桌面小人。来源与署名详见 [`pet/assets/sheets/README.md`](pet/assets/sheets/README.md)。
- **语音交互边界**：唤醒词检测和转写在本机完成，麦克风原始音频不上传；提交给 DSH 的文字会交给已配置的模型服务处理。最终回复的摘要由 DSH `textToSpeech` 在线合成（若不可用则回退本机 Windows SAPI）。隐私与数据流向详见 [docs/DETAIL.zh.md](docs/DETAIL.zh.md)。

## 已知限制

- 仅支持 Windows x64 与 DSH `0.3.0-rc.2`；没有在其它 Windows 机器、Linux 或 macOS 上验证。Linux 路径虽在代码中做了兼容分支，但没有做端到端测试。
- 唤醒词默认面向中文；其它语言/口音、嘈杂环境、远距离或很小声的 `over` 可能识别失败。测试音频是 Windows Huihui 合成语音，不是真人录音全量抽测。
- `over` 必须出现在发言末尾，且中间不能有超过约 `overSilence` 的过长停顿被误切成另一轮；正常说话时请自然连读。若忘了说 `over`，补说即可；单段最长 45 秒。
- 口播摘要的长度由提示词与本地提取双重约束：模型通常按要求先写摘要，但极端情况下（如长回答没有明显第一段）可能只取到开头 1–2 句，未必是“最好的摘要”；完整文字始终在会话中。
- 首次安装依赖网络与 ModelScope/PyPI 可达性；插件没有内置模型下载器（由 `tools/setup.ps1` 完成）。
- 不支持 Linux/macOS 的本地朗读/提示音回退；没有做跨设备、多用户或并发多个语音会话的验证。
- `DSH Desktop` 重启后的自动加载依赖 profile 中已安装的 bundle；本仓库不包含任何个人 profile 配置。
- 桌面小人用 Windows PowerShell 5.1 + WPF 实现，仅支持 Windows；全屏独占游戏/某些全屏 UWP 应用可能盖住置顶窗口；多显示器时默认在主屏右下角，拖动到副屏后的恢复位置以 WPF 逻辑像素保存。
- “退下吧”打断词在已唤醒阶段只要出现在语音里就会触发（包括句子中或旁人说话）；如果正在朗读的回复文本本身包含“退下吧”，该次播报会关闭打断监听以防自回声，播完后恢复；若回复播放音量完全盖住人声，仍可能漏检。

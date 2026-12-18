# WorkBuddy 版「小肥鱼」语音助手（独立桥接）

给 **普通版 WorkBuddy** 加回和 DSH 里一样的语音体验：**「小肥鱼」唤醒 → 说完带 over → 自动把问题交给 WorkBuddy → 朗读 1–2 句摘要 → 继续说 over → 说「退下吧」随时打断 → 桌面小人跟着状态做透明动画。** WorkBuddy 版默认用「小肥鱼」，DSH 版继续用「大肥鱼」，两边唤醒词不会弄混（小人也按当前状态显示对应的唤醒词）。

它不是 WorkBuddy 内置的「按快捷键语音输入」；那条路没有唤醒词、没有自动发送、没有朗读。这里复用 `dafeiyu-voice` 的本地唤醒词/识别/打断/播报 helper、同一套模型和同一个透明桌面小人，只把“思考的大脑”换成 **WorkBuddy 官方 CLI 的无头模式**。

> 当前只使用 WorkBuddy 官方命令行 `codebuddy-lite-wb.mjs -p` 做一问一答；默认关闭工具调用，不直接操作 WorkBuddy 桌面窗口。**需要先用官方 CLI 单独登录一次**（`~/.codebuddy` 与桌面版账号体系相互独立，浏览器登录很快）。

## WorkBuddy 桌面插件（推荐：只开 WorkBuddy 就能用）

`workbuddy/plugin/xiaofeiyu-voice/` 是官方 Agent Plugins 1.0 结构的本地插件（技能 + 本地 MCP 连接器）。已注册到 `~/.workbuddy/plugins/marketplaces/workbuddy-plugins-local/`，也复制注册到了 WorkBuddy AI 的 `~/.workbuddy-ai/plugins/marketplaces/workbuddy-plugins-local/`。

- **后台语音（打开即用）**：WorkBuddy 启动时自动探活已启用的本地连接器 → 启动插件 MCP 服务 → 自动拉起 `voice_bridge.py --backend cli --watch-workbuddy` 和桌宠。无需 DSH、无需点击/输入文字，小人出现后直接喊「小肥鱼」即可。关闭 WorkBuddy 时 `--watch-workbuddy` 会自动退出语音服务。
- 后台语音由 WorkBuddy 插件进程启动，会继承 WorkBuddy 的 `CODEBUDDY_AUTH_FILE_PATH` 等环境变量。`voice_bridge.cli_environment()` 会在调用完整版 CLI 前清掉这些宿主覆盖，只使用 `workbuddy/cli-home` 里的独立 CLI 登录；否则会误报 `Authentication required`。
- **对话内语音（可选）**：在 WorkBuddy 对话里发「开启小肥鱼语音」，WorkBuddy 智能体会通过 MCP 工具 `xiaofeiyu_listen` / `xiaofeiyu_speak` 在当前对话回答并朗读摘要，然后自动继续听；说「退下吧」后插件自动恢复后台语音。
- 第一次安装/升级后如未自动出现小人：在 WorkBuddy 里发一次「开启小肥鱼语音」触发连接；连接器首次连上的一轮可能需要按提示回复「继续」。详见 `workbuddy/plugin/xiaofeiyu-voice/README.md`。
- 本地插件规范（技能/MCP/CLI）**不支持 hooks/commands**；插件不控制鼠标/键盘，也不把用户消息注入气泡。自动后台模式的回答源是本仓库已登录的 WorkBuddy CLI，对话内模式的回答源是当前 WorkBuddy 智能体。

## 一次性准备

1. **先停用 DSH 里的 `dafeiyu-voice` 语音插件**（DSH → 插件管理 → 停用），否则两个程序会同时监听麦克风并争抢唤醒词。桌面小人会随 DSH 插件停用而关闭；WorkBuddy 桥接会自己再启动一个同样的小人。
2. **登录完整版 WorkBuddy Code CLI**（只需一次）：
   > 注意：WorkBuddy 安装包随带的 `codebuddy-lite-wb.mjs` 是 **headless bundle**，没有交互式界面，**不能 `/login`**。完整版官方 CLI 已放在工作区 `_wb_cli_full\codebuddy.exe`；`login_cli.ps1` 默认调用它，登录配置保存在 `workbuddy/cli-home`（已 gitignore），`voice_bridge.py` 默认也用同一配置目录。若把项目拷到别处，需要同时带上 `_wb_cli_full` 或另外指定完整 CLI。
   ```powershell
   powershell -ExecutionPolicy Bypass -File dafeiyu-voice\workbuddy\login_cli.ps1
   ```
   进入后输入 `/login` 回车，按提示在浏览器完成登录；成功后退出（`/exit` 或两次 Ctrl+C）。终端可能显示英文界面，正常。
3. **检查登录**：
   ```powershell
   C:\Python313\python.exe -X utf8 dafeiyu-voice\workbuddy\voice_bridge.py --check-workbuddy
   ```
   能打印「测试成功」即可。若提示 `Authentication required`，回到第 2 步重新登录。

## 日常启动

```powershell
powershell -ExecutionPolicy Bypass -File dafeiyu-voice\workbuddy\start_voice.ps1
```

保持窗口开着即可；要退出按 `Ctrl+C`。启动后等待就绪提示音，然后照常使用：

- 说「小肥鱼」→ 提示音后，说「今天天气怎么样，over」→ 自动提交给 WorkBuddy。
- WorkBuddy 生成完会只朗读回复的**第一段摘要**；完整回复保存在 `workbuddy/runtime/last_reply.txt`，终端也会记日志。
- 继续在同一对话里带 over 说下一句；说「退下吧」可在等待、处理、朗读中随时打断并回到待命。
- 桌面小人和 DSH 版一致：待命中=呼吸、等待中=东张西望、工作中=冒泡、回复中=爱心跃动、出错=垂头叹气；窗口大小、位置拖动、右键复位也一样。
- 对话模式中 30 秒不说话会自动退下；要再唤醒就再次喊「小肥鱼」。

## 可选参数

`start_voice.ps1` 会原样把参数传给 `voice_bridge.py`：

| 参数 | 作用 |
| --- | --- |
| `--mock-backend` | 不调用 WorkBuddy，用固定本地假回复验证唤醒/收音/朗读/打断链路（离线自测用） |
| `--keyword 小肥鱼` | 修改 WorkBuddy 版唤醒词（默认「小肥鱼」，与 DSH 版的「大肥鱼」区分） |
| `--no-pet` | 不启动桌面小人 |
| `--no-playback` | 透传语音 helper：不实际出声（协议调试） |
| `--allow-tools` | 允许 WorkBuddy CLI 调用工具（默认**关闭**，只做纯问答；开启后 CLI 权限行为取决于 WorkBuddy 设置） |
| `--reply-timeout 240` | 单次等待 WorkBuddy 回复的最长秒数 |
| `--extra-arg ...` | 额外传给 WorkBuddy CLI 的参数（可重复） |

运行文件都在 `workbuddy/runtime/`：`status.json`（桌面小人读）、`workbuddy-voice.log`、`helper.stderr.log`、`last_reply.txt`、`pet.log`，以及小人拖动位置 `pet-position.json`。

## 架构与边界

```
麦克风 → helper/voice_helper.py（离线 KWS/ASR/SAPI + 退下吧打断）
          ↑ NDJSON                    ↓ query 文本
workbuddy/voice_bridge.py ── WorkBuddy 官方 CLI 无头模式（codebuddy-lite-wb.mjs -p）
          ↓ status.json
pet/desktop_pet.ps1（同一套 7 段透明动画差分）
```

- 模型、依赖和语音 helper 都与 DSH 版共用（`models/`、`.venv/`、`helper/`）；没有新增模型下载。
- 回复格式指导通过 CLI `--append-system-prompt` 注入（先 1–2 句口播摘要，空行后完整回答）；每个语音对话的历史（最近 3 轮）会写进下一次提示词，因此同一次唤醒内能连续追问。每次请求是独立的 CLI 会话（`--no-session-persistence`），不会显示在 WorkBuddy 桌面版的对话列表里；消耗的是你 WorkBuddy CLI 账号的额度。
- WorkBuddy 返回的完整正文保存到 `workbuddy/runtime/last_reply.txt`；如果不只想要摘要，可以之后在这份文件里查看（暂时没有 WorkBuddy 版的文字聊天窗口）。
- 不使用 WorkBuddy 桌面窗口、不模拟鼠标键盘、不抓屏；仅调用其随安装包提供的官方 CLI。
- WorkBuddy CLI 的登录态独立于桌面版；如果更新或切换账号后失效，重新在完整版 CLI 里登录即可。随包的 lite 版只能跑 `-p` 无头问答，不能登录。
- WorkBuddy 升级可能改变 CLI 参数/输出格式：脚本里已做 JSON/文本两种输出容错；若 WorkBuddy 版本更新后失败，可先跑 `--check-workbuddy` 看报错。

## 验证记录（2026-12-18）

- **单元测试**：`C:\Python313\python.exe -X utf8 -m unittest discover -s workbuddy -p 'test_*.py'` → **17 项通过**（摘要抽取、Markdown 清理、CLI JSON/嵌套输出/事件列表/错误解析、`.exe` 直调、工具关闭默认、历史提示词、mock 取消、路径探测、默认唤醒词「小肥鱼」）。
- **真实声学回环（mock 后端）**：默认唤醒词「小肥鱼」下，旧的「大肥鱼」唤醒音频不会误触发；播放「小肥鱼」唤醒音频后进入 `active/waiting_for_over`，再说 `followup_weather_over.wav` → `processing → speaking（SAPI 真实朗读摘要）→ active/listen_session`，`sleep_only.wav` → `sleep(dismissed)` 回到 `listening/已退下，等待唤醒词`。状态序列与 DSH 版相同。
- **真实 WorkBuddy 回复（已验证，2026-12-18 11:41–11:43）**：登录配置就绪后 `--check-workbuddy` 返回「测试成功」。真实声学回环：「小肥鱼」→ 旧「大肥鱼」不误触发 → `followup_weather_over.wav`（今天天气怎么样？）→ WorkBuddy 约 14 秒返回 162 字真实回答（摘要朗读「我目前无法获取实时天气…建议查看手机天气应用…」）→ `speaking → active/listen_session` → `sleep_only.wav`（退下吧）→ `listening/已退下，等待唤醒词`。完整 CLI 的 `--output-format json` 返回事件数组（user/reasoning/assistant/result），解析器取最后的 `result`/assistant 文本，避免误取用户消息里的记忆提示。
- **登录排查记录**：随包的 `codebuddy-lite-wb.mjs` 没有 TUI；npm 安装完整版时停在解包、官方原生安装器下载 185 MB 后报 `unexpected error occurred during installation`。最终改为直接下载解压官方完整版 zip 到 `_wb_cli_full`，用交互 `/login`（Chinese Site）扫码，登录状态写入 `workbuddy/cli-home`；`voice_bridge.py` 改用完整版 `codebuddy.exe -p` 并传 `CODEBUDDY_CONFIG_DIR`。不再使用账号加密凭据或 lite 版登录。

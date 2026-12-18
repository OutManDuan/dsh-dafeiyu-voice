# WorkBuddy 版「小肥鱼」语音助手（桌面插件）

给 **普通版 WorkBuddy** 加回和 DSH 里一样的语音体验：**「小肥鱼」唤醒 → 说完带 over → 自动把问题交给 WorkBuddy 当前对话的智能体回答 → 朗读 1–2 句摘要 → 自动继续听下一句 → 说「退下吧」回到待命（再说「小肥鱼」仍可继续唤醒，不用重新开启）→ 桌面小人跟着状态做透明动画。**

当前实现是 **WorkBuddy 本地插件**（官方 Agent Plugins 1.0：技能 + 本地 MCP 连接器），源码在 `workbuddy/plugin/xiaofeiyu-voice/`，另有一个**外部监控** `workbuddy/monitor.py` 负责在 WorkBuddy 启动/恢复时自动用无障碍键盘发出一次启动触发（不移动/点击鼠标）。**不使用 CLI、不依赖 DSH、不控制鼠标**；回答来自 WorkBuddy 桌面版当前对话里的智能体，回答原文显示在当前对话里。

## 使用（只需 WorkBuddy）

1. WorkBuddy 插件设置里启用 **小肥鱼语音助手**（本地市场 `workbuddy-plugins-local`）。升级插件后如未生效，退出并重开 WorkBuddy 一次。
2. 外部监控 `workbuddy/monitor.py` 已注册到当前用户的登录启动项（`HKCU\...\Run` 的 `XiaofeiyuVoiceMonitor`），并在运行中。只要 WorkBuddy 窗口打开、空闲、输入框为空，它会自动发送 **「开启小肥鱼语音」**（聚焦输入框→粘贴→回车，**不移动/点击鼠标**）。所以正常情况下你不用打字，也不用点鼠标。如果监控没运行，可以手动在对话里发一次「开启小肥鱼语音」。
3. 等约 10–15 秒模型加载、桌面小人出现并待命后，说 **「小肥鱼」**，听到应答后说问题，最后说 **`over`**。WorkBuddy 会在当前对话里回答，插件朗读回答开头的 1–2 句口语摘要，并自动再次监听。
4. 说 **「退下吧」** 停止当前回答/朗读，回到待命；直接再说「小肥鱼」即可继续，不需要重新发「开启小肥鱼语音」。桌宠和唤醒监听会保留，直到关闭 WorkBuddy 或长时间无语音超时。
5. 首次启用/刚刚重连时，WorkBuddy 可能提示“连接器已连上，请回复继续”；回复「继续」即可（通常只有第一次安装会出现）。WorkBuddy 空闲超时（约 30 分钟）后语音 helper 会退出，外部监控会在窗口空闲时自动重新发送触发，让下一句「小肥鱼」继续可用；重启 WorkBuddy 也会自动触发。

## 为什么需要一句“开启小肥鱼语音”

WorkBuddy 的本地插件只有技能、MCP 连接器和 CLI 三类组件，没有常驻 hooks/commands/agents。MCP 工具只能在 WorkBuddy 智能体的一轮工具调用里运行，插件本身无法凭空向当前对话注入一条新消息；因此由外部监控 `monitor.py` 在 WorkBuddy 空闲时自动发送一次触发语来开始。触发后整个语音循环（唤醒→提问→回答→朗读→继续听）完全自动，「退下吧」只回到待命并继续等待唤醒。

## 已删除的旧路线

- 旧的 WorkBuddy CLI 后台桥接（`voice_bridge.py`、`start_voice.ps1`、`login_cli.ps1`）、完整版 CLI 下载包 `_wb_cli_full`、独立 CLI 登录配置 `workbuddy/cli-home`、以及鼠标/键盘 UI 自动化后端 `desktop_backend.py` 均已删除，不再参与运行。
- 不读取 WorkBuddy 桌面版加密登录凭据；不需要任何 CLI 登录。

## 工作方式

- WorkBuddy 智能体通过连接器 `xiaofeiyu` 的工具调用：`xiaofeiyu_listen`（阻塞等待「小肥鱼」唤醒/带 over 的语音提问，并启动桌宠；用户说「退下吧」时保持待命并不返回，继续等待下一次唤醒）→ `xiaofeiyu_speak`（朗读 1–2 句摘要并恢复监听）→ 再调用 `xiaofeiyu_listen` 继续。
- 语音 helper 复用本仓库的模型、唤醒词、ASR、SAPI 和桌宠脚本；不依赖 DSH。
- 安装位置：`~/.workbuddy/plugins/marketplaces/workbuddy-plugins-local/xiaofeiyu-voice`（普通版）；WorkBuddy AI：`~/.workbuddy-ai/plugins/marketplaces/workbuddy-plugins-local/xiaofeiyu-voice`（已安装/启用，未做端到端实测）。
- 外部监控：`workbuddy/monitor.py`（`pythonw.exe` 登录自启，单实例锁）；日志 `workbuddy/runtime/monitor.log`。它只在语音 helper 不在运行时动作；输入框有草稿或 WorkBuddy 正在生成其他回答时不插入触发语，也不强行弹出最小化/托盘窗口。
- **固定语音对话**：`workbuddy/voice-conversation.json` 保存固定的 `sessionId`（当前 `1f853510-9de2-4431-b284-597fb27bfe59`）。监控只在当前页面空闲、输入框为空时，先用 WorkBuddy 的 `workbuddy://chat/<sessionId>` 深链重新打开这个对话，再发送触发语；**不再每次新建对话、不会重新加载 skill/工具环境**。如果这个对话被删除，需要更新 `voice-conversation.json`。
- 日志：`workbuddy/runtime/mcp-server.log`、`workbuddy/runtime/mcp-helper.stderr.log`、`workbuddy/runtime/monitor.log`。

实测（2026-12-18 12:50，WorkBuddy 5.13.2）：外部监控在 WorkBuddy 重启后自动用键盘/UIA 发送「开启小肥鱼语音」→ 智能体启动 `xiaofeiyu_listen`（helper 19628、桌宠 8148、`listening/ready`），无需用户打字；「退下吧」→ 回待命 → 再次「小肥鱼」→ 第二轮问答正常。全程无 CLI、无鼠标移动/点击；结果见 `docs/VERIFICATION.zh.md`。

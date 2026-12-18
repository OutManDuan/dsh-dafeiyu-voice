# 小肥鱼语音助手 / Xiaofeiyu Voice Assistant

这是 WorkBuddy 的本地插件（官方 Agent Plugins 1.0：**技能 + 本地 MCP 连接器**）。它让 WorkBuddy 桌面版自己的智能体通过 MCP 工具进行语音对话：喊「小肥鱼」唤醒 → 带 `over` 说完问题 → **WorkBuddy 在当前对话里回答** → 插件朗读 1–2 句口语摘要 → 自动继续听下一句；说「退下吧」结束，桌宠小人同步显示状态。

**不使用 CLI，不打开 DSH，不控制鼠标/键盘，也不读取或使用 WorkBuddy 桌面版的登录凭据。** 回答来自当前 WorkBuddy 对话的智能体。

## 组件

- **技能**：`skills/xiaofeiyu-voice/SKILL.md` —— 告诉 WorkBuddy 何时开启语音循环、如何按“听 → 回答 → 朗读 → 继续听”的方式调用工具，以及连接器尚未加载时如何重连。
- **连接器（本地 MCP，stdio）**：`xiaofeiyu`，工具：
  - `xiaofeiyu_listen`：启动本机麦克风 + 桌宠并阻塞等待「小肥鱼」唤醒和带 `over` 的提问，返回转写文本（用户说「退下吧」时返回 `XIAOFEIYU:DISMISSED`）。
  - `xiaofeiyu_speak`：朗读本轮 1–2 句口语摘要，然后让麦克风回到监听状态。
  - `xiaofeiyu_status`：调试状态。
- **图标**：`ai.workbuddy/assets/icon.svg`。
- 无需 token/OAuth 授权。

## 运行前提（本机）

- WorkBuddy 桌面版；需要 Python 在 PATH（`mcp.json` 的 `XIAOFEIYU_PYTHON` 当前为 `C:\Python313\python.exe`）。
- 本项目在 `D:\dsh-workspace\dafeiyu-voice`（`mcp.json` 的 `XIAOFEIYU_REPO` 指向它）；语音模型、helper、桌宠脚本都在这个目录。
- 不依赖 `_wb_cli_full`、`workbuddy/cli-home` 或任何 WorkBuddy CLI 登录。

## 使用

1. 确认 WorkBuddy 插件设置中 **小肥鱼语音助手** 已启用（本地插件市场 `workbuddy-plugins-local`）。安装/升级后如果 WorkBuddy 没有加载新插件，完全退出并重新打开 WorkBuddy 一次。
2. 在 WorkBuddy 里新建或打开一个对话，发送 **「开启小肥鱼语音」**（英文界面可说 “Xiaofeiyu voice” / “start voice chat”）。这是启动语音循环的一次触发；也可以用 WorkBuddy 自带的语音输入来输入这句话。
3. 等 10–15 秒模型加载、桌面小人出现并待命后，朝麦克风说 **「小肥鱼」**，提示音后说问题，最后说 **`over`**。
4. WorkBuddy 智能体会把转写当作你的问题，在该对话里正常回答；插件朗读回答开头的 1–2 句口语摘要，然后自动再次调用 `xiaofeiyu_listen` 听下一句——**之后全程语音，不用再打字或点鼠标**。
5. 说 **「退下吧」**：`xiaofeiyu_listen` 返回已退下，WorkBuddy 停止语音工具循环；麦克风和桌宠停止。下次使用时再说一次「开启小肥鱼语音」。
6. 首次安装/刚升级后，连接器在第一条消息里才连上时，WorkBuddy 可能提示“连接器已经连上，请回复‘继续’”；回一句「继续」即可（之后连接状态会保留，重启 WorkBuddy 后一般不再需要）。

## 实测记录（2026-12-18，WorkBuddy 5.13.2）

- 本地 MCP 连接成功（WorkBuddy 日志 `stdio-connected connector:xiaofeiyu-voice.xiaofeiyu`）。
- 对话内循环实测：`xiaofeiyu_listen` → 真实语音「小肥鱼」→「今天天气怎么样，over」→ WorkBuddy 在当前对话回答天气 → 调用 `xiaofeiyu_speak` 朗读摘要 → 自动再次调用 `xiaofeiyu_listen`；说「退下吧」后返回 DISMISSED，WorkBuddy 回复“小肥鱼已经退下了”。**全程无鼠标/键盘自动化，也没有 CLI 参与。**

## 已知边界

- WorkBuddy 的本地插件规范只支持技能、MCP 连接器和 CLI，不支持常驻 hooks/commands/agents；**智能体只在一轮对话/工具调用中执行**，所以语音循环必须由你在对话里发一次「开启小肥鱼语音」来启动；插件无法在 WorkBuddy 完全没有进行对话时自己提交新消息。
- 同一时间只允许一个语音会话（`dafeiyu-voice/workbuddy/runtime/mcp-voice.lock`）；如果另一个对话正在占用麦克风，工具会提示先在那里说“退下吧”。
- 这个本地插件在 **WorkBuddy AI 5.12.5** 的 `~/.workbuddy-ai` 中也已安装/注册（`enabledPlugins` 已启用）；但 AI 窗口未取得操作授权，**AI 版没有做端到端实测**，不能保证与普通版完全一致。
- 日志：`D:\dsh-workspace\dafeiyu-voice\workbuddy\runtime\mcp-server.log`；插件更新后如果技能或工具名有变化，请重新注册/校验。

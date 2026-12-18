# 小肥鱼语音助手 / Xiaofeiyu Voice Assistant

这是一个 WorkBuddy 本地插件。安装并启用后，**打开 WorkBuddy 即可语音使用**：WorkBuddy 启动时会自动连接插件的本地连接器，连接器在后台拉起语音循环和桌宠；直接喊 **「小肥鱼」** 唤醒 → 带 **`over`** 说完问题 → 朗读 1–2 句摘要 → 自动继续听下一句；说 **「退下吧」** 结束。桌宠（小肥鱼）也会出现。**不需要打开 DSH，不需要点击/输入文字，也不会控制鼠标键盘。**

也可以在对话里说/输入 **「开启小肥鱼语音」**：WorkBuddy 智能体会调用本插件提供的 MCP 工具，把回答直接写进当前对话，并朗读回答开头的 1–2 句口语摘要；说完「退下吧」后插件会自动恢复后台语音监听。

不需要打开 DSH，不需要鼠标/键盘自动化，也不需要单独登录 CLI；只依赖本机 WorkBuddy 桌面版、Python 和本仓库已有的语音模型。

## 组件

- **技能**：`skills/xiaofeiyu-voice/SKILL.md` —— 告诉 WorkBuddy 何时进入语音循环、每一轮如何调用工具，以及连接器尚未加载时如何重连并继续。
- **连接器（本地 MCP，stdio）**：`xiaofeiyu` —— `xiaofeiyu_listen`（等待唤醒/语音提问）、`xiaofeiyu_speak`（朗读摘要并继续监听）、`xiaofeiyu_status`。
- **图标**：`ai.workbuddy/assets/icon.svg`（生成的占位图标，可替换）。
- 无需授权（无 token / OAuth）。

## 运行前提（本机）

- WorkBuddy 桌面版（普通版；英文国际版 WorkBuddy AI 如使用同一 Agent Plugins 1.0 标准也可导入）。
- `python` 在 PATH 中（当前指向 `C:\Python313\python.exe`）。
- 本项目在 `D:\dsh-workspace\dafeiyu-voice`（`mcp.json` 的 `XIAOFEIYU_REPO` 与 `XIAOFEIYU_PYTHON` 可改）。模型、`.venv`、helper、桌宠脚本都在这个目录里。

## 使用

1. 在 WorkBuddy 的插件设置中启用 **小肥鱼语音助手**（本地插件市场 `workbuddy-plugins-local`）。如果刚注册插件，先完全退出并重新打开 WorkBuddy 一次。
2. **后台语音模式（默认自动）**：WorkBuddy 启动后，连接器的自动探活会启动插件的 MCP 服务，MCP 服务会自动拉起 `voice_bridge.py --backend cli --watch-workbuddy` 和桌宠。等 10–15 秒模型加载好，小人出现并待命后，直接说「小肥鱼」即可，不用发任何消息。回答由本机 WorkBuddy 完整版 CLI（登录配置在 `dafeiyu-voice/workbuddy/cli-home`）生成，只播报摘要；完整回答在 `dafeiyu-voice/workbuddy/runtime/last_reply.txt`。关闭 WorkBuddy 时后台语音会随之退出。
3. **对话内语音模式（可选）**：在对话里发 **「开启小肥鱼语音」**。插件会暂停后台语音并把麦克风交给当前对话的 WorkBuddy 智能体；它调用 `xiaofeiyu_listen` 等待语音，回答显示在当前对话并调用 `xiaofeiyu_speak` 朗读摘要，然后继续听下一句。说「退下吧」后恢复后台语音模式。
4. 如果启动后没有自动出现小人：在 WorkBuddy 对话里发送一次 **「开启小肥鱼语音」** 以触发连接器连接（首次安装/刚升级后可能需要在连接器连上后再回复一句「继续」）；之后重启 WorkBuddy 会直接自动启动。

> 实验记录（2026-12-18，WorkBuddy 5.13.2）：插件安装并重启后，WorkBuddy 启动即自动连接本地连接器 `xiaofeiyu-voice.xiaofeiyu`（日志 `stdio-connected`），后台语音桥接自动启动；在**没有向 WorkBuddy 发送任何消息**的情况下，真实扬声器/麦克风回环完成：`小肥鱼` → `今天天气怎么样，over` → 真实 WorkBuddy CLI 回复 → 摘要 SAPI 朗读 → 自动再次监听 → `退下吧` → `listening/已退下，等待唤醒词`。此外对话内 `xiaofeiyu_listen` → 回答 → `xiaofeiyu_speak` → 自动 `xiaofeiyu_listen` 循环也已实测通过（回答显示在 WorkBuddy 对话）。

## 工作方式与限制

- WorkBuddy 的本地插件规范只支持技能、MCP 连接器和 CLI，不支持常驻 hooks/commands/agents；所以由插件连接器在 WorkBuddy 启动时自动拉起语音服务（后台模式），或由技能通过 MCP 工具调用实现对话内模式，**不操作鼠标、不模拟键盘、不向 WorkBuddy 注入用户气泡**。对话内文字由 WorkBuddy 智能体产出。
- 后台语音模式的“大脑”是本仓库已登录的 WorkBuddy 完整版 CLI（`_wb_cli_full/codebuddy.exe` + `workbuddy/cli-home`），所以换机器/换版本时需要保证 `XIAOFEIYU_REPO` 指向的仓库和 CLI 登录可用；对话内模式则由当前 WorkBuddy 的智能体直接回答。
- `xiaofeiyu_listen` 会阻塞等待：默认最多 540 秒；如果 WorkBuddy 客户端/工具调用超时比这更短，会返回超时，重新调用即可继续。
- 麦克风、唤醒词、SAPI 朗读和桌宠复用 `dafeiyu-voice` 的 helper；同一时间只允许一个语音会话（`workbuddy/runtime/mcp-voice.lock`）。
- 首次启动要加载本地模型约 8–15 秒。日志：`D:\dsh-workspace\dafeiyu-voice\workbuddy\runtime\mcp-server.log`。
- 这是一次实验性的本地插件：如升级 WorkBuddy 后插件工具名或本地插件目录规则变化，需重新校验/注册。

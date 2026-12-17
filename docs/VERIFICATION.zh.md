# 验证记录

日期：2026-12-17（Asia/Shanghai）。环境：Windows 64 位，DSH Desktop `0.3.0-rc.2`（profile `desktop`），本项目本地目录 bundle。麦克风为 Realtek 内置麦克风阵列，输出为 Realtek 扬声器；测试语音由 Windows SAPI `Microsoft Huihui Desktop` 合成并通过真实扬声器播放（不是真人录音）。

本页记录发布到 GitHub 前的最终验证结果。完整的 helper 测试细节见 [tests/audio/TEST_REPORT.md](../tests/audio/TEST_REPORT.md)。

## 1. 自动测试（2026-12-17 18:28–18:29 最终重跑）

| 套件 | 结果 | 说明 |
| --- | --- | --- |
| `node --test tests/plugin/*.test.mjs` | **84/84 通过** | 配置归一化、摘要提取预算、简洁口播、`lastReply` 原文保留、prompt 段范围与注销、会话路由、回复等待、朗读回退、桥接进程等 |
| `tests/audio/run_tests.py` | **28/28 通过，`SUITE_EXIT=0`** | core 12、离线 KWS+SenseVoice 4、NDJSON 协议 7、真实播放/SAPI/取消 1、真实扬声器→麦克风回环 4；分组用时 0.8 / 9.8 / 32.8 / 13.5 / 88.5 秒 |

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

## 5. 安装/启用状态

- 本地以目录 bundle 方式安装到 DSH profile `desktop`，`plugin_manager install_bundle` 返回 `application: applied`、无 warnings；重新启用后 helper 以基础 Python 启动、`ready: true`、状态 `listening`。
- 最终配置 `cordis.patch.yml` 的 `config` 为 `{}`；helper 的 Python 可执行文件由 `.venv/pyvenv.cfg` 中的基础解释器自动探测（也可用 `pythonPath` 或 `DAFEIYU_PYTHON` 覆盖）。
- 本机验证结束后，插件已重新启用，helper 等待下一次「大肥鱼」唤醒；`runtime/` 是本地运行产物，不随 Git 仓库提交。

## 6. 未覆盖与注意事项

- 没有完整退出并重启 DSH Desktop 后再验证；也没有在其它 Windows 机器、Linux 或 macOS 上验证。
- 没有用真人录音机器批量抽测口音、距离、噪声；回环测试使用合成语音。实际识别受麦克风增益和环境影响。
- 模型、Python 依赖与 DSH 账号登录状态不在仓库内；换机器需要重新运行 `tools/setup.ps1` 并完成 DSH 登录/插件安装。
- `conciseReplies: false` 的全文朗读回退链由单元测试覆盖，默认简洁模式的实机验证如上。

# 本地模型目录 / Local models

模型二进制不提交到 Git（体积与上游分发约定原因）。首次克隆后，在仓库根目录运行安装脚本即可自动创建 `.venv`、下载 Python 依赖并把两个模型放到本目录：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\setup.ps1
```

也可以手动下载并解压到下面的固定布局：

| 目录 | 用途 | 文件 |
| --- | --- | --- |
| `models/kws-wenetspeech/` | 中文唤醒词 KWS（WenetSpeech Zipformer 3.3M） | `encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx`、`decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx`、`joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx`、`tokens.txt` |
| `models/sensevoice-int8/` | 本地中英混合语音识别（SenseVoice int8） | `model.int8.onnx`、`tokens.txt` |

## 来源与许可

- KWS：[`pkufool/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01`](https://www.modelscope.cn/models/pkufool/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01)（ModelScope），Apache-2.0。
- SenseVoice：[`pengzhendong/sherpa-onnx-sense-voice-zh-en-ja-ko-yue`](https://www.modelscope.cn/models/pengzhendong/sherpa-onnx-sense-voice-zh-en-ja-ko-yue)（ModelScope），Apache-2.0。

`tools/setup.ps1` 记录实际下载地址。`helper/audio_core.py` 会在启动时按唤醒词动态生成 `models/kws-wenetspeech/keywords.txt`（默认内容 `d à f éi y ú @大肥鱼`，无 BOM UTF-8）。

模型文件仅在本机用于离线唤醒与转写；麦克风原始音频不会上传。

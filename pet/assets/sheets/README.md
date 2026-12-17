# 桌面小人透明动画素材来源与署名

这里的 7 张 WebP 是 DeepSeek 鲸鱼娘「蓝毛小女仆」（蓝色大肥鱼）的透明动画精灵表，来自：

- 上游素材仓库：<https://github.com/PC2005-cloud/dsh-pet>
  （`dsh-pet/assets/webm/*.webm`，透明 VP9 动画；代码为 MIT）
- 透明精灵表转换：<https://github.com/hunmer/aboutme-pets>
  （`pets/dsh/spritesheet/*.webp`，FFmpeg 转成 640×360 / 12 fps 精灵图）
- 在线动作预览：<https://aigengtu.com/pet-anims>

角色形象来自社区同人设定「溟月 / DeepSeek娘（鲸鱼娘、大肥鱼）」：最早由上善无形创作「溟月」，后由 ZipZipPipe 融入 DeepSeek 元素并穿上蓝白女仆装。不是 DeepSeek 官方素材。

## 授权

- `PC2005-cloud/dsh-pet` 的**代码**许可是 MIT。
- `hunmer/aboutme-pets` 的 README 写明：`pets/dsh` 素材来自上游，**禁止商用；二创在公开渠道须署名上游仓库**；上游 LICENSE 只覆盖代码、不覆盖素材限制。
- 「溟月」/ 鲸鱼娘角色形象按社区设定为 **CC BY-NC-SA 4.0**（署名、非商业、相同方式共享）。
- 因此这些动画素材**不适用本项目根目录的 MIT 许可**；这里仅按用户要求用于个人、非商用的桌面小人展示。公开分发请保留以上署名，商用或用于训练前请自行取得权利人许可。

## 本仓库用到的 7 个动作

| 小人状态 | 上游动作 | 源文件 | 输出 |
| --- | --- | --- | --- |
| 待命 `idle` | 待机呼吸休闲 | `idle.webp` | `../states/idle.png`（60 帧） |
| 等待 `waiting` | 东张西望 | `waiting.webp` | `../states/waiting.png`（60 帧） |
| 工作 `working` | 工作状态-思考冒泡 | `working.webp` | `../states/working.png`（60 帧） |
| 回复 `replying` | 点击回应-开心跃动 | `replying.webp` | `../states/replying.png`（60 帧） |
| 启动 `starting` | 超大伸懒腰 | `starting.webp` | `../states/starting.png`（60 帧） |
| 出错 `error` | 工作状态-垂头叹气冒汗 | `error.webp` | `../states/error.png`（30 帧） |
| 暂停 `paused` | 原地小憩沉眠 | `paused.webp` | `../states/paused.png`（60 帧） |

## 处理方式

`tools/make_pet_animations.py` 把每张 8 列精灵表按行展开，读取原始 120 帧（出错动作为 59 帧），每隔一帧取一帧（60 帧 / 30 帧），统一裁出 640×360 中的方形区域 `(150, 10, 490, 350)`，缩放到 144×144 的带 alpha PNG，排成横向帧条。WPF 端用 `CroppedBitmap` 每 1/12 秒切一帧循环。没有重画、改色或生成新画；只是抽帧与裁切缩放。

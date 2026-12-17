/**
 * System-prompt guidance injected only for the dedicated voice session.
 *
 * The full assistant reply stays in the DSH transcript untouched. To keep the
 * spoken answer short, the model is asked to lead with a self-contained one or
 * two sentence paragraph; the plugin reads that paragraph aloud and leaves the
 * remaining detail on screen.
 */

export const VOICE_PROMPT_SECTION_NAME = 'dafeiyu:voice-reply-style'

/** Nonempty retirement notice required by DSH's prompt-section registry. */
export const VOICE_PROMPT_RETIREMENT = 'The Dafeiyu voice reply formatting instructions no longer apply.'

export const VOICE_REPLY_GUIDANCE = [
  '## 语音回答格式',
  '当前会话由“大肥鱼”语音唤醒触发。用户既能看到完整文字回答，也会听到语音播报。',
  '每次回答都按以下顺序写：',
  '1. 第一段必须是 1–2 句适合朗读的简短口播摘要，直接给出结论或关键信息，尽量不超过约 80 个汉字；不要使用 Markdown 标记、列表、代码、链接或客套话。',
  '2. 空一行后，再给出完整、详细的文字回答，可按正常方式使用标题、列表、表格、代码块等；详细内容可以完整展开，不受口播长度限制。',
  '语音只会朗读第一段；之后的所有内容只显示在会话中，不会被读出来。第一段必须能独立回答用户的问题。',
].join('\n')

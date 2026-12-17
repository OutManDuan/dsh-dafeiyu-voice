/** Text helpers: Markdown cleanup, safe truncation, and TTS chunking. */

/**
 * Clip text to a UTF-16 length without splitting a surrogate pair.
 * @param {unknown} value Input text.
 * @param {number} maxLength Maximum length including ellipsis.
 * @param {{ ellipsis?: string }} [options] Suffix options.
 * @returns {string} Clipped text.
 */
export function clipText(value, maxLength, { ellipsis = '…' } = {}) {
  const text = String(value ?? '')
  if (!Number.isFinite(maxLength) || maxLength <= 0) return ''
  if (text.length <= maxLength) return text
  let end = ellipsis ? maxLength - ellipsis.length : maxLength
  if (end < 1) { end = Math.max(1, maxLength); return text.slice(0, end) }
  const code = text.charCodeAt(end - 1)
  if (code >= 0xd800 && code <= 0xdbff) end -= 1
  return `${text.slice(0, end)}${ellipsis}`
}

/**
 * Collapse whitespace and bound a text for one-line logs or event entries.
 * @param {unknown} value Input text.
 * @param {number} [maxLength] Maximum length.
 * @returns {string} Summary text.
 */
export function summarizeText(value, maxLength = 160) {
  const clean = String(value ?? '').replace(/\s+/g, ' ').trim()
  return clipText(clean, maxLength)
}

/**
 * Truncate text for the helper's SAPI `say` fallback (about 1000 characters).
 * @param {unknown} value Input text.
 * @param {number} [maxChars] Maximum length.
 * @returns {string} Truncated text.
 */
export function truncateText(value, maxChars = 1000) {
  const text = String(value ?? '').trim()
  if (!Number.isInteger(maxChars) || maxChars <= 0) return ''
  return clipText(text, maxChars, { ellipsis: '…' })
}

/**
 * Remove common Markdown syntax so plain text can be sent to speech synthesis
 * providers that speak markup literally, or to the SAPI fallback.
 * @param {unknown} markdown Assistant message text.
 * @returns {string} Plain text for speaking.
 */
export function stripMarkdown(markdown) {
  let text = String(markdown ?? '').replace(/\r\n?/g, '\n')
  // Code fence markers are dropped; code content is kept (it is still read as text).
  text = text.replace(/^[ \t]*(?:```|~~~).*$/gm, '')
  // Images and links.
  text = text.replace(/!\[([^\]]*)\]\([^)\n]*\)/g, '$1')
  text = text.replace(/\[([^\]\n]+)\]\([^)\n]*\)/g, '$1')
  text = text.replace(/\[([^\]\n]+)\]\[[^\]\n]*\]/g, '$1')
  text = text.replace(/^[ \t]{0,3}\[[^\]\n]+\]:[ \t]*\S.*$/gm, '')
  // Headings, blockquotes, horizontal rules, table separators and pipes.
  text = text.replace(/^[ \t]{0,3}#{1,6}[ \t]+/gm, '')
  text = text.replace(/[ \t]+#+[ \t]*$/gm, '')
  text = text.replace(/^[ \t]{0,3}(?:>[ \t]?)+/gm, '')
  text = text.replace(/^[ \t]{0,3}(?:[-*_][ \t]*){3,}$/gm, '')
  text = text.replace(/^[ \t]*\|?[ \t]*:?-{2,}:?[ \t]*(?:\|[ \t]*:?-{2,}:?[ \t]*)*\|?[ \t]*$/gm, '')
  text = text.replace(/^[ \t]*\|(.+)\|[ \t]*$/gm, (_, inner) => ` ${inner.split('|').join(' ')} `)
  // List markers.
  text = text.replace(/^[ \t]*[-*+][ \t]+/gm, '')
  text = text.replace(/^[ \t]*\d+[.)][ \t]+/gm, '')
  // Inline code and emphasis.
  text = text.replace(/`([^`\n]+)`/g, '$1').replace(/`+/g, '')
  text = text.replace(/\*\*\*([^*\n]+)\*\*\*/g, '$1')
  text = text.replace(/\*\*([^*\n]+)\*\*/g, '$1')
  text = text.replace(/__([^_\n]+)__/g, '$1')
  text = text.replace(/~~([^~\n]+)~~/g, '$1')
  text = text.replace(/(^|[^\w*])\*(?!\s)([^*\n]+?)\*(?!\w)/g, '$1$2')
  text = text.replace(/(^|[^\w_])_(?!\s)([^_\n]+?)_(?!\w)/g, '$1$2')
  // Simple HTML tags and the most common entities.
  text = text.replace(/<\/?[a-zA-Z][^>\n]*>/g, '')
  text = text.replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'")
  // Normalize whitespace while keeping paragraph breaks.
  text = text.split('\n').map(line => line.replace(/[ \t]+/g, ' ').trim()).join('\n')
  text = text.replace(/\n{3,}/g, '\n\n').trim()
  return text
}

/**
 * Split plain text into chunks no longer than `maxCharacters` UTF-16 code units,
 * preferring sentence punctuation and whitespace boundaries.
 * @param {unknown} text Plain text.
 * @param {number} maxCharacters Provider text limit.
 * @returns {string[]} Chunks in reading order.
 */
export function splitTextForTts(text, maxCharacters) {
  const limit = Number.isInteger(maxCharacters) && maxCharacters > 0 ? maxCharacters : 1000
  let rest = String(text ?? '').trim()
  const chunks = []
  while (rest.length > limit) {
    let cut = limit
    const code = rest.charCodeAt(cut - 1)
    if (cut > 1 && code >= 0xd800 && code <= 0xdbff) cut -= 1
    const windowText = rest.slice(0, cut)
    let boundary = -1
    const punct = /[。！？!?；;.\n]/g
    let match
    while ((match = punct.exec(windowText)) !== null) boundary = match.index + 1
    if (boundary < Math.max(1, Math.floor(cut * 0.4))) {
      boundary = -1
      const ws = Math.max(windowText.lastIndexOf(' '), windowText.lastIndexOf('\n'), windowText.lastIndexOf('\t'))
      if (ws > 0) boundary = ws + 1
    }
    if (boundary <= 0 || boundary > cut) boundary = cut
    const piece = rest.slice(0, boundary).trim()
    if (piece) chunks.push(piece)
    rest = rest.slice(boundary).trimStart()
  }
  if (rest) chunks.push(rest)
  return chunks
}

/** Maximum number of sentences read aloud from the first paragraph. */
export const VOICE_SUMMARY_MAX_SENTENCES = 2
/** Default maximum characters read aloud for one reply. */
export const DEFAULT_VOICE_SUMMARY_MAX_CHARS = 120

function clipToSentenceBudget(text, maxSentences, maxChars) {
  const chars = Array.from(text)
  let out = ''
  let length = 0
  let sentences = 0
  for (let index = 0; index < chars.length; index += 1) {
    const char = chars[index]
    out += char
    length += 1
    const next = chars[index + 1]
    const dotBoundary = char === '.' && (next === undefined || /\s/.test(next) || next === '"' || next === "'" || next === '”' || next === '’')
    const hardBoundary = char === '。' || char === '！' || char === '？' || char === '!' || char === '?'
    if (hardBoundary || dotBoundary) {
      // Keep closing quotes/brackets that belong to the sentence.
      while (index + 1 < chars.length && '”’"\'）)]】'.includes(chars[index + 1])) {
        index += 1
        out += chars[index]
        length += 1
      }
      sentences += 1
      if (sentences >= maxSentences) break
    }
    if (length >= maxChars) break
  }
  let result = out.trim()
    .replace(/\s+([，。！？；：])/g, '$1')
    .replace(/([，。！？；：])\s+/g, '$1')
  const resultChars = Array.from(result)
  if (resultChars.length > maxChars) {
    result = `${resultChars.slice(0, Math.max(0, maxChars - 1)).join('').trimEnd()}…`
  } else if (length < Array.from(text).length && !/[。！？.!?…]$/.test(result)) {
    result = `${resultChars.slice(0, Math.max(0, maxChars - 1)).join('').trimEnd()}…`
  }
  return result
}

/**
 * Pick the short spoken part of a voice-session answer.
 *
 * The voice-session prompt asks the model to lead with a one/two-sentence
 * summary paragraph followed by the full answer. This helper takes the first
 * non-heading paragraph, converts Markdown to plain text, and enforces a hard
 * sentence and character budget. The original reply is never modified; it is
 * what DSH displays verbatim in the transcript.
 *
 * @param {unknown} markdown Full assistant reply.
 * @param {{ maxChars?: number, maxSentences?: number }} [options] Budgets.
 * @returns {string} Plain text suitable for speech, or '' when nothing readable remains.
 */
export function extractSpokenSummary(
  markdown,
  { maxChars = DEFAULT_VOICE_SUMMARY_MAX_CHARS, maxSentences = VOICE_SUMMARY_MAX_SENTENCES } = {},
) {
  const source = String(markdown ?? '').replace(/\r\n?/g, '\n').trim()
  if (!source) return ''
  const charLimit = Number.isFinite(maxChars) && maxChars > 0 ? Math.floor(maxChars) : DEFAULT_VOICE_SUMMARY_MAX_CHARS
  const sentenceLimit = Number.isFinite(maxSentences) && maxSentences > 0
    ? Math.floor(maxSentences)
    : VOICE_SUMMARY_MAX_SENTENCES

  const blocks = source.split(/\n[ \t]*\n+/).map(block => block.trim()).filter(Boolean)
  const isHeadingOnly = (block) => block
    .split('\n')
    .map(line => line.trim())
    .filter(Boolean)
    .every(line => /^#{1,6}\s+\S/.test(line))
  const isCodeBlock = (block) => /^(?:```|~~~)/.test(block)
  const candidate = blocks.find(block => !isHeadingOnly(block) && !isCodeBlock(block)) ?? blocks[0] ?? source
  let plain = stripMarkdown(candidate).replace(/\s+/g, ' ').trim()
  if (!plain) plain = stripMarkdown(source).replace(/\s+/g, ' ').trim()
  if (!plain) return ''
  return clipToSentenceBudget(plain, sentenceLimit, charLimit)
}

/**
 * Short, friendly Chinese sentence spoken through SAPI when a request fails.
 * @param {{ code?: string, message?: string }} failure Normalized failure.
 * @returns {string} Spoken notice.
 */
export function failureSpeechText(failure) {
  switch (failure?.code) {
    case 'reply-timeout':
      return '等待回复超时了，请再说一次。'
    case 'turn-error':
      return '抱歉，助手处理时出错了。'
    case 'turn-aborted':
      return '这一轮回复被取消了。'
    case 'turn-blocked':
      return '这轮回复被阻止了。'
    case 'empty-reply':
      return '助手这次没有返回文字回复。'
    case 'prompt-failed':
    case 'prompt-rejected':
      return '把问题发给助手时失败了。'
    case 'session-create-failed':
    case 'session-resolve-failed':
      return '创建或打开语音会话失败了。'
    default:
      return clipText(`处理失败：${failure?.message ?? '未知错误'}`, 200)
  }
}

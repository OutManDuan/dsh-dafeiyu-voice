/**
 * Speech synthesis chains.
 *
 * Concise default: DSH textToSpeech on the short spoken summary -> caller SAPI.
 * Full legacy mode: DSH readAloud -> DSH textToSpeech -> caller SAPI.
 */

import { VoiceError, abortError, errorMessage } from './errors.js'
import { stripMarkdown, splitTextForTts } from './text.js'

function checkAbort(signal) {
  if (signal?.aborted) throw abortError(signal)
}

function pcmFromBase64Frame(frame) {
  if (!frame || typeof frame.pcm !== 'string' || frame.pcm.length === 0) return null
  const buf = Buffer.from(frame.pcm, 'base64')
  return buf.length > 0 ? buf : null
}

/**
 * Read aloud one finalized assistant message through DSH's readAloud service,
 * concatenating all planned segments into one s16le mono PCM buffer.
 * @param {object} options Options.
 * @param {any} options.readAloud readAloud service (or undefined).
 * @param {string} options.sessionId Session id.
 * @param {string | null | undefined} options.messageId Assistant message id.
 * @param {AbortSignal} [options.signal] Cancellation signal.
 * @param {{ debug?: Function, info?: Function, warn?: Function, error?: Function }} [options.logger] Logger wrapper.
 * @returns {Promise<{ engine: 'readAloud', pcm: Buffer, sampleRate: number, voice?: string, segments: number }>}
 */
export async function attemptReadAloud({ readAloud, sessionId, messageId, signal, logger }) {
  checkAbort(signal)
  if (!messageId) throw new VoiceError('readaloud-unavailable', '缺少 assistant messageId，无法使用官方朗读')
  if (!readAloud || typeof readAloud.plan !== 'function' || typeof readAloud.synthesize !== 'function') {
    throw new VoiceError('readaloud-unavailable', 'DSH 官方朗读服务 readAloud 不可用')
  }
  const plan = await readAloud.plan({ sessionId, messageId }, signal)
  checkAbort(signal)
  if (!plan || typeof plan !== 'object' || !Array.isArray(plan.segments)) {
    throw new VoiceError('readaloud-failed', '官方朗读返回的朗读计划无效')
  }
  if (plan.segments.length === 0) {
    throw new VoiceError('readaloud-empty', '官方朗读未切分出可朗读内容')
  }
  const sampleRate = Number(plan.sampleRate)
  if (!Number.isFinite(sampleRate) || sampleRate <= 0) {
    throw new VoiceError('readaloud-failed', `官方朗读返回的采样率无效: ${String(plan.sampleRate)}`)
  }
  const buffers = []
  for (const segment of plan.segments) {
    checkAbort(signal)
    if (!segment || !Number.isInteger(segment.start) || !Number.isInteger(segment.end) || segment.end <= segment.start) {
      throw new VoiceError('readaloud-failed', '官方朗读返回的分段范围无效')
    }
    const frames = readAloud.synthesize({
      sessionId,
      messageId,
      seq: plan.seq,
      start: segment.start,
      end: segment.end,
      voice: plan.voice,
    }, signal)
    let produced = 0
    for await (const frame of frames) {
      checkAbort(signal)
      const chunk = pcmFromBase64Frame(frame)
      if (chunk) {
        buffers.push(chunk)
        produced += chunk.length
      }
    }
    if (produced === 0) logger?.debug?.(`[speak] readAloud 分段 ${segment.start}-${segment.end} 未产生音频`)
  }
  if (buffers.length === 0) throw new VoiceError('readaloud-empty', '官方朗读未返回音频数据')
  let pcm = Buffer.concat(buffers)
  if (pcm.length === 0) throw new VoiceError('readaloud-empty', '官方朗读未返回音频数据')
  if (pcm.length % 2 === 1) pcm = pcm.subarray(0, pcm.length - 1)
  if (pcm.length === 0) throw new VoiceError('readaloud-empty', '官方朗读返回的音频为空')
  return {
    engine: 'readAloud',
    pcm,
    sampleRate: Math.round(sampleRate),
    ...(typeof plan.voice === 'string' ? { voice: plan.voice } : {}),
    segments: plan.segments.length,
  }
}

function toBuffer(bytes) {
  if (bytes instanceof Uint8Array) return Buffer.from(bytes.buffer, bytes.byteOffset, bytes.byteLength)
  if (ArrayBuffer.isView(bytes)) return Buffer.from(bytes.buffer, bytes.byteOffset, bytes.byteLength)
  if (bytes instanceof ArrayBuffer) return Buffer.from(bytes)
  return null
}

/**
 * Speak plain text through DSH's textToSpeech service, using the selected
 * provider, its saved voice, and text chunking for its `maxCharacters` limit.
 * @param {object} options Options.
 * @param {any} options.textToSpeech textToSpeech service (or undefined).
 * @param {string} options.text Plain text to speak.
 * @param {AbortSignal} [options.signal] Cancellation signal.
 * @param {{ debug?: Function, info?: Function, warn?: Function, error?: Function }} [options.logger] Logger wrapper.
 * @returns {Promise<{ engine: 'textToSpeech', pcm: Buffer, sampleRate: number, providerId: string, chunks: number }>}
 */
export async function attemptTextToSpeech({ textToSpeech, text, signal, logger }) {
  checkAbort(signal)
  const plain = typeof text === 'string' ? text : ''
  if (plain.trim().length === 0) throw new VoiceError('tts-empty', '没有可朗读的文本')
  if (!textToSpeech
    || typeof textToSpeech.snapshot !== 'function'
    || typeof textToSpeech.resolve !== 'function'
    || typeof textToSpeech.synthesize !== 'function') {
    throw new VoiceError('tts-unavailable', 'DSH 语音合成服务 textToSpeech 不可用')
  }
  const snapshot = textToSpeech.snapshot()
  const providers = snapshot && Array.isArray(snapshot.providers) ? snapshot.providers : []
  const provider = providers.find(item => item && item.id === snapshot.selected)
  if (!provider) {
    throw new VoiceError('tts-unavailable', `未找到所选的语音合成提供方: ${String(snapshot?.selected)}`)
  }
  const availability = provider.availability ?? { phase: 'ready' }
  if (availability.phase !== 'ready') {
    const extra = availability.reason ? `: ${availability.reason}` : (availability.message ? `: ${availability.message}` : '')
    throw new VoiceError('tts-unavailable', `语音合成提供方未就绪（${String(availability.phase)}${extra}）`)
  }
  const sampleRate = Number(provider.audio?.sampleRate)
  if (!Number.isFinite(sampleRate) || sampleRate <= 0) {
    throw new VoiceError('tts-failed', '语音合成提供方未声明有效采样率')
  }
  if (provider.audio?.encoding && provider.audio.encoding !== 'pcm-s16le') {
    throw new VoiceError('tts-failed', `不支持的音频编码: ${String(provider.audio.encoding)}`)
  }
  const maxCharacters = Number.isInteger(provider.maxCharacters) && provider.maxCharacters > 0 ? provider.maxCharacters : 1000
  const chunks = splitTextForTts(plain, maxCharacters)
  if (chunks.length === 0) throw new VoiceError('tts-empty', '没有可朗读的文本')
  const all = []
  for (const chunk of chunks) {
    checkAbort(signal)
    const request = { text: chunk }
    if (typeof provider.voice === 'string' && provider.voice.length > 0) request.voice = provider.voice
    const spec = textToSpeech.resolve(request)
    const parts = []
    for await (const bytes of textToSpeech.synthesize(spec, signal)) {
      checkAbort(signal)
      const buffer = toBuffer(bytes)
      if (buffer && buffer.length > 0) parts.push(Buffer.from(buffer))
    }
    if (parts.length === 0) continue
    const joined = Buffer.concat(parts)
    if (joined.length > 0) all.push(joined)
  }
  if (all.length === 0) throw new VoiceError('tts-empty', '语音合成未返回音频数据')
  let pcm = Buffer.concat(all)
  if (pcm.length % 2 === 1) pcm = pcm.subarray(0, pcm.length - 1)
  if (pcm.length === 0) throw new VoiceError('tts-empty', '语音合成返回的音频为空')
  logger?.debug?.(`[speak] textToSpeech 合成完成 provider=${String(provider.id)} chunks=${chunks.length} rate=${Math.round(sampleRate)} bytes=${pcm.length}`)
  return {
    engine: 'textToSpeech',
    pcm,
    sampleRate: Math.round(sampleRate),
    providerId: String(provider.id),
    chunks: chunks.length,
  }
}

function safeGet(getter) {
  try { return typeof getter === 'function' ? getter() : undefined } catch { return undefined }
}

/**
 * Synthesize a reply. In concise mode (the default), only `spokenText` is sent to
 * DSH textToSpeech, so the detailed transcript can stay fully visible without
 * being read out. In full mode, DSH readAloud is tried first and then textToSpeech.
 * Does not perform the SAPI `say` fallback; on total synthesis failure it throws
 * `speech-synthesis-failed` with `details.failures` so the caller can use SAPI.
 * @param {object} options Options.
 * @param {() => any} [options.getReadAloud] Lazy readAloud getter.
 * @param {() => any} [options.getTextToSpeech] Lazy textToSpeech getter.
 * @param {string} options.sessionId Session id.
 * @param {string | null} [options.messageId] Assistant message id.
 * @param {string} options.text Raw assistant reply text.
 * @param {string} [options.plainText] Pre-cleaned plain text.
 * @param {string} [options.spokenText] Short plain-text summary to speak in concise mode.
 * @param {boolean} [options.concise] Whether to speak only the short summary.
 * @param {AbortSignal} [options.signal] Cancellation signal.
 * @param {{ debug?: Function, info?: Function, warn?: Function, error?: Function }} [options.logger] Logger wrapper.
 * @returns {Promise<{ engine: 'readAloud' | 'textToSpeech', pcm: Buffer, sampleRate: number, failures: { engine: string, message: string }[] }>}
 */
export async function synthesizeReply({
  getReadAloud,
  getTextToSpeech,
  sessionId,
  messageId,
  text,
  plainText,
  spokenText,
  concise = true,
  signal,
  logger,
}) {
  const failures = []
  if (concise) {
    const summary = typeof spokenText === 'string' ? spokenText.trim() : ''
    if (!summary) {
      throw new VoiceError('empty-summary', '没有可朗读的简短摘要')
    }
    try {
      logger?.info?.('[speak] 使用 DSH textToSpeech 朗读简短口播摘要')
      const result = await attemptTextToSpeech({
        textToSpeech: safeGet(getTextToSpeech),
        text: summary,
        signal,
        logger,
      })
      return { ...result, failures }
    } catch (error) {
      if (signal?.aborted) throw abortError(signal)
      const message = errorMessage(error)
      failures.push({ engine: 'textToSpeech', message })
      logger?.warn?.(`[speak] textToSpeech 朗读摘要失败，将回退到 helper SAPI say: ${message}`)
    }
    throw new VoiceError(
      'speech-synthesis-failed',
      `语音合成失败：${failures.map(item => `${item.engine}: ${item.message}`).join('; ')}`,
      { failures },
    )
  }

  if (messageId) {
    try {
      logger?.info?.('[speak] 尝试使用 DSH 官方 readAloud 朗读回复')
      const result = await attemptReadAloud({ readAloud: safeGet(getReadAloud), sessionId, messageId, signal, logger })
      return { ...result, failures }
    } catch (error) {
      if (signal?.aborted) throw abortError(signal)
      const message = errorMessage(error)
      failures.push({ engine: 'readAloud', message })
      logger?.warn?.(`[speak] readAloud 不可用或失败，回退到 textToSpeech: ${message}`)
    }
  } else {
    failures.push({ engine: 'readAloud', message: '缺少 assistant messageId' })
    logger?.info?.('[speak] 缺少 messageId，跳过 readAloud')
  }

  const plain = typeof plainText === 'string' ? plainText : stripMarkdown(text)
  try {
    logger?.info?.('[speak] 尝试使用 DSH textToSpeech 朗读回复')
    const result = await attemptTextToSpeech({ textToSpeech: safeGet(getTextToSpeech), text: plain, signal, logger })
    return { ...result, failures }
  } catch (error) {
    if (signal?.aborted) throw abortError(signal)
    const message = errorMessage(error)
    failures.push({ engine: 'textToSpeech', message })
    logger?.warn?.(`[speak] textToSpeech 失败，将回退到 helper SAPI say: ${message}`)
  }

  throw new VoiceError(
    'speech-synthesis-failed',
    `语音合成失败：${failures.map(item => `${item.engine}: ${item.message}`).join('; ')}`,
    { failures },
  )
}

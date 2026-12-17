/** Shared error types and formatting helpers for the voice plugin. */

export class VoiceError extends Error {
  /**
   * @param {string} code Stable machine-readable code.
   * @param {string} message Human-readable message.
   * @param {Record<string, unknown>} [details] Extra diagnostic facts.
   */
  constructor(code, message, details = {}) {
    super(message)
    this.name = 'VoiceError'
    this.code = code
    this.details = details
  }
}

/**
 * Turn any thrown value into a single-line, bounded message safe for logs and status.json.
 * @param {unknown} error Thrown value.
 * @param {number} [maxLength] Maximum length of the returned text.
 * @returns {string} Human-readable message.
 */
export function errorMessage(error, maxLength = 500) {
  let text
  if (typeof error === 'string') text = error
  else if (error && typeof error === 'object') {
    text = typeof error.message === 'string' ? error.message : String(error)
  } else text = String(error)
  text = text.replace(/\s+/g, ' ').trim()
  if (!text) text = '未知错误'
  if (maxLength > 0 && text.length > maxLength) {
    let end = maxLength - 1
    const code = text.charCodeAt(end - 1)
    if (code >= 0xd800 && code <= 0xdbff) end -= 1
    text = `${text.slice(0, end)}…`
  }
  return text
}

/**
 * Normalize a thrown value into `{ code, message }` for status and events.
 * @param {unknown} error Thrown value.
 * @returns {{ code: string, message: string }} Normalized failure.
 */
export function normalizeFailure(error) {
  if (error instanceof VoiceError) {
    return { code: error.code || 'query-failed', message: errorMessage(error) }
  }
  const code = error && typeof error === 'object' && typeof error.code === 'string' && /^[a-z][a-z0-9-]*$/i.test(error.code)
    ? error.code
    : 'query-failed'
  return { code, message: errorMessage(error) }
}

/**
 * Build a VoiceError representing an aborted operation.
 * @param {AbortSignal | undefined} signal Abort signal.
 * @returns {VoiceError} Error describing why the operation stopped.
 */
export function abortError(signal) {
  const reason = signal?.reason
  if (reason instanceof VoiceError) return reason
  if (reason instanceof Error) return new VoiceError('aborted', `操作已取消：${errorMessage(reason)}`)
  return new VoiceError('aborted', '操作已取消')
}

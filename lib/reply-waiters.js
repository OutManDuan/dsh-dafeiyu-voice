/** Correlates a voice prompt's rpcId with its user/message, assistant messages, and turn/end. */

import { VoiceError } from './errors.js'

/**
 * Join the text blocks of an assistant message in content order.
 * @param {unknown} content Message content blocks.
 * @returns {string} Joined text, or an empty string when no text blocks exist.
 */
export function extractAssistantText(content) {
  if (!Array.isArray(content)) return ''
  let text = ''
  for (const block of content) {
    if (block && block.type === 'text' && typeof block.text === 'string') text += block.text
  }
  return text
}

export class ReplyWaiterRegistry {
  /**
   * @param {object} [options] Registry options.
   * @param {typeof setTimeout} [options.setTimeoutImpl] Timer implementation.
   * @param {typeof clearTimeout} [options.clearTimeoutImpl] Timer cleanup implementation.
   * @param {() => number} [options.now] Clock returning epoch milliseconds.
   */
  constructor({ setTimeoutImpl = setTimeout, clearTimeoutImpl = clearTimeout, now = () => Date.now() } = {}) {
    this.setTimeoutImpl = setTimeoutImpl
    this.clearTimeoutImpl = clearTimeoutImpl
    this.now = now
    this.waiters = new Map()
  }

  /** @returns {number} Number of pending waiters. */
  get size() { return this.waiters.size }

  /**
   * Register a waiter before calling `sessionController.prompt()`. No events are
   * collected until a `user/message` whose `source.rpcId` equals `requestId`
   * arrives for `sessionId`; older queued turns are therefore ignored.
   * @param {{ sessionId: string, requestId: string, timeoutMs?: number }} options Waiter options.
   * @returns {{ sessionId: string, requestId: string, promise: Promise<{ messageId: string | null, text: string, sessionId: string, requestId: string, assistantMessages: number, userSeq: number | null, turnEndSeq: number | null }>, cancel: (reason?: unknown) => boolean }}
   */
  register({ sessionId, requestId, timeoutMs = 180_000 }) {
    if (typeof sessionId !== 'string' || sessionId.length === 0) throw new TypeError('sessionId must be a non-empty string')
    if (typeof requestId !== 'string' || requestId.length === 0) throw new TypeError('requestId must be a non-empty string')
    const key = `${sessionId}\u0000${requestId}`
    const previous = this.waiters.get(key)
    if (previous) this.#settle(previous, new VoiceError('superseded', '等待器被同一请求的新等待器取代'))
    const delay = Number.isFinite(timeoutMs) && timeoutMs > 0 ? Math.floor(timeoutMs) : 180_000
    let resolveFn
    let rejectFn
    const promise = new Promise((resolve, reject) => {
      resolveFn = resolve
      rejectFn = reject
    })
    // Mark rejections as observed even if a caller never awaits; awaiting the
    // original promise still observes the rejection normally.
    promise.catch(() => {})
    const waiter = {
      key,
      sessionId,
      requestId,
      timeoutMs: delay,
      createdAt: this.now(),
      phase: 'awaiting-user',
      settled: false,
      userSeq: null,
      messages: 0,
      lastText: null,
      timer: null,
      resolve: resolveFn,
      reject: rejectFn,
    }
    waiter.timer = this.setTimeoutImpl(() => {
      this.#settle(waiter, new VoiceError('reply-timeout', `等待助手回复超时（${Math.round(delay / 1000)} 秒）`, { timeoutMs: delay }))
    }, delay)
    this.waiters.set(key, waiter)
    return {
      sessionId,
      requestId,
      promise,
      cancel: (reason) => this.#cancel(waiter, reason),
    }
  }

  /**
   * Feed one durable session event. Events are routed only to waiters on that session.
   * @param {string} sessionId Session id.
   * @param {Record<string, any>} event Session event envelope `{ type, seq, time, data }`.
   * @returns {boolean} Whether any waiter consumed the event.
   */
  handleEvent(sessionId, event) {
    if (typeof sessionId !== 'string' || !event || typeof event !== 'object' || typeof event.type !== 'string') return false
    let consumed = false
    for (const waiter of [...this.waiters.values()]) {
      if (waiter.sessionId !== sessionId || waiter.settled) continue
      if (this.#apply(waiter, event)) consumed = true
    }
    return consumed
  }

  /**
   * Cancel one waiter.
   * @param {any} waiterHandle Handle returned by register().
   * @param {unknown} [reason] Cancellation reason.
   * @returns {boolean} Whether the waiter was still pending.
   */
  cancel(waiterHandle, reason) {
    if (!waiterHandle || typeof waiterHandle !== 'object') return false
    for (const waiter of [...this.waiters.values()]) {
      if (waiter.sessionId !== waiterHandle.sessionId && waiter.requestId !== waiterHandle.requestId) continue
      if (waiter.sessionId === waiterHandle.sessionId && waiter.requestId === waiterHandle.requestId) {
        return this.#cancel(waiter, reason)
      }
    }
    return false
  }

  /**
   * Cancel all waiters belonging to a request id (any session).
   * @param {string} requestId Request id.
   * @param {unknown} [reason] Cancellation reason.
   * @returns {number} Number of cancelled waiters.
   */
  cancelRequest(requestId, reason) {
    let count = 0
    for (const waiter of [...this.waiters.values()]) {
      if (waiter.requestId === requestId && this.#cancel(waiter, reason)) count += 1
    }
    return count
  }

  /**
   * Cancel every pending waiter (plugin disposal).
   * @param {unknown} [reason] Cancellation reason.
   * @returns {number} Number of cancelled waiters.
   */
  dispose(reason) {
    let count = 0
    for (const waiter of [...this.waiters.values()]) {
      if (this.#cancel(waiter, reason)) count += 1
    }
    return count
  }

  #cancel(waiter, reason) {
    const error = reason instanceof Error
      ? reason
      : new VoiceError('query-cancelled', typeof reason === 'string' && reason ? reason : '请求已取消')
    return this.#settle(waiter, error)
  }

  #settle(waiter, outcome) {
    if (waiter.settled) return false
    waiter.settled = true
    if (waiter.timer !== null) {
      this.clearTimeoutImpl(waiter.timer)
      waiter.timer = null
    }
    if (this.waiters.get(waiter.key) === waiter) this.waiters.delete(waiter.key)
    if (outcome instanceof Error) waiter.reject(outcome)
    else waiter.resolve(outcome)
    return true
  }

  #apply(waiter, event) {
    if (waiter.phase === 'awaiting-user') {
      if (event.type !== 'user/message') return false
      if (event.data?.source?.rpcId !== waiter.requestId) return false
      waiter.phase = 'collecting'
      waiter.userSeq = typeof event.seq === 'number' ? event.seq : null
      return true
    }
    if (event.type === 'assistant/message') {
      waiter.messages += 1
      const message = event.data?.message
      const text = extractAssistantText(message?.content)
      if (text.trim().length > 0) {
        waiter.lastText = {
          id: typeof message?.id === 'string' ? message.id : null,
          text,
          seq: typeof event.seq === 'number' ? event.seq : null,
        }
      }
      return true
    }
    if (event.type === 'turn/end') {
      const reason = event.data?.reason && typeof event.data.reason === 'object' ? event.data.reason : {}
      const kind = typeof reason.kind === 'string' ? reason.kind : 'unknown'
      const turnEndSeq = typeof event.seq === 'number' ? event.seq : null
      if (kind === 'completed') {
        if (waiter.lastText) {
          this.#settle(waiter, {
            ok: true,
            sessionId: waiter.sessionId,
            requestId: waiter.requestId,
            messageId: waiter.lastText.id,
            text: waiter.lastText.text,
            assistantMessages: waiter.messages,
            userSeq: waiter.userSeq,
            turnEndSeq,
          })
        } else {
          this.#settle(waiter, new VoiceError('empty-reply', '助手已结束本轮，但没有返回可朗读的文本', {
            kind, assistantMessages: waiter.messages,
          }))
        }
        return true
      }
      if (kind === 'error') {
        const detail = typeof reason.error?.message === 'string' && reason.error.message.trim()
          ? reason.error.message.trim()
          : '未知错误'
        this.#settle(waiter, new VoiceError('turn-error', `助手处理失败：${detail}`, {
          kind,
          llmCode: typeof reason.error?.code === 'string' ? reason.error.code : undefined,
          turnEndSeq,
        }))
        return true
      }
      if (kind === 'aborted') {
        const cause = typeof reason.reason?.kind === 'string' ? reason.reason.kind : 'unknown'
        this.#settle(waiter, new VoiceError('turn-aborted', `助手本轮回复已被取消（${cause}）`, { kind, cause, turnEndSeq }))
        return true
      }
      if (kind === 'blocked') {
        this.#settle(waiter, new VoiceError('turn-blocked', '助手本轮回复被阻止', { kind, turnEndSeq }))
        return true
      }
      this.#settle(waiter, new VoiceError(`turn-${kind}`, `助手本轮回复未正常完成（${kind}）`, { kind, turnEndSeq }))
      return true
    }
    return false
  }
}

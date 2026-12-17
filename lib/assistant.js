/** Serial voice-query coordinator: helper query -> DSH prompt -> final reply -> speech -> listen. */

import { randomUUID } from 'node:crypto'
import { VoiceError, errorMessage, normalizeFailure } from './errors.js'
import { ReplyWaiterRegistry } from './reply-waiters.js'
import { resolveTargetSession } from './session-router.js'
import { synthesizeReply as defaultSynthesizeReply } from './speech.js'
import { extractSpokenSummary, failureSpeechText, stripMarkdown, summarizeText, truncateText } from './text.js'
import { VOICE_PROMPT_RETIREMENT, VOICE_PROMPT_SECTION_NAME, VOICE_REPLY_GUIDANCE } from './voice-prompt.js'

const NOTIFY_FAILURE_CODES = new Set([
  'reply-timeout',
  'turn-error',
  'turn-aborted',
  'turn-blocked',
  'empty-reply',
  'prompt-failed',
  'prompt-rejected',
  'session-create-failed',
  'session-resolve-failed',
  'query-failed',
])

const NOOP_LOGGER = Object.freeze({
  debug: () => {},
  info: () => {},
  warn: () => {},
  error: () => {},
})

export class VoiceAssistant {
  /**
   * @param {object} options Dependencies (all injectable for tests).
   * @param {Record<string, any>} options.config Normalized config.
   * @param {{ debug?: Function, info?: Function, warn?: Function, error?: Function }} [options.logger] Logger wrapper.
   * @param {import('./runtime-store.js').RuntimeStore} options.store Runtime file store.
   * @param {import('./helper-bridge.js').HelperBridge} options.bridge Helper bridge.
   * @param {any} options.sessionController DSH session controller.
   * @param {any} options.workspaceRegistry DSH workspace registry.
   * @param {() => any} [options.getReadAloud] Lazy readAloud getter.
   * @param {() => any} [options.getTextToSpeech] Lazy textToSpeech getter.
   * @param {() => any} [options.getSystemPrompt] Lazy DSH systemPrompt registry getter.
   * @param {ReplyWaiterRegistry} [options.waiters] Reply waiter registry.
   * @param {() => string} [options.randomUUID] UUID generator.
   * @param {() => number} [options.now] Clock returning epoch milliseconds.
   * @param {{ synthesizeReply: Function }} [options.speech] Speech chain implementation.
   */
  constructor({
    config,
    logger = NOOP_LOGGER,
    store,
    bridge,
    sessionController,
    workspaceRegistry,
    getReadAloud = () => undefined,
    getTextToSpeech = () => undefined,
    getSystemPrompt = () => undefined,
    waiters = new ReplyWaiterRegistry(),
    randomUUID: uuid = () => randomUUID(),
    now = () => Date.now(),
    speech = { synthesizeReply: defaultSynthesizeReply },
  }) {
    this.config = config
    this.logger = logger ?? NOOP_LOGGER
    this.store = store
    this.bridge = bridge
    this.sessionController = sessionController
    this.workspaceRegistry = workspaceRegistry
    this.getReadAloud = getReadAloud
    this.getTextToSpeech = getTextToSpeech
    this.getSystemPrompt = getSystemPrompt
    this.promptSectionDisposer = null
    this.waiters = waiters
    this.uuid = uuid
    this.now = now
    this.speech = speech
    this.processing = false
    this.disposed = false
    this.started = false
    this.state = {}
    this.current = null
    this.currentTask = null
    this.disposePromise = null
    this.helperFatalPending = false
    this.status = this.#initialStatus()
  }

  #initialStatus() {
    return {
      state: 'starting',
      detail: '正在启动语音 helper',
      updatedAt: this.#iso(),
      processing: false,
      currentRequestId: null,
      sessionId: null,
      lastQuery: null,
      lastReply: null,
      lastReplyAt: null,
      lastError: null,
      lastErrorCode: null,
      lastErrorAt: null,
      lastSpeakEngine: null,
      lastSpokenAt: null,
      lastSpokenText: null,
      lastDurationMs: null,
      startedAt: null,
      speakReplies: this.config.speakReplies !== false,
      helper: {
        state: 'starting',
        ready: false,
        pid: null,
        inputDevice: null,
        outputDevice: null,
        wake: null,
        restarts: 0,
        lastError: null,
        lastFatal: null,
        lastExit: null,
        lastStatus: null,
        nextRestartAt: null,
        nextRestartInMs: null,
      },
    }
  }

  /** Load persisted state, write initial status, and launch the helper. */
  start() {
    if (this.disposed || this.started) return
    this.started = true
    try {
      this.state = this.store.readState()
    } catch (error) {
      this.logger.warn(`[session] 读取 runtime/state.json 失败: ${errorMessage(error)}`)
      this.state = {}
    }
    if (this.state.voiceSessionId) this.status.sessionId = this.state.voiceSessionId
    this.#installVoicePromptSection()
    this.status.startedAt = this.#iso()
    this.status.state = 'starting'
    this.status.detail = '正在启动语音 helper'
    this.store.appendEvent({ type: 'plugin/start', text: `dafeiyu-voice 已启动 keyword=${this.config.keyword ?? '(helper 默认)'}` })
    this.#flushStatus()
    this.bridge.start()
  }

  /**
   * Handle a helper process lifecycle event (starting / ready / exit).
   * @param {Record<string, any>} event Lifecycle event from HelperBridge.
   */
  handleHelperLifecycle(event) {
    if (this.disposed || !event || typeof event !== 'object') return
    const helper = this.status.helper
    if (event.type === 'starting') {
      this.helperFatalPending = false
      helper.state = 'starting'
      helper.ready = false
      helper.pid = event.pid ?? null
      helper.nextRestartAt = null
      helper.nextRestartInMs = null
      if (typeof event.restartCount === 'number') helper.restarts = event.restartCount
      if (!this.processing) {
        this.status.state = 'starting'
        this.status.detail = `正在启动语音 helper${helper.pid ? `（pid ${helper.pid}）` : ''}`
      }
      this.#flushStatus()
      return
    }
    if (event.type === 'ready') {
      this.helperFatalPending = false
      helper.state = 'ready'
      helper.ready = true
      helper.pid = event.pid ?? helper.pid
      helper.inputDevice = typeof event.inputDevice === 'string' && event.inputDevice ? event.inputDevice : null
      helper.outputDevice = typeof event.outputDevice === 'string' && event.outputDevice ? event.outputDevice : null
      helper.wake = typeof event.wake === 'string' && event.wake ? event.wake : null
      helper.lastError = null
      helper.nextRestartAt = null
      helper.nextRestartInMs = null
      if (typeof event.restartCount === 'number') helper.restarts = event.restartCount
      if (!this.processing) {
        this.status.state = 'listening'
        this.status.detail = '等待唤醒词'
      }
      this.store.appendEvent({
        type: 'helper/ready',
        text: `helper 就绪 input=${helper.inputDevice ?? ''} output=${helper.outputDevice ?? ''} wake=${helper.wake ?? ''}`,
        pid: helper.pid,
      })
      this.#flushStatus()
      return
    }
    if (event.type === 'exit') {
      helper.ready = false
      helper.pid = null
      helper.state = event.fatal ? 'fatal' : 'restarting'
      if (typeof event.restartCount === 'number') helper.restarts = event.restartCount
      helper.lastExit = {
        at: this.#iso(event.at ?? this.now()),
        code: event.code ?? null,
        signal: event.signal ?? null,
        error: event.error ?? null,
        fatal: !!event.fatal,
        spawnFailed: !!event.spawnFailed,
      }
      const restartMs = typeof event.restartInMs === 'number' ? event.restartInMs : null
      helper.nextRestartInMs = restartMs
      helper.nextRestartAt = restartMs !== null ? this.#iso(this.now() + restartMs) : null
      if (event.error) helper.lastError = event.error
      this.helperFatalPending = !!event.fatal && restartMs !== null
      const detail = `语音 helper 已退出（${event.error ? `error=${summarizeText(event.error, 80)}` : `code=${event.code ?? '-'} signal=${event.signal ?? '-'}`}）`
        + (restartMs !== null ? `，${restartMs}ms 后自动重启` : '')
        + (event.fatal ? '；上次运行报 fatal 错误' : '')
      if (!this.processing) {
        this.status.state = this.helperFatalPending ? 'fatal' : 'starting'
        this.status.detail = detail
      }
      this.store.appendEvent({
        type: 'helper/exit',
        reqId: this.current?.reqId ?? null,
        text: detail,
        code: event.code ?? null,
        restartInMs: restartMs,
        fatal: !!event.fatal,
      })
      this.#flushStatus()
    }
  }

  /**
   * Handle a parsed helper stdout message (wake / query / status / error).
   * `ready` and `speak_done` are handled inside HelperBridge.
   * @param {Record<string, any>} message Parsed helper message.
   */
  handleHelperMessage(message) {
    if (this.disposed || !message || typeof message !== 'object') return
    if (message.type === 'wake') {
      const mode = typeof message.mode === 'string' ? message.mode : 'unknown'
      this.logger.info(`[wake] 检测到唤醒词 mode=${mode}`)
      this.store.appendEvent({ type: 'wake', text: `唤醒 mode=${mode}`, mode })
      if (!this.processing) {
        this.status.detail = mode === 'one_shot'
          ? '已唤醒并识别到结束词 over，正在处理'
          : '对话已激活，等待你说 over 结束发言'
        this.#flushStatus()
      }
      return
    }
    if (message.type === 'query') {
      const text = typeof message.text === 'string' ? message.text.trim() : ''
      const mode = typeof message.mode === 'string' ? message.mode : 'unknown'
      if (!text) {
        this.logger.warn('[query] 收到空 query，已忽略并恢复监听')
        this.store.appendEvent({ type: 'query/empty', text: '忽略空 query', mode })
        if (!this.processing) this.bridge.send({ type: 'listen', mode: 'session' })
        return
      }
      if (this.processing) {
        // Deliberately no concurrent session write: ignore the new query while the
        // in-flight flow finishes (it will send `listen` itself).
        this.logger.warn(`[query] 正在处理上一条请求，忽略新 query: ${summarizeText(text, 80)}`)
        this.store.appendEvent({
          type: 'query/ignored-busy',
          reqId: this.current?.reqId ?? null,
          text: summarizeText(text, 120),
          mode,
        })
        return
      }
      const task = this.#runQuery({ text, mode })
      this.currentTask = task
      task.catch((error) => {
        this.logger.error(`[error] 语音请求任务异常: ${errorMessage(error)}`)
      })
      return
    }
    if (message.type === 'status') {
      const state = typeof message.state === 'string' ? message.state : ''
      const detail = typeof message.detail === 'string' ? message.detail : ''
      this.logger.debug(`[helper] 状态 ${state}${detail ? `: ${summarizeText(detail, 120)}` : ''}`)
      this.status.helper.lastStatus = { state, detail: summarizeText(detail, 200), at: this.#iso() }
      if (!this.processing) {
        if (state === 'session') {
          this.status.state = 'active'
          this.status.detail = detail === 'waiting_for_over'
            ? '对话中，等待你说 over 结束发言'
            : '对话中'
        } else if (state === 'listening') {
          this.status.state = 'listening'
          this.status.detail = detail === 'sleep' ? '已退下，等待唤醒词' : '等待唤醒词'
        }
      }
      this.#flushStatus()
      return
    }
    if (message.type === 'sleep') {
      const reason = typeof message.reason === 'string' && message.reason ? message.reason : 'dismissed'
      this.logger.info(`[sleep] 已退下 reason=${reason}，只保留“大肥鱼”唤醒监听`)
      this.store.appendEvent({
        type: 'sleep',
        reqId: this.current?.reqId ?? null,
        reason,
        text: reason === 'idle_timeout'
          ? '对话静默超时，自动退回唤醒待命'
          : '听到退下吧，结束本次对话并回到唤醒待命',
      })
      if (this.processing && reason === 'dismissed') {
        // “退下吧” is a local interrupt: it must cancel a pending DSH request
        // and any reply synthesis/playback, not just reset an idle session.
        this.#interruptForDismiss()
      }
      if (!this.processing) {
        this.#patchStatus({
          state: typeof this.bridge.isReady === 'function' && this.bridge.isReady()
            ? 'listening'
            : this.#nonProcessingState(),
          detail: reason === 'idle_timeout'
            ? '对话超时已退下，等待唤醒词'
            : '已退下，等待唤醒词',
        })
      }
      return
    }
    if (message.type === 'error') {
      const text = typeof message.message === 'string' && message.message.trim() ? message.message.trim() : 'helper 报告未知错误'
      const fatal = message.fatal === true
      this.status.helper.lastError = text
      if (fatal) {
        this.status.helper.lastFatal = { message: text, at: this.#iso() }
        this.status.helper.state = 'fatal'
        this.status.lastError = text
        this.status.lastErrorCode = 'helper-fatal'
        this.status.lastErrorAt = this.#iso()
        if (!this.processing) {
          this.status.state = 'fatal'
          this.status.detail = '语音 helper 发生致命错误'
        }
      }
      this.store.appendEvent({
        type: fatal ? 'helper/fatal' : 'helper/error',
        reqId: this.current?.reqId ?? null,
        text: summarizeText(text, 160),
        fatal,
      })
      this.#flushStatus()
    }
  }

  /**
   * Feed one durable DSH session event into the reply waiter registry.
   * @param {string} sessionId Session id.
   * @param {Record<string, any>} event Session event envelope.
   */
  handleSessionEvent(sessionId, event) {
    if (this.disposed) return
    try {
      this.waiters.handleEvent(sessionId, event)
    } catch (error) {
      this.logger.warn(`[error] 处理 session/event 失败: ${errorMessage(error)}`)
    }
  }

  /**
   * Local “退下吧” interrupt: cancel the in-flight DSH waiter/prompt, abort
   * speech synthesis and reject pending speak_done waiters. The helper has
   * already stopped playback and re-entered wake-word listening.
   */
  #interruptForDismiss() {
    const current = this.current
    if (!current || current.dismissed) return
    current.dismissed = true
    const reason = new VoiceError('dismissed', '听到“退下吧”，立即退下')
    this.logger.info(`[sleep] 本地“退下吧”打断当前请求 reqId=${current.reqId}`)
    this.store.appendEvent({
      type: 'query/dismissed',
      reqId: current.reqId,
      sessionId: current.sessionId,
      text: '听到“退下吧”：取消等待/朗读并立即回到唤醒待命',
    })
    if (current.waiter) {
      try { current.waiter.cancel(reason) } catch { /* ignore */ }
      current.waiter = null
    }
    if (current.controller && !current.controller.signal.aborted) {
      try { current.controller.abort(reason) } catch { /* ignore */ }
    }
    if (current.speakController && !current.speakController.signal.aborted) {
      try { current.speakController.abort(reason) } catch { /* ignore */ }
    }
    try { this.bridge.rejectAllPending?.(reason) } catch { /* ignore */ }
    const ready = typeof this.bridge.isReady === 'function' ? this.bridge.isReady() : false
    this.#patchStatus({
      state: ready ? 'listening' : this.#nonProcessingState(),
      detail: ready ? '已退下，等待唤醒词' : this.#nonProcessingDetail(),
    })
  }

  async #runQuery({ text, mode }) {
    if (this.disposed) return { ok: false, reqId: null }
    this.processing = true
    const reqId = `dafeiyu-${this.uuid()}`
    const startedAt = this.now()
    const controller = new AbortController()
    const current = {
      reqId, query: text, sessionId: null, waiter: null, controller, speakController: null, dismissed: false,
    }
    this.current = current
    let succeeded = false
    let failure = null
    try {
      this.logger.info(`[query] 开始处理 reqId=${reqId} mode=${mode} text=${summarizeText(text, 80)}`)
      this.store.appendEvent({ type: 'query', reqId, text: summarizeText(text, 160), mode })
      this.#patchStatus({
        state: 'processing',
        detail: '正在请求助手回复',
        processing: true,
        currentRequestId: reqId,
        lastQuery: text,
        lastReply: null,
        lastReplyAt: null,
        lastError: null,
        lastErrorCode: null,
        lastErrorAt: null,
        lastSpeakEngine: null,
        lastSpokenAt: null,
        lastSpokenText: null,
        lastDurationMs: null,
      })
      this.bridge.send({ type: 'mute', reason: 'processing' })

      const resolved = await resolveTargetSession({
        config: this.config,
        state: this.state,
        workspaceRegistry: this.workspaceRegistry,
        sessionController: this.sessionController,
        logger: this.logger,
      })
      if (this.disposed) throw new VoiceError('disposed', '插件已停用')
      current.sessionId = resolved.sessionId
      if (resolved.created) {
        this.state = { ...this.state, voiceSessionId: resolved.sessionId }
        try {
          this.state = this.store.writeState({ voiceSessionId: resolved.sessionId })
        } catch (error) {
          this.logger.warn(`[session] 写入 runtime/state.json 失败: ${errorMessage(error)}`)
        }
      }
      const sessionText = resolved.created
        ? `新建语音会话: ${resolved.sessionId}`
        : (resolved.source === 'config' ? `使用配置指定的会话: ${resolved.sessionId}` : `复用语音会话: ${resolved.sessionId}`)
      this.logger.info(`[session] ${sessionText}`)
      this.store.appendEvent({ type: 'session', reqId, sessionId: resolved.sessionId, text: sessionText, source: resolved.source })
      this.#patchStatus({ sessionId: resolved.sessionId, detail: '已定位语音会话，正在等待助手回复' })

      // Register the waiter BEFORE calling prompt so a fast user/message and reply
      // cannot slip past. It only starts collecting after our own rpcId appears.
      const waiter = this.waiters.register({
        sessionId: resolved.sessionId,
        requestId: reqId,
        timeoutMs: this.config.replyTimeoutMs,
      })
      current.waiter = waiter
      let promptPromise
      try {
        promptPromise = Promise.resolve(this.sessionController.prompt({
          requestId: reqId,
          sessionId: resolved.sessionId,
          mode: 'queue',
          content: [{ type: 'text', text }],
          clientTimeZone: 'Asia/Shanghai',
        }, controller.signal))
      } catch (error) {
        const wrapped = new VoiceError('prompt-failed', `发送消息到 DSH 会话失败：${errorMessage(error)}`)
        waiter.cancel(wrapped)
        throw wrapped
      }
      promptPromise.catch(() => {})
      const promptOutcome = promptPromise.then(
        result => ({ kind: 'prompt', result }),
        error => ({ kind: 'prompt-error', error }),
      )
      const first = await Promise.race([
        promptOutcome,
        waiter.promise.then(reply => ({ kind: 'reply', reply }), error => ({ kind: 'reply-error', error })),
      ])
      let reply
      if (first.kind === 'prompt-error') {
        const wrapped = new VoiceError('prompt-failed', `发送消息到 DSH 会话失败：${errorMessage(first.error)}`)
        waiter.cancel(wrapped)
        throw wrapped
      }
      if (first.kind === 'reply-error') {
        waiter.cancel(first.error)
        throw first.error instanceof Error ? first.error : new VoiceError('reply-failed', errorMessage(first.error))
      }
      if (first.kind === 'reply') {
        reply = first.reply
      } else {
        if (!first.result || first.result.accepted !== true) {
          const wrapped = new VoiceError('prompt-rejected', `DSH 会话未接受本次消息: ${summarizeText(JSON.stringify(first.result), 120)}`)
          waiter.cancel(wrapped)
          throw wrapped
        }
        reply = await waiter.promise
      }
      current.waiter = null
      if (this.disposed) throw new VoiceError('disposed', '插件已停用')
      this.logger.info(`[query] 收到最终回复 reqId=${reqId} messageId=${reply.messageId ?? '(none)'} chars=${reply.text.length}`)
      this.store.appendEvent({
        type: 'reply',
        reqId,
        sessionId: resolved.sessionId,
        messageId: reply.messageId ?? null,
        text: summarizeText(reply.text, 160),
        chars: reply.text.length,
      })
      this.#patchStatus({
        // From the moment the final reply arrives until speech finishes, the
        // plugin is in the explicit `speaking` phase. The desktop mascot uses
        // this to switch from “工作中” to “回复中”.
        ...(this.config.speakReplies === false ? {} : { state: 'speaking' }),
        lastReply: reply.text,
        lastReplyAt: this.#iso(),
        detail: this.config.speakReplies === false ? '已收到回复（speakReplies=false，未朗读）' : '已收到回复，正在朗读',
      })

      if (this.config.speakReplies === false) {
        this.store.appendEvent({
          type: 'speak/skipped',
          reqId,
          sessionId: resolved.sessionId,
          text: 'speakReplies=false，跳过朗读',
        })
        this.logger.info(`[speak] speakReplies=false，跳过朗读 reqId=${reqId}`)
      } else {
        const speakResult = await this.#speakReply({ reply, reqId, sessionId: resolved.sessionId, current })
        if (current.dismissed) throw new VoiceError('dismissed', '听到“退下吧”，立即退下')
        if (this.disposed) throw new VoiceError('disposed', '插件已停用')
        this.#patchStatus({
          lastSpeakEngine: speakResult.engine,
          lastSpokenAt: this.#iso(),
          lastSpokenText: speakResult.spokenText ?? null,
          detail: '回复朗读完成',
        })
        this.store.appendEvent({
          type: 'speak',
          reqId,
          sessionId: resolved.sessionId,
          engine: speakResult.engine,
          messageId: reply.messageId ?? null,
          concise: speakResult.concise !== false,
          spokenChars: typeof speakResult.spokenText === 'string' ? speakResult.spokenText.length : null,
          text: speakResult.concise === false
            ? `已通过 ${speakResult.engine} 朗读回复`
            : `已通过 ${speakResult.engine} 朗读简短摘要`,
          durationMs: Math.max(0, this.now() - startedAt),
        })
        this.logger.info(
          `[speak] 回复朗读完成 reqId=${reqId} engine=${speakResult.engine} `
          + `replyChars=${reply.text.length} spokenChars=${speakResult.spokenText?.length ?? 0}`,
        )
      }
      succeeded = true
    } catch (error) {
      if (current.dismissed) {
        this.logger.info(`[sleep] 当前请求已因“退下吧”取消 reqId=${reqId}`)
      } else {
        failure = normalizeFailure(error)
        if (!this.disposed) {
          this.logger.error(`[error] 处理语音请求失败 reqId=${reqId}: ${failure.message}`)
          this.#patchStatus({ lastError: failure.message, lastErrorCode: failure.code, lastErrorAt: this.#iso() })
          this.store.appendEvent({
            type: 'error',
            reqId,
            sessionId: current.sessionId,
            code: failure.code,
            text: summarizeText(failure.message, 160),
          })
          await this.#notifyFailure(failure, reqId)
        } else {
          this.logger.info(`[query] 插件停用，取消处理 reqId=${reqId}`)
        }
      }
    } finally {
      if (current.waiter) {
        try { current.waiter.cancel(new VoiceError('finished', '请求已结束')) } catch { /* ignore */ }
        current.waiter = null
      }
      if (!controller.signal.aborted) {
        try { controller.abort(new VoiceError('finished', '请求已结束')) } catch { /* ignore */ }
      }
      this.current = null
      this.processing = false
      if (!this.disposed) {
        const ready = typeof this.bridge.isReady === 'function' ? this.bridge.isReady() : false
        if (current.dismissed) {
          // The helper already entered wake-word listening when it emitted
          // sleep(dismissed); never re-enter session here.
          this.#patchStatus({
            state: ready ? 'listening' : this.#nonProcessingState(),
            detail: ready ? '已退下，等待唤醒词' : this.#nonProcessingDetail(),
            processing: false,
            currentRequestId: null,
            lastDurationMs: Math.max(0, this.now() - startedAt),
          })
        } else {
          const sent = this.bridge.send({ type: 'listen', mode: 'session' })
          if (!sent) this.logger.warn('[helper] 发送 listen(session) 失败（helper 未运行）')
          this.#patchStatus({
            state: ready ? 'active' : this.#nonProcessingState(),
            detail: ready
              ? (failure ? '等待下一条发言（上一条处理失败；说完请说 over）' : '等待下一条发言（说完请说 over）')
              : this.#nonProcessingDetail(),
            processing: false,
            currentRequestId: null,
            lastDurationMs: Math.max(0, this.now() - startedAt),
          })
        }
      }
    }
    return { ok: succeeded, reqId, dismissed: !!current.dismissed }
  }

  async #speakReply({ reply, reqId, sessionId, current }) {
    if (this.disposed) throw new VoiceError('disposed', '插件已停用')
    if (current?.dismissed) throw new VoiceError('dismissed', '听到“退下吧”，立即退下')
    if (!this.bridge.isRunning()) throw new VoiceError('helper-unavailable', '语音 helper 未在运行，无法播放回复')
    const plainText = stripMarkdown(reply.text) || String(reply.text ?? '').trim()
    if (!plainText.trim()) throw new VoiceError('empty-reply', '助手回复没有可朗读的文本')
    const concise = this.config.conciseReplies !== false
    const summaryText = concise
      ? (extractSpokenSummary(reply.text, { maxChars: this.config.voiceSummaryMaxChars })
        || truncateText(plainText, this.config.voiceSummaryMaxChars))
      : plainText
    const controller = new AbortController()
    current.speakController = controller
    let timedOut = false
    const timer = setTimeout(() => {
      timedOut = true
      controller.abort(new VoiceError('speech-timeout', `语音合成超时（${this.config.speakTimeoutMs}ms）`))
    }, this.config.speakTimeoutMs)

    let audio
    try {
      audio = await this.speech.synthesizeReply({
        getReadAloud: () => this.getReadAloud(),
        getTextToSpeech: () => this.getTextToSpeech(),
        sessionId,
        messageId: reply.messageId ?? null,
        text: reply.text,
        plainText,
        spokenText: summaryText,
        concise,
        signal: controller.signal,
        logger: this.logger,
      })
    } catch (error) {
      if (this.disposed) throw new VoiceError('disposed', '插件已停用')
      if (current?.dismissed) throw new VoiceError('dismissed', '听到“退下吧”，立即退下')
      const synthError = error instanceof VoiceError ? error : new VoiceError('speech-synthesis-failed', `语音合成失败：${errorMessage(error)}`)
      if (timedOut) this.logger.warn(`[speak] 语音合成超时（${this.config.speakTimeoutMs}ms）: ${synthError.message}`)
      if (!this.bridge.isRunning()) {
        throw new VoiceError('helper-unavailable', `语音合成失败且 helper 未在运行：${synthError.message}`, { cause: synthError })
      }
      const sayText = truncateText(summaryText, this.config.maxSayChars)
      this.logger.warn(`[speak] 官方朗读与 textToSpeech 均不可用，回退到 helper SAPI say：${summarizeText(synthError.message, 160)}`)
      this.store.appendEvent({
        type: 'speak/fallback-sapi',
        reqId,
        sessionId,
        text: `回退 SAPI：${summarizeText(synthError.message, 120)}`,
      })
      const sayResult = await this.#sayViaHelper({ text: sayText, reqId, timeoutMs: this.config.speakTimeoutMs })
      if (current?.dismissed) throw new VoiceError('dismissed', '听到“退下吧”，立即退下')
      return { ...sayResult, concise, spokenText: summaryText }
    } finally {
      clearTimeout(timer)
      if (current.speakController === controller) current.speakController = null
    }

    if (this.disposed) throw new VoiceError('disposed', '插件已停用')
    if (current?.dismissed) throw new VoiceError('dismissed', '听到“退下吧”，立即退下')
    if (!this.bridge.isRunning()) throw new VoiceError('helper-unavailable', '语音 helper 未在运行，无法播放回复')
    const id = `speak-${this.uuid()}`
    const waiter = this.bridge.expectSpeakDone(id, this.config.speakTimeoutMs)
    const sent = this.bridge.send({
      type: 'speak',
      id,
      pcm: audio.pcm.toString('base64'),
      sample_rate: audio.sampleRate,
      // Lets the helper ignore its own TTS echo when the spoken reply itself
      // contains the interrupt phrase “退下吧”.
      spoken_text: summaryText,
    })
    if (!sent) {
      const wrapped = new VoiceError('helper-unavailable', '发送音频到 helper 失败（helper 未运行）')
      waiter.cancel(wrapped)
      throw wrapped
    }
    this.logger.info(`[speak] 已发送音频到 helper id=${id} engine=${audio.engine} bytes=${audio.pcm.length} sampleRate=${audio.sampleRate}，等待播放完成`)
    try {
      await waiter.promise
    } catch (error) {
      if (current?.dismissed) throw new VoiceError('dismissed', '听到“退下吧”，立即退下')
      if (error instanceof VoiceError) throw error
      throw new VoiceError('speak-failed', `等待 helper 播报失败：${errorMessage(error)}`)
    }
    if (this.disposed) throw new VoiceError('disposed', '插件已停用')
    if (current?.dismissed) throw new VoiceError('dismissed', '听到“退下吧”，立即退下')
    this.logger.info(`[speak] helper 播放完成 id=${id} engine=${audio.engine}`)
    return {
      engine: audio.engine,
      bytes: audio.pcm.length,
      sampleRate: audio.sampleRate,
      id,
      concise,
      spokenText: summaryText,
    }
  }

  async #sayViaHelper({ text, reqId, timeoutMs }) {
    if (this.disposed) throw new VoiceError('disposed', '插件已停用')
    const sayText = truncateText(text, this.config.maxSayChars)
    if (!sayText) throw new VoiceError('empty-say', '没有可播放的提示文本')
    if (!this.bridge.isRunning()) throw new VoiceError('helper-unavailable', '语音 helper 未在运行，无法播报提示')
    const id = `say-${this.uuid()}`
    const waitMs = Number.isFinite(timeoutMs) && timeoutMs > 0 ? timeoutMs : this.config.speakTimeoutMs
    const waiter = this.bridge.expectSpeakDone(id, waitMs)
    const sent = this.bridge.send({ type: 'say', id, text: sayText, voice: 'zh-CN' })
    if (!sent) {
      const wrapped = new VoiceError('helper-unavailable', '发送 say 到 helper 失败（helper 未运行）')
      waiter.cancel(wrapped)
      throw wrapped
    }
    this.logger.info(`[speak] 已发送 SAPI say 到 helper id=${id} reqId=${reqId} chars=${sayText.length}，等待播放完成`)
    try {
      await waiter.promise
    } catch (error) {
      if (error instanceof VoiceError) throw error
      throw new VoiceError('sapi-failed', `SAPI 播报失败：${errorMessage(error)}`)
    }
    if (this.disposed) throw new VoiceError('disposed', '插件已停用')
    this.logger.info(`[speak] SAPI 播报完成 id=${id}`)
    return { engine: 'sapi', bytes: 0, sampleRate: null, chars: sayText.length, id }
  }

  async #notifyFailure(failure, reqId) {
    if (this.disposed) return
    if (this.config.speakReplies === false) {
      this.logger.warn('[error] speakReplies=false，跳过失败提示语音播报')
      return
    }
    if (!NOTIFY_FAILURE_CODES.has(failure.code)) return
    if (!this.bridge.isRunning()) {
      this.logger.warn('[error] 语音 helper 未在运行，无法播报失败提示，仅记录日志')
      return
    }
    const sayText = failureSpeechText(failure)
    const timeoutMs = Math.min(this.config.failureSpeakTimeoutMs, this.config.speakTimeoutMs)
    try {
      await this.#sayViaHelper({ text: sayText, reqId, timeoutMs })
      this.store.appendEvent({ type: 'speak', reqId, engine: 'sapi', text: `已通过 SAPI 播报失败提示：${summarizeText(sayText, 80)}` })
      this.logger.info(`[speak] 已通过 SAPI 播报失败提示 reqId=${reqId}`)
    } catch (error) {
      this.logger.warn(`[speak] 失败提示播报未完成 reqId=${reqId}: ${errorMessage(error)}`)
    }
  }

  /** Stop accepting work, cancel pending waits, and shut the helper down. Idempotent. */
  dispose() {
    if (this.disposePromise) return this.disposePromise
    this.disposePromise = this.#dispose()
    return this.disposePromise
  }

  async #dispose() {
    if (this.disposed) return
    this.disposed = true
    if (this.promptSectionDisposer) {
      try { this.promptSectionDisposer() } catch { /* ignore */ }
      this.promptSectionDisposer = null
    }
    const current = this.current
    if (current) {
      if (current.waiter) {
        try { current.waiter.cancel(new VoiceError('disposed', '插件已停用')) } catch { /* ignore */ }
        current.waiter = null
      }
      if (current.controller && !current.controller.signal.aborted) {
        try { current.controller.abort(new VoiceError('disposed', '插件已停用')) } catch { /* ignore */ }
      }
      if (current.speakController && !current.speakController.signal.aborted) {
        try { current.speakController.abort(new VoiceError('disposed', '插件已停用')) } catch { /* ignore */ }
      }
    }
    try { this.waiters.dispose(new VoiceError('disposed', '插件已停用')) } catch { /* ignore */ }
    try {
      await this.bridge.shutdown()
    } catch (error) {
      this.logger.warn(`[helper] 关闭 helper 时出错: ${errorMessage(error)}`)
    }
    const task = this.currentTask
    if (task) await this.#awaitBounded(task, 1500)
    this.current = null
    this.processing = false
    this.status.processing = false
    this.status.currentRequestId = null
    this.status.helper.state = 'stopped'
    this.status.helper.ready = false
    this.status.helper.pid = null
    this.status.helper.nextRestartAt = null
    this.status.helper.nextRestartInMs = null
    this.status.state = 'stopped'
    this.status.detail = '插件已停用'
    this.#flushStatus()
    this.store.appendEvent({ type: 'plugin/stop', text: 'dafeiyu-voice 已停用' })
  }

  /** Whether `sessionId` is the dedicated voice session currently known to the plugin. */
  #isVoiceSession(sessionId) {
    if (typeof sessionId !== 'string' || !sessionId) return false
    return sessionId === this.config.sessionId
      || sessionId === this.status.sessionId
      || sessionId === this.current?.sessionId
      || sessionId === this.state.voiceSessionId
  }

  /**
   * Register the concise-spoken/full-display output guidance with DSH's prompt
   * registry. Its text provider returns nonempty guidance only while DSH is
   * assembling a prompt for the dedicated voice session, and empty text for
   * every other session so normal conversations are unaffected.
   */
  #installVoicePromptSection() {
    if (this.promptSectionDisposer) return
    try {
      const systemPrompt = typeof this.getSystemPrompt === 'function' ? this.getSystemPrompt() : undefined
      if (!systemPrompt || typeof systemPrompt.section !== 'function') {
        this.logger.warn('[prompt] systemPrompt 服务不可用，将只依赖本地摘要长度限制')
        return
      }
      const order = typeof systemPrompt.getSectionOrder === 'function'
        ? systemPrompt.getSectionOrder('DEPLOYMENT_PERSONA_SUFFIX')
        : 10200
      this.promptSectionDisposer = systemPrompt.section({
        name: VOICE_PROMPT_SECTION_NAME,
        order,
        interpolate: false,
        text: (context) => this.#isVoiceSession(context?.session?.id) ? VOICE_REPLY_GUIDANCE : '',
        retirement: VOICE_PROMPT_RETIREMENT,
      })
      this.logger.info('[prompt] 已注册语音会话提示：先给 1–2 句口播摘要，再完整显示详细回答')
    } catch (error) {
      this.logger.warn(`[prompt] 注册语音会话提示失败（不影响语音播报）：${errorMessage(error)}`)
      this.promptSectionDisposer = null
    }
  }

  #awaitBounded(task, ms) {
    return new Promise((resolve) => {
      let settled = false
      let timer = null
      const finish = () => {
        if (settled) return
        settled = true
        if (timer !== null) clearTimeout(timer)
        resolve()
      }
      timer = setTimeout(finish, ms)
      Promise.resolve(task).then(finish, finish)
    })
  }

  #nonProcessingState() {
    if (typeof this.bridge.isReady === 'function' && this.bridge.isReady()) return 'listening'
    if (this.helperFatalPending && this.status.helper.nextRestartAt) return 'fatal'
    return 'starting'
  }

  #nonProcessingDetail() {
    if (typeof this.bridge.isReady === 'function' && this.bridge.isReady()) return '等待唤醒词'
    if (this.status.helper.nextRestartInMs !== null && this.status.helper.nextRestartAt) {
      return this.helperFatalPending
        ? `语音 helper 发生致命错误，将于 ${this.status.helper.nextRestartInMs}ms 后重试`
        : `语音 helper 已退出，将于 ${this.status.helper.nextRestartInMs}ms 后自动重启`
    }
    return '正在启动语音 helper'
  }

  #patchStatus(patch) {
    Object.assign(this.status, patch)
    this.#flushStatus()
  }

  #flushStatus() {
    this.status.updatedAt = this.#iso()
    try {
      this.store.writeStatus(this.status)
    } catch (error) {
      this.logger.warn(`[status] 写入 status.json 失败: ${errorMessage(error)}`)
    }
  }

  #iso(ms = this.now()) {
    return new Date(ms).toISOString()
  }
}

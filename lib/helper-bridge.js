/** Owns the Python voice helper process: NDJSON over stdio, restarts, and speak_done waiters. */

import { spawn } from 'node:child_process'
import { VoiceError, errorMessage } from './errors.js'
import { LineSplitter, NdjsonParser, encodeNdjson } from './ndjson.js'
import { sanitizeLogLine } from './runtime-store.js'
import { clipText } from './text.js'

export const DEFAULT_RESTART_DELAYS_MS = Object.freeze([1000, 2000, 5000, 10000])
export const DEFAULT_FATAL_RESTART_DELAY_MS = 60_000
export const DEFAULT_STABLE_RESET_MS = 30_000
export const DEFAULT_SHUTDOWN_GRACE_MS = 2500
export const DEFAULT_KILL_GRACE_MS = 800

export class HelperBridge {
  /**
   * @param {object} options Bridge options.
   * @param {string} options.command Executable (the bundle's Python).
   * @param {string[]} [options.args] Arguments after the executable.
   * @param {string} [options.cwd] Working directory.
   * @param {Record<string, string>} [options.env] Environment for the child.
   * @param {{ debug?: Function, info?: Function, warn?: Function, error?: Function } | null} [options.logger] Logger wrapper.
   * @param {(line: string) => void} [options.writeBridgeLog] Persistent log sink (runtime/bridge.log).
   * @param {(message: Record<string, any>) => void} [options.onMessage] Called for wake/query/status/error messages.
   * @param {(event: Record<string, any>) => void} [options.onLifecycle] Called for starting/ready/exit events.
   * @param {typeof spawn} [options.spawnImpl] Spawn implementation (injectable for tests).
   * @param {number[]} [options.restartDelaysMs] Restart backoff sequence; last value repeats.
   * @param {number} [options.fatalRestartDelayMs] Restart delay after a fatal helper error.
   * @param {number} [options.stableResetMs] Ready duration after which the backoff resets.
   * @param {number} [options.shutdownGraceMs] Grace period after sending shutdown.
   * @param {number} [options.killGraceMs] Grace period after kill before SIGKILL.
   * @param {number} [options.maxLineLength] Maximum stdout NDJSON line length.
   * @param {typeof setTimeout} [options.setTimeoutImpl] Timer implementation.
   * @param {typeof clearTimeout} [options.clearTimeoutImpl] Timer cleanup implementation.
   * @param {() => number} [options.now] Clock returning epoch milliseconds.
   */
  constructor({
    command,
    args = [],
    cwd,
    env,
    logger = null,
    writeBridgeLog = () => {},
    onMessage = () => {},
    onLifecycle = () => {},
    spawnImpl = spawn,
    restartDelaysMs = DEFAULT_RESTART_DELAYS_MS,
    fatalRestartDelayMs = DEFAULT_FATAL_RESTART_DELAY_MS,
    stableResetMs = DEFAULT_STABLE_RESET_MS,
    shutdownGraceMs = DEFAULT_SHUTDOWN_GRACE_MS,
    killGraceMs = DEFAULT_KILL_GRACE_MS,
    maxLineLength = 1024 * 1024,
    setTimeoutImpl = setTimeout,
    clearTimeoutImpl = clearTimeout,
    now = () => Date.now(),
  }) {
    this.command = command
    this.args = Array.isArray(args) ? [...args] : []
    this.cwd = cwd
    this.env = env
    this.logger = logger
    this.writeBridgeLog = writeBridgeLog
    this.onMessage = onMessage
    this.onLifecycle = onLifecycle
    this.spawnImpl = spawnImpl
    this.restartDelaysMs = Array.isArray(restartDelaysMs) && restartDelaysMs.length > 0
      ? restartDelaysMs.filter(value => Number.isFinite(value) && value >= 0)
      : [...DEFAULT_RESTART_DELAYS_MS]
    if (this.restartDelaysMs.length === 0) this.restartDelaysMs = [...DEFAULT_RESTART_DELAYS_MS]
    this.fatalRestartDelayMs = Number.isFinite(fatalRestartDelayMs) && fatalRestartDelayMs >= 0 ? fatalRestartDelayMs : DEFAULT_FATAL_RESTART_DELAY_MS
    this.stableResetMs = Number.isFinite(stableResetMs) && stableResetMs >= 0 ? stableResetMs : DEFAULT_STABLE_RESET_MS
    this.shutdownGraceMs = Number.isFinite(shutdownGraceMs) && shutdownGraceMs >= 0 ? shutdownGraceMs : DEFAULT_SHUTDOWN_GRACE_MS
    this.killGraceMs = Number.isFinite(killGraceMs) && killGraceMs >= 0 ? killGraceMs : DEFAULT_KILL_GRACE_MS
    this.maxLineLength = maxLineLength
    this.setTimeoutImpl = setTimeoutImpl
    this.clearTimeoutImpl = clearTimeoutImpl
    this.now = now

    this.child = null
    this.pid = null
    this.ready = false
    this.disposed = false
    this.started = false
    this.restartIndex = 0
    this.restartCount = 0
    this.fatalThisRun = false
    this.readyAt = null
    this.lastFatal = null
    this.lastError = null
    this.lastExit = null
    this.restartTimer = null
    this.pending = new Map()
    this.endedChildren = new WeakSet()
    this.stdoutParsers = new WeakMap()
    this.disposePromise = null
  }

  /** @returns {number} Number of speak_done waiters currently pending. */
  get pendingCount() { return this.pending.size }

  /** Start the helper now if it is not already running and the bridge is not disposed. */
  start() {
    if (this.disposed || this.child) return false
    if (this.restartTimer !== null) {
      this.clearTimeoutImpl(this.restartTimer)
      this.restartTimer = null
    }
    this.started = true
    this.fatalThisRun = false
    this.ready = false
    this.readyAt = null
    let child
    try {
      child = this.spawnImpl(this.command, this.args, {
        cwd: this.cwd,
        env: this.env,
        stdio: ['pipe', 'pipe', 'pipe'],
        windowsHide: true,
      })
    } catch (error) {
      this.#spawnFailed(errorMessage(error))
      return false
    }
    if (!child || typeof child.on !== 'function') {
      this.#spawnFailed('spawn 未返回有效的子进程对象')
      return false
    }
    this.child = child
    this.pid = Number.isInteger(child.pid) ? child.pid : null
    this.#attachChild(child)
    this.#log('info', `[helper] 已启动进程 pid=${this.pid ?? '(pending)'} command=${clipText(this.command, 120)}`)
    this.#emitLifecycle({ type: 'starting', pid: this.pid, restartCount: this.restartCount })
    return true
  }

  #spawnFailed(message) {
    this.lastError = message
    this.child = null
    this.pid = null
    this.ready = false
    this.#log('error', `[helper] 启动失败: ${message}`)
    if (this.disposed) {
      this.#emitLifecycle({ type: 'exit', code: null, signal: null, error: message, spawnFailed: true, restartInMs: null, restartCount: this.restartCount, fatal: false })
      return
    }
    this.restartCount += 1
    const delay = this.#scheduleRestart(false)
    this.#emitLifecycle({
      type: 'exit', code: null, signal: null, error: message, spawnFailed: true,
      restartInMs: delay, restartCount: this.restartCount, fatal: false, at: this.now(),
    })
  }

  #attachChild(child) {
    const parser = new NdjsonParser({
      maxLineLength: this.maxLineLength,
      onMessage: (message) => { if (this.child === child) this.#handleMessage(child, message) },
      onInvalid: (info) => {
        if (this.child !== child) return
        this.#log('warn', `[helper] 忽略无效的 stdout 行（${info.reason}）: ${clipText(info.raw ?? '', 160)}`)
      },
      onOverflow: () => {
        if (this.child === child) this.#log('warn', '[helper] stdout 单行超过长度上限，已丢弃该行')
      },
    })
    this.stdoutParsers.set(child, parser)
    if (child.stdout && typeof child.stdout.on === 'function') {
      child.stdout.on('data', (chunk) => {
        try { parser.push(chunk) } catch (error) { this.#log('warn', `[helper] 解析 stdout 出错: ${errorMessage(error)}`) }
      })
      child.stdout.on('end', () => {
        try { parser.end() } catch { /* ignore */ }
      })
      child.stdout.on('error', (error) => {
        if (this.child === child) this.#log('warn', `[helper] stdout 流错误: ${errorMessage(error)}`)
      })
    }
    const stderrSplitter = new LineSplitter({
      maxLineLength: 16 * 1024,
      onLine: (line) => { if (this.child === child) this.#stderrLine(line) },
      onOverflow: () => { if (this.child === child) this.#log('warn', '[helper][stderr] 单行 stderr 过长，已丢弃剩余部分') },
      onError: () => {},
    })
    if (child.stderr && typeof child.stderr.on === 'function') {
      child.stderr.on('data', (chunk) => {
        try { stderrSplitter.push(chunk) } catch { /* ignore */ }
      })
      child.stderr.on('end', () => {
        try { stderrSplitter.end() } catch { /* ignore */ }
      })
      child.stderr.on('error', () => {})
    }
    if (child.stdin && typeof child.stdin.on === 'function') {
      child.stdin.on('error', (error) => {
        if (this.child === child) this.#log('warn', `[helper] stdin 写入错误: ${errorMessage(error)}`)
      })
    }
    child.on('error', (error) => this.#onChildError(child, error))
    child.on('exit', (code, signal) => this.#finalizeExit(child, { code, signal }))
    child.on('close', (code, signal) => this.#finalizeExit(child, { code, signal }))
  }

  #stderrLine(line) {
    const text = line.endsWith('\r') ? line.slice(0, -1) : line
    if (text.trim().length === 0) return
    this.#log('warn', `[helper][stderr] ${sanitizeLogLine(text, 1500)}`)
  }

  #onChildError(child, error) {
    const message = errorMessage(error)
    this.lastError = `helper 进程错误：${message}`
    this.#log('error', `[helper] 进程错误: ${message}`)
    if (child.pid === undefined || child.pid === null) {
      this.#finalizeExit(child, { code: null, signal: null, error: message, spawnFailed: true })
    }
  }

  #finalizeExit(child, info) {
    if (this.endedChildren.has(child)) return
    this.endedChildren.add(child)
    if (this.child !== child) return
    this.child = null
    this.ready = false
    this.pid = null
    const parser = this.stdoutParsers.get(child)
    if (parser) { try { parser.end() } catch { /* ignore */ } }
    this.rejectAllPending(new VoiceError('helper-exited', '语音 helper 已退出，未能完成播报'))
    const at = this.now()
    const code = info.code ?? null
    const signal = info.signal ?? null
    this.lastExit = { at, code, signal, ...(info.error ? { error: info.error } : {}) }
    const readinessMs = this.readyAt === null ? 0 : at - this.readyAt
    this.readyAt = null
    const wasFatal = this.fatalThisRun
    const common = {
      type: 'exit', code, signal, error: info.error ?? null, spawnFailed: !!info.spawnFailed,
      restartCount: this.restartCount, fatal: wasFatal, at,
    }
    if (this.disposed) {
      this.#emitLifecycle({ ...common, restartInMs: null })
      return
    }
    if (readinessMs >= this.stableResetMs) this.restartIndex = 0
    this.restartCount += 1
    const detail = info.error ? `error=${info.error}` : `code=${code ?? '-'} signal=${signal ?? '-'}`
    this.lastError = `helper 已退出（${detail}）`
    this.#log(wasFatal ? 'error' : 'warn', `[helper] 进程已退出 ${detail}${wasFatal ? '（fatal）' : ''}`)
    const delay = this.#scheduleRestart(wasFatal)
    this.lastExit.restartInMs = delay
    this.#emitLifecycle({ ...common, restartInMs: delay })
  }

  #scheduleRestart(fatal) {
    if (this.disposed || this.restartTimer !== null) return null
    let delay
    if (fatal) {
      delay = this.fatalRestartDelayMs
    } else {
      delay = this.restartDelaysMs[Math.min(this.restartIndex, this.restartDelaysMs.length - 1)]
      this.restartIndex += 1
    }
    this.#log('warn', `[helper] 将在 ${delay}ms 后自动重启${fatal ? '（上次运行报 fatal 错误）' : ''}（第 ${this.restartCount} 次）`)
    this.restartTimer = this.setTimeoutImpl(() => {
      this.restartTimer = null
      if (!this.disposed) this.start()
    }, delay)
    if (this.restartTimer && typeof this.restartTimer.unref === 'function') this.restartTimer.unref()
    return delay
  }

  #handleMessage(child, message) {
    if (this.child !== child) return
    const type = message?.type
    if (typeof type !== 'string') {
      this.#log('warn', '[helper] 收到的 JSON 消息缺少 type，已忽略')
      return
    }
    if (type === 'ready') {
      this.ready = true
      this.readyAt = this.now()
      this.fatalThisRun = false
      this.lastError = null
      const inputDevice = typeof message.input_device === 'string' ? message.input_device : ''
      const outputDevice = typeof message.output_device === 'string' ? message.output_device : ''
      const wake = typeof message.wake === 'string' ? message.wake : ''
      this.#log('info', `[helper] 就绪 pid=${this.pid ?? '?'} input=${clipText(inputDevice, 80)} output=${clipText(outputDevice, 80)} wake=${clipText(wake, 40)}`)
      this.#emitLifecycle({ type: 'ready', pid: this.pid, inputDevice, outputDevice, wake, restartCount: this.restartCount })
      return
    }
    if (type === 'speak_done') {
      const id = typeof message.id === 'string' ? message.id : ''
      const waiter = id ? this.pending.get(id) : undefined
      if (!waiter) {
        this.#log('warn', `[helper] 收到未知或已过期的 speak_done id=${clipText(id, 60) || '(missing)'}，已忽略`)
        return
      }
      this.pending.delete(id)
      if (waiter.timer !== null) {
        this.clearTimeoutImpl(waiter.timer)
        waiter.timer = null
      }
      if (!waiter.settled) {
        waiter.settled = true
        this.#log('info', `[speak] 收到 speak_done id=${clipText(id, 60)}`)
        waiter.resolve({ id })
      }
      return
    }
    if (type === 'wake' || type === 'query' || type === 'status' || type === 'error' || type === 'sleep') {
      if (type === 'error') {
        const text = typeof message.message === 'string' && message.message.trim() ? message.message.trim() : 'helper 报告未知错误'
        const fatal = message.fatal === true
        this.lastError = text
        if (fatal) {
          this.fatalThisRun = true
          this.lastFatal = { message: text, at: this.now() }
        }
        this.#log(fatal ? 'error' : 'warn', `[helper][error] ${sanitizeLogLine(text, 300)}${fatal ? '（fatal）' : ''}`)
      }
      this.#safeCallback(() => this.onMessage(message), `onMessage(${type})`)
      return
    }
    this.#log('debug', `[helper] 未知消息类型: ${clipText(type, 40)}，已忽略`)
  }

  /**
   * Send one NDJSON message to helper stdin. Never logs message payloads.
   * @param {Record<string, any>} message Protocol message.
   * @returns {boolean} Whether the write was dispatched.
   */
  send(message) {
    const child = this.child
    const type = typeof message?.type === 'string' ? message.type : '?'
    if (this.disposed) return false
    if (!child || !child.stdin || child.stdin.destroyed || child.stdin.writableEnded) {
      this.#log('warn', `[helper] 发送失败（helper 未运行）type=${type}`)
      return false
    }
    let line
    try {
      line = encodeNdjson(message)
    } catch (error) {
      this.#log('error', `[helper] 发送失败（无法序列化）type=${type}: ${errorMessage(error)}`)
      return false
    }
    try {
      child.stdin.write(line, 'utf8')
      return true
    } catch (error) {
      this.#log('warn', `[helper] 发送失败 type=${type}: ${errorMessage(error)}`)
      return false
    }
  }

  /** @returns {boolean} Whether a helper process is currently alive and writable. */
  isRunning() {
    const child = this.child
    if (!child || this.disposed || this.pid === null) return false
    if (child.stdin && (child.stdin.destroyed || child.stdin.writableEnded)) return false
    return true
  }

  /** @returns {boolean} Whether the helper is alive and has sent its `ready` message. */
  isReady() { return this.ready && this.isRunning() }

  /**
   * Register a waiter for the matching `speak_done` before sending the audio/say message.
   * @param {string} id Utterance id.
   * @param {number} [timeoutMs] Maximum wait.
   * @returns {{ id: string, promise: Promise<{ id: string }>, cancel: (reason?: unknown) => boolean }}
   */
  expectSpeakDone(id, timeoutMs = 180_000) {
    if (typeof id !== 'string' || id.length === 0) throw new TypeError('speak id must be a non-empty string')
    const delay = Number.isFinite(timeoutMs) && timeoutMs > 0 ? Math.floor(timeoutMs) : 180_000
    if (this.disposed) {
      const error = new VoiceError('disposed', '插件正在停用，无法等待播报')
      const promise = Promise.reject(error)
      promise.catch(() => {})
      return { id, promise, cancel: () => false }
    }
    const existing = this.pending.get(id)
    if (existing) this.#rejectPending(id, existing, new VoiceError('superseded', `播报 id 被重复使用: ${id}`))
    let resolveFn
    let rejectFn
    const promise = new Promise((resolve, reject) => {
      resolveFn = resolve
      rejectFn = reject
    })
    promise.catch(() => {})
    const waiter = { id, resolve: resolveFn, reject: rejectFn, timer: null, settled: false }
    waiter.timer = this.setTimeoutImpl(() => {
      if (this.pending.get(id) !== waiter || waiter.settled) return
      this.pending.delete(id)
      waiter.timer = null
      waiter.settled = true
      this.#log('warn', `[speak] 等待 helper 播报完成超时（${delay}ms）id=${clipText(id, 60)}`)
      waiter.reject(new VoiceError('speak-timeout', `等待 helper 播报完成超时（${Math.round(delay / 1000)} 秒）`, { id, timeoutMs: delay }))
    }, delay)
    this.pending.set(id, waiter)
    return {
      id,
      promise,
      cancel: (reason) => this.#rejectPending(
        id,
        waiter,
        reason instanceof Error ? reason : new VoiceError('speak-cancelled', typeof reason === 'string' && reason ? reason : '播报已取消'),
      ),
    }
  }

  /** Reject and clear every pending speak_done waiter (helper exit, restart, or disposal). */
  rejectAllPending(reason) {
    const entries = [...this.pending.entries()]
    this.pending.clear()
    for (const [, waiter] of entries) {
      if (waiter.timer !== null) {
        this.clearTimeoutImpl(waiter.timer)
        waiter.timer = null
      }
      if (waiter.settled) continue
      waiter.settled = true
      waiter.reject(reason instanceof Error ? reason : new VoiceError('helper-exited', '语音 helper 已退出，未能完成播报'))
    }
  }

  #rejectPending(id, waiter, error) {
    if (waiter.settled || this.pending.get(id) !== waiter) return false
    this.pending.delete(id)
    if (waiter.timer !== null) {
      this.clearTimeoutImpl(waiter.timer)
      waiter.timer = null
    }
    waiter.settled = true
    waiter.reject(error)
    return true
  }

  /**
   * Stop the helper: send shutdown, wait for exit, then kill with bounded force escalation.
   * Idempotent; removes the restart timer and rejects pending waiters.
   * @returns {Promise<void>} Resolves after the bounded stop attempt finishes.
   */
  shutdown() {
    if (this.disposePromise) return this.disposePromise
    this.disposePromise = this.#shutdown()
    return this.disposePromise
  }

  async #shutdown() {
    this.disposed = true
    if (this.restartTimer !== null) {
      this.clearTimeoutImpl(this.restartTimer)
      this.restartTimer = null
    }
    this.rejectAllPending(new VoiceError('disposed', '插件正在停用，播报已取消'))
    const child = this.child
    if (!child) return
    this.#log('info', '[helper] 发送 shutdown，等待 helper 退出')
    try {
      if (child.stdin && !child.stdin.destroyed && !child.stdin.writableEnded && typeof child.stdin.write === 'function') {
        child.stdin.write(encodeNdjson({ type: 'shutdown' }), 'utf8')
      }
    } catch (error) {
      this.#log('warn', `[helper] 发送 shutdown 失败: ${errorMessage(error)}`)
    }
    const exited = await this.#waitForExit(child, this.shutdownGraceMs)
    if (!exited && this.child === child) {
      this.#log('warn', `[helper] shutdown 后 ${this.shutdownGraceMs}ms 内未退出，发送 kill`)
      try { child.kill() } catch (error) { this.#log('warn', `[helper] kill 失败: ${errorMessage(error)}`) }
      const killed = await this.#waitForExit(child, this.killGraceMs)
      if (!killed && this.child === child) {
        this.#log('warn', `[helper] kill 后 ${this.killGraceMs}ms 内未退出，强制结束`)
        try { child.kill('SIGKILL') } catch (error) { this.#log('warn', `[helper] 强制结束失败: ${errorMessage(error)}`) }
      }
    }
    if (this.child === child) {
      // No exit/close event arrived within the bounded stop. Detach so nothing dangles.
      this.child = null
      this.ready = false
      this.pid = null
      this.rejectAllPending(new VoiceError('disposed', '插件已停用'))
      for (const stream of [child.stdin, child.stdout, child.stderr]) {
        try { stream?.destroy?.() } catch { /* ignore */ }
      }
    }
  }

  #waitForExit(child, timeoutMs) {
    if (this.child !== child || this.endedChildren.has(child)) return Promise.resolve(true)
    return new Promise((resolve) => {
      let settled = false
      let timer = null
      let onExit = null
      const finish = (value) => {
        if (settled) return
        settled = true
        if (timer !== null) this.clearTimeoutImpl(timer)
        if (onExit) {
          try { child.off?.('exit', onExit) } catch { /* ignore */ }
          try { child.off?.('close', onExit) } catch { /* ignore */ }
        }
        resolve(value)
      }
      onExit = () => finish(true)
      timer = this.setTimeoutImpl(() => finish(false), Math.max(1, timeoutMs))
      try {
        child.once?.('exit', onExit)
        child.once?.('close', onExit)
      } catch {
        finish(true)
      }
    })
  }

  #log(level, message) {
    const text = String(message)
    try { this.logger?.[level]?.(text) } catch { /* ignore */ }
    try { this.writeBridgeLog(text) } catch { /* ignore */ }
  }

  #emitLifecycle(event) {
    this.#safeCallback(() => this.onLifecycle(event), `onLifecycle(${event.type})`)
  }

  #safeCallback(callback, label) {
    try {
      callback()
    } catch (error) {
      this.#log('warn', `[helper] ${label} 回调异常: ${errorMessage(error)}`)
    }
  }
}

/** Atomic runtime state, bounded status/event files, and the capped bridge log. */

import fs from 'node:fs'
import path from 'node:path'
import { clipText, summarizeText } from './text.js'

let tempSequence = 0

/**
 * Write a file atomically via a sibling temp file and rename (with copy fallback
 * for Windows rename contention).
 * @param {string} filePath Destination path.
 * @param {string | Uint8Array} data File contents.
 */
export function atomicWriteFileSync(filePath, data) {
  const dir = path.dirname(filePath)
  fs.mkdirSync(dir, { recursive: true })
  const tmpPath = path.join(dir, `.${path.basename(filePath)}.${process.pid}.${++tempSequence}.tmp`)
  fs.writeFileSync(tmpPath, data)
  try {
    fs.renameSync(tmpPath, filePath)
  } catch (error) {
    try {
      fs.copyFileSync(tmpPath, filePath)
      try { fs.rmSync(tmpPath, { force: true }) } catch { /* ignore */ }
    } catch (fallbackError) {
      try { fs.rmSync(tmpPath, { force: true }) } catch { /* ignore */ }
      throw fallbackError ?? error
    }
  }
}

/**
 * Make a stderr/log line single-line, redact very long token runs (for example
 * accidental base64), and bound its length.
 * @param {unknown} line Raw line.
 * @param {number} [maxLength] Maximum characters.
 * @returns {string} Sanitized line.
 */
export function sanitizeLogLine(line, maxLength = 2000) {
  let text = String(line ?? '').replace(/\r?\n/g, ' ⏎ ').trim()
  text = text.replace(/[A-Za-z0-9+/=_-]{200,}/g, (match) => `[redacted ${match.length} chars]`)
  return clipText(text, maxLength)
}

export class RuntimeStore {
  /**
   * @param {object} options Store options.
   * @param {string} options.runtimeDir Directory holding runtime files.
   * @param {number} [options.bridgeLogMaxBytes] Maximum bridge.log size; older content is trimmed from the head.
   * @param {number} [options.eventMaxLines] Maximum retained lines in events.jsonl.
   * @param {number} [options.eventTextMaxChars] Maximum characters kept in each event's `text` summary.
   * @param {{ warn?: (message: string) => void } | null} [options.logger] Optional logger for IO failures.
   */
  constructor({
    runtimeDir,
    bridgeLogMaxBytes = 200 * 1024,
    eventMaxLines = 200,
    eventTextMaxChars = 160,
    logger = null,
  }) {
    if (typeof runtimeDir !== 'string' || runtimeDir.length === 0) throw new TypeError('runtimeDir is required')
    this.runtimeDir = runtimeDir
    this.bridgeLogMaxBytes = Number.isFinite(bridgeLogMaxBytes) && bridgeLogMaxBytes > 0 ? Math.floor(bridgeLogMaxBytes) : 200 * 1024
    this.eventMaxLines = Number.isFinite(eventMaxLines) && eventMaxLines > 0 ? Math.floor(eventMaxLines) : 200
    this.eventTextMaxChars = Number.isFinite(eventTextMaxChars) && eventTextMaxChars > 0 ? Math.floor(eventTextMaxChars) : 160
    this.logger = logger
    this.statusPath = path.join(runtimeDir, 'status.json')
    this.statePath = path.join(runtimeDir, 'state.json')
    this.eventsPath = path.join(runtimeDir, 'events.jsonl')
    this.bridgeLogPath = path.join(runtimeDir, 'bridge.log')
    this._eventLines = null
    this._statusWriteFailed = false
  }

  /** Create the runtime directory on demand. */
  ensureRuntimeDir() {
    try {
      fs.mkdirSync(this.runtimeDir, { recursive: true })
    } catch (error) {
      this.#warn(`[runtime] 创建 runtime 目录失败: ${error?.message ?? error}`)
    }
  }

  /**
   * Read persisted runtime state (currently `voiceSessionId`). Never throws.
   * @returns {Record<string, any>} State object, empty when missing or corrupt.
   */
  readState() {
    try {
      if (!fs.existsSync(this.statePath)) return {}
      const parsed = JSON.parse(fs.readFileSync(this.statePath, 'utf8'))
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
      const state = { ...parsed }
      if (typeof state.voiceSessionId !== 'string' || state.voiceSessionId.trim() === '') delete state.voiceSessionId
      return state
    } catch (error) {
      this.#warn(`[runtime] 读取 state.json 失败，将忽略旧状态: ${error?.message ?? error}`)
      return {}
    }
  }

  /**
   * Merge a patch into state.json and write it atomically.
   * @param {Record<string, any>} patch Fields to merge.
   * @returns {Record<string, any>} Written state.
   */
  writeState(patch) {
    const next = { ...this.readState(), ...(patch && typeof patch === 'object' ? patch : {}), updatedAt: new Date().toISOString() }
    for (const key of Object.keys(next)) if (next[key] === undefined) delete next[key]
    atomicWriteFileSync(this.statePath, `${JSON.stringify(next, null, 2)}\n`)
    return next
  }

  /**
   * Write status.json atomically. Never throws; failures are logged once per failure streak.
   * @param {Record<string, any>} status Complete status object.
   * @returns {boolean} Whether the write succeeded.
   */
  writeStatus(status) {
    try {
      this.ensureRuntimeDir()
      atomicWriteFileSync(this.statusPath, `${JSON.stringify(status, null, 2)}\n`)
      this._statusWriteFailed = false
      return true
    } catch (error) {
      if (!this._statusWriteFailed) {
        this._statusWriteFailed = true
        this.#warn(`[runtime] 写入 status.json 失败: ${error?.message ?? error}`)
      }
      return false
    }
  }

  /**
   * Append one event line, keeping at most `eventMaxLines` lines. Entries always
   * carry `time`, `type`, `reqId`, and a bounded `text` summary; audio fields are
   * never written.
   * @param {Record<string, any>} event Event fields.
   */
  appendEvent(event) {
    try {
      this.ensureRuntimeDir()
      if (this._eventLines === null) this.#loadEventLines()
      const { time, type, reqId, text, ...rest } = event ?? {}
      const entry = {
        time: typeof time === 'string' && time.length > 0 ? time : new Date().toISOString(),
        type: typeof type === 'string' && type.length > 0 ? type : 'event',
        reqId: typeof reqId === 'string' && reqId.length > 0 ? reqId : null,
        text: summarizeText(text ?? '', this.eventTextMaxChars),
      }
      for (const [key, value] of Object.entries(rest)) {
        if (value === undefined || key === 'pcm' || key === 'audio') continue
        if (value === null || typeof value === 'number' || typeof value === 'boolean') entry[key] = value
        else if (typeof value === 'string') entry[key] = clipText(value, 200)
        else if (Array.isArray(value)) {
          entry[key] = value.slice(0, 20).map((item) => {
            if (item === null || typeof item === 'number' || typeof item === 'boolean') return item
            return clipText(typeof item === 'string' ? item : JSON.stringify(item), 120)
          })
        } else entry[key] = clipText(typeof value === 'object' ? JSON.stringify(value) : String(value), 200)
      }
      const line = JSON.stringify(entry)
      this._eventLines.push(line)
      let trimmed = false
      if (this._eventLines.length > this.eventMaxLines) {
        this._eventLines = this._eventLines.slice(-this.eventMaxLines)
        trimmed = true
      }
      if (trimmed) atomicWriteFileSync(this.eventsPath, `${this._eventLines.join('\n')}\n`)
      else fs.appendFileSync(this.eventsPath, `${line}\n`, 'utf8')
    } catch (error) {
      this.#warn(`[runtime] 写入 events.jsonl 失败: ${error?.message ?? error}`)
    }
  }

  /**
   * Read events.jsonl lines (for diagnostics and tests).
   * @returns {Record<string, any>[]} Parsed event objects; malformed lines are skipped.
   */
  readEvents() {
    try {
      if (!fs.existsSync(this.eventsPath)) return []
      return fs.readFileSync(this.eventsPath, 'utf8').split(/\r?\n/).filter(Boolean).flatMap((line) => {
        try { return [JSON.parse(line)] } catch { return [] }
      })
    } catch {
      return []
    }
  }

  /**
   * Append a timestamped line to bridge.log and keep at most the tail of `bridgeLogMaxBytes`.
   * @param {unknown} line Log line.
   */
  appendBridgeLog(line) {
    try {
      this.ensureRuntimeDir()
      const entry = `[${new Date().toISOString()}] ${sanitizeLogLine(line)}\n`
      fs.appendFileSync(this.bridgeLogPath, entry, 'utf8')
      let size = 0
      try { size = fs.statSync(this.bridgeLogPath).size } catch { return }
      if (size > this.bridgeLogMaxBytes) this.#trimBridgeLog()
    } catch (error) {
      this.#warn(`[runtime] 写入 bridge.log 失败: ${error?.message ?? error}`)
    }
  }

  #trimBridgeLog() {
    const max = Math.max(1, this.bridgeLogMaxBytes)
    const buf = fs.readFileSync(this.bridgeLogPath)
    if (buf.length <= max) return
    let tail = buf.subarray(buf.length - max)
    const newline = tail.indexOf(0x0a)
    if (newline >= 0 && newline < tail.length - 1) tail = tail.subarray(newline + 1)
    let text = tail.toString('utf8')
    if (text.charCodeAt(0) === 0xfffd) text = text.slice(1)
    let out = Buffer.from(text, 'utf8')
    if (out.length > max) out = out.subarray(out.length - max)
    atomicWriteFileSync(this.bridgeLogPath, out)
  }

  #loadEventLines() {
    try {
      if (!fs.existsSync(this.eventsPath)) {
        this._eventLines = []
        return
      }
      let lines = fs.readFileSync(this.eventsPath, 'utf8').split(/\r?\n/).filter(line => line.trim().length > 0)
      if (lines.length > this.eventMaxLines) lines = lines.slice(-this.eventMaxLines)
      this._eventLines = lines
    } catch (error) {
      this._eventLines = []
      this.#warn(`[runtime] 读取 events.jsonl 失败: ${error?.message ?? error}`)
    }
  }

  #warn(message) {
    try { this.logger?.warn?.(message) } catch { /* ignore */ }
  }
}

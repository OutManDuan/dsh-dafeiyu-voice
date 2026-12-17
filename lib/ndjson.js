/** Newline-delimited JSON framing that tolerates arbitrary stream chunks. */

import { StringDecoder } from 'node:string_decoder'

export const DEFAULT_MAX_LINE_LENGTH = 1024 * 1024

/**
 * Split a byte or string stream into lines. Handles partial UTF-8 sequences and
 * discards an overlong line instead of buffering it without bound.
 */
export class LineSplitter {
  /**
   * @param {object} [options] Splitter options.
   * @param {(line: string) => void} [options.onLine] Called for every non-empty line without its line ending.
   * @param {(info: { maxLineLength: number }) => void} [options.onOverflow] Called once when an overlong line is dropped.
   * @param {(error: unknown) => void} [options.onError] Called when onLine throws.
   * @param {number} [options.maxLineLength] Maximum buffered characters per line.
   */
  constructor({ onLine = () => {}, onOverflow = () => {}, onError = () => {}, maxLineLength = DEFAULT_MAX_LINE_LENGTH } = {}) {
    this.onLine = onLine
    this.onOverflow = onOverflow
    this.onError = onError
    this.maxLineLength = Number.isInteger(maxLineLength) && maxLineLength > 0 ? maxLineLength : DEFAULT_MAX_LINE_LENGTH
    this.decoder = new StringDecoder('utf8')
    this.buffer = ''
    this.discarding = false
  }

  /** @param {string | Uint8Array} chunk Incoming stream chunk. */
  push(chunk) {
    if (chunk === undefined || chunk === null) return
    let text
    if (typeof chunk === 'string') text = chunk
    else if (typeof chunk === 'object' && typeof chunk.length === 'number') {
      const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk)
      if (buf.length === 0) return
      text = this.decoder.write(buf)
    } else return
    this.#feed(text)
  }

  /** Flush a trailing unterminated line and decoder state. */
  end() {
    const tail = this.decoder.end()
    if (tail) this.#feed(tail)
    if (this.discarding) {
      this.discarding = false
      this.buffer = ''
      return
    }
    if (this.buffer.length > 0) {
      let line = this.buffer
      this.buffer = ''
      if (line.endsWith('\r')) line = line.slice(0, -1)
      if (line.length > 0) this.#emitLine(line)
    }
  }

  #emitLine(line) {
    try {
      this.onLine(line)
    } catch (error) {
      try { this.onError(error) } catch { /* ignore */ }
    }
  }

  #feed(text) {
    if (!text) return
    if (this.discarding) {
      const newline = text.indexOf('\n')
      if (newline === -1) return
      this.discarding = false
      text = text.slice(newline + 1)
      if (!text) return
    }
    this.buffer += text
    let newline
    while ((newline = this.buffer.indexOf('\n')) !== -1) {
      let line = this.buffer.slice(0, newline)
      this.buffer = this.buffer.slice(newline + 1)
      if (line.endsWith('\r')) line = line.slice(0, -1)
      if (line.length > 0) this.#emitLine(line)
    }
    if (this.buffer.length > this.maxLineLength) {
      this.buffer = ''
      this.discarding = true
      try { this.onOverflow({ maxLineLength: this.maxLineLength }) } catch { /* ignore */ }
    }
  }
}

/**
 * Decode one NDJSON line into a plain JSON object.
 * @param {string} line Line without its trailing newline.
 * @returns {{ kind: 'empty' } | { kind: 'message', value: Record<string, any> } | { kind: 'invalid', reason: string, raw: string, error?: unknown }}
 */
export function decodeNdjsonLine(line) {
  let raw = typeof line === 'string' ? line.replace(/\r$/, '') : ''
  const trimmed = raw.trim().replace(/^\uFEFF/, '')
  if (trimmed === '') return { kind: 'empty' }
  let value
  try {
    value = JSON.parse(trimmed)
  } catch (error) {
    return { kind: 'invalid', reason: 'invalid-json', raw: trimmed.slice(0, 200), error }
  }
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    return { kind: 'invalid', reason: 'not-an-object', raw: trimmed.slice(0, 200) }
  }
  return { kind: 'message', value }
}

/**
 * Serialize one NDJSON message, always terminated by a newline.
 * @param {unknown} value JSON-serializable value.
 * @returns {string} JSON line ending in "\n".
 */
export function encodeNdjson(value) {
  const json = JSON.stringify(value)
  if (typeof json !== 'string') throw new TypeError('NDJSON value is not JSON-serializable')
  return `${json}\n`
}

/** Parse an NDJSON stream into plain objects, reporting malformed lines without throwing. */
export class NdjsonParser {
  /**
   * @param {object} [options] Parser options.
   * @param {(message: Record<string, any>) => void} [options.onMessage] Called for each JSON object.
   * @param {(info: { reason: string, raw?: string, error?: unknown }) => void} [options.onInvalid] Called for malformed lines or handler errors.
   * @param {(info: { maxLineLength: number }) => void} [options.onOverflow] Called when an overlong line is dropped.
   * @param {number} [options.maxLineLength] Maximum buffered characters per line.
   */
  constructor({ onMessage = () => {}, onInvalid = () => {}, onOverflow = () => {}, maxLineLength } = {}) {
    this.onMessage = onMessage
    this.onInvalid = onInvalid
    this.splitter = new LineSplitter({
      maxLineLength,
      onOverflow,
      onLine: (line) => {
        const result = decodeNdjsonLine(line)
        if (result.kind === 'message') {
          try {
            this.onMessage(result.value)
          } catch (error) {
            this.onInvalid({ reason: 'handler-error', raw: line.slice(0, 200), error })
          }
        } else if (result.kind === 'invalid') {
          this.onInvalid({ reason: result.reason, raw: result.raw, error: result.error })
        }
      },
    })
  }

  /** @param {string | Uint8Array} chunk Incoming chunk. */
  push(chunk) { this.splitter.push(chunk) }

  /** Flush trailing data. */
  end() { this.splitter.end() }
}

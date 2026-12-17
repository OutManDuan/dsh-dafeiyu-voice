/** Configuration defaults and normalization for the dafeiyu voice plugin. */

import fs from 'node:fs'
import path from 'node:path'

export const DEFAULT_KEYWORD = '大肥鱼'
export const DEFAULT_SESSION_TITLE = '大肥鱼 · 语音助手'
export const DEFAULT_WORKSPACE_TITLE = '大肥鱼语音助手'
export const DEFAULT_REPLY_TIMEOUT_MS = 180_000
export const DEFAULT_SPEAK_TIMEOUT_MS = 180_000
export const DEFAULT_FAILURE_SPEAK_TIMEOUT_MS = 15_000
export const DEFAULT_MAX_SAY_CHARS = 1000
export const DEFAULT_BRIDGE_LOG_MAX_BYTES = 200 * 1024
export const DEFAULT_EVENT_MAX_LINES = 200
export const DEFAULT_OVER_SILENCE_SECONDS = 0.7
export const DEFAULT_SESSION_IDLE_TIMEOUT_SECONDS = 30
export const DEFAULT_MAX_UTTERANCE_SECONDS = 45
export const DEFAULT_CONCISE_REPLIES = true
export const DEFAULT_VOICE_SUMMARY_MAX_CHARS = 120

function asOptionalString(value) {
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  if (typeof value !== 'string') return undefined
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : undefined
}

function positiveInt(value, fallback, { min = 1, max = 3_600_000 } = {}) {
  const number = typeof value === 'string' && value.trim() !== '' ? Number(value) : value
  if (typeof number !== 'number' || !Number.isFinite(number)) return fallback
  return Math.min(max, Math.max(min, Math.floor(number)))
}

function positiveNumber(value, fallback, { min = 0.1, max = 3_600 } = {}) {
  const number = typeof value === 'string' && value.trim() !== '' ? Number(value) : value
  if (typeof number !== 'number' || !Number.isFinite(number)) return fallback
  return Math.min(max, Math.max(min, number))
}

function optionalNumber(value) {
  if (value === undefined || value === null || value === '') return undefined
  const number = typeof value === 'string' ? Number(value.trim()) : value
  if (typeof number !== 'number' || !Number.isFinite(number)) return undefined
  return number
}

/**
 * Pick the default Python executable for the helper.
 *
 * Prefer the base interpreter recorded in `.venv/pyvenv.cfg` (the helper adds
 * the venv site-packages itself). On Windows this also avoids inheriting a Low
 * integrity label from a copied `.venv\\Scripts\\python.exe`, which would make
 * the SAPI fallback unusable. Falls back to the venv interpreter when the
 * config is absent or the recorded interpreter no longer exists.
 */
function defaultPythonExecutable(baseDir) {
  const override = typeof process.env.DAFEIYU_PYTHON === 'string' ? process.env.DAFEIYU_PYTHON.trim() : ''
  if (override) return override
  const venvDir = path.join(baseDir, '.venv')
  const venvPython = process.platform === 'win32'
    ? path.join(venvDir, 'Scripts', 'python.exe')
    : path.join(venvDir, 'bin', 'python')
  try {
    const cfg = fs.readFileSync(path.join(venvDir, 'pyvenv.cfg'), 'utf8')
    const home = /^\s*home\s*=\s*(.+?)\s*$/m.exec(cfg)?.[1]
    if (home) {
      const executable = process.platform === 'win32'
        ? path.join(home, 'python.exe')
        : path.join(home, 'bin', 'python3')
      if (fs.existsSync(executable)) return executable
    }
  } catch { /* fall through to the venv executable */ }
  return venvPython
}

/**
 * Normalize the bundle's `config` object, filling defaults and resolving paths
 * relative to the package directory. Unknown keys are ignored.
 * @param {unknown} raw Raw config from cordis.patch.yml.
 * @param {{ packageDir?: string, logger?: { warn?: (message: string) => void } }} [options] Environment facts.
 * @returns {Record<string, any>} Normalized configuration.
 */
export function normalizeConfig(raw, { packageDir, logger } = {}) {
  const warn = (message) => { try { logger?.warn?.(message) } catch { /* ignore */ } }
  let input = raw
  if (input === undefined || input === null) input = {}
  if (typeof input !== 'object' || Array.isArray(input)) {
    warn('[config] 配置不是对象，使用默认配置')
    input = {}
  }
  const baseDir = packageDir || process.cwd()
  const resolvePath = (value, fallback) => {
    const text = asOptionalString(value)
    if (!text) return fallback
    return path.isAbsolute(text) ? path.normalize(text) : path.resolve(baseDir, text)
  }
  const defaultPython = defaultPythonExecutable(baseDir)

  let keyword
  if (input.keyword === undefined) keyword = DEFAULT_KEYWORD
  else if (input.keyword === null || input.keyword === false || input.keyword === '') keyword = undefined
  else keyword = asOptionalString(input.keyword) ?? DEFAULT_KEYWORD

  return {
    enabled: input.enabled !== false,
    speakReplies: input.speakReplies !== false,
    conciseReplies: input.conciseReplies !== false,
    voiceSummaryMaxChars: positiveInt(input.voiceSummaryMaxChars, DEFAULT_VOICE_SUMMARY_MAX_CHARS, { min: 30, max: 500 }),
    debugHelper: input.debugHelper === true,
    desktopPet: input.desktopPet !== false,
    petScale: positiveNumber(input.petScale, 1, { min: 0.6, max: 2 }),
    petX: optionalNumber(input.petX),
    petY: optionalNumber(input.petY),
    keyword,
    inputDevice: asOptionalString(input.inputDevice),
    outputDevice: asOptionalString(input.outputDevice),
    sessionId: asOptionalString(input.sessionId),
    workspacePath: resolvePath(input.workspacePath, undefined),
    workspaceTitle: asOptionalString(input.workspaceTitle) ?? DEFAULT_WORKSPACE_TITLE,
    sessionTitle: asOptionalString(input.sessionTitle) ?? DEFAULT_SESSION_TITLE,
    agentPreset: asOptionalString(input.agentPreset),
    replyTimeoutMs: positiveInt(input.replyTimeoutMs, DEFAULT_REPLY_TIMEOUT_MS),
    overSilence: positiveNumber(input.overSilence, DEFAULT_OVER_SILENCE_SECONDS, { min: 0.2, max: 5 }),
    sessionIdleTimeout: positiveNumber(input.sessionIdleTimeout, DEFAULT_SESSION_IDLE_TIMEOUT_SECONDS, { min: 3, max: 3_600 }),
    maxUtteranceSeconds: positiveNumber(input.maxUtteranceSeconds, DEFAULT_MAX_UTTERANCE_SECONDS, { min: 5, max: 600 }),
    speakTimeoutMs: positiveInt(input.speakTimeoutMs, DEFAULT_SPEAK_TIMEOUT_MS),
    failureSpeakTimeoutMs: positiveInt(input.failureSpeakTimeoutMs, DEFAULT_FAILURE_SPEAK_TIMEOUT_MS),
    maxSayChars: positiveInt(input.maxSayChars, DEFAULT_MAX_SAY_CHARS, { max: 10_000 }),
    pythonPath: resolvePath(input.pythonPath, defaultPython),
    helperScript: resolvePath(input.helperScript, path.join(baseDir, 'helper', 'voice_helper.py')),
    modelsDir: resolvePath(input.modelsDir, path.join(baseDir, 'models')),
    runtimeDir: resolvePath(input.runtimeDir, path.join(baseDir, 'runtime')),
    bridgeLogMaxBytes: positiveInt(input.bridgeLogMaxBytes, DEFAULT_BRIDGE_LOG_MAX_BYTES, { min: 1024, max: 50 * 1024 * 1024 }),
    eventMaxLines: positiveInt(input.eventMaxLines, DEFAULT_EVENT_MAX_LINES, { min: 10, max: 2000 }),
  }
}

/**
 * Build helper argv after the Python executable:
 * `voice_helper.py --models-dir <dir> [--input-device ..] [--output-device ..] [--keyword ..]`.
 * @param {Record<string, any>} config Normalized config.
 * @returns {string[]} Arguments for the helper process.
 */
export function buildHelperArgs(config) {
  const args = [config.helperScript, '--models-dir', config.modelsDir]
  if (config.inputDevice !== undefined) args.push('--input-device', config.inputDevice)
  if (config.outputDevice !== undefined) args.push('--output-device', config.outputDevice)
  if (typeof config.keyword === 'string' && config.keyword.length > 0) args.push('--keyword', config.keyword)
  args.push('--over-silence', String(config.overSilence))
  args.push('--session-idle-timeout', String(config.sessionIdleTimeout))
  args.push('--max-utterance-seconds', String(config.maxUtteranceSeconds))
  if (config.debugHelper === true) args.push('--debug')
  return args
}

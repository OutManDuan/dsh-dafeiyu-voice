/** Defensive wrapper around ctx.logger so a log call can never break voice handling. */

/**
 * @param {any} logger Cordis logger or compatible object.
 * @returns {{ debug: (message: string) => void, info: (message: string) => void, warn: (message: string) => void, error: (message: string) => void }}
 */
export function createLogger(logger) {
  const emit = (level, message) => {
    if (!logger) return
    const target = typeof logger[level] === 'function'
      ? logger[level]
      : (typeof logger.info === 'function' ? logger.info : null)
    if (typeof target !== 'function') return
    try {
      // Cordis formats the first argument with printf-style placeholders. Passing the
      // message as an argument keeps `%` sequences coming from helper stderr intact.
      target.call(logger, '%s', String(message))
    } catch {
      // Logging must never break voice handling.
    }
  }
  return {
    debug: (message) => emit('debug', message),
    info: (message) => emit('info', message),
    warn: (message) => emit('warn', message),
    error: (message) => emit('error', message),
  }
}

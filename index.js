/** DSH Host-only bundle entry: wakes on the helper's query, prompts DSH, and speaks the final reply. */

import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { VoiceAssistant } from './lib/assistant.js'
import { buildHelperArgs, normalizeConfig } from './lib/config.js'
import { DesktopPet } from './lib/desktop-pet.js'
import { errorMessage } from './lib/errors.js'
import { HelperBridge } from './lib/helper-bridge.js'
import { createLogger } from './lib/log.js'
import { RuntimeStore } from './lib/runtime-store.js'

export const inject = ['sessionController', 'agents', 'sessions', 'workspaceRegistry']

const packageDir = path.dirname(fileURLToPath(import.meta.url))

/**
 * DSH Host plugin entry.
 * @param {any} ctx Cordis context carrying the injected DSH services.
 * @param {Record<string, any>} [rawConfig] Bundle config from cordis.patch.yml.
 */
export function apply(ctx, rawConfig = {}) {
  const logger = createLogger(ctx.logger)
  const config = normalizeConfig(rawConfig, { packageDir, logger })
  if (config.enabled === false) {
    logger.info('[helper] config.enabled=false，大肥鱼语音助手不启动 helper')
    return
  }

  const store = new RuntimeStore({
    runtimeDir: config.runtimeDir,
    bridgeLogMaxBytes: config.bridgeLogMaxBytes,
    eventMaxLines: config.eventMaxLines,
    logger,
  })
  const getService = (name) => {
    try {
      if (typeof ctx.get === 'function') return ctx.get(name)
      return ctx[name]
    } catch {
      return undefined
    }
  }

  let assistant = null
  let desktopPet = null
  const bridge = new HelperBridge({
    command: config.pythonPath,
    args: buildHelperArgs(config),
    cwd: packageDir,
    env: {
      ...process.env,
      PYTHONUNBUFFERED: '1',
      PYTHONIOENCODING: 'utf-8',
    },
    logger,
    writeBridgeLog: (line) => {
      try { store.appendBridgeLog(line) } catch { /* ignore */ }
    },
    onMessage: (message) => {
      try {
        assistant?.handleHelperMessage(message)
      } catch (error) {
        logger.error(`[error] 处理 helper 消息失败: ${errorMessage(error)}`)
      }
    },
    onLifecycle: (event) => {
      try {
        assistant?.handleHelperLifecycle(event)
      } catch (error) {
        logger.error(`[error] 处理 helper 生命周期事件失败: ${errorMessage(error)}`)
      }
    },
  })

  assistant = new VoiceAssistant({
    config,
    logger,
    store,
    bridge,
    sessionController: ctx.sessionController,
    workspaceRegistry: ctx.workspaceRegistry,
    getReadAloud: () => getService('readAloud'),
    getTextToSpeech: () => getService('textToSpeech'),
    getSystemPrompt: () => getService('systemPrompt'),
  })

  logger.info(`[helper] dafeiyu-voice 已激活：python=${config.pythonPath} helper=${config.helperScript} models=${config.modelsDir}`)

  const offSession = ctx.on('session/event', (session, event) => {
    try {
      const sessionId = typeof session === 'string' ? session : (session?.id ?? session?.sessionId)
      if (typeof sessionId === 'string' && sessionId.length > 0) assistant.handleSessionEvent(sessionId, event)
    } catch (error) {
      logger.warn(`[error] session/event 监听器异常: ${errorMessage(error)}`)
    }
  })

  let disposed = false
  ctx.effect(() => async () => {
    if (disposed) return
    disposed = true
    try { if (typeof offSession === 'function') offSession() } catch { /* ignore */ }
    try { if (desktopPet) await desktopPet.dispose() } catch (error) { logger.warn(`[pet] 关闭桌面小人失败: ${errorMessage(error)}`) }
    try { await assistant.dispose() } catch (error) { logger.warn(`[error] 释放语音助手失败: ${errorMessage(error)}`) }
  }, 'dafeiyu-voice: lifecycle')

  assistant.start()
  if (config.desktopPet !== false) {
    desktopPet = new DesktopPet({ config, logger, packageDir })
    desktopPet.start()
  }
}

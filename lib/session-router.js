/** Chooses (or creates, names, and pins) the dedicated voice session. */

import { VoiceError, errorMessage } from './errors.js'

/**
 * @param {any} workspaceRegistry Workspace registry service.
 * @returns {string[]} Archived session ids, or [] when unavailable.
 */
export function readArchivedSessionIds(workspaceRegistry) {
  try {
    const ids = workspaceRegistry?.archivedSessionIds
    if (Array.isArray(ids)) return ids
    if (ids && typeof ids[Symbol.iterator] === 'function') return Array.from(ids)
  } catch { /* fall through */ }
  return []
}

/**
 * Ask sessionController to resolve or resume one agent, tolerating both `{agent}` and `{error}` results.
 * @param {any} sessionController Session controller service.
 * @param {string} sessionId Candidate session id.
 * @returns {Promise<{ ok: true, agent: any } | { ok: false, message: string }>} Resolution result.
 */
export async function canResolveAgent(sessionController, sessionId) {
  if (!sessionController || typeof sessionController.resolveAgent !== 'function') {
    return { ok: false, message: 'sessionController.resolveAgent 不可用' }
  }
  try {
    const result = await sessionController.resolveAgent(sessionId)
    if (result && typeof result === 'object') {
      if ('error' in result && result.error != null) return { ok: false, message: errorMessage(result.error) }
      if (result.agent) return { ok: true, agent: result.agent }
    }
    return { ok: false, message: 'resolveAgent 未返回 agent' }
  } catch (error) {
    return { ok: false, message: errorMessage(error) }
  }
}

async function selectWorkspace({ config, workspaceRegistry, log }) {
  const registry = workspaceRegistry
  if (config.workspacePath) {
    try {
      let workspace
      if (typeof registry?.resolveByPath === 'function') workspace = await registry.resolveByPath(config.workspacePath)
      if (!workspace && typeof registry?.create === 'function') {
        workspace = await registry.create(config.workspacePath, config.workspaceTitle || '大肥鱼语音助手')
        if (workspace) log?.info?.(`[session] 已为路径创建或取得工作区: ${config.workspacePath} (${workspace.id})`)
      }
      if (workspace) {
        log?.info?.(`[session] 使用指定工作区: ${workspace.title ?? ''} (${workspace.id})`.replace(' :', ':'))
        return workspace
      }
      log?.warn?.(`[session] 未找到指定工作区，回退到第一个工作区: ${config.workspacePath}`)
    } catch (error) {
      log?.warn?.(`[session] workspacePath 不可用，回退到第一个工作区: ${errorMessage(error)}`)
    }
  }
  try {
    if (typeof registry?.list === 'function') {
      const workspaces = registry.list()
      if (Array.isArray(workspaces) && workspaces.length > 0) return workspaces[0]
    }
  } catch (error) {
    log?.warn?.(`[session] 读取工作区列表失败: ${errorMessage(error)}`)
  }
  return undefined
}

/**
 * Resolve the target session in priority order:
 * 1. config.sessionId (if unarchived and resolvable),
 * 2. runtime state `voiceSessionId` (if unarchived and resolvable),
 * 3. create a new session in the selected workspace, rename it, and pin it.
 *
 * @param {object} options Dependencies.
 * @param {Record<string, any>} options.config Normalized config.
 * @param {Record<string, any>} options.state Persisted runtime state.
 * @param {any} options.workspaceRegistry Workspace registry service.
 * @param {any} options.sessionController Session controller service.
 * @param {{ info?: Function, warn?: Function }} [options.logger] Logger wrapper.
 * @returns {Promise<{ sessionId: string, source: 'config' | 'state' | 'created', created: boolean, workspaceId: string | null, title: string | null }>}
 */
export async function resolveTargetSession({ config, state, workspaceRegistry, sessionController, logger }) {
  const log = logger ?? {}
  const archived = readArchivedSessionIds(workspaceRegistry)
  const archivedSet = new Set(archived)

  if (config.sessionId) {
    const id = config.sessionId
    if (archivedSet.has(id)) {
      log.warn?.(`[session] 配置的 sessionId 已归档，尝试回退: ${id}`)
    } else {
      const check = await canResolveAgent(sessionController, id)
      if (check.ok) {
        log.info?.(`[session] 使用配置指定的会话: ${id}`)
        return { sessionId: id, source: 'config', created: false, workspaceId: null, title: null }
      }
      log.warn?.(`[session] 配置的 sessionId 不可用（${check.message}），尝试回退: ${id}`)
    }
  }

  const saved = state && typeof state.voiceSessionId === 'string' && state.voiceSessionId.trim() ? state.voiceSessionId : null
  if (saved) {
    if (archivedSet.has(saved)) {
      log.info?.(`[session] 已保存的语音会话已归档，将新建: ${saved}`)
    } else {
      const check = await canResolveAgent(sessionController, saved)
      if (check.ok) {
        log.info?.(`[session] 复用语音会话: ${saved}`)
        return { sessionId: saved, source: 'state', created: false, workspaceId: null, title: null }
      }
      log.warn?.(`[session] 已保存的语音会话不可用（${check.message}），将新建: ${saved}`)
    }
  }

  if (!sessionController || typeof sessionController.create !== 'function' || typeof sessionController.prompt !== 'function') {
    throw new VoiceError('session-resolve-failed', 'DSH 会话服务不可用，无法创建语音会话')
  }

  const workspace = await selectWorkspace({ config, workspaceRegistry, log })
  const request = {}
  if (workspace && workspace.id !== undefined) request.workspaceId = workspace.id
  if (config.agentPreset) request.agentPreset = config.agentPreset
  let created
  try {
    created = await sessionController.create(request)
  } catch (error) {
    throw new VoiceError('session-create-failed', `创建语音会话失败：${errorMessage(error)}`, { request })
  }
  const sessionId = created && typeof created.sessionId === 'string' && created.sessionId.length > 0 ? created.sessionId : null
  if (!sessionId) {
    throw new VoiceError('session-create-failed', '创建语音会话失败：sessionController.create 未返回 sessionId')
  }
  log.info?.(`[session] 已创建语音会话: ${sessionId}${workspace ? `（工作区 ${workspace.id}）` : '（未附加工作区）'}`)

  const title = config.sessionTitle || '大肥鱼 · 语音助手'
  if (typeof sessionController.rename === 'function') {
    try {
      await sessionController.rename({ sessionId, title })
      log.info?.(`[session] 新会话已命名为: ${title}`)
    } catch (error) {
      log.warn?.(`[session] 重命名新会话失败（忽略）: ${errorMessage(error)}`)
    }
  }
  await tryPinSession({ workspaceRegistry, workspace, sessionId, log })

  return { sessionId, source: 'created', created: true, workspaceId: workspace?.id ?? null, title }
}

async function tryPinSession({ workspaceRegistry, workspace, sessionId, log }) {
  try {
    // DSH 0.3.0-rc.2 exposes pinSession on the registry; older shapes exposed it on Workspace.
    if (workspaceRegistry && typeof workspaceRegistry.pinSession === 'function') {
      await workspaceRegistry.pinSession(sessionId)
      log.info?.(`[session] 已置顶新会话: ${sessionId}`)
      return
    }
    if (workspace && typeof workspace.pinSession === 'function') {
      await workspace.pinSession(sessionId)
      log.info?.(`[session] 已置顶新会话: ${sessionId}`)
    }
  } catch (error) {
    log.warn?.(`[session] 置顶新会话失败（忽略）: ${errorMessage(error)}`)
  }
}

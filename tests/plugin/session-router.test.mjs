import test from 'node:test'
import assert from 'node:assert/strict'
import path from 'node:path'
import { normalizeConfig } from '../../lib/config.js'
import { canResolveAgent, readArchivedSessionIds, resolveTargetSession } from '../../lib/session-router.js'

const packageDir = 'C:/example/dafeiyu-voice'

function makeLogger() {
  const logs = []
  return {
    logs,
    info: (message) => logs.push(['info', message]),
    warn: (message) => logs.push(['warn', message]),
  }
}

function makeRegistry(workspaces = [], { archived = [], pinError = null, noRegistryPin = false, resolveByPath, create } = {}) {
  const registry = {
    workspaces,
    pinned: [],
    archivedSessionIds: archived,
    list() { return this.workspaces },
    async pinSession(id) {
      if (pinError) throw pinError
      this.pinned.push(id)
    },
  }
  if (noRegistryPin) delete registry.pinSession
  if (resolveByPath) registry.resolveByPath = resolveByPath
  if (create) registry.create = create
  return registry
}

function makeController(options = {}) {
  const calls = { resolve: [], create: [], rename: [], prompt: 0 }
  const controller = {
    calls,
    resolvable: new Set(options.resolvable ?? []),
    createResult: options.createResult ?? { sessionId: 'session-new-1' },
    async resolveAgent(id) {
      calls.resolve.push(id)
      if (options.resolveError) throw options.resolveError
      if (options.resolveCustom) return options.resolveCustom(id)
      if (this.resolvable.has(id)) return { agent: { id } }
      return { error: { message: `session "${id}" not found` } }
    },
    async create(request) {
      calls.create.push(request)
      if (options.createError) throw options.createError
      return typeof this.createResult === 'function' ? this.createResult(request) : this.createResult
    },
    async rename(request) {
      calls.rename.push(request)
      if (options.renameError) throw options.renameError
      return { title: request.title, seq: 1 }
    },
    async prompt() { calls.prompt += 1; return { accepted: true } },
  }
  return controller
}

test('canResolveAgent handles {agent}, {error}, and thrown errors', async () => {
  assert.deepEqual(await canResolveAgent({ resolveAgent: async () => ({ agent: { id: 'a' } }) }, 'a'), { ok: true, agent: { id: 'a' } })
  const missing = await canResolveAgent({ resolveAgent: async () => ({ error: { message: 'not found' } }) }, 'b')
  assert.equal(missing.ok, false)
  assert.ok(missing.message.includes('not found'))
  const thrown = await canResolveAgent({ resolveAgent: async () => { throw new Error('resume exploded') } }, 'c')
  assert.equal(thrown.ok, false)
  assert.ok(thrown.message.includes('resume exploded'))
  assert.equal((await canResolveAgent({}, 'd')).ok, false)
})

test('readArchivedSessionIds tolerates arrays, iterables, and broken getters', () => {
  assert.deepEqual(readArchivedSessionIds({ archivedSessionIds: ['a', 'b'] }), ['a', 'b'])
  assert.deepEqual(readArchivedSessionIds({ archivedSessionIds: new Set(['x']) }), ['x'])
  assert.deepEqual(readArchivedSessionIds({ get archivedSessionIds() { throw new Error('no') } }), [])
  assert.deepEqual(readArchivedSessionIds(undefined), [])
})

test('config.sessionId has priority when unarchived and resolvable', async () => {
  const config = normalizeConfig({ sessionId: 'session-config' }, { packageDir })
  const controller = makeController({ resolvable: ['session-config', 'session-saved'] })
  const registry = makeRegistry([{ id: 'ws-1', path: 'C:/ws', title: 'WS' }])
  const result = await resolveTargetSession({
    config, state: { voiceSessionId: 'session-saved' }, workspaceRegistry: registry,
    sessionController: controller, logger: makeLogger(),
  })
  assert.deepEqual(result, { sessionId: 'session-config', source: 'config', created: false, workspaceId: null, title: null })
  assert.deepEqual(controller.calls.resolve, ['session-config'])
  assert.equal(controller.calls.create.length, 0)
})

test('archived config.sessionId falls back to the saved voice session', async () => {
  const config = normalizeConfig({ sessionId: 'session-archived' }, { packageDir })
  const controller = makeController({ resolvable: ['session-archived', 'session-saved'] })
  const registry = makeRegistry([{ id: 'ws-1', path: 'C:/ws', title: 'WS' }], { archived: ['session-archived'] })
  const logger = makeLogger()
  const result = await resolveTargetSession({
    config, state: { voiceSessionId: 'session-saved' }, workspaceRegistry: registry,
    sessionController: controller, logger,
  })
  assert.equal(result.sessionId, 'session-saved')
  assert.equal(result.source, 'state')
  assert.equal(controller.calls.resolve.includes('session-archived'), false)
  assert.ok(logger.logs.some(([level, message]) => level === 'warn' && message.includes('已归档')))
})

test('unresolvable config.sessionId falls back to state, then to creating a new session', async () => {
  const config = normalizeConfig({ sessionId: 'session-gone' }, { packageDir })
  const controller = makeController({ resolvable: ['session-saved'] })
  const registry = makeRegistry([{ id: 'ws-1', path: 'C:/ws', title: 'WS' }])
  const reuse = await resolveTargetSession({
    config, state: { voiceSessionId: 'session-saved' }, workspaceRegistry: registry,
    sessionController: controller, logger: makeLogger(),
  })
  assert.equal(reuse.sessionId, 'session-saved')
  assert.deepEqual(controller.calls.resolve, ['session-gone', 'session-saved'])

  const controller2 = makeController({ createResult: { sessionId: 'session-fresh' } })
  const result = await resolveTargetSession({
    config, state: { voiceSessionId: 'session-stale' }, workspaceRegistry: registry,
    sessionController: controller2, logger: makeLogger(),
  })
  assert.equal(result.sessionId, 'session-fresh')
  assert.equal(result.source, 'created')
  assert.equal(result.created, true)
  assert.equal(result.workspaceId, 'ws-1')
  assert.deepEqual(controller2.calls.create, [{ workspaceId: 'ws-1' }])
  assert.deepEqual(controller2.calls.rename, [{ sessionId: 'session-fresh', title: '大肥鱼 · 语音助手' }])
  assert.deepEqual(registry.pinned, ['session-fresh'])
})

test('create passes workspaceId and agentPreset, renames, and pins the new session', async () => {
  const config = normalizeConfig({
    workspacePath: 'C:/custom/ws',
    agentPreset: 'voice',
    sessionTitle: '我的语音会话',
  }, { packageDir })
  const ws1 = { id: 'ws-first', path: 'C:/first', title: 'First' }
  const wsCustom = { id: 'ws-custom', path: 'C:/custom/ws', title: 'Custom' }
  const controller = makeController({ createResult: { sessionId: 'session-voice', agentPreset: 'voice' } })
  const registry = makeRegistry([ws1, wsCustom], { resolveByPath: async (value) => value === path.normalize('C:/custom/ws') ? wsCustom : undefined })
  const result = await resolveTargetSession({
    config, state: {}, workspaceRegistry: registry, sessionController: controller, logger: makeLogger(),
  })
  assert.equal(result.sessionId, 'session-voice')
  assert.equal(result.workspaceId, 'ws-custom')
  assert.equal(result.title, '我的语音会话')
  assert.deepEqual(controller.calls.create, [{ workspaceId: 'ws-custom', agentPreset: 'voice' }])
  assert.deepEqual(controller.calls.rename, [{ sessionId: 'session-voice', title: '我的语音会话' }])
  assert.deepEqual(registry.pinned, ['session-voice'])
})

test('workspacePath creates a workspace when resolveByPath misses and falls back when creation fails', async () => {
  const config = normalizeConfig({ workspacePath: 'C:/new/ws' }, { packageDir })
  const first = { id: 'ws-first', path: 'C:/first', title: 'First' }
  const created = { id: 'ws-created', path: 'C:/new/ws', title: '大肥鱼语音助手' }
  const createdCalls = []
  const requestedPath = path.normalize('C:/new/ws')
  const registry = makeRegistry([first], {
    resolveByPath: async () => undefined,
    create: async (path, title) => { createdCalls.push({ path, title }); return created },
  })
  const controller = makeController({ createResult: { sessionId: 'session-1' } })
  const result = await resolveTargetSession({
    config, state: {}, workspaceRegistry: registry, sessionController: controller, logger: makeLogger(),
  })
  assert.equal(result.workspaceId, 'ws-created')
  assert.deepEqual(createdCalls, [{ path: requestedPath, title: '大肥鱼语音助手' }])
  assert.deepEqual(controller.calls.create, [{ workspaceId: 'ws-created' }])

  const failingRegistry = makeRegistry([first], {
    resolveByPath: async () => undefined,
    create: async () => { throw new Error('directory missing') },
  })
  const controller2 = makeController({ createResult: { sessionId: 'session-2' } })
  const logger = makeLogger()
  const fallback = await resolveTargetSession({
    config, state: {}, workspaceRegistry: failingRegistry, sessionController: controller2, logger,
  })
  assert.equal(fallback.workspaceId, 'ws-first')
  assert.deepEqual(controller2.calls.create, [{ workspaceId: 'ws-first' }])
  assert.ok(logger.logs.some(([level, message]) => level === 'warn' && message.includes('workspacePath')))
})

test('rename and pin failures only warn; missing workspace list still creates', async () => {
  const config = normalizeConfig({ workspacePath: undefined }, { packageDir })
  const controller = makeController({ createResult: { sessionId: 'session-no-ws' }, renameError: new Error('rename denied') })
  const registry = makeRegistry([], { pinError: new Error('pin denied') })
  const logger = makeLogger()
  const result = await resolveTargetSession({
    config, state: {}, workspaceRegistry: registry, sessionController: controller, logger,
  })
  assert.equal(result.sessionId, 'session-no-ws')
  assert.equal(result.workspaceId, null)
  assert.deepEqual(controller.calls.create, [{}])
  assert.equal(controller.calls.rename.length, 1)
  assert.ok(logger.logs.some(([level, message]) => level === 'warn' && message.includes('重命名')))
  assert.ok(logger.logs.some(([level, message]) => level === 'warn' && message.includes('置顶')))
})

test('workspace.pinSession fallback works and archived saved session triggers recreation', async () => {
  const config = normalizeConfig({}, { packageDir })
  const workspacePins = []
  const ws = { id: 'ws-1', path: 'C:/ws', title: 'WS', pinSession: async (id) => workspacePins.push(id) }
  const registry = makeRegistry([ws], { noRegistryPin: true, archived: ['session-archived'] })
  const controller = makeController({ createResult: { sessionId: 'session-new' } })
  const result = await resolveTargetSession({
    config, state: { voiceSessionId: 'session-archived' }, workspaceRegistry: registry,
    sessionController: controller, logger: makeLogger(),
  })
  assert.equal(result.sessionId, 'session-new')
  assert.equal(controller.calls.resolve.includes('session-archived'), false)
  assert.deepEqual(workspacePins, ['session-new'])
})

test('create failures surface as VoiceError session-create-failed', async () => {
  const config = normalizeConfig({}, { packageDir })
  const registry = makeRegistry([{ id: 'ws-1', path: 'C:/ws', title: 'WS' }])
  const controller = makeController({ createError: new Error('disk full') })
  await assert.rejects(
    resolveTargetSession({ config, state: {}, workspaceRegistry: registry, sessionController: controller, logger: makeLogger() }),
    (error) => error.code === 'session-create-failed' && error.message.includes('disk full'),
  )
  const badController = makeController({ createResult: {} })
  await assert.rejects(
    resolveTargetSession({ config, state: {}, workspaceRegistry: registry, sessionController: badController, logger: makeLogger() }),
    (error) => error.code === 'session-create-failed',
  )
})

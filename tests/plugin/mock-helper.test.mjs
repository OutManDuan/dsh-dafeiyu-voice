import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { VoiceAssistant } from '../../lib/assistant.js'
import { normalizeConfig } from '../../lib/config.js'
import { HelperBridge } from '../../lib/helper-bridge.js'
import { RuntimeStore } from '../../lib/runtime-store.js'

const mockHelperPath = path.join(path.dirname(fileURLToPath(import.meta.url)), 'fixtures', 'mock-helper.mjs')

async function waitUntil(predicate, timeoutMs = 8000) {
  const started = Date.now()
  while (!predicate()) {
    if (Date.now() - started > timeoutMs) throw new Error('waitUntil timed out')
    await new Promise(resolve => setTimeout(resolve, 10))
  }
}

test('real child process mock helper drives query -> prompt -> reply -> speak -> listen', async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'dafeiyu-mock-helper-'))
  const runtimeDir = path.join(dir, 'runtime')
  const logs = []
  const logger = {
    debug: (m) => logs.push(['debug', m]),
    info: (m) => logs.push(['info', m]),
    warn: (m) => logs.push(['warn', m]),
    error: (m) => logs.push(['error', m]),
  }
  const store = new RuntimeStore({ runtimeDir, logger })
  const config = normalizeConfig({ replyTimeoutMs: 5000, speakTimeoutMs: 5000, conciseReplies: false }, { packageDir: dir })
  const helperMessages = []
  const lifecycles = []
  let assistant = null

  const bridge = new HelperBridge({
    command: process.execPath,
    args: [mockHelperPath],
    cwd: dir,
    env: { ...process.env },
    logger,
    writeBridgeLog: (line) => store.appendBridgeLog(line),
    onMessage: (message) => {
      helperMessages.push(message)
      assistant.handleHelperMessage(message)
    },
    onLifecycle: (event) => {
      lifecycles.push(event)
      assistant.handleHelperLifecycle(event)
    },
    shutdownGraceMs: 1500,
    killGraceMs: 500,
  })

  const prompts = []
  const controller = {
    async resolveAgent() { return { error: { message: 'not found' } } },
    async create(request) {
      assert.deepEqual(request, { workspaceId: 'ws-mock' })
      return { sessionId: 'mock-session-1' }
    },
    async rename(request) {
      assert.equal(request.sessionId, 'mock-session-1')
      assert.equal(request.title, '大肥鱼 · 语音助手')
      return { title: request.title, seq: 1 }
    },
    async prompt(request, signal) {
      prompts.push(request)
      setImmediate(() => {
        const emit = (event) => assistant.handleSessionEvent(request.sessionId, event)
        emit({ type: 'user/message', seq: 1, data: { id: 'u1', source: { kind: 'user', rpcId: request.requestId }, content: request.content } })
        emit({ type: 'assistant/message', seq: 2, data: { message: { id: 'msg-1', content: [{ type: 'text', text: '这是来自模拟会话的最终回复。' }] } } })
        emit({ type: 'turn/end', seq: 3, data: { reason: { kind: 'completed' } } })
      })
      return { accepted: true }
    },
  }
  const pinned = []
  const registry = {
    archivedSessionIds: [],
    list: () => [{ id: 'ws-mock', path: dir, title: 'Mock WS' }],
    pinSession: async (id) => { pinned.push(id) },
  }
  const readAloudCalls = { plan: 0, synthesize: [] }
  const readAloud = {
    async plan(target, signal) {
      readAloudCalls.plan += 1
      assert.deepEqual(target, { sessionId: 'mock-session-1', messageId: 'msg-1' })
      return { seq: 2, segments: [{ start: 0, end: 4 }], voice: 'mock-voice', sampleRate: 24000 }
    },
    async *synthesize(request, signal) {
      readAloudCalls.synthesize.push(request)
      yield { pcm: Buffer.alloc(12, 1).toString('base64') }
    },
  }

  assistant = new VoiceAssistant({
    config,
    logger,
    store,
    bridge,
    sessionController: controller,
    workspaceRegistry: registry,
    getReadAloud: () => readAloud,
    getTextToSpeech: () => undefined,
  })

  t.after(async () => {
    await assistant.dispose().catch(() => {})
    fs.rmSync(dir, { recursive: true, force: true })
  })

  assistant.start()
  await waitUntil(() => {
    const status = assistant.status
    return status.state === 'active'
      && status.lastSpeakEngine === 'readAloud'
      && status.helper.lastStatus?.detail === 'got listen'
  })

  const status = JSON.parse(fs.readFileSync(path.join(runtimeDir, 'status.json'), 'utf8'))
  assert.equal(status.state, 'active')
  assert.equal(status.processing, false)
  assert.equal(status.lastQuery, '请用一句话介绍大肥鱼语音助手')
  assert.equal(status.lastReply, '这是来自模拟会话的最终回复。')
  assert.equal(status.lastSpeakEngine, 'readAloud')
  assert.equal(status.lastError, null)
  assert.equal(status.lastErrorCode, null)
  assert.equal(status.sessionId, 'mock-session-1')
  assert.equal(status.helper.ready, true)
  assert.equal(status.helper.inputDevice, 'Mock Mic')
  assert.equal(status.helper.outputDevice, 'Mock Speaker')
  assert.equal(status.helper.wake, '大肥鱼')
  assert.equal(typeof status.helper.pid, 'number')
  assert.equal(prompts.length, 1)
  assert.equal(prompts[0].content[0].text, '请用一句话介绍大肥鱼语音助手')
  assert.match(prompts[0].requestId, /^dafeiyu-/)
  assert.equal(readAloudCalls.plan, 1)
  assert.equal(readAloudCalls.synthesize.length, 1)
  assert.deepEqual(pinned, ['mock-session-1'])
  assert.equal(JSON.parse(fs.readFileSync(path.join(runtimeDir, 'state.json'), 'utf8')).voiceSessionId, 'mock-session-1')

  assert.ok(helperMessages.some(message => message.type === 'status' && message.detail === 'got mute'))
  assert.ok(helperMessages.some(message => message.type === 'status' && typeof message.detail === 'string' && message.detail.startsWith('got speak rate=24000 bytes=12 ')))
  assert.ok(helperMessages.some(message => message.type === 'status' && message.detail === 'got listen'))
  assert.ok(lifecycles.some(event => event.type === 'ready' && event.wake === '大肥鱼'))

  const eventTypes = store.readEvents().map(event => event.type)
  for (const type of ['plugin/start', 'helper/ready', 'wake', 'query', 'session', 'reply', 'speak']) {
    assert.ok(eventTypes.includes(type), `missing event type ${type}`)
  }
  const bridgeLog = fs.readFileSync(path.join(runtimeDir, 'bridge.log'), 'utf8')
  assert.ok(bridgeLog.includes('[helper] 就绪'))
  assert.ok(bridgeLog.includes('mock helper stderr line'))
  assert.ok(logs.some(([level, message]) => level === 'info' && message.includes('[speak]')))

  await assistant.dispose()
  assert.equal(assistant.status.state, 'stopped')
  assert.equal(bridge.isRunning(), false)
  assert.equal(bridge.pendingCount, 0)
  assert.ok(helperMessages.some(message => message.type === 'status' && message.detail === 'got shutdown'))
  const stopped = JSON.parse(fs.readFileSync(path.join(runtimeDir, 'status.json'), 'utf8'))
  assert.equal(stopped.state, 'stopped')
})

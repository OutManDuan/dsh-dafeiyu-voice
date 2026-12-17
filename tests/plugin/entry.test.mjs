import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const testsDir = path.dirname(fileURLToPath(import.meta.url))
const packageDir = path.resolve(testsDir, '..', '..')
const mockHelperPath = path.join(testsDir, 'fixtures', 'mock-helper.mjs')
const moduleUrl = pathToFileURL(path.join(packageDir, 'index.js')).href

async function waitUntil(predicate, timeoutMs = 8000) {
  const started = Date.now()
  while (!predicate()) {
    if (Date.now() - started > timeoutMs) throw new Error('waitUntil timed out')
    await new Promise(resolve => setTimeout(resolve, 10))
  }
}

test('index.js apply() wires bridge, store, and session/event listener (real child mock helper)', async (t) => {
  const entry = await import(moduleUrl)
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'dafeiyu-entry-'))
  const runtimeDir = path.join(dir, 'runtime')
  const statusPath = path.join(runtimeDir, 'status.json')
  const logs = []
  const logger = {
    debug: (...args) => logs.push(args.join(' ')),
    info: (...args) => logs.push(args.join(' ')),
    warn: (...args) => logs.push(args.join(' ')),
    error: (...args) => logs.push(args.join(' ')),
  }
  const handlers = new Map()
  const effects = []
  const effectLabels = []
  const prompts = []
  const controller = {
    async resolveAgent() { return { error: { message: 'not found' } } },
    async create(request) {
      assert.deepEqual(request, { workspaceId: 'ws-entry' })
      return { sessionId: 'entry-session-1' }
    },
    async rename(request) {
      assert.equal(request.sessionId, 'entry-session-1')
      assert.equal(request.title, '测试语音会话')
      return { title: request.title, seq: 1 }
    },
    async prompt(request) {
      prompts.push(request)
      setImmediate(() => {
        const deliver = (event) => {
          const listener = handlers.get('session/event')
          assert.ok(listener, 'session/event listener must be registered')
          listener({ id: request.sessionId }, event)
        }
        deliver({ type: 'user/message', seq: 1, data: { id: 'u1', source: { kind: 'user', rpcId: request.requestId }, content: request.content } })
        deliver({ type: 'assistant/message', seq: 2, data: { message: { id: 'entry-msg-1', content: [{ type: 'text', text: '入口测试回复' }] } } })
        deliver({ type: 'turn/end', seq: 3, data: { reason: { kind: 'completed' } } })
      })
      return { accepted: true }
    },
  }
  const pinned = []
  const registry = {
    archivedSessionIds: [],
    list: () => [{ id: 'ws-entry', path: dir, title: 'Entry WS' }],
    pinSession: async (id) => { pinned.push(id) },
  }
  const readAloudCalls = { plan: 0, synthesize: 0 }
  const readAloud = {
    async plan(target, signal) {
      readAloudCalls.plan += 1
      assert.deepEqual(target, { sessionId: 'entry-session-1', messageId: 'entry-msg-1' })
      return { seq: 2, segments: [{ start: 0, end: 4 }], voice: 'entry-voice', sampleRate: 24000 }
    },
    async *synthesize(request, signal) {
      readAloudCalls.synthesize += 1
      yield { pcm: Buffer.from([1, 0, 3, 0]).toString('base64') }
    },
  }
  const ctx = {
    logger,
    sessionController: controller,
    workspaceRegistry: registry,
    agents: {},
    sessions: {},
    get(name) {
      if (name === 'readAloud') return readAloud
      return undefined
    },
    on(event, listener) {
      handlers.set(event, listener)
      return () => { if (handlers.get(event) === listener) handlers.delete(event) }
    },
    effect(fn, label) {
      effectLabels.push(label)
      const disposer = fn()
      effects.push(disposer)
      return () => {}
    },
  }
  let disposed = false
  const dispose = async () => {
    if (disposed) return
    disposed = true
    for (const disposer of effects.reverse()) {
      if (typeof disposer === 'function') await disposer()
    }
  }
  t.after(async () => {
    await dispose().catch(() => {})
    fs.rmSync(dir, { recursive: true, force: true })
  })

  entry.apply(ctx, {
    pythonPath: process.execPath,
    helperScript: mockHelperPath,
    modelsDir: path.join(dir, 'models'),
    runtimeDir,
    replyTimeoutMs: 5000,
    speakTimeoutMs: 5000,
    conciseReplies: false,
    desktopPet: false,
    keyword: '大肥鱼',
    sessionTitle: '测试语音会话',
  })

  const readStatus = () => JSON.parse(fs.readFileSync(statusPath, 'utf8'))
  await waitUntil(() => {
    if (!fs.existsSync(statusPath)) return false
    const status = readStatus()
    return status.state === 'active'
      && status.lastSpeakEngine === 'readAloud'
      && status.helper.lastStatus?.detail === 'got listen'
  })

  const status = readStatus()
  assert.equal(status.lastQuery, '请用一句话介绍大肥鱼语音助手')
  assert.equal(status.lastReply, '入口测试回复')
  assert.equal(status.lastError, null)
  assert.equal(status.sessionId, 'entry-session-1')
  assert.equal(status.helper.inputDevice, 'Mock Mic')
  assert.equal(prompts.length, 1)
  assert.match(prompts[0].requestId, /^dafeiyu-/)
  assert.equal(prompts[0].content[0].text, '请用一句话介绍大肥鱼语音助手')
  assert.equal(readAloudCalls.plan, 1)
  assert.equal(readAloudCalls.synthesize, 1)
  assert.deepEqual(pinned, ['entry-session-1'])
  assert.equal(effects.length, 1)

  const logText = logs.join('\n')
  for (const tag of ['[helper]', '[wake]', '[query]', '[session]', '[speak]']) {
    assert.ok(logText.includes(tag), `missing log tag ${tag}`)
  }
  const events = fs.readFileSync(path.join(runtimeDir, 'events.jsonl'), 'utf8').trim().split('\n').map(line => JSON.parse(line))
  for (const type of ['plugin/start', 'helper/ready', 'wake', 'query', 'session', 'reply', 'speak']) {
    assert.ok(events.some(event => event.type === type), `missing event ${type}`)
  }
  // Audio payloads never reach events.jsonl or status.json.
  const rawAudio = Buffer.from([1, 0, 3, 0]).toString('base64')
  assert.equal(fs.readFileSync(statusPath, 'utf8').includes(rawAudio), false)
  assert.equal(fs.readFileSync(path.join(runtimeDir, 'events.jsonl'), 'utf8').includes('"pcm"'), false)
  const bridgeLog = fs.readFileSync(path.join(runtimeDir, 'bridge.log'), 'utf8')
  assert.ok(bridgeLog.includes('[helper] 就绪'))
  assert.ok(bridgeLog.includes('mock helper stderr line'))
  assert.ok(logText.includes('mock helper stderr line'))

  await dispose()
  assert.equal(readStatus().state, 'stopped')
  assert.equal(handlers.has('session/event'), false)
  assert.ok(fs.readFileSync(path.join(runtimeDir, 'events.jsonl'), 'utf8').includes('plugin/stop'))
})

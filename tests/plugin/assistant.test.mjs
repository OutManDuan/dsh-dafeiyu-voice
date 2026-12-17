import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { VoiceAssistant } from '../../lib/assistant.js'
import { normalizeConfig } from '../../lib/config.js'
import { VoiceError } from '../../lib/errors.js'
import { RuntimeStore } from '../../lib/runtime-store.js'

class FakeBridge {
  constructor() {
    this.running = true
    this.ready = true
    this.sent = []
    this.failedSends = []
    this.pending = new Map()
    this.autoDone = true
    this.shutdownCalls = 0
    this.startCalls = 0
  }
  start() { this.startCalls += 1; return true }
  isRunning() { return this.running }
  isReady() { return this.running && this.ready }
  expectSpeakDone(id, timeoutMs) {
    let resolveFn
    let rejectFn
    const promise = new Promise((resolve, reject) => { resolveFn = resolve; rejectFn = reject })
    const waiter = {
      id,
      timer: null,
      settled: false,
      resolve: (value) => {
        if (waiter.settled) return
        waiter.settled = true
        clearTimeout(waiter.timer)
        this.pending.delete(id)
        resolveFn(value)
      },
      reject: (error) => {
        if (waiter.settled) return
        waiter.settled = true
        clearTimeout(waiter.timer)
        this.pending.delete(id)
        rejectFn(error)
      },
    }
    waiter.timer = setTimeout(() => {
      waiter.reject(new VoiceError('speak-timeout', '等待 helper 播报完成超时'))
    }, timeoutMs)
    this.pending.set(id, waiter)
    return {
      id,
      promise,
      cancel: (reason) => waiter.reject(reason instanceof Error ? reason : new VoiceError('cancelled', 'cancelled')),
    }
  }
  send(message) {
    if (!this.running) {
      this.failedSends.push(message)
      return false
    }
    this.sent.push(message)
    if ((message.type === 'speak' || message.type === 'say') && this.autoDone === true) {
      const waiter = this.pending.get(message.id)
      if (waiter) queueMicrotask(() => waiter.resolve({ id: message.id }))
    }
    return true
  }
  simulateExit() {
    this.running = false
    this.ready = false
    for (const waiter of [...this.pending.values()]) waiter.reject(new VoiceError('helper-exited', '语音 helper 已退出'))
  }
  rejectAllPending(reason) {
    for (const waiter of [...this.pending.values()]) waiter.reject(reason instanceof Error ? reason : new VoiceError('cancelled', 'cancelled'))
  }
  async shutdown() {
    this.shutdownCalls += 1
    this.running = false
    this.ready = false
    for (const waiter of [...this.pending.values()]) waiter.reject(new VoiceError('disposed', '插件已停用'))
  }
}

class FakeSessionController {
  constructor() {
    this.prompts = []
    this.creates = []
    this.renames = []
    this.resolvable = new Set()
    this.nextSessionId = 'session-voice-1'
    this.onPrompt = null
  }
  async resolveAgent(id) {
    if (this.resolvable.has(id)) return { agent: { id } }
    return { error: { message: `session "${id}" was not found` } }
  }
  async create(request) {
    this.creates.push(request)
    const id = this.nextSessionId
    this.resolvable.add(id)
    return { sessionId: id }
  }
  async rename(request) {
    this.renames.push(request)
    return { title: request.title, seq: 1 }
  }
  async prompt(request, signal) {
    this.prompts.push(request)
    if (this.onPrompt) this.onPrompt(request, signal)
    return { accepted: true }
  }
}

function makeWorkspaceRegistry() {
  return {
    archivedSessionIds: [],
    workspaces: [{ id: 'ws-1', path: 'C:/ws', title: '默认工作区' }],
    pinned: [],
    list() { return this.workspaces },
    async pinSession(id) { this.pinned.push(id) },
  }
}

function makeReadAloud({
  frame = Buffer.from([1, 0, 2, 0, 3, 0]),
  segments = [{ start: 0, end: 4 }, { start: 4, end: 8 }],
  sampleRate = 24000,
  planError = null,
} = {}) {
  const calls = { plan: [], synthesize: [] }
  return {
    calls,
    async plan(target, signal) {
      calls.plan.push(target)
      if (planError) throw planError
      return { seq: 9, segments, voice: 'v-test', sampleRate }
    },
    async *synthesize(request, signal) {
      calls.synthesize.push(request)
      yield { pcm: frame.toString('base64') }
    },
  }
}

function makeTts({
  sampleRate = 16000,
  phase = 'ready',
  reason,
  maxCharacters = 1000,
  frame = Buffer.from([9, 0, 8, 0]),
} = {}) {
  const calls = { snapshot: 0, resolve: [], synthesize: [] }
  return {
    calls,
    snapshot() {
      calls.snapshot += 1
      return {
        providers: [{
          id: 'tts-1',
          name: 'Mock TTS',
          audio: { encoding: 'pcm-s16le', sampleRate },
          voice: 'zh-CN-Yunxi',
          voices: ['zh-CN-Yunxi'],
          maxCharacters,
          availability: phase === 'ready' ? { phase: 'ready' } : { phase, reason },
        }],
        selected: 'tts-1',
      }
    },
    resolve(request) {
      calls.resolve.push(request)
      return { text: request.text, voice: request.voice ?? 'zh-CN-Yunxi', provider: {} }
    },
    async *synthesize(spec, signal) {
      calls.synthesize.push(spec)
      yield frame
    },
  }
}

function makeHarness(t, options = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'dafeiyu-assistant-'))
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }))
  const runtimeDir = path.join(dir, 'runtime')
  const logs = []
  const logger = {
    debug: (m) => logs.push(['debug', m]),
    info: (m) => logs.push(['info', m]),
    warn: (m) => logs.push(['warn', m]),
    error: (m) => logs.push(['error', m]),
  }
  const store = new RuntimeStore({ runtimeDir, logger })
  const config = normalizeConfig({
    replyTimeoutMs: 1500,
    speakTimeoutMs: 1000,
    failureSpeakTimeoutMs: 500,
    // The legacy speech-chain tests below exercise the full-read mode; concise
    // mode (the production default) has its own tests below and in text.test.js.
    conciseReplies: false,
    ...(options.config ?? {}),
  }, { packageDir: dir })
  const bridge = new FakeBridge()
  const controller = new FakeSessionController()
  const registry = makeWorkspaceRegistry()
  const h = {
    dir, runtimeDir, logs, logger, store, config, bridge, controller, registry,
    readAloud: options.readAloud,
    textToSpeech: options.textToSpeech,
    systemPrompt: options.systemPrompt,
    assistant: null,
  }
  h.assistant = new VoiceAssistant({
    config,
    logger,
    store,
    bridge,
    sessionController: controller,
    workspaceRegistry: registry,
    getReadAloud: () => h.readAloud,
    getTextToSpeech: () => h.textToSpeech,
    getSystemPrompt: () => h.systemPrompt,
    randomUUID: (() => { let n = 0; return () => `uuid-${++n}` })(),
  })
  h.emitFor = (sessionId, event) => h.assistant.handleSessionEvent(sessionId, event)
  h.emitTurn = (req, {
    replyText = '最终回复',
    replyMarkdown = null,
    messageId = 'm-final',
    withOld = true,
    intermediateText = null,
    endKind = 'completed',
    endExtra = {},
  } = {}) => {
    const sid = req.sessionId
    if (withOld) {
      h.emitFor(sid, { type: 'user/message', seq: 1, data: { id: 'u-old', source: { kind: 'user', rpcId: 'old-rpc' }, content: [{ type: 'text', text: '旧问题' }] } })
      h.emitFor(sid, { type: 'assistant/message', seq: 2, data: { message: { id: 'm-old', content: [{ type: 'text', text: '旧回复' }] } } })
      h.emitFor(sid, { type: 'turn/end', seq: 3, data: { reason: { kind: 'completed' } } })
    }
    h.emitFor(sid, { type: 'user/message', seq: 4, data: { id: 'u-new', source: { kind: 'user', rpcId: req.requestId, clientTimeZone: 'Asia/Shanghai' }, content: req.content } })
    if (intermediateText) {
      h.emitFor(sid, { type: 'assistant/message', seq: 5, data: { message: { id: 'm-mid', content: [{ type: 'text', text: intermediateText }] } } })
    }
    h.emitFor(sid, { type: 'assistant/message', seq: 6, data: { message: { id: messageId, content: [{ type: 'text', text: replyMarkdown ?? replyText }] } } })
    h.emitFor(sid, { type: 'turn/end', seq: 7, data: { reason: { kind: endKind, ...endExtra } } })
  }
  h.autoReply = (overrides = {}) => {
    controller.onPrompt = (req) => { queueMicrotask(() => h.emitTurn(req, overrides)) }
  }
  h.query = (text, mode = 'followup') => {
    h.assistant.handleHelperMessage({ type: 'query', text, raw: text, mode })
    return h.assistant.currentTask
  }
  h.statusFile = () => JSON.parse(fs.readFileSync(path.join(runtimeDir, 'status.json'), 'utf8'))
  h.events = () => store.readEvents()
  h.sentTypes = () => bridge.sent.map(message => message.type)
  h.logText = () => logs.map(([level, message]) => `${level}:${message}`).join('\n')
  h.assistant.start()
  h.assistant.handleHelperLifecycle({ type: 'starting', pid: 4321, restartCount: 0 })
  h.assistant.handleHelperLifecycle({
    type: 'ready', pid: 4321, inputDevice: 'Mock Mic', outputDevice: 'Mock Speaker', wake: '大肥鱼', restartCount: 0,
  })
  return h
}

async function waitUntil(predicate, timeoutMs = 2000) {
  const started = Date.now()
  while (!predicate()) {
    if (Date.now() - started > timeoutMs) throw new Error('waitUntil timed out')
    await new Promise(resolve => setTimeout(resolve, 5))
  }
}

test('query -> dedicated session -> prompt -> final reply -> readAloud PCM speak -> listen', async (t) => {
  const readAloud = makeReadAloud()
  const h = makeHarness(t, { readAloud })
  h.autoReply({ replyText: '最终回复', replyMarkdown: '**最终回复**', intermediateText: '中间过程' })

  assert.equal(h.statusFile().state, 'listening')
  assert.equal(h.statusFile().helper.ready, true)
  assert.equal(h.statusFile().helper.inputDevice, 'Mock Mic')
  assert.equal(h.statusFile().helper.outputDevice, 'Mock Speaker')
  assert.equal(h.statusFile().helper.wake, '大肥鱼')

  h.assistant.handleHelperMessage({ type: 'wake', mode: 'session' })
  assert.equal(h.statusFile().detail, '对话已激活，等待你说 over 结束发言')
  assert.ok(h.events().some(event => event.type === 'wake' && event.mode === 'session'))

  const task = h.query('今天几号？')
  const result = await task
  assert.equal(result.ok, true)

  assert.deepEqual(h.controller.creates, [{ workspaceId: 'ws-1' }])
  assert.deepEqual(h.controller.renames, [{ sessionId: 'session-voice-1', title: '大肥鱼 · 语音助手' }])
  assert.deepEqual(h.registry.pinned, ['session-voice-1'])
  assert.equal(h.controller.prompts.length, 1)
  const prompt = h.controller.prompts[0]
  assert.match(prompt.requestId, /^dafeiyu-uuid-\d+$/)
  assert.equal(prompt.sessionId, 'session-voice-1')
  assert.equal(prompt.mode, 'queue')
  assert.deepEqual(prompt.content, [{ type: 'text', text: '今天几号？' }])
  assert.equal(prompt.clientTimeZone, 'Asia/Shanghai')

  assert.deepEqual(h.sentTypes(), ['mute', 'speak', 'listen'])
  assert.deepEqual(h.bridge.sent[0], { type: 'mute', reason: 'processing' })
  const speak = h.bridge.sent[1]
  assert.equal(speak.sample_rate, 24000)
  const expectedPcm = Buffer.concat([Buffer.from([1, 0, 2, 0, 3, 0]), Buffer.from([1, 0, 2, 0, 3, 0])])
  assert.deepEqual(Buffer.from(speak.pcm, 'base64'), expectedPcm)
  assert.equal(readAloud.calls.plan.length, 1)
  assert.deepEqual(readAloud.calls.plan[0], { sessionId: 'session-voice-1', messageId: 'm-final' })
  assert.equal(readAloud.calls.synthesize.length, 2)
  assert.deepEqual(readAloud.calls.synthesize[0], {
    sessionId: 'session-voice-1', messageId: 'm-final', seq: 9, start: 0, end: 4, voice: 'v-test',
  })
  assert.deepEqual(h.bridge.sent[2], { type: 'listen', mode: 'session' })

  const status = h.statusFile()
  assert.equal(status.state, 'active')
  assert.equal(status.processing, false)
  assert.equal(status.currentRequestId, null)
  assert.equal(status.sessionId, 'session-voice-1')
  assert.equal(status.lastQuery, '今天几号？')
  assert.equal(status.lastReply, '**最终回复**')
  assert.equal(status.lastSpeakEngine, 'readAloud')
  assert.equal(status.lastError, null)
  assert.equal(status.lastErrorCode, null)
  assert.equal(status.speakReplies, true)
  assert.ok(Date.parse(status.updatedAt) > 0)
  assert.ok(Date.parse(status.lastReplyAt) > 0)
  assert.ok(Date.parse(status.lastSpokenAt) > 0)
  assert.equal(typeof status.lastDurationMs, 'number')
  assert.equal(status.helper.state, 'ready')
  assert.equal(status.helper.ready, true)
  assert.equal(status.helper.pid, 4321)
  assert.equal(status.helper.restarts, 0)
  assert.equal(h.assistant.waiters.size, 0)

  const stateFile = JSON.parse(fs.readFileSync(path.join(h.runtimeDir, 'state.json'), 'utf8'))
  assert.equal(stateFile.voiceSessionId, 'session-voice-1')
  assert.ok(Date.parse(stateFile.updatedAt) > 0)
  const events = h.events()
  const types = events.map(event => event.type)
  for (const expected of ['plugin/start', 'helper/ready', 'wake', 'query', 'session', 'reply', 'speak']) {
    assert.ok(types.includes(expected), `missing event ${expected}`)
  }
  for (const event of events) {
    assert.equal(typeof event.time, 'string')
    assert.equal(typeof event.type, 'string')
    assert.ok('reqId' in event)
    assert.equal(typeof event.text, 'string')
  }
  const rawEvents = fs.readFileSync(path.join(h.runtimeDir, 'events.jsonl'), 'utf8')
  const rawStatus = fs.readFileSync(path.join(h.runtimeDir, 'status.json'), 'utf8')
  assert.equal(rawEvents.includes(speak.pcm), false)
  assert.equal(rawEvents.includes('"pcm"'), false)
  assert.equal(rawStatus.includes(speak.pcm), false)
  const logs = h.logText()
  for (const tag of ['[wake]', '[query]', '[session]', '[speak]']) assert.ok(logs.includes(tag), `missing log tag ${tag}`)
  assert.equal(logs.includes(speak.pcm), false)
})

test('second query reuses the saved voice session and skips creation', async (t) => {
  const h = makeHarness(t, { readAloud: makeReadAloud() })
  h.autoReply()
  await h.query('第一问')
  assert.equal(h.controller.creates.length, 1)
  await h.query('第二问')
  assert.equal(h.controller.creates.length, 1)
  assert.equal(h.controller.prompts.length, 2)
  assert.equal(h.controller.prompts[1].sessionId, 'session-voice-1')
  assert.equal(h.controller.renames.length, 1)
  assert.equal(h.registry.pinned.length, 1)
  assert.deepEqual(h.sentTypes(), ['mute', 'speak', 'listen', 'mute', 'speak', 'listen'])
  const status = h.statusFile()
  assert.equal(status.lastQuery, '第二问')
  assert.equal(status.lastReply, '最终回复')
  assert.equal(status.sessionId, 'session-voice-1')
  const sessionEvents = h.events().filter(event => event.type === 'session')
  assert.equal(sessionEvents.length, 2)
  assert.ok(sessionEvents[0].text.includes('新建'))
  assert.ok(sessionEvents[1].text.includes('复用'))
})

test('a query arriving while processing is ignored; the next query runs sequentially', async (t) => {
  const h = makeHarness(t, { readAloud: makeReadAloud() })
  const task1 = h.query('第一问')
  await waitUntil(() => h.controller.prompts.length === 1)
  assert.equal(h.assistant.processing, true)
  h.assistant.handleHelperMessage({ type: 'query', text: '插队问题', raw: '插队问题', mode: 'one_shot' })
  assert.equal(h.controller.prompts.length, 1)
  assert.deepEqual(h.sentTypes(), ['mute'])
  assert.ok(h.events().some(event => event.type === 'query/ignored-busy' && event.text.includes('插队问题')))
  assert.ok(h.logText().includes('[query] 正在处理上一条请求，忽略'))

  h.emitTurn(h.controller.prompts[0], { replyText: '第一答' })
  const first = await task1
  assert.equal(first.ok, true)
  assert.deepEqual(h.sentTypes(), ['mute', 'speak', 'listen'])
  assert.equal(h.statusFile().lastQuery, '第一问')
  assert.equal(h.statusFile().lastReply, '第一答')

  h.autoReply({ replyText: '第二答' })
  const second = await h.query('第二问')
  assert.equal(second.ok, true)
  assert.equal(h.controller.prompts.length, 2)
  assert.equal(h.controller.prompts[1].content[0].text, '第二问')
  assert.deepEqual(h.sentTypes(), ['mute', 'speak', 'listen', 'mute', 'speak', 'listen'])
  assert.equal(h.statusFile().lastQuery, '第二问')
  assert.equal(h.statusFile().lastReply, '第二答')
})

test('turn/end error records failure, speaks SAPI notice, and resumes listening', async (t) => {
  const readAloud = makeReadAloud()
  const h = makeHarness(t, { readAloud })
  h.autoReply({
    replyText: '不完整输出',
    endKind: 'error',
    endExtra: { error: { message: '模型炸了', code: 'E_DOWN' } },
  })
  const result = await h.query('会失败的问题')
  assert.equal(result.ok, false)
  assert.deepEqual(h.sentTypes(), ['mute', 'say', 'listen'])
  assert.equal(h.bridge.sent[1].text, '抱歉，助手处理时出错了。')
  assert.equal(h.bridge.sent[1].voice, 'zh-CN')
  assert.equal(readAloud.calls.plan.length, 0)
  assert.equal(h.bridge.sent.some(message => message.type === 'speak'), false)
  const status = h.statusFile()
  assert.equal(status.state, 'active')
  assert.equal(status.processing, false)
  assert.equal(status.lastErrorCode, 'turn-error')
  assert.ok(status.lastError.includes('模型炸了'))
  assert.equal(status.lastReply, null)
  assert.equal(status.lastSpeakEngine, null)
  const events = h.events()
  assert.ok(events.some(event => event.type === 'error' && event.code === 'turn-error' && event.reqId === h.controller.prompts[0].requestId))
  assert.ok(events.some(event => event.type === 'speak' && event.engine === 'sapi'))
  assert.equal(events.some(event => event.type === 'reply'), false)
  assert.ok(h.logText().includes('[error]'))
})

test('reply timeout rejects the waiter, notifies via SAPI, and never leaves the flow hanging', async (t) => {
  const h = makeHarness(t, { config: { replyTimeoutMs: 60 }, readAloud: makeReadAloud() })
  h.controller.onPrompt = () => {}
  const result = await h.query('无人回复')
  assert.equal(result.ok, false)
  assert.equal(h.assistant.waiters.size, 0)
  assert.deepEqual(h.sentTypes(), ['mute', 'say', 'listen'])
  assert.equal(h.bridge.sent[1].text, '等待回复超时了，请再说一次。')
  const status = h.statusFile()
  assert.equal(status.lastErrorCode, 'reply-timeout')
  assert.ok(status.lastError.includes('超时'))
  assert.equal(status.state, 'active')
  assert.equal(status.processing, false)
  assert.equal(status.lastReply, null)
  const errorEvent = h.events().find(event => event.type === 'error')
  assert.equal(errorEvent.code, 'reply-timeout')
  assert.equal(errorEvent.reqId, h.controller.prompts[0].requestId)
})

test('readAloud failure falls back to textToSpeech and uses its sample rate', async (t) => {
  const readAloud = makeReadAloud({ planError: new Error('sign-in-required') })
  const tts = makeTts({ sampleRate: 16000, frame: Buffer.from([7, 0, 7, 0]) })
  const h = makeHarness(t, { readAloud, textToSpeech: tts })
  h.autoReply()
  const result = await h.query('你好')
  assert.equal(result.ok, true)
  assert.deepEqual(h.sentTypes(), ['mute', 'speak', 'listen'])
  const speak = h.bridge.sent[1]
  assert.equal(speak.sample_rate, 16000)
  assert.deepEqual(Buffer.from(speak.pcm, 'base64'), Buffer.from([7, 0, 7, 0]))
  assert.equal(tts.calls.snapshot, 1)
  const status = h.statusFile()
  assert.equal(status.lastSpeakEngine, 'textToSpeech')
  assert.equal(status.lastReply, '最终回复')
  assert.equal(status.lastError, null)
  assert.ok(h.logText().includes('回退到 textToSpeech'))
})

test('total TTS failure falls back to SAPI say with cleaned and truncated markdown', async (t) => {
  const longMarkdown = '# 标题\n\n这是**加粗**内容。\n\n' + '重复内容。'.repeat(300)
  const tts = makeTts({ phase: 'unavailable', reason: 'sign-in-required' })
  const h = makeHarness(t, { readAloud: undefined, textToSpeech: tts })
  h.autoReply({ replyMarkdown: longMarkdown })
  const result = await h.query('长回复')
  assert.equal(result.ok, true)
  assert.deepEqual(h.sentTypes(), ['mute', 'say', 'listen'])
  const say = h.bridge.sent[1]
  assert.equal(say.voice, 'zh-CN')
  assert.ok(say.text.length <= 1000)
  assert.ok(say.text.startsWith('标题'))
  assert.ok(say.text.includes('加粗'))
  assert.equal(say.text.includes('#'), false)
  assert.equal(say.text.includes('**'), false)
  const status = h.statusFile()
  assert.equal(status.lastSpeakEngine, 'sapi')
  assert.equal(status.lastReply, longMarkdown)
  assert.equal(status.lastError, null)
  const types = h.events().map(event => event.type)
  assert.ok(types.includes('speak/fallback-sapi'))
  assert.ok(h.events().some(event => event.type === 'speak' && event.engine === 'sapi'))
})

test('speakReplies=false records the reply in status/events but skips TTS and speak/say', async (t) => {
  let readAloudCalls = 0
  let ttsCalls = 0
  const readAloud = {
    async plan() { readAloudCalls += 1; throw new Error('should not be called') },
    async *synthesize() { readAloudCalls += 1 },
  }
  const textToSpeech = {
    snapshot() { ttsCalls += 1; throw new Error('should not be called') },
    resolve() { throw new Error('should not be called') },
    async *synthesize() { throw new Error('should not be called') },
  }
  const h = makeHarness(t, { config: { speakReplies: false }, readAloud, textToSpeech })
  h.autoReply({ replyText: '只记录不朗读' })
  const result = await h.query('静音模式')
  assert.equal(result.ok, true)
  assert.deepEqual(h.sentTypes(), ['mute', 'listen'])
  assert.equal(readAloudCalls, 0)
  assert.equal(ttsCalls, 0)
  const status = h.statusFile()
  assert.equal(status.lastReply, '只记录不朗读')
  assert.ok(Date.parse(status.lastReplyAt) > 0)
  assert.equal(status.lastSpokenAt, null)
  assert.equal(status.lastSpeakEngine, null)
  assert.equal(status.state, 'active')
  assert.equal(status.processing, false)
  const events = h.events()
  assert.ok(events.some(event => event.type === 'reply'))
  assert.ok(events.some(event => event.type === 'speak/skipped'))
  assert.equal(events.some(event => event.type === 'speak'), false)

  // Failure notice is also suppressed when speakReplies=false.
  h.autoReply({ endKind: 'error', endExtra: { error: { message: 'boom' } } })
  const failed = await h.query('失败但不播报')
  assert.equal(failed.ok, false)
  assert.deepEqual(h.sentTypes(), ['mute', 'listen', 'mute', 'listen'])
  assert.equal(h.statusFile().lastErrorCode, 'turn-error')
  assert.equal(h.statusFile().lastReply, null)
})

test('helper exit during speak_done rejects the pending waiter without replaying the prompt', async (t) => {
  const h = makeHarness(t, { readAloud: makeReadAloud() })
  h.bridge.autoDone = false
  h.autoReply()
  const task = h.query('播放中崩溃')
  await waitUntil(() => h.bridge.sent.some(message => message.type === 'speak'))
  assert.equal(h.bridge.pending.size, 1)
  h.bridge.simulateExit()
  h.assistant.handleHelperLifecycle({ type: 'exit', code: 1, signal: null, restartInMs: 1000, restartCount: 1, fatal: false, at: 1234 })
  const result = await task
  assert.equal(result.ok, false)
  assert.equal(h.bridge.pending.size, 0)
  assert.deepEqual(h.sentTypes(), ['mute', 'speak'])
  assert.deepEqual(h.bridge.failedSends.map(message => message.type), ['listen'])
  const status = h.statusFile()
  assert.equal(status.lastErrorCode, 'helper-exited')
  assert.equal(status.state, 'starting')
  assert.equal(status.processing, false)
  assert.equal(status.helper.nextRestartInMs, 1000)
  assert.ok(Date.parse(status.helper.nextRestartAt) > 0)
  assert.equal(status.helper.lastExit.code, 1)
  assert.equal(h.controller.prompts.length, 1)
  assert.ok(h.events().some(event => event.type === 'error' && event.code === 'helper-exited'))
  assert.equal(h.bridge.sent.some(message => message.type === 'say'), false)
})

test('speak_done timeout is terminal and does not stack another SAPI wait', async (t) => {
  const h = makeHarness(t, { config: { speakTimeoutMs: 80 }, readAloud: makeReadAloud() })
  h.bridge.autoDone = false
  h.autoReply()
  const started = Date.now()
  const result = await h.query('超时测试')
  assert.equal(result.ok, false)
  assert.ok(Date.now() - started < 1000)
  assert.deepEqual(h.sentTypes(), ['mute', 'speak', 'listen'])
  assert.equal(h.bridge.sent.some(message => message.type === 'say'), false)
  assert.equal(h.bridge.pending.size, 0)
  assert.equal(h.statusFile().lastErrorCode, 'speak-timeout')
  assert.equal(h.statusFile().state, 'active')
  assert.equal(h.statusFile().processing, false)
  assert.ok(h.events().some(event => event.type === 'error' && event.code === 'speak-timeout'))
})

test('helper unavailable at speak time records an error instead of rejecting unhandled', async (t) => {
  const readAloud = makeReadAloud()
  const h = makeHarness(t, { readAloud })
  h.autoReply()
  h.bridge.running = false
  h.bridge.ready = false
  const result = await h.query('helper 不在')
  assert.equal(result.ok, false)
  assert.equal(readAloud.calls.plan.length, 0)
  assert.deepEqual(h.bridge.failedSends.map(message => message.type), ['mute', 'listen'])
  const status = h.statusFile()
  assert.equal(status.lastErrorCode, 'helper-unavailable')
  assert.equal(status.lastReply, '最终回复')
  assert.equal(status.state, 'starting')
  assert.equal(status.processing, false)
  assert.equal(h.controller.prompts.length, 1)
  assert.ok(h.events().some(event => event.type === 'error' && event.code === 'helper-unavailable'))
})

test('dispose cancels the in-flight query, shuts the helper down, and stops responding', async (t) => {
  const h = makeHarness(t, { readAloud: makeReadAloud() })
  h.bridge.autoDone = false
  h.controller.onPrompt = (req) => {
    h.emitFor(req.sessionId, { type: 'user/message', seq: 1, data: { id: 'u1', source: { kind: 'user', rpcId: req.requestId }, content: req.content } })
  }
  const task = h.query('挂起的问题')
  await waitUntil(() => h.controller.prompts.length === 1)
  assert.equal(h.assistant.processing, true)
  assert.equal(h.assistant.waiters.size, 1)
  await h.assistant.dispose()
  assert.equal(h.bridge.shutdownCalls, 1)
  assert.equal(h.assistant.waiters.size, 0)
  const result = await task
  assert.equal(result.ok, false)
  assert.deepEqual(h.sentTypes(), ['mute'])
  const status = h.statusFile()
  assert.equal(status.state, 'stopped')
  assert.equal(status.processing, false)
  assert.equal(status.detail, '插件已停用')
  assert.equal(status.helper.state, 'stopped')
  assert.equal(h.events().at(-1).type, 'plugin/stop')
  await h.assistant.dispose()
  assert.equal(h.bridge.shutdownCalls, 1)
  h.assistant.handleHelperMessage({ type: 'query', text: '停用后的问题', mode: 'followup' })
  assert.equal(h.controller.prompts.length, 1)
  h.assistant.handleHelperLifecycle({ type: 'ready', pid: 1, inputDevice: '', outputDevice: '', wake: '', restartCount: 1 })
  assert.equal(h.statusFile().state, 'stopped')
})

test('helper lifecycle and status messages update status.json and events.jsonl', (t) => {
  const h = makeHarness(t)
  h.assistant.handleHelperLifecycle({ type: 'exit', code: 1, signal: null, restartInMs: 1000, restartCount: 1, fatal: false, at: 1000 })
  let status = h.statusFile()
  assert.equal(status.state, 'starting')
  assert.ok(status.detail.includes('1000ms 后自动重启'))
  assert.equal(status.helper.state, 'restarting')
  assert.equal(status.helper.ready, false)
  assert.equal(status.helper.nextRestartInMs, 1000)
  assert.ok(Date.parse(status.helper.nextRestartAt) > 0)
  assert.equal(status.helper.restarts, 1)
  assert.equal(status.helper.lastExit.code, 1)
  assert.equal(h.events().at(-1).type, 'helper/exit')

  h.assistant.handleHelperLifecycle({ type: 'starting', pid: 5555, restartCount: 1 })
  status = h.statusFile()
  assert.equal(status.helper.state, 'starting')
  assert.equal(status.helper.pid, 5555)
  assert.equal(status.state, 'starting')
  assert.equal(status.helper.nextRestartInMs, null)

  h.assistant.handleHelperLifecycle({ type: 'exit', code: null, signal: null, error: '模型加载失败', restartInMs: 60000, restartCount: 2, fatal: true, spawnFailed: false, at: 2000 })
  status = h.statusFile()
  assert.equal(status.state, 'fatal')
  assert.equal(status.helper.state, 'fatal')
  assert.ok(status.detail.includes('fatal'))
  assert.equal(status.helper.lastExit.fatal, true)
  assert.equal(status.helper.nextRestartInMs, 60000)
  assert.equal(h.events().at(-1).type, 'helper/exit')
  assert.equal(h.events().at(-1).fatal, true)

  h.assistant.handleHelperMessage({ type: 'error', message: '模型文件缺失', fatal: true })
  status = h.statusFile()
  assert.equal(status.state, 'fatal')
  assert.equal(status.helper.state, 'fatal')
  assert.equal(status.lastErrorCode, 'helper-fatal')
  assert.equal(status.lastError, '模型文件缺失')
  assert.equal(status.helper.lastFatal.message, '模型文件缺失')
  assert.equal(h.events().at(-1).type, 'helper/fatal')

  h.assistant.handleHelperLifecycle({ type: 'starting', pid: 6666, restartCount: 2 })
  assert.equal(h.statusFile().state, 'starting')
  h.assistant.handleHelperLifecycle({ type: 'ready', pid: 6666, inputDevice: '', outputDevice: '', wake: '大肥鱼', restartCount: 2 })
  status = h.statusFile()
  assert.equal(status.state, 'listening')
  assert.equal(status.helper.state, 'ready')
  assert.equal(status.helper.ready, true)
  assert.equal(status.helper.wake, '大肥鱼')
  assert.equal(h.events().at(-1).type, 'helper/ready')

  h.assistant.handleHelperMessage({ type: 'status', state: 'listening', detail: '等待唤醒词' })
  assert.deepEqual(h.statusFile().helper.lastStatus.state, 'listening')
  assert.equal(h.statusFile().helper.lastStatus.detail, '等待唤醒词')
  h.assistant.handleHelperMessage({ type: 'status', state: 'session', detail: 'waiting_for_over' })
  assert.equal(h.statusFile().state, 'active')
  assert.match(h.statusFile().detail, /等待你说 over/)
  h.assistant.handleHelperMessage({ type: 'sleep', reason: 'dismissed' })
  assert.equal(h.statusFile().state, 'listening')
  assert.match(h.statusFile().detail, /已退下/)
  assert.equal(h.events().at(-1).type, 'sleep')
  h.assistant.handleHelperMessage({ type: 'status', state: 'session', detail: 'waiting_for_over' })
  h.assistant.handleHelperMessage({ type: 'wake', mode: 'one_shot' })
  assert.equal(h.statusFile().detail, '已唤醒并识别到结束词 over，正在处理')
  assert.equal(h.events().at(-1).type, 'wake')
  h.assistant.handleHelperMessage({ type: 'query', text: '   ', mode: 'followup' })
  assert.equal(h.events().at(-1).type, 'query/empty')
  assert.equal(h.bridge.sent.at(-1).type, 'listen')
  assert.equal(h.bridge.sent.at(-1).mode, 'session')
  h.assistant.handleHelperMessage({ type: 'unknown-type' })
  assert.equal(h.controller.prompts.length, 0)

  h.assistant.handleHelperMessage({ type: 'status', state: 'session', detail: 'waiting_for_over' })
  h.assistant.handleHelperMessage({ type: 'sleep', reason: 'idle_timeout' })
  assert.equal(h.statusFile().state, 'listening')
  assert.match(h.statusFile().detail, /超时已退下/)
  assert.equal(h.events().at(-1).reason, 'idle_timeout')
})

test('session creation failure is recorded and announced via SAPI notice', async (t) => {
  const h = makeHarness(t, { readAloud: makeReadAloud() })
  h.controller.create = async () => { throw new Error('create failed') }
  h.autoReply()
  const result = await h.query('创建失败的问题')
  assert.equal(result.ok, false)
  assert.deepEqual(h.sentTypes(), ['mute', 'say', 'listen'])
  assert.equal(h.bridge.sent[1].text, '创建或打开语音会话失败了。')
  assert.equal(h.controller.prompts.length, 0)
  const status = h.statusFile()
  assert.equal(status.lastErrorCode, 'session-create-failed')
  assert.ok(status.lastError.includes('create failed'))
  assert.equal(status.lastReply, null)
  assert.equal(status.state, 'active')
  assert.equal(status.processing, false)
  assert.ok(h.events().some(event => event.type === 'error' && event.code === 'session-create-failed'))
})

test('concise replies: full Markdown stays in the session while only a short summary is spoken', async (t) => {
  const tts = makeTts({ sampleRate: 22050 })
  let sectionDefinition = null
  let disposed = false
  const systemPrompt = {
    getSectionOrder(name) {
      assert.equal(name, 'DEPLOYMENT_PERSONA_SUFFIX')
      return 10200
    },
    section(definition) {
      sectionDefinition = definition
      return () => { disposed = true }
    },
  }
  const h = makeHarness(t, {
    config: { conciseReplies: true, voiceSummaryMaxChars: 80 },
    textToSpeech: tts,
    readAloud: makeReadAloud(),
    systemPrompt,
  })
  assert.ok(sectionDefinition, 'voice prompt section should be registered at start')
  assert.equal(sectionDefinition.name, 'dafeiyu:voice-reply-style')
  assert.equal(sectionDefinition.interpolate, false)
  assert.equal(sectionDefinition.text({ session: { id: 'some-other-session' } }), '')
  assert.equal(sectionDefinition.text({}), '')

  const detailed = '杭州西湖风景优美，适合慢游。建议清晨从断桥走到苏堤。\n\n## 详细路线\n\n- 断桥\n- 白堤\n- 苏堤\n\n```js\nconsole.log(1)\n```'
  h.autoReply({ replyText: detailed })
  const result = await h.query('介绍一下西湖')
  assert.equal(result.ok, true)

  // The complete original Markdown is stored unchanged for display.
  assert.equal(h.statusFile().lastReply, detailed)
  assert.equal(h.statusFile().lastSpokenText, '杭州西湖风景优美，适合慢游。建议清晨从断桥走到苏堤。')
  assert.equal(h.statusFile().lastSpeakEngine, 'textToSpeech')
  assert.equal(tts.calls.resolve.length, 1)
  assert.equal(tts.calls.resolve[0].text, '杭州西湖风景优美，适合慢游。建议清晨从断桥走到苏堤。')
  assert.ok(tts.calls.resolve[0].text.length <= 80)
  assert.equal(h.readAloud.calls.plan.length, 0, 'concise mode must not read the full message with readAloud')
  assert.deepEqual(h.sentTypes(), ['mute', 'speak', 'listen'])
  const speakEvent = h.events().find(event => event.type === 'speak')
  assert.equal(speakEvent.concise, true)
  assert.equal(speakEvent.spokenChars, h.statusFile().lastSpokenText.length)

  // Once the voice session is resolved, only that session receives the prompt guidance.
  assert.equal(sectionDefinition.text({ session: { id: 'other-session' } }), '')
  assert.match(sectionDefinition.text({ session: { id: 'session-voice-1' } }), /语音回答格式/)

  await h.assistant.dispose()
  assert.equal(disposed, true, 'disposing the plugin must remove its prompt section')
})

test('the reply speech phase is explicit: state=speaking while audio is produced, active afterwards', async (t) => {
  const h = makeHarness(t, { readAloud: makeReadAloud() })
  let release
  let entered = false
  const gate = new Promise(resolve => { release = resolve })
  h.assistant.speech = {
    async synthesizeReply() {
      entered = true
      await gate
      return { engine: 'textToSpeech', pcm: Buffer.from([1, 0]), sampleRate: 16000 }
    },
  }
  h.autoReply({ replyText: '这是一段回复。' })
  const task = h.query('请测试回复状态')
  await waitUntil(() => entered)
  const during = h.statusFile()
  assert.equal(during.state, 'speaking')
  assert.equal(during.processing, true)
  assert.equal(during.lastReply, '这是一段回复。')
  release()
  const result = await task
  assert.equal(result.ok, true)
  const after = h.statusFile()
  assert.equal(after.state, 'active')
  assert.equal(after.processing, false)
  assert.equal(after.lastSpeakEngine, 'textToSpeech')
})

test('“退下吧” during DSH processing cancels the wait, speaks nothing, and returns to listening', async (t) => {
  const h = makeHarness(t, { readAloud: makeReadAloud() })
  const task = h.query('请帮我仔细写一篇长文章')
  await waitUntil(() => h.controller.prompts.length === 1 && h.assistant.current?.waiter)
  assert.equal(h.statusFile().state, 'processing')
  assert.equal(h.statusFile().processing, true)

  h.assistant.handleHelperMessage({ type: 'sleep', reason: 'dismissed' })
  const result = await task
  assert.equal(result.ok, false)
  assert.equal(result.dismissed, true)
  const status = h.statusFile()
  assert.equal(status.state, 'listening')
  assert.equal(status.processing, false)
  assert.equal(status.lastError, null)
  assert.equal(status.lastErrorCode, null)
  assert.equal(h.sentTypes().filter(type => type === 'listen').length, 0, 'must not re-enter the dialogue session')
  assert.equal(h.sentTypes().filter(type => type === 'speak' || type === 'say').length, 0)
  assert.ok(h.events().some(event => event.type === 'query/dismissed'))
  assert.ok(h.events().some(event => event.type === 'sleep' && event.reason === 'dismissed'))
  assert.equal(h.events().filter(event => event.type === 'error').length, 0)
})

test('“退下吧” during TTS synthesis aborts before any audio or SAPI fallback is sent', async (t) => {
  const h = makeHarness(t, { readAloud: makeReadAloud() })
  h.assistant.speech = {
    synthesizeReply({ signal }) {
      return new Promise((resolve, reject) => {
        signal.addEventListener('abort', () => reject(signal.reason ?? new Error('aborted')), { once: true })
      })
    },
  }
  h.autoReply({ replyText: '这是一段准备朗读的回复。' })
  const task = h.query('测试打断合成')
  await waitUntil(() => h.statusFile().state === 'speaking')
  h.assistant.handleHelperMessage({ type: 'sleep', reason: 'dismissed' })
  const result = await task
  assert.equal(result.ok, false)
  assert.equal(result.dismissed, true)
  assert.equal(h.statusFile().state, 'listening')
  assert.equal(h.statusFile().processing, false)
  assert.equal(h.sentTypes().filter(type => type === 'speak' || type === 'say').length, 0)
  assert.equal(h.events().filter(event => event.type === 'error').length, 0)
})

test('“退下吧” while the reply is playing rejects speak_done wait and returns to listening', async (t) => {
  const h = makeHarness(t, { readAloud: makeReadAloud() })
  h.bridge.autoDone = false
  h.autoReply({ replyText: '我正在说一段话。' })
  const task = h.query('测试打断播报')
  await waitUntil(() => h.statusFile().state === 'speaking' && h.bridge.pending.size === 1)
  const speakMessage = h.bridge.sent.find(message => message.type === 'speak')
  assert.ok(speakMessage)
  assert.equal(speakMessage.spoken_text, '我正在说一段话。')

  h.assistant.handleHelperMessage({ type: 'sleep', reason: 'dismissed' })
  const result = await task
  assert.equal(result.ok, false)
  assert.equal(result.dismissed, true)
  assert.equal(h.bridge.pending.size, 0)
  assert.equal(h.statusFile().state, 'listening')
  assert.equal(h.statusFile().processing, false)
  assert.equal(h.sentTypes().filter(type => type === 'listen').length, 0)
  assert.equal(h.events().filter(event => event.type === 'error').length, 0)
})

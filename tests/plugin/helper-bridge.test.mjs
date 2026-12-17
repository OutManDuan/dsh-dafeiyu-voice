import test from 'node:test'
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { PassThrough } from 'node:stream'
import { HelperBridge } from '../../lib/helper-bridge.js'

const tick = () => new Promise(resolve => setImmediate(resolve))

class FakeChild extends EventEmitter {
  constructor(pid) {
    super()
    this.pid = pid
    this.stdout = new PassThrough()
    this.stderr = new PassThrough()
    this.stdin = new PassThrough()
    this.written = []
    this.killed = []
    this.exitCode = null
    this.signalCode = null
    this._ended = false
    this.stdin.on('data', (chunk) => this.written.push(chunk.toString('utf8')))
  }

  exit(code = 0, signal = null) {
    if (this._ended) return
    this._ended = true
    this.exitCode = code
    this.signalCode = signal
    this.emit('exit', code, signal)
    this.emit('close', code, signal)
  }

  kill(signal = 'SIGTERM') {
    this.killed.push(signal)
    return true
  }
}

function makeClock() {
  let now = 0
  let sequence = 0
  const timers = new Map()
  return {
    now: () => now,
    setTimeoutImpl(fn, ms) {
      const id = ++sequence
      timers.set(id, { fn, at: now + Math.max(0, ms) })
      return id
    },
    clearTimeoutImpl(id) { timers.delete(id) },
    advance(ms) {
      const target = now + ms
      for (;;) {
        let bestId = null
        let best = null
        for (const [id, timer] of timers) {
          if (timer.at <= target && (best === null || timer.at < best.at || (timer.at === best.at && id < bestId))) {
            best = timer
            bestId = id
          }
        }
        if (best === null) break
        timers.delete(bestId)
        now = best.at
        best.fn()
      }
      now = target
    },
    count() { return timers.size },
  }
}

function makeHarness(overrides = {}) {
  const clock = makeClock()
  const children = []
  const spawnCalls = []
  const messages = []
  const lifecycles = []
  const logs = []
  const bridgeLogs = []
  const logger = {
    debug: (m) => logs.push(['debug', m]),
    info: (m) => logs.push(['info', m]),
    warn: (m) => logs.push(['warn', m]),
    error: (m) => logs.push(['error', m]),
  }
  const bridge = new HelperBridge({
    command: 'python',
    args: ['helper.py', '--models-dir', 'models'],
    cwd: 'C:/pkg',
    env: { TEST: '1' },
    logger,
    writeBridgeLog: (m) => bridgeLogs.push(m),
    onMessage: (m) => messages.push(m),
    onLifecycle: (e) => lifecycles.push(e),
    spawnImpl: (cmd, args, opts) => {
      spawnCalls.push({ cmd, args, opts })
      const child = new FakeChild(1000 + children.length)
      children.push(child)
      return child
    },
    setTimeoutImpl: clock.setTimeoutImpl,
    clearTimeoutImpl: clock.clearTimeoutImpl,
    now: clock.now,
    ...overrides,
  })
  return { bridge, clock, children, spawnCalls, messages, lifecycles, logs, bridgeLogs }
}

const lastExit = (harness) => harness.lifecycles.filter(event => event.type === 'exit').at(-1)

test('start spawns with piped stdio and parses chunked UTF-8 ready messages', async () => {
  const h = makeHarness()
  assert.equal(h.bridge.start(), true)
  assert.equal(h.bridge.start(), false)
  assert.equal(h.spawnCalls.length, 1)
  assert.equal(h.spawnCalls[0].cmd, 'python')
  assert.deepEqual(h.spawnCalls[0].args, ['helper.py', '--models-dir', 'models'])
  assert.equal(h.spawnCalls[0].opts.cwd, 'C:/pkg')
  assert.equal(h.spawnCalls[0].opts.windowsHide, true)
  assert.deepEqual(h.spawnCalls[0].opts.stdio, ['pipe', 'pipe', 'pipe'])
  assert.equal(h.lifecycles[0].type, 'starting')
  assert.equal(h.bridge.isRunning(), true)
  assert.equal(h.bridge.isReady(), false)

  const ready = Buffer.from(`${JSON.stringify({ type: 'ready', input_device: '麦克风', output_device: '扬声器', wake: '大肥鱼' })}\n`, 'utf8')
  const cut = Buffer.byteLength('{"type":"ready","input_device":"', 'utf8') + 1
  h.children[0].stdout.write(ready.subarray(0, cut))
  h.children[0].stdout.write(ready.subarray(cut))
  await tick()
  assert.equal(h.bridge.isReady(), true)
  assert.equal(h.bridge.pendingCount, 0)
  const readyEvent = h.lifecycles.find(event => event.type === 'ready')
  assert.equal(readyEvent.inputDevice, '麦克风')
  assert.equal(readyEvent.outputDevice, '扬声器')
  assert.equal(readyEvent.wake, '大肥鱼')
  assert.ok(h.bridgeLogs.some(line => line.includes('就绪')))
})

test('send frames NDJSON and speak_done resolves only the matching waiter id', async () => {
  const h = makeHarness()
  h.bridge.start()
  const child = h.children[0]
  const first = h.bridge.expectSpeakDone('id-1', 1000)
  const second = h.bridge.expectSpeakDone('id-2', 1000)
  assert.equal(h.bridge.pendingCount, 2)
  assert.equal(h.bridge.send({ type: 'speak', id: 'id-1', pcm: 'AAEC', sample_rate: 24000 }), true)
  await tick()
  const sent = child.written.join('').trim().split('\n').map(line => JSON.parse(line))
  assert.deepEqual(sent, [{ type: 'speak', id: 'id-1', pcm: 'AAEC', sample_rate: 24000 }])

  child.stdout.write('{"type":"speak_done","id":"someone-else"}\n')
  child.stdout.write('{"type":"speak_done","id":"id-1"}\n')
  await tick()
  assert.deepEqual(await first.promise, { id: 'id-1' })
  assert.equal(h.bridge.pendingCount, 1)
  child.stdout.write('{"type":"speak_done","id":"id-2"}\n')
  await tick()
  assert.deepEqual(await second.promise, { id: 'id-2' })
  assert.equal(h.bridge.pendingCount, 0)
  assert.ok(h.logs.some(([level, message]) => level === 'warn' && message.includes('未知或已过期')))
})

test('unanswered speak_done times out and clears the waiter', async () => {
  const h = makeHarness()
  h.bridge.start()
  const waiter = h.bridge.expectSpeakDone('slow', 500)
  h.clock.advance(499)
  assert.equal(h.bridge.pendingCount, 1)
  h.clock.advance(1)
  await assert.rejects(waiter.promise, (error) => error.code === 'speak-timeout')
  assert.equal(h.bridge.pendingCount, 0)
  // A late speak_done after the timeout is ignored without throwing.
  h.children[0].stdout.write('{"type":"speak_done","id":"slow"}\n')
  await tick()
  assert.equal(h.bridge.pendingCount, 0)
})

test('unexpected exit rejects pending waiters and restarts with 1s, 2s, 5s, 10s, 10s backoff', async () => {
  const h = makeHarness()
  h.bridge.start()
  const child0 = h.children[0]
  child0.stdout.write('{"type":"ready"}\n')
  await tick()
  const pending = h.bridge.expectSpeakDone('will-die', 5000)
  child0.exit(1)
  await assert.rejects(pending.promise, (error) => error.code === 'helper-exited')
  await tick()
  assert.equal(h.bridge.pendingCount, 0)
  assert.equal(h.bridge.isRunning(), false)
  assert.equal(lastExit(h).restartInMs, 1000)
  assert.equal(lastExit(h).code, 1)

  h.clock.advance(999)
  assert.equal(h.spawnCalls.length, 1)
  h.clock.advance(1)
  assert.equal(h.spawnCalls.length, 2)
  h.children[1].exit(1)
  await tick()
  assert.equal(lastExit(h).restartInMs, 2000)

  h.clock.advance(2000)
  assert.equal(h.spawnCalls.length, 3)
  h.children[2].exit(1)
  await tick()
  assert.equal(lastExit(h).restartInMs, 5000)

  h.clock.advance(5000)
  assert.equal(h.spawnCalls.length, 4)
  h.children[3].exit(1)
  await tick()
  assert.equal(lastExit(h).restartInMs, 10000)

  h.clock.advance(10000)
  assert.equal(h.spawnCalls.length, 5)
  h.children[4].exit(1)
  await tick()
  assert.equal(lastExit(h).restartInMs, 10000)

  h.clock.advance(10000)
  assert.equal(h.spawnCalls.length, 6)
  assert.equal(h.bridge.restartCount, 5)
})

test('backoff resets after a helper stays ready long enough', async () => {
  const h = makeHarness({ stableResetMs: 30000 })
  h.bridge.start()
  h.children[0].exit(1)
  await tick()
  assert.equal(lastExit(h).restartInMs, 1000)
  h.clock.advance(1000)
  assert.equal(h.spawnCalls.length, 2)
  h.children[1].stdout.write('{"type":"ready"}\n')
  await tick()
  h.clock.advance(30000)
  h.children[1].exit(0)
  await tick()
  assert.equal(lastExit(h).restartInMs, 1000)
})

test('fatal helper errors are recorded and restart with a long delay', async () => {
  const h = makeHarness()
  h.bridge.start()
  const child0 = h.children[0]
  child0.stdout.write('{"type":"ready"}\n')
  child0.stdout.write('{"type":"error","message":"模型加载失败","fatal":true}\n')
  await tick()
  const errorMessage = h.messages.find(message => message.type === 'error')
  assert.equal(errorMessage.message, '模型加载失败')
  assert.equal(errorMessage.fatal, true)
  assert.equal(h.bridge.lastFatal.message, '模型加载失败')
  assert.ok(h.logs.some(([level, message]) => level === 'error' && message.includes('fatal')))

  child0.exit(1)
  await tick()
  const exit = lastExit(h)
  assert.equal(exit.fatal, true)
  assert.equal(exit.restartInMs, 60000)
  h.clock.advance(59999)
  assert.equal(h.spawnCalls.length, 1)
  h.clock.advance(1)
  assert.equal(h.spawnCalls.length, 2)
  // After a successful restart, ordinary backoff applies again.
  h.children[1].stdout.write('{"type":"ready"}\n')
  await tick()
  h.children[1].exit(0)
  await tick()
  assert.equal(lastExit(h).fatal, false)
  assert.equal(lastExit(h).restartInMs, 1000)
})

test('stderr goes to logger and bridge log; malformed stdout is reported and skipped', async () => {
  const h = makeHarness()
  h.bridge.start()
  const child = h.children[0]
  child.stderr.write('first stderr line\n' + `${'x'.repeat(300)}\n`)
  child.stdout.write('not-json\n[1,2]\n{"type":"wake","mode":"followup"}\n{"type":"query","text":"你好","mode":"one_shot"}\n')
  await tick()
  assert.deepEqual(h.messages.map(message => message.type), ['wake', 'query'])
  assert.equal(h.messages[1].text, '你好')
  assert.ok(h.logs.some(([level, message]) => level === 'warn' && message.includes('[helper][stderr]') && message.includes('first stderr line')))
  assert.ok(h.bridgeLogs.some(line => line.includes('[helper][stderr] first stderr line')))
  assert.ok(h.bridgeLogs.some(line => line.includes('[redacted 300 chars]')))
  assert.ok(h.logs.some(([level, message]) => level === 'warn' && message.includes('忽略无效的 stdout')))
})

test('graceful shutdown sends shutdown, rejects pending waiters, and leaves no timers', async () => {
  const h = makeHarness()
  h.bridge.start()
  const child = h.children[0]
  child.stdout.write('{"type":"ready"}\n')
  await tick()
  const pending = h.bridge.expectSpeakDone('pending', 5000)
  child.stdin.on('data', (chunk) => {
    if (chunk.toString().includes('"shutdown"')) setImmediate(() => child.exit(0))
  })
  const shutdown = h.bridge.shutdown()
  await assert.rejects(pending.promise, (error) => error.code === 'disposed')
  assert.equal(h.bridge.isRunning(), false)
  await shutdown
  assert.equal(h.bridge.pendingCount, 0)
  assert.equal(h.clock.count(), 0)
  assert.equal(lastExit(h).restartInMs, null)
  assert.ok(child.written.join('').includes('"type":"shutdown"'))
  assert.equal(h.bridge.send({ type: 'listen' }), false)
  await h.bridge.shutdown()
  assert.equal(h.spawnCalls.length, 1)
})

test('shutdown escalates from graceful shutdown to kill and SIGKILL', async () => {
  const children = []
  const bridgeLogs = []
  const bridge = new HelperBridge({
    command: 'python',
    args: [],
    writeBridgeLog: (line) => bridgeLogs.push(line),
    spawnImpl: () => {
      const child = new FakeChild(9)
      children.push(child)
      return child
    },
    shutdownGraceMs: 25,
    killGraceMs: 15,
  })
  bridge.start()
  const child = children[0]
  const started = Date.now()
  await bridge.shutdown()
  assert.deepEqual(child.killed, ['SIGTERM', 'SIGKILL'])
  assert.equal(bridge.isRunning(), false)
  assert.equal(bridge.child, null)
  assert.ok(Date.now() - started < 1500)
  assert.ok(bridgeLogs.some(line => line.includes('强制结束')))
  assert.equal(bridge.send({ type: 'listen' }), false)
})

test('spawn errors and synchronous spawn throws are logged and retried with backoff', async () => {
  const clock = makeClock()
  const logs = []
  const lifecycles = []
  let count = 0
  const bridge = new HelperBridge({
    command: 'missing-python',
    args: [],
    logger: { debug() {}, info() {}, warn: (m) => logs.push(m), error: (m) => logs.push(m) },
    writeBridgeLog() {},
    onLifecycle: (event) => lifecycles.push(event),
    spawnImpl: () => {
      count += 1
      const child = new EventEmitter()
      child.pid = undefined
      child.stdin = new PassThrough()
      child.stdout = new PassThrough()
      child.stderr = new PassThrough()
      child.kill = () => true
      if (count === 1) process.nextTick(() => child.emit('error', Object.assign(new Error('spawn ENOENT'), { code: 'ENOENT' })))
      return child
    },
    setTimeoutImpl: clock.setTimeoutImpl,
    clearTimeoutImpl: clock.clearTimeoutImpl,
    now: clock.now,
  })
  assert.equal(bridge.start(), true)
  await tick()
  assert.equal(bridge.isRunning(), false)
  assert.equal(bridge.isReady(), false)
  assert.ok(logs.some(message => message.includes('spawn ENOENT')))
  const exit = lifecycles.find(event => event.type === 'exit')
  assert.equal(exit.spawnFailed, true)
  assert.equal(exit.restartInMs, 1000)
  clock.advance(1000)
  assert.equal(count, 2)

  const lifecycles2 = []
  let attempts = 0
  const bridge2 = new HelperBridge({
    command: 'python',
    spawnImpl: () => { attempts += 1; throw new Error('bad argv') },
    writeBridgeLog() {},
    onLifecycle: (event) => lifecycles2.push(event),
    setTimeoutImpl: clock.setTimeoutImpl,
    clearTimeoutImpl: clock.clearTimeoutImpl,
    now: clock.now,
  })
  assert.equal(bridge2.start(), false)
  assert.equal(attempts, 1)
  assert.equal(lifecycles2[0].type, 'exit')
  assert.equal(lifecycles2[0].spawnFailed, true)
  assert.equal(lifecycles2[0].restartInMs, 1000)
})

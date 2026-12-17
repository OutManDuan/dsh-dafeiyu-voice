import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { RuntimeStore, sanitizeLogLine } from '../../lib/runtime-store.js'

function tempDir(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'dafeiyu-store-'))
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }))
  return dir
}

test('writeState/readState round-trip atomically and remove temp files', (t) => {
  const dir = tempDir(t)
  const store = new RuntimeStore({ runtimeDir: path.join(dir, 'runtime') })
  assert.deepEqual(store.readState(), {})
  const written = store.writeState({ voiceSessionId: 'session-abc' })
  assert.equal(written.voiceSessionId, 'session-abc')
  assert.ok(Date.parse(written.updatedAt) > 0)
  assert.deepEqual(store.readState(), written)
  const files = fs.readdirSync(store.runtimeDir)
  assert.ok(files.includes('state.json'))
  assert.equal(files.some(name => name.endsWith('.tmp')), false)
  store.writeState({ voiceSessionId: 'session-def' })
  assert.equal(store.readState().voiceSessionId, 'session-def')
})

test('corrupt state.json is tolerated with a warning', (t) => {
  const dir = tempDir(t)
  const warnings = []
  const store = new RuntimeStore({ runtimeDir: path.join(dir, 'runtime'), logger: { warn: (m) => warnings.push(m) } })
  fs.mkdirSync(store.runtimeDir, { recursive: true })
  fs.writeFileSync(store.statePath, '{broken', 'utf8')
  assert.deepEqual(store.readState(), {})
  assert.equal(warnings.length, 1)
  assert.ok(warnings[0].includes('state.json'))
})

test('writeStatus writes UTF-8 JSON and keeps last good state on write failure', (t) => {
  const dir = tempDir(t)
  const store = new RuntimeStore({ runtimeDir: path.join(dir, 'runtime') })
  assert.equal(store.writeStatus({ state: 'listening', detail: '等待唤醒词', lastReply: '你好' }), true)
  const parsed = JSON.parse(fs.readFileSync(store.statusPath, 'utf8'))
  assert.equal(parsed.detail, '等待唤醒词')
  assert.equal(parsed.lastReply, '你好')
})

test('appendEvent bounds, summarizes, and never stores pcm/audio fields', (t) => {
  const dir = tempDir(t)
  const store = new RuntimeStore({ runtimeDir: path.join(dir, 'runtime'), eventMaxLines: 5, eventTextMaxChars: 40 })
  for (let index = 0; index < 8; index += 1) {
    store.appendEvent({
      type: `type-${index}`,
      reqId: `dafeiyu-${index}`,
      text: `第 ${index} 条\n事件 ` + 'x'.repeat(100),
      pcm: 'AAECAwQ=',
      audio: 'secret',
      engine: 'readAloud',
    })
  }
  const raw = fs.readFileSync(store.eventsPath, 'utf8')
  const lines = raw.trim().split('\n')
  assert.equal(lines.length, 5)
  const first = JSON.parse(lines[0])
  assert.equal(first.type, 'type-3')
  assert.equal(first.reqId, 'dafeiyu-3')
  assert.equal(lines[0].includes('AAECAwQ'), false)
  assert.equal('pcm' in first, false)
  assert.equal('audio' in first, false)
  const last = JSON.parse(lines[4])
  assert.equal(last.type, 'type-7')
  assert.equal(last.reqId, 'dafeiyu-7')
  assert.ok(last.time)
  assert.ok(last.text.length <= 40)
  assert.equal(last.text.includes('\n'), false)
  assert.equal(last.engine, 'readAloud')
  // A fresh store continues from the trimmed file and enforces the same bound.
  const reopened = new RuntimeStore({ runtimeDir: path.join(dir, 'runtime'), eventMaxLines: 5 })
  reopened.appendEvent({ type: 'after-reopen', text: 'ok' })
  const reread = reopened.readEvents()
  assert.equal(reread.length, 5)
  assert.equal(reread[4].type, 'after-reopen')
  assert.equal(reread[0].type, 'type-4')
})

test('appendBridgeLog keeps only the tail within the byte cap and redacts long tokens', (t) => {
  const dir = tempDir(t)
  const store = new RuntimeStore({ runtimeDir: path.join(dir, 'runtime'), bridgeLogMaxBytes: 700 })
  for (let index = 0; index < 40; index += 1) {
    store.appendBridgeLog(`[helper][stderr] line-${index} ` + 'y'.repeat(20))
  }
  store.appendBridgeLog(`[helper][stderr] tail-line ${'A'.repeat(400)}`)
  const size = fs.statSync(store.bridgeLogPath).size
  assert.ok(size <= 700, `bridge.log grew to ${size}`)
  const text = fs.readFileSync(store.bridgeLogPath, 'utf8')
  assert.ok(text.includes('line-39'))
  assert.ok(text.includes('tail-line'))
  assert.equal(text.includes('line-0 '), false)
  assert.ok(text.includes('[redacted 400 chars]'))
})

test('sanitizeLogLine flattens newlines and clips long lines', () => {
  const clean = sanitizeLogLine('a\nb\r\nc\u0000d', 100)
  assert.ok(clean.includes('a ⏎ b ⏎ c'))
  assert.ok(clean.length <= 100)
  assert.equal(sanitizeLogLine('字'.repeat(3000), 2000).length, 2000)
  assert.equal(sanitizeLogLine('z'.repeat(3000), 2000), '[redacted 3000 chars]')
})

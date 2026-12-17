#!/usr/bin/env node
// Mock voice helper used only by tests. It speaks the documented NDJSON protocol
// on stdout and accepts mute/listen/speak/say/shutdown on stdin.
import readline from 'node:readline'

const out = (message) => process.stdout.write(`${JSON.stringify(message)}\n`)
const status = (state, detail) => out({ type: 'status', state, detail })

status('loading', 'mock helper loading')
process.stderr.write('mock helper stderr line\n')
out({ type: 'ready', input_device: 'Mock Mic', output_device: 'Mock Speaker', wake: '大肥鱼' })

const delay = (ms) => new Promise(resolve => setTimeout(resolve, ms))

const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })
let shuttingDown = false
input.on('line', async (line) => {
  let message
  try {
    message = JSON.parse(line)
  } catch {
    process.stderr.write('mock helper received invalid JSON\n')
    return
  }
  if (!message || typeof message !== 'object') return
  if (message.type === 'mute') {
    status('muted', 'got mute')
    return
  }
  if (message.type === 'listen') {
    status(message.mode === 'session' ? 'session' : 'listening', 'got listen')
    return
  }
  if (message.type === 'speak') {
    const bytes = Buffer.from(String(message.pcm ?? ''), 'base64').length
    status('speaking', `got speak rate=${message.sample_rate} bytes=${bytes} id=${message.id}`)
    await delay(5)
    out({ type: 'speak_done', id: message.id })
    return
  }
  if (message.type === 'say') {
    status('speaking', `got say voice=${message.voice} chars=${String(message.text ?? '').length} id=${message.id}`)
    await delay(5)
    out({ type: 'speak_done', id: message.id })
    return
  }
  if (message.type === 'shutdown') {
    shuttingDown = true
    status('shutting_down', 'got shutdown')
    await delay(5)
    process.exit(0)
  }
})

setTimeout(() => {
  if (shuttingDown) return
  out({ type: 'wake', mode: 'session' })
  status('session', 'waiting_for_over')
}, 25)

setTimeout(() => {
  if (shuttingDown) return
  out({
    type: 'query',
    text: '请用一句话介绍大肥鱼语音助手',
    raw: '请用一句话介绍大肥鱼语音助手',
    mode: 'followup',
  })
}, 60)

import test from 'node:test'
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import path from 'node:path'
import { PassThrough } from 'node:stream'
import { normalizeConfig } from '../../lib/config.js'
import { DesktopPet, buildPetArgs, mapStatusToPetVisual } from '../../lib/desktop-pet.js'

const PACKAGE_DIR = path.resolve('tests', '..')

function makeLogger() {
  const logs = []
  const push = (level) => (message) => logs.push([level, String(message)])
  return {
    logs,
    info: push('info'),
    warn: push('warn'),
    debug: push('debug'),
    error: push('error'),
    text: () => logs.map(([level, message]) => `${level}:${message}`).join('\n'),
  }
}

class FakeChild extends EventEmitter {
  constructor(pid) {
    super()
    this.pid = pid
    this.stdout = new PassThrough()
    this.stderr = new PassThrough()
    this.killed = false
    this.kill = () => {
      this.killed = true
      setImmediate(() => this.emit('exit', null, 'SIGTERM'))
    }
  }
}

function makeSpawner() {
  const calls = []
  const children = []
  const spawnImpl = (command, args, options) => {
    const child = new FakeChild(5000 + children.length)
    children.push(child)
    calls.push({ command, args, options })
    return child
  }
  return { calls, children, spawnImpl }
}

async function waitUntil(predicate, timeoutMs = 1000) {
  const started = Date.now()
  while (!predicate()) {
    if (Date.now() - started > timeoutMs) throw new Error('waitUntil timed out')
    await new Promise(resolve => setTimeout(resolve, 5))
  }
}

test('mapStatusToPetVisual maps every voice-assistant phase to the mascot visual state', () => {
  assert.equal(mapStatusToPetVisual(undefined), 'starting')
  assert.equal(mapStatusToPetVisual({ state: 'listening' }), 'idle')
  assert.equal(mapStatusToPetVisual({ state: 'active' }), 'waiting')
  assert.equal(mapStatusToPetVisual({ state: 'processing' }), 'working')
  assert.equal(mapStatusToPetVisual({ state: 'speaking' }), 'replying')
  assert.equal(mapStatusToPetVisual({ state: 'starting' }), 'starting')
  assert.equal(mapStatusToPetVisual({ state: 'fatal' }), 'error')
  assert.equal(mapStatusToPetVisual({ state: 'stopped' }), 'paused')
  assert.equal(mapStatusToPetVisual({ state: 'weird', processing: true }), 'working')
  assert.equal(mapStatusToPetVisual({ state: 'weird' }), 'idle')
})

test('buildPetArgs passes status/runtime paths, parent pid, scale, and optional explicit coordinates', () => {
  const dir = path.resolve('tests', '..')
  const config = normalizeConfig({
    petScale: 1.25,
    petX: 80,
    petY: 120,
  }, { packageDir: dir })
  const args = buildPetArgs(config, {
    scriptPath: path.join(dir, 'pet', 'desktop_pet.ps1'),
    statusPath: path.join(dir, 'runtime', 'status.json'),
    positionFile: path.join(dir, 'runtime', 'pet-position.json'),
    logFile: path.join(dir, 'runtime', 'pet.log'),
    parentPid: 4242,
  })
  assert.ok(args.includes('-STA'))
  assert.ok(args.includes('-WindowStyle'))
  assert.equal(args[args.indexOf('-WindowStyle') + 1], 'Hidden')
  assert.equal(args[args.indexOf('-File') + 1], path.join(dir, 'pet', 'desktop_pet.ps1'))
  assert.equal(args[args.indexOf('-StatusPath') + 1], path.join(dir, 'runtime', 'status.json'))
  assert.equal(args[args.indexOf('-LogFile') + 1], path.join(dir, 'runtime', 'pet.log'))
  assert.equal(args[args.indexOf('-ParentPid') + 1], '4242')
  assert.equal(args[args.indexOf('-Scale') + 1], '1.25')
  assert.equal(args[args.indexOf('-X') + 1], '80')
  assert.equal(args[args.indexOf('-Y') + 1], '120')

  const noCoords = buildPetArgs(normalizeConfig({}, { packageDir: dir }), {
    scriptPath: 's.ps1', statusPath: 'status.json', positionFile: 'p.json', logFile: 'l.log', parentPid: 1,
  })
  assert.equal(noCoords.includes('-X'), false)
  assert.equal(noCoords.includes('-Y'), false)
})

test('DesktopPet respects desktopPet=false, platform, and a missing script', () => {
  const logger = makeLogger()
  const dir = path.resolve('tests', '..')
  const spawner = makeSpawner()
  const base = {
    packageDir: dir, logger, spawnImpl: spawner.spawnImpl, powershellPath: 'C:\\PS\\powershell.exe',
    platform: 'win32', existsImpl: () => true, parentPid: 77, restartDelayMs: 5,
  }
  const disabled = new DesktopPet({ ...base, config: normalizeConfig({ desktopPet: false }, { packageDir: dir }) })
  assert.equal(disabled.start(), false)
  const linux = new DesktopPet({ ...base, platform: 'linux', config: normalizeConfig({}, { packageDir: dir }) })
  assert.equal(linux.start(), false)
  const missing = new DesktopPet({ ...base, existsImpl: () => false, config: normalizeConfig({}, { packageDir: dir }) })
  assert.equal(missing.start(), false)
  assert.equal(spawner.calls.length, 0)
  assert.ok(logger.text().includes('desktopPet=false'))
  assert.ok(logger.text().includes('仅支持 Windows'))
  assert.ok(logger.text().includes('找不到桌面小人脚本'))
})

test('DesktopPet starts PowerShell hidden, parses pet events, and closes the child on dispose', async () => {
  const dir = path.resolve('tests', '..')
  const logger = makeLogger()
  const spawner = makeSpawner()
  const config = normalizeConfig({ runtimeDir: path.join(dir, 'runtime') }, { packageDir: dir })
  const pet = new DesktopPet({
    config, logger, packageDir: dir, spawnImpl: spawner.spawnImpl,
    powershellPath: 'C:\\PS\\powershell.exe', platform: 'win32', existsImpl: () => true,
    parentPid: 8800, restartDelayMs: 5,
  })
  assert.equal(pet.start(), true)
  assert.equal(pet.start(), false)
  assert.equal(spawner.calls.length, 1)
  const call = spawner.calls[0]
  assert.equal(call.command, 'C:\\PS\\powershell.exe')
  assert.equal(call.options.windowsHide, true)
  assert.equal(call.args[call.args.indexOf('-ParentPid') + 1], '8800')
  assert.equal(call.args[call.args.indexOf('-StatusPath') + 1], path.join(dir, 'runtime', 'status.json'))
  assert.equal(call.args[call.args.indexOf('-PositionFile') + 1], path.join(dir, 'runtime', 'pet-position.json'))
  assert.equal(call.args[call.args.indexOf('-LogFile') + 1], path.join(dir, 'runtime', 'pet.log'))

  const child = spawner.children[0]
  child.stdout.write(`${JSON.stringify({ type: 'pet', event: 'ready', state: 'idle' })}\n`)
  child.stdout.write(`${JSON.stringify({ type: 'pet', event: 'state', state: 'replying' })}\n`)
  await waitUntil(() => pet.ready && pet.lastVisual === 'replying')
  assert.ok(logger.text().includes('桌面小人已就绪 state=idle'))
  assert.ok(logger.text().includes('视觉状态 -> replying'))

  await pet.dispose()
  assert.equal(child.killed, true)
  assert.equal(pet.child, null)
  assert.equal(pet.disposed, true)
})

test('DesktopPet restarts after an unexpected exit, and dispose stops further restarts', async () => {
  const dir = path.resolve('tests', '..')
  const logger = makeLogger()
  const spawner = makeSpawner()
  const config = normalizeConfig({}, { packageDir: dir })
  const pet = new DesktopPet({
    config, logger, packageDir: dir, spawnImpl: spawner.spawnImpl,
    powershellPath: 'C:\\PS\\powershell.exe', platform: 'win32', existsImpl: () => true,
    parentPid: 12, restartDelayMs: 10,
  })
  pet.start()
  assert.equal(spawner.children.length, 1)
  spawner.children[0].emit('exit', 1, null)
  await waitUntil(() => spawner.children.length === 2)
  assert.equal(pet.restarts, 1)
  assert.equal(pet.child, spawner.children[1])
  assert.ok(logger.text().includes('准备重启'))

  await pet.dispose()
  assert.equal(spawner.children[1].killed, true)
  await new Promise(resolve => setTimeout(resolve, 30))
  assert.equal(spawner.children.length, 2, 'no restart after dispose')
})

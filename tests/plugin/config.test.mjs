import test from 'node:test'
import assert from 'node:assert/strict'
import path from 'node:path'
import { buildHelperArgs, normalizeConfig } from '../../lib/config.js'

const packageDir = path.resolve('C:/example/dafeiyu-voice')

test('normalizeConfig fills defaults and supports every documented key', () => {
  const defaults = normalizeConfig({}, { packageDir })
  assert.equal(defaults.enabled, true)
  assert.equal(defaults.speakReplies, true)
  assert.equal(defaults.conciseReplies, true)
  assert.equal(defaults.voiceSummaryMaxChars, 120)
  assert.equal(defaults.debugHelper, false)
  assert.equal(defaults.desktopPet, true)
  assert.equal(defaults.petScale, 1)
  assert.equal(defaults.petX, undefined)
  assert.equal(defaults.petY, undefined)
  assert.equal(defaults.keyword, '大肥鱼')
  assert.equal(defaults.sessionTitle, '大肥鱼 · 语音助手')
  assert.equal(defaults.replyTimeoutMs, 180000)
  assert.equal(defaults.overSilence, 0.7)
  assert.equal(defaults.sessionIdleTimeout, 30)
  assert.equal(defaults.maxUtteranceSeconds, 45)
  assert.equal(defaults.sessionId, undefined)
  assert.equal(defaults.workspacePath, undefined)
  assert.equal(defaults.agentPreset, undefined)
  assert.equal(defaults.inputDevice, undefined)
  assert.equal(defaults.outputDevice, undefined)
  assert.equal(defaults.helperScript, path.join(packageDir, 'helper', 'voice_helper.py'))
  assert.equal(defaults.modelsDir, path.join(packageDir, 'models'))

  const configured = normalizeConfig({
    enabled: false,
    speakReplies: false,
    conciseReplies: false,
    voiceSummaryMaxChars: 90,
    debugHelper: true,
    desktopPet: false,
    petScale: 1.4,
    petX: 100,
    petY: -20,
    keyword: '小助手',
    inputDevice: 3,
    outputDevice: '扬声器',
    sessionId: ' session-123 ',
    workspacePath: 'workspaces/demo',
    sessionTitle: '自定义会话',
    replyTimeoutMs: 12345,
    overSilence: 1.1,
    sessionIdleTimeout: 45,
    maxUtteranceSeconds: 60,
    agentPreset: 'voice-preset',
  }, { packageDir })
  assert.equal(configured.enabled, false)
  assert.equal(configured.speakReplies, false)
  assert.equal(configured.conciseReplies, false)
  assert.equal(configured.voiceSummaryMaxChars, 90)
  assert.equal(configured.debugHelper, true)
  assert.equal(configured.desktopPet, false)
  assert.equal(configured.petScale, 1.4)
  assert.equal(configured.petX, 100)
  assert.equal(configured.petY, -20)
  assert.equal(configured.keyword, '小助手')
  assert.equal(configured.inputDevice, '3')
  assert.equal(configured.outputDevice, '扬声器')
  assert.equal(configured.sessionId, 'session-123')
  assert.equal(configured.workspacePath, path.resolve(packageDir, 'workspaces/demo'))
  assert.equal(configured.sessionTitle, '自定义会话')
  assert.equal(configured.replyTimeoutMs, 12345)
  assert.equal(configured.overSilence, 1.1)
  assert.equal(configured.sessionIdleTimeout, 45)
  assert.equal(configured.maxUtteranceSeconds, 60)
  assert.equal(configured.agentPreset, 'voice-preset')
})

test('normalizeConfig tolerates bad values and non-object config', () => {
  const warnings = []
  const bad = normalizeConfig('oops', { packageDir, logger: { warn: (m) => warnings.push(m) } })
  assert.equal(bad.enabled, true)
  assert.equal(bad.replyTimeoutMs, 180000)
  assert.equal(warnings.length, 1)
  const odd = normalizeConfig({ replyTimeoutMs: -5, keyword: '', inputDevice: '  ', speakReplies: 'no', enabled: 'no' }, { packageDir })
  assert.equal(odd.replyTimeoutMs, 1)
  assert.equal(odd.keyword, undefined)
  assert.equal(odd.inputDevice, undefined)
  assert.equal(odd.speakReplies, true)
  assert.equal(odd.enabled, true)
})

test('buildHelperArgs passes --models-dir and optional flags', () => {
  const defaults = normalizeConfig({}, { packageDir })
  assert.deepEqual(buildHelperArgs(defaults), [
    path.join(packageDir, 'helper', 'voice_helper.py'),
    '--models-dir', path.join(packageDir, 'models'),
    '--keyword', '大肥鱼',
    '--over-silence', '0.7',
    '--session-idle-timeout', '30',
    '--max-utterance-seconds', '45',
  ])
  const full = normalizeConfig({ keyword: '你好', inputDevice: '2', outputDevice: 'Speaker' }, { packageDir })
  assert.deepEqual(buildHelperArgs(full), [
    path.join(packageDir, 'helper', 'voice_helper.py'),
    '--models-dir', path.join(packageDir, 'models'),
    '--input-device', '2',
    '--output-device', 'Speaker',
    '--keyword', '你好',
    '--over-silence', '0.7',
    '--session-idle-timeout', '30',
    '--max-utterance-seconds', '45',
  ])
  const noKeyword = normalizeConfig({ keyword: '' }, { packageDir })
  assert.equal(buildHelperArgs(noKeyword).includes('--keyword'), false)
  assert.equal(buildHelperArgs(noKeyword).includes('--debug'), false)
  assert.equal(buildHelperArgs(normalizeConfig({ debugHelper: true }, { packageDir })).includes('--debug'), true)
})

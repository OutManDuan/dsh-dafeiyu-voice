import test from 'node:test'
import assert from 'node:assert/strict'
import {
  attemptReadAloud,
  attemptTextToSpeech,
  synthesizeReply,
} from '../../lib/speech.js'

function makeLogger() {
  const logs = []
  return { logs, debug: (m) => logs.push(['debug', m]), info: (m) => logs.push(['info', m]), warn: (m) => logs.push(['warn', m]), error: (m) => logs.push(['error', m]) }
}

function makeReadAloud({
  segmentFrames = [[Buffer.from([1, 0, 2, 0])], [Buffer.from([3, 0])]],
  sampleRate = 24000,
  planError = null,
  synthesizeError = null,
  segments,
} = {}) {
  const calls = { plan: [], synthesize: [] }
  return {
    calls,
    async plan(target, signal) {
      calls.plan.push(target)
      if (planError) throw planError
      return {
        seq: 7,
        segments: segments ?? segmentFrames.map((_, index) => ({ start: index * 5, end: index * 5 + 4 })),
        voice: 'zh-CN-Xiaoxiao',
        sampleRate,
      }
    },
    async *synthesize(request, signal) {
      calls.synthesize.push(request)
      if (synthesizeError) throw synthesizeError
      const frames = segmentFrames[request.start / 5]
      if (!frames) return
      for (const frame of frames) {
        if (signal?.aborted) throw new Error('aborted')
        yield { pcm: frame.toString('base64') }
      }
    },
  }
}

function makeTts({
  sampleRate = 16000,
  maxCharacters = 1000,
  phase = 'ready',
  reason,
  synthesize,
  selected = 'provider-1',
  noProvider = false,
} = {}) {
  const calls = { resolve: [], synthesize: [], snapshot: 0 }
  const defaultSynth = async function* () {
    yield Buffer.from([10, 0, 20, 0])
    yield Buffer.from([30, 0])
  }
  return {
    calls,
    snapshot() {
      calls.snapshot += 1
      if (noProvider) return { providers: [], selected }
      return {
        providers: [{
          id: 'provider-1',
          name: 'Mock TTS',
          audio: { encoding: 'pcm-s16le', sampleRate },
          voice: 'zh-CN-Yunxi',
          voices: ['zh-CN-Yunxi'],
          maxCharacters,
          availability: phase === 'ready' ? { phase: 'ready' } : { phase, reason },
        }],
        selected,
      }
    },
    resolve(request) {
      calls.resolve.push(request)
      if (request.text.length > maxCharacters) throw new Error('text too long')
      return { text: request.text, voice: request.voice ?? 'zh-CN-Yunxi', provider: { id: 'provider-1' } }
    },
    synthesize(spec, signal) {
      calls.synthesize.push(spec)
      return (synthesize ?? defaultSynth)(spec, signal)
    },
  }
}

test('attemptReadAloud plans and concatenates every segment PCM frame', async () => {
  const readAloud = makeReadAloud()
  const result = await attemptReadAloud({
    readAloud, sessionId: 's1', messageId: 'm1', signal: new AbortController().signal, logger: makeLogger(),
  })
  assert.equal(result.engine, 'readAloud')
  assert.equal(result.sampleRate, 24000)
  assert.equal(result.segments, 2)
  assert.deepEqual(result.pcm, Buffer.from([1, 0, 2, 0, 3, 0]))
  assert.deepEqual(readAloud.calls.plan, [{ sessionId: 's1', messageId: 'm1' }])
  assert.deepEqual(readAloud.calls.synthesize, [
    { sessionId: 's1', messageId: 'm1', seq: 7, start: 0, end: 4, voice: 'zh-CN-Xiaoxiao' },
    { sessionId: 's1', messageId: 'm1', seq: 7, start: 5, end: 9, voice: 'zh-CN-Xiaoxiao' },
  ])
})

test('attemptReadAloud rejects missing services, empty plans, and missing messageId', async () => {
  await assert.rejects(attemptReadAloud({ readAloud: undefined, sessionId: 's1', messageId: 'm1' }), (e) => e.code === 'readaloud-unavailable')
  await assert.rejects(attemptReadAloud({ readAloud: makeReadAloud(), sessionId: 's1', messageId: null }), (e) => e.code === 'readaloud-unavailable')
  await assert.rejects(
    attemptReadAloud({ readAloud: makeReadAloud({ segments: [] }), sessionId: 's1', messageId: 'm1' }),
    (e) => e.code === 'readaloud-empty',
  )
  await assert.rejects(
    attemptReadAloud({ readAloud: makeReadAloud({ planError: new Error('sign-in-required') }), sessionId: 's1', messageId: 'm1' }),
    (e) => e.message.includes('sign-in-required'),
  )
  await assert.rejects(
    attemptReadAloud({ readAloud: makeReadAloud({ sampleRate: 0 }), sessionId: 's1', messageId: 'm1' }),
    (e) => e.code === 'readaloud-failed',
  )
})

test('attemptReadAloud trims an odd trailing byte to keep whole s16le samples', async () => {
  const readAloud = makeReadAloud({ segmentFrames: [[Buffer.from([1, 0, 2])]] })
  const result = await attemptReadAloud({ readAloud, sessionId: 's1', messageId: 'm1' })
  assert.deepEqual(result.pcm, Buffer.from([1, 0]))
})

test('attemptTextToSpeech uses the selected provider, splits long text, and joins PCM', async () => {
  const chunksSeen = []
  const tts = makeTts({
    sampleRate: 22050,
    maxCharacters: 8,
    synthesize: async function* (spec) {
      chunksSeen.push(spec.text)
      // Deliberately split a 16-bit sample across two yielded chunks.
      yield Buffer.from([1, 2, 3])
      yield Buffer.from([4, 5, 6])
    },
  })
  const result = await attemptTextToSpeech({ textToSpeech: tts, text: '第一句话。第二句话！第三句话？', signal: new AbortController().signal })
  assert.equal(result.engine, 'textToSpeech')
  assert.equal(result.sampleRate, 22050)
  assert.equal(result.providerId, 'provider-1')
  assert.ok(result.chunks >= 2)
  assert.ok(chunksSeen.length >= 2)
  for (const chunk of chunksSeen) assert.ok(chunk.length <= 8)
  assert.equal(chunksSeen.join(''), '第一句话。第二句话！第三句话？')
  assert.deepEqual(tts.calls.resolve.map(call => call.voice), chunksSeen.map(() => 'zh-CN-Yunxi'))
  const perCall = Buffer.from([1, 2, 3, 4, 5, 6])
  assert.equal(result.pcm.length, perCall.length * chunksSeen.length)
  assert.deepEqual(result.pcm.subarray(0, perCall.length), perCall)
})

test('attemptTextToSpeech refuses missing, unready, or invalid providers', async () => {
  await assert.rejects(attemptTextToSpeech({ textToSpeech: undefined, text: '你好' }), (e) => e.code === 'tts-unavailable')
  await assert.rejects(
    attemptTextToSpeech({ textToSpeech: makeTts({ phase: 'unavailable', reason: 'sign-in-required' }), text: '你好' }),
    (e) => e.code === 'tts-unavailable' && e.message.includes('sign-in-required'),
  )
  await assert.rejects(
    attemptTextToSpeech({ textToSpeech: makeTts({ noProvider: true }), text: '你好' }),
    (e) => e.code === 'tts-unavailable',
  )
  await assert.rejects(
    attemptTextToSpeech({ textToSpeech: makeTts({ sampleRate: 0 }), text: '你好' }),
    (e) => e.code === 'tts-failed',
  )
  await assert.rejects(
    attemptTextToSpeech({ textToSpeech: makeTts(), text: '   ' }),
    (e) => e.code === 'tts-empty',
  )
})

test('synthesizeReply prefers readAloud and does not touch textToSpeech on success', async () => {
  const readAloud = makeReadAloud()
  const tts = makeTts()
  const result = await synthesizeReply({
    concise: false,
    getReadAloud: () => readAloud, getTextToSpeech: () => tts, sessionId: 's1', messageId: 'm1',
    text: '**回复**', plainText: '回复', signal: new AbortController().signal, logger: makeLogger(),
  })
  assert.equal(result.engine, 'readAloud')
  assert.equal(tts.calls.snapshot, 0)
})

test('synthesizeReply falls back to textToSpeech when readAloud fails or has empty segments', async () => {
  const tts = makeTts({ sampleRate: 44100 })
  const logger = makeLogger()
  const result = await synthesizeReply({
    concise: false,
    getReadAloud: () => makeReadAloud({ planError: new Error('sign-in-required') }),
    getTextToSpeech: () => tts, sessionId: 's1', messageId: 'm1',
    text: '**回复**', plainText: '回复', signal: new AbortController().signal, logger,
  })
  assert.equal(result.engine, 'textToSpeech')
  assert.equal(result.sampleRate, 44100)
  assert.equal(result.failures.length, 1)
  assert.equal(result.failures[0].engine, 'readAloud')
  assert.ok(logger.logs.some(([level, message]) => level === 'warn' && message.includes('readAloud')))

  const ttsEmptyPlan = makeTts()
  const result2 = await synthesizeReply({
    concise: false,
    getReadAloud: () => makeReadAloud({ segments: [] }),
    getTextToSpeech: () => ttsEmptyPlan, sessionId: 's1', messageId: 'm1',
    text: '回复', plainText: '回复',
  })
  assert.equal(result2.engine, 'textToSpeech')
})

test('synthesizeReply reports both failures when readAloud and textToSpeech are unavailable', async () => {
  const result = synthesizeReply({
    concise: false,
    getReadAloud: () => makeReadAloud({ planError: new Error('sign-in-required') }),
    getTextToSpeech: () => makeTts({ phase: 'unavailable', reason: 'sign-in-required' }),
    sessionId: 's1', messageId: 'm1', text: '**回复**', plainText: '回复',
    signal: new AbortController().signal, logger: makeLogger(),
  })
  await assert.rejects(result, (error) => {
    assert.equal(error.code, 'speech-synthesis-failed')
    assert.equal(error.details.failures.length, 2)
    assert.deepEqual(error.details.failures.map(item => item.engine), ['readAloud', 'textToSpeech'])
    return true
  })
})

test('synthesizeReply skips readAloud without messageId and cleans markdown for TTS', async () => {
  const tts = makeTts()
  const result = await synthesizeReply({
    concise: false,
    getReadAloud: () => { throw new Error('should not be called') },
    getTextToSpeech: () => tts, sessionId: 's1', messageId: null,
    text: '# 标题\n\n这是**加粗**内容', signal: new AbortController().signal,
  })
  assert.equal(result.engine, 'textToSpeech')
  assert.equal(tts.calls.resolve[0].text, '标题\n\n这是加粗内容')
})

test('aborted signals stop synthesis immediately', async () => {
  const preAborted = new AbortController()
  preAborted.abort(new Error('stop'))
  await assert.rejects(
    synthesizeReply({ concise: false, getReadAloud: () => makeReadAloud(), getTextToSpeech: () => makeTts(), sessionId: 's1', messageId: 'm1', text: 'x', signal: preAborted.signal }),
    (e) => e.code === 'aborted',
  )
  const controller = new AbortController()
  const tts = makeTts({
    synthesize: async function* () {
      yield Buffer.from([1, 0])
      controller.abort()
      yield Buffer.from([2, 0])
    },
  })
  await assert.rejects(
    attemptTextToSpeech({ textToSpeech: tts, text: '你好', signal: controller.signal }),
    (e) => e.code === 'aborted',
  )
})

test('concise synthesizeReply speaks only the provided summary through textToSpeech', async () => {
  const readAloud = makeReadAloud()
  const tts = makeTts({ sampleRate: 24000 })
  const result = await synthesizeReply({
    getReadAloud: () => { throw new Error('readAloud must not be touched in concise mode') },
    getTextToSpeech: () => tts, sessionId: 's1', messageId: 'm1',
    text: '完整长回答'.repeat(100), plainText: '完整长回答'.repeat(100),
    spokenText: '这是简短口播摘要。', signal: new AbortController().signal, logger: makeLogger(),
  })
  assert.equal(result.engine, 'textToSpeech')
  assert.equal(result.sampleRate, 24000)
  assert.deepEqual(tts.calls.resolve.map(call => call.text), ['这是简短口播摘要。'])
  assert.equal(readAloud.calls.plan.length, 0)
})

test('concise synthesizeReply requires a nonempty summary and reports textToSpeech failure', async () => {
  await assert.rejects(
    synthesizeReply({ getTextToSpeech: () => makeTts(), text: '完整回答', spokenText: '   ' }),
    (e) => e.code === 'empty-summary',
  )
  const result = synthesizeReply({
    concise: true, getTextToSpeech: () => makeTts({ phase: 'unavailable', reason: 'sign-in-required' }),
    text: '完整回答', spokenText: '简短摘要。', signal: new AbortController().signal,
  })
  await assert.rejects(result, (error) => {
    assert.equal(error.code, 'speech-synthesis-failed')
    assert.deepEqual(error.details.failures.map(item => item.engine), ['textToSpeech'])
    return true
  })
})

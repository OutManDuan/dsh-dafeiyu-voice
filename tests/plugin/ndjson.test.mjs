import test from 'node:test'
import assert from 'node:assert/strict'
import { LineSplitter, NdjsonParser, decodeNdjsonLine, encodeNdjson } from '../../lib/ndjson.js'

test('LineSplitter frames chunked UTF-8, CRLF, blank lines, and trailing line', () => {
  const lines = []
  const splitter = new LineSplitter({ onLine: (line) => lines.push(line) })
  const bytes = Buffer.from('{"type":"query","text":"大肥鱼，你好"}\r\n\r\n{"type":"wake","mode":"one"}\n{"type":"ready"}', 'utf8')
  for (const byte of bytes) splitter.push(Buffer.from([byte]))
  assert.deepEqual(lines, ['{"type":"query","text":"大肥鱼，你好"}', '{"type":"wake","mode":"one"}'])
  splitter.end()
  assert.deepEqual(lines, ['{"type":"query","text":"大肥鱼，你好"}', '{"type":"wake","mode":"one"}', '{"type":"ready"}'])
})

test('LineSplitter drops an overlong line and resumes at the next newline', () => {
  const lines = []
  const overflows = []
  const splitter = new LineSplitter({
    maxLineLength: 10,
    onLine: (line) => lines.push(line),
    onOverflow: (info) => overflows.push(info.maxLineLength),
  })
  splitter.push('1234567890\n')
  assert.deepEqual(lines, ['1234567890'])
  splitter.push('123456789012345')
  splitter.push('67890\nok\n')
  assert.deepEqual(overflows, [10])
  assert.deepEqual(lines, ['1234567890', 'ok'])
  splitter.push('partial')
  splitter.end()
  assert.deepEqual(lines, ['1234567890', 'ok', 'partial'])
})

test('LineSplitter handles string chunks and CRLF split across chunks', () => {
  const lines = []
  const splitter = new LineSplitter({ onLine: (line) => lines.push(line) })
  splitter.push('one\r')
  splitter.push('\ntwo\n')
  splitter.push('')
  splitter.end()
  assert.deepEqual(lines, ['one', 'two'])
})

test('NdjsonParser emits objects and reports malformed or non-object lines', () => {
  const messages = []
  const invalid = []
  const parser = new NdjsonParser({
    onMessage: (message) => {
      if (message.type === 'boom') throw new Error('handler exploded')
      messages.push(message)
    },
    onInvalid: (info) => invalid.push(info),
  })
  parser.push('not json\n')
  parser.push('[1,2,3]\n')
  parser.push('{"type":"boom"}\n')
  parser.push('{"type":"wake","mode":"followup"}\n')
  parser.push('{"type":"status","state":"listening","detail":"等待"}\n')
  parser.end()
  assert.deepEqual(messages, [
    { type: 'wake', mode: 'followup' },
    { type: 'status', state: 'listening', detail: '等待' },
  ])
  assert.deepEqual(invalid.map(item => item.reason), ['invalid-json', 'not-an-object', 'handler-error'])
})

test('decodeNdjsonLine trims BOM, ignores blank lines, and rejects scalars', () => {
  assert.deepEqual(decodeNdjsonLine('\uFEFF{"type":"ready"}'), { kind: 'message', value: { type: 'ready' } })
  assert.deepEqual(decodeNdjsonLine('   '), { kind: 'empty' })
  assert.equal(decodeNdjsonLine('42').kind, 'invalid')
  assert.equal(decodeNdjsonLine('null').kind, 'invalid')
  assert.equal(decodeNdjsonLine('{broken').kind, 'invalid')
})

test('encodeNdjson ends every line with a newline and preserves Unicode', () => {
  const line = encodeNdjson({ type: 'query', text: '大肥鱼，今天天气怎么样？' })
  assert.ok(line.endsWith('\n'))
  assert.equal(line.indexOf('\n'), line.length - 1)
  assert.deepEqual(JSON.parse(line), { type: 'query', text: '大肥鱼，今天天气怎么样？' })
  assert.throws(() => encodeNdjson(undefined), TypeError)
})

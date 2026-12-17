import test from 'node:test'
import assert from 'node:assert/strict'
import {
  clipText,
  extractSpokenSummary,
  failureSpeechText,
  splitTextForTts,
  stripMarkdown,
  summarizeText,
  truncateText,
} from '../../lib/text.js'

test('extractSpokenSummary reads first paragraph, skips leading headings, and keeps at most two sentences', () => {
  const reply = [
    '# 杭州西湖',
    '',
    '杭州西湖风景优美，适合慢游。建议清晨从断桥走到苏堤。最后一句只显示不朗读。',
    '',
    '## 详细路线',
    '',
    '- 断桥',
    '- 白堤',
  ].join('\n')
  assert.equal(
    extractSpokenSummary(reply),
    '杭州西湖风景优美，适合慢游。建议清晨从断桥走到苏堤。',
  )
})

test('extractSpokenSummary enforces the character budget and handles Markdown/empty text', () => {
  const longOneSentence = `${'这是一段很长的说明'.repeat(30)}。\n\n后面还有详细内容`
  const summary = extractSpokenSummary(longOneSentence, { maxChars: 40 })
  assert.ok(Array.from(summary).length <= 40)
  assert.ok(summary.endsWith('…'))
  assert.equal(extractSpokenSummary('**先给结论。** 再补充第二句！第三句不读。\n\n详细内容'), '先给结论。再补充第二句！')
  assert.equal(extractSpokenSummary(''), '')
  assert.equal(extractSpokenSummary('   \n\n  '), '')
  assert.equal(extractSpokenSummary('## 只有标题'), '只有标题')
  assert.equal(extractSpokenSummary('## 标题\n\n正文第一句。\n\n- 细节一\n- 细节二'), '正文第一句。')
})

test('stripMarkdown removes headings, emphasis, links, lists, fences, and table syntax', () => {
  const markdown = [
    '# 今日总结',
    '',
    '这是 **加粗**、*斜体* 和 [DSH 官网](https://example.com/dsh) 的说明。',
    '',
    '- 第一项',
    '- 第二项 `inline code`',
    '1. 编号项',
    '',
    '```python',
    'print("hello")',
    '```',
    '',
    '> 引用内容',
    '',
    '| 列一 | 列二 |',
    '| --- | --- |',
    '| 甲 | 乙 |',
    '',
    '---',
    '![图标说明](icon.svg) ~~删除线~~',
  ].join('\n')
  const plain = stripMarkdown(markdown)
  assert.ok(!plain.includes('# '))
  assert.ok(!plain.includes('**'))
  assert.ok(!plain.includes(']('))
  assert.ok(!plain.includes('```'))
  assert.ok(!plain.includes('| ---'))
  assert.ok(!plain.includes('> '))
  assert.ok(plain.includes('今日总结'))
  assert.ok(plain.includes('这是 加粗、斜体 和 DSH 官网 的说明。'))
  assert.ok(plain.includes('第一项'))
  assert.ok(plain.includes('第二项 inline code'))
  assert.ok(plain.includes('编号项'))
  assert.ok(plain.includes('print("hello")'))
  assert.ok(plain.includes('引用内容'))
  assert.ok(plain.includes('列一'))
  assert.ok(plain.includes('甲'))
  assert.ok(plain.includes('图标说明'))
  assert.ok(plain.includes('删除线'))
})

test('stripMarkdown keeps snake_case identifiers intact', () => {
  const plain = stripMarkdown('use `voice_helper.py` with voice_session_id now')
  assert.ok(plain.includes('voice_helper.py'))
  assert.ok(plain.includes('voice_session_id'))
})

test('clipText, truncateText, and summarizeText bound text without splitting surrogate pairs', () => {
  assert.equal(clipText('abcdef', 4), 'abc…')
  assert.equal(clipText('abc', 10), 'abc')
  assert.equal(summarizeText('  a\n\n b\t c  ', 20), 'a b c')
  const long = '😀'.repeat(600)
  const truncated = truncateText(long, 1000)
  assert.ok(truncated.length <= 1000)
  assert.ok(truncated.endsWith('…'))
  assert.equal(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])/.test(truncated), false)
  assert.equal(/[\uDC00-\uDFFF]/.test(truncated.slice(0, -1)), true)
  assert.equal(truncateText('short', 1000), 'short')
  assert.equal(truncateText('x'.repeat(1200), 1000).length, 1000)
})

test('splitTextForTts respects the provider limit and prefers sentence boundaries', () => {
  const text = '第一句话比较长一些。第二句话也不短！第三句话结束了吗？最后还有一点点尾巴。'
  const chunks = splitTextForTts(text, 16)
  assert.ok(chunks.length > 1)
  for (const chunk of chunks) {
    assert.ok(chunk.length <= 16, `chunk too long: ${chunk.length}`)
    assert.ok(chunk.length > 0)
  }
  assert.equal(chunks.join(''), text)
  assert.ok(chunks[0].endsWith('。'))
})

test('splitTextForTts does not split surrogate pairs and handles whitespace boundaries', () => {
  const emoji = '😀'.repeat(10)
  const chunks = splitTextForTts(emoji, 5)
  assert.ok(chunks.length >= 4)
  for (const chunk of chunks) {
    assert.equal(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])/.test(chunk), false)
    assert.equal(/[\uDC00-\uDFFF]/.test(chunk.replace(/😀/g, '')), false)
    assert.ok(chunk.length <= 5)
  }
  const english = splitTextForTts('alpha beta gamma delta epsilon', 12)
  for (const chunk of english) assert.ok(chunk.length <= 12)
  assert.equal(english.join(' ').replace(/\s+/g, ' '), 'alpha beta gamma delta epsilon')
})

test('failureSpeechText returns short Chinese notices', () => {
  assert.equal(failureSpeechText({ code: 'reply-timeout' }), '等待回复超时了，请再说一次。')
  assert.equal(failureSpeechText({ code: 'turn-error', message: 'x' }), '抱歉，助手处理时出错了。')
  assert.ok(failureSpeechText({ code: 'other', message: '意外情况' }).includes('意外情况'))
})

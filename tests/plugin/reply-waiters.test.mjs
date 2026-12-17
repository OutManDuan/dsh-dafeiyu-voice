import test from 'node:test'
import assert from 'node:assert/strict'
import { ReplyWaiterRegistry, extractAssistantText } from '../../lib/reply-waiters.js'

const userMessage = (rpcId, seq = 1) => ({
  type: 'user/message',
  seq,
  data: { id: 'u1', role: 'user', content: [{ type: 'text', text: '问题' }], source: { kind: 'user', rpcId } },
})
const assistantMessage = (id, text, seq = 2) => ({
  type: 'assistant/message',
  seq,
  data: { message: { id, role: 'assistant', content: [{ type: 'text', text }] } },
})
const turnEnd = (kind, seq = 3, extra = {}) => ({
  type: 'turn/end',
  seq,
  data: { reason: { kind, ...extra } },
})

test('extractAssistantText joins only text blocks in order', () => {
  assert.equal(extractAssistantText([
    { type: 'reasoning', text: 'thinking' },
    { type: 'text', text: '你好' },
    { type: 'tool-call', id: 't', name: 'x', arguments: '{}' },
    { type: 'text', text: '，世界' },
  ]), '你好，世界')
  assert.equal(extractAssistantText(undefined), '')
})

test('ignores events from older turns until our rpcId user/message arrives', async () => {
  const registry = new ReplyWaiterRegistry()
  const waiter = registry.register({ sessionId: 's1', requestId: 'r1', timeoutMs: 5000 })
  assert.equal(waiter.promise instanceof Promise, true)

  // Old running/queued turn: assistant messages and turn/end before our user message.
  registry.handleEvent('s1', assistantMessage('old-a', '旧回复', 1))
  registry.handleEvent('s1', turnEnd('completed', 2))
  registry.handleEvent('s1', userMessage('other-rpc', 3))
  registry.handleEvent('s1', assistantMessage('old-b', '又一条旧回复', 4))
  registry.handleEvent('s1', turnEnd('completed', 5))
  // Same rpcId on a different session must not match.
  registry.handleEvent('s2', userMessage('r1', 6))
  registry.handleEvent('s2', assistantMessage('wrong-session', '错误会话', 7))
  registry.handleEvent('s2', turnEnd('completed', 8))
  assert.equal(registry.size, 1)

  registry.handleEvent('s1', userMessage('r1', 9))
  registry.handleEvent('s1', assistantMessage('a1', '', 10))
  registry.handleEvent('s1', assistantMessage('a2', '中间过程', 11))
  registry.handleEvent('s1', {
    type: 'assistant/message',
    seq: 12,
    data: { message: { id: 'a3', role: 'assistant', content: [
      { type: 'reasoning', text: '隐藏的思考' },
      { type: 'text', text: '最终' },
      { type: 'text', text: '答案' },
    ] } },
  })
  registry.handleEvent('s1', assistantMessage('a4', '   ', 13))
  registry.handleEvent('s1', turnEnd('completed', 14))

  const reply = await waiter.promise
  assert.equal(reply.messageId, 'a3')
  assert.equal(reply.text, '最终答案')
  assert.equal(reply.sessionId, 's1')
  assert.equal(reply.requestId, 'r1')
  assert.equal(reply.assistantMessages, 4)
  assert.equal(reply.turnEndSeq, 14)
  assert.equal(registry.size, 0)
})

test('completed turn without any non-empty assistant text rejects with empty-reply', async () => {
  const registry = new ReplyWaiterRegistry()
  const waiter = registry.register({ sessionId: 's1', requestId: 'r1', timeoutMs: 5000 })
  registry.handleEvent('s1', userMessage('r1', 1))
  registry.handleEvent('s1', {
    type: 'assistant/message', seq: 2,
    data: { message: { id: 'm', content: [{ type: 'tool-call', id: 't', name: 'x', arguments: '{}' }] } },
  })
  registry.handleEvent('s1', turnEnd('completed', 3))
  await assert.rejects(waiter.promise, (error) => error.code === 'empty-reply')
  assert.equal(registry.size, 0)
})

test('turn/end error, aborted, blocked, and other reasons reject with useful codes', async () => {
  const cases = [
    { kind: 'error', extra: { error: { message: '模型调用失败', code: 'PROVIDER_DOWN' } }, code: 'turn-error', includes: '模型调用失败' },
    { kind: 'aborted', extra: { reason: { kind: 'user' } }, code: 'turn-aborted', includes: 'user' },
    { kind: 'blocked', extra: {}, code: 'turn-blocked', includes: '阻止' },
    { kind: 'max-tokens', extra: {}, code: 'turn-max-tokens', includes: 'max-tokens' },
    { kind: 'interrupted', extra: {}, code: 'turn-interrupted', includes: 'interrupted' },
  ]
  for (const item of cases) {
    const registry = new ReplyWaiterRegistry()
    const waiter = registry.register({ sessionId: 's1', requestId: 'r1', timeoutMs: 5000 })
    registry.handleEvent('s1', userMessage('r1', 1))
    registry.handleEvent('s1', assistantMessage('m', '不完整的文本', 2))
    registry.handleEvent('s1', turnEnd(item.kind, 3, item.extra))
    await assert.rejects(waiter.promise, (error) => {
      assert.equal(error.code, item.code)
      assert.ok(error.message.includes(item.includes), error.message)
      return true
    })
    assert.equal(registry.size, 0)
  }
})

test('waiter times out without polling and clears itself', async () => {
  const registry = new ReplyWaiterRegistry()
  const waiter = registry.register({ sessionId: 's1', requestId: 'r1', timeoutMs: 30 })
  const started = Date.now()
  await assert.rejects(waiter.promise, (error) => error.code === 'reply-timeout')
  assert.ok(Date.now() - started >= 20)
  assert.equal(registry.size, 0)
  // Events after timeout are ignored.
  assert.equal(registry.handleEvent('s1', userMessage('r1', 1)), false)
})

test('cancel rejects a pending waiter immediately and releases its timer', async () => {
  const registry = new ReplyWaiterRegistry()
  const waiter = registry.register({ sessionId: 's1', requestId: 'r1', timeoutMs: 60_000 })
  assert.equal(waiter.cancel('stop now'), true)
  await assert.rejects(waiter.promise, (error) => error.code === 'query-cancelled' && error.message === 'stop now')
  assert.equal(registry.size, 0)
  assert.equal(waiter.cancel('again'), false)
  assert.equal(registry.cancel(waiter, 'again'), false)
})

test('multiple waiters on one session stay independent by requestId', async () => {
  const registry = new ReplyWaiterRegistry()
  const first = registry.register({ sessionId: 's1', requestId: 'r1', timeoutMs: 5000 })
  const second = registry.register({ sessionId: 's1', requestId: 'r2', timeoutMs: 5000 })
  registry.handleEvent('s1', userMessage('r2', 1))
  registry.handleEvent('s1', assistantMessage('m2', '第二个回复', 2))
  registry.handleEvent('s1', turnEnd('completed', 3))
  const secondReply = await second.promise
  assert.equal(secondReply.text, '第二个回复')
  assert.equal(registry.size, 1)
  // r1's waiter is still awaiting its own user/message.
  registry.handleEvent('s1', userMessage('r1', 4))
  registry.handleEvent('s1', assistantMessage('m1', '第一个回复', 5))
  registry.handleEvent('s1', turnEnd('completed', 6))
  const firstReply = await first.promise
  assert.equal(firstReply.text, '第一个回复')
  assert.equal(registry.size, 0)
  assert.equal(registry.dispose('done'), 0)
})

test('dispose cancels all remaining waiters', async () => {
  const registry = new ReplyWaiterRegistry()
  const a = registry.register({ sessionId: 's1', requestId: 'r1', timeoutMs: 5000 })
  const b = registry.register({ sessionId: 's1', requestId: 'r2', timeoutMs: 5000 })
  assert.equal(registry.dispose(), 2)
  await assert.rejects(a.promise, (error) => error.code === 'query-cancelled')
  await assert.rejects(b.promise, (error) => error.code === 'query-cancelled')
  assert.equal(registry.size, 0)
})

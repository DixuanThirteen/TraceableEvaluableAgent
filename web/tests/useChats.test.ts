import { beforeEach, expect, it, vi } from 'vitest'
import { useChats } from '../src/useChats'
import { useModelSettings } from '../src/useModelSettings'
import { defaultCapabilities } from '../src/thinking'

const invoke = vi.hoisted(() => vi.fn())
vi.mock('@tauri-apps/api/core', () => ({ invoke, Channel: class {} }))
beforeEach(() => invoke.mockReset())

it('clears only removed conversations after local data cleanup', async () => {
  const chat = useChats()
  invoke.mockResolvedValueOnce([{ prompt: 'question', answer: 'done' }])
  await chat.open('deleted')
  chat.draft = 'stale'
  chat.positions.set('deleted', 10)
  chat.drafts.set('kept', { text: 'saved', pr: null, target: null })
  chat.forget(['deleted'])
  expect(chat.id).toBe('')
  expect(chat.turns).toEqual([])
  expect(chat.draft).toBe('')
  expect(chat.positions.has('deleted')).toBe(false)
  expect(chat.drafts.get('kept')?.text).toBe('saved')
})

it.each([false, true])('refreshes a stale selection without resending or losing input (PR %s)', async pr => {
  const settings = useModelSettings()
  const initial = { source: 'profile', selectedId: 'one', revision: 'before', profiles: [
    { id: 'one', model: 'mock', thinking: 'high' },
  ] }
  invoke.mockResolvedValueOnce(initial)
  await settings.load()
  const chat = useChats(settings)
  chat.draft = '留在本地'
  const attachment = pr ? { repository: 'test/repo', number: 42 } : null
  chat.attachment = attachment
  invoke.mockClear().mockRejectedValueOnce('MODEL_CHANGED').mockResolvedValueOnce({ ...initial, revision: 'after' })
  await chat.send()
  expect(invoke.mock.calls.map(([cmd]) => cmd)).toEqual([pr ? 'query_pr' : 'ask_llm', 'get_model_settings'])
  expect(invoke.mock.calls[0][1].modelRevision).toBe('before')
  expect(settings.data?.revision).toBe('after')
  expect(chat.draft).toBe('留在本地')
  expect(chat.attachment).toEqual(attachment)
  expect(chat.error).toContain('未发送')
  expect(chat.turns).toHaveLength(0)
})

it.each([false, true])('keeps retry across an unchanged settings reload only (PR %s)', async pr => {
  const settings = useModelSettings()
  const load = async (revision: string) => {
    invoke.mockResolvedValueOnce({ source: 'profile', selectedId: 'one', revision, profiles: [
      { id: 'one', model: 'mock', thinking: 'high' },
    ] })
    await settings.load()
  }
  await load('before')
  const chat = useChats(settings)
  chat.draft = '原问题'
  const detail = '请切到跟随模型默认'
  if (pr) {
    chat.attachment = { repository: 'test/repo', number: 42 }
    invoke.mockResolvedValueOnce({ detail, status: 'failed' }).mockResolvedValueOnce([])
  } else invoke.mockRejectedValueOnce(detail)
  await chat.send()
  await load('before')
  expect(chat.retryable).toBe(true)
  expect(chat.canUseDefault).toBe(true)
  await load('after')
  expect(chat.retryable).toBe(false)
  expect(chat.draft).toBe('原问题')
})

async function modelChat(tools: 'supported' | 'defaultOnly' | 'unsupported') {
  const settings = useModelSettings()
  invoke.mockResolvedValueOnce({
    source: 'profile', selectedId: 'test', profiles: [{
      id: 'test', model: 'deepseek-flash', thinking: 'high',
      capabilities: { ...defaultCapabilities('deepseek-flash'), tools },
    }],
  })
  await settings.load()
  invoke.mockClear()
  return useChats(settings)
}

it('blocks a conflicting tool request before invoking the desktop and lets the user choose the default', async () => {
  const chat = await modelChat('defaultOnly')
  chat.attachment = { repository: 'demo/repo', number: 4 }
  chat.draft = '查询'
  expect(chat.preflight).toContain('跟随模型默认')
  await chat.send()
  expect(invoke).not.toHaveBeenCalled()
  await chat.useDefault()
  expect(chat.preflight).toBe('')
  expect(invoke).not.toHaveBeenCalled()
  invoke.mockResolvedValueOnce({ detail: '完成', status: 'succeeded' }).mockResolvedValueOnce([])
  await chat.send()
  expect(invoke).toHaveBeenCalledWith('query_pr', expect.objectContaining({ thinking: 'default' }))
})

it('explains which sampling parameter to clear before switching to default for PRs', async () => {
  const settings = useModelSettings()
  const model = 'deepseek-flash'
  const load = async (temperature?: number) => {
    invoke.mockResolvedValueOnce({ source: 'profile', selectedId: 'one', revision: String(temperature), profiles: [
      { id: 'one', model, thinking: 'off', generation: { temperature },
        capabilities: { ...defaultCapabilities(model), tools: 'defaultOnly' } },
    ] })
    await settings.load()
  }
  await load(0.5)
  const chat = useChats(settings)
  expect(chat.preflight).toBe('')
  chat.attachment = { repository: 'demo/repo', number: 4 }
  expect(chat.preflight).toContain('清空温度')
  expect(chat.canUseDefault).toBe(false)
  await load()
  expect(chat.canUseDefault).toBe(true)
  await chat.useDefault()
  expect(chat.preflight).toBe('')
})

it('requires a different model for PRs when tools are disabled', async () => {
  const chat = await modelChat('unsupported')
  chat.attachment = { repository: 'demo/repo', number: 4 }
  chat.draft = '查询'
  expect(chat.canUseDefault).toBe(false)
  expect(chat.preflight).toContain('不支持工具')
  await chat.send()
  expect(invoke).not.toHaveBeenCalled()
  chat.attachment = null
  expect(chat.preflight).toBe('')
})

it.each([false, true])('retries only at user request and preserves the original draft and attachment (PR %s)', async pr => {
  const chat = await modelChat('supported')
  const attachment = pr ? { repository: 'demo/repo', number: 4 } : null
  chat.attachment = attachment
  chat.draft = '一个问题'
  chat.thinking = 'off'
  const detail = 'HTTP 400。请切到「跟随模型默认」后重试。'
  if (pr) invoke.mockResolvedValueOnce({ detail, status: 'failed' }).mockResolvedValueOnce([])
  else invoke.mockRejectedValueOnce(detail)
  await chat.send()
  expect(chat.draft).toBe('一个问题')
  expect(chat.attachment).toEqual(attachment)
  expect(chat.retryable).toBe(true)
  expect(invoke.mock.calls[0][1].thinking).toBe('off')
  const execution = { model: 'deepseek-flash', thinking: 'default', calls: [] }
  invoke.mockResolvedValueOnce({ answer: '完成', detail: '完成', status: 'succeeded', execution }).mockResolvedValueOnce([])
  await chat.useDefault()
  expect(invoke).toHaveBeenCalledWith(pr ? 'query_pr' : 'ask_llm', expect.objectContaining({ thinking: 'default' }))
  const turn = chat.turns.at(-1)!
  expect(turn.task?.execution ?? turn.execution).toEqual(execution)
  expect(chat.retryable).toBe(false)
  expect(chat.draft).toBe('')
})

it.each(['draft', 'attachment', 'thinking'])('invalidates the retry action after changing %s', async change => {
  const chat = await modelChat('supported')
  chat.draft = '原问题'
  chat.attachment = { repository: 'demo/repo', number: 4 }
  invoke.mockResolvedValueOnce({ detail: '请切到跟随模型默认', status: 'failed' }).mockResolvedValueOnce([])
  await chat.send()
  expect(chat.retryable).toBe(true)
  if (change === 'draft') chat.draft = '改写问题'
  if (change === 'attachment') chat.attachment.number = 5
  if (change === 'thinking') chat.thinking = 'low'
  expect(chat.retryable).toBe(false)
  invoke.mockClear()
  await chat.useDefault()
  expect(invoke).not.toHaveBeenCalled()
})

it.each([true, false])('does not offer to resend to a different service (switch in flight %s)', async inFlight => {
  const settings = useModelSettings()
  const chat = useChats(settings)
  async function selectModel(id: string) {
    invoke.mockResolvedValueOnce({
      source: 'profile', selectedId: id, profiles: [{ id, model: id, thinking: 'high' }],
    })
    await settings.load()
  }
  await selectModel('first')
  chat.draft = '原问题'
  const reply = Promise.withResolvers()
  invoke.mockReturnValueOnce(reply.promise)
  const pending = chat.send()
  if (inFlight) await selectModel('second')
  reply.reject('请切到跟随模型默认')
  await pending
  if (!inFlight) {
    expect(chat.retryable).toBe(true)
    await selectModel('second')
  }
  expect(chat.retryable).toBe(false)
  expect(chat.draft).toBe('原问题')
  invoke.mockClear()
  await chat.useDefault()
  expect(invoke).not.toHaveBeenCalled()
})

it('sends a PR once and continues the same conversation without repeating the attachment', async () => {
  const chat = useChats()
  chat.attachment = { repository: 'test/project', number: 42 }
  await chat.send()
  expect(invoke).not.toHaveBeenCalled()
  chat.draft = '改动？'
  const task = { id: 'one', detail: '新增 1 个文件' }
  // 每次成功发送还会刷新侧栏，第二个返回值对应会话列表。
  invoke.mockResolvedValueOnce(task).mockResolvedValueOnce([])
  await chat.send()
  const threadId = chat.id
  expect(threadId).toBeTruthy()
  expect(invoke).toHaveBeenCalledWith('query_pr', expect.objectContaining({
    repository: 'test/project', prNumber: 42, question: '改动？', threadId,
  }))
  expect(chat.turns[0].task).toEqual(task)
  expect(chat.attachment).toBeNull()
  chat.draft = '文件名？'
  invoke.mockResolvedValueOnce({ answer: 'a.txt' }).mockResolvedValueOnce([])
  await chat.send()
  expect(invoke).toHaveBeenCalledWith('ask_llm', { threadId, prompt: '文件名？' })
  expect(chat.turns).toHaveLength(2)
  await chat.open()
  expect(chat.turns).toEqual([])
  expect(chat.id).toBe('')
  chat.draft = '你好'
  invoke.mockResolvedValueOnce({ answer: '好' }).mockResolvedValueOnce([])
  await chat.send()
  expect(chat.id).not.toBe(threadId)
})

it('discards a late response from a previous conversation', async () => {
  const chat = useChats()
  const old = Promise.withResolvers()
  invoke.mockReturnValueOnce(old.promise).mockResolvedValueOnce([{ prompt: 'b' }])
  const pending = chat.open('a')
  await chat.open('b')
  old.resolve([{ prompt: 'a' }])
  await pending
  expect(chat.id).toBe('b')
  expect(chat.turns[0].prompt).toBe('b')
})

it('captures the selected effort at submission and keeps later changes scoped to one chat', async () => {
  const chat = useChats()
  chat.draft = '第一次提问'
  chat.thinking = 'low'
  const first = Promise.withResolvers()
  invoke.mockReturnValueOnce(first.promise).mockResolvedValueOnce([])
  const pending = chat.send()
  chat.thinking = 'high'
  first.resolve({ answer: '完成' })
  await pending
  const threadId = chat.id
  expect(invoke).toHaveBeenCalledWith('ask_llm', { threadId, prompt: '第一次提问', thinking: 'low' })
  expect(chat.thinking).toBe('high')
  chat.attachment = { repository: 'demo/repo', number: 4 }
  chat.draft = '改了什么？'
  invoke.mockResolvedValueOnce({ id: 'task', detail: '回复' }).mockResolvedValueOnce([])
  await chat.send()
  expect(invoke).toHaveBeenCalledWith('query_pr', expect.objectContaining({ threadId, thinking: 'high' }))

  await chat.open()
  expect(chat.thinking).toBeUndefined()
  chat.thinking = 'medium'
  invoke.mockResolvedValueOnce([])
  await chat.open(threadId)
  expect(chat.thinking).toBe('high')
  await chat.open()
  expect(chat.thinking).toBeUndefined()
  chat.resetThinking()
  invoke.mockResolvedValueOnce([])
  await chat.open(threadId)
  expect(chat.thinking).toBeUndefined()
})

it('allows the model default to override a saved effort and preserves it on retry', async () => {
  const chat = useChats()
  chat.thinking = 'default'
  chat.draft = '测试'
  invoke.mockRejectedValueOnce('offline')
  await chat.send()
  expect(chat.draft).toBe('测试')
  expect(chat.thinking).toBe('default')
  expect(invoke.mock.calls[0][1].thinking).toBe('default')
  chat.thinking = undefined
  invoke.mockResolvedValueOnce({ answer: '好' }).mockResolvedValueOnce([])
  await chat.send()
  expect(invoke.mock.calls[1][1].thinking).toBeUndefined()
})

it('guards against duplicate sends and keeps the draft for retry', async () => {
  const chat = useChats()
  chat.draft = 'hello'
  invoke.mockRejectedValueOnce('offline')
  const pending = chat.send()
  await chat.send()
  await pending
  expect(invoke).toHaveBeenCalledTimes(1)
  expect(chat.error).toBe('offline')
  expect(chat.draft).toBe('hello')
  expect(chat.busy).toBe(false)
})

it('retains a failed PR draft and attachment until a successful retry', async () => {
  const chat = useChats()
  const attached = { repository: 'demo/repo', number: 7 }
  chat.attachment = attached
  chat.draft = '  文件名？  '
  invoke.mockRejectedValueOnce('无法启动 Python')
  await chat.send()
  expect(chat.error).toContain('Python')
  expect(chat.draft).toBe('  文件名？  ')
  expect(chat.attachment).toEqual(attached)
  expect(chat.turns).toEqual([])
  expect(chat.busy).toBe(false)
  invoke.mockResolvedValueOnce({ id: 'a', detail: 'a.txt' }).mockResolvedValueOnce([])
  await chat.send()
  expect(chat.error).toBe('')
  expect(chat.draft).toBe('')
  expect(chat.attachment).toBeNull()
  expect(chat.turns[0].answer).toBe('a.txt')
})

it('reports cancellation failure while waiting and allows another cancellation', async () => {
  const chat = useChats()
  chat.attachment = { repository: 'demo/repo', number: 7 }
  chat.draft = '概况？'
  const task = Promise.withResolvers()
  invoke.mockReturnValueOnce(task.promise).mockRejectedValueOnce('未收到响应')
    .mockResolvedValueOnce(undefined).mockResolvedValueOnce([])
  const pending = chat.send()
  await chat.cancel()
  expect(chat.error).toContain('未收到响应')
  expect(chat.running).toBe(true)
  expect(chat.cancelling).toBe(false)
  await chat.cancel()
  expect(chat.error).toBe('')
  expect(chat.cancelling).toBe(true)
  expect(chat.phase).toBe('正在取消查询')
  task.resolve({ id: 'task', status: 'cancelled', detail: '已取消' })
  await pending
  expect(chat.turns[0].task?.status).toBe('cancelled')
  expect(chat.busy).toBe(false)
})

it('distinguishes replayed PRs from fresh queries in a resumed chat', async () => {
  const chat = useChats()
  invoke.mockResolvedValueOnce([{ prompt: '状态？', answer: '开放', task: { id: 'a' } }])
  await chat.open('existing')
  expect(chat.replayCount).toBe(1)
  expect(invoke.mock.calls).toEqual([['chat_detail', { id: 'existing' }]])
  chat.attachment = { repository: 'test/project', number: 42 }
  chat.draft = '合并了吗？'
  invoke.mockResolvedValueOnce({ id: 'b', detail: '已合并' }).mockResolvedValueOnce([])
  await chat.send()
  expect(chat.turns).toHaveLength(2)
  expect(chat.replayCount).toBe(1)
  await chat.open()
  expect(chat.replayCount).toBe(0)
})

it('uses only the current conversation’s verified PR for a live merge question', async () => {
  const chat = useChats()
  const repository = 'demo/repo'
  const task = { id: 'old', repository, events: [
    { kind: 'validated', payload: { repository, pr_number: 42 } },
    { kind: 'tool_result', payload: { files: [{ filename: 'src/app.py' }] } },
  ] }
  const threads = [{ id: 'thread', repositories: [repository] }]
  invoke.mockImplementation(async (cmd) => {
    if (cmd === 'chat_detail') return [{ prompt: '文件', answer: 'src/app.py', task }]
    if (cmd === 'ask_llm') return { answer: 'src' }
    if (cmd === 'query_pr') return { ...task, id: 'fresh', detail: '已合并' }
    return threads
  })
  await chat.refresh()
  await chat.open('thread')
  for (const text of ['你好', '刚才的文件在哪个目录', '现在合并了吗']) {
    chat.draft = text
    await chat.send()
  }
  const calls = invoke.mock.calls.filter(([cmd]) => ['ask_llm', 'query_pr'].includes(cmd))
  expect(calls.map(([cmd]) => cmd)).toEqual(['ask_llm', 'ask_llm', 'query_pr'])
  expect(calls[2]![1]).toMatchObject({ threadId: 'thread', prNumber: 42, repository })
})

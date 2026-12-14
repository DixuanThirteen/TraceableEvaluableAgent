import { beforeEach, expect, it, vi } from 'vitest'
import { useChats } from '../src/useChats'

const invoke = vi.hoisted(() => vi.fn())
vi.mock('@tauri-apps/api/core', () => ({ invoke, Channel: class {} }))
beforeEach(() => invoke.mockReset())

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

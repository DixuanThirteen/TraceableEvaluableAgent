import { beforeEach, expect, it, vi } from 'vitest'
import { useQueries } from '../src/useQueries'
import type { Progress, Task } from '../src/query'

const invoke = vi.hoisted(() => vi.fn())
vi.mock('@tauri-apps/api/core', () => ({
  invoke,
  Channel: class {
    onmessage: (update: Progress) => void
    constructor(handler: (update: Progress) => void) { this.onmessage = handler }
  },
}))

beforeEach(() => invoke.mockReset())

const attachment = { repository: 'demo/repo', number: 7 }

it('requires a chat, a nonblank question and a valid attachment before querying', async () => {
  const state = useQueries()
  await expect(state.submit(' ', attachment, '问题')).rejects.toThrow()
  await expect(state.submit('chat', attachment, '  ')).rejects.toThrow()
  await expect(state.submit('chat', { ...attachment, number: 0 }, '问题')).rejects.toThrow()
  await expect(state.submit('chat', { ...attachment, repository: 'oops' }, '问题')).rejects.toThrow()
  expect(state.running.value).toBe(false)
  expect(invoke).not.toHaveBeenCalled()
})

it('submits one chat query, cancels once and ignores delayed progress', async () => {
  const state = useQueries()
  const task = Promise.withResolvers()
  invoke.mockReturnValueOnce(task.promise).mockResolvedValueOnce(undefined)
  const pending = state.submit('thread', { ...attachment, repository: ' demo/repo ' }, '  改了什么？  ')
  await expect(state.submit('other', attachment, '另一个问题')).rejects.toThrow()
  const { onProgress } = invoke.mock.calls[0][1]
  expect(invoke).toHaveBeenCalledWith('query_pr', {
    threadId: 'thread', repository: 'demo/repo', prNumber: 7, question: '改了什么？', onProgress,
  })
  onProgress.onmessage({ task_id: 'q', kind: 'started' })
  expect(state.progress.value?.kind).toBe('started')
  await state.cancel()
  await state.cancel()
  expect(state.cancelling.value).toBe(true)
  task.resolve({ id: 'q', status: 'cancelled' })
  await expect(pending).resolves.toEqual({ id: 'q', status: 'cancelled' })
  expect(state.running.value).toBe(false)
  expect(state.cancelling.value).toBe(false)
  onProgress.onmessage({ task_id: 'q', kind: 'tool_result' })
  expect(state.progress.value?.kind).toBe('started')
  expect(invoke.mock.calls.map(call => call[0])).toEqual(['query_pr', 'cancel_query'])
})

it('keeps startup out of numbered steps and accepts only one decision per ticket', async () => {
  const state = useQueries()
  const task = Promise.withResolvers()
  invoke.mockReturnValueOnce(task.promise).mockResolvedValue(undefined)
  state.confirmTools.value = true
  const pending = state.submit('thread', attachment, '确认')
  const { onProgress, confirmTools } = invoke.mock.calls[0][1]
  expect(confirmTools).toBe(true)
  const budget = { step: 0, remaining: 2, limit: 2, milliseconds: 50000, tool: null, ticket: null }
  onProgress.onmessage({ task_id: 'a', kind: 'started', budget })
  expect(state.steps.value).toHaveLength(0)
  expect(state.deadline.value).toBeGreaterThan(performance.now())
  onProgress.onmessage({ task_id: 'a', kind: 'needs_number', budget: { ...budget, ticket: 42, step: 1 } })
  await state.decide(true, 7)
  await state.decide(false, 7)
  expect(invoke).toHaveBeenCalledTimes(2)
  expect(invoke).toHaveBeenLastCalledWith('decide_query', { ticket: 42, approve: true, number: 7 })
  onProgress.onmessage({ task_id: 'a', kind: 'confirmed', budget: { ...budget, step: 2 } })
  expect(state.steps.value.map(step => step.kind)).toEqual(['needs_number', 'confirmed'])
  task.resolve({ status: 'succeeded' })
  await pending
})

it('keeps preview and approval controls out of previous steps and blocks expired approval', async () => {
  const state = useQueries()
  const task = Promise.withResolvers()
  invoke.mockReturnValueOnce(task.promise).mockResolvedValue(undefined)
  state.full.value = true
  const pending = state.submit('thread', attachment, '申请写入')
  const { onProgress, full } = invoke.mock.calls[0][1]
  expect(full).toBe(true)
  const write = { reason: '模拟写入', target: 'demo/repo#7', content: '仅本次', impact: '测试' }
  const budget = { step: 1, remaining: 2, limit: 2, milliseconds: 0, tool: 'test', ticket: 21, write }
  onProgress.onmessage({ task_id: 'a', kind: 'awaiting_confirmation', budget })
  expect(state.progress.value?.budget?.write).toEqual(write)
  expect(state.steps.value[0]?.budget?.write).toBeUndefined()
  expect(state.steps.value[0]?.budget?.ticket).toBeNull()
  await state.decide(true)
  expect(invoke).toHaveBeenCalledTimes(1)
  task.resolve({ status: 'timeout' })
  await pending
  expect(state.progress.value).toBeNull()
})

it('never applies stale cancellation errors or progress to a later chat query', async () => {
  const state = useQueries()
  const first = Promise.withResolvers()
  const second = Promise.withResolvers()
  const cancel = Promise.withResolvers()
  invoke.mockReturnValueOnce(first.promise).mockReturnValueOnce(cancel.promise).mockReturnValueOnce(second.promise)
  const previous = state.submit('one', attachment, '旧查询')
  const oldChannel = invoke.mock.calls[0][1].onProgress
  const cancelling = state.cancel()
  first.resolve({ id: 'q1' })
  await previous
  const next = state.submit('two', attachment, '新查询')
  expect(state.progress.value).toBeNull()
  // 先让新查询报告进度，再送达旧通道的消息和取消错误，复现跨轮次乱序。
  invoke.mock.calls[2][1].onProgress.onmessage({ task_id: 'q2', kind: 'tool_request' })
  oldChannel.onmessage({ task_id: 'q1', kind: 'tool_result' })
  cancel.reject('已结束')
  await cancelling
  expect(state.running.value).toBe(true)
  expect(state.cancelling.value).toBe(false)
  expect(state.progress.value).toEqual({ task_id: 'q2', kind: 'tool_request' })
  second.resolve({ id: 'q2' })
  await next
})

it('consumes a CI choice once and ignores stale steps across threads', async () => {
  const state = useQueries()
  const task = Promise.withResolvers()
  invoke.mockReturnValueOnce(task.promise).mockResolvedValue(undefined)
  const pending = state.submit('one', attachment, 'CI')
  const { onProgress } = invoke.mock.calls[0][1]
  const budget = { step: 12, remaining: 6, limit: 8, milliseconds: 50000, ticket: 21, choices: [{ run_id: 51954264806 }] }
  onProgress.onmessage({ task_id: 'a', kind: 'needs_run', budget })
  await state.decide(true, 9)
  await state.decide(true, 51954264806)
  onProgress.onmessage({ task_id: 'b', kind: 'needs_run', budget })
  onProgress.onmessage({ task_id: 'a', kind: 'needs_run', budget })
  await state.decide(true, 51954264806)
  expect(invoke).toHaveBeenCalledTimes(2)
  expect(invoke).toHaveBeenLastCalledWith('decide_query', { ticket: 21, approve: true, number: 51954264806 })
  task.resolve({ status: 'succeeded' })
  await pending
})

it('binds a continuation to its original thread and ignores duplicate or stale progress', async () => {
  const q = useQueries()
  const pending = Promise.withResolvers<Task>()
  invoke.mockReturnValueOnce(pending.promise)
  const task = { id: 'same', status: 'paused', resume: { thread: 'original', version: 3, interaction: 2 } } as Task
  const done = q.resume(task, 'continue', 123)
  await expect(q.resume(task, 'continue', 124)).rejects.toThrow()
  expect(invoke).toHaveBeenCalledTimes(1)
  const [command, args] = invoke.mock.calls[0]
  expect(command).toBe('resume_query')
  expect(args.threadId).toBe('original')
  expect(args.resume).toMatchObject({ id: 'same', version: 3, interaction: 2, number: 123 })
  args.onProgress.onmessage({ task_id: 'wrong', kind: 'started' })
  expect(q.progress.value).toBeNull()
  pending.resolve({ ...task, status: 'succeeded' })
  expect((await done).status).toBe('succeeded')
  args.onProgress.onmessage({ task_id: 'same', kind: 'started' })
  expect(q.progress.value).toBeNull()
  expect(q.running.value).toBe(false)
})

it('allows a paused write to be declined without restoring full permissions', async () => {
  const q = useQueries()
  const task = { id: 'same', status: 'paused', resume: { thread: 'original', full: true, version: 1, interaction: 1 } } as Task
  await expect(q.resume(task, 'approve')).rejects.toThrow()
  expect(invoke).not.toHaveBeenCalled()
  await q.resume(task, 'decline')
  expect(invoke.mock.calls[0][1].resume.decision).toBe('decline')
})

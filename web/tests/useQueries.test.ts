import { beforeEach, expect, it, vi } from 'vitest'
import { useQueries } from '../src/useQueries'
import type { Progress } from '../src/query'

const invoke = vi.hoisted(() => vi.fn())
vi.mock('@tauri-apps/api/core', () => ({
  invoke,
  Channel: class {
    onmessage: (update: Progress) => void
    constructor(handler: (update: Progress) => void) { this.onmessage = handler }
  },
}))

beforeEach(() => invoke.mockReset())

it('reopens the latest record on startup without running an online query', async () => {
  const state = useQueries()
  const task = { id: 'a', repository: 'demo/repo', question: '#7' }
  invoke.mockResolvedValueOnce([task]).mockResolvedValueOnce(task)
  await state.refresh(true)
  expect(invoke.mock.calls).toEqual([['query_history'], ['query_detail', { id: 'a' }]])
  expect(state.selected.value).toEqual(task)
  expect(state.repository.value).toBe('demo/repo')
  expect(state.question.value).toBe('#7')
})

it('ignores stale history details after the user selects a different task', async () => {
  const state = useQueries()
  const first = Promise.withResolvers()
  invoke.mockReturnValueOnce(first.promise).mockResolvedValueOnce({ id: 'b', question: '#2' })
  const pending = state.inspect('a')
  await state.inspect('b')
  first.resolve({ id: 'a', question: '#1' })
  await pending
  expect(state.selectedId.value).toBe('b')
  expect(state.question.value).toBe('#2')
})

it('keeps one query active, cancels it once and drops late progress', async () => {
  const state = useQueries()
  state.question.value = '  PR #7  '
  const task = Promise.withResolvers()
  invoke.mockReturnValueOnce(task.promise).mockResolvedValueOnce(undefined).mockResolvedValueOnce([])
  const pending = state.submit()
  await state.submit()
  const { onProgress, question } = invoke.mock.calls[0][1]
  expect(question).toBe('PR #7')
  onProgress.onmessage({ task_id: 'q', kind: 'started' })
  expect(state.progress.value).toHaveLength(1)
  await state.cancel()
  await state.cancel()
  expect(state.cancelling.value).toBe(true)
  task.resolve({ id: 'q', status: 'cancelled' })
  await pending
  onProgress.onmessage({ task_id: 'q', kind: 'tool_result' })
  expect(state.progress.value).toHaveLength(1)
  expect(state.selected.value?.status).toBe('cancelled')
  expect(state.running.value).toBe(false)
  expect(invoke.mock.calls.map(call => call[0])).toEqual(['query_pr', 'cancel_query', 'query_history'])
})

it('allows retry after a bridge failure', async () => {
  const state = useQueries()
  state.question.value = 'PR #7'
  invoke.mockRejectedValueOnce('无法启动 Python').mockResolvedValueOnce([])
  await state.submit()
  expect(state.error.value).toContain('Python')
  expect(state.canQuery.value).toBe(true)
})

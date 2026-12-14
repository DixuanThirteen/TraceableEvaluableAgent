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

function record(id: string, number: number) {
  return {
    id, repository: 'demo/repo', question: '改了哪些文件？',
    events: [{ kind: 'validated', payload: { pr_number: number }, elapsed_ms: 1 }],
  }
}

it('keeps the user’s draft independent of PR selection and clears both on reset', () => {
  const state = useQueries()
  state.changeRepository('demo/repo')
  state.pickPullRequest(11914)
  expect(state.prNumber.value).toBe(11914)
  expect(state.question.value).toBe('')
  expect(state.canQuery.value).toBe(false)
  state.question.value = '  列出前 3 个文件  '
  state.pickPullRequest(42)
  expect(state.prNumber.value).toBe(42)
  expect(state.question.value).toBe('  列出前 3 个文件  ')
  expect(state.canQuery.value).toBe(true)
  state.reset()
  expect(state.question.value).toBe('')
  expect(state.prNumber.value).toBeNull()
  expect(invoke).not.toHaveBeenCalled()
})

it('requires a selected PR, a nonblank question and a valid repository to submit', async () => {
  const state = useQueries()
  state.changeRepository('demo/repo')
  state.question.value = 'PR #7 改了什么？'
  expect(state.prNumber.value).toBeNull()
  expect(state.canQuery.value).toBe(false)
  await state.submit()
  state.pickPullRequest(7)
  state.question.value = '   '
  expect(state.canQuery.value).toBe(false)
  await state.submit()
  state.question.value = '改了什么？'
  state.repository.value = 'missing-repo'
  expect(state.canQuery.value).toBe(false)
  await state.submit()
  expect(invoke).not.toHaveBeenCalled()
})

it('loads only the history list on startup and leaves the form empty', async () => {
  const state = useQueries()
  const rows = [{ id: 'a', repository: 'demo/repo', question: 'PR #7 改了什么？' }]
  invoke.mockResolvedValueOnce(rows)
  await state.refresh()
  expect(invoke.mock.calls).toEqual([['query_history']])
  expect(state.records.value).toEqual(rows)
  expect(state.selected.value).toBeNull()
  expect(state.prNumber.value).toBeNull()
  expect(state.question.value).toBe('')
})

it('restores only the validated number when inspecting history and drops it on repository change', async () => {
  const state = useQueries()
  const task = record('a', 42)
  invoke.mockResolvedValueOnce(task)
  await state.inspect('a')
  expect(invoke).toHaveBeenCalledWith('query_detail', { id: 'a' })
  expect(state.selected.value).toEqual(task)
  expect(state.repository.value).toBe('demo/repo')
  expect(state.prNumber.value).toBe(42)
  expect(state.question.value).toBe('')
  expect(state.canQuery.value).toBe(false)
  state.changeRepository('demo/other')
  expect(state.selected.value).toBeNull()
  expect(state.prNumber.value).toBeNull()
})

it('does not infer an unvalidated number from old question text', async () => {
  const state = useQueries()
  state.pickPullRequest(11914)
  state.question.value = '查看重命名文件'
  const task = { id: 'a', repository: 'demo/repo', question: 'PR #7', status: 'failed', events: [] }
  invoke.mockResolvedValueOnce(task)
  await state.inspect('a')
  expect(state.selected.value).toEqual(task)
  expect(state.prNumber.value).toBeNull()
  expect(state.question.value).toBe('')
})

it('ignores stale history details after the user selects a different task', async () => {
  const state = useQueries()
  const first = Promise.withResolvers()
  invoke.mockReturnValueOnce(first.promise).mockResolvedValueOnce(record('b', 2))
  const pending = state.inspect('a')
  await state.inspect('b')
  first.resolve(record('a', 1))
  await pending
  expect(state.selectedId.value).toBe('b')
  expect(state.prNumber.value).toBe(2)
  expect(state.question.value).toBe('')
})

it('keeps one query active, cancels it once and drops late progress', async () => {
  const state = useQueries()
  state.changeRepository('demo/repo')
  state.pickPullRequest(7)
  state.question.value = '  哪些文件被重命名了？  '
  const task = Promise.withResolvers()
  invoke.mockReturnValueOnce(task.promise).mockResolvedValueOnce(undefined).mockResolvedValueOnce([])
  const pending = state.submit()
  await state.submit()
  const { onProgress } = invoke.mock.calls[0][1]
  expect(invoke).toHaveBeenCalledWith('query_pr', {
    repository: 'demo/repo', prNumber: 7, question: '哪些文件被重命名了？', onProgress,
  })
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
  state.changeRepository('demo/repo')
  state.pickPullRequest(7)
  state.question.value = '改了哪些文件？'
  invoke.mockRejectedValueOnce('无法启动 Python').mockResolvedValueOnce([])
  await state.submit()
  expect(state.error.value).toContain('Python')
  expect(state.canQuery.value).toBe(true)
})

import { beforeEach, expect, it, vi } from 'vitest'
import { midnight, useQueryHistory } from '../src/useQueryHistory'
import { useChats } from '../src/useChats'
import { evidenceFor, taskState, type TaskSummary } from '../src/query'
import { checksFor } from '../src/taskEvidence'

const invoke = vi.hoisted(() => vi.fn())
vi.mock('@tauri-apps/api/core', () => ({ invoke, Channel: class {} }))
beforeEach(() => invoke.mockReset())

const summary: TaskSummary = {
  id: 'task', repository: 'demo/project', question: 'PR #42', started_at: '2026-12-23T00:00:00Z',
  status: 'running', elapsed_ms: null, detail: '',
}

it.each(['timeout', 'failed', 'cancelled', 'interrupted'] as const)('blocks retry advice until the receipt is checked for %s', async status => {
  const task = { ...summary, status, needs_receipt: true, events: [
    { kind: 'validated', payload: { pr_number: 42 }, elapsed_ms: 1 },
  ] }
  const notes = checksFor(task, evidenceFor(task), false, true).join(' ')
  expect(notes).toContain('核对回执')
  expect(notes).not.toContain('重新查询')
  expect(taskState(task).label).toContain('待核对回执')
  const chat = useChats()
  await chat.requery({ prompt: 'p', answer: 'a', task })
  expect(invoke).not.toHaveBeenCalled()
})

it.each([
  ['needs_number', '等待补充编号'], ['awaiting_confirmation', '等待确认'], ['declined', '已拒绝'],
] as const)('uses the same label for %s in summaries and events', (kind, label) => {
  const status = kind === 'declined' ? 'cancelled' : 'running'
  const listed = taskState({ ...summary, status, last_event: kind })
  const detail = taskState({ ...summary, status, events: [{ kind, payload: {}, elapsed_ms: 5 }] })
  expect(listed.label).toBe(label)
  expect(detail).toEqual(listed)
})

it('retains the original terminal status alongside partial success', () => {
  const failed = { ...summary, status: 'failed' as const, has_result: true }
  expect(taskState(failed)).toEqual({ label: '失败', partial: true })
  expect(taskState(failed, false, true).partial).toBe(false)
  expect(taskState({ ...summary, last_event: 'needs_number', status: 'timeout' }).label).toBe('已超时')
})

it('updates the summary after the pending decision resolves while viewing the detail', async () => {
  const history = useQueryHistory()
  invoke.mockResolvedValueOnce([{ ...summary, last_event: 'awaiting_confirmation' }])
    .mockResolvedValueOnce({ ...summary, status: 'cancelled', last_event: 'declined', events: [] })
  await history.load()
  await history.load(summary.id)
  history.back()
  expect(taskState(history.records.value[0]).label).toBe('已拒绝')
  expect(history.records.value[0]).not.toHaveProperty('events')
})

it('reads previous tasks on demand without modifying a chat draft or its PR', async () => {
  const chat = useChats()
  chat.attachment = { repository: 'current/project', number: 7 }
  chat.draft = '还没发的问题'
  const state = useQueryHistory()
  expect(invoke).not.toHaveBeenCalled()
  const record = { id: 'a', repository: 'other/repo', question: 'PR #42', status: 'succeeded' }
  const task = { ...record, events: [{ kind: 'tool_result' }] }
  invoke.mockResolvedValueOnce([record]).mockResolvedValueOnce(task)
  await state.load()
  await state.load(record.id)
  expect(state.selected.value).toEqual(task)
  state.back()
  expect(state.selected.value).toBeNull()
  expect(state.records.value).toEqual([record])
  expect(chat.draft).toBe('还没发的问题')
  expect(chat.attachment).toEqual({ repository: 'current/project', number: 7 })
  expect(invoke.mock.calls).toEqual([['query_history'], ['query_detail', { id: 'a' }]])
})

it('ignores late detail responses after returning to the list', async () => {
  const state = useQueryHistory()
  const task = Promise.withResolvers()
  invoke.mockReturnValueOnce(task.promise)
  const request = state.load('old')
  state.back()
  task.resolve({ id: 'old' })
  await request
  expect(state.selected.value).toBeNull()
  expect(state.loading.value).toBe(false)
  expect(state.id.value).toBe('')
})

it('keeps only the latest archive page and distinct task ids with whole-range totals', async () => {
  const state = useQueryHistory(true)
  const late = Promise.withResolvers()
  invoke.mockReturnValueOnce(late.promise)
  const stale = state.load()
  Object.assign(state.filters, { from: '2026-12-31', to: '2026-12-31', repository: 'demo/project' })
  const totals = { page: 2, total: 56, succeeded: 28, dispatches: 119, known: 56 }
  invoke.mockResolvedValueOnce({ ...totals, records: [summary, summary] })
  await state.load('', 2)
  late.resolve({ records: [], total: 0 })
  await stale
  expect(invoke.mock.calls[1][1].filters).toMatchObject({
    page: 2, repository: 'demo/project', start: new Date(2026, 11, 31).getTime(), end: new Date(2027, 0, 1).getTime(),
  })
  expect(state.records.value).toEqual([summary])
  expect(state.stats.value).toEqual(totals)
  invoke.mockResolvedValueOnce({ ...summary, events: [] })
  await state.load(summary.id)
  state.back()
  expect(state.stats.value.page).toBe(2)
  invoke.mockResolvedValueOnce({ ...totals, total: 57, records: [{ ...summary, id: 'new' }] })
  await state.load()
  expect(state.stats.value.total).toBe(57)
  expect(state.records.value[0].id).toBe('new')
})

it('discards a pending archive response on exit and rejects reversed dates locally', async () => {
  const state = useQueryHistory(true)
  const late = Promise.withResolvers()
  invoke.mockReturnValueOnce(late.promise)
  const stale = state.load()
  state.back()
  late.resolve({ records: [summary], total: 1 })
  await stale
  expect(state.records.value).toEqual([])
  expect(midnight('')).toBeNull()
  Object.assign(state.filters, { from: '2026-12-31', to: '2026-12-30' })
  await state.load()
  expect(state.error.value).toContain('开始日期')
  expect(invoke).toHaveBeenCalledTimes(1)
})

it('can retry a missing detail and refresh an interrupted task', async () => {
  const state = useQueryHistory()
  // 首次读详情失败后，刷新同一条记录还可能看到进程异常退出后的新终态。
  invoke.mockRejectedValueOnce('无法读取记录').mockResolvedValueOnce({ id: 'a', status: 'running' })
    .mockResolvedValueOnce({ id: 'a', status: 'interrupted' })
  await state.load('a')
  expect(state.error.value).toBe('无法读取记录')
  await state.load(state.id.value)
  expect(state.error.value).toBe('')
  expect(state.selected.value?.status).toBe('running')
  await state.load(state.id.value)
  expect(state.selected.value?.status).toBe('interrupted')
})

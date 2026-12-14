import { beforeEach, expect, it, vi } from 'vitest'
import { useQueryHistory } from '../src/useQueryHistory'
import { useChats } from '../src/useChats'

const invoke = vi.hoisted(() => vi.fn())
vi.mock('@tauri-apps/api/core', () => ({ invoke, Channel: class {} }))
beforeEach(() => invoke.mockReset())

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

import { beforeEach, expect, it, vi } from 'vitest'
import { nextTick, ref } from 'vue'
import { useWorkItems } from '../src/useWorkItems'

const invoke = vi.hoisted(() => vi.fn())
vi.mock('@tauri-apps/api/core', () => ({ invoke }))
beforeEach(() => invoke.mockReset())

const repo = 'demo/project'
const open = { number: 42, title: '更新文档', state: 'open' }
const merged = { number: 39, title: '修复分页', state: 'merged' }
const closed = { number: 17, title: '调整样式', state: 'closed' }

it('only loads Issues on demand and can continue past a page containing only PRs', async () => {
  const state = useWorkItems(ref(repo), 'issue')
  expect(invoke).not.toHaveBeenCalled()
  invoke.mockResolvedValueOnce({ items: [], more: true })
    .mockResolvedValueOnce({ items: [{ value: '81', label: '修复字号' }], more: false })
  await state.load()
  expect(state.hasMore.value).toBe(true)
  await state.load('more')
  expect(state.items.value).toEqual([{ number: 81, title: '修复字号' }])
  expect(await state.lookup(121)).toMatchObject({ number: 121 })
  expect(invoke.mock.calls).toEqual([1, 2].map(page => [
    'selection_options', { target: { repository: repo, kind: 'issue', value: '' }, page },
  ]))
})

it('loads the first page once and appends only unseen PR numbers', async () => {
  const state = useWorkItems(ref(repo), 'pr')
  const first = Promise.withResolvers()
  invoke.mockReturnValueOnce(first.promise)
    .mockResolvedValueOnce({ items: [{ ...merged }, closed], has_more: false })
  expect(invoke).not.toHaveBeenCalled()
  const pending = state.load()
  expect(state.loading.value).toBe(true)
  const duplicate = state.load()
  first.resolve({ items: [open, merged], has_more: true })
  await Promise.all([pending, duplicate])
  expect(state.loading.value).toBe(false)
  expect(state.hasMore.value).toBe(true)
  await state.load()
  await state.load('more')
  expect(state.items.value).toEqual([open, merged, closed])
  expect(state.hasMore.value).toBe(false)
  await state.load('more')
  expect(invoke.mock.calls).toEqual([
    ['list_pull_requests', { repository: repo, page: 1 }],
    ['list_pull_requests', { repository: repo, page: 2 }],
  ])
})

it('refreshes from page one and remembers a successful empty list', async () => {
  const state = useWorkItems(ref(repo), 'pr')
  invoke.mockResolvedValueOnce({ items: [open], has_more: true })
    .mockResolvedValueOnce({ items: [merged], has_more: false })
    .mockResolvedValueOnce({ items: [], has_more: false })
  await state.load()
  await state.load('more')
  await state.load('refresh')
  await state.load()
  expect(invoke).toHaveBeenCalledTimes(3)
  expect(invoke).toHaveBeenLastCalledWith('list_pull_requests', { repository: repo, page: 1 })
  expect(state.items.value).toEqual([])
  expect(state.hasMore.value).toBe(false)
})

it('never sends list or lookup requests without a valid repository', async () => {
  const state = useWorkItems(ref('missing-owner'), 'pr')
  await state.load()
  expect(await state.lookup(42)).toBeNull()
  expect(invoke).not.toHaveBeenCalled()
  expect(state.loading.value).toBe(false)
})

it('retries a failed page without skipping it or dropping earlier results', async () => {
  const state = useWorkItems(ref(repo), 'pr')
  invoke.mockResolvedValueOnce({ items: [open], has_more: true })
    .mockRejectedValueOnce('GitHub 暂不可用')
    .mockResolvedValueOnce({ items: [merged], has_more: false })
  await state.load()
  await state.load('more')
  expect(state.error.value).toBeTruthy()
  expect(state.loading.value).toBe(false)
  expect(state.items.value).toEqual([open])
  await state.load('more')
  expect(invoke).toHaveBeenLastCalledWith('list_pull_requests', { repository: repo, page: 2 })
  expect(state.error.value).toBe('')
  expect(state.items.value).toEqual([open, merged])
})

it.each(['success', 'failure'])('ignores a late page %s after switching repositories', async outcome => {
  const repository = ref(repo)
  const state = useWorkItems(repository, 'pr')
  const old = Promise.withResolvers()
  invoke.mockResolvedValueOnce({ items: [open], has_more: true })
    .mockReturnValueOnce(old.promise)
    .mockResolvedValueOnce({ items: [closed], has_more: false })
  await state.load()
  const pending = state.load('more')
  repository.value = 'other/project'
  await nextTick()
  expect(state.items.value).toEqual([])
  await state.load()
  expect(invoke).toHaveBeenLastCalledWith('list_pull_requests', { repository: 'other/project', page: 1 })
  if (outcome === 'failure') old.reject('旧仓库请求失败')
  else old.resolve({ items: [merged], has_more: true })
  await pending
  expect(state.items.value).toEqual([closed])
  expect(state.hasMore.value).toBe(false)
  expect(state.error.value).toBe('')
})

it('uses a loaded PR locally and looks up an unseen number on the backend', async () => {
  const state = useWorkItems(ref(repo), 'pr')
  invoke.mockResolvedValueOnce({ items: [open], has_more: true }).mockResolvedValueOnce(closed)
  await state.load()
  expect(await state.lookup(42)).toEqual(open)
  expect(await state.lookup(17)).toEqual(closed)
  expect(invoke.mock.calls).toEqual([
    ['list_pull_requests', { repository: repo, page: 1 }],
    ['get_pull_request', { repository: repo, number: 17 }],
  ])
})

it('clears a lookup error when the user retries successfully', async () => {
  const state = useWorkItems(ref(repo), 'pr')
  invoke.mockRejectedValueOnce('查询失败').mockResolvedValueOnce(merged)
  expect(await state.lookup(39)).toBeNull()
  expect(state.error.value).toBeTruthy()
  expect(await state.lookup(39)).toEqual(merged)
  expect(state.error.value).toBe('')
})

it('discards a lookup even after switching away and back to the same repository', async () => {
  const repository = ref(repo)
  const state = useWorkItems(repository, 'pr')
  const old = Promise.withResolvers()
  invoke.mockReturnValueOnce(old.promise)
  const pending = state.lookup(42)
  repository.value = 'other/project'
  // 分两次更新模拟真实切换，最终仓库名与发起请求时完全相同。
  await nextTick()
  repository.value = repo
  await nextTick()
  old.resolve(open)
  expect(await pending).toBeNull()
  expect(state.items.value).toEqual([])
  expect(state.error.value).toBe('')
})

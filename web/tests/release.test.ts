import { beforeEach, expect, it, vi } from 'vitest'
import { repositoryItem } from '../src/repositoryItem'
import { taskItems } from '../src/taskEvidence'
import { useQueries } from '../src/useQueries'
import { useChats } from '../src/useChats'
import type { Task, Progress } from '../src/query'

const invoke = vi.hoisted(() => vi.fn())
vi.mock('@tauri-apps/api/core', () => ({
  invoke,
  Channel: class {
    onmessage: (update: Progress) => void
    constructor(handler: (update: Progress) => void) { this.onmessage = handler }
  },
}))
beforeEach(() => invoke.mockReset())
const repository = 'owner/repo'
const target = { kind: 'range', repository, value: 'v2', valueKind: 'tag', base: 'v1', baseKind: 'tag' } as const
const base = { repository, source_url: 'https://github.com/owner/repo/releases', incomplete: false,
  meta: { page: 1, fetched_at: '2026-01-01T00:00:00Z' } }

it('routes a release range to the repository tools and keeps the two tags', async () => {
  const chat = useChats()
  chat.target = target
  chat.draft = '生成发布说明'
  invoke.mockResolvedValueOnce({ status: 'succeeded', detail: '完成' }).mockResolvedValueOnce([])
  await chat.send()
  expect(invoke.mock.calls[0]?.[0]).toBe('query_pr')
  expect(invoke.mock.calls[0]?.[1].target).toEqual(target)
})

it('shows release state, explicit links and omissions', () => {
  const row = { tag: 'v1', first: true, prerelease: true, sha: 'a'.repeat(40) }
  const releases = repositoryItem({ ...base, releases: [row] }, 3)
  expect(releases?.text).toContain('预发布 · 首次发布')
  const changes = { ...base, commits: [], pulls: [{ number: 3 }], issues: [{ number: 1, references: ['commit/abc'] }],
    total_commits: 1, excluded: ['未合并'], missing: ['缺失项'], incomplete: true }
  const result = repositoryItem(changes, 4)
  for (const text of ['PR #3', 'Issue #1', 'commit/abc', '未合并', '缺失项']) expect(result?.text).toContain(text)
  expect(repositoryItem({ ...changes, markdown: '# 新增' }, 5)?.label).toBe('发布说明草稿')
  expect(repositoryItem({ ...changes, source_url: 'https://other.invalid' }, 5)).toBeUndefined()
})

it('edits without approving, uses a fresh ticket and strips previews from step history', async () => {
  const state = useQueries()
  state.full.value = true
  const task = Promise.withResolvers()
  invoke.mockReturnValueOnce(task.promise).mockResolvedValue(undefined)
  const pending = state.submit('thread', { repository, target }, '创建远端草稿 v2')
  const { onProgress, full } = invoke.mock.calls[0][1]
  expect(full).toBe(true)
  function ask(ticket: number, content: string) {
    onProgress.onmessage({ kind: 'awaiting_confirmation', budget: {
      ticket, tool: 'create_release', milliseconds: 60000, write: { editable: true, content },
    } })
  }
  ask(1, '初稿')
  await state.decide(true, undefined, '不能同时编辑并批准')
  await state.decide(false, undefined, '  ')
  expect(invoke).toHaveBeenCalledTimes(1)
  await state.decide(false, undefined, '最终稿')
  await state.decide(true)
  expect(invoke).toHaveBeenLastCalledWith('decide_query', { ticket: 1, approve: false, number: undefined, edit: '最终稿' })
  ask(2, '最终稿')
  await state.decide(true)
  expect(invoke).toHaveBeenLastCalledWith('decide_query', { ticket: 2, approve: true, number: undefined })
  expect(JSON.stringify(state.steps.value)).not.toContain('稿')
  task.resolve({ status: 'succeeded' })
  await pending
})

it('only shows a verified release receipt with matching dispatch', () => {
  const audit = { name: 'create_release', target: repository + '@v2', tag: 'v2', create_tag: true, id: 'local', repository, visibility: 'draft', sha: 'a'.repeat(40) }
  const task = { repository, status: 'succeeded', events: [
    { kind: 'write_dispatched', payload: audit },
    { kind: 'evidence', payload: { ...audit, type: 'receipt', status: 'succeeded', release_id: 5, tag_created: false, url: base.source_url + '/tag/untagged-1' } },
  ] } as unknown as Task
  expect(taskItems(task)[0]?.text).toContain('远端草稿')
  expect(taskItems({ ...task, needs_receipt: true })).toEqual([])
  expect(taskItems({ ...task, events: task.events.slice(1) })).toEqual([])
})

it.each(['published', 'prerelease'])('rejects mismatched public receipts for %s', visibility => {
  const audit = { name: 'create_release', target: repository + '@v2', tag: 'v2', create_tag: true, id: 'local', repository, visibility, sha: 'a'.repeat(40) }
  const items = (change = {}) => taskItems({ repository, status: 'succeeded', events: [
    { kind: 'write_dispatched', payload: audit },
    { kind: 'evidence', payload: { ...audit, type: 'receipt', status: 'succeeded', release_id: 5, tag_created: true,
      url: base.source_url + '/tag/v2', ...change } },
  ] } as unknown as Task)
  expect(items()[0]?.text).toContain(visibility === 'published' ? '正式发布' : '预发布')
  for (const suffix of ['V2', 'v1', 'untagged-1', 'v2?x', '%xx']) {
    expect(items({ url: base.source_url + '/tag/' + suffix })).toEqual([])
  }
  for (const change of [{ release_id: 0 }, { tag_created: false }, { sha: 'b'.repeat(40) }, { visibility: 'draft' }]) {
    expect(items(change)).toEqual([])
  }
})

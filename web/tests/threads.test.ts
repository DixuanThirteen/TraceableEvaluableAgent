import { beforeEach, expect, it, vi } from 'vitest'
import { hasRecentEvidence, matches, targetLabel, turnMode, type Thread, type Turn } from '../src/threads'
import { useChats } from '../src/useChats'

const invoke = vi.hoisted(() => vi.fn())
vi.mock('@tauri-apps/api/core', () => ({ invoke, Channel: class {} }))
beforeEach(() => invoke.mockReset())

const row: Thread = {
  id: 'current', title: '讨论', repositories: ['Demo/Code'], facets: ['chat:succeeded', 'repo:failed'],
  updated_at: '', archived: false, pinned: false, turns: 1, hit: false,
}
const turn: Turn = {
  prompt: '概况？', answer: '原结论', task: {
    id: 'old', repository: 'Demo/Code', question: 'PR #9 · 概况？', status: 'succeeded',
    detail: '原结论', elapsed_ms: 2, started_at: '',
    events: [
      { kind: 'validated', payload: { pr_number: 9 }, elapsed_ms: 1 },
      { kind: 'tool_result', payload: {}, elapsed_ms: 2 },
    ],
  },
}
async function opened() {
  const chat = useChats()
  invoke.mockResolvedValueOnce([row]).mockResolvedValueOnce([turn])
  await chat.refresh()
  await chat.open(row.id)
  invoke.mockClear()
  return chat
}

it('matches combined module and status on the same turn, and supports answer hits', () => {
  expect(matches(row, 'demo', 'Demo/Code', 'repo', 'failed')).toBe(true)
  expect(matches(row, '', '', 'repo', 'succeeded')).toBe(false)
  expect(matches(row, 'other', '', '', '')).toBe(false)
  expect(matches({ ...row, hit: true }, 'other', '', '', '')).toBe(true)
})

it('distinguishes live tasks, recent evidence, and ordinary messages', () => {
  expect(turnMode([turn], 0)).toBe('实时查询')
  expect(hasRecentEvidence([turn])).toBe(true)
  expect(hasRecentEvidence([turn], 13)).toBe(false)
  expect(hasRecentEvidence([{ ...turn, task: { ...turn.task!, status: 'failed' } }])).toBe(false)
})

it('uses sent evidence for both new and replayed answers, without guessing for legacy replies', () => {
  const answer: Turn = { prompt: '继续', answer: 'ok', task: null }
  const execution = { model: 'mock', thinking: 'default' as const, calls: [] }
  for (const ids of [[], ['old'], ['first', 'old']]) {
    const rows = [turn, { ...answer, execution: { ...execution, evidenceTaskIds: ids } }]
    const expected = ids.length ? '基于已有证据追问' : '普通问答'
    expect(turnMode(rows, 1)).toBe(expected)
    expect(turnMode(JSON.parse(JSON.stringify(rows)), 1)).toBe(expected)
  }
  expect(turnMode([turn, answer], 1)).toContain('证据使用情况未知')
  expect(turnMode([turn, { ...answer, execution }], 1)).toContain('证据使用情况未知')
  expect(turnMode([answer], 0)).toBe('普通问答')
})

it('forks on a repository change, preserving the old draft, position and PR', async () => {
  const chat = await opened()
  expect(chat.willFork('demo/CODE')).toBe(false)
  chat.draft = '未发出'
  chat.attachment = { repository: 'Demo/Code', number: 9 }
  chat.positions.set(row.id, 220)
  const selected = { repository: 'demo/other', kind: 'issue' as const, value: '5' }
  invoke.mockResolvedValueOnce(selected).mockResolvedValueOnce([row])
  await chat.bind(selected)
  expect(chat.id).not.toBe(row.id)
  expect(chat.turns).toEqual([])
  expect(chat.repository).toBe('demo/other')
  expect(chat.draft).toBe('')
  expect(chat.target).toEqual(selected)
  expect(chat.attachment).toBeNull()
  invoke.mockResolvedValueOnce([turn])
  await chat.open(row.id)
  expect(chat.draft).toBe('未发出')
  expect(chat.attachment?.number).toBe(9)
  expect(chat.positions.get(chat.id)).toBe(220)
  expect(chat.target).toBeNull()
})

it('keeps the original chat if a new binding fails', async () => {
  const chat = await opened()
  chat.draft = 'test'
  invoke.mockRejectedValueOnce('inaccessible')
  await expect(chat.bind({ repository: 'demo/other', kind: 'repository', value: '' })).rejects.toBe('inaccessible')
  expect(chat.id).toBe(row.id)
  expect(chat.draft).toBe('test')
  expect(chat.turns).toEqual([turn])
  expect(chat.busy).toBe(false)
})

it('rechecks a branch at submission and keeps the returned SHA', async () => {
  const chat = await opened()
  const target = { kind: 'branch' as const, value: 'main', repository: 'Demo/Code' }
  invoke.mockResolvedValueOnce({ ...target, sha: 'old' }).mockResolvedValueOnce([row])
  await chat.bind(target)
  expect(chat.id).toBe(row.id)
  chat.draft = '说明'
  invoke.mockResolvedValueOnce({ ...turn.task, detail: 'ok', target: { ...target, sha: 'b'.repeat(40) } }).mockResolvedValueOnce([row])
  await chat.send()
  expect(invoke.mock.calls[2][0]).toBe('query_pr')
  expect(invoke.mock.calls[2][1].target).toEqual(target)
  expect(targetLabel(chat.turns[1].task!.target!, true)).toContain('main · ' + 'b'.repeat(40))
  expect(chat.target).toBeNull()
})

it('retains typed endpoints through a draft switch and sends names without cached hashes', async () => {
  const chat = await opened()
  const target = { repository: 'Demo/Code', kind: 'range', base: 'release', baseKind: 'tag',
    value: 'release', valueKind: 'branch' } as const
  const selection = { ...target, base_sha: 'a'.repeat(40), sha: 'b'.repeat(40) }
  invoke.mockResolvedValueOnce(selection).mockResolvedValueOnce([row])
  await chat.bind(target)
  chat.draft = 'test'
  await chat.open()
  invoke.mockResolvedValueOnce([turn])
  await chat.open(row.id)
  expect(chat.target).toEqual(selection)
  const updated = { ...selection, sha: 'c'.repeat(40) }
  invoke.mockResolvedValueOnce({ answer: 'ok', target: updated }).mockResolvedValueOnce([row])
  await chat.send()
  expect(invoke.mock.calls.at(-2)?.[1].target).toStrictEqual(target)
  expect(targetLabel(chat.turns[1].target!, true)).toContain('标签 release → 分支 release')
  expect(chat.turns[1].target).toEqual(updated)
  expect(targetLabel({ kind: 'file', repository: 'a/b', value: 'a', base: 'main' })).toContain('a @ main')
})

it('queries dependency changes with both typed revisions and no stale SHA', async () => {
  const chat = await opened()
  const target = { repository: 'Demo/Code', kind: 'range', base: 'release', baseKind: 'tag',
    value: 'release', valueKind: 'branch' } as const
  const snapshot = { ...target, base_sha: 'a'.repeat(40), sha: 'b'.repeat(40) }
  invoke.mockResolvedValueOnce(snapshot).mockResolvedValueOnce([row])
  await chat.bind(target)
  chat.draft = '比较 web/package.json 依赖变化'
  invoke.mockResolvedValueOnce({ ...turn.task, target: snapshot }).mockResolvedValueOnce([row])
  await chat.send()
  expect(invoke.mock.calls[2][0]).toBe('query_pr')
  expect(invoke.mock.calls[2][1].target).toStrictEqual(target)
  expect(chat.turns[1].task!.target).toEqual(snapshot)
})

it('creates a new task immediately and preserves a separate unsent question', async () => {
  const chat = await opened()
  chat.draft = '还没写完'
  const task = { ...turn.task, id: 'new', parent_id: 'old', detail: '更新' }
  invoke.mockResolvedValueOnce(task).mockResolvedValueOnce([row])
  await chat.requery(turn)
  expect(invoke).toHaveBeenCalledWith('query_pr', expect.objectContaining({
    threadId: row.id, prNumber: 9, parentId: 'old', question: turn.prompt,
  }))
  expect(chat.turns.map(t => t.answer)).toEqual(['原结论', '更新'])
  expect(chat.turns[1].task?.parent_id).toBe('old')
  expect(chat.draft).toBe('还没写完')
  expect(chat.attachment).toBeNull()
})

it('drops the old task link when editing a failed requery', async () => {
  const chat = await opened()
  invoke.mockRejectedValueOnce('offline')
  await chat.requery(turn)
  expect(chat.attachment?.parentId).toBe('old')
  chat.editDraft('另一个问题')
  expect(chat.attachment).toEqual({ repository: 'Demo/Code', number: 9 })
})

it('recovers a first unsent draft after starting a new chat', async () => {
  const chat = useChats()
  chat.draft = '第一份草稿'
  await chat.open()
  expect(chat.draft).toBe('')
  await chat.open(chat.unsent[0].id)
  expect(chat.draft).toBe('第一份草稿')
  expect(chat.unsent).toHaveLength(0)
  expect(invoke).not.toHaveBeenCalled()
})

it('clears the deleted conversation only after the server succeeds', async () => {
  const chat = await opened()
  chat.positions.set(row.id, 0)
  invoke.mockRejectedValueOnce('failed')
  await expect(chat.change(row, 'delete', true)).rejects.toBe('failed')
  expect(chat.turns).toHaveLength(1)
  invoke.mockResolvedValueOnce(true).mockResolvedValueOnce([])
  await chat.change(row, 'delete', true)
  expect(chat.id).toBe('')
  expect(chat.positions.has(row.id)).toBe(false)
  expect(chat.turns).toHaveLength(0)
})

it.each([
  ['issue', '12038', '这个Issue做了什么'],
  ['commit', '7fd1a60', '改动了哪些文件？'],
  ['file', 'README', '谁修改过？'],
  ['tag', 'v1', '提交说明？'],
  ['repository', '', '搜一下未解决的问题'],
] as const)('submits the %s attachment as a real query and rechecks it on requery', async (kind, value, prompt) => {
  const chat = await opened()
  const selection = { repository: 'Demo/Code', kind, value, ...(kind === 'file' ? { base: 'master', baseKind: 'branch' as const } : {}) }
  const target = { ...selection, ...(['commit', 'file', 'tag'].includes(kind) ? { sha: 'a'.repeat(40) } : {}) }
  const task = { ...turn.task!, target, events: [{ kind: 'validated', payload: { target }, elapsed_ms: 1 }] }
  invoke.mockResolvedValueOnce(target).mockResolvedValueOnce([row])
  await chat.bind(selection)
  chat.draft = prompt
  chat.confirmTools = true
  expect(chat.withTools).toBe(true)
  invoke.mockResolvedValueOnce(task).mockResolvedValueOnce([row])
  await chat.send()
  const args = { question: prompt, repository: selection.repository, target: selection, confirmTools: true }
  expect(invoke.mock.calls[2][0]).toBe('query_pr')
  expect(invoke.mock.calls[2][1]).toMatchObject(args)
  expect(invoke.mock.calls[2][1].target).not.toHaveProperty('sha')
  expect(invoke.mock.calls[2][1]).not.toHaveProperty('prNumber')
  expect(chat.turns[1].task?.target).toEqual(target)
  expect(chat.target).toBeNull()
  chat.draft = '保留这份草稿'
  invoke.mockResolvedValueOnce({ ...task, id: 'next' }).mockResolvedValueOnce([row])
  await chat.requery(chat.turns[1])
  expect(invoke.mock.calls[4][1]).toMatchObject({ ...args, parentId: 'old' })
  expect(chat.draft).toBe('保留这份草稿')
})

it.each(['查找开放的 Issue', 'PR #42 合并了吗', 'Issue 12038 做了什么', '提交 7fd1a60 改了什么', 'main 上 README 的提交历史'])('routes a fresh request in a bound chat to the repository tools: %s', async prompt => {
  const chat = await opened()
  chat.draft = prompt
  invoke.mockResolvedValueOnce(turn.task).mockResolvedValueOnce([row])
  await chat.send()
  expect(invoke).toHaveBeenCalledWith('query_pr', expect.objectContaining({
    target: { repository: 'Demo/Code', kind: 'repository', value: '' }, question: prompt,
  }))
  chat.draft = '刚才的 Issue #12038 内容呢？'
  invoke.mockResolvedValueOnce({ answer: 'ok' }).mockResolvedValueOnce([row])
  await chat.send()
  expect(invoke.mock.calls.at(-2)?.[0]).toBe('ask_llm')
})

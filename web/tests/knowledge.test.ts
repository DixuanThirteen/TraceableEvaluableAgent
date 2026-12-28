import { expect, it } from 'vitest'
import { repositoryItem } from '../src/repositoryItem'
import { taskItems } from '../src/taskEvidence'
import { useChats } from '../src/useChats'
import type { Task } from '../src/query'

const repository = 'owner/repo'
const sha = 'a'.repeat(40)
const base = { repository, sha, source_url: 'https://github.com/owner/repo/tree/' + sha,
  incomplete: true, meta: { page: 1, fetched_at: '2026-01-01T00:00:00Z' } }

it.each(['如何启动项目、运行测试和定位入口？', '读取 README.md 第 3 行', '发送消息到 desktop', '创建提醒 desktop', '取消提醒 desktop'])('routes %s through the bound repository', prompt => {
  const chat = useChats()
  chat.id = 'thread'
  chat.threads = [{ id: 'thread', title: '', updated_at: '', turns: 0, repositories: [repository], archived: false, pinned: false, facets: [], hit: false }]
  chat.draft = prompt
  expect(chat.withTools).toBe(true)
})

it('shows scope, skipped reasons, line ranges and numbered source', () => {
  const match = { path: 'README.md', section: 'Usage', start_line: 5, end_line: 6, text: 'npm start', source_url: base.source_url }
  const row = repositoryItem({ ...base, scope: 'docs', matches: [match], eligible: 2, scanned: [{ path: match.path, lines: 9 }],
    excluded: 1, skipped: [{ path: 'docs/big.md', reason: '超过限制' }] }, 4)
  expect(row?.incomplete).toBe(true)
  for (const s of ['Usage', sha, 'L5–L6', 'npm start', 'docs/big.md', '超过限制']) expect(row?.text).toContain(s)
  expect(repositoryItem({ ...base, path: 'main.ts', lines: [{ number: 9, text: 'run()' }] }, 8)?.text).toContain('9  run()')
})

it('links a notification to its confirmed source and keeps channel acceptance distinct', () => {
  const audit = { id: 'op', name: 'send_message', source_task: 'task', repository, target: 'team' }
  const task = { repository, id: 'task', status: 'succeeded', events: [
    { kind: 'write_dispatched', payload: audit },
    { kind: 'evidence', payload: { ...audit, type: 'receipt', delivery: 'accepted', status: 'succeeded', message_id: 'a'.repeat(32), service_receipt: 'Feishu code=0' } },
  ] } as unknown as Task
  expect(taskItems(task)[0]?.text).toContain('接收情况待核实')
  expect(taskItems({ ...task, needs_receipt: true })).toEqual([])
  expect(taskItems({ ...task, events: task.events.slice(1) })).toEqual([])
})

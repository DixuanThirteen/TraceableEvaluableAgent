import { beforeEach, expect, it, vi } from 'vitest'
import { useChats } from '../src/useChats'
import { useQueries } from '../src/useQueries'
import { repositoryItem } from '../src/repositoryItem'
import { evidenceFor, taskState, type Task } from '../src/query'
import { taskItems } from '../src/taskEvidence'

const invoke = vi.hoisted(() => vi.fn())
vi.mock('@tauri-apps/api/core', () => ({ invoke, Channel: class {} }))
beforeEach(() => invoke.mockReset())
const repository = 'owner/repo'
const target = { repository, kind: 'run' as const, value: '12345678901', sha: 'a'.repeat(40) }
const source_url = 'https://github.com/owner/repo/actions/runs/12345678901/attempts/2'
const common = { repository, source_url, incomplete: false, meta: { page: 1, fetched_at: '2026-01-01T00:00:00Z' } }
const run = { run_id: 12345678901, attempt: 2, conclusion: 'failure', sha: target.sha, workflow: 'Build' }

it('routes the selected run to tools while keeping resolution in the desktop shell', async () => {
  const chat = useChats()
  chat.target = target
  chat.full = true
  chat.draft = '定位失败步骤'
  expect(chat.withTools).toBe(true)
  invoke.mockRejectedValueOnce('stop')
  await chat.send()
  expect(invoke.mock.calls[0][0]).toBe('query_pr')
  expect(invoke.mock.calls[0][1]).toMatchObject({ full: true, target: { repository, kind: 'run', value: target.value } })
  expect(invoke.mock.calls[0][1].target).not.toHaveProperty('sha')
})

it('uses repository tools for failed checks without the CI acronym', async () => {
  const chat = useChats()
  invoke.mockResolvedValueOnce([{ prompt: 'earlier', answer: 'ok', task: { repository } }])
  await chat.open('existing')
  chat.draft = '这个仓库最近的检查为什么失败？'
  expect(chat.withTools).toBe(true)
  chat.draft = '不要联网，只看刚才的失败检查'
  expect(chat.withTools).toBe(false)
})

it('keeps replay read-only even in full mode', async () => {
  const q = useQueries()
  q.full.value = true
  await q.submit('one', { repository, target, parentId: 'original' }, '重跑')
  expect(invoke.mock.calls[0][1]).not.toHaveProperty('full')
})

it('shows attempts, step timings, annotations, skip and cancellation separately', () => {
  const item = repositoryItem({ ...common, run, jobs: [
    { job_id: 42, name: 'unit', conclusion: 'failure', steps: [{ number: 2, name: 'test', seconds: 12, conclusion: 'failure' }],
      annotations: [{ level: 'error', message: 'expected 200', path: 'test.ts', line: 4 }] },
    { job_id: 43, name: 'publish', conclusion: 'skipped' },
    { job_id: 44, name: 'build', conclusion: 'cancelled' },
  ] }, 2)
  for (const text of ['第 2 次尝试', 'test · 失败 · 12 秒', 'test.ts:4', '跳过', '取消', target.sha]) expect(item?.text).toContain(text)
})

it('distinguishes unavailable logs from a redacted excerpt', () => {
  for (const [status, message] of Object.entries({ forbidden: '无权', expired: '已过期', empty: '没有日志' })) {
    expect(repositoryItem({ ...common, log: { status, lines: [] } }, 1)?.text).toContain(message)
  }
  expect(repositoryItem({ ...common, log: { status: 'available', lines: [{ line: 75, text: '[REDACTED]' }] } }, 1)?.text).toContain('L75  [REDACTED]')
})

it('does not present acceptance as a successful workflow', () => {
  const audit = { repository, id: 'op', target: source_url, name: 'rerun_job' }
  const task = { status: 'succeeded', repository, target, events: [
    { kind: 'validated', payload: { target } },
    { kind: 'tool_result', payload: { ...common, run, jobs: [] } },
    { kind: 'write_dispatched', payload: audit },
    { kind: 'evidence', payload: { ...audit, type: 'receipt', status: 'accepted' } },
    { kind: 'rerun_accepted', payload: {} },
    { kind: 'rerun_running', payload: {} },
  ] } as Task
  expect(taskItems(task)[0].text).toContain('已受理')
  expect(taskState(task).label).toBe('重跑中')
  expect(evidenceFor(task).invalid).toBe(false)
  task.needs_receipt = true
  expect(taskItems(task)).toEqual([])
})

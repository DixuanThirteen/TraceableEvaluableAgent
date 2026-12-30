import { expect, it } from 'vitest'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import ExecutionPath from '../src/components/ExecutionPath.vue'
import QueryResult from '../src/components/QueryResult.vue'
import { elapsedLabel, executionPath } from '../src/executionPath'
import type { QueryEvent, Task } from '../src/query'

function event(kind: string, payload: QueryEvent['payload'] = {}): QueryEvent {
  return { kind, payload, elapsed_ms: 5 }
}

it('shows live steps in arrival order without rendering approval credentials or write content', async () => {
  const budget = { step: 2, remaining: 2, limit: 2, milliseconds: 5000, tool: 'get_issue', ticket: 123456,
    write: { content: 'private content', target: 'repo', impact: '', reason: '' } }
  const html = await renderToString(h(ExecutionPath, {
    target: 'Issue 12038', steps: [
      { task_id: 'run', kind: 'validated' }, { task_id: 'run', kind: 'awaiting_confirmation', budget },
    ],
  }))
  expect(html.match(/aria-expanded="true"/g)).toHaveLength(2)
  expect(html).toMatch(/已核对 Issue 12038.*等待确认.*get_issue/s)
  expect(html).not.toMatch(/private content|123456/)
})

it('preserves original indexes and counts dispatched tools once, including failed calls', () => {
  const events = [
    event('validated'), event('model_request', { messages: ['prompt'] }),
    event('model_reply', { reasoning_content: 'private', tool_calls: [{}] }),
    event('tool_request', { name: 'get_issue' }), event('tool_result', { issue: {} }),
    event('model_request'), event('tool_request', { name: 'get_commit' }), event('error', { message: 'failed' }),
  ]
  const { rows, calls } = executionPath(events)
  expect(calls).toBe(2)
  expect(rows.filter(row => row.group === 'tools').map(row => row.index)).toEqual([3, 4, 6, 7])
  expect(rows[3].label).toBe('读取 Issue 详情')
  expect(rows[4].detail).toEqual({ issue: {} })
  expect(rows[5].label).toContain('结合查询结果')
  expect(rows[7].detail).toEqual({ message: 'failed' })
  expect(JSON.stringify(rows)).not.toMatch(/prompt|private/)
})

it('separates denied calls, write receipts, model errors and older result-only histories', () => {
  expect(executionPath([event('awaiting_confirmation'), event('declined')]).calls).toBe(0)
  expect(executionPath([event('write_dispatched'), event('evidence')]).calls).toBe(1)
  expect(executionPath([event('tool_result')]).calls).toBe(1)
  expect(executionPath([event('model_request'), event('error')]).rows[1].group).toBe('thought')
})

it('collapses both paths above a replayed answer, without an empty results tab bar', async () => {
  const task: Task = { id: 'test', repository: 'owner/repo', status: 'succeeded', started_at: '',
    detail: '回答内容', question: '查询', elapsed_ms: 310000,
    events: [event('validated'), event('tool_request', { name: 'get_issue' })] }
  const html = await renderToString(h(QueryResult, { task, replay: true }))
  expect(html).toMatch(/用时 5 分 10 秒.*思考路径.*工具调用 1.*回答内容/s)
  expect(html.match(/aria-expanded="false"/g)).toHaveLength(2)
  expect(html).not.toMatch(/执行记录|查询详情|步骤、工具或错误|get_issue/)
  expect(elapsedLabel(null)).toBe('耗时未知')
})

it('counts overlapping reads and retries by dispatch', () => {
  const steps = [event('tool_request'), event('tool_request'), event('tool_result'), event('tool_result')]
  expect(executionPath(steps).calls).toBe(2)
  steps.splice(2, 0, event('read_retry'), event('tool_request'))
  expect(executionPath(steps).calls).toBe(3)
})

it('shows partial coverage and never infers ranking from dispatch order', async () => {
  const task: Task = { id: 'test', repository: 'owner/repo', status: 'succeeded', started_at: '',
    detail: '完成', question: '查询', elapsed_ms: 2000, events: [event('validated')],
    audit: { available: true, remaining: 5, attempts: 3, dispatches: 3, http: 4, http_coverage: [3, 3],
      ranking: ['get_commit'], ranking_status: 'mismatch', active_ms: 2000, wall_ms: 5000, wait_ms: 3000,
      usage: { requests: 3, known: {total: 1520}, coverage: {cost: [0, 3], total: [2, 3]} } } }
  const html = await renderToString(h(QueryResult, { task, replay: true }))
  expect(html).toMatch(/工具尝试 3.*派发 3.*剩余 5.*HTTP 请求 4.*5000.*2000.*3000.*1520.*2\/3.*0\/3.*无可核实排名/s)
  expect(html).not.toContain('get_commit')
})

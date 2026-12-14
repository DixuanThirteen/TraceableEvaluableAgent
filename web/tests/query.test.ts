import { describe, expect, it } from 'vitest'
import {
  duration, eventLabel, evidenceFor, fileLabel, formatTime, statusLabel, validPrNumber, validRepository,
  type QueryEvent, type Task,
} from '../src/query'

const task: Task = {
  id: 'task-1', repository: 'owner/project', question: 'PR #42 改了哪些文件？',
  started_at: '2026-12-13T12:00:00Z', status: 'succeeded', elapsed_ms: 1250,
  detail: '模型生成的摘要', events: [],
}
const validated: QueryEvent = { kind: 'validated', elapsed_ms: 1, payload: { pr_number: 42 } }
const evidence = {
  repository: task.repository,
  pr_number: 42,
  source_url: 'https://github.com/owner/project/pull/42',
  incomplete: true,
  files: [{ filename: '新文件.md', previous_filename: '旧文件.md', status: 'renamed' }],
}

function result(overrides: Record<string, unknown> = {}): QueryEvent {
  return { kind: 'tool_result', elapsed_ms: 500, payload: { ...evidence, ...overrides } }
}

describe('PR selection', () => {
  it('accepts GitHub names and numbers at their limits', () => {
    expect(validRepository('octo-cat/hello.world')).toBe(true)
    expect(validRepository('A1/.github')).toBe(true)
    expect(validRepository('a'.repeat(39) + '/' + '_'.repeat(100))).toBe(true)
    expect(validPrNumber(1)).toBe(true)
    expect(validPrNumber(2_147_483_647)).toBe(true)
  })

  it.each([
    '', 'owner', '/repo', 'owner/', 'a/.', 'a/..', 'a/../r', '-a/r', 'a-/r', 'a--b/r',
    'a'.repeat(40) + '/r', 'a/' + 'r'.repeat(101), 'a/r%2Fescape', 'a/r?q', 'a/r#42',
    'a/r\n', 'https://github.com/a/r',
  ])('rejects invalid repository %j', input => {
    expect(validRepository(input)).toBe(false)
  })

  it.each([null, '7', 0, -1, 1.5, 2_147_483_648])('rejects invalid PR number %j', input => {
    expect(validPrNumber(input)).toBe(false)
  })
})

describe('evidenceFor', () => {
  it('keeps the partial flag, original paths and GitHub source from the tool', () => {
    expect(evidenceFor({ ...task, events: [validated, result()] })).toEqual(evidence)
    expect(fileLabel.renamed).toBe('重命名')
  })

  it('uses only the latest result, including a complete empty list', () => {
    const latest = { incomplete: false, files: [] }
    const events = [validated, result(), result(latest)]
    expect(evidenceFor({ ...task, events })).toEqual({ ...evidence, ...latest })
  })

  it('does not present a model reply or an unvalidated result as evidence', () => {
    const reply = { kind: 'model_reply', elapsed_ms: 5, payload: evidence }
    expect(evidenceFor({ ...task, events: [validated, reply] })).toBeNull()
    expect(evidenceFor({ ...task, events: [result()] })).toBeNull()
  })

  it('keeps the evidence when the final model request fails', () => {
    const error = { kind: 'error', elapsed_ms: 100, payload: { message: '模型服务不可用' } }
    const events = [validated, result(), error]
    expect(evidenceFor({ ...task, status: 'failed', events })).toEqual(evidence)
  })

  it.each([
    { source_url: 'https://example.org/owner/project/pull/42' },
    { repository: 'other/project', source_url: 'https://github.com/other/project/pull/42' },
    { pr_number: 43, source_url: 'https://github.com/owner/project/pull/43' },
    { pr_number: '42' },
    { incomplete: 'false' },
    { files: [{ filename: 7, status: 'modified' }] },
    { files: [{ filename: 'new.md', status: 'renamed' }] },
    { files: [{ filename: 'new.md', status: 'renamed', previous_filename: 1 }] },
  ])('rejects an invalid latest result without falling back to stale data (%j)', invalid => {
    const events = [validated, result(), result(invalid)]
    expect(evidenceFor({ ...task, events })).toBeNull()
  })
})

describe('history display', () => {
  it('distinguishes running, successful and unsuccessful tasks', () => {
    expect(statusLabel).toEqual({
      running: '执行中', succeeded: '成功', failed: '失败',
      timeout: '已超时', cancelled: '已取消', interrupted: '已中断',
    })
    expect(eventLabel.tool_result).toBe('获取文件列表')
  })

  it('distinguishes unknown duration from zero and switches units at one second', () => {
    expect(duration(null)).toBe('耗时未知')
    expect(duration(0)).toBe('0 ms')
    expect(duration(999)).toBe('999 ms')
    expect(duration(1000)).toBe('1.00 s')
    expect(duration(1234)).toBe('1.23 s')
  })

  it('converts UTC to local time and adds the year in the full timestamp', () => {
    const utc = new Date(2026, 11, 14, 13, 37).toISOString()
    expect(formatTime(utc)).toContain('13:37')
    expect(formatTime(utc)).not.toContain('2026')
    expect(formatTime(utc, true)).toContain('2026')
  })
})

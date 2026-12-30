import { factsFor } from '../src/taskEvidence'
import { describe, expect, it } from 'vitest'
import {
  duration, eventLabel, evidenceFor, fileLabel, formatTime, statusLabel, validatedNumber, validPrNumber,
  validRepository, parsePrReference, type PullComment, type PullOverview, type QueryEvent, type Task,
} from '../src/query'

const task: Task = {
  id: 'task-1', repository: 'owner/project', question: 'PR #42 改了哪些文件？',
  started_at: '2026-12-13T12:00:00Z', status: 'succeeded', elapsed_ms: 1250,
  detail: '模型生成的摘要', events: [],
}
// 保留只有编号的旧版事件样本，避免新字段校验阻断已有历史的回放。
const validated: QueryEvent = { kind: 'validated', elapsed_ms: 1, payload: { pr_number: 42 } }
const source = {
  repository: task.repository,
  pr_number: 42,
  source_url: 'https://github.com/owner/project/pull/42',
  incomplete: true,
}
const files = [{ filename: '新文件.md', previous_filename: '旧文件.md', status: 'renamed' }]
const overview: PullOverview = {
  title: '修正文件路径', body: '描述', author: 'alice', state: 'merged', draft: false,
  head_ref: 'fix/paths', head_repo: 'alice/fork', base_ref: 'main', base_repo: task.repository,
  created_at: task.started_at, updated_at: task.started_at, merged_by: 'bob', merged_at: task.started_at,
  commits: 2, changed_files: 1, additions: 10, deletions: 5, comments: 1,
}
const comment: PullComment = {
  id: 4_500_000_000, author: 'alice', body: '<b>普通文本</b>',
  created_at: task.started_at, updated_at: task.started_at,
  source_url: source.source_url + '#issuecomment-4500000000',
}

function tool(payload: Record<string, unknown>): QueryEvent {
  return { kind: 'tool_result', elapsed_ms: 500, payload: { ...source, ...payload } }
}

function result(overrides: Record<string, unknown> = {}): QueryEvent {
  return tool({ files, ...overrides })
}

describe('PR selection', () => {
  it.each([
    ' https://github.com/A-1/Project/pull/42 ', 'A-1/Project#42',
    'https://github.com/A-1/Project/pull/42/files?diff=split',
    'https://github.com/A-1/Project/pull/42#issuecomment-7',
  ])('parses a pasted reference without using the URL as a network target (%s)', text => {
    expect(parsePrReference(text)).toEqual({ repository: 'A-1/Project', number: 42 })
  })

  it.each([
    'owner/repo', 'a/b#0', 'a/b#2147483648', 'a/..#9', 'a/b#12#3',
    'https://github.com.evil.com/a/b/pull/42', 'https://github.com/a/b/issues/42',
    'https://github.com/a/b/pull/42/other', 'https://github.com/a/b/pull/1.5',
  ])('leaves unmatched text to the regular repository field (%s)', text => {
    expect(parsePrReference(text)).toBeNull()
  })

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
  it('retains separate sources for reviews and inline comments with the same ID', () => {
    const meta = { fetched_at: task.started_at, version: '0.2.0', page: 1, next_page: null }
    const review = tool({ meta: { ...meta, scope: 'reviews' }, comments: [{ ...comment, scope: 'reviews', state: 'APPROVED',
      source_url: source.source_url + '#pullrequestreview-' + comment.id }] })
    const inline = tool({ meta: { ...meta, scope: 'inline' }, comments: [{ ...comment, scope: 'inline', path: 'a', line: 1, original_line: null,
      source_url: source.source_url + '#discussion_r' + comment.id }] })
    const saved = { ...task, events: [validated, review, review, inline] }
    const evidence = evidenceFor(saved)
    expect(evidence.comments?.data.map(c => c.scope)).toEqual(['reviews', 'inline'])
    expect(factsFor(saved, evidence).map(f => [f.label, f.step])).toEqual([['评审', 2], ['行内讨论', 3]])
  })

  it('checks versioned PR evidence and scoped GitHub anchors', () => {
    const meta = { fetched_at: task.started_at, version: '0.2.0', page: 1, next_page: null }
    const inline = { ...comment, scope: 'inline', path: 'src/file', line: null, original_line: 3,
      source_url: source.source_url + '#discussion_r' + comment.id }
    const events = [
      validated,
      tool({ meta, overview: { ...overview, head_sha: 'a'.repeat(40), base_sha: 'b'.repeat(40) } }),
      tool({ meta: { ...meta, directories: { '.': 1 } }, files: [{ ...files[0], additions: 1, deletions: 0, patch: '+文', patch_truncated: false }] }),
      tool({ meta: { ...meta, scope: 'inline' }, comments: [inline] }),
    ]
    const evidence = evidenceFor({ ...task, events })
    expect(evidence.invalid).toBe(false)
    expect(evidence.comments?.scope).toBe('inline')
    expect(evidence.files?.data[0]?.patch).toBe('+文')
    expect(evidence.overview?.data.base_sha).toBe('b'.repeat(40))
    for (const invalid of [
      tool({ meta: { ...meta, scope: 'reviews' }, comments: [inline] }),
      tool({ meta: { ...meta, scope: 'inline' }, comments: [{ ...inline, source_url: comment.source_url }] }),
      tool({ meta: { ...meta, next_page: 3 }, files }),
      tool({ meta, files: [{ ...files[0], patch: 'x'.repeat(801) }] }),
      tool({ meta, overview: { ...overview, head_sha: 'invalid' } }),
    ]) {
      expect(evidenceFor({ ...task, events: [validated, invalid] }).invalid).toBe(true)
    }
  })

  it('keeps paths, partial status and source from older file-only histories', () => {
    expect(evidenceFor({ ...task, events: [validated, result()] })).toEqual({
      files: { ...source, data: files }, invalid: false,
    })
    expect(fileLabel.renamed).toBe('重命名')
  })

  it('uses only the latest result, including a complete empty list', () => {
    const latest = { incomplete: false, files: [] }
    const events = [validated, result(), result(latest)]
    expect(evidenceFor({ ...task, events }).files).toEqual({ ...source, data: [], incomplete: false })
  })

  it('does not present a model reply or an unvalidated result as evidence', () => {
    const reply = { ...result(), kind: 'model_reply' }
    expect(evidenceFor({ ...task, events: [validated, reply] })).toEqual({ invalid: false })
    expect(evidenceFor({ ...task, events: [result()] })).toEqual({ invalid: true })
    expect(evidenceFor({ ...task, events: [result(), validated] })).toEqual({ invalid: true })
  })

  it('keeps the evidence when the final model request fails', () => {
    const error = { kind: 'error', elapsed_ms: 100, payload: { message: '模型服务不可用' } }
    const events = [validated, result(), error]
    expect(evidenceFor({ ...task, status: 'failed', events }).files?.data).toEqual(files)
  })

  it('collects the latest result of each tool independently, including partial responses', () => {
    const events = [
      { ...validated, payload: { pr_number: 42, repository: 'Owner/Project' } },
      tool({ overview: { ...overview, title: '旧的标题' } }),
      result(), tool({ comments: [] }), tool({ overview, incomplete: false }), tool({ comments: [comment] }),
    ]
    expect(evidenceFor({ ...task, events })).toEqual({
      overview: { ...source, data: overview, incomplete: false },
      files: { ...source, data: files },
      comments: { ...source, data: [comment] },
      invalid: false,
    })
  })

  it('allows an unavailable source fork, a draft and zero discussion comments', () => {
    const draft = {
      ...overview, state: 'open', draft: true, head_repo: null,
      merged_at: null, merged_by: null, comments: 0, body: '',
    }
    const events = [validated, tool({ overview: draft }), tool({ comments: [] })]
    const evidence = evidenceFor({ ...task, events })
    expect(evidence.overview?.data).toEqual(draft)
    expect(evidence.comments?.data).toEqual([])
    expect(evidence.invalid).toBe(false)
  })

  it('rejects mismatched or conflicting validation events', () => {
    const other = { ...validated, payload: { repository: 'other/repo', pr_number: 42 } }
    for (const events of [[other, result()], [validated, other, result()]]) {
      expect(validatedNumber({ ...task, events })).toBeNull()
      expect(evidenceFor({ ...task, events })).toEqual({ invalid: true })
    }
  })

  it.each([
    { source_url: 'https://example.org/owner/project/pull/42' },
    { repository: 'other/project', source_url: 'https://github.com/other/project/pull/42' },
    { pr_number: 43, source_url: 'https://github.com/owner/project/pull/43' },
    { pr_number: '42' },
    { incomplete: 'false' },
    { extra_field: 'unverified' },
    { files: [{ filename: 7, status: 'modified' }] },
    { files: [{ filename: 'new.md', status: '__proto__' }] },
    { files: [{ filename: 'new.md', status: 'renamed' }] },
    { files: [{ filename: 'new.md', status: 'renamed', previous_filename: 1 }] },
  ])('rejects an invalid latest result without falling back to stale data (%j)', invalid => {
    const events = [validated, result(), result(invalid)]
    expect(evidenceFor({ ...task, events })).toEqual({ invalid: true })
  })

  it.each([
    { base_repo: 'different/repository' }, { head_repo: 'bad/../path' }, { head_ref: null },
    { state: 'unknown' }, { state: 'open' }, { merged_at: null }, { merged_at: 'invalid' },
    { comments: -1 }, { commits: 2.5 },
    { additions: '1' }, { author: {} }, { draft: 1 },
  ])('hides malformed overviews but keeps file evidence (%j)', invalid => {
    const events = [validated, result(), tool({ overview: { ...overview, ...invalid } })]
    expect(evidenceFor({ ...task, events })).toEqual({
      files: { ...source, data: files }, invalid: true,
    })
  })

  it.each([
    { source_url: source.source_url + '#issuecomment-2' },
    { source_url: 'https://example.org/owner/project/pull/42#issuecomment-4500000000' },
    { source_url: source.source_url + '#issuecomment-4500000000?redirect=1' },
    { id: 0, source_url: source.source_url + '#issuecomment-0' },
    { id: Number.MAX_SAFE_INTEGER + 1, source_url: source.source_url + '#issuecomment-9007199254740992' },
    { created_at: 'bad date' }, { body: null }, { author: 7 },
  ])('rejects malformed comments and unverified permalinks (%j)', invalid => {
    const events = [validated, tool({ comments: [{ ...comment, ...invalid }] })]
    expect(evidenceFor({ ...task, events })).toEqual({ invalid: true })
  })

  it('rejects duplicate comment IDs and ambiguous results', () => {
    for (const payload of [{ comments: [comment, comment] }, { overview, files }, {}]) {
      expect(evidenceFor({ ...task, events: [validated, tool(payload)] })).toEqual({ invalid: true })
    }
  })

  it('honors the file and discussion result limits', () => {
    const batch = Array.from({ length: 51 }, (_, i) => ({
      ...comment, id: i + 1, source_url: source.source_url + '#issuecomment-' + (i + 1),
    }))
    const events = [validated, tool({ files: Array(101).fill(files[0]) }), tool({ comments: batch })]
    expect(evidenceFor({ ...task, events })).toEqual({ invalid: true })
  })
})

describe('history display', () => {
  it('distinguishes running, successful and unsuccessful tasks', () => {
    expect(statusLabel).toEqual({
      paused: '已暂停 · 可恢复', running: '执行中', succeeded: '成功', failed: '失败',
      timeout: '已超时', cancelled: '已取消', interrupted: '已中断',
    })
    expect(eventLabel.tool_result).toBe('收到查询结果')
  })

  it('distinguishes unknown duration from zero and switches units at one second', () => {
    expect(duration(null)).toBe('耗时未知')
    expect(duration(0)).toBe('0 ms')
    expect(duration(999)).toBe('999 ms')
    expect(duration(1000)).toBe('1.00 s')
    expect(duration(1234)).toBe('1.23 s')
  })

  it('converts UTC to local time and adds the year in the full timestamp', () => {
    // 从本地时间生成 UTC 输入，保证不同测试机都能断言同一显示时间。
    const utc = new Date(2026, 11, 14, 13, 37).toISOString()
    expect(formatTime(utc)).toContain('13:37')
    expect(formatTime(utc)).not.toContain('2026')
    expect(formatTime(utc, true)).toContain('2026')
  })
})

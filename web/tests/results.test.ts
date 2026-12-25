import { expect, it, vi } from 'vitest'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import AnswerText from '../src/components/AnswerText.vue'
import App from '../src/App.vue'
import QueryResult from '../src/components/QueryResult.vue'
import ExecutionDetails from '../src/components/ExecutionDetails.vue'
import { taskState, type Task } from '../src/query'

// 通过服务端渲染检查初始标记和文本转义，挂载后的桌面交互另行验收。
const invoke = vi.hoisted(() => vi.fn())
vi.mock('@tauri-apps/api/core', () => ({ invoke }))

it('shows reported usage once per call, preserves zeroes and treats partial totals as unknown', async () => {
  const execution = {
    model: 'requested', thinking: 'off' as const, timeoutSeconds: 22, temperature: 0,
    calls: [
      { model: 'actual', promptTokens: 80, completionTokens: 0, totalTokens: 80 },
      { model: 'actual', promptTokens: 23, completionTokens: 8, totalTokens: 31 },
    ],
  }
  const html = await renderToString(h(ExecutionDetails, { execution }))
  for (const value of ['111 tokens', '温度 0', '22 秒', '关闭', '2 · actual']) expect(html).toContain(value)
  const partial = { ...execution, calls: [execution.calls[0], { ...execution.calls[1], totalTokens: null }] }
  expect(await renderToString(h(ExecutionDetails, { execution: partial }))).toContain('总用量未知')
})

it('keeps one chat workspace with the attachment picker and read-only task history', async () => {
  vi.stubGlobal('window', { matchMedia: () => ({ matches: false }) })
  try {
    const html = await renderToString(h(App))
    expect(html).toContain('新聊天')
    expect(html).toContain('历史会话')
    expect(html).toContain('查询记录')
    expect(html).toContain('内置工具')
    expect(html).toContain('只读模式')
    expect(html).toContain('完整模式')
    expect(html).toContain('添加 PR')
    expect(html.match(/<form\b/g)).toHaveLength(1)
    expect(html).not.toContain('PR 查询')
    expect(html).not.toContain('新查询')
    expect(invoke).not.toHaveBeenCalled()
  } finally {
    vi.unstubAllGlobals()
  }
})

it('formats inline PR identifiers without interpreting model output as HTML', async () => {
  const text = '**已合并** 到 `main`。\n<img src=x> & 其他'
  const html = await renderToString(h(AnswerText, { text }))
  expect(html).toMatch(/<strong[^>]*>已合并<\/strong>/)
  expect(html).toMatch(/<code[^>]*>main<\/code>/)
  expect(html).toContain('&lt;img src=x&gt; &amp; 其他')
  expect(html).not.toContain('<img')
})

it('keeps literal code, indentation and incomplete fences safe in keyboard-scrollable answers', async () => {
  const line = '  <script>**原样**</script> ' + '很长的中文路径/'.repeat(50)
  const text = ['**示例**', '```html', line, '```', '结束', '```', '**未闭合**'].join('\r\n')
  const html = await renderToString(h(AnswerText, { text }))
  expect(html).toMatch(/<strong[^>]*>示例<\/strong>/)
  expect(html).toMatch(/<pre[^>]*tabindex="0"[^>]*><code[^>]*>  &lt;script&gt;\*\*原样\*\*&lt;\/script&gt;/)
  expect(html).toContain('很长的中文路径/'.repeat(50))
  expect(html).toContain('```\n**未闭合**')
  expect(html).not.toContain('<script>')
})

it('preserves long unbroken errors and shows a textual failure label in replay', async () => {
  const detail = '读取失败 ' + 'x'.repeat(1536)
  const task: Task = {
    id: 'failed', repository: 'owner/repo', question: '任务',
    status: 'failed', detail, started_at: '2026-12-18T09:00:00Z', elapsed_ms: 4, events: [],
  }
  const html = await renderToString(h(QueryResult, { task, replay: true }))
  expect(html).toContain(detail)
  expect(html).toMatch(/<span class="status failed"[^>]*>.*失败/)
})

it('replays a saved discussion with an escaped body and a verified GitHub permalink', async () => {
  const repository = 'owner/repo'
  const date = '2026-12-14T09:00:00Z'
  const url = 'https://github.com/owner/repo/pull/7'
  const binding = { repository, pr_number: 7 }
  const task: Task = {
    id: 'saved', repository, question: 'PR #7 讨论了什么？',
    status: 'succeeded', detail: '一条评论', started_at: date, elapsed_ms: 500,
    events: [
      { kind: 'validated', payload: binding, elapsed_ms: 1 },
      { kind: 'tool_result', elapsed_ms: 20, payload: {
        ...binding, source_url: url, incomplete: true,
        comments: [{ id: 222, author: 'alice', body: '<!-- metadata -->\n> ## Review skipped\n<script>unsafe</script>',
          created_at: date, updated_at: date, source_url: url + '#issuecomment-222' }],
      } },
    ],
  }
  const html = await renderToString(h(QueryResult, { task, replay: true }))
  expect(html).toContain('历史回放')
  expect(html).toContain('主讨论区内容不完整')
  expect(html).toContain('@alice')
  expect(html).toContain('展开正文')
  expect(html).toContain('Review skipped &lt;script&gt;unsafe&lt;/script&gt;')
  expect(html).toContain('&lt;!-- metadata --&gt;')
  expect(html).toContain('&lt;script&gt;unsafe&lt;/script&gt;')
  expect(html).toContain('href="' + url + '#issuecomment-222"')
  expect(invoke).not.toHaveBeenCalled()
})


it.each(['failed', 'pending', 'succeeded', 'delivered'])('separates receipt visibility from success for %s', async status => {
  const receipt = { type: 'receipt', repository: 'owner/repo', id: 'one', status, target: 'owner/repo#7' }
  const task: Task = {
    id: 'one', repository: 'Owner/Repo', question: 'PR #7', status: 'failed', detail: '执行失败',
    started_at: '2026-12-18T09:00:00Z', elapsed_ms: 4,
    events: [{ kind: 'evidence', payload: receipt, elapsed_ms: 1 }],
  }
  const partial = ['succeeded', 'delivered'].includes(status)
  expect(taskState(task).partial).toBe(partial)
  const html = await renderToString(h(QueryResult, { task }))
  expect(html).toContain('投递回执')
  expect(html.includes('部分成功')).toBe(partial)
  task.repository = 'other/repo'
  expect(taskState(task).partial).toBe(false)
  expect(await renderToString(h(QueryResult, { task }))).not.toContain('投递回执')
})

it.each([
  ['issues/2', { issue_number: 2, issue: { state: 'open', title: '<img src=x>', body: '', comments: [], linked_prs: [] } }, '正文为空'],
  ['issues', { items: [], total_count: 0 }, '没有匹配的工作项'],
  ['commit/abc', { commit: { sha: 'abc', author: 'jane', message: 'fix', files: [{ filename: 'a.go', status: 'modified' }] } }, 'a.go · modified'],
  ['commits/abc/a.go', { sample: { path: 'a.go', revision_sha: 'abc' }, commits: [], contributors: [], reviewer_candidates: [] }, '评审候选人'],
] as const)('renders checked text and replay links for %s only after verification', async (path, data, shown) => {
  const repository = 'owner/repo'
  const target = { repository, value: '', kind: 'repository' as const }
  const task: Task = {
    id: 'x', status: 'succeeded', question: '仓库 · 查询', detail: '答复', started_at: '', elapsed_ms: 2, repository, target,
    events: [
      { kind: 'validated', payload: { target }, elapsed_ms: 1 },
      { kind: 'tool_result', payload: { ...data, repository, meta: { page: 1 }, incomplete: false, source_url: 'https://github.com/' + repository + '/' + path }, elapsed_ms: 1 },
    ],
  }
  const html = await renderToString(h(QueryResult, { task, compact: true, replay: true }))
  expect(html).toContain(shown)
  expect(html).toContain('历史回放')
  expect(html).toContain('定位第 2 步')
  expect(html).not.toContain('<img src=x>')
  expect(html).not.toContain('没有可核对的结果')
  const invalid = await renderToString(h(QueryResult, { task: { ...task, invalidEvidence: true } }))
  expect(invalid).toContain('已隐藏')
  expect(invalid).not.toContain('定位第 2 步')
})

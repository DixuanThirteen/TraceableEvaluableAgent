import { expect, it, vi } from 'vitest'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import AnswerText from '../src/components/AnswerText.vue'
import App from '../src/App.vue'
import QueryResult from '../src/components/QueryResult.vue'
import type { Task } from '../src/query'

// 通过服务端渲染检查初始标记和文本转义，挂载后的桌面交互另行验收。
const invoke = vi.hoisted(() => vi.fn())
vi.mock('@tauri-apps/api/core', () => ({ invoke }))

it('keeps one chat workspace with the attachment picker and read-only task history', async () => {
  vi.stubGlobal('window', { innerWidth: 1200 })
  try {
    const html = await renderToString(h(App))
    expect(html).toContain('新聊天')
    expect(html).toContain('历史会话')
    expect(html).toContain('查询记录')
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

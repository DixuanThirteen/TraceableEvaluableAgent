// 只渲染文本。原始记录由后端按工具契约校验，链接可复制，不能直接执行。
type Row = Record<string, unknown>
function row(value: unknown): value is Row {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}
function lines(data: unknown, format: (item: Row) => string) {
  return Array.isArray(data) && data.every(row) ? data.map(format).join('\n') : ''
}

export function repositoryItem(p: Row, step: number) {
  if (typeof p.source_url !== 'string' || !p.source_url.startsWith('https://github.com/' + p.repository + '/') ||
      typeof p.incomplete !== 'boolean' || !row(p.meta)) return
  const meta = p.meta
  const state = (value: unknown) => value === 'open' ? '开放' : value === 'merged' ? '已合并' : '关闭'
  const files = (value: unknown) => lines(value, f => String(f.filename) + ' · ' + f.status)
  const discussion = (value: unknown) => lines(value, c =>
    [c.author, c.state, c.path, c.body, c.source_url].filter(Boolean).join(' · '))
  function item(label: string, ...body: unknown[]) {
    const text = [...body, '', p.source_url, '第 ' + meta.page + ' 页 · ' + meta.fetched_at].filter(v => v != null).join('\n')
    return { step, label, text, incomplete: !!p.incomplete }
  }
  if (row(p.issue)) {
    const i = p.issue
    if (typeof i.title !== 'string' || typeof i.body !== 'string' || !Array.isArray(i.comments) || !Array.isArray(i.linked_prs)) return
    return item('Issue #' + p.issue_number + ' · ' + state(i.state), i.title,
      i.body || '正文为空', Array.isArray(i.labels) && i.labels.length ? '标签 · ' + i.labels.join('、') : null,
      Array.isArray(i.assignees) && i.assignees.length ? '经办人 · ' + i.assignees.join('、') : null,
      '本页评论 ' + i.comments.length + ' 条 · 关联 PR ' + i.linked_prs.length + ' 个',
      lines(i.linked_prs, r => 'PR #' + r.number + ' · ' + r.title + '\n' + r.source_url) || null,
      discussion(i.comments) || null, Array.isArray(i.external_sources) ? i.external_sources.join('\n') || null : null)
  }
  if (Array.isArray(p.items)) {
    return item('搜索结果 · 本页 ' + p.items.length + ' 条，共匹配 ' + p.total_count + ' 条',
      lines(p.items, r => (r.kind === 'pr' ? 'PR #' : 'Issue #') + r.number + ' · ' +
        state(r.merged_at ? 'merged' : r.state) + ' · ' + r.title + '\n' + r.source_url) || '没有匹配的工作项')
  }
  if (row(p.commit)) {
    const c = p.commit
    return item('提交 ' + String(c.sha).slice(0, 8) + ' · ' + c.author, c.date, c.message,
      Array.isArray(c.parents) && c.parents.length ? '父提交 · ' + c.parents.join('、') : null, files(c.files))
  }
  if (row(p.sample) && Array.isArray(p.commits)) {
    const counts = (data: unknown) => lines(data, r => String(r.login) + ' · ' + r.commit_count + ' 次')
    return item('路径历史 · ' + p.sample.path + ' · 本页 ' + p.commits.length + ' 次提交',
      '版本 · ' + p.sample.revision_sha, '本页贡献者\n' + (counts(p.contributors) || '没有可匹配的账号'),
      '评审候选人（仅按本页贡献统计）\n' + (counts(p.reviewer_candidates) || '无'),
      lines(p.commits, c => [c.date, c.author, c.message, c.source_url].join(' · ')))
  }
  if (row(p.overview)) {
    const pr = p.overview
    return item('PR #' + p.pr_number + ' · ' + state(pr.state), pr.title, pr.head_ref + ' → ' + pr.base_ref,
      pr.changed_files + ' 个文件', pr.body)
  }
  if (Array.isArray(p.files)) return item('PR #' + p.pr_number + ' · 变更文件', files(p.files))
  if (Array.isArray(p.comments)) return item('PR #' + p.pr_number + ' · 讨论与评审', discussion(p.comments) || '本页没有评论')
}

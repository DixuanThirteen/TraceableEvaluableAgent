// 只渲染文本。原始记录由后端按工具契约校验，链接可复制，不能直接执行。
type Row = Record<string, unknown>
function row(value: unknown): value is Row {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}
function lines(data: unknown, format: (item: Row) => string) {
  return Array.isArray(data) && data.every(row) ? data.map(format).join('\n') : ''
}

export function repositoryItem(p: Row, step: number) {
  if (typeof p.source_url !== 'string' || (!p.source_url.startsWith('https://github.com/' + p.repository + '/') &&
      !(p.source_url === 'https://api.osv.dev/v1/query' && Array.isArray(p.advisories))) ||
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
  const list = (value: unknown, separator = '、') => Array.isArray(value) ? value.join(separator) : ''
  const chains = (r: Row) => Array.isArray(r.chains) ? r.chains.map(c => list(c, ' → ')).join('\n') : ''
  const version = (r: unknown) => row(r) ? String(r.version || '版本未知') + (list(r.declared) ? '（' + list(r.declared) + '）' : '') : '无'
  if (Array.isArray(p.matches) && Array.isArray(p.scanned)) {
    return item(p.scope === 'docs' ? '文档检索' : '代码检索', p.sha,
      lines(p.matches, m => [m.section, m.path + ' · L' + m.start_line + '–L' + m.end_line, m.text, m.source_url].filter(Boolean).join('\n')) || '本页未命中',
      '本页扫描 ' + p.scanned.length + ' 个文件，候选 ' + p.eligible + ' 个' + (p.tree_truncated ? ' · 仓库树已截断' : ''),
      lines(p.scanned, r => r.path + ' · ' + r.lines + ' 行'),
      p.excluded ? '跳过 ' + p.excluded + ' 个，部分原因如下' : '', lines(p.skipped, r => r.path + ' · ' + r.reason))
  }
  if (Array.isArray(p.lines) && typeof p.path === 'string' && typeof p.sha === 'string')
    return item('文件原文 · ' + p.path, p.sha, lines(p.lines, r => r.number + '  ' + r.text))
  if (Array.isArray(p.releases)) return item('发布版本',
    lines(p.releases, r => [r.tag, r.name, r.draft ? '远端草稿' : r.prerelease ? '预发布' : '正式发布',
      r.first ? '首次发布' : '', r.published_at, r.sha, r.source_url].filter(Boolean).join(' · ')) ||
      (p.first_release ? '尚无已发布版本' : '没有匹配的发布'), p.tag_sha, list(p.missing, '\n'))
  if (Array.isArray(p.commits) && Array.isArray(p.pulls) && Array.isArray(p.issues)) {
    if (typeof p.markdown === 'string') return item('发布说明草稿', list(p.excluded) && '排除 · ' + list(p.excluded), list(p.missing, '\n'))
    const format = (r: Row) => [r.title, r.source_url].join(' · ')
    return item('发布变更 · 共 ' + p.total_commits + ' 个提交',
      lines(p.commits, format) || '本页没有提交', lines(p.pulls, r => '已合并 PR #' + r.number + ' · ' + format(r)),
      lines(p.issues, r => 'Issue #' + r.number + ' · ' + format(r) + '\n引用自 ' + list(r.references)),
      list(p.excluded) && '排除 · ' + list(p.excluded), list(p.missing) && '缺失 · ' + list(p.missing))
  }
  if (Array.isArray(p.dependencies)) return item('依赖与引入链 · ' + p.manifest_path,
    lines(p.dependencies, r => [r.name + ' · ' + version(r) + ' · ' + (r.direct ? '直接' : '间接'), chains(r)].join('\n')) || '本页没有匹配的依赖',
    Array.isArray(p.sources) ? p.sources.slice(1).join('\n') : '')
  if (Array.isArray(p.changes) && row(p.sources)) {
    const labels: Record<string, string> = { added: '新增', removed: '移除', upgraded: '升级', downgraded: '降级', changed: '变更' }
    return item('依赖变化 · ' + p.manifest_path,
      lines(p.changes, r => [labels[String(r.kind)] + ' · ' + r.name + ' · ' + version(r.before) + ' → ' + version(r.after),
        '影响模块 · ' + list(r.affected_modules)].join('\n')) ||
        (p.status === 'unchanged' ? '依赖无变化' : p.status === 'unknown' ? '锁定信息不全，变化未知' : '本页无记录'),
      list(p.sources.base, '\n'), list(p.sources.head, '\n'))
  }
  if (Array.isArray(p.advisories)) {
    const state = p.status === 'matched' ? '命中公告' : p.status === 'not_found' ? '未检出公告，不能证明安全' :
      p.reason === 'version_unknown' ? '版本未知，未查询' : '公告数据不完整或不可用，结果未知'
    return item('OSV · ' + p.package_name + '@' + (p.version || '?'), state,
      lines(p.advisories, a => [a.id, lines(a.ranges, r => lines(r.events, e =>
        [e.introduced && '引入 ' + e.introduced, e.fixed && '修复 ' + e.fixed, e.last_affected && '最后受影响 ' + e.last_affected,
          e.limit && '上界 ' + e.limit].filter(Boolean).join(' '))),
        list(a.versions) && '涉及版本 · ' + list(a.versions), '修复版本 · ' + (list(a.fixed_versions) || '公告未提供'), a.source_url].filter(Boolean).join('\n')))
  }
  const states: Record<string, string> = {
    failure: '失败', success: '成功', skipped: '跳过', cancelled: '取消', queued: '排队中',
    in_progress: '运行中', timed_out: '超时', completed: '已结束', waiting: '等待中',
    forbidden: '无权读取日志，请检查 Actions 权限', expired: '日志已过期', empty: '没有日志',
    rate_limited: '日志请求受限，请等额度恢复后重查', unavailable: '暂时无法获取日志', missing_or_expired: '日志不存在或已过期', available: '已取得片段',
    unlocated: '无法按时间定位步骤', truncated: '下载达到上限，未定位步骤',
  }
  const status = (r: Row) => {
    const key = String(r.conclusion ?? r.status)
    return Object.hasOwn(states, key) ? states[key] : key
  }
  const duration = (r: Row) => typeof r.seconds === 'number' ? ' · ' + r.seconds + ' 秒' : ''
  const run = (r: Row) => [r.workflow, '#' + r.run_id, '第 ' + r.attempt + ' 次尝试', status(r), r.branch, r.sha].join(' · ')
  if (Array.isArray(p.runs)) return item('Actions 运行 · 本页 ' + p.runs.length + ' 条',
    lines(p.runs, r => run(r) + '\n' + r.url + '\n' + r.workflow_url) || '没有匹配的运行')
  if (row(p.run) && Array.isArray(p.jobs)) return item('作业与步骤 · ' + status(p.run), run(p.run),
    lines(p.jobs, j => [j.name + ' #' + j.job_id + ' · ' + status(j) + duration(j), j.url,
      lines(j.steps, s => '  ' + s.number + '. ' + s.name + ' · ' + status(s) + duration(s)),
      lines(j.annotations, a => [a.level, a.path + ':' + a.line, a.message].join(' · ')),
      j.annotation_status === 'not_available' ? '检查注释不可用' : '',
    ].filter(Boolean).join('\n')) || '本页没有匹配的作业')
  if (row(p.log) && Array.isArray(p.log.lines)) {
    const l = p.log
    return item('日志 · 作业 ' + l.job_id + ' · 步骤 ' + l.step, l.name, status(l),
      lines(l.lines, line => 'L' + line.line + '  ' + line.text), l.location)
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

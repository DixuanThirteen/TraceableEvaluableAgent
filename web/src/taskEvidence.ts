import { discussionLabels, eventLabel, type Task, type evidenceFor, sameRepository, validRepository } from './query'

type Evidence = ReturnType<typeof evidenceFor>
export type Section = 'overview' | 'files' | 'comments' | 'trace'
export interface Fact { label: string; text: string; section: Section; step: number }

// 每项事实指回提供它的原始步骤，同一工具重试后只引用最后一次核验结果。
export function factsFor(task: Task, evidence: Evidence): Fact[] {
  const facts: Fact[] = []
  const { overview, files, comments } = evidence
  function add(section: Exclude<Section, 'trace'>, label: string, text: string) {
    const step = task.events.reduce((last, event, i) =>
      event.kind === 'tool_result' && event.payload && Object.hasOwn(event.payload, section) ? i : last, -1)
    facts.push({ label, text, section, step })
  }
  if (overview) {
    const pr = overview.data
    const state = { open: '开放', closed: '关闭', merged: '已合并' }[pr.state]
    add('overview', '概况', `${pr.head_ref} → ${pr.base_ref} · ${state} · ${pr.changed_files} 个文件`)
  }
  if (files) add('files', '变更文件', `已返回 ${files.data.length} 个，重命名 ${files.data.filter(f => f.status === 'renamed').length} 个`)
  if (comments?.groups) {
    for (const group of comments.groups) {
      facts.push({ section: 'comments', step: group.step, label: discussionLabels[group.scope],
        text: `第 ${group.page} 页，${group.data.length} 条评论，${new Set(group.data.map(c => c.author)).size} 位参与者` })
    }
  } else if (comments) add('comments', discussionLabels[comments.scope ?? 'discussion'], `${comments.data.length} 条评论，${new Set(comments.data.map(c => c.author)).size} 位参与者`)
  return facts
}

export function guidance(reason: string) {
  if (/输出达到上限/.test(reason)) return '模型回答已截断。请增大最大输出量或缩小问题范围。'
  if (/限流|额度|429|rate limit/i.test(reason)) return '请求受限。查看服务额度或重置时间，到期后重试。'
  if (/权限|令牌|凭据|认证|鉴权|无权|401|403|仅允许读取公开仓库/i.test(reason)) return '访问受限。请核对仓库可见性及设置中的服务凭据。'
  if (/过期|已失效|已更新|已变化|不再存在/.test(reason)) return '数据可能已过期。请刷新对象并重新查询。'
  if (/超时|timeout/i.test(reason)) return '等待超时。请检查网络或缩小查询范围后重试。'
  if (/中断|断开|未及时退出/.test(reason)) return '连接已中断。先刷新查询记录，核对终态后再重试。'
  return ''
}

export function checksFor(task: Task, evidence: Evidence, hasFacts: boolean, newer: boolean) {
  if (task.status === 'paused') return ['已保存当前进度，继续时将复核对象、权限和剩余预算。']
  if (task.events.some(e => e.kind === 'reconciled') && !task.needs_receipt) return ['回执已核对，保留原任务终态。请以补录的回执为准。']
  if (task.needs_receipt) return ['外部操作结果不明，请先核对回执，禁止重复执行。']
  const notes: string[] = []
  const last = task.events.at(-1)
  const failed = task.status !== 'succeeded' && task.status !== 'running'
  if (failed && hasFacts) notes.push('部分成功。已保留返回的证据，请核对未完成的步骤。')
  if (task.status === 'running') {
    if (last?.kind === 'needs_number') notes.push('等待补充编号。请返回发起查询的窗口核对 PR。')
    else if (last?.kind === 'awaiting_confirmation') notes.push('等待确认。请在发起查询的窗口确认或拒绝。')
    else notes.push('任务仍在运行。请返回当前任务，或稍后刷新查询记录。')
  } else if (task.status === 'timeout') notes.push('任务已超时。请缩小问题范围或检查服务响应时间后重新查询。')
  else if (task.status === 'interrupted') notes.push('执行已中断。请核对已保存的步骤，再决定是否重新查询。')
  else if (task.status === 'cancelled') notes.push(last?.kind === 'declined'
    ? '操作已拒绝。如需继续，请核对附件后重新发起。' : '任务已停止。需要继续时可重新查询。')
  else if (failed) notes.push(guidance(task.detail) || '打开失败步骤查看原因，核对问题和附件后重新查询。')
  else if (!hasFacts) notes.push('没有可核对的结果。请检查查询对象和工具返回内容。')
  if (newer || task.events.some(e => e.kind === 'expired')) notes.push('数据可能已过期。请对照更新的查询或重新获取。')
  if (evidence.repositoryItems?.some(item => item.incomplete) || evidence.overview?.incomplete || evidence.files?.incomplete || evidence.comments?.incomplete ||
      task.events.some(e => e.kind === 'truncated')) notes.push('内容已截断。请打开来源查看完整内容。')
  if (evidence.files && !evidence.files.data.length) notes.push('没有返回变更文件。请核对 PR 和文件范围。')
  if (evidence.comments?.groups && !evidence.comments.data.length) notes.push('所查范围内没有返回评论。')
  else if (evidence.comments && !evidence.comments.data.length) notes.push(evidence.comments.scope === 'reviews' ? '没有返回评审。' : evidence.comments.scope === 'inline' ? '没有返回行内讨论。' : '主讨论区没有评论。代码行评审不在本次查询范围内。')
  if (evidence.overview && evidence.files && !evidence.files.incomplete &&
      evidence.overview.data.changed_files !== evidence.files.data.length) notes.push('文件数与概况不一致。PR 可能已更新，请重新核对。')
  return notes
}

function matchesReleaseLink(url: unknown, repository: string, tag: string, draft: boolean) {
  const prefix = 'https://github.com/' + repository + '/releases/tag/'
  if (typeof url !== 'string' || url.slice(0, prefix.length).toLowerCase() !== prefix.toLowerCase()) return false
  const path = url.slice(prefix.length)
  if (/[\s?#]/.test(path)) return false
  try {
    return decodeURIComponent(path) === tag || (draft && /^untagged-[a-z0-9-]+$/i.test(path))
  } catch {
    return false
  }
}

// 结构化证据只展示对应类型的文本字段。来源定位到本地事件，绝不打开载荷中的地址。
export function taskItems(task: Task): Fact[] {
  const items: Fact[] = []
  task.events.forEach(({ kind, payload: p }, step) => {
    if (kind !== 'evidence' || !validRepository(task.repository) || !sameRepository(p?.repository, task.repository)) return
    const text = (value: unknown): value is string => typeof value === 'string' && !!value.trim()
    function add(label: string, body: string) {
      items.push({ label, text: body, section: 'trace', step })
    }
    switch (p.type) {
      case 'diff':
        if (text(p.path) && text(p.patch)) add('文件差异', p.path + '\n' + p.patch)
        break
      case 'failure':
        if (text(p.job) && text(p.step) && text(p.reason)) add('失败步骤', p.job + ' / ' + p.step + '\n' + p.reason)
        break
      case 'dependency':
        if (Array.isArray(p.path) && p.path.length && p.path.every(text)) add('依赖路径', p.path.join(' → '))
        break
      case 'comparison':
        if (text(p.base) && text(p.head) && text(p.changes)) add('版本比较', p.base + ' → ' + p.head + '\n' + p.changes)
        break
      case 'citation':
        if (text(p.path) && text(p.version) && text(p.excerpt)) add('文档引用', p.path + ' @ ' + p.version + '\n' + p.excerpt)
        break
      case 'receipt':
        if (text(p.id) && text(p.status) && text(p.target)) {
          const sent = task.events.find(e => e.kind === 'write_dispatched' && e.payload?.id === p.id)
          if (sent && (sent.payload.name !== p.name || sent.payload.target !== p.target)) break
          if (['send_message','create_reminder','cancel_reminder'].includes(String(p.name))) {
            if (!sent || task.needs_receipt || task.invalidEvidence || task.events.indexOf(sent) >= step ||
              !sameRepository(sent.payload.repository, task.repository) || sent.payload.source_task !== p.source_task) break
            const states: Record<string, string> = { delivered: '已送达本机通知中心', accepted: '渠道已受理，接收情况待核实', pending: '已创建提醒', cancelled: '已取消提醒' }
            if (p.status === 'failed') add('通知回执', '未完成 · ' + p.target)
            else if (p.status === 'succeeded' && text(p.message_id) && states[String(p.delivery)])
              add('通知回执', [states[String(p.delivery)], p.target, 'ID ' + p.message_id, '来源任务 ' + p.source_task, p.service_receipt].filter(Boolean).join('\n'))
            break
          }
          if (p.name === 'create_release') {
            if (!sent || task.needs_receipt || task.invalidEvidence || task.events.indexOf(sent) >= step ||
                !sameRepository(sent.payload.repository, task.repository) || !text(p.tag) || sent.payload.tag !== p.tag ||
                !text(p.sha) || !/^[0-9a-f]{40}$/.test(p.sha) || sent.payload.sha !== p.sha ||
                typeof p.create_tag !== 'boolean' || p.create_tag !== sent.payload.create_tag ||
                !sameRepository(p.target.slice(0, p.target.indexOf('@')), task.repository) || p.target.slice(p.target.indexOf('@') + 1) !== p.tag ||
                sent.payload.visibility !== p.visibility || !text(p.visibility) || !['draft', 'prerelease', 'published'].includes(p.visibility)) break
            const draft = p.visibility === 'draft'
            if (p.status === 'failed') add('发布回执', '创建失败 · ' + p.target)
            else if (p.status === 'succeeded' && Number.isSafeInteger(p.release_id) && Number(p.release_id) > 0 &&
                (p.tag_created === p.create_tag || (draft && p.tag_created === false)) &&
                matchesReleaseLink(p.url, task.repository, p.tag, draft))
              add('发布回执', [p.target, draft ? '远端草稿' : p.visibility === 'prerelease' ? '预发布' : '正式发布',
                'ID ' + p.release_id, p.sha, p.url].join('\n'))
            break
          }
          if (p.name === 'rerun_job') {
            if (sent && !task.needs_receipt && (p.status === 'accepted' || p.status === 'failed'))
              add('重跑回执', (p.status === 'accepted' ? 'GitHub 已受理，最终状态见新尝试' : '重跑请求未成功') + '\n' + p.target)
            break
          }
          add('投递回执', p.id + ' · ' + p.status + ' · ' + p.target)
        }
        break
    }
  })
  if (['failed', 'timeout', 'interrupted'].includes(task.status)) {
    const step = task.events.reduce((last, e, i) => e.kind !== 'error' ? i : last, -1)
    const event = task.events[step]
    if (event) items.push({ label: '最后执行步骤', text: eventLabel[event.kind] ?? event.kind, section: 'trace', step })
  }
  return items
}

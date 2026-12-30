import { eventLabel, type Progress, type QueryEvent } from './query'

export const toolLabels: Record<string, string> = {
  search_docs: '检索仓库文档', search_code: '查找源码和配置', read_repo_file: '核对文件原文',
  send_message: '发送通知', create_reminder: '创建提醒', cancel_reminder: '取消提醒',
  list_releases: '查询发布版本', list_release_changes: '核对发布变更', draft_changelog: '生成发布说明', create_release: '创建并核对发布',
  inspect_dependencies: '追溯依赖与引入链', diff_lockfile: '比较依赖版本', check_vulnerabilities: '核对 OSV 公告',
  list_runs: '查找工作流运行', list_run_jobs: '读取作业和步骤', get_job_log_excerpt: '读取脱敏日志', rerun_job: '重跑失败作业',
  search_work_items: '搜索 Issue 和 PR', get_issue: '读取 Issue 详情', get_commit: '读取提交详情',
  list_path_commits: '查询路径提交历史', get_pr_overview: '读取 PR 概况',
  list_pr_files: '列出变更文件', list_pr_comments: '读取 PR 讨论与评审',
}

const toolSteps = new Set(['needs_number', 'needs_run', 'run_selected', 'awaiting_confirmation', 'confirmed', 'declined',
  'tool_request', 'tool_result', 'write_dispatched', 'evidence', 'rerun_accepted', 'rerun_waiting', 'rerun_running', 'rerun_completed'])

export function executionPath(events: readonly (Progress | QueryEvent)[], target?: string) {
  let calls = 0
  let hasResults = false
  let pendingTools = 0
  const rows = events.map((event, index) => {
    const { kind } = event
    const payload = 'payload' in event ? event.payload : undefined
    const name = 'budget' in event ? event.budget?.tool : payload?.name
    const tool = typeof name === 'string' ? name : ''
    const isTool = toolSteps.has(kind) || (kind === 'error' && pendingTools > 0)
    let label = eventLabel[kind] ?? kind
    switch (kind) {
      case 'validated': label = '已核对' + (target ? ' ' + target : '查询对象'); break
      case 'mcp_ready': label = '已连接仓库服务'; break
      case 'model_request': label = hasResults ? '结合查询结果继续分析' : '分析问题，确定查询范围'; break
      case 'model_reply': {
        const requests = payload?.tool_calls
        label = payload?.error ? '模型回复格式异常' : Array.isArray(requests) && requests.length
          ? '模型提出 ' + requests.length + ' 次工具调用' : '已收到模型回复'
        break
      }
      case 'tool_request':
      case 'write_dispatched':
        calls++
        pendingTools++
        if (Object.hasOwn(toolLabels, tool)) label = toolLabels[tool]
        break
      case 'read_retry':
        pendingTools = Math.max(0, pendingTools - 1)
        break
      case 'tool_result':
      case 'evidence':
        // 部分早期记录只包含返回值。单独的证据条目不一定对应工具调用。
        if (kind === 'tool_result' && !pendingTools) calls++
        hasResults = true
        pendingTools = Math.max(0, pendingTools - 1)
        break
      case 'error': if (pendingTools) label = '工具调用出错'; break
    }
    return {
      index, label, group: isTool ? 'tools' as const : 'thought' as const,
      name: isTool && kind !== 'tool_result' ? tool : '',
      elapsed: 'elapsed_ms' in event ? event.elapsed_ms : undefined,
      // 思考路径仅概述可观察的阶段，不渲染模型消息或内部推理内容。
      detail: isTool || kind === 'error' ? payload : undefined,
    }
  })
  return { rows, calls }
}

export function elapsedLabel(ms: number | null) {
  if (ms == null) return '耗时未知'
  if (ms < 1000) return '用时 ' + ms + ' 毫秒'
  const seconds = Math.floor(ms / 1000)
  if (seconds < 60) return '用时 ' + Math.floor(ms / 100) / 10 + ' 秒'
  return '用时 ' + Math.floor(seconds / 60) + ' 分' + (seconds % 60 ? ' ' + seconds % 60 + ' 秒' : '')
}

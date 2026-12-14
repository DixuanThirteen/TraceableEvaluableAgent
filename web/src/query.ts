export interface TaskSummary {
  id: string
  repository: string
  question: string
  started_at: string
  status: 'running' | 'succeeded' | 'failed' | 'timeout' | 'cancelled' | 'interrupted'
  elapsed_ms: number | null
  detail: string
}

export interface QueryEvent {
  kind: string
  elapsed_ms: number
  payload: Record<string, unknown>
}

export interface Task extends TaskSummary {
  events: QueryEvent[]
}

export interface Progress {
  task_id: string
  kind: string
}

export interface ChangedFile {
  filename: string
  previous_filename?: string
  status: string
}

export interface Evidence {
  repository: string
  pr_number: number
  source_url: string
  incomplete: boolean
  files: ChangedFile[]
}

export const statusLabel: Record<TaskSummary['status'], string> = {
  running: '执行中', succeeded: '成功', failed: '失败',
  timeout: '已超时', cancelled: '已取消', interrupted: '已中断',
}

export const eventLabel: Record<string, string> = {
  started: '创建任务', validated: '核对 PR 编号', mcp_ready: '连接 MCP 服务',
  model_request: '发送模型请求', model_reply: '接收模型回复',
  tool_request: '调用查询工具', tool_result: '获取文件列表', error: '执行错误',
}

export const fileLabel: Record<string, string> = {
  added: '新增', removed: '删除', modified: '修改', renamed: '重命名',
  copied: '复制', changed: '变更', unchanged: '未变更',
}

// Match the repository and PR number limits in traceable_agent/validation.py.
export function validRepository(value: string): boolean {
  const [owner, repo, extra] = value.split('/')
  return extra === undefined && !!repo && owner.length <= 39 &&
    /^[a-z0-9]+(?:-[a-z0-9]+)*$/i.test(owner) &&
    /^[a-z0-9._-]{1,100}$/i.test(repo) && repo !== '.' && repo !== '..'
}

export function validPrNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 2_147_483_647
}

export function validatedNumber(task: Task): number | null {
  const pr = task.events.find(item => item.kind === 'validated')?.payload.pr_number
  return validPrNumber(pr) ? pr : null
}

export function evidenceFor(task: Task): Evidence | null {
  const event = task.events.filter(item => item.kind === 'tool_result').at(-1)
  if (!event) return null
  const data = event.payload
  const pr = validatedNumber(task)
  if (
    pr === null ||
    data.pr_number !== pr ||
    typeof data.repository !== 'string' ||
    data.repository.toLowerCase() !== task.repository.toLowerCase() ||
    data.source_url !== 'https://github.com/' + data.repository + '/pull/' + pr ||
    typeof data.incomplete !== 'boolean' ||
    !Array.isArray(data.files) ||
    !data.files.every(f => typeof f?.filename === 'string' && typeof f.status === 'string' &&
      (typeof f.previous_filename === 'string' ||
        (f.status !== 'renamed' && f.previous_filename == null)))
  ) return null
  return {
    repository: data.repository, pr_number: pr, source_url: data.source_url,
    files: data.files, incomplete: data.incomplete,
  }
}

export function duration(ms: number | null) {
  if (ms === null) return '耗时未知'
  return ms < 1000 ? ms + ' ms' : (ms / 1000).toFixed(2) + ' s'
}

export function formatTime(utc: string, full = false) {
  const date = new Date(utc)
  return date.toLocaleString('zh-CN', {
    ...(full ? { year: 'numeric', second: '2-digit' } : {}),
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
  })
}

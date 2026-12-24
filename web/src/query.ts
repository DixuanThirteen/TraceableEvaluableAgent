import type { Generation, Thinking } from './thinking'

export interface Execution extends Generation {
  model: string
  thinking: Thinking
  evidenceTaskIds?: string[]
  calls: {
    model: string
    promptTokens: number | null
    completionTokens: number | null
    totalTokens: number | null
    finishReason?: 'length'
  }[]
}

export interface TaskSummary {
  id: string
  needs_receipt?: boolean
  parent_id?: string
  repository: string
  question: string
  started_at: string
  status: 'running' | 'succeeded' | 'failed' | 'timeout' | 'cancelled' | 'interrupted'
  elapsed_ms: number | null
  detail: string
  execution?: Execution
  last_event?: 'awaiting_confirmation' | 'needs_number' | 'declined'
  has_result?: boolean
}

export interface QueryEvent {
  kind: string
  elapsed_ms: number
  payload: Record<string, unknown>
}

export interface Task extends TaskSummary {
  events: QueryEvent[]
}

// 实时通道只传递步骤、预算和一次性控制标识，完整证据随任务记录返回。
export interface Progress {
  task_id: string
  kind: string
  budget?: {
    step: number
    remaining: number
    limit: number
    milliseconds: number
    tool: string | null
    ticket: number | null
    write?: { reason: string; target: string; content: string; impact: string }
  }
}

export interface ChangedFile {
  filename: string
  previous_filename?: string
  status: string
}

export interface PullOverview {
  title: string
  body: string
  author: string
  state: 'open' | 'closed' | 'merged'
  draft: boolean
  head_ref: string
  base_ref: string
  head_repo: string | null
  base_repo: string
  created_at: string
  updated_at: string
  merged_at: string | null
  merged_by: string | null
  commits: number
  changed_files: number
  additions: number
  deletions: number
  comments: number
}

export interface PullComment {
  id: number
  author: string
  body: string
  created_at: string
  updated_at: string
  source_url: string
}

interface Evidence<T> {
  repository: string
  pr_number: number
  source_url: string
  incomplete: boolean
  data: T
}

interface QueryEvidence {
  overview?: Evidence<PullOverview>
  files?: Evidence<ChangedFile[]>
  comments?: Evidence<PullComment[]>
  invalid: boolean
}

export const statusLabel: Record<TaskSummary['status'], string> = {
  running: '执行中', succeeded: '成功', failed: '失败',
  timeout: '已超时', cancelled: '已取消', interrupted: '已中断',
}

export function isResult(event: QueryEvent, task: TaskSummary) {
  if (event.kind !== 'evidence') return event.kind === 'tool_result'
  const receipt = event.payload
  if (receipt?.type !== 'receipt') return true
  return !task.needs_receipt && sameRepository(receipt.repository, task.repository) &&
    (receipt.status === 'succeeded' || receipt.status === 'delivered')
}

// 列表只接收状态提示，详情优先使用实际步骤和核验结果。
export function taskState(task: TaskSummary & { events?: QueryEvent[] }, verified?: boolean, invalid = false) {
  const last = task.events?.at(-1)?.kind ?? task.last_event
  let label = statusLabel[task.status]
  if (task.status === 'running' && last === 'awaiting_confirmation') label = '等待确认'
  if (task.status === 'running' && last === 'needs_number') label = '等待补充编号'
  if (task.status === 'cancelled' && last === 'declined') label = '已拒绝'
  if (task.needs_receipt) label += ' · 待核对回执'
  const result = verified ?? task.events?.some(e => isResult(e, task)) ?? task.has_result
  const partial = !!result && task.status !== 'running' && (task.status !== 'succeeded' || invalid)
  return { label, partial }
}

export const eventLabel: Record<string, string> = {
  started: '创建任务', validated: '核对 PR 编号', mcp_ready: '连接 MCP 服务',
  model_request: '发送模型请求', model_reply: '接收模型回复',
  tool_request: '调用查询工具', tool_result: '收到查询结果', error: '执行错误',
  needs_number: '等待补充 PR 编号', awaiting_confirmation: '等待确认',
  confirmed: '已确认操作', declined: '已拒绝操作',
  write_dispatched: '提交已批准的写入', evidence: '记录证据', expired: '证据已过期', truncated: '内容已截断',
}

export const fileLabel: Record<string, string> = {
  added: '新增', removed: '删除', modified: '修改', renamed: '重命名',
  copied: '复制', changed: '变更', unchanged: '未变更',
}

// 仓库名和 PR 编号的取值范围与 traceable_agent/validation.py 保持一致。
export function validRepository(value: string): boolean {
  if (typeof value !== 'string') return false
  const [owner, repo, extra] = value.split('/')
  return extra === undefined && !!repo && owner.length <= 39 &&
    /^[a-z0-9]+(?:-[a-z0-9]+)*$/i.test(owner) &&
    /^[a-z0-9._-]{1,100}$/i.test(repo) && repo !== '.' && repo !== '..'
}

export function validPrNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 2_147_483_647
}

// 粘贴链接只提取仓库和编号，避免把用户提供的地址直接用于外部请求。
export function parsePrReference(input: string) {
  const text = input.trim()
  const match = /^https:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/([1-9]\d{0,9})(?:\/(?:files|commits|checks))?\/?(?:[?#]\S*)?$/i.exec(text)
    ?? /^([^#]+)#([1-9]\d{0,9})$/.exec(text)
  if (!match || !validRepository(match[1])) return null
  const number = Number(match[2])
  return validPrNumber(number) ? { repository: match[1], number } : null
}

export function sameRepository(value: unknown, repository: string): value is string {
  return typeof value === 'string' && validRepository(value) &&
    value.toLowerCase() === repository.toLowerCase()
}

export function validatedNumber(task: Task): number | null {
  const checks = task.events.filter(event => event.kind === 'validated')
  const check = checks[0]?.payload
  if (checks.length !== 1 || !validPrNumber(check?.pr_number) || !validRepository(task.repository)) return null
  // 旧版校验事件只存编号，仓库由会话提供。新版事件另存的仓库必须与会话一致。
  if ('repository' in check && !sameRepository(check.repository, task.repository)) return null
  return check.pr_number
}

function nonempty(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0
}

function timestamp(value: unknown): boolean {
  return nonempty(value) && /^\d{4}-\d{2}-\d{2}T/.test(value) && Number.isFinite(Date.parse(value))
}

function validOverview(value: unknown, repository: string): value is PullOverview {
  if (!value || typeof value !== 'object') return false
  // 来源可以是已删除的 fork，目标仓库始终需要与查询绑定一致。
  const pr = value as Record<string, unknown>
  return nonempty(pr.title) && typeof pr.body === 'string' && nonempty(pr.author) &&
    (pr.state === 'open' || pr.state === 'closed' || pr.state === 'merged') &&
    typeof pr.draft === 'boolean' && nonempty(pr.head_ref) && nonempty(pr.base_ref) &&
    (pr.head_repo === null || (nonempty(pr.head_repo) && validRepository(pr.head_repo))) &&
    sameRepository(pr.base_repo, repository) && timestamp(pr.created_at) && timestamp(pr.updated_at) &&
    (pr.state === 'merged' ? timestamp(pr.merged_at) : pr.merged_at === null) &&
    (pr.merged_by === null || nonempty(pr.merged_by)) &&
    [pr.commits, pr.changed_files, pr.additions, pr.deletions, pr.comments].every(count =>
      typeof count === 'number' && Number.isSafeInteger(count) && count >= 0)
}

function validFiles(value: unknown): value is ChangedFile[] {
  return Array.isArray(value) && value.length <= 100 && value.every(file =>
    nonempty(file?.filename) && nonempty(file.status) && Object.hasOwn(fileLabel, file.status) &&
    (nonempty(file.previous_filename) || (file.status !== 'renamed' && file.previous_filename == null)))
}

function validComments(value: unknown, source: string): value is PullComment[] {
  // 评论 ID 可能超过 32 位，需保留完整精度才能核对同一 PR 的评论链接。
  return Array.isArray(value) && value.length <= 50 && value.every(comment =>
    Number.isSafeInteger(comment?.id) && comment.id > 0 && nonempty(comment.author) &&
    typeof comment.body === 'string' && timestamp(comment.created_at) && timestamp(comment.updated_at) &&
    comment.source_url === source + '#issuecomment-' + comment.id) &&
    new Set(value.map(comment => comment.id)).size === value.length
}

// 实时结果与本地回放共用此校验。即使模型总结失败，已核对的工具结果仍可展示。
export function evidenceFor(task: Task): QueryEvidence {
  const result: QueryEvidence = { invalid: false }
  const pr = validatedNumber(task)
  let validated = false
  for (const event of task.events) {
    if (event.kind === 'validated') validated = true
    if (event.kind !== 'tool_result') continue
    const payload = event.payload
    const kinds = (['overview', 'files', 'comments'] as const).filter(key => payload && Object.hasOwn(payload, key))
    // 同类重试先移除旧证据，避免新结果校验失败后仍把旧数据当作最新结果。
    for (const key of kinds) delete result[key]
    // 协议约定每次返回四个公共字段和一类工具数据。
    if (kinds.length !== 1 || Object.keys(payload).length !== 5 || !validated || pr === null ||
      payload.pr_number !== pr || !sameRepository(payload.repository, task.repository) ||
      payload.source_url !== 'https://github.com/' + payload.repository + '/pull/' + pr ||
      typeof payload.incomplete !== 'boolean') {
      result.invalid = true
      continue
    }
    const source = {
      repository: payload.repository, pr_number: pr, source_url: `https://github.com/${payload.repository}/pull/${pr}`,
      incomplete: payload.incomplete,
    }
    if (kinds[0] === 'overview' && validOverview(payload.overview, source.repository)) {
      result.overview = { ...source, data: payload.overview }
    } else if (kinds[0] === 'files' && validFiles(payload.files)) {
      result.files = { ...source, data: payload.files }
    } else if (kinds[0] === 'comments' && validComments(payload.comments, source.source_url)) {
      result.comments = { ...source, data: payload.comments.map(comment => ({
        ...comment, source_url: source.source_url + '#issuecomment-' + comment.id,
      })) }
    } else {
      result.invalid = true
    }
  }
  return result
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

import { repositoryItem } from './repositoryItem'
import type { Snapshot } from './threads'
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
  dispatches?: number
  id: string
  needs_receipt?: boolean
  parent_id?: string
  repository: string
  question: string
  started_at: string
  status: 'paused' | 'running' | 'succeeded' | 'failed' | 'timeout' | 'cancelled' | 'interrupted'
  elapsed_ms: number | null
  detail: string
  execution?: Execution
  last_event?: 'awaiting_confirmation' | 'needs_number' | 'needs_run' | 'declined'
  has_result?: boolean
}

export interface QueryEvent {
  kind: string
  elapsed_ms: number
  payload: Record<string, unknown>
}

export interface Task extends TaskSummary {
  trace?: { stop_reason?: string; format?: number; events: import('./trace').TraceEvent[]; head_sha?: string; selected_run?: number }
  evidenceErrors?: { event: number; error: string }[]
  audit?: { available: false; reason: string } | {
    available: true
    tool_ms?: number | null
    backoff_ms?: number | null
    attempts: number | null
    remaining: number
    dispatches: number
    http: number
    http_coverage: [number, number]
    ranking_status: string
    ranking: string[] | null
    wall_ms: number | null
    active_ms: number | null
    wait_ms: number | null
    usage: {
      details?: { cached?: number; reasoning?: number; estimate?: string; currency?: string; bill?: { amount: string; currency: string } }[]
      requests: number
      known: {total?: number}
      coverage: {total: [number, number] | null; cost: [number, number] | null}
    }
  }
  target?: Snapshot
  invalidEvidence?: boolean
  resume?: {
    thread: string | null; version: number; interaction: number; deadline: number
    kind: 'needs_number' | 'needs_run' | 'awaiting_confirmation' | 'write' | 'continue'
    remaining: number; initial: number; tool: string | null; number: number | null
    choices?: NonNullable<Progress['budget']>['choices']; full: boolean; field?: string
  }
  preview?: NonNullable<Progress['budget']>['write']
  draft?: string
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
    choices?: { run_id: number; workflow: string; branch: string | null; updated_at: string | null; status: string; conclusion: string | null }[]
    write?: { reason: string; target: string; content: string; impact: string; editable?: boolean }
  }
}

export interface ChangedFile {
  filename: string
  previous_filename?: string
  additions?: number
  deletions?: number
  patch?: string
  patch_truncated?: boolean
  status: string
}

export interface PullOverview {
  title: string
  body: string
  author: string
  state: 'open' | 'closed' | 'merged'
  draft: boolean
  head_sha?: string
  base_sha?: string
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

export const discussionLabels = { discussion: '主讨论区', reviews: '评审', inline: '行内讨论' }
type Scope = keyof typeof discussionLabels
const anchors = { discussion: 'issuecomment-', reviews: 'pullrequestreview-', inline: 'discussion_r' }

export interface PullComment {
  scope?: Scope
  body_truncated?: boolean
  path?: string
  line?: number | null
  original_line?: number | null
  state?: string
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

interface DiscussionGroup {
  scope: Scope
  page: number
  step: number
  data: PullComment[]
  incomplete: boolean
}

interface QueryEvidence {
  overview?: Evidence<PullOverview>
  files?: Evidence<ChangedFile[]>
  comments?: Evidence<PullComment[]> & { scope?: Scope; groups?: DiscussionGroup[] }
  repositoryItems?: { step: number; label: string; text: string; incomplete: boolean }[]
  invalid: boolean
}

export const statusLabel: Record<TaskSummary['status'], string> = {
  paused: '已暂停 · 可恢复', running: '执行中', succeeded: '成功', failed: '失败',
  timeout: '已超时', cancelled: '已取消', interrupted: '已中断',
}

export function isResult(event: QueryEvent, task: TaskSummary) {
  if (event.kind !== 'evidence') return event.kind === 'tool_result'
  const receipt = event.payload
  if (receipt?.type !== 'receipt') return true
  return !task.needs_receipt && sameRepository(receipt.repository, task.repository) &&
    (receipt.status === 'succeeded' || receipt.status === 'delivered' || (receipt.name === 'rerun_job' && receipt.status === 'accepted'))
}

// 列表只接收状态提示，详情优先使用实际步骤和核验结果。
export function taskState(task: TaskSummary & { events?: QueryEvent[] }, verified?: boolean, invalid = false) {
  const last = task.events?.at(-1)?.kind ?? task.last_event
  let label = statusLabel[task.status]
  if (task.status === 'running' && last === 'awaiting_confirmation') label = '等待确认'
  if (task.status === 'running' && last === 'needs_run') label = '等待选择 CI 运行'
  if (task.status === 'running' && last === 'needs_number') label = '等待补充编号'
  if (task.status === 'cancelled' && last === 'declined') label = '已拒绝'
  if (task.status === 'succeeded' && task.events?.some(e => e.kind === 'rerun_accepted')) {
    const phase = task.events.filter(e => e.kind.startsWith('rerun_')).at(-1)
    label = phase?.kind === 'rerun_completed' ? '回查完成' : phase?.kind === 'rerun_running' ? '重跑中' : '重跑已受理'
  }
  if (task.needs_receipt) label += ' · 待核对回执'
  const result = verified ?? task.events?.some(e => isResult(e, task)) ?? task.has_result
  const partial = !!result && task.status !== 'running' && task.status !== 'paused' && (task.status !== 'succeeded' || invalid)
  return { label, partial }
}

export const eventLabel: Record<string, string> = {
  reconciled: '已核对回执', resumed: '继续原任务', resume_failed: '恢复失败', read_retry: '等待重试',
  rerun_accepted: 'GitHub 已受理重跑，等待新尝试', rerun_running: '新尝试运行中',
  rerun_waiting: '新尝试正在排队或等待', rerun_completed: '新尝试已结束',
  started: '创建任务', validated: '核对查询对象', mcp_ready: '连接 MCP 服务',
  model_request: '发送模型请求', model_reply: '接收模型回复',
  tool_request: '调用查询工具', tool_result: '收到查询结果', error: '执行错误',
  needs_run: '请选择 CI 运行', run_selected: '已选择 CI 运行',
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
  return [pr.head_sha, pr.base_sha].every(id => id === undefined || (nonempty(id) && /^[a-f0-9]{40}$/i.test(id))) &&
    nonempty(pr.title) && typeof pr.body === 'string' && nonempty(pr.author) &&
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
    [file?.additions, file?.deletions].every(n => n === undefined || (Number.isSafeInteger(n) && n >= 0)) &&
    (file?.patch === undefined || (typeof file.patch === 'string' && Array.from(file.patch).length <= 800)) &&
    nonempty(file?.filename) && nonempty(file.status) && Object.hasOwn(fileLabel, file.status) &&
    (nonempty(file.previous_filename) || (file.status !== 'renamed' && file.previous_filename == null)))
}

function validComments(value: unknown, source: string, scope: Scope): value is PullComment[] {
  // 评论 ID 可能超过 32 位，需保留完整精度才能核对同一 PR 的评论链接。
  return Array.isArray(value) && value.length <= 50 && value.every(comment =>
    Number.isSafeInteger(comment?.id) && comment.id > 0 && nonempty(comment.author) &&
    typeof comment.body === 'string' && Array.from(comment.body).length <= 1500 &&
    (comment.body_truncated === undefined || typeof comment.body_truncated === 'boolean') && timestamp(comment.created_at) && timestamp(comment.updated_at) &&
    (comment.scope ?? 'discussion') === scope &&
    (scope !== 'reviews' || nonempty(comment.state)) &&
    (scope !== 'inline' || (nonempty(comment.path) &&
      [comment.line, comment.original_line].every(n => n === null || (Number.isSafeInteger(n) && n > 0)))) &&
    comment.source_url === source + '#' + anchors[scope] + comment.id) &&
    new Set(value.map(comment => comment.id)).size === value.length
}

// 实时结果与本地回放共用此校验。即使模型总结失败，已核对的工具结果仍可展示。
export function evidenceFor(task: Task): QueryEvidence {
  const result: QueryEvidence = { invalid: !!task.invalidEvidence }
  const pr = validatedNumber(task)
  let validated = false
  const groups = new Map<string, DiscussionGroup>()
  for (const [step, event] of task.events.entries()) {
    if (event.kind === 'validated') validated = true
    if (event.kind !== 'tool_result') continue
    const payload = event.payload
    if (!task.target && pr !== null && (
        (task.events[0]?.payload?.ci === true && (payload?.runs || payload?.jobs || payload?.log || payload?.commit)) ||
        (task.events[0]?.payload?.deps === true && (payload?.dependencies || payload?.changes || payload?.advisories)))) {
      const item = validated && !task.invalidEvidence && sameRepository(payload?.repository, task.repository) &&
        repositoryItem(payload, step)
      if (!item) result.invalid = true
      else (result.repositoryItems ??= []).push(item)
      continue
    }
    if (task.target) {
      // target 由桌面后端在逐项核验请求和来源后附加，不从历史事件中直接读取。
      const item = validated && !task.invalidEvidence && sameRepository(task.target.repository, task.repository) &&
        sameRepository(payload?.repository, task.repository) && repositoryItem(payload, step)
      if (!item) result.invalid = true
      else (result.repositoryItems ??= []).push(item)
      continue
    }
    const kinds = (['overview', 'files', 'comments'] as const).filter(key => payload && Object.hasOwn(payload, key))
    // 同类重试先移除旧证据，避免新结果校验失败后仍把旧数据当作最新结果。
    for (const key of kinds) delete result[key]
    if (kinds.includes('comments') && !payload.meta) groups.clear()
    // 旧记录没有抓取时间和分页信息。新增元数据不能代替原有的来源校验。
    const meta = payload?.meta as Record<string, unknown> | undefined
    if (kinds.length !== 1 || Object.keys(payload).length !== (meta ? 6 : 5) ||
      (meta && (!timestamp(meta.fetched_at) || !nonempty(meta.version) || !validPrNumber(meta.page) ||
        (meta.next_page !== null && meta.next_page !== meta.page + 1))) || !validated || pr === null ||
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
    const scope = (meta?.scope ?? 'discussion') as Scope
    if (kinds[0] === 'overview' && validOverview(payload.overview, source.repository)) {
      result.overview = { ...source, data: payload.overview }
    } else if (kinds[0] === 'files' && validFiles(payload.files)) {
      result.files = { ...source, data: payload.files }
    } else if (kinds[0] === 'comments' && typeof scope === 'string' && Object.hasOwn(anchors, scope) &&
        validComments(payload.comments, source.source_url, scope)) {
      // 同范围同页只保留最新结果，评审和行内讨论分别保留自己的来源步骤。
      const page = typeof meta?.page === 'number' ? meta.page : 1
      groups.set(scope + '/' + page, { scope, page, step, data: payload.comments, incomplete: source.incomplete })
      const all = Array.from(groups.values())
      result.comments = all.length === 1
        ? { ...source, data: payload.comments, ...(meta ? { scope } : {}) }
        : { ...source, groups: all, data: all.flatMap(group => group.data), incomplete: all.some(group => group.incomplete) }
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

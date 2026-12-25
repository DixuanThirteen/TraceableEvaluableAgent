import type { Execution, Task } from './query'

export const kinds = {
  pr: 'PR', issue: 'Issue', commit: '提交', branch: '分支', tag: '标签',
  run: 'CI 运行', file: '文件', range: '版本区间', repository: '仅绑定仓库',
}
export type Kind = keyof typeof kinds
export type Revision = 'branch' | 'tag' | 'commit'
export interface Selection {
  repository: string; kind: Kind; value: string; base?: string
  baseKind?: Revision; valueKind?: Revision
}
export interface Snapshot extends Selection { sha?: string; base_sha?: string }
export interface Thread {
  id: string; title: string; updated_at: string; turns: number
  pinned: boolean; archived: boolean; repositories: string[]; facets: string[]; hit: boolean
}
export interface Turn { prompt: string; answer: string; task: Task | null; execution?: Execution; target?: Snapshot }
export type Operation = 'rename' | 'pinned' | 'archived' | 'delete'

export function targetLabel(item: Snapshot, full = false) {
  if (item.kind === 'repository') return '查询 ' + item.repository
  const hash = (sha?: string) => full ? sha : sha?.slice(0, 8)
  const name = (type?: Revision, value?: string) => type ? kinds[type] + ' ' + value : value
  const base = name(item.baseKind, item.base)
  const ref = item.kind === 'range' ? base + ' → ' + name(item.valueKind, item.value) :
    item.kind === 'file' ? item.value + ' @ ' + base : item.value
  const version = item.base_sha ? hash(item.base_sha) + '…' + hash(item.sha) : hash(item.sha)
  return kinds[item.kind] + ' ' + ref + (version ? ' · ' + version : '')
}

export function hasRecentEvidence(rows: Turn[], index = rows.length) {
  return rows.slice(Math.max(0, index - 12), index).some(row => row.task?.status === 'succeeded' &&
    row.task.events?.some(event => event.kind === 'tool_result'))
}

export function turnMode(rows: Turn[], index: number) {
  const turn = rows[index]
  if (turn?.task) return '实时查询'
  const ids = turn?.execution?.evidenceTaskIds
  if (Array.isArray(ids)) return ids.length ? '基于已有证据追问' : '普通问答'
  // 旧记录缺少裁剪结果，不能用前几轮是否有 PR 推断实际发送过证据。
  return hasRecentEvidence(rows, index) ? '历史问答（证据使用情况未知）' : '普通问答'
}

export function matches(row: Thread, keyword: string, repository: string, module: string, status: string) {
  if (repository && !row.repositories.includes(repository)) return false
  if (module || status) {
    if (!row.facets.some(pair => {
      const [area, state] = pair.split(':')
      return (!module || module === area) && (!status || status === state)
    })) return false
  }
  return !keyword || row.hit || [row.title, ...row.repositories].some(value =>
    value.toLowerCase().includes(keyword.toLowerCase()))
}

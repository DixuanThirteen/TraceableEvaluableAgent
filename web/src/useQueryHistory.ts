import { invoke } from '@tauri-apps/api/core'
import { reactive, ref, shallowRef } from 'vue'
import type { Task, TaskSummary } from './query'

interface Archive {
  records: TaskSummary[]
  page: number
  total: number
  succeeded: number
  known: number
  dispatches: number
}

export function midnight(day: string, after = false) {
  if (!day) return null
  const date = new Date(day + 'T00:00:00')
  if (after) date.setDate(date.getDate() + 1)
  return date.getTime()
}

export const emptyFilters = () => ({ keyword: '', repository: '', status: '', receipt: false, from: '', to: '' })

// 查询记录独立读取本机任务，查看旧 PR 时保留聊天窗口中的草稿和附件。
export function useQueryHistory(paged = false) {
  const filters = reactive(emptyFilters())
  const stats = ref<Omit<Archive, 'records'>>({ page: 1, total: 0, succeeded: 0, known: 0, dispatches: 0 })
  const records = shallowRef<TaskSummary[]>([])
  const selected = shallowRef<Task | null>(null)
  const id = ref('')
  const loading = ref(false)
  const error = ref('')
  let version = 0

  function back() {
    // 使未完成的详情请求失效，返回列表后无需重取已有摘要。
    version++
    id.value = ''
    selected.value = null
    error.value = ''
    loading.value = false
  }

  async function load(taskId = '', page = stats.value.page) {
    const request = ++version
    id.value = taskId
    if (selected.value?.id !== taskId) selected.value = null
    loading.value = true
    error.value = ''
    try {
      if (taskId) {
        const task = await invoke<Task>('query_detail', { id: taskId })
        if (request !== version) return
        if (task.id !== taskId) throw new Error('任务 ID 不匹配')
        selected.value = task
        if (paged) return // 列表与统计共用原快照，显式刷新时一并替换。
        // 刷新详情后，返回列表时沿用最新摘要，不保留整份执行记录。
        const { events: _events, ...summary } = task
        records.value = records.value.map(record => record.id === task.id ? summary : record)
      } else if (paged) {
        const { from, to, ...query } = filters
        if (from && to && from > to) throw new Error('开始日期不能晚于结束日期。')
        const { records: rows, ...counts } = await invoke<Archive>('query_history', {
          filters: { ...query, page, start: midnight(from), end: midnight(to, true) },
        })
        if (request !== version) return
        records.value = [...new Map(rows.map(row => [row.id, row])).values()]
        stats.value = counts
      } else {
        const rows = await invoke<TaskSummary[]>('query_history')
        if (request === version) records.value = rows
      }
    } catch (reason) {
      if (request === version) error.value = String(reason)
    } finally {
      if (request === version) loading.value = false
    }
  }

  return { filters, stats, records, selected, id, loading, error, load, back }
}

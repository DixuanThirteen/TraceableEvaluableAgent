import { invoke } from '@tauri-apps/api/core'
import { ref, shallowRef } from 'vue'
import type { Task, TaskSummary } from './query'

// 查询记录独立读取本机任务，查看旧 PR 时保留聊天窗口中的草稿和附件。
export function useQueryHistory() {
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

  async function load(taskId = '') {
    const request = ++version
    id.value = taskId
    selected.value = null
    loading.value = true
    error.value = ''
    try {
      if (taskId) {
        const task = await invoke<Task>('query_detail', { id: taskId })
        if (request === version) selected.value = task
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

  return { records, selected, id, loading, error, load, back }
}

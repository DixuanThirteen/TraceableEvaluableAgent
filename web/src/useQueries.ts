import { Channel, invoke } from '@tauri-apps/api/core'
import { computed, ref, shallowRef } from 'vue'
import { validatedNumber, validPrNumber, validRepository, type Progress, type Task, type TaskSummary } from './query'

export function useQueries() {
  const repository = ref('octocat/Hello-World')
  const prNumber = ref<number | null>(null)
  const question = ref('')
  const records = shallowRef<TaskSummary[]>([])
  const selected = shallowRef<Task | null>(null)
  const loadingId = ref('')
  const refreshing = ref(false)
  const running = ref(false)
  const cancelling = ref(false)
  const progress = ref<Progress[]>([])
  const error = ref('')
  const historyError = ref('')
  const selectedId = computed(() => loadingId.value || selected.value?.id)
  const canQuery = computed(() =>
    validRepository(repository.value.trim()) && validPrNumber(prNumber.value) &&
    !!question.value.trim() && !running.value && !loadingId.value,
  )

  // A slow history read must never replace a newer selection or a fresh query.
  let selection = 0
  let refreshVersion = 0
  async function refresh() {
    const version = ++refreshVersion
    const current = selection
    refreshing.value = true
    historyError.value = ''
    try {
      const rows = await invoke<TaskSummary[]>('query_history')
      if (version !== refreshVersion) return
      records.value = rows
      if (selection !== current || running.value) return
      if (selected.value?.status === 'running' && !question.value) {
        await inspect(selected.value.id)
      }
    } catch (reason) {
      if (version === refreshVersion) historyError.value = String(reason)
    } finally {
      if (version === refreshVersion) refreshing.value = false
    }
  }

  async function inspect(id: string) {
    if (running.value) return
    const version = ++selection
    loadingId.value = id
    error.value = ''
    try {
      const task = await invoke<Task>('query_detail', { id })
      if (version !== selection) return
      selected.value = task
      repository.value = task.repository
      prNumber.value = validatedNumber(task)
      question.value = ''
    } catch (reason) {
      if (version === selection) error.value = String(reason)
    } finally {
      if (version === selection) loadingId.value = ''
    }
  }

  function clearResult() {
    selection++
    loadingId.value = ''
    selected.value = null
    error.value = ''
  }

  function reset() {
    if (running.value) return
    clearResult()
    prNumber.value = null
    question.value = ''
  }

  function changeRepository(value: string) {
    if (running.value || loadingId.value) return
    if (repository.value.trim().toLowerCase() !== value.trim().toLowerCase()) {
      clearResult()
      prNumber.value = null
    }
    repository.value = value
  }

  function pickPullRequest(number: number) {
    if (running.value || loadingId.value || !validPrNumber(number) || !validRepository(repository.value.trim())) return
    clearResult()
    prNumber.value = number
  }

  async function submit() {
    if (!canQuery.value) return
    const version = ++selection
    error.value = ''
    running.value = true
    selected.value = null
    progress.value = []
    try {
      const onProgress = new Channel<Progress>(message => {
        if (version === selection && running.value) progress.value.push(message)
      })
      selected.value = await invoke<Task>('query_pr', {
        repository: repository.value.trim(), prNumber: prNumber.value, question: question.value.trim(), onProgress,
      })
    } catch (reason) {
      error.value = String(reason)
    } finally {
      running.value = cancelling.value = false
      void refresh()
    }
  }

  async function cancel() {
    if (!running.value || cancelling.value) return
    cancelling.value = true
    const version = selection
    try {
      await invoke('cancel_query')
    } catch (reason) {
      if (version === selection && running.value) {
        cancelling.value = false
        error.value = String(reason)
      }
    }
  }

  return {
    repository, question, records, selected, selectedId, refreshing, loadingId,
    running, cancelling, progress, error, historyError, canQuery,
    submit, cancel, reset, inspect, refresh, prNumber, changeRepository, pickPullRequest,
  }
}

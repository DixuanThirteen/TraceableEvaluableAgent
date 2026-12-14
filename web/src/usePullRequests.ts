import { invoke } from '@tauri-apps/api/core'
import { computed, ref, shallowRef, watch, type Ref } from 'vue'
import { validPrNumber, validRepository } from './query'

export interface PullRequest {
  number: number
  title: string
  state: 'open' | 'merged' | 'closed'
}

interface PullPage {
  items: PullRequest[]
  has_more: boolean
}

export function usePullRequests(repository: Ref<string>) {
  const repo = computed(() => repository.value.trim())
  const items = shallowRef<PullRequest[]>([])
  const hasMore = ref(false)
  const loading = ref(false)
  const error = ref('')
  let page = 0
  let generation = 0

  // The previous repository's response can arrive after switching away and back.
  watch(repo, () => {
    generation++
    items.value = []
    hasMore.value = false
    page = 0
    error.value = ''
    loading.value = false
  }, { flush: 'sync' })

  async function request<T>(command: string, args: Record<string, number>): Promise<T | null> {
    const current = generation
    loading.value = true
    error.value = ''
    try {
      const data = await invoke<T>(command, { repository: repo.value, ...args })
      return generation === current ? data : null
    } catch (reason) {
      if (generation === current) error.value = String(reason)
      return null
    } finally {
      if (generation === current) loading.value = false
    }
  }

  async function load(mode: 'first' | 'more' | 'refresh' = 'first') {
    if (!validRepository(repo.value) || loading.value) return
    if (mode === 'first' && page > 0) return
    if (mode === 'more' && !hasMore.value) return
    const current = generation
    const next = mode === 'more' ? page + 1 : 1
    const result = await request<PullPage>('list_pull_requests', { page: next })
    if (!result || current !== generation) return

    // A new PR can push the last entry of one page onto the next one.
    const rows = new Map<number, PullRequest>()
    if (next > 1) for (const item of items.value) rows.set(item.number, item)
    for (const item of result.items) rows.set(item.number, item)
    items.value = [...rows.values()]
    hasMore.value = result.has_more
    page = next
  }

  async function lookup(number: number) {
    if (!validRepository(repo.value) || loading.value || !validPrNumber(number)) return null
    const cached = items.value.find(item => item.number === number)
    if (cached) {
      error.value = ''
      return cached
    }
    return request<PullRequest>('get_pull_request', { number })
  }

  return { items, hasMore, loading, error, load, lookup }
}

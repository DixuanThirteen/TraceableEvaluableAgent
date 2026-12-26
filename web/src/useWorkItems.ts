import { invoke } from '@tauri-apps/api/core'
import { computed, ref, shallowRef, watch, type Ref } from 'vue'
import { validPrNumber, validRepository } from './query'

export interface WorkItem {
  number: number
  title: string
  state?: 'open' | 'merged' | 'closed'
}

interface PullPage {
  items: WorkItem[]
  has_more: boolean
}

interface IssuePage {
  items: { value: string; label: string }[]
  more: boolean
}

export function useWorkItems(repository: Ref<string>, kind: 'pr' | 'issue') {
  const repo = computed(() => repository.value.trim())
  const items = shallowRef<WorkItem[]>([])
  const hasMore = ref(false)
  const loading = ref(false)
  const error = ref('')
  let page = 0
  let generation = 0

  // 切走再切回同一仓库时，仓库名相同也可能收到上次访问的迟到响应。
  watch(repo, () => {
    generation++
    items.value = []
    hasMore.value = false
    page = 0
    error.value = ''
    loading.value = false
  }, { flush: 'sync' })

  async function request<T>(command: string, args: Record<string, unknown>): Promise<T | null> {
    const current = generation
    loading.value = true
    error.value = ''
    try {
      const data = await invoke<T>(command, args)
      return generation === current ? data : null
    } catch (reason) {
      if (generation === current) error.value = String(reason)
      return null
    } finally {
      if (generation === current) loading.value = false
    }
  }

  async function fetchPage(page: number): Promise<PullPage | null> {
    const repository = repo.value
    if (kind === 'pr') return request<PullPage>('list_pull_requests', { repository, page })
    const result = await request<IssuePage>('selection_options', {
      target: { repository, kind, value: '' }, page,
    })
    return result && {
      items: result.items.map(item => ({ number: Number(item.value), title: item.label })),
      has_more: result.more,
    }
  }

  async function load(mode: 'first' | 'more' | 'refresh' = 'first') {
    if (!validRepository(repo.value) || loading.value) return
    if (mode === 'first' && page > 0) return
    if (mode === 'more' && !hasMore.value) return
    const current = generation
    const next = mode === 'more' ? page + 1 : 1
    const result = await fetchPage(next)
    if (!result || current !== generation) return

    // 翻页期间新增的条目可能把上一页末项挤到下一页，按编号合并以免重复显示。
    const rows = new Map<number, WorkItem>()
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
    // 手输 Issue 编号沿用添加到聊天时的对象类型和编号核验。
    if (kind === 'issue') return { number, title: '' }
    return request<WorkItem>('get_pull_request', { repository: repo.value, number })
  }

  return { items, hasMore, loading, error, load, lookup }
}

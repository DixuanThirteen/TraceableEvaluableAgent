<script setup lang="ts">
import { computed, ref } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import { validRepository } from '../query'
import { kinds, type Kind, type Revision } from '../threads'
import PickerDropdown from './PickerDropdown.vue'

interface Item { value: string; label: string; directory: boolean }
const props = defineProps<{
  kind: Kind; repo: string; label: string; disabled: boolean; base?: string; baseKind?: Revision
}>()
const value = defineModel<string>({ required: true })
const category = defineModel<Revision>('category', { default: 'branch' })
// 在菜单内切换类型只改变候选列表。选定后才更新版本和关联的文件路径。
const draft = ref<Revision>(category.value)
const source = computed(() => props.kind === 'range' ? draft.value : props.kind)
const name = computed(() => props.kind === 'range' ? props.label : kinds[props.kind])
const reason = computed(() => {
  if (!validRepository(props.repo.trim())) return '请先填写 owner/repo'
  return props.kind === 'file' && !props.base?.trim() ? '请先选择文件版本' : ''
})
const display = computed(() => {
  if (!value.value) return ''
  return props.kind === 'range' ? kinds[category.value] + ' · ' + value.value : value.value
})
const loading = ref(false)
const error = ref('')
const items = ref<Item[]>([])
const page = ref(0)
const more = ref(false)
const directory = ref('')
let version = 0

function close() {
  version++
  loading.value = more.value = false
  items.value = []
  directory.value = error.value = ''
}

async function browse(mode: 'first' | 'refresh' | 'more', dir = directory.value) {
  if (props.disabled || reason.value) return
  const current = ++version
  if (mode === 'first' && props.kind === 'range') draft.value = category.value
  const next = mode === 'more' ? page.value + 1 : 1
  directory.value = dir
  loading.value = true
  error.value = ''
  if (next === 1) {
    items.value = []
    more.value = false
  }
  try {
    const result = await invoke<{ items: Item[]; more: boolean }>('selection_options', {
      target: { repository: props.repo.trim(), kind: source.value, value: dir,
        base: props.base?.trim(), baseKind: props.baseKind }, page: next,
    })
    if (current !== version) return
    const rows = new Map(items.value.map(item => [item.value, item]))
    for (const item of result.items) rows.set(item.value, item)
    items.value = [...rows.values()]
    page.value = next
    more.value = result.more
  } catch (e) {
    if (current === version) error.value = String(e)
  } finally {
    if (current === version) loading.value = false
  }
}

function chooseCategory(next: Revision, reset: () => void) {
  if (next === draft.value) return
  draft.value = next
  reset()
  void browse('refresh')
}

function pick(next: string) {
  if (props.kind === 'range') category.value = draft.value
  value.value = next
}
</script>

<template>
  <PickerDropdown :kind="source" :name="name" :label="label" :selected="draft === category ? value : ''"
    :display="display" :disabled="disabled || !!reason" :reason="reason" :items="items" :loading="loading"
    :has-more="more" :error="error" @load="browse" @close="close" @navigate="browse('first', $event)" @pick="pick">
    <template #default="{ resetSearch }">
      <div v-if="kind === 'range'" class="revision" role="group" :aria-label="label + '类型'">
        <button v-for="type in (['branch', 'tag', 'commit'] as const)" :key="type" type="button"
          :aria-pressed="draft === type" @click="chooseCategory(type, resetSearch)">{{ kinds[type] }}</button>
      </div>
      <div v-if="directory" class="revision">
        <button type="button" @mousedown.prevent @click="resetSearch(); browse('first', directory.split('/').slice(0, -1).join('/'))">上一级</button>
        <span>{{ directory }}</span>
      </div>
    </template>
  </PickerDropdown>
</template>

<style scoped>
.revision { display: flex; align-items: center; flex-wrap: wrap; padding: 8px 12px 0; gap: 4px; }
.revision button { padding: 3px 9px; color: var(--secondary-text); }
.revision button:hover, .revision button[aria-pressed=true] { background: var(--selected); color: var(--accent); }
.revision button[aria-pressed=true] { box-shadow: inset 0 0 0 1px var(--accent); }
</style>

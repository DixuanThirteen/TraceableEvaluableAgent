<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import { ChevronDown, Folder, LoaderCircle } from '@lucide/vue'
import { validRepository } from '../query'
import { kinds, type Kind, type Revision } from '../threads'

interface Item { value: string; label: string; directory: boolean }
const props = defineProps<{ kind: Kind; repo: string; label: string; placeholder: string; disabled: boolean; base?: string; baseKind?: Revision }>()
const value = defineModel<string>({ required: true })
const emit = defineEmits<{ submit: [] }>()
const opened = ref(false)
const loading = ref(false)
const error = ref('')
const items = ref<Item[]>([])
const page = ref(0)
const more = ref(false)
const directory = ref('')
const category = defineModel<Revision>('category', { default: 'branch' })
const source = computed(() => props.kind === 'range' ? category.value : props.kind)
const canList = computed(() => validRepository(props.repo.trim()) && (props.kind !== 'file' || props.base?.trim()))
let version = 0

function close() {
  version++
  opened.value = loading.value = false
  items.value = []
  directory.value = error.value = ''
}
watch(() => [props.repo, props.kind, props.base, props.baseKind, props.disabled], close)

async function chooseCategory(name: Revision) {
  if (name === category.value) return
  const reload = opened.value
  close()
  category.value = name
  value.value = ''
  await nextTick()
  if (reload) void browse()
}

async function browse(next = 1, dir = '') {
  if (props.disabled || !canList.value) return
  const current = ++version
  loading.value = opened.value = true
  more.value = false
  error.value = ''
  items.value = []
  try {
    const result = await invoke<{ items: Item[]; more: boolean }>('selection_options', {
      target: { repository: props.repo.trim(), kind: source.value, value: dir, base: props.base?.trim(), baseKind: props.baseKind }, page: next,
    })
    if (current !== version) return
    items.value = result.items
    page.value = next
    directory.value = dir
    more.value = result.more
  } catch (e) {
    if (current === version) error.value = String(e)
  } finally {
    if (current === version) loading.value = false
  }
}

function pick(item: Item) {
  if (item.directory) return void browse(1, item.value)
  value.value = item.value
  close()
}
function escape(event: KeyboardEvent) {
  if (!opened.value) return
  event.preventDefault()
  close()
}
</script>

<template>
  <div class="object-field" @keydown.esc="escape">
    <label>{{ label }}
      <span class="field">
        <input v-model="value" :placeholder="kind === 'range' ? (category === 'commit' ? '提交 SHA' : kinds[category] + '名称') : placeholder" :disabled="disabled" autocomplete="off"
          @keydown.enter="!$event.isComposing && emit('submit')" @input="close" />
      </span>
    </label>
    <button type="button" class="browse" :aria-label="'浏览' + label" :aria-expanded="opened"
      :disabled="disabled || !canList" @click="opened ? close() : browse()">
      {{ opened ? '收起' : '浏览' }}<ChevronDown :size="13" />
    </button>
    <div v-if="kind === 'range'" class="paging revision" role="group" :aria-label="label + '类型'">
      <button v-for="name in (['branch', 'tag', 'commit'] as const)" :key="name" :disabled="disabled"
        :aria-pressed="name === category" @click="chooseCategory(name)">{{ kinds[name] }}</button>
    </div>
    <div v-if="opened" class="options">
      <div v-if="directory" class="paging">
        <button @click="browse(1, directory.split('/').slice(0, -1).join('/'))">上一级</button>
        <span>{{ directory }}</span>
      </div>
      <p v-if="loading" role="status"><LoaderCircle :size="15" class="spin" />正在读取…</p>
      <p v-else-if="error" role="alert" class="error-text">{{ error }}</p>
      <p v-else-if="!items.length">本页没有可选对象</p>
      <div v-else class="choices">
        <button v-for="item in items" :key="item.value" :title="item.value" @click="pick(item)">
          <Folder v-if="item.directory" :size="14" />
          <b>{{ kind === 'file' ? item.value.split('/').at(-1) : source === 'commit' ? item.value.slice(0, 8) : item.value }}</b>
          {{ item.label }}
        </button>
      </div>
      <div v-if="!loading && (page > 1 || more)" class="paging">
        <button v-if="page > 1" @click="browse(page - 1)">上一页</button>
        <span>第 {{ page }} 页</span>
        <button v-if="more" @click="browse(page + 1)">下一页</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.object-field { position: relative; min-width: 0; }
.field { padding-right: 5.5em; }
.browse { position: absolute; top: calc(1.55em + 12px); right: 5px; height: 33px; }
.browse, .paging button { color: var(--accent); }
.browse:hover, .options button:hover, [aria-pressed=true] { background: var(--selected); }
.options { border: 1px solid var(--control-border); background: var(--panel); border-radius: 9px; margin-top: 6px; padding: 5px; }
.choices { max-height: 180px; overflow-y: auto; overscroll-behavior: contain; }
.options p, .paging, .choices button { display: flex; gap: 8px; padding: 6px; align-items: center; }
.options p, .paging { color: var(--muted); }
.revision.paging { padding: 4px 0 0; gap: 4px; flex-wrap: wrap; }
.revision button { font-size: var(--font-caption); padding: 3px 9px; color: var(--secondary-text); }
.revision button[aria-pressed=true] { color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent); }
.choices button { width: 100%; justify-content: start; text-align: left; white-space: normal; overflow-wrap: anywhere; }
.object-field { font-size: var(--font-small); }
</style>

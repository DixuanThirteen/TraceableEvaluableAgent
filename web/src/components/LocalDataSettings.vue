<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import { Download, RefreshCw, Upload } from '@lucide/vue'

const props = defineProps<{ activeTask: boolean }>()
const emit = defineEmits<{ busy: [value: boolean]; changed: [removed: string[]] }>()
const labels = { chat: '会话', audit: '审计', experiment: '实验', index: '索引', cache: '缓存' }
type Category = keyof typeof labels
const notes = {
  chat: '按最后活动时间保留整段会话。删除会清除消息和普通问答用量，保留独立的 PR 证据和实验记录。',
  audit: '包含 PR 任务和旧版未分类的实验。删除会清除任务、事件、证据和用量。会话引用的任务及其来源受保护。',
  experiment: '按实验任务的开始时间保留。删除会清除对应的事件、证据和用量。',
  index: '仅删除本地索引文件，保留原始证据。',
  cache: '仅清理应用缓存文件，保留会话、索引和原始证据。',
}
interface Usage {
  path: string
  version: number
  bytes: number
  events: number
  categories: Record<Category, { count: number; days: number; bytes: number | null }>
}
type Scope = 'all' | 'expired'
interface Preview { count: number; token: string; scope: Scope; category: Category }
const usage = ref<Usage>()
const category = ref<Category>('chat')
const current = computed(() => usage.value?.categories[category.value])
const policy = ref('')
const preview = ref<Preview>()
const busy = ref(false)
const error = ref('')
const message = ref('')
const blocked = computed(() => busy.value || props.activeTask)

function size(bytes: number) {
  if (bytes < 1024) return bytes + ' B'
  return bytes < 1048576 ? (bytes / 1024).toFixed(1) + ' KB' : (bytes / 1048576).toFixed(1) + ' MB'
}
function call<T>(operation: string, params: object = {}) {
  return invoke<T>('manage_data', { request: { operation, ...params } })
}
async function run(work?: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  emit('busy', true)
  preview.value = undefined
  error.value = message.value = ''
  try {
    if (work) await work()
    usage.value = await call<Usage>('usage')
  } catch (reason) {
    error.value = typeof reason === 'string' ? reason : '无法完成数据操作，请刷新后重试。'
  } finally {
    busy.value = false
    emit('busy', false)
  }
}

function retention(event: Event) {
  const select = event.target as HTMLSelectElement
  const days = Number(select.value)
  select.value = String(current.value?.days)
  void run(async () => {
    await call('retention', { category: category.value, days })
    message.value = '已保存保留期限。清理前仍需确认。'
  })
}
function prepare(scope: Scope) {
  const args = { category: category.value, scope }
  void run(async () => {
    const result = await call<Preview>('preview', args)
    if (result.count) preview.value = { ...args, ...result }
    else message.value = '没有符合条件的记录。运行中、待核对或仍被引用的任务会保留。'
  })
}
function remove() {
  const data = preview.value
  if (!data || blocked.value) return
  void run(async () => {
    const result = await call<{ deleted: number; threads: string[] }>('delete', { ...data, confirmed: true })
    message.value = '已清理 ' + result.deleted + ' 项' + labels[data.category] + '。'
    emit('changed', result.threads)
  })
}
function save() {
  void run(async () => {
    const result = await call<{ path: string }>('export')
    message.value = '历史库已导出到 ' + result.path
  })
}
function load() {
  if (!policy.value) return
  void run(async () => {
    const result = await call<{ cancelled?: boolean; tasks: number; threads: number; skipped: number }>('import', { policy: policy.value })
    if (result.cancelled) return
    message.value = '已导入 ' + result.threads + ' 个会话和 ' + result.tasks + ' 个任务，跳过 ' + result.skipped + ' 项。'
    policy.value = ''
    emit('changed', [])
  })
}
onMounted(() => run())
</script>

<template>
  <div class="data-settings">
    <div class="line">
      <h4>本地用量</h4>
      <span v-if="usage">历史库 {{ size(usage.bytes) }} · v{{ usage.version }} · {{ usage.events }} 条事件</span>
      <button class="icon-button" aria-label="刷新用量" :disabled="busy" @click="run()"><RefreshCw :size="15" /></button>
    </div>
    <template v-if="usage && current">
      <p class="path">{{ usage.path }}</p>
      <section>
        <div class="categories" role="group" aria-label="数据类型">
          <button v-for="(label, key) in labels" :key="key" :aria-pressed="category === key" :disabled="busy"
            @click="category = key; preview = undefined; message = error = ''">
            {{ label }}<strong>{{ usage.categories[key].count }}</strong>
          </button>
        </div>
        <p>{{ notes[category] }} <span v-if="current.bytes !== null">占用 {{ size(current.bytes) }}</span></p>
        <div class="line">
          <label>保留期限
            <select :value="current.days" :disabled="busy" @change="retention">
              <option value="0">永久</option>
              <option v-for="day in [7, 30, 90, 180, 365]" :key="day" :value="day">{{ day }} 天</option>
            </select>
          </label>
          <button v-if="current.days" class="secondary" :disabled="blocked || !current.count" @click="prepare('expired')">清理到期项</button>
          <button class="secondary" :disabled="blocked || !current.count" @click="prepare('all')">
            {{ category === 'cache' ? '清理缓存' : '删除' + labels[category] }}
          </button>
        </div>
        <p v-if="current.days">只在确认清理时删除到期项。</p>
        <div v-if="preview" class="confirm" role="alert">
          <p>确定永久删除 {{ preview.count }} 项{{ preview.scope === 'expired' ? '到期' : '' }}{{ labels[category] }}吗？此操作无法撤销，已有备份和导出文件会保留。</p>
          <div class="line">
            <button class="secondary" @click="preview = undefined">取消</button>
            <button class="secondary warning" :disabled="blocked" @click="remove">确认删除</button>
          </div>
        </div>
      </section>
      <section>
        <div class="line">
          <h4>历史迁移</h4>
          <button class="secondary" :disabled="blocked" @click="save"><Download :size="14" />导出历史库</button>
        </div>
        <p>导出的 SQLite 文件包含会话和原始证据，请妥善保管。仅从可信的本地历史库导入。冲突按会话及关联任务一起处理，保留本地记录。</p>
        <div class="line">
          <select v-model="policy" aria-label="冲突处理" :disabled="busy">
            <option disabled value="">选择冲突处理方式</option>
            <option value="abort">遇到冲突取消整次导入</option>
            <option value="skip">跳过冲突及关联记录</option>
          </select>
          <button class="secondary" :disabled="blocked || !policy" @click="load"><Upload :size="14" />选择文件并导入</button>
        </div>
      </section>
    </template>
    <p v-if="activeTask">当前任务结束后可迁移或清理数据。</p>
    <p v-if="busy || message" role="status" class="path">{{ busy ? '正在处理…' : message }}</p>
    <p v-if="error" class="error-text" role="alert">{{ error }}</p>
  </div>
</template>

<style scoped>
.data-settings { font-size: var(--font-small); overflow-wrap: anywhere; }
.line, label { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.line > :first-child { margin-right: auto; }
h4 { margin: 0; font-size: var(--font-body); }
p, span { color: var(--secondary-text); line-height: 1.6; }
.path { user-select: text; }
section, .confirm { margin-top: 12px; padding: 14px; background: var(--card); border: 1px solid var(--border); border-radius: 12px; }
.confirm { border-color: var(--danger); }
.categories { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 4px; }
.categories button { display: grid; gap: 4px; padding: 8px 2px; color: var(--secondary-text); }
strong { font-size: var(--font-heading); color: var(--text); }
.categories button[aria-pressed=true] { color: var(--strong); background: var(--selected); }
select { max-width: 100%; padding: 6px; border-radius: 7px; border: 1px solid var(--control-border); color: var(--text); background: var(--button); font: inherit; }
.secondary { padding-inline: 10px; }
p { margin-block: 9px; }
p.error-text { color: var(--danger); }
</style>

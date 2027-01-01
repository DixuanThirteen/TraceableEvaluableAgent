<script setup lang="ts">
import { computed, nextTick, ref, useTemplateRef, watch } from 'vue'
import { eventLabel, type Task } from '../query'
import { indexTrace, type TraceEvent } from '../trace'
import { toolLabels } from '../executionPath'
import CopyText from './CopyText.vue'

defineEmits<{ evidence: [step: number] }>()
const props = defineProps<{ task: Task }>()
const model = computed(() => indexTrace(props.task))
const mode = ref<'tree' | 'time'>('tree')
const selected = ref('')
const folded = ref(new Set<string>())
const current = computed(() => model.value?.rows.get(selected.value))
const wrapper = useTemplateRef('wrapper')
const details = useTemplateRef('details')
const labels: Record<string, string> = {
  ...eventLabel, proposal: '模型提议', validation: '校验提议', terminal: '任务结束', read_failure: '读取失败',
}
const visible = computed(() => {
  if (mode.value === 'time') return model.value?.timeline.map(row => ({ row, level: 1 })) ?? []
  const list: { row: TraceEvent; level: number }[] = []
  function add(parent: string | null, level: number) {
    for (const row of model.value?.children.get(parent) ?? []) {
      list.push({ row, level })
      if (!folded.value.has(row.id)) add(row.id, level + 1)
    }
  }
  add(null, 1)
  return list
})

function choose(row: TraceEvent, focus = true) {
  selected.value = row.id
  let parent = row.parent
  while (parent) {
    folded.value.delete(parent)
    parent = model.value?.rows.get(parent)?.parent
      ?? null
  }
  if (focus) void nextTick(() => {
    const node = wrapper.value?.querySelector<HTMLButtonElement>('[aria-current="step"]')
    node?.focus({ preventScroll: true })
    node?.scrollIntoView({ block: 'nearest' })
  })
}
function locate(step: number) {
  const row = model.value?.byStep.get(step)
  if (!row || !details.value) return false
  details.value.open = true
  choose(row)
  return true
}
defineExpose({ locate })
watch(model, value => {
  const row = value?.rows.get(selected.value) ?? value?.timeline[0]
  if (row) choose(row, false)
}, { immediate: true })
function toggle(row: TraceEvent) {
  if (folded.value.has(row.id)) folded.value.delete(row.id)
  else folded.value.add(row.id)
}
function handle(event: KeyboardEvent, row: TraceEvent, index: number) {
  const key = event.key
  if (!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home','End'].includes(key)) return
  event.preventDefault()
  const list = visible.value
  let target: TraceEvent | undefined
  if (key === 'ArrowRight' && mode.value === 'tree') {
    if (folded.value.has(row.id)) folded.value.delete(row.id)
    else target = model.value?.children.get(row.id)?.[0]
  } else if (key === 'ArrowLeft' && mode.value === 'tree') {
    if (model.value?.children.has(row.id) && !folded.value.has(row.id)) folded.value.add(row.id)
    else if (row.parent) target = model.value?.rows.get(row.parent)
  } else if (key === 'Home') target = list[0]?.row
  else if (key === 'End') target = list.at(-1)?.row
  else target = list[index + (['ArrowUp','ArrowLeft'].includes(key) ? -1 : 1)]?.row
  if (target) choose(target)
}
function change(view: 'tree' | 'time') {
  mode.value = view
  if (current.value) choose(current.value)
}
const duration = computed(() => {
  const row = current.value
  const start = row?.parent && model.value?.rows.get(row.parent)
  if (row?.attempt_id && start && start.attempt_id === row.attempt_id && start.elapsed_ms != null && row.elapsed_ms != null)
    return row.elapsed_ms - start.elapsed_ms
  return null
})
function list(names?: string[]) {
  return names?.map(name => toolLabels[name] ?? name).join('、') || '未记录'
}
function returnToAnswer() {
  const answer = details.value?.closest('.result')?.querySelector<HTMLElement>('.summary')
  answer?.focus()
  answer?.scrollIntoView({ block: 'nearest' })
}
</script>

<template>
  <p v-if="!model || task.invalidEvidence" role="alert">
    {{ task.audit?.available === false ? task.audit.reason : '事件关系或证据异常，无法展示调用树。' }}
    <span v-for="issue in task.evidenceErrors" :key="issue.event">第 {{ issue.event }} 步 · {{ issue.error }}</span>
  </p>
  <details v-else-if="model.timeline.length" ref="details" class="trace">
    <summary>调用树与时间轴 · {{ model.timeline.length }} 条事件</summary>
    <div class="controls">
      <button :aria-pressed="mode === 'tree'" @click="change('tree')">调用树</button>
      <button :aria-pressed="mode === 'time'" @click="change('time')">时间轴</button>
      <button class="trailing" @click="returnToAnswer">返回回答</button>
    </div>
    <div class="trace-grid">
      <div ref="wrapper" :role="mode === 'tree' ? 'tree' : 'listbox'" aria-label="执行事件" class="trace-list">
        <button v-for="({ row, level }, i) in visible" :key="row.id" :role="mode === 'tree' ? 'treeitem' : 'option'"
          :data-event="row.id" :aria-level="mode === 'tree' ? level : undefined"
          :aria-expanded="mode === 'tree' && model.children.has(row.id) ? !folded.has(row.id) : undefined"
          :aria-current="selected === row.id ? 'step' : undefined" :aria-selected="selected === row.id"
          :tabindex="selected === row.id ? 0 : -1" :style="{ paddingLeft: Math.min(level, 8) * 0.6 + 'em' }"
          @keydown="handle($event, row, i)" @click="choose(row); if (mode === 'tree' && model.children.has(row.id)) toggle(row)">
          <span v-if="mode === 'tree' && model.children.has(row.id)">{{ folded.has(row.id) ? '▸' : '▾' }}</span>
          {{ row.seq }} · {{ labels[row.kind] ?? row.kind }} {{ row.tool ? toolLabels[row.tool] ?? row.tool : '' }}
          <small v-if="mode === 'time'">{{ row.elapsed_ms ?? '?' }} ms</small>
        </button>
      </div>
      <div v-if="current" class="trace-info" tabindex="0">
        <b>{{ labels[current.kind] ?? current.kind }} · {{ current.status }}</b>
        <p>{{ current.id }} <CopyText :text="current.id" label="复制事件编号" /></p>
        <p>{{ current.node }} · 余量 {{ current.remaining }} · {{ current.elapsed_ms ?? '未知' }} ms</p>
        <p v-if="current.candidates">候选 · {{ list(current.candidates) }}</p>
        <p v-if="current.kind === 'proposal'">偏好 · {{ list(current.ranking) }}<br />提议 · {{ list(current.proposed) }}</p>
        <p v-if="current.request_id">请求 · {{ current.request_id }}</p>
        <p v-if="current.call_id">调用 · {{ current.call_id }}</p>
        <p v-if="current.attempt_id">派发 · {{ current.attempt_id }}</p>
        <p v-if="duration != null">单次耗时 {{ duration }} ms</p>
        <p v-if="current.delay_ms != null">计划退避 {{ current.delay_ms }} ms</p>
        <p v-if="current.kind === 'terminal'">停止原因 · {{ task.trace?.stop_reason ?? current.status }}</p>
        <p v-if="current.operation_id">操作 · {{ current.operation_id }}</p>
        <p v-if="task.trace?.head_sha">提交 · {{ task.trace.head_sha }}</p>
        <p v-if="task.trace?.selected_run">运行 · {{ task.trace.selected_run }}</p>
        <button v-if="current.event_index != null && ['tool_result','evidence'].includes(current.kind)" class="secondary"
          @click="$emit('evidence', current.event_index)">查看本地证据 · 第 {{ current.event_index + 1 }} 步</button>
      </div>
    </div>
  </details>
  <p v-else-if="task.status !== 'running'" class="legacy">缺少完整事件关系，仅展示已有步骤。</p>
</template>

<style scoped>
.trace, .legacy { font-size: var(--font-small); color: var(--secondary-text); margin-block: 10px; }
summary { cursor: pointer; color: var(--accent); }
.controls { display: flex; flex-wrap: wrap; gap: 6px; padding: 8px 0; }
.controls button, .trace-list button { border-radius: 6px; padding: 6px 8px; }
.trace-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 17rem), 1fr)); gap: 8px; }
.trace-list, .trace-info { overflow: auto; max-height: min(36vh, 22rem); background: var(--field); padding: 6px; border-radius: 10px; overflow-wrap: anywhere; }
.trace-info .secondary { white-space: normal; height: auto; padding-block: 6px; }
.trace-list button { text-align: left; width: 100%; display: block; white-space: normal; outline-offset: -2px; }
.trace-list button:hover { background: var(--hover); }
.trace-list [aria-selected=true], .controls [aria-pressed=true] { background: var(--tint); color: var(--accent); font-weight: 600; }
.trace-info p { margin: 6px; }
</style>

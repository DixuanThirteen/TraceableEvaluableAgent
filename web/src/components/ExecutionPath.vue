<script setup lang="ts">
import { computed, nextTick, reactive, useTemplateRef } from 'vue'
import { ChevronRight, Route, SquareTerminal } from '@lucide/vue'
import { duration, type Progress, type Task } from '../query'
import { elapsedLabel, executionPath } from '../executionPath'
import CopyText from './CopyText.vue'
import ExecutionDetails from './ExecutionDetails.vue'

const props = defineProps<{ steps?: Progress[]; task?: Task; target?: string }>()
const path = computed(() => executionPath(props.task?.events ?? props.steps ?? [], props.target))
const open = reactive({ thought: !props.task, tools: !props.task })
const expanded = reactive(new Set<number>())
const timeline = useTemplateRef('timeline')
const hasTools = computed(() => path.value.rows.some(row => row.group === 'tools'))

async function locate(index: number) {
  const row = path.value.rows[index]
  if (!row) return
  open[row.group] = true
  if (row.detail) expanded.add(index)
  await nextTick()
  const step = timeline.value?.querySelector<HTMLElement>('[data-step="' + index + '"]')
  step?.scrollIntoView({ block: 'start' })
  step?.focus({ preventScroll: true })
}
defineExpose({ locate })
</script>

<template>
  <section class="execution-path" :class="{ live: !task }" aria-label="查询过程">
    <div class="controls">
      <span v-if="task">{{ elapsedLabel(task.elapsed_ms) }}</span>
      <button type="button" :aria-expanded="open.thought" @click="open.thought = !open.thought">
        <Route :size="14" />思考路径<ChevronRight :size="13" />
      </button>
      <button type="button" :aria-expanded="open.tools" :disabled="!!task && !hasTools" @click="open.tools = !open.tools">
        <SquareTerminal :size="14" />工具调用 {{ task?.audit?.available ? task.audit.dispatches : path.calls }}<ChevronRight :size="13" />
      </button>
    </div>
    <ol ref="timeline" aria-label="按时间排列的步骤">
      <template v-for="row in path.rows" :key="row.index">
        <li v-if="open[row.group]" :class="row.group" :data-step="row.index" tabindex="-1">
          <component :is="row.detail ? 'button' : 'div'" class="step"
            :aria-expanded="row.detail ? expanded.has(row.index) : undefined"
            @click="row.detail && (expanded.has(row.index) ? expanded.delete(row.index) : expanded.add(row.index))">
            <SquareTerminal v-if="row.group === 'tools'" :size="14" /><i v-else></i>
            <span v-if="task" class="ordinal">{{ row.index + 1 }}</span>
            <span>{{ row.label }}</span>
            <code v-if="row.name">{{ row.name }}</code>
            <span v-if="row.elapsed != null" class="time">{{ duration(row.elapsed) }}</span>
            <ChevronRight v-if="row.detail" :size="13" />
          </component>
          <template v-if="expanded.has(row.index) && row.detail">
            <pre tabindex="0">{{ JSON.stringify(row.detail, null, 2) }}</pre>
            <CopyText :text="JSON.stringify(row.detail, null, 2)" label="复制本地证据" />
          </template>
        </li>
      </template>
    </ol>
    <template v-if="task && open.thought">
      <p v-if="!task.events.length">未记录执行步骤</p>
      <ExecutionDetails v-if="task.execution" :execution="task.execution" />
      <p class="task-id">任务 ID <code>{{ task.id }}</code></p>
    </template>
  </section>
</template>

<style scoped>
.execution-path { font-size: var(--font-small); color: var(--muted); overflow-wrap: anywhere; margin-bottom: 10px; }
.controls, .step { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 8px; }
.controls { gap: 2px 18px; }
.controls button { padding: 5px 0; gap: 5px; }
.controls button[aria-expanded=true], button:hover:enabled { color: var(--text); }
button[aria-expanded=true] > svg:last-child { transform: rotate(90deg); }
ol { padding: 0; margin: 0; list-style: none; }
li { scroll-margin-top: 8px; border-radius: 5px; }
li:focus { outline: 2px solid var(--focus); }
.step { justify-content: flex-start; text-align: left; padding: 5px 0; white-space: normal; width: 100%; }
.step i { width: 5px; height: 5px; border-radius: 50%; background: currentColor; margin-inline: 4.5px; }
.thought .step { color: var(--secondary-text); }
.step code { font-size: var(--font-caption); background: var(--hover); padding: 0 5px; border-radius: 4px; }
.ordinal, .time { font-size: var(--font-caption); font-variant-numeric: tabular-nums; color: var(--muted); }
.time { margin-left: auto; }
.task-id { margin-top: 6px; }
pre { border-radius: 8px; margin: 4px 0 8px; }
@media (prefers-reduced-motion: no-preference) {
  .live li:last-child { animation: arrive .18s ease-out; }
  @keyframes arrive { from { opacity: 0; transform: translateY(3px); } }
}
</style>

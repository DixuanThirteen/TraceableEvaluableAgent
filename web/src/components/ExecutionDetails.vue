<script setup lang="ts">
import { computed } from 'vue'
import { ChevronRight } from '@lucide/vue'
import type { Execution } from '../query'
import { thinkingLabels } from '../thinking'

const props = defineProps<{ execution: Execution }>()
const mode = computed(() => {
  const choice = props.execution.thinking
  return choice === 'default' ? '跟随模型默认' : choice === 'off' ? '关闭' : thinkingLabels[choice]
})
const total = computed(() => {
  const { calls } = props.execution
  if (!calls.length) return '未调用模型'
  let sum = 0
  for (const call of calls) {
    if (call.totalTokens == null) return '总用量未知'
    sum += call.totalTokens
  }
  return sum.toLocaleString() + ' tokens'
})
</script>

<template>
  <details class="execution">
    <summary>
      <ChevronRight :size="13" />
      <span>{{ execution.model }}</span>
      <span>{{ mode }}</span>
      <span>{{ total }}</span>
    </summary>
    <section aria-label="模型参数和用量">
      <div class="parameters">
        <span>思考方式 {{ mode }}</span>
        <span>请求超时 {{ execution.timeoutSeconds }} 秒</span>
        <span v-if="execution.maxTokens != null">最大输出 {{ execution.maxTokens }} tokens</span>
        <span v-if="execution.contextLength != null">上下文 {{ execution.contextLength }} tokens</span>
        <span v-if="execution.temperature != null">温度 {{ execution.temperature }}</span>
        <span v-if="execution.topP != null">Top P {{ execution.topP }}</span>
      </div>
      <div v-if="execution.calls.length" class="usage" role="region" aria-label="各次模型调用用量" tabindex="0">
        <table>
          <thead><tr><th>调用模型</th><th>输入</th><th>输出</th><th>合计</th></tr></thead>
          <tbody>
            <tr v-for="(call, index) in execution.calls" :key="index">
              <td>{{ index + 1 }} · {{ call.model }}<span v-if="call.finishReason === 'length'"> · 已截断</span></td>
              <td>{{ call.promptTokens ?? '未知' }}</td>
              <td>{{ call.completionTokens ?? '未知' }}</td>
              <td>{{ call.totalTokens ?? '未知' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </details>
</template>

<style scoped>
.execution { margin-top: 9px; font-size: var(--font-caption); white-space: normal; color: var(--muted); }
.execution summary { gap: 6px; flex-wrap: wrap; width: fit-content; max-width: 100%; padding: 2px 0; overflow-wrap: anywhere; }
.execution summary:hover { color: var(--text); }
.execution summary span + span::before { content: '·'; margin-right: 6px; }
.execution[open] svg { transform: rotate(90deg); }
section { margin-top: 7px; padding: 12px; background: var(--panel); border: 1px solid var(--border); border-radius: 10px; }
.parameters { display: flex; gap: 4px 16px; flex-wrap: wrap; overflow-wrap: anywhere; }
.usage { overflow-x: auto; margin-top: 6px; }
table { border-collapse: collapse; width: 100%; min-width: 25em; text-align: right; font-variant-numeric: tabular-nums; }
td, th { padding: calc(4px * var(--density)) 4px; white-space: nowrap; }
th { font-weight: 500; }
td { color: var(--secondary-text); border-top: 1px solid var(--border); }
td:first-child, th:first-child { min-width: 10em; text-align: left; overflow-wrap: anywhere; white-space: normal; }
</style>

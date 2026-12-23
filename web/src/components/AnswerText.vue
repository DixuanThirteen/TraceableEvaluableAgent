<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ text: string }>()

// 只识别单独成行的代码围栏，未闭合时保留原文。所有片段都由 Vue 插值转义。
const blocks = computed(() => {
  const result: ({ code: string } | { spans: string[] })[] = []
  const lines = props.text.split(/\r?\n/)
  let start = 0
  let opening = -1
  function prose(end: number) {
    if (end > start) result.push({ spans: lines.slice(start, end).join('\n').split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/g) })
  }
  for (const [i, line] of lines.entries()) {
    if (opening < 0) {
      if (/^ {0,3}```[^`]*$/.test(line)) opening = i
    } else if (/^ {0,3}```\s*$/.test(line)) {
      prose(opening)
      result.push({ code: lines.slice(opening + 1, i).join('\n') })
      start = i + 1
      opening = -1
    }
  }
  prose(opening < 0 ? lines.length : opening)
  if (opening >= 0) result.push({ spans: [lines.slice(opening).join('\n')] })
  return result
})
</script>

<template>
  <div class="answer">
    <template v-for="(block, i) in blocks" :key="i">
      <pre v-if="'code' in block" tabindex="0" aria-label="代码块"><code>{{ block.code }}</code></pre>
      <p v-else>
        <template v-for="(span, index) in block.spans" :key="index">
          <template v-if="index % 2 === 0">{{ span }}</template>
          <code v-else-if="span.startsWith('`')">{{ span.slice(1, -1) }}</code>
          <strong v-else>{{ span.slice(2, -2) }}</strong>
        </template>
      </p>
    </template>
  </div>
</template>

<style scoped>
.answer { min-width: 0; max-width: 100%; }
.answer > * + * { margin-top: var(--row-space); }
pre { white-space: pre; border-radius: 8px; border: 1px solid var(--border); padding: var(--space); }
p code { padding: 1px 4px; background: var(--hover); border-radius: 4px; color: var(--accent); }
strong { color: var(--strong); font-weight: 650; }
</style>

<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ text: string }>()

// 捕获组将粗体和行内代码保留在奇数位。含代码围栏时整段按纯文本展示，避免改写代码。
// 所有片段都由 Vue 插值转义，模型输出的链接和 HTML 不会变成可操作的元素。
const spans = computed(() => props.text.includes('```')
  ? [props.text]
  : props.text.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/g))
</script>

<template>
  <p>
    <template v-for="(span, index) in spans" :key="index">
      <template v-if="index % 2 === 0">{{ span }}</template>
      <code v-else-if="span.startsWith('`')">{{ span.slice(1, -1) }}</code>
      <strong v-else>{{ span.slice(2, -2) }}</strong>
    </template>
  </p>
</template>

<style scoped>
code { padding: 1px 4px; background: #ffffff0c; border-radius: 4px; color: #bed6ff; }
strong { color: #f3f6fc; font-weight: 650; }
</style>

<script setup lang="ts">
import { onUnmounted, ref } from 'vue'
import { Copy } from '@lucide/vue'

const props = defineProps<{ text: string; label: string }>()
const result = ref('')
let timer: ReturnType<typeof setTimeout>
onUnmounted(() => clearTimeout(timer))
async function copy() {
  try {
    await navigator.clipboard.writeText(props.text)
    result.value = '已复制'
  } catch {
    result.value = '复制失败，请手动选择文本'
  }
  clearTimeout(timer)
  timer = setTimeout(() => { result.value = '' }, 2500)
}
</script>

<template>
  <button type="button" class="copy-text" :title="label" :aria-label="label" @click="copy">
    <Copy :size="13" /><span role="status">{{ result || label }}</span>
  </button>
</template>

<style scoped>
.copy-text { font-size: var(--font-caption); padding: 3px 6px; color: var(--muted); white-space: normal; gap: 4px; }
.copy-text:hover { background: var(--hover); color: var(--strong); }
</style>

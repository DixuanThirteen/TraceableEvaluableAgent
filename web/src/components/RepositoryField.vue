<script setup lang="ts">
import { BookMarked } from '@lucide/vue'
import { parsePrReference } from '../query'

defineProps<{ repository: string; disabled?: boolean }>()
const emit = defineEmits<{ change: [repository: string]; pick: [number: number] }>()

function paste(event: ClipboardEvent) {
  const reference = parsePrReference(event.clipboardData?.getData('text/plain') ?? '')
  if (!reference) return
  event.preventDefault()
  // 切换仓库会清除旧编号，因此要在仓库更新后再选中链接中的 PR。
  emit('change', reference.repository)
  emit('pick', reference.number)
}
</script>

<template>
  <label>
    GitHub 公开仓库
    <span class="field">
      <BookMarked :size="16" />
      <input :value="repository" placeholder="owner/repo 或 PR 链接" autocomplete="off"
        @input="emit('change', ($event.target as HTMLInputElement).value)" @paste="paste"
        :disabled="disabled" spellcheck="false" required />
    </span>
  </label>
</template>

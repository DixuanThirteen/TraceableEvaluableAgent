<script setup lang="ts">
import { ref } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import CopyText from './CopyText.vue'

const props = defineProps<{ initial: string }>()
const emit = defineEmits<{ change: [value: string] }>()
const text = ref(props.initial)
const status = ref('')
const saving = ref(false)

async function save() {
  saving.value = true
  try {
    status.value = await invoke<boolean>('save_changelog', { markdown: text.value }) ? '已保存' : ''
  } catch (error) {
    status.value = String(error)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <section>
    <textarea v-model="text" aria-label="编辑 Markdown 发布说明" rows="10" maxlength="32000"
      :readonly="saving" @input="status = ''; emit('change', ($event.target as HTMLTextAreaElement).value)" />
    <div>
      <CopyText :text="text" label="复制 Markdown" />
      <button type="button" class="secondary" :disabled="saving || !text.trim()" @click="save">另存为 .md</button>
      <span role="status">{{ status || (text !== initial ? '已编辑，原始证据保持不变' : '') }}</span>
    </div>
  </section>
</template>

<style scoped>
section { margin: 10px 0; }
textarea { width: 100%; box-sizing: border-box; resize: vertical; padding: 12px; background: var(--field); color: var(--text); border: 1px solid var(--border); border-radius: 8px; font: 14px/1.6 Consolas, monospace; }
div { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-top: 6px; color: var(--muted); font-size: var(--font-small); }
</style>

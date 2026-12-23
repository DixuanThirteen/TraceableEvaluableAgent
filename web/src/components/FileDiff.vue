<script setup lang="ts">
import { ref } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import CopyText from './CopyText.vue'
import { guidance } from '../taskEvidence'

const props = defineProps<{ repository: string; number: number; filename: string }>()
const open = ref(false)
const loading = ref(false)
const error = ref('')
interface Diff { patch: string; additions: number; deletions: number; truncated: boolean }
const diff = ref<Diff>()
async function load() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    diff.value = await invoke<Diff>('pr_file_diff', { repository: props.repository, number: props.number, filename: props.filename })
  } catch (e) {
    error.value = String(e)
  } finally {
    loading.value = false
  }
}
function toggle() {
  open.value = !open.value
  if (open.value && !diff.value) void load()
}
</script>

<template>
  <div class="diff">
    <button :aria-expanded="open" @click="toggle">{{ open ? '收起差异' : '联网查看当前差异' }}</button>
    <div v-if="open">
      <p>实时读取 GitHub 当前版本，可能与原任务不同。仅在本次预览中显示。</p>
      <p v-if="loading" role="status">正在读取差异…</p>
      <p v-else-if="error" role="alert">{{ error }} {{ guidance(error) }}<button @click="load">重试</button></p>
      <template v-else-if="diff">
        <div class="counts">
          <span class="added">+{{ diff.additions }}</span><span class="removed">−{{ diff.deletions }}</span>
          <CopyText v-if="diff.patch" :text="diff.patch" label="复制片段" />
          <button @click="load">刷新</button>
        </div>
        <pre v-if="diff.patch" tabindex="0"><code v-for="(line, i) in diff.patch.split('\n')" :key="i"
          :class="{ added: line.startsWith('+'), removed: line.startsWith('-') }">{{ line + '\n' }}</code></pre>
        <p v-else>GitHub 没有返回文本差异，文件可能为二进制。请打开 PR 来源核对。</p>
        <p v-if="diff.truncated">预览已截断，请打开 PR 来源查看完整变更。</p>
      </template>
    </div>
  </div>
</template>

<style scoped>
.diff { grid-column: 1 / -1; min-width: 0; color: var(--muted); font-size: var(--font-caption); }
button { color: var(--accent); padding: 2px 0; }
.counts { display: flex; align-items: center; gap: 8px; margin-block: 6px; }
pre { max-height: 240px; margin: 4px 0; color: var(--text); }
.added { color: var(--green); }
.removed { color: var(--danger); }
</style>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, useTemplateRef } from 'vue'
import { Channel, invoke } from '@tauri-apps/api/core'
import { Check, Copy, ExternalLink, KeyRound, LoaderCircle, X } from '@lucide/vue'
import type { Mode } from '../connections'

const props = defineProps<{ local: boolean }>()
const emit = defineEmits<{ success: [mode: Mode]; failed: [message: string] }>()
const dialog = useTemplateRef('dialog')
const text = useTemplateRef('text')
const code = ref('')
const copied = ref(false)
const manual = ref(false)
const opened = ref(false)
const busy = ref(false)
const error = ref('')
let id = ''
let timer: ReturnType<typeof setTimeout> | undefined

onMounted(async () => {
  dialog.value?.showModal()
  try {
    id = crypto.randomUUID()
    const onCode = new Channel<string>()
    onCode.onmessage = value => { code.value = value }
    const mode = await invoke<Mode>('authorize_github', { id, local: props.local, onCode })
    emit('success', mode)
  } catch (e) {
    emit('failed', typeof e === 'string' ? e : 'GitHub 授权失败，请重试。')
  } finally {
    id = ''
  }
})

async function cancel() {
  if (!id) return
  try {
    await invoke('cancel_github_login', { id })
  } catch {
    error.value = '无法取消授权，请重试。'
  }
}

onBeforeUnmount(() => {
  void cancel()
  id = ''
  clearTimeout(timer)
  dialog.value?.close()
})

async function copy() {
  clearTimeout(timer)
  copied.value = false
  try {
    await navigator.clipboard.writeText(code.value)
    if (!id) return
    manual.value = false
    copied.value = true
    timer = setTimeout(() => { copied.value = false }, 2500)
  } catch {
    if (!text.value) return
    text.value.focus()
    window.getSelection()?.selectAllChildren(text.value)
    manual.value = true
  }
}

async function act(open: boolean) {
  if (busy.value || !code.value || !id) return
  busy.value = true
  error.value = ''
  try {
    if (!open || (!opened.value && !manual.value)) {
      await copy()
      if (!open || manual.value || !id) return
    }
    await invoke('open_github_device_page', { id })
    opened.value = true
  } catch {
    error.value = '无法打开浏览器，请手动前往 github.com/login/device。'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <dialog ref="dialog" aria-labelledby="device-title" aria-describedby="device-hint" @cancel.prevent.stop="cancel">
    <header>
      <span class="key"><KeyRound :size="19" /></span>
      <h2 id="device-title" tabindex="-1" autofocus>GitHub 设备授权</h2>
      <button class="icon-button trailing" aria-label="关闭并取消授权" @click="cancel"><X :size="18" /></button>
    </header>
    <p id="device-hint">在 <strong>github.com/login/device</strong> 粘贴授权码，核对账号和应用。</p>
    <div class="challenge" aria-live="polite">
      <template v-if="code">
        <code ref="text" data-device-code tabindex="0">{{ code }}</code>
        <button class="icon-button copy" aria-label="复制授权码" :title="copied ? '已复制' : '复制授权码'"
          :disabled="busy" @click="act(false)">
          <Check v-if="copied" class="ok" :size="20" /><Copy v-else :size="19" />
        </button>
      </template>
      <template v-else><LoaderCircle class="spin" :size="18" />正在获取 GitHub 授权码…</template>
    </div>
    <p v-if="error" role="alert" class="error-text">{{ error }}</p>
    <p v-else role="status" :class="{ ok: copied }">
      <template v-if="manual">已选中授权码，请按 Ctrl+C 复制后再打开 GitHub。</template>
      <template v-else-if="copied">授权码已复制</template>
      <template v-else-if="opened">等待 GitHub 确认，授权成功后将自动连接。</template>
      <template v-else>请勿将授权码发给他人。</template>
    </p>
    <footer>
      <button class="secondary" @click="cancel">取消授权</button>
      <button class="primary" :disabled="!code || busy" @click="act(true)">
        {{ opened ? '重新打开 GitHub' : manual ? '打开 GitHub' : '复制并打开 GitHub' }}
        <ExternalLink :size="15" />
      </button>
    </footer>
  </dialog>
</template>

<style scoped>
dialog {
  width: min(440px, 94vw); max-width: 94vw; max-height: 94dvh; overflow: auto;
  padding: 22px 24px; border: 1px solid var(--border); border-radius: 16px;
  color: var(--text); background: var(--dialog); box-shadow: 0 20px 60px var(--shadow);
  font-size: var(--font-small);
}
dialog::backdrop { background: var(--scrim); }
header, footer, .challenge { display: flex; align-items: center; gap: 10px; }
.key { display: grid; place-items: center; width: 34px; height: 34px; border-radius: 10px; background: var(--tint); color: var(--accent); }
h2 { font-size: var(--font-title); color: var(--strong); outline: none; }
p { margin-top: 10px; color: var(--muted); line-height: 1.6; }
strong { color: var(--text); font-weight: 600; }
.challenge {
  margin-top: 16px; justify-content: center; gap: 16px; min-height: 82px;
  background: var(--field); border: 1px solid var(--border); border-radius: 12px; color: var(--muted);
}
code {
  color: var(--strong); font: 700 clamp(26px, 8vw, 2.75rem)/1.2 Consolas, monospace;
  letter-spacing: .08em; user-select: all; white-space: nowrap;
}
.copy { width: 36px; height: 36px; color: var(--accent); background: var(--tint); }
.copy:hover { background: var(--tint-strong); }
.ok { color: var(--green); }
.error-text { color: var(--danger); }
footer { justify-content: flex-end; flex-wrap: wrap; margin-top: 20px; }
footer button { min-height: 36px; }
@media (max-height: 410px), (max-width: 420px) {
  dialog { padding: 12px 16px; }
  .challenge { min-height: 62px; gap: 8px; }
  p, .challenge, footer { margin-top: 8px; }
  footer button { padding-inline: 10px; }
}
</style>

<script setup lang="ts">
import { nextTick, ref, useTemplateRef } from 'vue'
import { invoke } from '@tauri-apps/api/core'

interface AppInfo {
  name: string
  version: string
}

interface Message {
  role: 'user' | 'assistant' | 'error'
  text: string
}

const appInfo = ref<AppInfo | null>(null)
const infoOpen = ref(false)
const infoLoading = ref(false)
const infoError = ref('')

async function toggleAppInfo() {
  infoOpen.value = !infoOpen.value
  if (!infoOpen.value || infoLoading.value) return

  infoLoading.value = true
  infoError.value = ''

  try {
    appInfo.value = await invoke<AppInfo>('get_app_info')
  } catch (error) {
    infoError.value = String(error)
  } finally {
    infoLoading.value = false
  }
}

const messages = ref<Message[]>([])
const llmPrompt = ref('')
const llmLoading = ref(false)
const conversation = useTemplateRef('conversation')

async function scrollToLatest() {
  await nextTick()
  const region = conversation.value
  if (region) region.scrollTop = region.scrollHeight
}

async function sendToLlm() {
  const prompt = llmPrompt.value.trim()
  if (!prompt || llmLoading.value) return

  messages.value.push({ role: 'user', text: prompt })
  llmPrompt.value = ''
  llmLoading.value = true
  void scrollToLatest()

  try {
    const reply = await invoke<{ answer: string }>('ask_llm', { prompt })
    messages.value.push({ role: 'assistant', text: reply.answer })
  } catch (error) {
    messages.value.push({ role: 'error', text: String(error) })
  } finally {
    llmLoading.value = false
    void scrollToLatest()
  }
}

function handleEnter(event: KeyboardEvent) {
  if (event.shiftKey || event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  void sendToLlm()
}
</script>

<template>
  <div class="desktop">
    <aside class="rail" aria-label="应用">
      <div class="rail-mark" aria-hidden="true"><span class="chat-icon"></span></div>

      <div class="info-control" @keydown.esc="infoOpen = false">
        <button
          class="info-button"
          type="button"
          title="获取应用信息"
          aria-label="获取应用信息"
          aria-controls="app-info"
          :aria-expanded="infoOpen"
          @click="toggleAppInfo"
        >
          <span class="info-icon" aria-hidden="true">i</span>
        </button>

        <section v-show="infoOpen" id="app-info" class="info-panel" aria-label="应用信息">
          <h2>应用信息</h2>
          <p v-if="infoLoading" role="status">正在获取…</p>
          <p v-else-if="infoError" class="error-text" role="alert">{{ infoError }}</p>
          <dl v-else-if="appInfo">
            <dt>名称</dt>
            <dd>{{ appInfo.name }}</dd>
            <dt>版本</dt>
            <dd>{{ appInfo.version }}</dd>
          </dl>
        </section>
      </div>
    </aside>

    <main class="workspace">
      <header class="workspace-header">
        <span class="chat-icon" aria-hidden="true"></span>
        <h1>模型问答</h1>
      </header>

      <div ref="conversation" class="conversation" role="log" aria-label="对话消息">
        <div v-if="!messages.length" class="empty-state">
          <p>有什么想问的？</p>
        </div>

        <div v-else class="message-list">
          <article
            v-for="(message, index) in messages"
            :key="index"
            class="message"
            :class="'message--' + message.role"
          >
            <p v-if="message.role === 'error'" role="alert">发送失败。{{ message.text }}</p>
            <p v-else :aria-label="message.role === 'user' ? '你的问题' : '模型回复'">
              {{ message.text }}
            </p>
          </article>

          <p v-if="llmLoading" class="pending" role="status">
            <span aria-hidden="true"></span>
            正在等待模型回复
          </p>
        </div>
      </div>

      <div class="composer-area">
        <form class="composer" @submit.prevent="sendToLlm">
          <textarea
            v-model="llmPrompt"
            aria-label="你的问题"
            rows="2"
            placeholder="输入你的问题…"
            @keydown.enter="handleEnter"
          ></textarea>

          <div class="composer-actions">
            <span class="keyboard-hint">Shift + Enter 换行</span>
            <button
              class="send-button"
              type="submit"
              aria-label="发送"
              title="发送"
              :disabled="llmLoading || !llmPrompt.trim()"
            >
              <span v-if="llmLoading" class="spinner" aria-hidden="true"></span>
              <span v-else class="send-arrow" aria-hidden="true"></span>
            </button>
          </div>
        </form>
      </div>
    </main>
  </div>
</template>

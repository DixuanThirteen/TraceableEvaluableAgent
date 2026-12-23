<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import { Download, GitPullRequest, RefreshCw } from '@lucide/vue'

interface AppInfo {
  name: string
  version: string
  dataDir: string
  diagnostics: {
    os: string
    arch: string
    mode: 'development' | 'installed'
    agentAvailable: boolean
    mcpAvailable: boolean
    historyExists: boolean
  }
}

const info = ref<AppInfo>()
const busy = ref(false)
const error = ref('')
const saved = ref('')

async function load() {
  busy.value = true
  error.value = ''
  try {
    const result = await invoke<AppInfo>('get_app_info')
    if (!result.diagnostics) throw new Error()
    info.value = result
  } catch {
    error.value = '无法读取应用信息，请重新启动最新版本后重试。'
  } finally {
    busy.value = false
  }
}

async function exportReport() {
  busy.value = true
  error.value = saved.value = ''
  try {
    saved.value = await invoke<string>('export_diagnostics')
  } catch {
    error.value = '导出失败，请确认下载目录存在且允许写入，然后重试。'
  } finally {
    busy.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="about">
    <template v-if="info">
      <div class="identity">
        <div class="brand-icon"><GitPullRequest :size="24" /></div>
        <div><strong>Trace Agent</strong><p>{{ info.name }}</p></div>
        <span>v{{ info.version }}</span>
      </div>
      <h4>数据目录</h4>
      <code dir="auto" tabindex="0">{{ info.dataDir }}</code>
      <div class="title">
        <h4>本机诊断</h4>
        <button class="icon-button" :disabled="busy" aria-label="刷新诊断" title="刷新诊断" @click="load">
          <RefreshCw :size="15" :class="{ spin: busy }" />
        </button>
      </div>
      <dl>
        <div><dt>运行环境</dt><dd>{{ info.diagnostics.os }} · {{ info.diagnostics.arch }} · {{ info.diagnostics.mode === 'development' ? '开发版' : '安装版' }}</dd></div>
        <div><dt>Agent 运行文件</dt><dd :class="{ missing: !info.diagnostics.agentAvailable }">{{ info.diagnostics.agentAvailable ? '已找到' : '未找到' }}</dd></div>
        <div><dt>MCP 运行文件</dt><dd :class="{ missing: !info.diagnostics.mcpAvailable }">{{ info.diagnostics.mcpAvailable ? '已找到' : '未找到' }}</dd></div>
        <div><dt>历史数据库</dt><dd>{{ info.diagnostics.historyExists ? '已找到' : '尚未创建' }}</dd></div>
      </dl>
      <p>导出到下载目录的 JSON 仅包含应用版本、运行环境和文件状态。不会导出路径、密钥、模型配置或聊天内容。</p>
      <button class="secondary" :disabled="busy" @click="exportReport"><Download :size="15" />导出脱敏诊断</button>
    </template>
    <p v-else-if="busy" role="status">正在读取应用信息…</p>
    <p v-if="error" class="error-text" role="alert">{{ error }}</p>
    <button v-if="!info && !busy" class="secondary" @click="load">重试</button>
    <p v-if="saved" class="saved" role="status">诊断文件已保存至 <bdi>{{ saved }}</bdi></p>
  </div>
</template>

<style scoped>
.about { overflow-wrap: anywhere; font-size: var(--font-small); }
.identity, .title, dl div { display: flex; align-items: center; gap: 8px 12px; flex-wrap: wrap; }
.identity .brand-icon { width: 42px; height: 42px; border-radius: 12px; }
.identity strong { font-size: var(--font-title); font-weight: 600; }
.identity span { background: var(--tint); color: var(--accent); border-radius: 20px; padding: 3px 10px; margin-left: auto; }
h4 { margin: 0; font-size: var(--font-body); font-weight: 600; }
.about > h4, .title { margin: var(--space) 0 8px; }
p:not(.error-text, .saved), dt { color: var(--muted); }
code, dl { display: block; margin: 0; background: var(--card); border: 1px solid var(--border); border-radius: 10px; }
code { padding: var(--row-space) 12px; white-space: pre-wrap; user-select: all; }
dl { margin-bottom: var(--space); padding: 0 12px; }
dl div { justify-content: space-between; padding: var(--row-space) 0; }
dl div + div { border-top: 1px solid var(--border); }
dd { margin: 0; }
.missing { color: var(--warning); }
.saved { color: var(--green); }
.secondary, .saved, .error-text { margin-top: 12px; }
</style>

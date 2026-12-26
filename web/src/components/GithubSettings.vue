<script setup lang="ts">
import { computed, nextTick, onMounted, ref, useTemplateRef } from 'vue'
import GithubDeviceDialog from './GithubDeviceDialog.vue'
import { invoke } from '@tauri-apps/api/core'
import { ExternalLink, LoaderCircle, PlugZap } from '@lucide/vue'
import { checkGithub, checkState, githubCheck, type Mode, type WriteAccess } from '../connections'

const input = useTemplateRef('password')
const clearButton = useTemplateRef('clearButton')
const cancelButton = useTemplateRef('cancelButton')
const checkButton = useTemplateRef('checkButton')
const mode = ref<Mode>()
const deviceFlow = ref(false)
const opening = ref(false)
const showHint = ref(false)
const login = ref(false)
const authButton = useTemplateRef('authButton')
const notice = ref('')
const local = ref(false)
const dirty = ref(false)
const confirming = ref(false)
const saving = ref(false)
const error = ref('')
const draft = checkState<WriteAccess>()
const state = computed(() => dirty.value ? draft : githubCheck)
const busy = computed(() => saving.value || state.value.running || opening.value || login.value)
const labels = { anonymous: '匿名读取', session: '已设置 · 仅本次使用', local: '已设置 · 本机保存' }
const access = computed(() => {
  if (!dirty.value && mode.value === 'anonymous') return '不可用 · 需要令牌'
  if (state.value.last?.error?.includes('HTTP 401')) return '不可用 · 令牌无效或已过期'
  if (state.value.last?.error) return '待验证 · 请先解决连接问题'
  if (state.value.last?.value === 'restricted') return '不可用 · 令牌缺少公开仓库写权限'
  return '待验证'
})

async function load() {
  error.value = ''
  try {
    const settings = await invoke<{ mode: Mode; deviceFlow: boolean }>('get_github_settings')
    mode.value = settings.mode
    deviceFlow.value = settings.deviceFlow
    local.value = mode.value === 'local'
  } catch {
    error.value = '无法读取 GitHub 凭据，请检查 Windows 凭据管理器。'
  }
}
onMounted(load)

async function createToken() {
  if (busy.value) return
  opening.value = true
  error.value = notice.value = ''
  try {
    await invoke('open_github_token_page')
    showHint.value = true
  } catch {
    error.value = '无法打开 GitHub，请检查系统默认浏览器后重试。'
  } finally {
    opening.value = false
    restoreFocus(input.value)
  }
}

function authorize() {
  if (busy.value || dirty.value || !deviceFlow.value) return
  showHint.value = false
  error.value = notice.value = ''
  login.value = true
}

function finishLogin(result?: Mode, message = '') {
  login.value = false
  if (result) {
    mode.value = result
    githubCheck.last = undefined
    notice.value = 'GitHub 已授权，可以检查连接。'
  } else {
    error.value = message
  }
  restoreFocus(authButton.value)
}

function confirmClear(show: boolean) {
  confirming.value = show
  void nextTick(() => (show ? cancelButton : clearButton).value?.focus())
}

// 控件在请求期间会禁用。用户已切换分类或主动移动焦点时，不抢回焦点。
function restoreFocus(target: HTMLElement | null) {
  void nextTick(() => {
    if (!target?.isConnected || target.closest('[inert]')) return
    if (document.activeElement === document.body || document.activeElement === target.closest('dialog')) {
      target.focus()
    }
  })
}

function change() {
  showHint.value = false
  notice.value = ''
  dirty.value = !!input.value?.value
  draft.last = undefined
  confirming.value = false
  error.value = ''
}

function token() {
  const key = input.value?.value.trim()
  if (!key || !/^[!-~]{1,2560}$/.test(key)) {
    error.value = '请输入有效的令牌，不能包含空格或非 ASCII 字符。'
    input.value?.focus()
    return
  }
  return key
}

async function check() {
  error.value = ''
  const key = dirty.value ? token() : null
  if (key === undefined) return
  await checkGithub(state.value, key)
  restoreFocus(checkButton.value)
}

async function save(clear: boolean) {
  const key = clear ? null : token()
  if (key === undefined || busy.value) return
  saving.value = true
  try {
    mode.value = await invoke<Mode>('save_github_token', { token: key, local: local.value })
    githubCheck.last = clear ? undefined : draft.last
    if (input.value) input.value.value = ''
    change()
  } catch (e) {
    error.value = typeof e === 'string' ? e : '无法更新 GitHub 令牌。'
  } finally {
    saving.value = false
    restoreFocus(confirming.value ? cancelButton.value : input.value)
  }
}
</script>

<template>
  <div class="github">
    <p>公开仓库可匿名读取。配置令牌后，PR 选择和查询会使用该令牌访问 api.github.com。</p>
    <div v-if="error" class="error-text" role="alert">{{ error }}</div>
    <button v-if="!mode && error" class="secondary" @click="load">重试</button>
    <template v-if="mode">
      <fieldset :disabled="busy">
        <div v-if="deviceFlow && !dirty && !confirming" class="row">
          <button type="button" ref="authButton" class="primary authorize" @click="authorize">
            浏览器授权<ExternalLink :size="13" />
          </button>
          <span>{{ mode === 'anonymous' ? '获取 8 位授权码' : '授权后将替换当前令牌' }} · {{ local ? '令牌保存到本机' : '令牌仅本次使用' }}</span>
        </div>
        <div class="row">
          <strong>个人访问令牌</strong>
          <button type="button" class="token-link" :disabled="confirming" @click="createToken">
            创建令牌<ExternalLink :size="13" />
          </button>
          <span class="trailing">{{ labels[mode] }}</span>
        </div>
        <p v-if="showHint" role="status">请在 GitHub 核对账号，仅授权需要的公开仓库。读取日志需要 Actions 读取权限，重跑失败作业需要 Actions 写入权限。生成后复制令牌，粘贴到下方并保存。</p>
        <input ref="password" type="password" aria-label="GitHub 个人访问令牌" autocomplete="off" spellcheck="false"
          maxlength="2560" :placeholder="mode === 'anonymous' ? '输入令牌，可选' : '••••••••   输入新令牌可替换'" @input="change" />
        <div class="row">
          <label><input type="checkbox" v-model="local" />使用 Windows 凭据管理器保存</label>
          <button v-if="mode !== 'anonymous' && !confirming" ref="clearButton" class="clear" @click="confirmClear(true)">清除令牌</button>
          <button class="primary trailing" :disabled="!dirty || confirming" @click="save(false)">保存令牌</button>
        </div>
        <p v-if="mode === 'local' && !local && dirty" class="warn">保存后将删除原本机令牌，退出应用后恢复匿名读取。</p>
        <div v-if="confirming" class="row" role="group" aria-label="清除令牌并恢复匿名读取" @keydown.esc.prevent.stop="confirmClear(false)">
          清除令牌并恢复匿名读取？
          <button ref="cancelButton" class="secondary" @click="confirmClear(false)">取消</button>
          <button class="secondary clear" @click="save(true)">确认清除</button>
        </div>
      </fieldset>
      <GithubDeviceDialog v-if="login" :local="local" @success="finishLogin" @failed="finishLogin(undefined, $event)" />
      <p v-else-if="notice" role="status" class="ok">{{ notice }}</p>
      <section>
        <div class="row">
          <strong>{{ dirty ? '新令牌检测 · 尚未保存' : '连接与权限' }}</strong>
          <button ref="checkButton" class="secondary trailing" :disabled="busy" @click="check">
            <LoaderCircle v-if="state.running" class="spin" :size="14" /><PlugZap v-else :size="14" />
            {{ state.running ? '检测中…' : '检查连接' }}
          </button>
        </div>
        <p>只读取公开样例 octocat/Hello-World 的 PR 列表，不执行任何写操作。</p>
        <div role="status">
          <div class="line">公开 PR 读取
            <span v-if="state.last?.value" class="ok">通过</span>
            <span v-else-if="state.last?.error" class="clear">未通过</span>
            <span v-else>未检测</span>
          </div>
          <div class="line">Actions 重跑<span>{{ access }}</span></div>
          <div class="line">创建发布<span>{{ access }}</span></div>
          <p v-if="state.last?.error" class="error-text">{{ state.last.error }}</p>
          <p v-if="state.last">上次检测 · {{ state.last.at }} · {{ state.last.elapsed }} ms</p>
        </div>
        <p>重跑需要 Actions 写权限，创建发布需要 Contents 写权限。实际权限取决于目标仓库。</p>
      </section>
    </template>
  </div>
</template>

<style scoped>
.github { display: grid; gap: 16px; font-size: var(--font-small); }
p, span, label { color: var(--muted); line-height: 1.65; }
fieldset, section { min-width: 0; margin: 0; border-radius: 12px; border: 1px solid var(--border); background: var(--card); padding: 16px; display: grid; gap: 12px; }
strong { font-size: var(--font-body); }
.token-link { color: var(--accent); font-size: var(--font-caption); gap: 4px; padding: 4px; }
.token-link:hover { text-decoration: underline; }
.authorize { font-weight: 600; }
fieldset { grid-template-columns: minmax(0, 1fr); }
.row, label, .line { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.line { padding: 10px 0; border-top: 1px solid var(--border); justify-content: space-between; }
.line span, .warn { color: var(--warning); }
.ok { color: var(--green) !important; }
.clear, .error-text { color: var(--danger) !important; }
input[type=password] { height: 36px; border: 1px solid var(--control-border); background: var(--field); padding: 0 10px; border-radius: 8px; }
input[type=password]:focus { border-color: var(--accent); }
input[type=checkbox] { width: auto; }
</style>

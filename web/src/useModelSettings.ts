import { invoke } from '@tauri-apps/api/core'
import { computed, reactive, ref, shallowRef } from 'vue'
import { defaultCapabilities, thinkingConflict, type Capabilities, type Generation, type Thinking } from './thinking'

interface ModelOptions {
  model: string
  capabilities?: Capabilities
  generation?: Generation
}

export interface Profile extends ModelOptions {
  id: string
  name: string
  apiType: 'chat_completions'
  baseUrl: string
  thinking: Thinking
  storage: 'session' | 'local'
  hasKey: boolean
  keyError?: string
}

export interface Settings {
  revision: string
  profiles: Profile[]
  selectedId: string | null
  environment: (ModelOptions & { baseUrl: string; origin: 'dotenv' | 'process' }) | null
  source: 'profile' | 'environment' | 'missing'
}

type Fields = Required<Omit<Profile, 'id' | 'hasKey' | 'keyError'>>
type Draft = Fields & { id: string | null; apiKey: string | null }

export function fieldsFor(profile: Profile | null): Fields {
  const model = profile?.model ?? ''
  const capabilities = profile?.capabilities ?? defaultCapabilities(model)
  return {
    name: profile?.name ?? '',
    apiType: 'chat_completions',
    baseUrl: profile?.baseUrl ?? '',
    model,
    // 编辑草稿不能改变正在使用的模型，也不能影响取消编辑后重新打开的表单。
    capabilities: { ...capabilities, levels: [...capabilities.levels] },
    generation: { ...profile?.generation },
    thinking: profile?.thinking ?? 'default',
    storage: profile?.storage ?? 'session',
  }
}

// 与桌面壳一致，按包含版本路径的规范地址绑定密钥。显示浏览器解析出的实际主机和端口。
export function endpoint(value: string) {
  const url = value.trim()
  if (url.length > 2048 || !/^https?:\/\/[^/]/i.test(url) || /[\s\p{Cc}\\?#]/u.test(url)) return null
  if (url.split('/')[2].includes('@')) return null
  try {
    const parsed = new URL(url)
    const host = parsed.hostname
    const loopback = host === 'localhost' || host === '[::1]' || /^127(\.\d+){3}$/.test(host)
    const baseUrl = parsed.href.replace(/\/+$/, '')
    if (baseUrl.length > 2048 || parsed.port === '0' || (parsed.protocol === 'http:' && !loopback)) return null
    return { baseUrl, host: parsed.host }
  } catch {
    return null
  }
}

export function retainsKey(profile: Profile | null, baseUrl: string) {
  const bound = profile?.hasKey && endpoint(profile.baseUrl)
  return !!bound && bound.baseUrl === endpoint(baseUrl)?.baseUrl
}

// 仅在获取列表、检测或保存时从密码框读取密钥，不放进应用状态或配置列表。
export function prepareDraft(profile: Profile | null, fields: Fields, secret: string, action: 'list' | 'save' | 'check'): Draft | string {
  const url = endpoint(fields.baseUrl)
  const name = fields.name.trim()
  const apiKey = secret.trim()
  // 保留零宽字符（包括 BOM）供下面的校验识别，与桌面端的 trim 一致。
  const model = fields.model.replace(/^\p{White_Space}+|\p{White_Space}+$/gu, '')
  if (action === 'save' && !name) return '请填写显示名。'
  if (!url) return '请输入有效的 HTTPS 服务地址。本机服务可使用 HTTP。'
  if (!apiKey && !retainsKey(profile, fields.baseUrl)) return '请为当前地址填写 API Key。'
  if (secret && !/^[!-~]{1,2560}$/.test(apiKey)) return '请检查 API Key，不能包含空格或非 ASCII 字符。'
  if (action === 'list') {
    // 模型列表与生成参数无关，允许在模型 ID 尚未选定时获取列表。
    return { ...fields, id: profile?.id ?? null, name, baseUrl: url.baseUrl, apiKey: apiKey || null, model,
      thinking: 'default', capabilities: defaultCapabilities(model), generation: {} }
  }
  if (!model) return '请填写模型 ID，或从列表选择。'
  if ([...model].length > 256 || /[\p{C}\p{Z}]/u.test(model.replaceAll(' ', ''))) {
    return '请检查模型 ID，长度不能超过 256 个字符，也不能含有不可见字符。'
  }
  const conflict = thinkingConflict(model, fields.thinking, fields.capabilities, fields.generation, false)
  if (conflict) return conflict
  return { ...fields, id: profile?.id ?? null, name, baseUrl: url.baseUrl, apiKey: apiKey || null, model }
}

export function useModelSettings() {
  const data = shallowRef<Settings>()
  const busy = ref(false)
  const error = ref('')
  const selected = computed(() => data.value?.profiles.find(p => p.id === data.value?.selectedId))
  const ready = computed(() => !!data.value && data.value.source !== 'missing')
  const activeModel = computed(() => ready.value ? selected.value ?? data.value?.environment : undefined)
  const defaultThinking = computed<Thinking>(() => selected.value?.thinking ?? 'default')
  const capabilities = computed(() => activeModel.value?.capabilities ?? defaultCapabilities(activeModel.value?.model ?? ''))
  const generation = computed(() => {
    const options = activeModel.value?.generation
    return { ...options, timeoutSeconds: options?.timeoutSeconds ?? 45 }
  })
  const environmentLabel = computed(() => data.value?.environment?.origin === 'dotenv' ? '开发目录 .env' : '环境变量')
  const label = computed(() => {
    if (!data.value) return busy.value ? '读取中…' : '读取失败'
    if (data.value.source === 'environment') return environmentLabel.value + ' · ' + data.value.environment?.model
    if (selected.value?.keyError) return '密钥读取失败'
    if (!ready.value) return selected.value ? '待填写密钥' : '待配置模型'
    return selected.value?.name
  })

  async function update(command: string, args?: { id: string | null } | { draft: Draft }) {
    if (busy.value) return false
    busy.value = true
    error.value = ''
    try {
      data.value = await invoke<Settings>(command, args)
      return true
    } catch (reason) {
      if (command === 'get_model_settings') data.value = undefined
      error.value = typeof reason === 'string' ? reason : '无法更新模型设置，请重试。'
      return false
    } finally {
      busy.value = false
    }
  }

  return reactive({
    data, ready, label, environmentLabel, selected, activeModel, defaultThinking, capabilities, generation, busy, error,
    load: () => update('get_model_settings'),
    save: (draft: Draft) => update('save_model_profile', { draft }),
    select: (id: string | null) => update('select_model_profile', { id }),
    clear: (id: string) => update('clear_model_key', { id }),
    remove: (id: string) => update('delete_model_profile', { id }),
  })
}

export type ModelSettings = ReturnType<typeof useModelSettings>

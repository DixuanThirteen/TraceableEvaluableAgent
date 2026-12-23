import { beforeEach, expect, it, vi } from 'vitest'
import { defaultCapabilities, type Generation } from '../src/thinking'
import { endpoint, fieldsFor, prepareDraft, useModelSettings, type Profile, type Settings } from '../src/useModelSettings'

const invoke = vi.hoisted(() => vi.fn())
vi.mock('@tauri-apps/api/core', () => ({ invoke }))
beforeEach(() => invoke.mockReset())

const profile: Profile = {
  id: 'one', name: '开发', apiType: 'chat_completions', baseUrl: 'https://a.example/v1',
  model: 'one', thinking: 'medium', storage: 'local', hasKey: true,
}
const configured: Settings = {
  revision: 'initial',
  profiles: [profile], selectedId: profile.id, source: 'profile',
  environment: { baseUrl: 'https://b.example', model: 'two', origin: 'process' },
}

it('displays the normalized destination, allowing HTTP only for loopback services', () => {
  expect(endpoint(' HTTPS://A.Example:443/v1/// ')).toEqual({ host: 'a.example', baseUrl: profile.baseUrl })
  for (const host of ['127.0.0.1:1111', 'localhost', '[::1]:8080']) {
    expect(endpoint('http://' + host)?.host).toBe(host)
  }
  for (const address of [
    'localhost:8080', 'http://example.test', 'http://127.0.0.1.example', 'https://', 'file:///a',
    'https://a:b@host', 'https://@host', 'https://host#', 'https://host?', 'https://host:0',
    'https://host/a b', 'https://a\\b', 'https://host\nother',
  ]) expect(endpoint(address), address).toBeNull()
})

it('only reuses a key at its original service address, including path and port', () => {
  const fields = { ...fieldsFor(profile), storage: 'session' as const, model: 'two' }
  expect(prepareDraft(profile, fields, '', 'save')).toEqual({ ...fields, id: profile.id, apiKey: null })
  expect(prepareDraft({ ...profile, hasKey: false }, fields, '', 'save')).toContain('API Key')
  for (const baseUrl of ['https://b.example/v1', 'https://a.example/v2', 'https://a.example:8443/v1']) {
    fields.baseUrl = baseUrl
    expect(prepareDraft(profile, fields, '', 'list')).toContain('API Key')
    expect(prepareDraft(profile, fields, '', 'save')).toContain('API Key')
    expect(prepareDraft(profile, fields, 'new-secret', 'save')).toMatchObject({ baseUrl, apiKey: 'new-secret' })
  }
})

it('supports service discovery before choosing an ID and validates a manual entry before saving', () => {
  const fields = fieldsFor(null)
  fields.baseUrl = 'https://c.example/v1/'
  expect(prepareDraft(null, fields, 'key', 'list')).toMatchObject({
    id: null, apiKey: 'key', baseUrl: 'https://c.example/v1', thinking: 'default', storage: 'session',
  })
  expect(prepareDraft(null, fields, 'key', 'save')).toContain('显示名')
  fields.name = 'test'
  expect(prepareDraft(null, fields, 'key', 'save')).toContain('模型 ID')
  fields.model = ' other '
  expect(prepareDraft(null, fields, 'a b', 'save')).toContain('API Key')
  expect(prepareDraft(null, fields, 'key', 'save')).toMatchObject({ model: 'other' })
})

it('rejects non-printable model IDs before saving or checking', () => {
  const fields = fieldsFor(profile)
  for (const model of ['  ', 'abc\u200b', 'abc\ufeff', 'a\u00a0b', 'a\ue000', 'x'.repeat(257)]) {
    for (const action of ['save', 'check'] as const) {
      expect(prepareDraft(profile, { ...fields, model }, '', action)).toContain('模型 ID')
    }
  }
  const model = '厂商/模型 A'
  expect(prepareDraft(profile, { ...fields, model }, '', 'save')).toMatchObject({ model })
})

it('keeps only public settings and never falls back when a selected key is cleared', async () => {
  const settings = useModelSettings()
  const env = { ...configured, profiles: [], source: 'environment', selectedId: null }
  invoke.mockResolvedValueOnce(env)
  await settings.load()
  expect(settings.label).toBe('环境变量 · two')
  expect(settings.activeModel?.model).toBe('two')
  expect(settings.defaultThinking).toBe('default')
  expect(settings.capabilities).toEqual(defaultCapabilities('two'))
  expect(settings.generation).toEqual({ timeoutSeconds: 45 })
  expect(settings.ready).toBe(true)
  invoke.mockResolvedValueOnce(configured)
  const draft = { ...fieldsFor(profile), id: null, apiKey: 'fake-key-for-test' }
  await settings.save(draft)
  expect(invoke).toHaveBeenCalledWith('save_model_profile', { draft })
  expect(settings.label).toBe(profile.name)
  expect(settings.activeModel?.model).toBe('one')
  expect(settings.defaultThinking).toBe('medium')
  expect(JSON.stringify(settings)).not.toContain(draft.apiKey)
  invoke.mockResolvedValueOnce({ ...configured, profiles: [{ ...profile, hasKey: false }], source: 'missing' })
  await settings.clear(profile.id)
  expect(invoke).toHaveBeenCalledWith('clear_model_key', { id: profile.id })
  expect(settings.ready).toBe(false)
  expect(settings.label).toBe('待填写密钥')
  expect(settings.activeModel).toBeUndefined()
  invoke.mockResolvedValueOnce(env)
  await settings.remove(profile.id)
  expect(invoke).toHaveBeenCalledWith('delete_model_profile', { id: profile.id })
  expect(settings.ready).toBe(true)
  expect(settings.label).toBe('环境变量 · two')
})

it('keeps drafts isolated and restores capabilities and preferences across profile switches', async () => {
  const settings = useModelSettings()
  const saved: Profile = {
    ...profile, model: 'DeepSeek-Flash', thinking: 'off',
    capabilities: { levels: ['high'], canDisable: true, tools: 'defaultOnly', sampling: true },
    generation: { timeoutSeconds: 25, temperature: 0, maxTokens: 256, contextLength: 4096 },
  }
  invoke.mockResolvedValueOnce({ ...configured, profiles: [saved] }).mockResolvedValueOnce(configured)
  await settings.load()
  expect(settings.defaultThinking).toBe('off')
  const fields = fieldsFor(settings.selected!)
  fields.capabilities.levels.push('max')
  fields.generation.temperature = 1.25
  expect(settings.capabilities.levels).toEqual(['high'])
  expect(settings.generation.temperature).toBe(0)
  expect(prepareDraft(saved, fields, '', 'save')).toMatchObject({
    capabilities: { levels: ['high', 'max'], tools: 'defaultOnly' },
    generation: { timeoutSeconds: 25, temperature: 1.25 }, thinking: 'off',
  })
  await settings.load()
  expect(settings.defaultThinking).toBe('medium')
  expect(settings.capabilities.levels).toEqual(['low', 'medium', 'high', 'xhigh', 'ultra'])
  expect(settings.generation).toEqual({ timeoutSeconds: 45 })
})

it.each<[Generation, string]>([
  [{ timeoutSeconds: 0 }, '超时'],
  [{ timeoutSeconds: 301 }, '超时'],
  [{ timeoutSeconds: 3.5 }, '整数'],
  [{ maxTokens: 0 }, '最大输出'],
  [{ maxTokens: 131073 }, '最大输出'],
  [{ maxTokens: 500.1 }, '整数'],
  [{ contextLength: 1023 }, '上下文'],
  [{ contextLength: 2000001 }, '上下文'],
  [{ contextLength: 1500.5 }, '整数'],
  [{ contextLength: 2048, maxTokens: 2048 }, '小于'],
  [{ contextLength: 2048, maxTokens: 2049 }, '小于'],
  [{ temperature: -0.01 }, '温度'],
  [{ temperature: 2.01 }, '温度'],
  [{ topP: -0.01 }, 'Top P'],
  [{ topP: 1.01 }, 'Top P'],
  [{ topP: Number.NaN }, 'Top P'],
  [{ temperature: Number.POSITIVE_INFINITY }, '温度'],
])('prevents saving invalid generation settings %o but permits model discovery', (generation, message) => {
  const fields = { ...fieldsFor(profile), generation }
  expect(prepareDraft(profile, fields, '', 'save')).toContain(message)
  expect(prepareDraft(profile, fields, '', 'list')).toMatchObject({ generation: {} })
})

it.each<Generation>([
  { timeoutSeconds: 1, maxTokens: 1, contextLength: 1024, temperature: 0, topP: 0 },
  { timeoutSeconds: 300, maxTokens: 131072, contextLength: 2_000_000, temperature: 2, topP: 1 },
  { timeoutSeconds: null, maxTokens: null, contextLength: null, temperature: null, topP: null },
])('accepts valid generation boundaries and unset fields %o', generation => {
  const fields = { ...fieldsFor(profile), generation }
  expect(prepareDraft(profile, fields, '', 'save')).toMatchObject({ generation })
})

it('serializes switches and keeps the last confirmed state on a failed switch', async () => {
  const settings = useModelSettings()
  const change = Promise.withResolvers()
  invoke.mockResolvedValueOnce(configured).mockReturnValueOnce(change.promise)
  await settings.load()
  const pending = settings.select(null)
  expect(settings.busy).toBe(true)
  expect(settings.label).toBe(profile.name)
  await settings.remove(profile.id)
  expect(invoke).toHaveBeenCalledTimes(2)
  change.reject('设置写入失败')
  await pending
  expect(settings.error).toBe('设置写入失败')
  expect(settings.label).toBe(profile.name)
  invoke.mockResolvedValueOnce({ ...configured, source: 'environment', selectedId: null })
  await settings.select(null)
  expect(invoke).toHaveBeenCalledWith('select_model_profile', { id: null })
  expect(settings.error).toBe('')
  expect(settings.label).toBe('环境变量 · two')
})

it('stops offering stale profiles after a failed refresh and permits retry', async () => {
  const settings = useModelSettings()
  invoke.mockResolvedValueOnce(configured).mockRejectedValueOnce('读取错误').mockResolvedValueOnce(configured)
  await settings.load()
  await settings.load()
  expect(settings.error).toBe('读取错误')
  expect(settings.ready).toBe(false)
  expect(settings.data).toBeUndefined()
  await settings.load()
  expect(settings.error).toBe('')
  expect(settings.ready).toBe(true)
})

it('distinguishes a vault error from an unset API key', async () => {
  const settings = useModelSettings()
  invoke.mockResolvedValueOnce({
    ...configured, source: 'missing', profiles: [{ ...profile, hasKey: false, keyError: '无法读取本机密钥' }],
  })
  await settings.load()
  expect(settings.ready).toBe(false)
  expect(settings.label).toBe('密钥读取失败')
  expect(fieldsFor(settings.selected!)).not.toHaveProperty('keyError')
})

it('identifies a complete development file and avoids web storage when submitting a key', async () => {
  const writes = vi.fn()
  vi.stubGlobal('localStorage', { setItem: writes })
  vi.stubGlobal('sessionStorage', { setItem: writes })
  vi.stubGlobal('indexedDB', { open: writes })
  try {
    const settings = useModelSettings()
    invoke.mockResolvedValueOnce({
      ...configured, profiles: [], source: 'environment', selectedId: null,
      environment: { ...configured.environment, origin: 'dotenv' },
    }).mockResolvedValueOnce(configured)
    await settings.load()
    expect(settings.label).toBe('开发目录 .env · two')
    await settings.save({ ...fieldsFor(profile), id: null, apiKey: 'synthetic-storage-check' })
    expect(writes).not.toHaveBeenCalled()
    expect(JSON.stringify(settings)).not.toContain('synthetic-storage-check')
  } finally {
    vi.unstubAllGlobals()
  }
})

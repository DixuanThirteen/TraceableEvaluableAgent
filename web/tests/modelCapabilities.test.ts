import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { expect, it } from 'vitest'
import ModelProfileEditor from '../src/components/ModelProfileEditor.vue'
import { compatibleThinking, defaultCapabilities, thinkingConflict, thinkingScale, type Generation, type Thinking } from '../src/thinking'
import { fieldsFor, prepareDraft, useModelSettings, type Profile } from '../src/useModelSettings'

it('limits explicit stops to the profile and retains the model order and separate modes', () => {
  expect(thinkingScale('deepseek-ai/flash', 'max', ['max', 'low'])).toEqual({
    levels: ['low', 'max'], label: 'Max', position: 1,
  })
  expect(thinkingScale('one', 'off', ['ultra'])).toEqual({ levels: ['ultra'], label: '关闭', position: 0 })
  expect(thinkingScale('one', 'default', [])).toEqual({ levels: [], label: '默认', position: 0 })
  expect(thinkingScale('DeepSeek', 'default', [])).toEqual({ levels: [], label: '默认', position: 0 })
  expect(thinkingScale('DeepSeek', 'off', [])).toEqual({ levels: [], label: '关闭', position: 0 })
})

it('rejects unsupported or duplicate levels even when another level is selected', () => {
  const model = 'DeepSeek-V4'
  const caps = defaultCapabilities(model)
  expect(thinkingConflict(model, 'default', { ...caps, levels: ['high', 'high'] }, {}, false)).toContain('档位')
  expect(thinkingConflict(model, 'default', { ...caps, levels: ['ultra'] }, {}, false)).toContain('档位')
  caps.canDisable = false
  caps.levels = ['high']
  expect(compatibleThinking(model, 'off', caps)).toBe('default')
  expect(compatibleThinking(model, 'max', caps)).toBe('default')
  expect(thinkingConflict(model, 'off', caps, {}, false)).toContain('关闭思考')
  expect(thinkingConflict(model, 'low', caps, {}, false)).toContain('跟随模型默认')
  expect(thinkingConflict(model, 'high', caps, {}, false)).toBe('')
  expect(thinkingConflict(model, 'default', caps, {}, false)).toBe('')
})

it('checks tool restrictions only for attached PRs and sampling support even for zero', () => {
  const caps = defaultCapabilities('one')
  caps.tools = 'defaultOnly'
  expect(thinkingConflict('one', 'off', caps, {}, false)).toBe('')
  expect(thinkingConflict('one', 'off', caps, {}, true)).toContain('跟随模型默认')
  expect(thinkingConflict('one', 'default', caps, {}, true)).toBe('')
  caps.tools = 'unsupported'
  expect(thinkingConflict('one', 'high', caps, {}, false)).toBe('')
  expect(thinkingConflict('one', 'default', caps, {}, true)).toContain('工具调用')
  caps.sampling = false
  expect(thinkingConflict('one', 'high', caps, { topP: null }, false)).toBe('')
  expect(thinkingConflict('one', 'high', caps, { temperature: 0 }, false)).toContain('采样')
  expect(thinkingConflict('one', 'high', caps, { topP: 0 }, false)).toContain('采样')
})

it.each<[string, Thinking, Generation, string]>([
  ['gateway/DeepSeek-Flash', 'default', { topP: 0.94 }, '0.95'],
  ['gateway/DeepSeek-Flash', 'default', { topP: 0.95 }, ''],
  ['deepseek-flash', 'max', { topP: 1 }, ''],
  ['deepseek-flash', 'off', { topP: 1 }, '关闭思考'],
  ['deepseek-flash', 'default', { temperature: 0 }, '温度'],
  ['deepseek-flash', 'off', { temperature: 0 }, ''],
  ['deepseek-v4-pro', 'low', { topP: 1 }, 'Top P'],
  ['deepseek-v4-pro', 'high', { temperature: 0.2 }, '温度'],
  ['deepseek-v4-pro', 'off', { temperature: 0.2, topP: 1 }, ''],
  ['other-flash', 'default', { temperature: 0.2, topP: 0.1 }, ''],
])('checks sampling settings for %s %s %o at save and send', (model, thinking, generation, reason) => {
  const fields = {
    ...fieldsFor(null), name: 'test', baseUrl: 'https://example.test',
    model, thinking, generation, capabilities: defaultCapabilities(model),
  }
  const conflict = thinkingConflict(model, thinking, fields.capabilities, generation, false)
  const draft = prepareDraft(null, fields, 'key', 'save')
  if (reason) {
    expect(conflict).toContain(reason)
    expect(draft).toBe(conflict)
  } else {
    expect(conflict).toBe('')
    expect(draft).toMatchObject({ model, thinking, generation })
  }
})

it('renders only enabled choices for the default, with both capability and generation editors', async () => {
  const profile: Profile = {
    id: 'test', model: 'DeepSeek-flash', name: 'test', baseUrl: 'https://example.test', thinking: 'high',
    apiType: 'chat_completions', storage: 'session', hasKey: true,
    capabilities: { levels: ['high'], canDisable: false, tools: 'defaultOnly', sampling: true },
  }
  const html = await renderToString(h(ModelProfileEditor, { profile, settings: useModelSettings() }))
  const options = html.split('默认思考强度')[1].split('</select>')[0]
  expect(options).toContain('跟随模型默认')
  expect(options).toContain('High')
  expect(options).not.toMatch(/关闭思考|Low|Max/)
  expect(html).toContain('模型能力')
  expect(html).toContain('高级选项')
  expect(html).toContain('查询 PR 前需要切回')
  for (const key of ['timeoutSeconds', 'maxTokens', 'contextLength', 'temperature', 'topP']) {
    expect(html).toContain(`id="generation-${key}"`)
  }
})

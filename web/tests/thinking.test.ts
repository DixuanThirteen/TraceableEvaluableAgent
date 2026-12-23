import { expect, it } from 'vitest'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import ThinkingPicker from '../src/components/ThinkingPicker.vue'
import ModelProfileEditor from '../src/components/ModelProfileEditor.vue'
import { useModelSettings, type Profile } from '../src/useModelSettings'
import { compatibleThinking, defaultCapabilities, thinkingLabels, thinkingLevels, thinkingScale } from '../src/thinking'

it('keeps off separate from slider positions and hides incompatible options', async () => {
  const model = 'deepseek-flash'
  const capabilities = defaultCapabilities(model)
  const render = () => renderToString(h(ThinkingPicker, { model, value: 'default', disabled: false, capabilities }))
  expect(await render()).toContain('关闭思考')
  capabilities.canDisable = false
  capabilities.levels = ['low', 'max']
  expect(await render()).not.toContain('关闭思考')
  expect(await render()).toContain('max="1"')
  capabilities.levels = ['max']
  expect(await render()).not.toContain('type="range"')
  expect(await render()).toContain('Max')
  capabilities.levels = []
  expect(await render()).toContain('仅允许使用默认模式')
})

it.each(['deepseek-flash', 'DeepSeek-V4.1-Flash', 'gateway/DEEPSEEK-AI/model'])(
  'gives %s exactly three explicit stops and a High default without adding a stop', model => {
    const scale = thinkingScale(model, 'default')
    expect(scale.levels).toEqual(['low', 'high', 'max'])
    expect(scale).toMatchObject({ position: 1, label: 'High' })
    expect(compatibleThinking(model, 'default')).toBe('default')
  },
)

it('offers five levels for other model IDs without assuming a service default', () => {
  const scale = thinkingScale('other/model', 'default')
  expect(scale.levels).toEqual(['low', 'medium', 'high', 'xhigh', 'ultra'])
  expect(scale.label).toBe('默认')
})

it.each(['deepseek-flash', 'other/model'])('places each %s effort on its own stop', model => {
  const levels = thinkingLevels(model)
  levels.forEach((level, position) => {
    expect(thinkingScale(model, level)).toMatchObject({ position, label: thinkingLabels[level] })
  })
})

it('keeps common levels and clears incompatible choices when editing the model ID', () => {
  expect(compatibleThinking('deepseek-chat', 'medium')).toBe('default')
  expect(compatibleThinking('DeepSeek-V4', 'xhigh')).toBe('default')
  expect(compatibleThinking('gateway/deepseek', 'ultra')).toBe('default')
  expect(compatibleThinking('other', 'max')).toBe('default')
  for (const model of ['other', 'deepseek-flash']) {
    expect(compatibleThinking(model, 'high')).toBe('high')
    expect(compatibleThinking(model, 'low')).toBe('low')
  }
})

it.each([
  { model: 'DeepSeek-flash', value: 'max', last: 2, omitted: 'medium' },
  { model: 'other/model', value: 'ultra', last: 4, omitted: 'max' },
] as const)('renders matching slider and profile choices for $model', async ({ model, value, last, omitted }) => {
  const picker = await renderToString(h(ThinkingPicker, { model, value, disabled: false }))
  expect(picker).toContain('type="range"')
  expect(picker).toContain(`max="${last}"`)
  expect(picker).toContain(`aria-valuetext="${thinkingLabels[value]}"`)
  expect(picker).toContain('aria-label="跟随模型默认"')
  expect(picker).not.toContain('快速切至 Low')
  expect(picker).not.toContain(`切至 ${thinkingLabels[value]}`)
  const profile: Profile = {
    id: '1', name: '测试', model, thinking: value, apiType: 'chat_completions',
    baseUrl: 'https://example.test', storage: 'session', hasKey: false,
  }
  const form = await renderToString(h(ModelProfileEditor, { profile, settings: useModelSettings() }))
  expect(form).toContain('value="default"')
  for (const level of thinkingLevels(model)) expect(form).toContain(`value="${level}"`)
  expect(form).not.toContain(`value="${omitted}"`)
})

export const thinkingLabels = {
  low: 'Low', medium: 'Medium', high: 'High', xhigh: 'XHigh', ultra: 'Ultra', max: 'Max',
} as const

export type Level = keyof typeof thinkingLabels
export type Thinking = Level | 'default' | 'off'

export interface Capabilities {
  levels: Level[]
  canDisable: boolean
  tools: 'supported' | 'defaultOnly' | 'unsupported'
  sampling: boolean
}

export interface Generation {
  timeoutSeconds?: number | null
  maxTokens?: number | null
  contextLength?: number | null
  temperature?: number | null
  topP?: number | null
}

const deepSeek: readonly Level[] = ['low', 'high', 'max']
const standard: readonly Level[] = ['low', 'medium', 'high', 'xhigh', 'ultra']

// 兼容服务商带命名空间的 ID，例如 deepseek-ai/DeepSeek-V4。
export function thinkingLevels(model: string) {
  return /deepseek/i.test(model) ? deepSeek : standard
}

export function defaultCapabilities(model: string): Capabilities {
  return { levels: [...thinkingLevels(model)], canDisable: true, tools: 'supported', sampling: true }
}

export function compatibleThinking(model: string, value: Thinking, capabilities = defaultCapabilities(model)): Thinking {
  if (value === 'default' || value === 'off' && capabilities.canDisable) return value
  return value !== 'off' && thinkingLevels(model).includes(value) && capabilities.levels.includes(value)
    ? value : 'default'
}

export function thinkingScale(model: string, value: Thinking, allowed?: readonly Level[]) {
  const available = thinkingLevels(model)
  const levels = allowed ? available.filter(level => allowed.includes(level)) : available
  if (value === 'off') return { levels, position: 0, label: '关闭' }
  // 默认模式不占用滑杆档位。仅 DeepSeek 已知服务默认值为 High。
  const displayed = value === 'default' && available === deepSeek ? 'high' : value
  const position = displayed === 'default' ? levels.indexOf('medium') : levels.indexOf(displayed)
  return {
    levels,
    position: Math.max(position, 0),
    label: displayed === 'default' || position < 0 ? '默认' : thinkingLabels[displayed],
  }
}

// 表单、保存校验和发送前检查共用范围和采样限制。留空时交给服务处理。
export function generationControls(model: string, thinking: Thinking, caps: Capabilities) {
  const isDeepSeek = thinkingLevels(model) === deepSeek
  const flash = isDeepSeek && /flash/i.test(model)
  const thinkingOn = thinking !== 'off'
  const unavailable = caps.sampling ? '' : '此配置未启用采样参数。'
  const temperature = unavailable || (isDeepSeek && thinkingOn ? 'DeepSeek 仅在关闭思考时支持温度。' : '')
  let topP = unavailable
  if (!topP && isDeepSeek) {
    if (flash && !thinkingOn) topP = 'DeepSeek Flash 关闭思考时不支持 Top P。'
    if (!flash && thinkingOn) topP = '此 DeepSeek 模型仅在关闭思考时支持 Top P。'
  }
  return [
    { key: 'timeoutSeconds', label: '请求超时（秒）', min: 1, max: 300, integer: true, blocked: '' },
    { key: 'maxTokens', label: '最大输出（token）', min: 1, max: 131072, integer: true, blocked: '' },
    { key: 'contextLength', label: '上下文长度（token）', min: 1024, max: 2000000, integer: true, blocked: '' },
    { key: 'temperature', label: '温度', min: 0, max: 2, integer: false, blocked: temperature },
    { key: 'topP', label: 'Top P', min: flash && thinkingOn ? 0.95 : 0, max: 1, integer: false, blocked: topP },
  ] as const
}

export function thinkingConflict(
  model: string, thinking: Thinking, capabilities: Capabilities, generation: Generation, withTools: boolean,
): string {
  const { levels, tools } = capabilities
  if (new Set(levels).size !== levels.length || levels.some(level => !thinkingLevels(model).includes(level))) {
    return '思考档位重复或与当前模型不匹配，请检查模型能力。'
  }
  if (typeof capabilities.canDisable !== 'boolean' || typeof capabilities.sampling !== 'boolean' ||
      !['supported', 'defaultOnly', 'unsupported'].includes(tools)) return '请检查模型能力设置。'
  if (withTools && tools === 'unsupported') return '当前配置不支持工具调用。查询 PR 需要切换到支持工具调用的模型。'
  if (withTools && tools === 'defaultOnly' && thinking !== 'default') {
    const conflicts = generationControls(model, 'default', capabilities)
      .filter(({ key, blocked }) => blocked && generation[key] != null)
      .map(({ label }) => label)
    if (conflicts.length) {
      return '当前参数仅适用于普通聊天。查询 PR 前，请在模型配置的高级选项中清空' +
        conflicts.join('、') + '，再切换到「跟随模型默认」。'
    }
    return '此模型仅在「跟随模型默认」时支持工具调用，请调整思考方式后再查询 PR。'
  }
  if (compatibleThinking(model, thinking, capabilities) !== thinking) {
    return thinking === 'off' ? '当前模型不支持关闭思考，请选择「跟随模型默认」。' : '当前模型不支持这一档，请选择「跟随模型默认」。'
  }
  for (const { key, label, min, max, integer, blocked } of generationControls(model, thinking, capabilities)) {
    const value = generation[key]
    if (value == null) continue
    if (blocked) return blocked + '请在高级选项中清空该参数。'
    if (!Number.isFinite(value) || value < min || value > max || (integer && !Number.isInteger(value))) {
      return `${label}应为 ${min} 至 ${max} 之间的${integer ? '整数' : '数值'}。`
    }
  }
  const { maxTokens, contextLength } = generation
  if (maxTokens != null && contextLength != null && maxTokens >= contextLength) {
    return '最大输出必须小于上下文长度，需为提问和历史消息留出空间。'
  }
  return ''
}

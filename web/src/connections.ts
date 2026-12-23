import { reactive } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import { fieldsFor, prepareDraft, type Profile } from './useModelSettings'

export const messages = {
  pending: '未检测', ok: '通过', auth: '鉴权失败，请核对密钥和访问权限',
  address: '接口地址错误，请核对 Base URL 和版本路径', network: '连接失败，请核对地址和网络',
  model: '模型不可用，请检查模型 ID 或访问权限', timeout: '请求超时，请检查网络或增加超时时间',
  rate: '请求受限，请稍后重试', balance: '服务余额不足', service: '服务暂不可用，请稍后重试',
  unsupported: '未能调用测试工具，请检查模型是否支持当前模式下的工具调用',
  length: '达到检测输出上限，请调整最大输出或降低思考强度',
  invalid: '未收到兼容的回复，请核对接口类型', parameters: '参数被拒绝，请核对模型 ID 和生成设置',
}
type Code = keyof typeof messages
export type Steps = Record<'service' | 'reply' | 'tools', Code>
export type Mode = 'anonymous' | 'session' | 'local'
type Result<T> = { value?: T; error?: string; elapsed: number; at: string }

// 仅保存本次应用运行中的状态。表单草稿使用独立状态，凭据始终留在密码框。
export function checkState<T>() {
  return reactive({ running: false, last: undefined as Result<T> | undefined })
}

async function run<T>(state: { running: boolean; last?: Result<T> }, request: () => Promise<T>) {
  if (state.running) return
  state.running = true
  const start = performance.now()
  const result: Result<T> = { elapsed: 0, at: '' }
  try {
    result.value = await request()
  } catch (error) {
    result.error = typeof error === 'string' ? error : '检测失败，请检查本地服务后重试。'
  } finally {
    result.elapsed = Math.round(performance.now() - start)
    result.at = new Date().toLocaleString()
    state.last = result
    state.running = false
  }
}

export const newModelCheck = () => checkState<Steps>()
export type ModelCheck = ReturnType<typeof newModelCheck>
const checks = new Map<string, ModelCheck>()
export function modelCheck(id = 'environment') {
  if (!checks.has(id)) checks.set(id, newModelCheck())
  return checks.get(id)!
}
export function forgetCheck(id: string) { checks.delete(id) }
export function checkModel(state: ModelCheck, draft: ReturnType<typeof prepareDraft> | null) {
  return run(state, () => {
    if (typeof draft === 'string') throw draft
    return invoke<Steps>('check_model_connection', { draft })
  })
}
export function checkSaved(profile?: Profile) {
  const draft = profile ? prepareDraft(profile, fieldsFor(profile), '', 'check') : null
  return checkModel(modelCheck(profile?.id), draft)
}
export type WriteAccess = 'anonymous' | 'restricted' | 'pending'
export const githubCheck = checkState<WriteAccess>()
export function checkGithub(state: typeof githubCheck, token: string | null) {
  return run(state, () => invoke<WriteAccess>('check_github_connection', { token }))
}

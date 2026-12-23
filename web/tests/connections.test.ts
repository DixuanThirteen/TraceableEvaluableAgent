import { beforeEach, expect, it, vi } from 'vitest'
import { checkGithub, checkModel, checkSaved, checkState, forgetCheck, modelCheck, newModelCheck, type WriteAccess } from '../src/connections'
import { fieldsFor, prepareDraft, type Profile } from '../src/useModelSettings'

const invoke = vi.hoisted(() => vi.fn())
vi.mock('@tauri-apps/api/core', () => ({ invoke }))
const profile: Profile = {
  id: 'example', baseUrl: 'https://provider.example/v1', name: 'test',
  model: 'deepseek-flash', thinking: 'low', storage: 'session', apiType: 'chat_completions', hasKey: true,
}
const result = { service: 'ok', reply: 'ok', tools: 'unsupported' }
beforeEach(() => {
  invoke.mockReset()
  forgetCheck(profile.id)
  forgetCheck('environment')
})

it('does not probe until clicked and reuses only the matching reference', async () => {
  const state = modelCheck(profile.id)
  expect(state.last).toBeUndefined()
  expect(invoke).not.toHaveBeenCalled()
  invoke.mockResolvedValueOnce(result)
  await checkSaved(profile)
  expect(invoke).toHaveBeenCalledWith('check_model_connection', { draft: expect.objectContaining({
    id: profile.id, apiKey: null, thinking: 'low', model: profile.model,
  }) })
  expect(modelCheck(profile.id).last?.value).toEqual(result)
  expect(state.last?.at).toBeTruthy()
  expect(state.last?.elapsed).toBeGreaterThanOrEqual(0)
  expect(modelCheck().last).toBeUndefined()
  await checkSaved()
  expect(invoke).toHaveBeenLastCalledWith('check_model_connection', { draft: null })
})

it('does not transmit a saved credential to an edited endpoint', async () => {
  const fields = fieldsFor(profile)
  fields.baseUrl = 'https://elsewhere.example'
  const draft = prepareDraft(profile, fields, '', 'check')
  const check = newModelCheck()
  await checkModel(check, draft)
  expect(check.last?.error).toContain('API Key')
  expect(invoke).not.toHaveBeenCalled()
})

it('tests a draft without saving, caches no credential, and skips duplicate clicks', async () => {
  const fields = fieldsFor(null)
  fields.baseUrl = profile.baseUrl
  fields.model = 'other'
  const draft = prepareDraft(null, fields, 'synthetic-key', 'check')
  const deferred = Promise.withResolvers()
  invoke.mockReturnValueOnce(deferred.promise)
  const state = newModelCheck()
  const first = checkModel(state, draft)
  await checkModel(state, draft)
  expect(state.running).toBe(true)
  expect(invoke).toHaveBeenCalledTimes(1)
  deferred.resolve(result)
  await first
  expect(state.running).toBe(false)
  expect(JSON.stringify(state)).not.toContain('synthetic-key')
  expect(modelCheck(profile.id).last).toBeUndefined()
})

it('keeps GitHub drafts independent and replaces the last failure on retry', async () => {
  const state = checkState<WriteAccess>()
  invoke.mockRejectedValueOnce('GitHub HTTP 401').mockResolvedValueOnce('pending')
  await checkGithub(state, null)
  expect(state.last?.error).toContain('401')
  await checkGithub(state, 'test-token')
  expect(invoke).toHaveBeenLastCalledWith('check_github_connection', { token: 'test-token' })
  expect(state.last?.value).toBe('pending')
  expect(state.last?.error).toBeUndefined()
  expect(JSON.stringify(state)).not.toContain('test-token')
})

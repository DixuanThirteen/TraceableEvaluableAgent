import { expect, it } from 'vitest'
import { repositoryItem } from '../src/repositoryItem'

const base = {
  repository: 'a/b', source_url: 'https://github.com/a/b/blob/sha/package.json', incomplete: false,
  meta: { page: 1, fetched_at: '2026-01-01T00:00:00Z' }, manifest_path: 'package.json',
}

it('shows verified paths and changed modules', () => {
  const dependency = { name: 'b', version: '2.0.0', direct: false, chains: [['.', 'a@1.0.0', 'b@2.0.0']] }
  expect(repositoryItem({ ...base, dependencies: [dependency] }, 1)?.text).toContain('. → a@1.0.0 → b@2.0.0')
  const change = { name: 'b', kind: 'upgraded', before: { version: '1.0.0' }, after: dependency, affected_modules: ['a'] }
  const item = repositoryItem({ ...base, sources: {}, changes: [change] }, 2)
  expect(item?.text).toContain('升级 · b · 1.0.0 → 2.0.0')
  expect(item?.text).toContain('影响模块 · a')
})

it('distinguishes missing data, no match and an advisory', () => {
  const data = { ...base, source_url: 'https://api.osv.dev/v1/query', package_name: 'b', version: '2.0.0', advisories: [] }
  expect(repositoryItem({ ...data, status: 'unknown' }, 1)?.text).toContain('未知')
  expect(repositoryItem({ ...data, status: 'not_found' }, 1)?.text).toContain('不能证明安全')
  expect(repositoryItem({ ...data, source_url: 'https://other.invalid' }, 1)).toBeUndefined()
  const row = { id: 'TEST-1', fixed_versions: ['2.0.1'], source_url: 'https://osv.dev/vulnerability/TEST-1' }
  const item = repositoryItem({ ...data, status: 'matched', advisories: [row] }, 1)
  expect(item?.text).toContain('修复版本 · 2.0.1')
  expect(item?.text).toContain(row.source_url)
})

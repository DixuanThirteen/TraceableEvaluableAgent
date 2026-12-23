// 在生产构建上复测 Alt+End。用 iframe 固定内容尺寸，排除浏览器窗口边框的影响。
// npm.cmd --prefix web run build 后执行 node web/tests/task-viewport.mjs
import { execFile } from 'node:child_process'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { promisify } from 'node:util'

const chrome = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe'
const dist = new URL('../dist/', import.meta.url)

function scenario() {
  const repository = 'Demo/Code'
  const threads = ['first', 'second'].map(id => ({
    id, title: id, updated_at: '2026-12-23T00:00:00Z', turns: 1, pinned: false, archived: false,
    repositories: [repository], facets: ['repo:succeeded'], hit: true,
  }))
  const task = {
    id: 'old', repository, question: 'PR #42', detail: 'ok', status: 'succeeded', elapsed_ms: 5,
    started_at: threads[0].updated_at, events: [{ kind: 'validated', payload: { pr_number: 42 }, elapsed_ms: 1 }],
  }
  window.__TAURI_INTERNALS__ = {
    transformCallback: () => 1,
    async invoke(command, args) {
      if (command === 'get_model_settings') return {
        revision: '1', source: 'environment', profiles: [], environment: { model: 'mock', origin: 'process' },
      }
      if (command === 'chat_threads') return threads
      if (command === 'chat_detail') return [{ prompt: 'PR #42', answer: 'ok', task }]
      if (command !== 'query_pr') return false
      const steps = ['started', 'validated', 'mcp_ready', 'model_request', 'model_reply',
        'awaiting_confirmation', 'confirmed', 'tool_request', 'tool_result', 'model_request',
        'model_reply', 'needs_number']
      steps.forEach((kind, step) => args.onProgress.onmessage({
        task_id: 'new', kind,
        budget: { step, tool: 'list_pr_files', limit: 2, remaining: 1, milliseconds: 50000,
          ticket: kind === 'needs_number' ? 123 : null },
      }))
      return new Promise(() => {})
    },
  }

  const sleep = () => new Promise(resolve => setTimeout(resolve, 80))
  const get = selector => {
    const node = document.querySelector(selector)
    if (!node) throw new Error(selector)
    return node
  }
  const click = async selector => { get(selector).click(); await sleep() }
  async function key(key, altKey = true) {
    document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {
      key, code: key, altKey, bubbles: true, cancelable: true,
    }))
    await sleep()
  }
  async function check() {
    await sleep()
    if (innerWidth <= 730) await click('[aria-label="切换侧栏"]')
    await click('.thread')
    await click('.result-heading .reuse-pr')
    const input = get('textarea')
    input.value = 'test'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    input.focus()
    await sleep()
    await key('Enter', false)
    await click('.task-progress summary')
    await key('ArrowDown')
    if (get('.task-progress').getClientRects().length) throw new Error('history switch')
    await key('End')
    if (!get('.task-progress details').open) throw new Error('collapsed')
    if (!get('.task-progress [aria-current=step]').innerText.includes('第 11 步')) throw new Error('step')
    const region = get('.task-progress').closest('.conversation').getBoundingClientRect()
    for (const item of ['[aria-current=step]', 'input', 'button.primary']) {
      const node = get('.task-progress ' + item)
      const rect = node.getBoundingClientRect()
      if (!rect.height || rect.top < region.top || rect.bottom > region.bottom + 1 ||
          !node.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2))) {
        throw new Error(item + ' clipped')
      }
    }
  }
  window.addEventListener('load', async () => {
    try {
      await check()
      window.frameElement.dataset.result = 'pass'
    } catch (error) {
      window.frameElement.dataset.result = error.message
    }
  })
}

const page = (await readFile(new URL('index.html', dist), 'utf8'))
  .replace('<head>', '<head><script>(' + scenario + ')()</script>')
const server = createServer(async (req, res) => {
  if (req.url === '/app') return res.end(page)
  const size = /^\/(\d+)x(\d+)$/.exec(req.url)
  if (size) return res.end('<iframe width="' + size[1] + '" height="' + size[2] + '" src="/app"></iframe>')
  if (!/^\/assets\/[\w-]+\.(js|css)$/.test(req.url)) return res.writeHead(404).end()
  res.setHeader('Content-Type', req.url.endsWith('.js') ? 'text/javascript' : 'text/css')
  res.end(await readFile(new URL(req.url.slice(1), dist)))
})
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
const profile = await mkdtemp(join(tmpdir(), 'workbench-viewport-'))
try {
  for (const size of ['500x320', '514x415', '804x505', '1200x800']) {
    const { stdout } = await promisify(execFile)(chrome, [
      '--headless', '--no-first-run', '--disable-background-networking', '--window-size=1360,960',
      '--user-data-dir=' + profile, '--virtual-time-budget=6000', '--dump-dom',
      'http://127.0.0.1:' + server.address().port + '/' + size,
    ], { windowsHide: true, timeout: 30000 })
    const result = /data-result="([^"]+)"/.exec(stdout)?.[1] || 'no result'
    console.log(size, result)
    if (result !== 'pass') process.exitCode = 1
  }
} finally {
  server.close()
  await rm(profile, { recursive: true, force: true, maxRetries: 5 })
}

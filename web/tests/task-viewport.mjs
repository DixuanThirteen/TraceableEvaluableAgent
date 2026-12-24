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

function scenario(receipts, github) {
  const repository = 'Demo/Code'
  const threads = ['first', 'second'].map(id => ({
    id, title: id, updated_at: '2026-12-23T00:00:00Z', turns: 1, pinned: false, archived: false,
    repositories: [repository], facets: ['repo:succeeded'], hit: true,
  }))
  const task = {
    id: 'old', repository, question: 'PR #42', detail: 'ok', status: 'succeeded', elapsed_ms: 5,
    started_at: threads[0].updated_at, events: [{ kind: 'validated', payload: { pr_number: 42 }, elapsed_ms: 1 }],
  }
  // 可选复核仅使用模拟数据，不改变普通布局回归的断言。
  function receiptTurn(id) {
    const status = id === 'failed' ? 'failed' : 'succeeded'
    const operation = { name: 'simulate_note', id, target: 'demo/code#42' }
    const events = [
      ['validated', { repository: 'demo/code', pr_number: 42, mode: 'full' }],
      ['confirmed', operation], ['write_dispatched', operation],
      ['evidence', { ...operation, type: 'receipt', repository: 'demo/code', status }],
      ...(id === 'failed' ? [['error', { message: '写入失败' }]] : []),
    ].map(([kind, payload]) => ({ kind, payload, elapsed_ms: 1 }))
    const detail = id === 'failed' ? '写入失败' : '已处理'
    return { prompt: id, answer: detail, task: {
      ...task, id, status, detail, events, repository: id === 'case' ? repository : 'demo/code',
      has_result: id === 'failed',
    } }
  }
  let pending
  const decisions = []
  let connects = 0
  let tokenPages = 0
  let devicePages = 0
  let clipboard = ''
  let denyCopy = false
  let deviceFlow = false
  let login
  if (github) {
    Object.defineProperty(navigator, 'clipboard', { value: {
      async writeText(text) {
        if (denyCopy) throw new Error('denied')
        clipboard = text
      },
    } })
    threads[0].title = '这个 PR 合并的分支做了什么功能，具体改动了哪些文件？'
    threads[0].pinned = true
    threads[1].title = 'hello'
  }
  window.__TAURI_INTERNALS__ = {
    transformCallback: () => 1,
    async invoke(command, args) {
      if (command === 'get_model_settings') return {
        revision: '1', source: 'environment', profiles: [],
        environment: { model: 'mock', origin: 'process', baseUrl: 'https://mock.test/v1' },
      }
      if (command === 'chat_threads') return threads
      if (command === 'get_github_settings') return { mode: 'anonymous', deviceFlow }
      if (command === 'open_github_token_page') {
        tokenPages++
        if (tokenPages === 2) throw new Error('no browser')
        return
      }
      if (command === 'authorize_github') {
        return new Promise((resolve, reject) => { login = { ...args, resolve, reject } })
      }
      if (command === 'open_github_device_page' && login?.id === args.id) {
        if (++devicePages === 1) throw new Error('no browser')
        return
      }
      if (command === 'cancel_github_login' && login?.id === args.id) {
        login.reject('已取消 GitHub 授权。')
        login = undefined
        return
      }
      if (command === 'chat_detail' && receipts) return ['failed', 'case', 'good'].map(receiptTurn)
      if (command === 'chat_detail') return [{ prompt: 'PR #42', answer: 'ok', task }]
      if (command === 'tool_catalog') {
        connects++
        return [
          { id: 'repo', module: '代码仓库', issues: [], tools: [
            { name: 'list_pr_files', label: '变更文件', description: '查询文件', readOnly: true,
              parameters: { repository, pr_number: 42 }, example: '改了什么？' },
          ] },
          ...(args.full ? [{ id: 'test', module: '测试', issues: connects === 2 ? ['服务断开'] : [],
            tools: connects === 2 ? [] : [{ name: 'note', label: '备注', description: '测试写入',
              readOnly: false, parameters: { content: '示例' }, example: '添加备注' }] }] : []),
        ]
      }
      if (command === 'decide_query') {
        decisions.push(args)
        return
      }
      if (command !== 'query_pr') return false
      if (!args.full) throw new Error('mode')
      pending = args.onProgress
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
    if (github) {
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
      const [long, short] = document.querySelectorAll('.thread .history-question')
      if (!long || !short || !getComputedStyle(long).maskImage.includes('linear-gradient') ||
        getComputedStyle(long).textOverflow === 'ellipsis' || getComputedStyle(short).maskImage !== 'none' ||
        !long.closest('button').title.includes(threads[0].title)) throw new Error('thread fade ' +
          [long?.className, long?.clientWidth, long?.scrollWidth, short?.className, short?.clientWidth].join('/'))
      await click('.settings-button')
      await click('#github-tab')
      const panel = '#github-panel '
      const create = panel + '.token-link'
      if (get(panel).innerText.includes('浏览器授权')) throw new Error('OAuth without client id')
      await click(create)
      if (tokenPages !== 1 || !get(panel).innerText.includes('粘贴')) throw new Error('PAT link')
      await click(create)
      if (!get(panel + '[role="alert"]').innerText.includes('浏览器')) throw new Error('browser error')
      await click('[aria-label="关闭设置"]')
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
      deviceFlow = true
      await click('.settings-button')
      await click('#github-tab')
      const auth = panel + '.authorize'
      const modal = panel + 'dialog[open]'
      const copy = modal + ' [aria-label="复制授权码"]'
      const open = modal + ' .primary'
      await click(auth)
      if (!get(modal).matches(':modal') || !get(open).disabled) throw new Error('pending dialog')
      const stale = login
      get(modal).dispatchEvent(new Event('cancel', { cancelable: true }))
      await sleep()
      if (login || !get(panel).innerText.includes('已取消') || document.querySelector(modal)) throw new Error('cancel')
      await click(auth)
      stale.onCode.onmessage('OLD1-OLD2')
      await sleep()
      if (document.querySelector(modal + ' code')) throw new Error('stale code')
      login.onCode.onmessage('QA12-ABCD')
      await sleep()
      const code = get(modal + ' code')
      const style = getComputedStyle(code)
      if (code.innerText !== 'QA12-ABCD' || parseFloat(style.fontSize) < 32 || +style.fontWeight < 700 ||
        devicePages || clipboard) throw new Error('device code')
      for (const theme of ['light', 'dark']) {
        document.documentElement.dataset.theme = theme
        const box = get(modal)
        if (getComputedStyle(box).backgroundColor !== getComputedStyle(box.parentElement.closest('dialog')).backgroundColor ||
            box.scrollWidth > box.clientWidth || get(open).getBoundingClientRect().bottom > innerHeight ||
            code.getBoundingClientRect().right > get(copy).getBoundingClientRect().left) throw new Error('dialog ' + theme)
      }
      await click(copy)
      if (clipboard !== 'QA12-ABCD' || devicePages || !get(modal).innerText.includes('已复制')) throw new Error('copy')
      clipboard = ''
      await click(open)
      if (clipboard !== 'QA12-ABCD' || devicePages !== 1 || !get(modal + ' [role=alert]').innerText.includes('浏览器')) throw new Error('copy and open')
      denyCopy = true
      await click(open)
      if (devicePages !== 1 || window.getSelection().toString() !== 'QA12-ABCD' ||
          !get(modal).innerText.includes('Ctrl+C')) throw new Error('manual copy')
      await click(open)
      if (devicePages !== 2 || !get(modal).innerText.includes('重新打开')) throw new Error('open manually')
      await click(modal + ' .secondary')
      if (login || document.querySelector(modal)) throw new Error('cancel waiting')
      await click(auth)
      login.reject('GitHub 授权码已过期')
      await sleep()
      if (document.querySelector(modal) || !get(panel).innerText.includes('已过期')) throw new Error('expired')
      await click(auth)
      login.resolve('session')
      await sleep()
      if (document.querySelector(modal) || !get(panel).innerText.includes('已设置 · 仅本次使用') ||
          get(panel + 'input[type=password]').value) throw new Error('session')
      if (get(panel).scrollWidth > get(panel).clientWidth + 1) throw new Error('GitHub layout')
      return
    }
    await click('.thread')
    if (receipts) {
      const [failed, mixedCase, good] = document.querySelectorAll('article.result')
      if (!good?.innerText.includes('投递回执')) throw new Error('正常回执不可见')
      const issues = []
      if (failed.innerText.includes('部分成功')) issues.push('仅失败回执却标注部分成功')
      if (!mixedCase.innerText.includes('投递回执')) issues.push('仓库大小写不同导致回执消失')
      if (issues.length) throw new Error(issues.join('、'))
      return
    }
    await click('.catalog-button')
    const catalog = 'dialog[aria-label="内置工具"] '
    if (!get(catalog + 'section').textContent.includes('pr_number')) throw new Error('parameters')
    await click(catalog + '[aria-label="运行模式"] button:last-child')
    await click(catalog + 'nav button:last-child')
    if (!get(catalog + '.warning').textContent.includes('断开')) throw new Error('service status')
    await click(catalog + '.controls .secondary')
    if (document.querySelectorAll(catalog + 'section').length !== 1 ||
        !get(catalog + 'section').textContent.includes('写入')) throw new Error('reconnect')
    await click(catalog + '[aria-label="关闭"]')
    await click('.result-heading .reuse-pr')
    const input = get('textarea')
    input.value = 'test'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    input.focus()
    await sleep()
    await key('Enter', false)
    // 首次启动时 Vue 可能尚未完成渲染，最多再等 800ms，仍缺少节点则失败。
    for (let i = 0; i < 10 && !document.querySelector('.task-progress summary'); i++) await sleep()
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
    for (const ticket of [124, 125]) {
      pending.onmessage({ task_id: 'new', kind: 'awaiting_confirmation',
        budget: { step: 12, tool: 'note', limit: 2, remaining: 1, milliseconds: 50000, ticket,
          write: { reason: '添加备注', target: 'Demo/Code#42', content: '<b>原样</b>'.repeat(150), impact: '仅测试' } },
      })
      await sleep()
      const modal = 'dialog[aria-labelledby="write-title"][open] '
      const allow = get(modal + 'button.primary')
      const rect = allow.getBoundingClientRect()
      if (get(modal + 'pre').children.length || !rect.height || rect.bottom > innerHeight ||
        !allow.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2))) {
        throw new Error('write preview')
      }
      if (ticket === 124) await click(modal + '[aria-label="关闭并拒绝"]')
      else { allow.click(); allow.click(); await sleep() }
      pending.onmessage({ task_id: 'new', kind: 'confirmed' })
      await sleep()
    }
    if (decisions.length !== 2 || decisions[0].approve || !decisions[1].approve ||
        decisions[1].ticket !== 125 || decisions[1].number != null) throw new Error('decision')
  }
  window.addEventListener('load', async () => {
    try {
      await check()
      window.frameElement.dataset.result = 'pass'
    } catch (error) {
      window.frameElement.dataset.result = error.message
    } finally {
      if (github) await fetch('/done')
    }
  })
}

const page = (await readFile(new URL('index.html', dist), 'utf8'))
  .replace('<head>', '<head><script>(' + scenario + ')(' + process.argv.includes('--receipts') + ',' +
    process.argv.includes('--github') + ')</script>')
// Chrome 虚拟时钟可能跳过绘制帧。等待子页面完成 ResizeObserver 和原生 dialog 事件。
const github = process.argv.includes('--github')
let release
const server = createServer(async (req, res) => {
  if (req.url === '/hold') {
    release = () => res.end()
    return
  }
  if (req.url === '/done') {
    release?.()
    return res.end()
  }
  if (req.url === '/app') return res.end(page)
  const size = /^\/(\d+)x(\d+)$/.exec(req.url)
  if (size) return res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' }).end((github ? '<img hidden src="/hold">' : '') +
    '<iframe width="' + size[1] + '" height="' + size[2] + '" src="/app"></iframe>')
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
      '--user-data-dir=' + profile, ...(github ? [] : ['--virtual-time-budget=6000']), '--dump-dom',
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

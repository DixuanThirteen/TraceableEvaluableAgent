// 在生产构建上复测 Alt+End。用 iframe 固定内容尺寸，排除浏览器窗口边框的影响。
// npm.cmd --prefix web run build 后执行 node web/tests/task-viewport.mjs
import { execFile } from 'node:child_process'
import { mkdtemp, readFile, readdir, rm } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { promisify } from 'node:util'

const chrome = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe'
const dist = new URL('../dist/', import.meta.url)

function scenario(receipts, github, picker, notifications, recovery) {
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
  let pending, advance, finish
  const pages = []
  const sha = 'a1b2c3d4'.repeat(5)
  const selection = {
    branch: 'main', tag: 'v1.3', commit: sha, run: '32819472913',
  }
  let bound
  const decisions = []
  let connects = 0
  let tokenPages = 0
  let devicePages = 0
  let clipboard = ''
  let denyCopy = false
  let deviceFlow = false
  let login
  const inbox = {
    enabled: false, catchup: false, targets: [{ id: 'desktop', label: '本机通知中心', verification: 'delivered' }, { id: 'team', label: '测试群' }],
    records: [{ id: 'a'.repeat(32), source_task: task.id, repository, target_id: 'desktop',
      updated: 1800000000, state: 'delivered', status: '已送达', body: '测试投递' + 'x'.repeat(180) }],
  }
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
      if (command === 'query_detail' && notifications && args.id === task.id) return task
      if (command === 'notifications' && notifications) {
        if (args.request.operation === 'preferences') inbox.enabled = args.request.enabled
        return structuredClone(inbox)
      }
      if (command === 'selection_options') {
        pages.push(args)
        const { kind, value } = args.target
        if (kind === 'file') return {
          items: value ? [{ value: 'src/index.ts', label: '', directory: false }]
            : [{ value: 'src', label: '', directory: true }], more: false,
        }
        if (kind in selection) return {
          items: [{ value: args.page === 1 ? selection[kind] : 'release/next', label: '', directory: false }],
          more: kind === 'branch' && args.page === 1,
        }
        return { items: [{ value: '81', label: '修复字号' }, { value: '72', label: '更新说明' }], more: false }
      }
      if (command === 'bind_repository') {
        bound = args.target
        return bound
      }
      if (command === 'list_pull_requests') return {
        items: [{ number: 23, state: 'merged', title: '合并测试' }], has_more: false,
      }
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
      if (recovery && command === 'chat_detail') {
        const choices = [12345678901, 12345678902].map(run_id => ({ run_id, workflow: 'build', branch: 'main', conclusion: 'failure' }))
        const resume = { thread: args.id, version: 2, interaction: 1, remaining: 6, initial: 8, kind: 'needs_run', choices, deadline: Date.now() / 1000 + 600 }
        if (decisions.length === 2) {
          const preview = { target: 'desktop', content: 'test', reason: '本机测试', impact: '投递一条' }
          return [{ prompt: '审批', answer: '', task: { ...task, preview, status: 'paused', resume: { ...resume, choices: undefined, full: true, kind: 'write' } } }]
        }
        if (decisions.length === 3) return [{ prompt: '核对', answer: '', task: { ...task, status: 'failed', needs_receipt: true } }]
        return [{ prompt: 'PR #42', answer: '请选择', task: { ...task, status: 'paused', detail: '请选择', resume } }]
      }
      if (recovery && command === 'reconcile_receipt') {
        decisions.push({ decision: 'check' })
        return { ...task, status: 'failed', events: [...task.events, { kind: 'reconciled', payload: {}, elapsed_ms: 0 }] }
      }
      if (recovery && command === 'resume_query') {
        decisions.push(args.resume)
        return { ...task, detail: '已继续并核实作业' }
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
      let previous = 0
      advance = end => {
        while (previous <= end) {
          const step = previous++
          const kind = steps[step]
          pending.onmessage({
            task_id: 'new', kind,
            budget: { step, tool: step >= 5 && step <= 8 || step === 11 ? 'list_pr_files' : null,
              limit: 2, remaining: step < 7 ? 2 : 1, milliseconds: 50000,
              ticket: kind === 'needs_number' ? 123 : null },
          })
        }
      }
      advance(4)
      return new Promise(resolve => { finish = resolve })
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
    if (notifications) {
      const dialog = 'dialog[aria-label="通知中心"][open]'
      const open = () => click('button[aria-label="通知中心"]')
      const settings = () => click(dialog + ' header button:nth-of-type(2)')
      await open()
      const panel = get(dialog)
      if (!panel.innerText.includes('测试投递') || panel.scrollWidth > panel.clientWidth + 1)
        throw new Error('inbox layout')
      await click(dialog + ' article button')
      if (!panel.innerText.includes('PR #42')) throw new Error('source task')
      await click(dialog + ' header button')
      await settings()
      if (panel.scrollWidth > panel.clientWidth + 1 || panel.querySelectorAll('input[type=password]').length !== 2)
        throw new Error('settings layout')
      await click(dialog + ' input[type=checkbox]')
      if (!inbox.enabled) throw new Error('preferences')
      const field = dialog + ' input[aria-label="签名密钥"]'
      get(field).value = 'temporary'
      get(field).dispatchEvent(new Event('input'))
      await click(dialog + ' [aria-label="关闭"]')
      await open()
      await settings()
      if (get(field).value) throw new Error('secret persisted')
      const verified = text => text.includes('已验证本机投递') && text.includes('已登记，待验证')
      if (!verified(panel.innerText)) throw new Error('inbox verification')
      await click(dialog + ' [aria-label="关闭"]')
      if (innerWidth <= 730) await click('[aria-label="切换侧栏"]')
      await click('.settings-button')
      await click('#notify-tab')
      if (!verified(get('#notify-panel').innerText)) throw new Error('settings verification')
      return
    }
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
    if (recovery) {
      const region = get('.resume')
      if (!region.innerText.includes('6/8') || region.scrollWidth > region.clientWidth + 1) throw new Error('resume budget or layout')
      const option = get('.resume input[value="12345678902"]')
      option.click()
      option.focus()
      if (location.search === '?evidence') return
      await key('Enter', false)
      if (decisions.length !== 1 || decisions[0].number !== 12345678902 || decisions[0].version !== 2 || decisions[0].decision !== 'continue') throw new Error('resume choice')
      if (document.querySelector('.resume') || !get('.result').innerText.includes('已继续')) throw new Error('resume result')
      await click('.thread')
      await click('.resume button')
      if (decisions.at(-1)?.decision !== 'cancel') throw new Error('stop paused')
      await click('.thread')
      if (!get('.resume .primary').disabled) throw new Error('readonly approval')
      await click('.catalog-button')
      const catalog = 'dialog[aria-label="内置工具"] '
      await click(catalog + '[aria-label="运行模式"] button:last-child')
      await click(catalog + '[aria-label="关闭"]')
      await click('.resume form .primary')
      const dialog = get('.resume dialog[open]')
      if (document.activeElement?.textContent !== '拒绝') throw new Error('approval default focus')
      dialog.dispatchEvent(new Event('cancel', { cancelable: true }))
      await sleep()
      if (decisions.at(-1)?.decision !== 'decline' || decisions.length !== 3) throw new Error('decline')
      await click('.thread')
      if (document.querySelector('.reuse-pr')) throw new Error('receipt repeat')
      await click('.result-heading .secondary')
      if (decisions.at(-1)?.decision !== 'check' || !get('.result').innerText.includes('回执已核对')) throw new Error('receipt check')
      return
    }
    if (picker) {
      const dialog = '.pr-dialog[open] '
      const trigger = dialog + '.pr-trigger'
      const submit = dialog + 'footer .primary'
      const issue = dialog + '.kinds button:nth-child(2)'
      const search = dialog + '[aria-label="搜索 Issue 编号或标题"]'
      await click('.composer .plus-button')
      const pr = get(trigger).getBoundingClientRect()
      await click(issue)
      const box = get(trigger).getBoundingClientRect()
      if (box.width !== pr.width || box.left !== pr.left || !get(trigger).innerText.includes('选择 Issue') ||
          get(trigger).ariaExpanded !== 'false' || pages.length || !get(submit).disabled ||
          document.querySelector(dialog + '.attachment-fields input:not([required]), ' + dialog + '.pr-menu')) {
        throw new Error('Issue initial layout')
      }
      await click(trigger)
      if (pages.length !== 1 || pages[0].target.kind !== 'issue' ||
          pages[0].target.repository !== repository || document.activeElement !== get(search) ||
          get(dialog).scrollWidth > get(dialog).clientWidth + 1) throw new Error('Issue list')
      get(search).value = '字号'
      get(search).dispatchEvent(new Event('input', { bubbles: true }))
      await sleep()
      if (document.querySelectorAll(dialog + '[role=option]').length !== 1) throw new Error('Issue filter')
      await click(dialog + '[role=option]')
      if (!get(trigger).innerText.includes('#81') || get(submit).disabled || document.querySelector(search)) {
        throw new Error('Issue selection')
      }
      await click(submit)
      await click('.composer [title="Issue 81"]')
      if (!get(trigger).innerText.includes('#81') || pages.length !== 1) throw new Error('Issue reopen')
      await click(dialog + '.kinds button:first-child')
      if (!get(trigger).innerText.includes('选择 PR') || !get(submit).disabled) throw new Error('Issue leaked into PR')
      await click(issue)
      await click(trigger)
      get(search).value = '#12038'
      get(search).dispatchEvent(new Event('input', { bubbles: true }))
      await sleep()
      await key('Enter', false)
      if (!get(trigger).innerText.includes('#12038')) throw new Error('Issue exact number')
      const field = get(dialog + 'input[required]')
      field.value = 'other/owner'
      field.dispatchEvent(new Event('input', { bubbles: true }))
      await sleep()
      if (!get(submit).disabled || !get(trigger).innerText.includes('选择 Issue')) throw new Error('Issue reset')
      field.value = repository
      field.dispatchEvent(new Event('input', { bubbles: true }))
      await sleep()
      const tab = index => click(dialog + '.kinds button:nth-child(' + index + ')')
      const option = dialog + '[role=option]'
      const second = dialog + '.pr-picker:last-child .pr-trigger'
      const checkClosed = () => {
        if (document.querySelector(dialog + '.pr-menu') || get(dialog).scrollWidth > get(dialog).clientWidth + 1) {
          throw new Error('menu still open or clipped')
        }
      }
      await tab(1)
      await click(trigger)
      if (!get(option).innerText.includes('已合并')) throw new Error('PR state')
      await click(option)
      if (!get(trigger).innerText.includes('#23')) throw new Error('PR choice')
      for (const [index, kind] of ['commit', 'branch', 'tag', 'run'].entries()) {
        const before = pages.length
        await tab(index + 3)
        checkClosed()
        const rect = get(trigger).getBoundingClientRect()
        if (pages.length !== before || !get(submit).disabled || rect.left !== pr.left || rect.width !== pr.width ||
            document.querySelector(dialog + '.attachment-fields input:not([required])')) throw new Error(kind + ' initial')
        await click(trigger)
        if (pages.length !== before + 1 || pages.at(-1).target.kind !== kind ||
            document.activeElement !== get(dialog + '[role=combobox]')) throw new Error(kind + ' load')
        if (kind === 'branch') {
          await click(dialog + '.pr-menu footer button')
          if (pages.at(-1).page !== 2 || document.querySelectorAll(option).length !== 2) throw new Error('pagination')
        }
        await key('ArrowDown', false)
        await key('Enter', false)
        checkClosed()
        if (!get(trigger).innerText.includes(selection[kind]) || get(submit).disabled) throw new Error(kind + ' choice')
      }
      const before = pages.length
      await tab(7)
      if (pages.length !== before || !get(second).disabled) throw new Error('file needs version')
      await click(trigger)
      await click(option)
      await click(second)
      const file = pages.at(-1).target
      if (file.kind !== 'file' || file.base !== 'main' || file.baseKind !== 'branch') throw new Error('file version')
      await click(option)
      if (pages.at(-1).target.value !== 'src' || !get(submit).disabled) throw new Error('directory')
      await click(dialog + '.revision button')
      if (pages.at(-1).target.value) throw new Error('parent directory')
      await click(option)
      await click(option)
      if (!get(second).innerText.includes('src/index.ts') || get(submit).disabled) throw new Error('file path')
      await click(trigger)
      await click(dialog + '.revision button:nth-child(2)')
      await key('Escape', false)
      checkClosed()
      if (get(submit).disabled || !get(trigger).innerText.includes('main')) throw new Error('cancel version change')
      await click(trigger)
      await click(dialog + '.revision button:nth-child(2)')
      await click(option)
      if (!get(submit).disabled || !get(trigger).innerText.includes('v1.3')) throw new Error('file invalidation')
      await click(second)
      const path = get(dialog + '[role=combobox]')
      path.value = 'docs/guide.md'
      path.dispatchEvent(new Event('input', { bubbles: true }))
      await sleep()
      await key('Enter', false)
      await click(submit)
      if (bound.kind !== 'file' || bound.baseKind !== 'tag' || bound.base !== 'v1.3' || bound.value !== 'docs/guide.md') {
        throw new Error('file binding')
      }
      await click('.composer .plus-button')
      const count = pages.length
      await tab(8)
      if (count !== pages.length || !get(submit).disabled) throw new Error('range initial')
      await click(trigger)
      await click(dialog + '.revision button:nth-child(2)')
      await click(option)
      if (!get(submit).disabled) throw new Error('range missing end')
      await click(second)
      await click(dialog + '.revision button:nth-child(3)')
      await click(option)
      checkClosed()
      await click(submit)
      if (bound.kind !== 'range' || bound.baseKind !== 'tag' || bound.base !== 'v1.3' ||
          bound.valueKind !== 'commit' || bound.value !== sha) throw new Error('range binding')
      return
    }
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
    if (document.activeElement !== get('.catalog-button')) throw new Error('catalog return focus')
    await click('.result-heading .reuse-pr')
    const input = get('textarea')
    input.value = 'test'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await sleep()
    // 延迟到达的原生 close 事件不得抢走输入焦点。
    input.focus()
    get(catalog).dispatchEvent(new Event('close'))
    if (document.activeElement !== input) throw new Error('composer focus')
    await key('Enter', false)
    const live = '.task-progress .execution-path '
    const rows = () => [...document.querySelectorAll(live + 'li')].map(li => li.dataset.step).join()
    const thought = '.controls button:first-of-type'
    const tools = '.controls button:last-of-type'
    // 首次加载查询组件时，等待首批事件完成渲染。
    for (let i = 0; i < 10 && !rows(); i++) await sleep()
    if (rows() !== '0,1,2,3' || get(live).innerText.includes('list_pr_files')) throw new Error('first steps')
    advance(7)
    await sleep()
    if (rows() !== '0,1,2,3,4,5,6' || !get(live + tools).innerText.includes('1') ||
        !get(live).innerText.includes('list_pr_files')) throw new Error('tool request')
    await click(live + thought)
    advance(10)
    await sleep()
    if (rows() !== '4,5,6,7') throw new Error('hidden thought')
    await click(live + tools)
    if (rows()) throw new Error('both closed')
    await click(live + thought)
    if (rows() !== '0,1,2,3,8,9') throw new Error('hidden tools')
    await click(live + tools)
    advance(11)
    await sleep()
    await key('ArrowDown')
    if (get('.task-progress').getClientRects().length) throw new Error('history switch')
    await key('End')
    if (rows() !== '0,1,2,3,4,5,6,7,8,9,10') throw new Error('collapsed')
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
    const choices = [51954264805, 51954264806].map(run_id => ({
      run_id, workflow: 'CI build', branch: 'main', updated_at: '2026-12-01T00:00:00Z', status: 'completed', conclusion: 'failure',
    }))
    pending.onmessage({ task_id: 'new', kind: 'needs_run',
      budget: { step: 12, tool: 'list_run_jobs', limit: 8, remaining: 6, milliseconds: 50000, ticket: 126, choices } })
    await sleep()
    const form = get('.task-progress form')
    const radios = form.querySelectorAll('input')
    if (document.activeElement !== radios[0] || !form.querySelector('button.primary').disabled ||
        !choices.every(row => form.innerText.includes(row.run_id))) throw new Error('CI choices or focus')
    radios[1].focus()
    radios[1].click()
    await sleep()
    const submit = form.querySelector('button.primary')
    submit.focus()
    if (submit.disabled || submit.getBoundingClientRect().bottom > innerHeight) throw new Error('CI submit clipped')
    radios[1].focus()
    await key('Enter', false)
    form.requestSubmit()
    await sleep()
    if (decisions.length !== 1 || decisions.shift().number !== 51954264806) throw new Error('CI choice')
    for (const ticket of [124, 125]) {
      pending.onmessage({ task_id: 'new', kind: 'awaiting_confirmation',
        budget: { step: ticket - 111, tool: ticket === 125 ? 'rerun_job' : 'note', limit: 8, remaining: 6, milliseconds: 50000, ticket,
          write: ticket === 125 ? { reason: '重跑失败作业', target: 'https://github.com/Demo/Code/actions/runs/19/job/32',
            content: '运行 19 · 第 2 次尝试\nSHA ' + sha + '\n失败作业 test (32)', impact: '会重跑下游作业' }
            : { reason: '添加备注', target: 'Demo/Code#42', content: '<b>原样</b>'.repeat(150), impact: '仅测试' } },
      })
      await sleep()
      const modal = 'dialog[aria-labelledby="write-title"][open] '
      const allow = get(modal + 'button.primary')
      const rect = allow.getBoundingClientRect()
      if (get(modal + 'pre').children.length || !rect.height || rect.bottom > innerHeight ||
        !allow.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2))) {
        throw new Error('write preview')
      }
      if (ticket === 124) {
        if (document.activeElement !== get(modal + 'footer .secondary')) throw new Error('reject focus')
        get(modal).dispatchEvent(new Event('cancel', { cancelable: true }))
        await sleep()
      }
      else {
        if (!get(modal + 'pre').textContent.includes(sha) || !get(modal + '.impact').textContent.includes('下游')) {
          throw new Error('CI approval details')
        }
        allow.click(); allow.click(); await sleep()
      }
      pending.onmessage({ task_id: 'new', kind: 'confirmed' })
      await sleep()
    }
    if (decisions.length !== 2 || decisions[0].approve || !decisions[1].approve ||
        decisions[1].ticket !== 125 || decisions[1].number != null) throw new Error('decision')
    for (const [kind, label] of [['rerun_accepted', '已受理'], ['rerun_running', '运行中'], ['rerun_completed', '已结束']]) {
      pending.onmessage({ task_id: 'new', kind })
      await sleep()
      if (!get('.task-progress p[role="status"]').textContent.includes(label)) throw new Error('CI progress ' + kind)
    }
    const binding = { repository, pr_number: 42 }
    const events = [
      ['validated', binding], ['mcp_ready', {}], ['model_request', { messages: ['private-prompt'] }],
      ['model_reply', { reasoning_content: 'private-reply', tool_calls: [{}] }],
      ['tool_request', { name: 'list_pr_files', arguments: binding }],
      ['tool_result', { ...binding, source_url: 'https://github.com/Demo/Code/pull/42',
        incomplete: false, files: [{ filename: 'example.go', status: 'modified' }] }],
      ['model_request', {}], ['model_reply', {}],
    ].map(([kind, payload]) => ({ kind, payload, elapsed_ms: 5 }))
    finish({ ...task, id: 'new', events, elapsed_ms: 4321 })
    await sleep()
    const result = '.message-list > .result:last-child '
    const path = result + '.execution-path '
    if (document.querySelector('.task-progress') || get(result).innerText.includes('执行记录') ||
        !get(path).innerText.includes('用时 4.3 秒') || get(path).querySelector('li') ||
        get(path).getBoundingClientRect().bottom > get(result + '.summary').getBoundingClientRect().top) {
      throw new Error('finished layout')
    }
    await click(result + '.facts button:last-child')
    const selected = get(path + '[data-step="5"]')
    if (document.activeElement !== selected || !selected.querySelector('pre')?.textContent.includes('example.go') ||
        get(path + thought).ariaExpanded !== 'false') throw new Error('source')
    await click(path + '[data-step="4"] button')
    if (!get(path + '[data-step="4"] pre').textContent.includes('pr_number')) throw new Error('arguments')
    await click(path + thought)
    if (get(path).innerText.includes('private-') || get(path).querySelectorAll('li').length !== 8 ||
        get(path).scrollWidth > get(path).clientWidth + 1) throw new Error('replay')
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

// 整轮测试使用同一份构建快照，避免并行打包清空 dist 时页面和资源来自不同构建。
async function snapshot() {
  for (let attempt = 0; ; attempt++) {
    try {
      const html = await readFile(new URL('index.html', dist), 'utf8')
      const files = (await readdir(new URL('assets/', dist))).filter(name => /^[\w-]+\.(js|css)$/.test(name))
      const assets = new Map(await Promise.all(files.map(async name => [
        '/assets/' + name, await readFile(new URL('assets/' + name, dist)),
      ])))
      const required = [...html.matchAll(/(?:src|href)="(\/assets\/[^"]+\.(?:js|css))"/g)]
      if (required.length && required.every(([, path]) => assets.has(path))) return { html, assets }
    } catch (error) {
      if (error.code !== 'ENOENT') throw error
    }
    if (attempt >= 50) throw new Error('缺少完整的前端构建，请先运行 npm.cmd --prefix web run build')
    await new Promise(resolve => setTimeout(resolve, 100))
  }
}
const { html, assets } = await snapshot()
const page = html
  .replace('<head>', '<head><script>(' + scenario + ')(' + process.argv.includes('--receipts') + ',' +
    process.argv.includes('--github') + ',' + process.argv.includes('--picker') + ',' +
    process.argv.includes('--notifications') + ',' + process.argv.includes('--resume') + ')</script>')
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
  if (!assets.has(req.url)) return res.writeHead(404).end()
  res.setHeader('Content-Type', req.url.endsWith('.js') ? 'text/javascript' : 'text/css')
  res.end(assets.get(req.url))
})
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
const profile = await mkdtemp(join(tmpdir(), 'workbench-viewport-'))
try {
  const sizes = ['500x320', '514x415', '804x505', '1200x800']
  if (process.argv.includes('--picker') || process.argv.includes('--notifications')) sizes.unshift('390x640')
  for (const size of sizes) {
    const { stdout } = await promisify(execFile)(chrome, [
      '--headless', '--no-first-run', '--disable-background-networking', '--window-size=1360,960',
      '--user-data-dir=' + profile, ...(github ? [] : [process.argv.includes('--picker') ? '--virtual-time-budget=15000' : '--virtual-time-budget=6000']), '--dump-dom',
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

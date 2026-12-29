// Offline Chromium fixture. Both the Tauri envelopes and the model replies are simulated.
const assert = require('node:assert/strict')
const { join } = require('node:path')
const { pathToFileURL } = require('node:url')
const { chromium } = require('playwright')

async function check(page) {
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.setDefaultTimeout(4000)
  await page.addInitScript(() => {
    const profile = { provider: 'deepseek', model: 'deepseek-flash', thinking: 'high', configured: true, levels: ['off', 'high'] }
    const workspace = '/workspace/list-tools'
    const team = { mode: 'coordinator', owner: 'lead', workers: [], active_workers: 0 }
    const sessions = {}
    const create = (session, title) => sessions[session] = {
      session, title, title_source: 'fallback', turns: [], revision: 0, status: 'complete', permission: 'default',
    }
    create('old', '旧会话原始标题').turns.push({ question: '旧会话原始标题', text: ['原始答复'], task: { status: 'complete', changes: [] } })
    window.titles = []
    window.pendingTitles = {}
    window.runs = []
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: async (s) => { window.copied = s } } })
    window.__TAURI__ = {
      event: { listen() {} },
      core: {
        Channel: class {},
        invoke: async (method, { request, events } = {}) => {
          if (method === 'startup') return { workspace, user: 'Developer', version: 'fixture', runtime: true }
          if (method === 'account_usage') return { status: 'unsupported' }
          if (method === 'git_state') return { branch: 'main', dirty: 0 }
          if (method !== 'exchange') throw Error(method)
          if (request.op === 'list') return {
            ...profile, models: [profile], path: workspace, name: 'list-tools', permission: 'default',
            sessions: [{ id: 'old', title: sessions.old.title }], capabilities: ['workspace_runtime', 'generate_title'],
          }
          if (request.op === 'generate_title') {
            titles.push(request)
            const target = sessions[request.session]
            const { session, revision } = target
            const title = await new Promise((resolve) => { pendingTitles[session] = resolve })
            if (!title) throw Error('offline')
            if (target.title_source !== 'manual') Object.assign(target, { title, title_source: 'generated' })
            // Simulate even an obsolete response delivered after a user's manual rename.
            return { session, revision, title }
          }
          if (request.op !== 'live') throw Error(request.op)
          const { op, action } = request.command
          if (op === 'open') return Object.assign(create('lead', 'Coordinator'), team)
          const saved = sessions[action.session] || create('solo-' + runs.length, action.text)
          const manual = (title) => Object.assign(saved, { title, title_source: 'manual' })
          if (action.op === 'rename') manual(action.text)
          if (action.op === 'run') {
            runs.push(action)
            if (action.initial_name) manual(action.initial_name)
            events.onmessage({ type: 'session', session: saved.session })
            saved.revision++
            const turn = { question: action.text, task: { status: 'complete', elapsed_ms: 12000, changes: [] } }
            if (saved.session === 'solo-0' && !saved.turns.length) {
              const intro = '我会检查当前分支和工作区状态。'
              const command = { type: 'step', id: 'cmd', tool: 'bash', status: 'done', text: 'git',
                command: { number: 1, exit_code: 0, comparison: 'unknown' } }
              events.onmessage({ type: 'delta', text: intro })
              events.onmessage(command)
              await new Promise((resolve) => { window.finish = resolve })
              turn.blocks = [{ type: 'text', text: intro }, command,
                { type: 'text', text: '当前分支是 **main**，工作区干净。' }]
            } else turn.text = ['检查完成。']
            saved.turns.push(turn)
          }
          return structuredClone(saved)
        },
      },
    }
  })
  const shot = async (name) => {
    if (process.env.DESIGN_SHOTS)
      await page.screenshot({ path: join(process.env.DESIGN_SHOTS, name + '.png'), animations: 'disabled' })
  }
  const send = async (text) => {
    await page.fill('#input', text)
    await page.press('#input', 'Enter')
  }
  const rename = async (name) => {
    await page.click('#more')
    await page.getByRole('menuitem', { name: '重命名会话' }).click()
    await page.fill('#composer-panel input', name)
    await page.press('#composer-panel input', 'Enter')
    await page.waitForSelector('#chat-title:text-is("' + name + '")')
  }
  await page.goto(pathToFileURL(join(__dirname, '../ui/index.html')).href)
  await page.waitForSelector('#input:focus')
  await page.click('.thread:has-text("旧会话原始标题")')
  await page.waitForSelector('.answer:has-text("原始答复")')
  assert.equal(await page.evaluate(() => titles.length), 0)
  await page.click('#new')
  await send('只读检查这个仓库，告诉我当前分支和工作区是否干净。')
  await page.waitForSelector('[aria-busy=true] .tool-label:text-is("已运行 1 条命令")')
  assert.ok(await page.isHidden('.command-evidence'))
  await shot('command-running')
  await page.evaluate(() => finish())
  await page.waitForSelector('.process > summary')
  assert.deepEqual(await page.evaluate(() => titles), [
    { op: 'generate_title', session: 'solo-0', provider: 'deepseek', model: 'deepseek-flash', thinking: 'high' },
  ])
  assert.ok(await page.isEnabled('#send'))
  await page.fill('#input', '下一步')
  await page.focus('.thread.active')
  await page.evaluate(() => pendingTitles['solo-0']('检查分支与工作区状态'))
  await page.waitForSelector('#chat-title:text-is("检查分支与工作区状态")')
  assert.equal(await page.innerText('.thread.active:focus'), '检查分支与工作区状态')
  assert.equal(await page.inputValue('#input'), '下一步')
  assert.ok(await page.isHidden('.process-body'))
  assert.equal(await page.innerText('.activity > .answer'), '当前分支是 main，工作区干净。')
  assert.equal(await page.innerText('.process > summary'), '用时 12 秒')
  await page.fill('#input', '')
  await shot('command-complete')
  await page.press('.process > summary', 'Enter')
  assert.ok(await page.isVisible('.process-body .answer'))
  assert.ok(await page.isHidden('.steps li'))
  await shot('command-process')
  await page.keyboard.press('Tab')
  await page.waitForSelector('.process > .toggle-steps:focus-visible')
  await page.keyboard.press('Tab')
  await page.waitForSelector('.steps > summary:focus-visible')
  await page.keyboard.press('Space')
  await page.waitForSelector('.exit-code:text-is("退出码 0")')
  await shot('command-details')
  await page.setViewportSize({ width: 600, height: 467 })
  await page.press('.process > summary', 'Enter')
  await page.waitForSelector('.process:not([open]) > summary:focus-visible')
  await shot('command-compact')
  await page.press('[data-copy]', 'Enter')
  assert.equal(await page.evaluate(() => copied), '当前分支是 **main**，工作区干净。')
  await page.setViewportSize({ width: 1280, height: 800 })
  await send('再核对一次。')
  await page.waitForSelector('[data-turn="1"] [data-state=complete]')
  assert.equal(await page.evaluate(() => titles.length), 1)
  await page.click('#new')
  await send('标题生成时改名')
  await page.waitForFunction(() => pendingTitles['solo-2'] !== undefined)
  await rename('手动标题')
  await page.evaluate(() => pendingTitles['solo-2']('过期回答'))
  await page.click('#new')
  await rename('发送前命名')
  await send('测试预先命名')
  await page.waitForSelector('[data-state=complete]')
  assert.equal(await page.evaluate(() => runs.at(-1).initial_name), '发送前命名')
  assert.equal(await page.evaluate(() => titles.length), 2)
  assert.ok(await page.isVisible('.thread-title:text-is("手动标题")'))
  await page.click('#new')
  await send('标题请求失败')
  await page.waitForFunction(() => pendingTitles['solo-4'] !== undefined)
  await send('慢标题不阻塞新任务')
  await page.waitForSelector('[data-turn="1"] [data-state=complete]')
  await page.evaluate(() => pendingTitles['solo-4'](null))
  await page.waitForSelector('.thread.active:has-text("标题请求失败")')
  assert.ok(await page.isEnabled('#send'))
  assert.equal(await page.evaluate(() => titles.length), 3)
  await page.click('#mode')
  await page.getByRole('menuitem', { name: '协作', exact: true }).click()
  await page.waitForSelector('#mode.coordinator')
  await send('请协调项目成员核查发布检查清单。')
  await page.waitForFunction(() => pendingTitles.lead !== undefined)
  await page.evaluate(() => pendingTitles.lead('协作核查发布清单'))
  await page.waitForSelector('#chat-title:text-is("协作核查发布清单")')
  assert.equal(await page.innerText('.thread.active'), '协作核查发布清单')
  await page.waitForSelector('#notice', { state: 'hidden' })
  await shot('coordinator-title')
  await rename('我的协调会话')
  await send('列出分工。')
  await page.waitForSelector('[data-turn="1"] [data-state=complete]')
  assert.equal(await page.evaluate(() => titles.length), 4)
  assert.equal(await page.innerText('.thread.active'), '我的协调会话')
  assert.deepEqual(errors, [])
  console.log('Offline Solo/Coordinator titles, manual rename, delayed/failed delivery and nested command disclosures passed')
}

;(async () => {
  const browser = await chromium.launch()
  try {
    await check(await browser.newPage({ offline: true, viewport: { width: 1280, height: 800 } }))
  } finally {
    await browser.close()
  }
})().catch((error) => {
  console.error(error)
  process.exitCode = 1
})

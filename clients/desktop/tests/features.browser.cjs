// Exercise the real composer, task transitions and desktop preferences offline.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const { join } = require('node:path')
const { pathToFileURL } = require('node:url')

function bridge() {
  window.calls = []
  const workspace = '/project'
  let revision = 0
  const turns = []
  window.__TAURI__ = {
    event: { listen() {} },
    window: { getCurrentWindow: () => ({ isMaximized: async () => false }) },
    core: {
      Channel: class {},
      invoke: async (method, { request } = {}) => {
        if (method === 'startup') return { workspace, user: 'Offline', version: '1.0', runtime: true }
        if (method === 'account_usage') return { status: 'unconfigured' }
        if (method === 'git_state') return { branch: 'main', branches: ['main'], dirty: 0 }
        if (method === 'suggest_files') return ['README.md']
        if (method === 'cancel') {
          window.release?.()
          return true
        }
        if (method !== 'exchange') throw Error(method)
        const action = request.command || request
        calls.push(action)
        if (window.hold === action.op)
          await new Promise((resolve) => { window.release = () => { window.hold = window.release = null; resolve() } })
        switch (action.op) {
          case 'list':
            return { name: 'Project', path: workspace, model: 'offline', provider: 'local', models: [], sessions: [],
              capabilities: ['workspace_runtime', 'editor', 'hints', 'resolve_issue', 'opening_prompt', 'spelling'] }
          case 'spelling': {
            const start = action.text.indexOf('speling')
            const index = Array.from(action.text.slice(0, start)).length
            return { available: true, mistakes: start < 0 ? [] : [
              { start: index, end: index + 7, word: 'speling', correction: 'spelling' },
            ] }
          }
          case 'hints': return { hints: action.before.endsWith('#42') ? [
            { kind: 'issue', label: '#42', replace: '#42', detail: 'org/project', text: 'https://github.com/org/project/issues/42' },
          ] : [] }
          case 'resolve_issue': return { text: 'https://github.com/org/project/issues/42 {"title":"Test"}' }
          case 'chat':
            turns.push({ question: action.action.text, task: { status: 'complete' }, files: [], steps: [],
              text: ['Done'], blocks: [{ type: 'text', text: 'Done' }] })
            return { session: 'chat', title: 'Test', mode: 'solo', turns, status: 'complete', revision: ++revision }
          case 'editor':
            return { session: 'chat', revision, requested: true, prompt: '还需要哪些测试？',
              reminder: '尚未检查 <em>Windows</em>。', quote: '请说明 Windows 的验证范围。' }
          default: throw Error(action.op)
        }
      },
    },
  }
}

async function check(page) {
  const errors = []
  page.on('pageerror', (error) => errors.push(error))
  await page.addInitScript(bridge)
  page.setDefaultTimeout(6000)
  await page.goto(pathToFileURL(join(__dirname, '../ui/index.html')).href)
  const input = page.locator('#input')
  const help = page.locator('#draft-help')
  const feature = (key) => page.locator('#feature-' + key)
  const requests = (op) => page.evaluate((op) => calls.filter((c) => c.op === op), op)
  const settings = async () => {
    await page.keyboard.press('Control+,')
    await page.click('[data-page=features]')
  }
  const send = async (text) => {
    await input.fill(text)
    await input.press('Enter')
    await page.waitForFunction(() => active.status === 'complete' && !active.live)
  }
  await input.waitFor()
  await input.fill('Draft')
  await settings()
  const next = '还需要哪些测试？'
  const waitForPrediction = () => page.waitForFunction((text) => input.placeholder === text, next)
  assert.equal(await page.locator('[id^=feature-]').count(), 5)
  assert.doesNotMatch(await page.locator('#prefs-content').innerText(), /费用|收费|开场|遗漏|cost|omission/i)
  for (const key of ['prediction', 'spelling']) assert.equal(await feature(key).isChecked(), false)
  for (const key of ['paths', 'commands', 'issues']) assert.equal(await feature(key).isChecked(), true)
  await feature('spelling').check()
  await page.keyboard.press('Escape')
  assert.equal(await input.inputValue(), 'Draft')
  await page.reload()
  await input.waitFor()
  assert.equal(await input.inputValue(), '')
  await page.evaluate(() => { window.hold = 'spelling' })
  await input.fill('fix speling')
  await page.waitForFunction(() => !!window.release)
  await input.fill('different')
  await page.evaluate(() => window.release())
  await page.waitForFunction(() => !fetchingHints)
  assert.equal(await help.isVisible(), false)
  await input.fill('🙂 fix speling')
  await help.locator('[data-fix]').click()
  assert.equal(await input.inputValue(), '🙂 fix spelling')
  await input.fill('See #42')
  await page.locator('#menu[data-anchor=editor-hints]').waitFor()
  assert.deepEqual(await requests('resolve_issue'), [])
  await input.press('Tab')
  await page.waitForFunction(() => input.value.includes('/issues/42'))
  assert.deepEqual(await requests('resolve_issue'), [{ op: 'resolve_issue', repository: 'org/project', token: '#42' }])
  await page.evaluate(() => { window.hold = 'resolve_issue' })
  await input.fill('Again #42')
  await page.locator('#menu[data-anchor=editor-hints]:visible').waitFor()
  await input.press('Tab')
  await page.waitForFunction(() => !!window.release)
  await input.fill('Another draft')
  await page.evaluate(() => window.release())
  await page.waitForFunction(() => !queries.size)
  assert.equal(await input.inputValue(), 'Another draft')
  assert.deepEqual(await requests('opening_prompt'), [])
  await send('first task')
  await page.waitForTimeout(500)
  assert.deepEqual(await requests('editor'), [])
  await settings()
  for (const key of ['spelling', 'paths', 'commands', 'issues']) await feature(key).uncheck()
  await feature('prediction').check()
  await page.keyboard.press('Escape')
  const spelling = await requests('spelling')
  const hints = await requests('hints')
  for (const value of ['/', '@re', 'See #42', 'fix speling']) {
    await input.fill(value)
    await page.waitForTimeout(value === 'fix speling' ? 750 : 250)
    assert.equal(await page.locator('#menu').isVisible(), false)
  }
  assert.deepEqual(await requests('spelling'), spelling)
  assert.deepEqual(await requests('hints'), hints)
  assert.deepEqual(await requests('editor'), [])
  await send('second task')
  await waitForPrediction()
  const [command] = await requests('editor')
  assert.equal(command.expected_revision, 2)
  assert.equal(command.follow_up, true)
  assert.equal(command.reminders, false)
  assert.equal('draft' in command, false)
  assert.equal(await help.isVisible(), false)
  assert.equal(await input.inputValue(), '')
  assert.equal(await page.evaluate(() => active.draft), '')
  await input.press('Enter')
  assert.equal((await requests('chat')).length, 2)
  await input.press('Escape')
  assert.notEqual(await input.getAttribute('placeholder'), next)
  await send('third task')
  await waitForPrediction()
  await input.press('Tab')
  assert.equal(await input.inputValue(), next)
  assert.equal(await page.evaluate(() => active.draft), next)
  assert.equal((await requests('chat')).length, 3)
  await page.evaluate(() => { window.hold = 'editor' })
  await send('fourth task')
  await page.waitForFunction(() => !!window.release)
  await input.fill('new draft')
  await page.evaluate(() => window.release())
  await page.waitForFunction(() => !currentJob())
  assert.equal(await help.isVisible(), false)
  assert.equal(await input.inputValue(), 'new draft')
  await send('next task')
  await input.fill('already typing')
  await page.waitForTimeout(500)
  assert.equal((await requests('editor')).length, 3)
  await page.evaluate(() => { window.hold = 'editor' })
  await send('hold this one')
  await page.waitForFunction(() => !!window.release)
  await input.fill('send while busy')
  await page.click('#send')
  await page.waitForFunction(() => active.turns.at(-1)?.question === 'send while busy')
  assert.equal((await requests('chat')).length, 7)
  await waitForPrediction()
  await input.press('a')
  assert.equal(await input.inputValue(), 'a')
  assert.notEqual(await input.getAttribute('placeholder'), next)
  await input.fill('')
  assert.notEqual(await input.getAttribute('placeholder'), next)
  await settings()
  await feature('prediction').uncheck()
  await page.keyboard.press('Escape')
  const before = await requests('editor')
  await send('prediction disabled')
  await page.waitForTimeout(500)
  assert.deepEqual(await requests('editor'), before)
  assert.deepEqual(errors, [])
  console.log('Desktop feature preferences and automatic draft help passed')
}

async function main() {
  const browser = await chromium.launch()
  try {
    await check(await browser.newPage({ offline: true, viewport: { width: 720, height: 560 } }))
  } finally {
    await browser.close()
  }
}
main().catch((error) => { console.error(error); process.exitCode = 1 })

// Offline Chromium and the real one-shot Python adapter. No model or network.
const assert = require('node:assert/strict')
const { execFileSync } = require('node:child_process')
const fs = require('node:fs')
const { tmpdir } = require('node:os')
const { join } = require('node:path')
const { pathToFileURL } = require('node:url')
const { chromium } = require('playwright')

const python = process.env.PENHIN_PYTHON || 'python3'
const adapter = join(__dirname, '../host.py')
const home = fs.mkdtempSync(join(tmpdir(), 'penhin-hints-'))
const workspace = join(home, 'app')
const offline = `import runpy, sys
def offline(event, _):
    if event in ("socket.connect", "socket.getaddrinfo", "urllib.Request"):
        raise RuntimeError("network disabled")
sys.addaudithook(offline)
runpy.run_path(sys.argv[1], run_name="__main__")
`

async function test(page) {
  const errors = [], requests = []
  const skill = join(workspace, 'skills', 'review')
  fs.mkdirSync(skill, { recursive: true })
  fs.writeFileSync(join(skill, 'SKILL.md'), '---\nname: review\ndescription: Read <em>changes</em>\n---\nprivate instructions\n')
  fs.writeFileSync(join(workspace, 'two words.txt'), 'private file contents')
  page.on('pageerror', (error) => errors.push(error))
  page.on('dialog', (dialog) => { errors.push(dialog.message()); dialog.dismiss() })
  await page.exposeFunction('hintsFromHost', (request) => {
    requests.push(request)
    const result = JSON.parse(execFileSync(python, ['-I', '-B', '-X', 'utf8', '-c', offline, adapter], {
      cwd: workspace, timeout: 12000, encoding: 'utf8', input: JSON.stringify(request) + '\n',
      env: { PATH: process.env.PATH, HOME: home, USERPROFILE: home, LANG: 'C.UTF-8' },
    }))
    assert.equal(result.type, 'result')
    assert.doesNotMatch(JSON.stringify(result), /private/)
    return result
  })
  await page.addInitScript((workspace) => {
    window.paid = []
    window.__TAURI__ = {
      event: { listen() {} },
      window: { getCurrentWindow: () => ({ isMaximized: async () => false }) },
      core: {
        Channel: class {},
        invoke: async (method, { request } = {}) => {
          if (method === 'startup') return { workspace, user: 'Test', version: 'offline' }
          if (method === 'account_usage') return { status: 'unconfigured' }
          if (method === 'git_state') return { branch: 'main', branches: ['main'], dirty: 0 }
          if (method === 'exchange' && request.op === 'list')
            return { name: 'Local', path: workspace, models: [], sessions: [], capabilities: ['hints', 'skills'] }
          if (method === 'exchange' && ['hints', 'spelling'].includes(request.op)) {
            if (request.op === 'spelling' && window.noDictionary) return { available: false, mistakes: [] }
            const result = await window.hintsFromHost(request)
            if (window.hold) await new Promise((resolve) => { window.release = resolve })
            return result
          }
          if (method === 'exchange' && request.op === 'live' && request.command.op === 'editor') {
            const command = request.command
            window.paid.push(command)
            if (window.hold) await new Promise((resolve) => { window.release = resolve })
            return {
              session: command.session, revision: command.expected_revision, requested: true,
              prompt: 'Inspect <em>other</em> cases?', reminder: 'Linux only.', quote: 'Explain “Linux only.”',
              tokens: 120, metered: 1, calls: 1,
            }
          }
          throw Error('Unexpected ' + method + ' ' + JSON.stringify(request))
        },
      },
    }
  }, workspace)
  await page.goto(pathToFileURL(join(__dirname, '../ui/index.html')).href)
  const input = page.locator('#input')
  const hints = page.locator('#menu[data-anchor="editor-hints"]:visible')
  await input.fill('🙋 private prose /he')
  await hints.waitFor()
  assert.equal(requests.at(-1).before, '… /he')
  await input.press('Tab')
  assert.equal(await input.inputValue(), '🙋 private prose /help')
  assert.equal(await page.evaluate(() => active.draft), '🙋 private prose /help')
  await input.fill('/skrv')
  await hints.waitFor()
  assert.match(await hints.innerText(), /\/skill:review/)
  assert.equal(await hints.locator('em').count(), 0)
  if (process.env.PENHIN_HINT_SCREENSHOT) await page.screenshot({ animations: 'disabled', path: process.env.PENHIN_HINT_SCREENSHOT })
  await input.press('ArrowDown')
  await page.keyboard.press('Enter')
  assert.equal(await input.inputValue(), '/skill:review')
  assert.equal(await page.evaluate(() => document.activeElement.id), 'input')
  await input.fill('! echo private ./two')
  await hints.waitFor()
  assert.equal(requests.at(-1).before, '! ./two')
  await input.press('Tab')
  assert.match(await input.inputValue(), /^! echo private ['"]\.\/two words\.txt['"]$/)
  await input.fill('/hlp')
  await hints.waitFor()
  await input.press('Escape')
  assert.equal(await hints.count(), 0)
  assert.equal(await input.inputValue(), '/hlp')
  await page.evaluate(() => { window.hold = true })
  await input.fill('/skill:re')
  await page.waitForFunction(() => !!window.release)
  await page.evaluate(() => { newThread(); window.release() })
  await page.waitForFunction(() => !fetchingHints)
  assert.equal(await hints.count(), 0)
  assert.equal(await input.inputValue(), '')
  assert.doesNotMatch(JSON.stringify(requests), /private/)
  await page.evaluate(() => {
    window.hold = false
    window.release = null
    runtimeBridge = true
    project.capabilities.add('workspace_runtime')
    project.capabilities.add('editor')
    Object.assign(project, { model: 'offline', provider: 'openai' })
    Object.assign(active, { id: 'saved-chat', revision: 7, status: 'complete' })
  })
  await input.fill('/editor')
  await input.press('Enter')
  const generate = page.locator('#editor-generate')
  await generate.waitFor()
  assert.equal(await page.locator('#dialog[open]').count(), 0)
  assert.equal(await generate.isDisabled(), true)
  assert.match(await page.locator('#editor-cost').innerText(), /费用|cost/)
  assert.deepEqual(await page.evaluate(() => paid), [])
  await page.keyboard.press('Escape')
  await page.locator('#editor-panel').waitFor({ state: 'detached' })
  assert.deepEqual(await page.evaluate(() => paid), [])
  await input.fill('private draft')
  await page.evaluate(() => showEditorSuggestions())
  await page.locator('#editor-follow').check()
  await page.locator('#editor-reminders').check()
  if (process.env.PENHIN_EDITOR_SCREENSHOT) await page.screenshot({ animations: 'disabled', path: process.env.PENHIN_EDITOR_SCREENSHOT })
  const visible = await page.locator('#editor-cost').evaluate((cost) => {
    const rect = cost.getBoundingClientRect()
    const area = cost.closest('.panel-body').getBoundingClientRect()
    return rect.top >= area.top && rect.bottom <= area.bottom
  })
  assert.ok(visible, 'pricing notice is visible before confirming')
  await generate.click()
  const offers = page.locator('#editor-results button')
  await offers.first().waitFor()
  assert.equal(await page.locator('#editor-results em').count(), 0)
  assert.equal(await offers.count(), 2)
  assert.equal(await input.inputValue(), 'private draft')
  assert.deepEqual(await page.evaluate(() => paid), [{
    op: 'editor', session: 'saved-chat', expected_revision: 7, mode: 'solo', follow_up: true, reminders: true,
    model: 'offline', provider: 'openai', language: await page.evaluate(() => tr('zh', 'en')),
  }])
  await offers.last().click()
  assert.equal(await input.inputValue(), 'private draft\nExplain “Linux only.”')
  await page.evaluate(() => { window.hold = true; showEditorSuggestions() })
  assert.equal(await generate.isDisabled(), true)
  await page.locator('#editor-follow').check()
  await generate.click()
  await page.waitForFunction(() => !!window.release)
  await page.locator('#editor-close').click()
  await page.evaluate(() => window.release())
  await page.waitForFunction(() => !currentJob())
  assert.equal(await offers.count(), 0)
  assert.equal(await input.inputValue(), 'private draft\nExplain “Linux only.”')
  await page.evaluate(() => {
    window.hold = false
    project.capabilities.add('spelling')
  })
  const beforeSpelling = requests.length
  const draft = '🙂 Check Speling and speling /tmp/speling `speling`'
  await input.fill(draft)
  await input.press('Control+Alt+s')
  await page.locator('#spelling-check').waitFor()
  assert.equal(requests.length, beforeSpelling)
  await page.locator('#spelling-check').click()
  await page.waitForFunction(() => !document.getElementById('spelling-check')?.disabled)
  assert.deepEqual(requests.at(-1), { op: 'spelling', text: draft })
  const fixes = page.locator('#spelling-results button')
  if (await fixes.count()) {
    assert.equal(await fixes.count(), 2)
    assert.equal(await input.inputValue(), draft)
    if (process.env.PENHIN_SPELL_SCREENSHOT)
      await page.screenshot({ animations: 'disabled', path: process.env.PENHIN_SPELL_SCREENSHOT })
    await fixes.first().click()
    assert.equal(await input.inputValue(), draft.replace('Speling', 'Spelling'))
    await fixes.first().click()
    assert.equal(await input.inputValue(), '🙂 Check Spelling and spelling /tmp/speling `speling`')
  } else {
    assert.match(await page.locator('#spelling-status').innerText(), /词典|dictionary/)
  }
  assert.equal(requests.length, beforeSpelling + 1)
  await page.evaluate(() => { window.noDictionary = true })
  await input.fill('/settings editor')
  await input.press('Enter')
  await page.locator('#spelling-check').waitFor()
  await input.fill('Check speling')
  await page.locator('#spelling-check').click()
  await page.waitForFunction(() => !document.getElementById('spelling-check')?.disabled)
  assert.match(await page.locator('#spelling-status').innerText(), /词典|dictionary/)
  assert.equal(await input.inputValue(), 'Check speling')
  assert.equal(await page.evaluate(() => paid.length), 2)
  assert.deepEqual(errors, [])
  console.log('Editor hints passed with real offline Python adapter')
}

async function main() {
  const browser = await chromium.launch()
  try {
    await test(await browser.newPage({ offline: true, viewport: { width: 640, height: 540 } }))
  } finally {
    await browser.close()
    fs.rmSync(home, { recursive: true, force: true })
  }
}

main().catch((error) => { console.error(error); process.exitCode = 1 })

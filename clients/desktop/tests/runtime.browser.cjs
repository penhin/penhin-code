// Chromium drives the production chat page and its actual Python workspace.
// Replace only the native event pipe and the model. Python rejects network I/O.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const { execFileSync, spawn } = require('node:child_process')
const { once } = require('node:events')
const fs = require('node:fs')
const { tmpdir } = require('node:os')
const { join } = require('node:path')
const { createInterface } = require('node:readline')
const { pathToFileURL } = require('node:url')

const root = fs.mkdtempSync(join(tmpdir(), 'penhin-team-'))
const workspace = join(root, 'notes')
fs.mkdirSync(workspace)
const env = {
  HOME: root, USERPROFILE: root, PATH: process.env.PATH, LANG: 'C.UTF-8',
  LLM_PROVIDER: 'openai', MODEL_ID: 'offline', READY_FILE: join(root, 'ready'),
}
const python = process.env.PENHIN_PYTHON || 'python3'
const flags = ['-IBu', '-X', 'utf8', '-c']
const fixture = execFileSync(python, [...flags,
  'import sys; sys.path.insert(0,sys.argv[1]); import test_live; print(test_live.LIVE_OFFLINE)', __dirname],
  { cwd: workspace, env, encoding: 'utf8' })
const host = [...flags, fixture, join(__dirname, '../host.py')]
const errors = []
const calls = []
const pending = new Map()

async function attach(page, child) {
  child.stderr.pipe(process.stderr)
  const lines = createInterface({ input: child.stdout })
  lines.on('line', (line) => {
    const { job, event } = JSON.parse(line)
    const item = pending.get(job)
    if (!item) return errors.push(new Error('Unknown job ' + job))
    if (event.type === 'error' || event.type === 'result') {
      pending.delete(job)
      if (event.type === 'error') item.reject(new Error(event.message))
      else item.resolve(event)
    } else page.evaluate(([job, event]) => window.channels.get(job)?.onmessage(event), [job, event]).catch((e) => errors.push(e))
  })
  const send = (packet) => child.stdin.write(JSON.stringify(packet) + '\n')
  await page.exposeFunction('control', (job, control) => send({ job, control }))
  await page.exposeFunction('request', async (id, path, request) => {
    assert.equal(path, workspace)
    calls.push(request)
    if (request.op === 'live') {
      return new Promise((resolve, reject) => {
        pending.set(id, { resolve, reject })
        send({ job: id, command: request.command })
      })
    }
    const result = JSON.parse(execFileSync(python, host, {
      encoding: 'utf8', input: JSON.stringify(request) + '\n', cwd: workspace, env,
    }))
    if (result.type !== 'result') throw new Error(result.message)
    if (request.op === 'list') Object.assign(result, { path: workspace, name: 'notes' })
    return result
  })
  page.on('pageerror', (error) => errors.push(error))
  await page.addInitScript((workspace) => {
    window.channels = new Map()
    window.__TAURI__ = {
      event: { listen: () => {} },
      core: {
        Channel: class {},
        invoke: async (name, { id, path, request, events, update } = {}) => {
          if (name === 'startup') return { workspace, runtime: true, user: 'Tester', version: '1.0.0' }
          if (name === 'account_usage') return { status: 'unconfigured' }
          if (name === 'git_state') return { branch: 'main', branches: ['main'], dirty: 0 }
          if (name === 'steer') return window.control(id, update)
          if (name === 'cancel') return window.control(id, { op: 'cancel' })
          if (name !== 'exchange') throw new Error(name)
          window.channels.set(id, events)
          try { return await window.request(id, path, request) }
          finally { window.channels.delete(id) }
        },
      },
    }
  }, workspace)
  await page.goto(pathToFileURL(join(__dirname, '../ui/index.html')).href)
}

async function test(page) {
  const idle = () => page.waitForFunction(() => active && !currentJob() && !active.live)
  const send = async (text) => {
    await idle()
    await page.fill('#input', text)
    await page.press('#input', 'Enter')
  }
  const shot = async (name) => {
    if (await page.locator('#composer-panel').count()) {
      assert.equal(await page.locator('dialog[open]').count(), 0)
      assert.ok(await page.evaluate(() => {
        const panel = document.querySelector('#dock > #composer-panel')
        const input = document.querySelector('#composer').getBoundingClientRect()
        const box = panel.getBoundingClientRect()
        return box.bottom <= input.top - 6 && box.top >= document.querySelector('#window-bar').getBoundingClientRect().bottom &&
          box.width <= 380 && box.left === input.left && input.bottom < innerHeight
      }))
    }
    if (process.env.ACTION_SHOTS) await page.screenshot({ path: join(process.env.ACTION_SHOTS, name + '.png'), animations: 'disabled' })
  }
  await page.waitForSelector('#chat #input:visible')
  await page.evaluate(() => localStorage.setItem('feature.prediction', 'on'))
  await send('hello')
  await page.waitForSelector('#timeline [data-state=complete]')
  await page.waitForFunction(() => input.placeholder === 'Which tests should I run next?')
  assert.equal(await page.inputValue('#input'), '')
  await page.press('#input', 'Tab')
  assert.equal(await page.inputValue('#input'), 'Which tests should I run next?')
  await page.evaluate(() => localStorage.removeItem('feature.prediction'))
  const originalSolo = await page.evaluate(() => active.id)
  await page.fill('#input', 'keep this Solo draft')
  await page.click('#mode')
  await page.click('#menu button:has-text("协作")')
  await page.waitForSelector('#team')
  const lead = await page.evaluate(() => active.id)
  await send('coordinate')
  const member = '#team .team-member[data-status=waiting]:enabled'
  await page.waitForSelector(member)
  await page.waitForFunction(() => !project.team.pending && !currentJob())
  await page.click(member)
  await page.waitForSelector('#member-request textarea')
  assert.match(await page.innerText('#member-request'), /Which note/)
  await page.fill('#member-request textarea', 'team.txt')
  await shot('live-question')
  await page.click('#member-request .primary')
  await page.waitForSelector('#member-request', { state: 'hidden' })
  await page.waitForFunction(() => !project.team.running && !project.team.pending && !currentJob())
  await page.click(member)
  await page.waitForSelector('#member-request.approval')
  assert.equal(fs.existsSync(join(workspace, 'team.txt')), false)
  await page.click('[aria-controls=member-preview]')
  assert.match(await page.innerText('#member-preview'), /verified/)
  await page.setViewportSize({ width: 720, height: 560 })
  await shot('live-approval')
  await page.click('#member-request .primary')
  await page.waitForSelector('.team-member[data-status=complete]')
  await page.waitForFunction(() => !project.team.pending && !currentJob() && !active.live)
  assert.equal(fs.readFileSync(join(workspace, 'team.txt'), 'utf8'), 'verified')
  assert.equal(await page.locator('#timeline .turn').count(), 1)
  assert.match(await page.innerText('#timeline'), /Team report received/)
  assert.doesNotMatch(await page.innerText('#timeline'), /状态未知|文件净变化未知/)
  assert.doesNotMatch(await page.innerText('#timeline'), /Worker reports \(untrusted|private|review notes/)
  await shot('live-report')
  await send('save convention')
  await page.waitForSelector('#team [data-key^="note-"]')
  await page.click('#team [data-key^="note-"]')
  assert.match(await page.innerText('#composer-panel'), /Use offline fixtures/)
  await page.click('#composer-panel .primary')
  await page.waitForSelector('#composer-panel', { state: 'detached' })
  await send('/memory')
  await page.waitForSelector('#composer-panel .project-note')
  assert.match(await page.innerText('#composer-panel'), /Tests · Use offline fixtures/)
  await page.keyboard.press('Escape')
  await send('/btw summary')
  await page.waitForSelector('#aside-form [role=status]:has-text("旁问答复")')
  await page.keyboard.press('Escape')
  await send('/status')
  await page.waitForSelector('#action-panel dl')
  await page.keyboard.press('Escape')
  await send('/mode solo')
  await page.waitForFunction(() => active?.mode === 'solo' && !currentJob())
  assert.equal(await page.inputValue('#input'), 'keep this Solo draft')
  await send('check')
  await page.click('#pending button:has-text("本会话允许")')
  await idle()
  await send('check')
  await idle()
  assert.equal(fs.readFileSync(join(workspace, 'from-shell.txt'), 'utf8').trim().split(/\r?\n/).length, 2)
  await send('! echo checked')
  await page.waitForSelector('#local-run')
  assert.equal(await page.inputValue('#local-preview'), 'echo checked')
  await page.click('#local-run')
  await page.waitForSelector('#local-run', { state: 'detached' })
  assert.match(await page.inputValue('#local-preview'), /checked/)
  await page.click('#local-cancel')
  await send('unanswered')
  await page.waitForSelector('#steer-options:visible')
  for (let i = 0; i < 60 && !fs.existsSync(env.READY_FILE); i++) await page.waitForTimeout(30)
  assert.ok(fs.existsSync(env.READY_FILE))
  await page.fill('#input', 'second idea')
  await page.click('#steer-options')
  await page.click('#menu button:has-text("撤回")')
  await idle()
  assert.equal(await page.inputValue('#input'), 'unanswered\n\nsecond idea')
  fs.unlinkSync(env.READY_FILE)
  await send('unanswered')
  await page.waitForSelector('#steer-options:visible')
  for (let i = 0; i < 60 && !fs.existsSync(env.READY_FILE); i++) await page.waitForTimeout(30)
  assert.ok(fs.existsSync(env.READY_FILE))
  await page.keyboard.press('Escape')
  await page.keyboard.press('Escape')
  await page.waitForFunction(() => active.status === 'complete' && document.querySelector('#input').value === 'unanswered')
  await send('/chat history all')
  await page.waitForSelector('#revision-log[open] code')
  assert.match(await page.innerText('#revision-log'), /0 · 1/)
  await page.keyboard.press('Escape')
  await page.keyboard.press('Control+t')
  await page.waitForSelector('#team')
  await page.keyboard.press('Control+t')
  await page.waitForSelector('#team', { state: 'hidden' })
  await idle()
  await page.reload()
  await page.waitForSelector('#chat #input:visible')
  await page.click('#show-nav')
  // The offline model gives both conversations the same title. Reopen by
  // identity and check that the coordinator kept its title across a reload.
  const coordinator = await page.evaluate((id) => project.threads.findIndex((t) => t.id === id), lead)
  assert.ok(coordinator >= 0)
  await page.click(`[data-thread="0-${coordinator}"]`)
  await page.waitForSelector('#team .team-member[data-status=complete]')
  assert.equal(await page.innerText('#chat-title'), '离线摘要')
  assert.equal(await page.evaluate(() => active.title_source), 'generated')
  assert.deepEqual(calls.filter((r) => r.op === 'generate_title').map((r) => r.session), [originalSolo, lead])
  await page.waitForSelector('#chat #more')
  assert.match(await page.innerText('#timeline'), /Team report received/)
  assert.doesNotMatch(await page.innerText('#timeline'), /状态未知|文件净变化未知/)
  await page.keyboard.press('Control+t')
  await page.waitForFunction((id) => active?.id === id && !currentJob(), originalSolo)
  assert.ok(await page.isHidden('#team'))
  assert.deepEqual(errors, [])
  const commands = calls.filter((r) => r.op === 'live').map((r) => r.command.op)
  assert.equal(commands.filter((x) => x === 'editor').length, 1)
  assert.equal(commands.filter((x) => x === 'reply_member').length, 2)
  assert.ok(commands.includes('report') && commands.includes('local'))
  assert.ok(!calls.some((r) => ['reply', 'run', 'read'].includes(r.op)))
}

;(async () => {
  const child = spawn(python, [...host, '--workspace-runtime'], { cwd: workspace, env })
  const browser = await chromium.launch()
  const page = await browser.newPage({ viewport: { width: 1120, height: 780 } })
  page.setDefaultTimeout(9000)
  try {
    await attach(page, child)
    await test(page)
    console.log('Retained chat, delegation, report, grant, local command, withdrawal and reopen passed')
  } catch (error) {
    console.error(errors, calls.map((r) => r.command?.op || r.op), await page.innerText('body'))
    throw error
  } finally {
    child.stdin.end()
    if (child.exitCode === null) await once(child, 'close')
    await browser.close()
    fs.rmSync(root, { recursive: true, force: true })
  }
})().catch((error) => { console.error(error); process.exitCode = 1 })

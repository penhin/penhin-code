// Playwright + Chromium, with PENHIN_PYTHON pointing to the checkout environment.
// Real host.py, checkpoints and model adapter. Replace Tauri and the provider.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const { execFileSync, spawn } = require('node:child_process')
const fs = require('node:fs')
const { tmpdir } = require('node:os')
const { basename, join } = require('node:path')
const { pathToFileURL } = require('node:url')

const python = process.env.PENHIN_PYTHON || 'python3'
const flags = ['-I', '-B', '-X', 'utf8', '-u', '-c']
const home = fs.mkdtempSync(join(tmpdir(), 'penhin-actions-'))
const workspace = join(home, 'dashboard')
const env = {
  HOME: home, USERPROFILE: home, PATH: process.env.PATH, LANG: 'C.UTF-8',
  LLM_PROVIDER: 'openai', MODEL_ID: 'offline',
}
const requests = []
const errors = []

async function connect(page) {
  // Seed a paused Worker through the same public store used by the terminal.
  // No model or job should start just because the desktop opens this project.
  execFileSync(python, [...flags, `
from contextlib import closing
from pathlib import Path
from penhin_code.agent.session import open_session
from penhin_code.coordinator.scheduler import Coordinator

root = Path.cwd()
with closing(Coordinator(root)) as coordinator:
    owner = coordinator.open(mode="coordinator")
    open_session(root).update_metadata(name="audit", coordinator_id=owner.id, queued_task="private assignment")
    coordinator.state.set_worker_model(("openai", "offline-worker", None))
`], { cwd: workspace, env })
  const offline = `import sys
def prohibit_network(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "urllib.Request"):
        raise RuntimeError("Unexpected network access in an offline desktop action")
sys.addaudithook(prohibit_network)
` + execFileSync(python, [
    ...flags, 'import runpy, sys; print(runpy.run_path(sys.argv[1])["OFFLINE"])', join(__dirname, 'test_host.py'),
  ], { cwd: workspace, env, encoding: 'utf8' })

  function execute(request) {
    const child = spawn(python, [...flags, offline, join(__dirname, '../host.py')], {
      cwd: workspace, env, timeout: 12000,
    })
    // The host treats early EOF as cancellation. Leave its control pipe open.
    child.stdin.write(JSON.stringify(request) + '\n')
    child.stderr.pipe(process.stderr)
    let output = ''
    child.stdout.setEncoding('utf8')
    child.stdout.on('data', (data) => { output += data })
    return new Promise((resolve, reject) => {
      child.once('error', reject)
      child.once('close', (code) => {
        try {
          assert.equal(code, 0)
          const events = output.trim().split('\n').map((line) => JSON.parse(line))
          const result = events.pop()
          assert.equal(result.type, 'result', request.op + ' ' + JSON.stringify(result))
          if (request.op === 'list') Object.assign(result, { path: workspace, name: basename(workspace) })
          requests.push({ request, result })
          resolve({ events, result })
        } catch (error) {
          errors.push(error)
          reject(error)
        }
      })
    })
  }

  page.on('pageerror', (error) => errors.push(error))
  await page.exposeFunction('runHost', async (path, request) => {
    assert.equal(path, workspace)
    return execute(request)
  })
  await page.addInitScript((workspace) => {
    window.__TAURI__ = {
      event: { listen: () => {} },
      core: {
        Channel: class {},
        invoke: async (name, { path, request, events } = {}) => {
          if (name === 'startup') return { workspace, user: 'Tester', version: '1.0.0' }
          if (name === 'account_usage') return { status: 'unconfigured' }
          if (name === 'git_state') return { branch: 'main', branches: ['main'], dirty: 0 }
          if (name !== 'exchange') throw Error('Unexpected ' + name)
          const response = await window.runHost(path, request)
          for (const event of response.events) events.onmessage(event)
          return response.result
        },
      },
    }
  }, workspace)
  await page.goto(pathToFileURL(join(__dirname, '../ui/index.html')).href)
}

async function test(page) {
  page.setDefaultTimeout(12000)
  const shot = (name) => process.env.ACTION_SHOTS &&
    page.screenshot({ path: join(process.env.ACTION_SHOTS, name + '.png'), animations: 'disabled' })
  const send = async (text) => {
    await page.fill('#input', text)
    await page.press('#input', 'Enter')
  }
  const last = (op) => {
    // Background titles may settle on either side of the foreground response.
    const { request, result } = requests.findLast(({ request }) =>
      (request.op === 'generate_title') === (op === 'generate_title'))
    assert.equal(request.op, op)
    return result
  }
  const close = () => page.keyboard.press('Escape')
  const complete = (index) => page.waitForSelector(`[data-turn="${index}"] [data-state=complete]`)
  await connect(page)
  await page.waitForSelector('#chat #input:visible')
  // Classify new CLI families explicitly. UI discovery is a separate decision.
  const localCommands = JSON.parse(execFileSync(python, [...flags,
    'import json; from penhin_code.cli.commands import CommandRouter; print(json.dumps(CommandRouter().command_names))',
  ], { cwd: workspace, env, encoding: 'utf8' }))
  const families = {
    conversation: ['/plan', '/btw', '/chat', '/status', '/queue'],
    project: ['/mode', '/memory', '/access'],
    application: ['/model', '/settings', '/module', '/help'],
    accounts: ['/login', '/logout'],
  }
  assert.deepEqual(localCommands.sort(), Object.values(families).flat().sort())
  await shot('welcome')
  await send('/help')
  const entries = await page.locator('#composer-panel [data-command] code').allTextContents()
  for (const hidden of [...families.accounts, '/btw', '/queue', '/status', '/help'])
    assert.ok(!entries.includes(hidden), hidden)
  assert.ok(entries.includes('/memory') && entries.includes('/module'))
  await close()
  await page.fill('#input', '/')
  const shortcuts = () => page.locator('#menu.from-draft kbd').allTextContents()
  assert.deepEqual(await shortcuts(), ['/skill:', '/plan', '/review recent', '/help'])
  await shot('new-actions')
  await page.getByRole('menuitem', { name: /复查请求/ }).click()
  await page.waitForFunction(() => document.querySelector('#input').value.includes('review fixture'))
  assert.equal(last('opening_prompt').draft, await page.inputValue('#input'))
  const count = requests.length
  for (const local of ['! git status', '$ git diff']) {
    await send(local)
    assert.equal(await page.inputValue('#input'), local)
  }
  assert.equal(requests.length, count)
  await send('/plan')
  await page.waitForSelector('#mode.planning')
  const plan = last('plan')
  assert.equal(plan.planning, true)
  assert.ok(await page.isVisible('#empty'))
  assert.equal(await page.inputValue('#input'), '')
  await shot('plan')

  // The new draft is followed by the saved plan after a full WebView restart.
  await page.reload()
  await page.click('[data-thread="0-1"]')
  await page.waitForSelector('#mode.planning')
  assert.equal(last('read').session, plan.session)
  await page.click('#new')
  await page.waitForSelector('#mode:not(.planning)')
  await send('hello')
  await complete(0)
  const first = last('run')
  assert.notEqual(first.session, plan.session)
  await page.waitForSelector('#chat-title:text-is("离线摘要")')
  assert.equal(last('generate_title').session, first.session)
  assert.equal(await page.innerText('.turn .answer'), '完成')
  await page.fill('#input', '/')
  assert.deepEqual(await shortcuts(), ['/btw', '/skill:', '/plan', '/status', '/help'])
  await shot('chat-shortcuts')
  await page.fill('#input', '/mem')
  assert.deepEqual(await shortcuts(), ['/memory'])
  await page.fill('#input', '/log')
  assert.equal(await page.locator('#menu:visible').count(), 0)
  await page.fill('#input', '')
  await page.click('#more')
  assert.doesNotMatch(await page.innerText('#menu'), /命令列表|草稿与拼写|旁问|协作记录|权限设置|项目记忆/)
  await close()

  await send('/status')
  await page.waitForSelector('#action-panel dl')
  const status = last('status')
  assert.equal(status.session, first.session)
  assert.match(await page.innerText('#action-panel'), /125 \/ 17/)
  assert.doesNotMatch(await page.innerText('#action-panel'), /private/)
  await shot('status')
  await page.click('#action-panel summary')
  assert.match(await page.innerText('#action-panel'), new RegExp(first.session))
  await close()
  const layout = () => page.evaluate(() => ({
    draft: input.value, scroll: flow.scrollTop,
    rects: ['#input', '#composer', '#flow'].map((s) => document.querySelector(s).getBoundingClientRect().toJSON()),
  }))
  const openStatus = async () => {
    await page.click('#more')
    await page.getByRole('menuitem', { name: '会话状态' }).click()
    await page.waitForSelector('#action-panel dl')
  }
  await page.fill('#input', 'Keep this draft.\nSecond line.')
  const draft = await layout()
  await openStatus()
  assert.deepEqual(await layout(), draft)
  assert.equal(await page.locator('dialog[open]').count(), 0)
  const box = await page.locator('#composer-panel').boundingBox()
  assert.ok(box.width <= 380 && box.y + box.height <= draft.rects[1].y - 6)
  await page.click('#flow', { position: { x: 20, y: 25 } })
  await page.waitForSelector('#composer-panel', { state: 'detached' })
  assert.deepEqual(await layout(), draft)
  await openStatus()
  const size = page.viewportSize()
  await page.setViewportSize({ width: 600, height: 467 })
  await page.waitForFunction(() => {
    const card = document.querySelector('#composer-panel').getBoundingClientRect()
    return card.top > document.querySelector('#window-bar').getBoundingClientRect().bottom &&
      card.bottom < document.querySelector('#composer').getBoundingClientRect().top
  })
  await shot('status-compact')
  await close()
  await page.waitForSelector('#more:focus')
  assert.equal(await page.inputValue('#input'), draft.draft)
  await page.setViewportSize(size)
  await send('/btw question')
  await page.waitForSelector('#aside-form [role=status]:has-text("旁问答复：question")')
  assert.equal(last('aside').revision, status.revision)
  await shot('aside')
  await close()
  await send('/status')
  await page.waitForSelector('#action-panel dl')
  assert.equal(last('status').revision, status.revision)
  assert.equal(await page.locator('.turn').count(), 1)
  await close()

  await send('second')
  await complete(1)
  const second = last('run')
  assert.deepEqual(second.turns.map((turn) => turn.question), ['hello', 'second'])
  const marker = join(workspace, 'untouched.txt')
  fs.writeFileSync(marker, 'local changes')
  await send('/chat history')
  await page.waitForSelector('.checkpoint [data-rewind]')
  const history = last('history')
  assert.deepEqual(history.checkpoints, [[status.revision, 'hello']])
  await shot('history')
  const previous = page.locator('.checkpoint').filter({ hasText: 'hello' })
  await previous.locator('[data-fork]').click()
  await page.click('#apply-checkpoint')
  await page.waitForFunction(() => document.querySelectorAll('.turn').length === 1)
  const fork = last('fork')
  assert.equal(fork.forked_from, first.session)
  assert.notEqual(fork.session, first.session)
  assert.equal(fork.turns.length, 1)
  assert.equal(fork.title_source, 'fallback')
  await page.click('.thread:not(.active):has-text("离线摘要")')
  await complete(1)
  assert.equal(last('read').session, first.session)
  await send('/chat history')
  await previous.locator('[data-rewind]').click()
  await page.click('#apply-checkpoint')
  await page.waitForFunction(() => document.querySelectorAll('.turn').length === 1)
  const rewind = last('rewind')
  assert.equal(rewind.session, second.session)
  assert.equal(requests.at(-1).request.expected_revision, history.revision)
  assert.equal(requests.at(-1).request.revision, status.revision)
  assert.equal(fs.readFileSync(marker, 'utf8'), 'local changes')

  await send('/skill:')
  await page.click('#action-panel button:has-text("review")')
  assert.equal(await page.inputValue('#input'), '/skill:review ')
  await send('/skill:review check tests')
  await complete(1)
  const prompt = last('run').turns[1].question
  assert.match(prompt, /<skill name="review">\nCheck staged files.\n<\/skill>/)
  assert.equal(requests.filter(({ request }) => request.op === 'run').length, 3)

  await send('/chat compact retain tests')
  await page.waitForSelector('#compact-chat')
  assert.equal(await page.inputValue('#action-panel textarea'), 'retain tests')
  const before = last('status')
  await page.click('#compact-chat')
  await page.waitForSelector('#mode:enabled')
  assert.equal(last('compact').session, first.session)
  assert.equal(requests.at(-1).request.expected_revision, before.revision)
  assert.equal(requests.at(-1).request.text, 'retain tests')
  await send('/status')
  await page.waitForSelector('#action-panel dl')
  const after = last('status')
  assert.ok(after.revision > before.revision)
  const { before_tokens, after_tokens } = after.latest_compaction
  assert.ok(before_tokens > after_tokens)
  assert.ok((await page.innerText('#action-panel')).includes(`${before_tokens} → ${after_tokens}`))
  await shot('compact')
  await close()

  await page.click('#new')
  await page.setViewportSize({ width: 720, height: 560 })
  await send('write')
  await page.click('#pending .choices [aria-controls=composer-panel]')
  const waiting = last('run')
  assert.ok(await page.isDisabled('#submit-denial'))
  await page.fill('#denial-feedback', 'keep this file unchanged')
  await shot('feedback')
  await page.click('#submit-denial')
  await complete(0)
  assert.equal(last('reply').session, waiting.session)
  const denial = requests.findLast(({ request }) => request.op === 'reply').request
  assert.equal(denial.request, waiting.request.id)
  assert.equal(denial.feedback, 'keep this file unchanged')
  assert.equal(denial.decision, 'deny')
  assert.ok(!fs.existsSync(join(workspace, 'note.txt')))
  assert.equal(await page.locator('.turn').count(), 1)

  const start = requests.length
  await page.click('#show-nav')
  await page.click('.folder:has(#projectName)', { button: 'right' })
  assert.match(await page.innerText('#menu'), /协作记录与子任务模型/)
  await page.getByRole('menuitem', { name: '项目记忆' }).click()
  await page.waitForSelector('#project-value')
  assert.ok(await page.evaluate(() => !document.querySelector('main').inert))
  await page.fill('#topic', 'build')
  await page.fill('#project-value', 'Keep <source> files')
  await page.click('#project-entry button')
  await page.waitForSelector('.project-note')
  assert.equal(last('remember').topics.build, 'Keep <source> files')
  assert.equal(await page.locator('.project-note source').count(), 0)
  await shot('memory')
  await close()

  await send('/access')
  await page.fill('#project-value', 'untouched.txt')
  await page.click('#project-entry button')
  await page.waitForSelector('.project-note')
  assert.deepEqual(last('reserve').private_inputs, ['untouched.txt'])
  await page.click('.project-note button')
  await page.click('#cancel-project')
  await page.waitForSelector('.project-note')
  assert.deepEqual(last('project').private_inputs, ['untouched.txt'])
  await page.click('.project-note button')
  await page.click('#confirm-project')
  await page.waitForSelector('#project-entry')
  assert.deepEqual(last('release_input').private_inputs, [])
  assert.equal(fs.readFileSync(marker, 'utf8'), 'local changes')
  await close()

  await send('/memory')
  await page.waitForSelector('.project-note')
  assert.equal(last('project').topics.build, 'Keep <source> files')
  await page.click('.project-note button')
  await page.click('#confirm-project')
  await page.waitForSelector('#project-entry')
  assert.deepEqual(last('forget').topics, {})
  await close()

  await send('/mode')
  await page.waitForSelector('#worker-model')
  const saved = last('workers')
  assert.equal(saved.workers.length, 1)
  assert.equal(saved.workers[0].name, 'audit')
  assert.match(await page.innerText('.project-note'), /audit · paused/)
  assert.doesNotMatch(JSON.stringify(saved.workers), /private assignment/)
  assert.equal(await page.inputValue('#worker-model'), 'current')
  await shot('workers')
  await page.selectOption('#worker-model', '')
  await page.click('#save-worker-model')
  await page.waitForSelector('#save-worker-model:disabled')
  assert.equal(last('worker_model').worker_model, null)
  await close()

  await send('/module')
  await page.waitForSelector('#action-panel .note')
  assert.ok(last('modules').modules.some((module) => module.id === 'voice-input'))
  assert.match(await page.innerText('#action-panel'), /voice-input/)
  await close()
  assert.ok(requests.slice(start).every(({ request }) => !['run', 'reply', 'continue'].includes(request.op)))
  assert.deepEqual(errors, [])
  console.log('Desktop chat actions passed with offline Python and real checkpoints')
}

;(async () => {
  let browser
  try {
    fs.mkdirSync(join(home, '.penhin'))
    fs.writeFileSync(join(home, '.penhin/config.json'), '{"credential_backend":"file"}')
    fs.mkdirSync(join(workspace, 'skills/review'), { recursive: true })
    const git = (...args) => execFileSync('git', args, { cwd: workspace, env, stdio: 'pipe' })
    git('init', '-q')
    fs.writeFileSync(join(workspace, 'skills/review/SKILL.md'),
      '---\nname: review\ndescription: Review changes\n---\nCheck staged files.\n')
    git('add', 'skills/review/SKILL.md')
    git('-c', 'user.name=Tester', '-c', 'user.email=test@example.invalid', 'commit', '-q', '-m', 'review fixture')
    browser = await chromium.launch()
    const page = await browser.newPage({ offline: true, viewport: { width: 1280, height: 800 } })
    await test(page)
  } catch (error) {
    console.error(errors[0] || error)
    process.exitCode = 1
  } finally {
    await browser?.close()
    fs.rmSync(home, { recursive: true, force: true })
  }
})()

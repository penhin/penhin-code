// A local WebView fixture. No installed plugin, microphone or network access.
const assert = require('node:assert/strict')
const { chromium } = require('playwright')
const { join } = require('node:path')
const { pathToFileURL } = require('node:url')

async function run(page) {
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.addInitScript(() => {
    const enabled = new Set()
    let generation = 0, recording
    window.calls = []
    window.__TAURI__ = {
      event: { listen() {} },
      core: {
        Channel: class {},
        invoke: async (method, args = {}) => {
          const { request, events, id } = args
          if (method === 'startup') return { runtime: true, workspace: '/example', version: '1.0.0', user: 'Tester' }
          if (method === 'preferences') return { latest: '1.0.0' }
          if (method === 'git_state') return { branch: 'main', branches: ['main'], dirty: 0 }
          if (method === 'account_usage') return { status: 'unconfigured' }
          if (method === 'steer' || method === 'cancel') {
            if (!recording || recording.id !== id) throw Error('Wrong plugin job')
            if (method === 'steer' && (args.update.op !== 'finish_audio' || args.session !== 'saved'))
              throw Error('Wrong microphone target')
            window.calls.push({ op: method })
            recording.stop(method === 'cancel')
            return true
          }
          if (method !== 'exchange') throw Error('Unexpected ' + method)
          if (request.op === 'list') return {
            name: 'example', path: '/example', models: [], permission: 'default',
            capabilities: ['modules', 'workspace_runtime', 'enhancements'],
            sessions: [{ id: 'saved', title: 'Saved', status: 'complete' }], archived: [],
          }
          if (request.op === 'modules') return { modules: [], capabilities: ['notes', 'voice'] }
          if (request.op !== 'live') throw Error('Unexpected request ' + request.op)
          const c = request.command
          window.calls.push(c)
          const response = { type: 'result', session: 'saved', active_workers: 0 }
          if (c.op === 'chat' && c.action.op === 'read')
            return { ...response, status: 'complete', permission: 'default', mode: 'solo', turns: [] }
          if (c.mode !== 'solo' || c.session !== 'saved') throw Error('Incorrect command target')
          if (c.op === 'capability') {
            if (c.action === 'enable') {
              generation++
              enabled.add(c.name)
            }
            if (c.action === 'disable') enabled.delete(c.name)
            return {
              ...response,
              capabilities: ['notes', 'voice'].map((name) => ({ name, enabled: enabled.has(name) })),
              commands: [...enabled].map((name) => ({
                name: '/' + name + ':run',
                title: '<img src=x onerror="window.injected=true">',
                registration: String(generation), audio: name === 'voice',
              })),
            }
          }
          if (c.op !== 'plugin' || c.registration !== String(generation)) throw Error('Invalid registration')
          if (c.text.startsWith('/voice:run')) {
            if (c.record !== true) throw Error('Missing microphone consent')
            return new Promise((resolve) => {
              recording = {
                id,
                stop(cancelled) {
                  events.onmessage({ type: 'recording', session: 'saved', active: false, seconds: 0 })
                  recording = null
                  resolve({ ...response, replacement: cancelled ? 'must not be applied' : 'transcript' })
                },
              }
              setTimeout(() => events.onmessage({ type: 'recording', session: 'saved', active: true, seconds: 5 }), 10)
            })
          }
          if (c.text.includes('delayed')) await new Promise((resolve) => { window.finishPlugin = resolve })
          if (c.text.includes('wrong')) return { ...response, session: 'other', replacement: 'not yours' }
          return { ...response, feedback: '<b>Done</b>', replacement: c.draft + 'from plugin' }
        },
      },
    }
  })
  await page.goto(pathToFileURL(join(__dirname, '../ui/index.html')).href)
  const send = async (text) => {
    await page.fill('#input', text)
    await page.press('#input', 'Enter')
  }
  const readDraft = () => page.inputValue('#input')
  const shot = (name) => process.env.FRAME_SHOTS && page.screenshot({
    path: join(process.env.FRAME_SHOTS, name + '.png'),
  })
  const waitForDraft = (text) => page.waitForFunction((value) =>
    document.querySelector('#input').value === value && !currentJob(), text)
  await page.click('#show-nav')
  await page.click('[data-thread="0-1"]')
  await page.waitForFunction(() => active?.id === 'saved' && !currentJob())
  await send('/module')
  await page.click('[data-capability="notes"]')
  assert.ok(!await page.isVisible('#dialog'))
  assert.ok(await page.isVisible('#composer-panel #confirm-enable'))
  await shot('enhancement-confirm')
  assert.equal(await page.evaluate(() => calls.filter((c) => c.action === 'enable').length), 0)
  await page.click('#confirm-enable')
  await page.waitForSelector('[data-plugin="/notes:run"]')
  assert.equal(await page.locator('#enhancements img').count(), 0)
  await page.fill('#input', 'draft: ')
  await page.evaluate(() => showModules())
  await page.click('[data-plugin="/notes:run"]')
  await page.fill('#plugin-form input', '"two words"')
  await shot('enhancement-command')
  await page.press('#plugin-form input', 'Enter')
  await waitForDraft('draft: from plugin')
  assert.equal(await page.evaluate(() => calls.find((c) => c.op === 'plugin').text), '/notes:run "two words"')
  await send('/notes:run delayed')
  await page.waitForFunction(() => !!window.finishPlugin)
  await page.evaluate(() => {
    input.value = 'I edited this'
    input.dispatchEvent(new Event('input'))
    finishPlugin()
  })
  await waitForDraft('I edited this')
  await send('/notes:run wrong')
  await page.waitForFunction(() => calls.some((c) => c.text === '/notes:run wrong') && !currentJob())
  assert.equal(await readDraft(), '/notes:run wrong')
  await send('/module disable notes')
  await page.waitForFunction(() => calls.some((c) => c.action === 'disable') && !currentJob())
  assert.equal(await page.locator('[data-plugin="/notes:run"]').count(), 0)
  await send('/module enable voice')
  await page.click('#confirm-enable')
  await page.waitForSelector('[data-plugin="/voice:run"]')
  await send('/voice:run')
  await page.click('#audio-cancel')
  assert.equal(await page.evaluate(() => calls.filter((c) => c.record).length), 0)
  assert.equal(await readDraft(), '/voice:run')
  await send('/voice:run')
  await page.click('#audio-allow')
  await page.waitForSelector('#audio-finish:enabled')
  await shot('enhancement-recording')
  await page.click('#audio-finish:enabled')
  await waitForDraft('transcript')
  await send('/voice:run')
  await page.click('#audio-allow')
  await page.waitForSelector('#audio-finish:enabled')
  await page.evaluate(() => window.dispatchEvent(new Event('blur')))
  await waitForDraft('/voice:run')
  assert.equal(await page.evaluate(() => calls.filter((c) => c.op === 'cancel').length), 1)
  assert.equal(await page.evaluate(() => calls.filter((c) => c.op === 'chat' && c.action.op !== 'read').length), 0)
  assert.deepEqual(errors, [])
}

;(async () => {
  const browser = await chromium.launch()
  try {
    const page = await browser.newPage({ viewport: { width: 720, height: 560 }, reducedMotion: 'reduce' })
    page.setDefaultTimeout(5000)
    await run(page)
    console.log('Desktop module and microphone controls passed')
  } finally {
    await browser.close()
  }
})().catch((error) => {
  console.error(error)
  process.exitCode = 1
})

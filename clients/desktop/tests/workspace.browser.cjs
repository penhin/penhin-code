// Run with Playwright + Chromium. The in-memory bridge never touches a real workspace.
const { chromium } = require('playwright')
const { pathToFileURL } = require('node:url')
const assert = require('node:assert/strict')
const path = require('node:path')

async function test(page) {
  const errors = []
  page.on('pageerror', (e) => {
    console.error(e)
    errors.push(e.message)
  })
  await page.addInitScript(() => {
    const listeners = {}
    const sessions = {}
    const store = (path) => (sessions[path] ??= { sessions: [], archived: [] })
    const config = { permission: 'auto-review', version: '1.2.3' }
    window.running = {}
    window.calls = []
    window.updateActions = []
    window.__TAURI__ = {
      event: { listen: (n, fn) => (listeners[n] = fn) },
      core: {
        Channel: class {},
        invoke: async (method, args = {}) => {
          const { id, path, request: r, events } = args
          calls.push([method, path, id, r, args.message])
          if (method === 'startup')
            return { workspace: '/alpha', version: '1.0.0', user: 'Tester', updater: !!location.hash }
          if (method === 'select_workspace') return '/beta'
          if (method === 'suggest_files') return ['src/', 'src/app.js']
          if (method === 'consume_drop') return { files: ['one.md'] }
          if (method === 'desktop_update') {
            updateActions.push([args.action, args.version])
            if (args.action === 'cached') return location.hash === '#cached' ? '2.0.0' : null
            if (args.action === 'install') {
              if (window.cancelInstall) throw 'cancelled'
              throw Error('offline, no installer')
            }
            if (location.hash === '#installed') {
              events.onmessage({ percent: 42 })
              await new Promise((resolve) => {
                window.verifyUpdate = resolve
              })
              events.onmessage({ verifying: true })
              await new Promise((resolve) => {
                window.finishUpdate = resolve
              })
            }
            if (window.offline) throw Error('offline')
            return '2.0.0'
          }
          if (method === 'notify_task' || method === 'minimize_window') return
          if (method === 'open_file') {
            window.openedFile = [path, args.name]
            return
          }
          if (method === 'git_state') return { branch: 'main', branches: ['main', 'folder/topic'], dirty: 0 }
          if (method === 'review') {
            if (r.op === 'list') return { state: 'ok', branch: 'main', files: [{ path: 'work.txt', index: '?', worktree: '?' }] }
            return { state: 'ok', patch: '@@ -0,0 +1 @@\n+' + path + '\n', added: 1, removed: 0 }
          }
          if (method === 'switch_branch') return { branch: args.name, dirty: 0 }
          if (method === 'preferences')
            return r.op === 'release' ? { latest: window.releaseVersion || '1.0.0' } : config
          if (method === 'cancel') {
            const job = Object.values(running).find((j) => j.id === id)
            job?.finish({ cancelled: true, status: 'pending' })
            return !!job
          }
          if (method === 'steer') {
            const job = Object.values(running).find((j) => j.id === id && j.session === args.session)
            if (!job) throw Error('wrong chat')
            if (job.broken) throw Error('closed pipe')
            const { op, ...update } = args.update
            if (op === 'recall') {
              const index = job.updates.findIndex((u) => u.id === update.id)
              if (index >= 0) job.recalled(job.updates.splice(index, 1)[0].id)
            } else {
              if (op !== 'steer') throw Error('unknown control')
              job.updates.push(update)
            }
            return
          }
          if (method !== 'exchange') throw Error('Unexpected ' + method)
          const state = store(path)
          const catalog = () =>
            structuredClone({
              ...config,
              ...state,
              path,
              name: path.slice(1),
              model: 'local',
              provider: 'fake',
              models: [],
            })
          if (r.op === 'list') {
            const data = catalog()
            if (window.externalStatus) data.sessions.at(-1).status = window.externalStatus
            return data
          }
          const target = state.sessions.find((t) => t.id === r.session)
          if (r.op === 'read') {
            if (window.disconnect === 'unreadable') throw Error('read failed')
            return structuredClone(target.result)
          }
          if (r.op === 'rename') {
            target.title = target.result.title = r.text
            return structuredClone(target.result)
          }
          if (r.op === 'archive') {
            state.sessions.splice(state.sessions.indexOf(target), 1)
            state.archived.push(target)
            return catalog()
          }
          if (['restore', 'delete'].includes(r.op)) {
            const row = state.archived.splice(
              state.archived.findIndex((t) => t.id === r.session),
              1,
            )[0]
            if (r.op === 'restore') state.sessions.push(row)
            return catalog()
          }
          if (window.fail) {
            window.fail = false
            throw Error('offline')
          }
          const thread = target || { id: path + id, title: r.text }
          if (!target) state.sessions.push(thread)
          events.onmessage({ type: 'session', session: thread.id, permission: config.permission, can_steer: !window.legacy })
          if (window.disconnect) {
            thread.result = { ...thread.result, status: 'interrupted', request: null }
            throw Error('lost response')
          }
          return new Promise((resolve) => {
            running[path] = {
              id,
              session: thread.id,
              updates: [],
              accepted: (ids) => events.onmessage({ type: 'steering', ids }),
              recalled: (id) => events.onmessage({ type: 'recalled', id }),
              stream: (text) => events.onmessage({ type: 'delta', text }),
              step: (file, status) => events.onmessage({ type: 'step', id: 'same-id', tool: 'read', text: file, status }),
              command: () => events.onmessage({
                type: 'step', id: 'cmd', tool: 'bash', status: 'done', text: 'check',
                command: { exit_code: 0, comparison: 'unknown' },
              }),
              finish: ({ task, ...extra } = {}) => {
                const turns = thread.result?.turns || []
                if (r.op === 'run')
                  turns.push({ question: r.text, text: ['**' + path + '**'], images: r.images })
                turns.at(-1).task = task ?? {
                  status: extra.cancelled ? 'cancelled' : extra.request ? 'waiting' : 'complete',
                  changes: [],
                }
                thread.result = { session: thread.id, title: thread.title, status: 'idle', turns, ...extra }
                delete running[path]
                resolve(structuredClone(thread.result))
              },
            }
          })
        },
      },
    }
    window.nativeEvent = (type, payload) => listeners[type]({ payload })
  })
  await page.goto(pathToFileURL(path.resolve(__dirname, '../ui/index.html')).href)
  page.setDefaultTimeout(3500)
  const click = (selector) => page.locator(selector).click()
  const input = page.locator('#input')
  const send = async (text) => {
    await input.fill(text)
    await input.press('Enter')
  }
  const attachFileAndImage = async () => {
    await page.evaluate(() => nativeEvent('penhin-drop'))
    await page.evaluate(async () => {
      const clipboardData = new DataTransfer()
      const blob = await new Promise((r) => document.createElement('canvas').toBlob(r))
      clipboardData.items.add(new File([blob], 'screenshot.png', { type: 'image/png' }))
      document.querySelector('#input').dispatchEvent(new ClipboardEvent('paste', { clipboardData }))
    })
    await page.waitForSelector('.thumbnail')
  }
  const menuItem = (label) => page.locator('#menu button').filter({ hasText: label }).click()
  await input.fill('请检查 @sr')
  await page.waitForSelector('#menu[data-anchor=references] .chosen')
  await input.press('ArrowDown')
  await input.press('Tab')
  await attachFileAndImage()
  assert.equal(await page.locator('#files [data-remove]').count(), 2)
  await input.press('Enter')
  assert.match(
    await page.evaluate(() => calls.filter((c) => c[3]?.op === 'run')[0][3].text),
    /src\/app\.js.*one.md/,
  )
  await page.waitForSelector('.turn-status[data-state=running]')
  await page.evaluate(() => {
    running['/alpha'].step('alpha.txt', 'running')
    running['/alpha'].stream('**alpha**\n\n')
  })
  await page.waitForSelector('.answer strong')
  await send('keep <columns>')
  await input.fill('check commas')
  await click('#steer')
  await page.waitForFunction(() => running['/alpha'].updates.length === 2)
  const updates = await page.evaluate(() => running['/alpha'].updates)
  assert.deepEqual(updates.map((u) => u.text), ['keep <columns>', 'check commas'])
  assert.notEqual(updates[0].id, updates[1].id)
  assert.match(updates[1].id, /^[a-f0-9]{32}$/)
  assert.equal(await input.inputValue(), '')
  assert.match(await page.innerText('#steering'), /check commas/)
  assert.ok(await page.isVisible('#send .stop'))
  await input.fill('alpha draft')
  await click('#add-project')
  await page.waitForSelector('#projectName:text-is("beta")')
  await send('B')
  assert.ok(await page.isHidden('#steering'))
  await page.evaluate(() => {
    running['/beta'].step('beta.txt', 'running')
    running['/beta'].stream('beta')
    running['/alpha'].accepted(running['/alpha'].updates.map((u) => u.id))
    running['/alpha'].step('alpha.txt', 'error')
    running['/alpha'].stream('background')
  })
  await page.waitForSelector('.answer:has-text("beta")')
  await input.fill('keep the totals')
  await input.press('Control+Shift+Enter')
  await page.waitForFunction(() => running['/beta'].updates.length === 1)
  const [betaUpdate] = await page.evaluate(() => running['/beta'].updates)
  await send('reconsider')
  await page.waitForFunction(() => running['/beta'].updates.length === 2)
  assert.equal(betaUpdate.urgent, true)
  assert.equal(await page.evaluate(() => calls.filter((c) => c[3]?.op === 'reply').length), 0)
  assert.match(await page.innerText('#timeline'), /beta\.txt/)
  assert.doesNotMatch(await page.innerText('#timeline'), /alpha\.txt/)
  await click('#review-changes')
  await page.waitForSelector('#review .diff-row')
  assert.equal(await page.textContent('#review code'), '/beta')
  await page.keyboard.press('Escape')
  assert.equal(await page.evaluate(() => Object.keys(running).length), 2)
  await page.keyboard.press('Control+j')
  assert.equal(await page.locator('.job-row').count(), 2)
  await page.locator('.job-row .item').filter({ hasText: 'alpha' }).click()
  assert.equal(await input.inputValue(), 'alpha draft')
  assert.deepEqual(await page.locator('.steering-message').allTextContents(), ['补充keep <columns>', '补充check commas'])
  assert.ok(await page.isHidden('#steering'))
  assert.equal(await page.locator('.turn').count(), 1)
  assert.match(await page.innerText('#timeline'), /background/)
  assert.match(await page.innerText('#timeline'), /1 步失败/)
  assert.doesNotMatch(await page.innerText('#timeline'), /beta\.txt/)
  await click('.toggle-steps')
  assert.equal(await page.locator('.steps[open]').count(), 0)
  await click('.toggle-steps')
  assert.equal(await page.locator('.steps[open]').count(), 1)
  assert.equal(await page.locator('.steps li').count(), 1)
  await page.evaluate(() => running['/alpha'].stream('\n\nlong\n\n'.repeat(50)))
  await page.waitForFunction(() => document.querySelectorAll('.answer p').length > 40)
  await page.evaluate(() => (document.querySelector('#flow').scrollTop = 40))
  await page.evaluate(() => running['/alpha'].stream('tail'))
  await page.waitForSelector('#jump-end')
  assert.ok(await page.evaluate(() => document.querySelector('#flow').scrollTop < 120))
  await click('#jump-end')
  await page.keyboard.press('Escape')
  await page.waitForSelector('#pending .primary')
  await page.waitForSelector('.turn-status[data-state=cancelled]')
  await click('.turn-review')
  await page.locator('#review').getByText('本轮没有净变化').waitFor()
  await click('[data-source=git]')
  await page.waitForSelector('#review .diff-row')
  assert.equal(await page.textContent('#review code'), '/alpha')
  await click('#dismiss')
  assert.deepEqual(await page.evaluate(() => Object.keys(running)), ['/beta'])
  await page.evaluate(() =>
    running['/beta'].finish({
      status: 'waiting',
      pending_steering: running['/beta'].updates.map((u) => u.id),
      request: {
        kind: 'tool_approval',
        id: 'q',
        message: 'check',
        tool: 'bash',
        action: 'command',
        command: 'echo beta',
      },
    }),
  )
  assert.doesNotMatch(await page.innerText('#pending'), /echo beta/)
  await click('#pending .primary')
  await page.waitForSelector('.turn-status[data-state=running]')
  // A resumable session can have a stopped turn. A file list alone cannot identify its patch.
  await page.evaluate(() => running['/alpha'].finish({
    status: 'pending',
    task: { status: 'failed', changes: [{ path: 'partial.txt', operation: 'modified' }] },
  }))
  await page.waitForSelector('.turn-status[data-state=failed]')
  assert.match(await page.innerText('#pending'), /执行失败/)
  assert.match(await page.innerText('.net'), /停止时净变化.*partial\.txt/s)
  await click('.net-file [data-editor]')
  assert.deepEqual(await page.evaluate(() => window.openedFile), ['/alpha', 'partial.txt'])
  const reviewCount = () => page.evaluate(() => calls.filter(([method]) => method === 'review').length)
  const before = await reviewCount()
  await click('.net-file [data-review]')
  await page.locator('#review .review-message').filter({ hasText: '记录中缺少' }).waitFor()
  assert.equal(await reviewCount(), before)
  await page.keyboard.press('Escape')
  assert.equal(await input.inputValue(), 'alpha draft')
  await click('#pending .primary')
  await page.waitForSelector('.turn-status[data-state=running]')
  assert.equal(await page.locator('.turn-files').count(), 0)
  await page.evaluate(() => running['/alpha'].command())
  await page.locator('.comparison').filter({ hasText: '本轮尚未结束' }).waitFor()
  assert.equal(await page.locator('.command-scope').count(), 0)
  await page.evaluate(() => running['/alpha'].finish())
  await page.waitForSelector('.turn-status[data-state=complete]')
  await click('.folder:has-text("beta")')
  await page.waitForSelector('.turn-status[data-state=waiting]')
  assert.match(await page.innerText('#pending'), /echo beta/)
  assert.match(await page.innerText('#steering'), /keep the totals/)
  await page.locator('#steering button').last().click()
  assert.equal(await input.inputValue(), 'reconsider')
  assert.equal(await page.locator('#steering > div').count(), 1)
  await input.fill('')
  await click('#pending .primary')
  await page.waitForFunction(() => running['/beta'])
  const betaReply = await page.evaluate(() => calls.filter((c) => c[3]?.op === 'reply').at(-1)[3])
  assert.deepEqual(betaReply.steering, [betaUpdate])
  assert.equal(betaReply.decision, 'approve')
  assert.equal(betaReply.request, 'q')
  await page.evaluate((id) => running['/beta'].accepted([id]), betaUpdate.id)
  await page.waitForSelector('.steering-message:has-text("keep the totals")')
  const fileApproval = (request) => page.evaluate((fields) => running['/beta'].finish({
    status: 'waiting',
    request: { kind: 'tool_approval', action: 'edit', tool: 'edit', paths: ['note.txt'], ...fields },
  }), request)
  await fileApproval({
    id: 'edit',
    message: '保存的预览\n\n--- a/note.txt\n+++ b/note.txt\n@@ -1 +1,2 @@\n-old\n+new\n+more\n',
    preview_stats: { files: 1, added: 2, removed: 1 },
  })
  await page.waitForSelector('#pending .primary')
  assert.match(await page.innerText('#pending'), /新增 2 行，删除 1 行/)
  await click('#pending [aria-controls=request-preview]')
  assert.match(await page.innerText('#request-preview'), /-old[\s\S]*\+more/)
  await click('#pending .primary')
  await fileApproval({
    id: 'old-edit',
    message: '1 file(s), +1 / -0: note.txt\n\n--- a/note.txt\n+++ b/note.txt\n@@ -1 +1,2 @@\n old\n+extra\n',
  })
  await page.waitForSelector('#pending .primary')
  assert.match(await page.innerText('#pending'), /新增 1 行/)
  await click('#pending .primary')
  assert.equal(await page.evaluate(() => calls.filter((c) => c[3]?.op === 'reply').at(-1)[3].request), 'old-edit')
  await page.evaluate(() => running['/beta'].finish())
  await click('.branch')
  await click('[data-ref="1"]')
  assert.equal(await page.innerText('#branch'), 'folder/topic')
  await page.locator('.thread.active').click({ button: 'right' })
  await menuItem('重命名')
  await page.locator('dialog input').fill('renamed')
  await click('dialog .confirm')
  await click('#more')
  await menuItem('归档会话')
  await click('.archived')
  await click('.archived-chat .pref-button')
  await page.waitForSelector('h1:text-is("renamed")')
  await click('#more')
  await menuItem('归档会话')
  await click('.archived')
  await click('.archived-chat .icon')
  await click('#delete-chat')
  assert.equal(await page.locator('.archived').count(), 0)
  await page.evaluate(() => (window.fail = true))
  await send('retry')
  assert.equal(await input.inputValue(), 'retry')
  await click('#status button')
  await page.evaluate(() => running['/beta'].finish())
  assert.match(await page.innerText('#timeline'), /retry/)
  // An existing chat can lose both the submission and the read before any session event.
  await attachFileAndImage()
  const beforeFailure = await page.evaluate(() => {
    window.fail = true
    window.disconnect = 'unreadable'
    return calls.length
  })
  await send('keep after disconnect')
  const refresh = page.locator('#pending').getByRole('button', { name: '刷新会话' })
  await refresh.waitFor()
  assert.equal(await input.inputValue(), 'keep after disconnect')
  assert.equal(await page.locator('#files [data-remove]').count(), 1)
  assert.equal(await page.locator('#files .thumbnail').count(), 1)
  assert.ok(await page.isDisabled('#send'))
  assert.equal(await page.locator('#status button').count(), 0)
  await page.evaluate(() => { window.disconnect = null })
  await refresh.click()
  await page.waitForSelector('#send:enabled')
  assert.equal(await input.inputValue(), 'keep after disconnect')
  const exchanges = await page.evaluate(
    (start) => calls.slice(start).filter(([method]) => method === 'exchange').map((c) => c[3].op),
    beforeFailure,
  )
  assert.deepEqual(exchanges, ['run', 'read', 'read'])
  await click('#files [data-remove]')
  await click('#files [data-remove-image]')
  await input.fill('')
  await page.keyboard.press('Control+,')
  await click('#notify-tasks')
  await click('[data-page=about]')
  await click('#check-release')
  await page.waitForSelector('#release-status:text("已是最新")')
  await page.evaluate(() => (window.releaseVersion = '1.10.0'))
  await click('#check-release')
  await page.waitForSelector('#release-status:text("1.10.0")')
  assert.ok(await page.isHidden('#update-now'))
  await page.evaluate(() => {
    signedUpdates = true
  })
  await click('#check-release')
  await click('#release-status button')
  await page.waitForSelector('#prefs-error:has-text("草稿")')
  assert.equal(await page.evaluate(() => calls.filter((c) => c[0] === 'desktop_update').length), 1)
  await page.keyboard.press('Escape')
  await click('.folder:has-text("alpha")')
  await input.fill('')
  await page.keyboard.press('Control+,')
  await click('[data-page=about]')
  await click('#release-status button')
  await page.waitForSelector('#prefs-error:has-text("失败")')
  await page.keyboard.press('Escape')
  await send('sensitive example')
  await page.evaluate(() => nativeEvent('penhin-close'))
  await click('#keep-going')
  await page.evaluate(() => {
    document.hasFocus = () => false
    running['/alpha'].finish()
  })
  await page.waitForFunction(() => calls.some((c) => c[0] === 'notify_task'))
  assert.ok(await page.evaluate(() => calls.some((c) => c[0] === 'minimize_window')))
  assert.equal(await page.evaluate(() => calls.find((c) => c[0] === 'notify_task')[4]), 'alpha · 任务已完成')
  // Another client can act on the same wait, or the approval response can be lost.
  for (const failure of ['external', 'interrupted', 'unreadable']) {
    await send('check')
    await page.evaluate(() => running['/alpha'].finish({
      status: 'waiting',
      request: {
        kind: 'tool_approval', id: 'approval', message: 'Check',
        tool: 'bash', action: 'command', command: 'echo ok',
      },
    }))
    await input.fill('keep draft')
    if (failure === 'external') {
      await page.evaluate(() => { window.externalStatus = 'interrupted' })
      await click('#more')
      await menuItem('刷新工作区')
      assert.match(await page.innerText('#pending'), /penhin --resume/)
      assert.equal(await page.locator('#pending button').count(), 0)
      await page.evaluate(() => { window.externalStatus = null })
      await click('#new')
      continue
    }
    const start = await page.evaluate((mode) => {
      window.disconnect = mode
      return calls.length
    }, failure)
    await click('#pending .primary')
    await page.waitForSelector('#status:text("lost response")')
    const requests = await page.evaluate((i) =>
      calls.slice(i).filter(([method]) => method === 'exchange').map((c) => c[3]), start)
    assert.deepEqual(requests.map((r) => r.op), ['reply', 'read'])
    assert.equal(requests[0].session, requests[1].session)
    assert.equal(requests[0].request, 'approval')
    assert.equal(await page.locator('#status button').count(), 0)
    assert.equal(await page.isDisabled('#send'), true)
    assert.equal(await input.inputValue(), 'keep draft')
    await page.evaluate(() => { window.disconnect = null })
    if (failure === 'unreadable') {
      assert.doesNotMatch(await page.innerText('#pending'), /penhin --resume/)
      await page.locator('#pending').getByRole('button', { name: '刷新会话' }).click()
      const last = await page.evaluate(() => calls.filter(([m]) => m === 'exchange').at(-1)[3])
      assert.deepEqual(last, requests[1])
    }
    assert.ok((await page.innerText('#pending')).includes('penhin --resume ' + requests[1].session))
    assert.equal(await page.locator('#pending button').count(), 0)
    assert.equal(await input.inputValue(), 'keep draft')
    await click('#new')
  }
  // A late update is never a new run. Returning to a draft cannot overwrite newer typing.
  await page.reload()
  await page.waitForSelector('#input')
  await send('check')
  await page.waitForSelector('#steer')
  await input.fill('change of plan')
  await click('#steer-options')
  await menuItem('优先纠偏')
  await page.waitForFunction(() => running['/alpha'].updates[0]?.urgent)
  await input.fill('existing')
  await click('#steering button')
  await page.waitForSelector('#steering', { state: 'hidden' })
  assert.equal(await input.inputValue(), 'change of plan\n\nexisting')
  assert.equal(await page.evaluate(() => running['/alpha'].updates.length), 0)
  assert.equal(await page.locator('.steering-message').count(), 0)
  await page.evaluate(() => localStorage.setItem('sendKey', 'mod'))
  await send('too late')
  assert.equal(await page.locator('#steering > div').count(), 0)
  await input.press('Control+Enter')
  await page.waitForFunction(() => running['/alpha'].updates.length === 1)
  await page.evaluate(() => localStorage.removeItem('sendKey'))
  await input.fill('newer draft')
  await page.evaluate(() => running['/alpha'].finish())
  await page.waitForSelector('#status:has-text("未确认送达")')
  assert.equal(await input.inputValue(), 'too late\n\nnewer draft')
  assert.equal(await page.evaluate(() => calls.filter((c) => c[3]?.op === 'run').length), 1)
  await send('check again')
  await page.waitForSelector('#steer')
  await attachFileAndImage()
  await send('keep files')
  assert.equal(await page.locator('#files [data-remove], #files [data-remove-image]').count(), 2)
  assert.equal(await input.inputValue(), 'keep files')
  assert.equal(await page.evaluate(() => running['/alpha'].updates.length), 0)
  await click('#files [data-remove]')
  await click('#files [data-remove-image]')
  await page.evaluate(() => { running['/alpha'].broken = true })
  await send('pipe failed')
  await page.waitForFunction(() => document.querySelector('#input').value === 'pipe failed')
  assert.ok(await page.isHidden('#steer'))
  assert.ok(await page.isVisible('#send .stop'))
  await page.evaluate(() => running['/alpha'].finish())
  await page.waitForSelector('#send .stop', { state: 'hidden' })
  await page.evaluate(() => { window.legacy = true })
  await send('old host')
  await page.waitForFunction(() => running['/alpha'])
  await send('keep on old host')
  assert.equal(await input.inputValue(), 'keep on old host')
  assert.ok(await page.isHidden('#steer'))
  await click('#send')
  await page.waitForSelector('#pending .primary')
  assert.equal(await input.inputValue(), 'keep on old host')
  await page.setViewportSize({ width: 720, height: 560 })
  assert.ok(await page.evaluate(() => document.body.scrollWidth <= innerWidth))
  assert.deepEqual(errors, [])
  await page.setViewportSize({ width: 1300, height: 820 })
  await page.clock.install()
  const base = page.url()
  async function restart(hash) {
    await page.goto(base + hash)
    await page.reload()
    await page.waitForFunction(() => updateActions.length && !checkingUpdate())
    await page.waitForSelector('#input')
  }
  await restart('#installed')
  await page.keyboard.press('Control+,')
  await click('[data-page=about]')
  assert.equal(await page.isChecked('#auto-check'), true)
  await page.clock.fastForward(5500)
  await page.waitForSelector('#release-status:text("42%")')
  assert.ok(await page.isDisabled('#check-release'))
  assert.ok(await page.isHidden('#update-now'))
  await page.evaluate(() => window.verifyUpdate())
  await page.waitForSelector('#release-status:text("正在验证")')
  await page.evaluate(() => window.finishUpdate())
  await page.waitForSelector('#release-status button[aria-label="更新并重启"] svg')
  assert.equal(await page.innerText('#release-status button'), '')
  await click('#auto-check')
  await page.keyboard.press('Escape')
  await page.waitForSelector('#update-now[aria-label="更新并重启"] svg')
  assert.equal(await page.innerText('#update-now'), '')
  assert.match(await page.getAttribute('#update-now', 'title'), /2\.0\.0/)
  await send('busy')
  await page.waitForFunction(() => running['/alpha'])
  await click('#update-now')
  await page.waitForSelector('#notice:has-text("任务")')
  assert.deepEqual(await page.evaluate(() => updateActions.map(([name]) => name)), ['cached', 'prepare'])
  await page.evaluate(() => running['/alpha'].finish())
  await restart('#cached')
  await page.clock.fastForward(5 * 3600000)
  await page.evaluate(() => (window.cancelInstall = true))
  await click('#update-now')
  await page.waitForFunction(() => updateActions.length === 2 && !checkingUpdate())
  assert.ok(await page.isVisible('#update-now'))
  assert.ok(await page.isHidden('#notice'))
  await page.evaluate(() => (window.cancelInstall = false))
  await click('#update-now')
  await page.waitForSelector('#notice:has-text("失败")')
  assert.deepEqual(await page.evaluate(() => updateActions), [
    ['cached', undefined],
    ['install', '2.0.0'],
    ['install', '2.0.0'],
  ])
  await restart('#disabled')
  await page.clock.fastForward(5 * 3600000)
  assert.deepEqual(await page.evaluate(() => updateActions.map(([name]) => name)), ['cached'])
  await page.keyboard.press('Control+,')
  await click('[data-page=about]')
  assert.equal(await page.isChecked('#auto-check'), false)
  await click('#check-release')
  await page.waitForSelector('#release-status button')
  await page.evaluate(() => {
    window.offline = true
  })
  await click('#check-release')
  await page.waitForSelector('#release-status button')
  await page.keyboard.press('Escape')
  assert.equal(await page.isVisible('#update-now'), true)
  assert.deepEqual(errors, [])
  console.log('Desktop interaction checks passed')
}
;(async () => {
  const browser = await chromium.launch()
  try {
    const page = await browser.newPage({ offline: true, viewport: { width: 1300, height: 820 } })
    await test(page)
  } finally {
    await browser.close()
  }
})().catch((e) => {
  console.error(e)
  process.exitCode = 1
})

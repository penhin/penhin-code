// Run with Playwright + Chromium. DESIGN_SHOTS optionally captures the same states checked here.
const { chromium } = require('playwright')
const { pathToFileURL } = require('node:url')
const assert = require('node:assert/strict')
const path = require('node:path')

async function checkApproval(page, labels) {
  const buttons = page.locator('#pending .choices button')
  assert.deepEqual(await buttons.allInnerTexts(), labels)
  assert.ok(await buttons.evaluateAll((items) => {
    const bounds = document.querySelector('#pending').getBoundingClientRect()
    return items.every((button) => {
      const box = button.getBoundingClientRect()
      return button.scrollWidth <= button.clientWidth && button.scrollHeight <= button.clientHeight &&
        box.left >= bounds.left && box.right <= bounds.right && box.top >= bounds.top && box.bottom <= bounds.bottom
    })
  }))
}

async function exercise(page, runtime = false) {
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('requestfailed', (request) => {
    if (['script', 'stylesheet'].includes(request.resourceType())) errors.push('Missing resource ' + request.url())
  })
  page.on('dialog', async (dialog) => {
    errors.push('Native dialog ' + dialog.message())
    await dialog.dismiss()
  })
  page.setDefaultTimeout(4000)
  await page.addInitScript((runtime) => {
    if (runtime) localStorage.setItem('language', 'en')
    const model = { model: 'gpt-6.3-astra', provider: 'openai', levels: ['medium', 'high'], thinking: 'medium', configured: true }
    const workspace = '/workspace/penhin-code'
    const question = '梳理会话从等待到完成的流程，补充桌面端的回归测试。'
    const session = 'design-test'
    const step = { type: 'step', id: 'read-1', tool: 'read', text: 'src/agent/session.py', status: 'done' }
    const intro = { type: 'text', text: '我会先核对两端使用的等待标识，再检查恢复路径。' }
    const code = 'const pending = await readSession(workspace, sessionId)'
    const answer = {
      type: 'text',
      text: '两端均可从同一条审批记录继续。回归测试覆盖了重开会话与拒绝附言。\n\n```js\n' + code + '\n```',
    }
    window.replies = []
    window.resolutions = []
    window.operations = []
    window.teamCommands = []
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: async (text) => { window.copied = text } } })
    const longPath = 'tests/' + 'retained_checkpoint_'.repeat(12) + 'session.py'
    const failed = {
      session: 'previous-0', title: '核对任务执行证据 · ' + longPath, permission: 'full-access', status: 'pending',
      turns: [
        { question: '先查看恢复记录。', blocks: [intro, step, answer], task: { status: 'complete', changes: [] } },
        {
          question: '请检查这份恢复记录。\n' + longPath,
          blocks: [
            step, { ...step, id: 'read-2', text: longPath },
            { type: 'steering', text: '保留之前的修改。' },
            {
              type: 'step', tool: 'bash', text: 'python -m pytest ' + longPath, status: 'error',
              command: { number: 1, exit_code: 1, comparison: 'unknown' },
            },
            { type: 'text', text: '用例执行失败。\n\n```text\n' + longPath + '\n```' },
          ],
          task: { status: 'failed', changes: [{ path: longPath, operation: 'modified', preexisting_change: true }] },
        },
      ],
    }
    const waiting = {
      session: 'previous-1', title: '调整工作区的快捷键', status: 'waiting', permission: 'default',
      turns: [
        {
          question: '帮我检查工作区的快捷键，确认搜索和切换会话有没有冲突。',
          blocks: [
            { ...step, text: 'clients/desktop/ui/app.js' },
            { ...step, id: 'read-2', text: 'clients/desktop/ui/workspace.js' },
            { type: 'text', text: '当前 **Ctrl + K** 打开会话搜索，**Ctrl + N** 新建会话。切换到上一个会话还没有快捷键。' },
          ],
          task: { status: 'complete', changes: [] },
        },
        {
          question: '增加切回上一个会话的快捷键，保留搜索的原有操作。',
          blocks: [
            { type: 'text', text: '我会保留搜索和新建会话的快捷键，避开输入法的组合键。' },
            { type: 'step', tool: 'ask_user', text: '选择切换会话的快捷键', status: 'waiting' },
          ],
          task: { status: 'waiting' },
        },
      ],
      request: { kind: 'question', message: '你希望用哪组按键切换会话？', id: 'which-shortcut' },
    }
    const interrupted = {
      session: 'previous-2', title: '为审批流程补充测试', permission: 'default', status: 'interrupted',
      recovery: { id: 'write-2', tool: 'write', text: 'test_session.py', revision: 17 },
      turns: [{ question, blocks: [intro, step], task: { status: 'interrupted' } }],
    }
    window.__TAURI__ = {
      window: { getCurrentWindow: () => ({ isMaximized: async () => false }) },
      event: { listen() {} },
      core: {
        Channel: class {},
        invoke: async (method, { request, events } = {}) => {
          if (method === 'startup') return { workspace, user: 'Developer', version: '1.0.0', runtime }
          if (method === 'git_state') return { branch: 'feature/session-recovery', dirty: 3 }
          if (method === 'account_usage') return { kind: 'api', status: 'unsupported', provider: model.provider }
          if (method !== 'exchange') throw Error('Unexpected method ' + method)
          operations.push(request.op)
          if (request.op === 'list') return {
            ...model, models: [model], permission: 'default', path: workspace, name: 'penhin-code',
            capabilities: ['feedback', 'plan', 'status', 'resolve', 'queue', 'opening_prompt',
              ...(runtime ? ['workspace_runtime'] : [])],
            sessions: [failed.title, waiting.title, interrupted.title].map((title, i) => ({
              id: 'previous-' + i, title, status: ['pending', 'waiting', 'interrupted'][i], updated: Date.now() / 1000 - i * 1200,
            })),
          }
          if (request.op === 'live') {
            const command = request.command
            teamCommands.push(command)
            if (command.op === 'solo') return { owner: 'lead', workers: [] }
            if (!['open', 'member'].includes(command.op)) throw Error('Unexpected team command ' + command.op)
            const approval = (name) => ({
              kind: 'tool_approval', id: name, action: 'edit', paths: [name], allow_session: true,
              message: name === 'recover.py'
                ? '1 file(s), +40 / -0: ' + name + '\n\n' +
                  Array.from({ length: 40 }, (_, i) => '+assert records[' + i + '].is_ready()').join('\n')
                : '1 file(s), +1 / -0: ' + name + '\n\n+assert session.is_ready()',
            })
            return {
              session: 'lead', owner: 'lead', mode: 'coordinator', status: 'waiting', title: 'Review session recovery',
              permission: 'default', active_workers: 0, can_report: false, request: approval('recover.py'),
              turns: [{ question: 'Check the recovery changes across both clients.', blocks: [
                { type: 'text', text: 'The desktop tests are ready. Please review the changes before I continue.' },
              ], task: { status: 'waiting' } }],
              workers: [
                { id: 'api', name: 'Session compatibility and permissions', status: 'waiting' },
                { id: 'cli', name: 'Terminal behavior', status: 'failed' },
                { id: 'docs', name: 'Documentation', status: 'paused' },
                { id: 'ui', name: 'Desktop controls', status: 'complete' },
                { id: 'archived', name: 'Archived', status: 'complete', archived: true },
              ],
              suggestions: [{ key: 'tests', topic: 'Test coverage', text: 'Check each approval path.' }],
              member_view: command.op === 'member' ? { id: 'api', request: approval('test_approval.py') } : undefined,
            }
          }
          if (request.op === 'read' && request.session === interrupted.session) return interrupted
          if (request.op === 'read' && request.session === failed.session) return failed
          if (request.op === 'read' && request.session === waiting.session) return waiting
          if (request.op === 'resolve') {
            resolutions.push(request)
            if (resolutions.length === 1) throw Error('Stale revision')
            return { ...interrupted, status: 'pending', recovery: null }
          }
          if (request.op === 'run') {
            events.onmessage({ type: 'session', session, permission: 'default', can_steer: true })
            events.onmessage({ type: 'delta', text: intro.text })
            events.onmessage({ ...step, status: 'running' })
            window.finishStep = () => events.onmessage(step)
            await new Promise((resolve) => { window.complete = resolve })
            return {
              session, title: '验证会话恢复', status: 'waiting', permission: 'default', revision: 4,
              queue: { action: 'reply', revision: 4 },
              turns: [{ question, blocks: [intro, step], task: { status: 'waiting' } }],
              request: {
                kind: 'tool_approval', id: 'review-1', action: 'edit', paths: ['tests/test_session.py'],
                message: '1 file(s), +1 / -0: tests/test_session.py\n\n--- a/tests/test_session.py\n+++ b/tests/test_session.py\n@@ -12 +12 @@\n+assert resumed.status == "complete"',
              },
            }
          }
          if (request.op === 'reply' || (request.op === 'read' && request.session === session)) {
            if (request.op === 'reply') window.replies.push(request)
            return {
              session, title: '验证会话恢复', status: 'complete', permission: 'default', revision: 5,
              queue: { action: 'follow_up', revision: 5 },
              turns: [{ question, blocks: [intro, step, answer], task: { status: 'complete', changes: [] } }],
            }
          }
          throw Error('Unexpected request ' + request.op)
        },
      },
    }
  }, runtime)
  const shot = (name) => process.env.DESIGN_SHOTS &&
    page.screenshot({ path: path.join(process.env.DESIGN_SHOTS, name + '.png'), animations: 'disabled' })
  const contrast = async () => {
    // Compare the resolved sRGB tokens in both themes, independent of font rasterization.
    const ratios = await page.evaluate(() => {
      const sample = document.createElement('span')
      sample.hidden = true
      document.body.append(sample)
      function luminance(name) {
        sample.style.color = 'var(--' + name + ')'
        const [r, g, b] = getComputedStyle(sample).color.match(/\d+/g).map((value) => {
          const c = Number(value) / 255
          return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
        })
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
      }
      const pairs = [
        ['ink', 'bubble'], ['body', 'paper'], ['soft', 'paper'], ['dim', 'muted-bg'],
        ['on-sky', 'sky'], ['accent-ink', 'rail-selected'], ['warning', 'rail-selected'],
        ['rail-muted', 'sea'], ['minus', 'float'], ['plus', 'float'],
      ].map(([foreground, background]) => {
        const a = luminance(foreground), b = luminance(background)
        return [foreground, background, (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)]
      })
      sample.remove()
      return pairs
    })
    for (const [fg, bg, ratio] of ratios) assert.ok(ratio >= 4.5, `${fg}/${bg} contrast ${ratio}`)
  }
  const geometry = async () => {
    const issues = await page.evaluate(() => {
      const errors = []
      const rect = (selector) => document.querySelector(selector).getBoundingClientRect()
      for (const element of document.querySelectorAll(
        'body, #app, aside, #projects, main, header, #chat, #chat-heading, #team, #flow, #timeline, .turn, .prompt, ' +
        '.user, .body, .steps, .steps summary, .turn-files, #dock, #composer, .tools, #pending, #steering, #prefs, dialog[open]',
      )) {
        if (element.scrollWidth > element.clientWidth + 1) errors.push(element.id || element.className || element.tagName)
      }
      if (rect('main').height) {
        const timeline = rect('#timeline')
        const composer = rect('#composer')
        const heading = rect('#chat-heading')
        const team = rect('#team')
        if (team.height && (team.left !== heading.left || team.right !== heading.right || team.top < heading.bottom ||
          team.bottom > rect('#flow').top || team.height > 60)) errors.push('team overlaps chat')
        for (const box of [timeline, heading]) {
          if (box.left !== composer.left || box.right !== composer.right) errors.push('misaligned columns')
        }
        const title = rect('#chat-title')
        const more = rect('#more')
        if (title.width < 30 || more.left < title.right || more.left - title.right > 16 || more.right > heading.right)
          errors.push('chat menu separated from title')
        if (rect('#window-bar').bottom > heading.top || heading.bottom > rect('#flow').top) errors.push('overlapping headers')
        if (rect('#jump-end').height && rect('#jump-end').bottom > rect('#flow').top) errors.push('jump covers messages')
        for (const turn of document.querySelectorAll('.turn')) {
          const prompt = turn.querySelector('.user')?.getBoundingClientRect()
          const answer = turn.querySelector('.activity').getBoundingClientRect()
          if (prompt && (prompt.bottom > answer.top || Math.abs(prompt.right - answer.right) > 1)) errors.push('misaligned turn')
        }
        if (rect('#flow').bottom > composer.top || composer.bottom > innerHeight) errors.push('obscured message')
        if (rect('#flow').height < 64) errors.push('no space for responses')
        for (const selector of ['#send', '#input', '#mode', '#thinking', '#model']) {
          const box = rect(selector)
          if (box.width <= 0 || box.left < composer.left || box.right > composer.right || box.bottom > composer.bottom)
            errors.push(selector + ' outside composer')
        }
      }
      return errors
    })
    assert.deepEqual(issues, [], JSON.stringify(page.viewportSize()) + ' ' + issues)
  }

  await page.goto(pathToFileURL(path.join(__dirname, '../ui/index.html')).href)
  await page.waitForSelector('#input')
  if (runtime) {
    await exerciseTeam(page, geometry, shot)
    assert.deepEqual(errors, [])
    return
  }
  assert.equal(await page.locator('#chat #chat-heading > h1 + #more').count(), 1)
  assert.equal(await page.locator('main > header').count(), 0)
  assert.equal(await page.locator('aside :is(#projectName,.branch,#review-changes,#tone)').count(), 4)
  assert.equal(await page.locator('#model > #thinking').count(), 1)
  assert.ok(await page.isHidden('#team'))
  await page.press('#more', 'Enter')
  await page.waitForSelector('#menu[data-anchor=more] [role=menuitem]:focus')
  assert.equal(await page.getAttribute('#menu [role=menuitem]:focus', 'title'), null)
  assert.ok(Math.abs((await page.locator('#menu').boundingBox()).x - (await page.locator('#more').boundingBox()).x) < 1)
  assert.match(await page.innerText('#menu'), /重命名会话/)
  assert.doesNotMatch(await page.innerText('#menu'), /新建会话|刷新工作区|已归档会话|后台任务/)
  await page.keyboard.press('Escape')
  await page.waitForSelector('#more:focus')
  await page.click('.folder', { button: 'right' })
  assert.match(await page.innerText('#menu'), /刷新工作区/)
  assert.match(await page.innerText('#menu'), /后台任务/)
  assert.doesNotMatch(await page.innerText('#menu'), /重命名会话|归档会话/)
  await page.keyboard.press('Escape')
  await page.waitForSelector('.folder[aria-expanded=true] + .nav-more[aria-expanded=false]:focus')
  await page.press('.folder', 'Enter')
  await page.waitForSelector('.folder[aria-expanded=false]:focus')
  await page.keyboard.press('Tab')
  await page.keyboard.press('Enter')
  await page.waitForSelector('.folder[aria-expanded=false] + .nav-more[aria-expanded=true]')
  assert.match(await page.innerText('#menu'), /刷新工作区/)
  await page.keyboard.press('Escape')
  await page.press('.folder', 'Enter')
  await page.waitForSelector('.folder[aria-expanded=true]:focus')

  const paused = page.locator('.thread:has(.task-badge.paused)')
  const options = page.getByRole('button', { name: /会话选项.*核对任务执行证据/ })
  const opacity = () => options.evaluate((button) => getComputedStyle(button).opacity)
  const title = paused.locator('.ellipsis')
  const original = await title.boundingBox()
  assert.equal(await opacity(), '0')
  await paused.hover()
  assert.equal(await opacity(), '1')
  const badge = await paused.locator('.task-badge').boundingBox()
  assert.ok(badge.x + badge.width <= (await options.boundingBox()).x)
  await options.click()
  await page.mouse.move(0, 0)
  assert.equal(await opacity(), '1')
  assert.doesNotMatch(await page.innerText('#menu'), /会话状态|归档会话/)
  await shot('sidebar-chat-menu')
  await page.getByRole('menuitem', { name: '重命名会话' }).click()
  assert.match(await page.inputValue('#composer-panel input'), /^核对任务执行证据/)
  await page.evaluate(() => renderNav())
  await page.keyboard.press('Escape')
  assert.ok(await options.evaluate((button) => button === document.activeElement))
  assert.equal(await page.innerText('.thread.active'), '新会话')
  await page.focus('#input')
  assert.equal(await opacity(), '0')
  assert.deepEqual(await title.boundingBox(), original)
  await contrast()
  await geometry()
  await shot('new-chat')
  const tools = page.locator('.tools')
  for (const name of ['引用文件或添加图片', /Solo.*模式与权限/, /模型.*Astra.*推理强度.*中/, '发送消息']) {
    await page.keyboard.press('Tab')
    assert.ok(await tools.getByRole('button', { name }).evaluate((button) => button.matches(':focus-visible')))
  }
  await page.fill('#input', '梳理会话从等待到完成的流程，补充桌面端的回归测试。')
  await page.press('#input', 'Enter')
  await page.waitForSelector('.steps li .tool-state.running')
  assert.ok(await page.isVisible('[data-state=running] .turn-result:text-is("运行中")'))
  assert.ok(await page.isHidden('#status'))
  assert.equal(await page.innerText('#chat-title'), '新会话')
  assert.equal(await page.textContent('.thread.active .ellipsis'), '新会话')
  assert.equal(await options.count(), 0)
  await paused.click({ button: 'right' })
  assert.ok(await page.isHidden('#menu'))
  await page.press('.thread.active + .nav-more', 'Enter')
  assert.match(await page.innerText('#menu'), /停止任务/)
  await page.keyboard.press('Escape')
  await page.fill('#input', '下一轮检查失败路径。')
  await page.press('#input', 'Alt+Enter')
  await page.waitForSelector('#steering [data-dequeue]')
  await geometry()
  await shot('queued')
  assert.ok(await page.getByRole('textbox', { name: '补充当前任务的要求' }).isVisible())
  await tools.getByRole('button', { name: '补充选项' }).press('Enter')
  await page.waitForSelector('#steer-options[aria-expanded=true]')
  await page.keyboard.press('Escape')
  await page.waitForSelector('#steer-options[aria-expanded=false]:focus-visible')
  await page.keyboard.press('Tab')
  await page.waitForSelector('#send:focus-visible .stop')
  await page.waitForSelector('#control-tip:text-is("停止本轮 (Esc)")')
  await page.focus('.steps summary')
  await page.keyboard.press('Space')
  await page.evaluate(() => finishStep())
  await page.waitForSelector('.steps[data-step-state=done]', { state: 'attached' })
  assert.ok(await page.isVisible('.steps summary:focus'))
  assert.equal(await page.locator('.steps[open]').count(), 0)
  await page.keyboard.press('Enter')
  await page.waitForSelector('.steps[open]')
  await geometry()
  await shot('running')
  await page.evaluate(() => complete())
  await page.waitForSelector('#pending .primary')
  assert.ok(await page.isVisible('.steps[open] summary:focus'))
  assert.equal(await page.inputValue('#input'), '下一轮检查失败路径。')
  assert.ok(await page.getByRole('textbox', { name: '下一条消息草稿' }).isVisible())
  assert.ok(await tools.getByRole('button', { name: '发送消息' }).isDisabled())
  assert.ok(await page.isHidden('#steering'))
  await page.fill('#input', '这只是下一条消息的草稿。')
  await page.click('[aria-controls=request-preview]')
  await page.waitForSelector('#request-preview')
  await geometry()
  await shot('approval')
  await page.setViewportSize({ width: 600, height: 467 })
  await geometry()
  await page.focus('#request-preview')
  assert.ok(await page.locator('#request-preview').evaluate((preview) =>
    preview.getBoundingClientRect().bottom <= document.querySelector('#pending').getBoundingClientRect().bottom + 1))
  await shot('approval-compact')
  await checkApproval(page, ['拒绝', '拒绝并附言', '允许一次'])
  await page.waitForSelector('#request-title:has-text("允许修改文件 tests/test_session.py")')
  await page.keyboard.press('Shift+Tab')
  await page.waitForSelector('#pending .primary:focus-visible')
  await page.keyboard.press('Shift+Tab')
  await page.waitForSelector('#pending [aria-controls=composer-panel]:focus-visible')
  await shot('approval-focus-compact')
  await page.keyboard.press('Enter')
  await page.waitForSelector('#dock > #composer-panel #denial-feedback:focus')
  assert.equal(await page.locator('dialog[open]').count(), 0)
  assert.ok(await page.isDisabled('#submit-denial'))
  await page.keyboard.press('Escape')
  await page.waitForSelector('#dialog', { state: 'hidden' })
  assert.equal(await page.evaluate(() => replies.length), 0)
  assert.ok(await page.isVisible('#pending button[aria-controls=composer-panel]:focus'))
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.keyboard.press('Enter')
  await page.fill('#denial-feedback', '请先补上异常路径。')
  await shot('feedback')
  await page.click('#submit-denial')
  await page.waitForSelector('.speaker[data-state=complete]')
  assert.ok(await page.isVisible('#input:focus'))
  assert.ok(await page.isHidden('.steps[open] li'))
  assert.equal(await page.innerText('.process > summary'), '执行过程 · 1 步')
  assert.ok(await page.isVisible('.activity > .answer'))
  assert.deepEqual(
    await page.evaluate(() => replies.map(({ session, decision, request, feedback }) => ({ session, decision, request, feedback }))),
    [{ session: 'design-test', decision: 'deny', request: 'review-1', feedback: '请先补上异常路径。' }],
  )
  assert.equal(await page.inputValue('#input'), '这只是下一条消息的草稿。')
  await page.setViewportSize({ width: 1600, height: 960 })
  await geometry()
  assert.equal(await page.locator('.thread time, .turn-number, .tool-state.done').count(), 0)
  assert.equal(await page.locator('.speaker[data-state=complete] .turn-status').count(), 0)
  assert.doesNotMatch(await page.innerText('#projects'), /刚刚|已暂停|等待确认|结果未知/)
  for (const [kind, name] of [['paused', '已暂停'], ['waiting', '等待确认'], ['error', '结果未知']]) {
    const badge = page.locator('.thread .task-badge.' + kind)
    assert.equal(await badge.innerText(), '')
    assert.ok(await badge.getByRole('img', { name }).isVisible())
    assert.ok(await badge.locator('svg').isVisible())
  }
  await shot('completed')
  await page.press('.process > summary', 'Space')
  assert.ok(await page.isVisible('.steps[open] li'))
  await page.keyboard.press('Tab')
  await paused.focus()
  // A stationary pointer can cross unrelated elements as the answer expands.
  await page.dispatchEvent('#flow', 'pointerout')
  await page.dispatchEvent('.activity', 'pointerover')
  await page.waitForSelector('#control-tip:text-is("已暂停")')
  await page.keyboard.press('Tab')
  assert.ok(await page.isHidden('#control-tip'))
  assert.ok(await options.evaluate((button) => button.matches(':focus-visible')))
  await page.keyboard.press('Enter')
  await page.evaluate(() => {
    // Simulate a background refresh changing the position of the menu's owner.
    project.threads.reverse()
    renderNav()
  })
  await page.keyboard.press('Escape')
  assert.ok(await options.evaluate((button) => button.matches(':focus-visible')))
  await page.click('#more')
  assert.match(await page.innerText('#menu'), /刷新会话/)
  assert.doesNotMatch(await page.innerText('#menu'), /新建会话|刷新工作区|已归档会话|后台任务/)
  await shot('chat-menu')
  await page.keyboard.press('Escape')
  await page.click('.thread:has-text("调整工作区的快捷键")')
  await page.waitForSelector('#pending textarea')
  await page.press('.turn:first-child .process > summary', 'Enter')
  await page.click('.turn:first-child .toggle-steps')
  assert.equal(await page.locator('.turn:first-child .steps[open]').count(), 1)
  await page.click('.turn:first-child .toggle-steps')
  assert.equal(await page.locator('.turn:first-child .steps[open]').count(), 0)
  assert.equal(await page.locator('.turn:last-child .steps[open]').count(), 1)
  await page.fill('#pending textarea', 'Ctrl + Alt + 左方向键')
  await page.fill('#input', '下一步请补充按键测试。')
  await geometry()
  await shot('question')
  await page.setViewportSize({ width: 600, height: 467 })
  await page.getByRole('textbox', { name: '你希望用哪组按键切换会话？' }).press('Tab')
  await page.waitForSelector('#pending .primary:focus-visible')
  await geometry()
  await shot('question-compact')
  await page.setViewportSize({ width: 1600, height: 960 })
  await page.click('.thread:has-text("为审批流程补充测试")')
  await page.waitForSelector('#pending [aria-controls=composer-panel]')
  await page.fill('#input', '核实期间的草稿')
  const recordOutcome = async () => {
    await page.click('#pending [aria-controls=composer-panel]')
    assert.ok(await page.isDisabled('[data-outcome=success]'))
    await page.fill('#composer-panel textarea', '已核对文件，写入失败。')
    await page.click('[data-outcome=failure]')
  }
  await recordOutcome()
  await page.waitForSelector('#status.error:has-text("Stale revision")')
  await geometry()
  await shot('conflict')
  assert.equal(await page.evaluate(() => resolutions.length), 1)
  assert.ok(await page.isHidden('#pending .primary'))
  await recordOutcome()
  await page.waitForSelector('#pending .primary')
  assert.deepEqual(await page.evaluate(() => operations.slice(-4)), ['read', 'resolve', 'read', 'resolve'])
  assert.deepEqual(await page.evaluate(() => resolutions.at(-1)), {
    op: 'resolve', session: 'previous-2', call: 'write-2', outcome: 'failure',
    text: '已核对文件，写入失败。', expected_revision: 17,
  })
  assert.equal(await page.inputValue('#input'), '核实期间的草稿')
  await page.click('.thread:has-text("调整工作区的快捷键")')
  await page.waitForSelector('#pending textarea')
  assert.equal(await page.inputValue('#pending textarea'), 'Ctrl + Alt + 左方向键')
  assert.equal(await page.inputValue('#input'), '下一步请补充按键测试。')
  await page.click('.thread:has-text("验证会话恢复")')
  await page.waitForSelector('.speaker[data-state=complete]')
  await page.keyboard.press('Control+,')
  await page.click('[data-page=appearance]')
  await page.click('[data-theme=night]')
  await contrast()
  await geometry()
  await shot('appearance')
  await page.click('[data-page=general]')
  await page.selectOption('#pref-lang', 'en')
  await page.keyboard.press('Escape')
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 720, height: 560 })
  await page.waitForSelector('#show-nav')
  await geometry()
  await page.click('#show-nav')
  assert.ok(await page.evaluate(() => document.querySelector('main').inert))
  await page.keyboard.press('Escape')
  await page.waitForSelector('#show-nav:focus')
  await page.click('#show-nav')
  await page.click('.thread.active', { button: 'right' })
  await page.keyboard.press('Escape')
  await page.waitForSelector('.thread.active + .nav-more:focus')
  assert.ok(await page.evaluate(() => document.querySelector('main').inert))
  await page.keyboard.press('Enter')
  await shot('sidebar-chat-menu-compact')
  await page.getByRole('menuitem', { name: 'Rename chat' }).click()
  await page.waitForSelector('#composer-panel input:focus')
  assert.ok(await page.evaluate(() => !document.querySelector('main').inert))
  assert.equal(await page.inputValue('#composer-panel input'), '验证会话恢复')
  await page.keyboard.press('Escape')
  await page.waitForSelector('#show-nav:focus')
  await page.focus('#mode')
  await page.keyboard.press('Enter')
  await page.waitForSelector('#menu [role=menuitem]:focus')
  await page.keyboard.press('End')
  assert.ok(await page.isVisible('#menu [role=menuitem]:last-child:focus-visible'))
  await page.keyboard.press('Escape')
  await page.waitForSelector('#mode:focus')
  await page.keyboard.press('Control+k')
  await page.waitForSelector('#dialog input:focus')
  assert.ok(await page.evaluate(() => document.getAnimations().length === 0))
  await page.keyboard.press('Escape')
  await page.waitForSelector('#dialog', { state: 'hidden' })
  await shot('compact')
  // A 720 x 560 window at 120% zoom leaves approximately 600 x 467 CSS pixels.
  await page.setViewportSize({ width: 600, height: 467 })
  await page.keyboard.press('Control+,')
  await page.click('[data-page=appearance]')
  for (let i = 0; i < 6; i++) await page.click('#larger')
  await geometry()
  await page.keyboard.press('Escape')
  await page.fill('#input', 'A long draft\n'.repeat(15))
  await geometry()
  await shot('zoomed')
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.click('.thread:has-text("核对任务执行证据")')
  await page.waitForSelector('.speaker[data-state=failed]')
  await page.waitForSelector('#pending .primary')
  assert.equal(await page.locator('.turn').count(), 2)
  assert.equal(await page.locator('.steps li .tool-state.error').count(), 1)
  assert.equal(await page.locator('.steering-message').count(), 1)
  assert.ok(await page.isVisible('.net-file .prior'))
  assert.equal(await page.inputValue('#input'), '')
  await geometry()
  await shot('failure')
  await page.setViewportSize({ width: 600, height: 467 })
  await page.evaluate(() => { document.querySelector('#flow').scrollTop = 0 })
  await page.waitForSelector('#jump-end')
  await geometry()
  const heading = await page.locator('#chat-heading').boundingBox()
  await page.press('#jump-end', 'Enter')
  await page.waitForSelector('#jump-end', { state: 'hidden' })
  assert.deepEqual(await page.locator('#chat-heading').boundingBox(), heading)
  assert.ok(await page.locator('.turn:last-child pre').evaluate((pre) => pre.scrollWidth > pre.clientWidth))
  await geometry()
  await shot('failure-compact')
  assert.ok(await page.locator('.net-file .prior').evaluate((prior) =>
    prior.clientHeight < 2 * parseFloat(getComputedStyle(prior).lineHeight)))
  await page.press('.turn:last-child [data-copy-prompt]', 'Enter')
  assert.equal(await page.evaluate(() => copied), await page.innerText('.turn:last-child .user'))
  assert.deepEqual(errors, [])
}

async function exerciseTeam(page, geometry, shot) {
  const options = page.getByRole('button', { name: /Workspace options.*penhin-code/ })
  assert.equal(await options.evaluate((button) => getComputedStyle(button).opacity), '1')
  await options.tap()
  await page.waitForSelector('#menu [role=menuitem]:has-text("Refresh workspace")')
  await page.keyboard.press('Escape')
  const choose = async (name) => {
    await page.click('#mode')
    await page.getByRole('menuitem', { name, exact: true }).click()
  }
  await page.fill('#input', 'Solo draft')
  await choose('Coordinator')
  await page.waitForSelector('#mode.coordinator')
  assert.equal(await page.innerText('#mode'), 'Coordinator')
  assert.equal(await page.locator('.team-member').count(), 5)
  assert.equal(await page.locator('.team-member[data-key=archived]').count(), 0)
  assert.equal(await page.inputValue('#input'), '')
  await page.fill('#input', 'Coordinator draft')
  await geometry()
  await shot('coordinator')
  for (const [width, height] of [[720, 560], [600, 467]]) {
    await page.setViewportSize({ width, height })
    await geometry()
    assert.ok(await page.locator('#pending .primary').evaluate((button) =>
      button.getBoundingClientRect().bottom <= document.querySelector('#pending').getBoundingClientRect().bottom))
  }
  await page.waitForSelector('#jump-end:visible')
  await page.press('#jump-end', 'Enter')
  await page.waitForSelector('#jump-end', { state: 'hidden' })
  assert.ok(await page.locator('.activity').evaluate((answer) =>
    answer.getBoundingClientRect().bottom <= document.querySelector('#flow').getBoundingClientRect().bottom))
  await shot('coordinator-compact')
  await checkApproval(page, ['Deny', 'Deny with feedback', 'Allow matching calls in this chat', 'Allow once'])
  // Returning from the end of a long preview must also reveal keyboard focus.
  await page.press('[aria-controls=request-preview]', 'Enter')
  await page.locator('#request-preview span:last-child').evaluate((el) => el.scrollIntoView({ block: 'end' }))
  await page.locator('#flow').evaluate((el) => { el.scrollTop = 0 })
  await page.waitForSelector('#jump-end:visible')
  assert.ok(await page.locator('#pending').evaluate((el) => el.scrollTop > el.clientHeight))
  await page.press('#jump-end', 'Enter')
  await page.waitForSelector('#pending [aria-controls=request-preview]:focus-visible')
  await checkApproval(page, ['Deny', 'Deny with feedback', 'Allow matching calls in this chat', 'Allow once'])
  assert.equal(await page.inputValue('#input'), 'Coordinator draft')
  await page.keyboard.press('Enter')
  assert.ok(await page.isHidden('#request-preview'))
  const mode = page.getByRole('button', { name: /Coordinator.*Mode and permissions/ })
  assert.ok(await mode.locator('svg:last-child').isVisible())
  await page.focus('#team-refresh')
  for (let i = 0; i < 5; i++) await page.keyboard.press('Tab')
  await page.waitForSelector('.team-member[data-key=note-tests]:focus-visible')
  assert.ok(await page.locator('.team-members').evaluate((el) => el.scrollWidth > el.clientWidth && el.scrollLeft > 0))
  assert.equal(await page.innerText('.team-member[data-key=docs]'), 'Documentation')
  assert.ok(await page.getByRole('button', { name: 'Documentation · Paused' }).isVisible())
  assert.equal(await page.innerText('.team-member[data-status=complete]'), 'Desktop controls')
  await page.press('.team-member[data-key=api]', 'Enter')
  await page.waitForSelector('#member-approval')
  await page.click('#member-request [aria-controls=member-preview]')
  await page.waitForSelector('#member-preview')
  assert.equal(await page.locator('#member-preview').count(), 1)
  assert.equal(await page.locator('#request-preview').count(), 1)
  assert.ok(await page.isHidden('#request-preview'))
  assert.equal(await page.locator('#member-request .choices button').count(), 4)
  await geometry()
  await shot('member-approval')
  await page.keyboard.press('Escape')
  await page.waitForSelector('.team-member[data-key=api]:focus')
  assert.equal(await page.inputValue('#input'), 'Coordinator draft')
  await choose('Solo')
  await page.waitForSelector('#team', { state: 'hidden' })
  assert.equal(await page.inputValue('#input'), 'Solo draft')
  assert.equal(await page.locator('.team-member').count(), 0)
  assert.deepEqual(await page.evaluate(() => teamCommands), [
    { op: 'open' }, { op: 'member', member: 'api', session: 'lead' }, { op: 'solo' },
  ])
}

;(async () => {
  const browser = await chromium.launch()
  try {
    await exercise(await browser.newPage({ offline: true, viewport: { width: 1280, height: 800 } }))
    await exercise(await browser.newPage({ offline: true, hasTouch: true, viewport: { width: 1280, height: 800 } }), true)
    console.log('Desktop chat layout, streaming, feedback, Coordinator and keyboard checks passed')
  } finally {
    await browser.close()
  }
})().catch((error) => {
  console.error(error)
  process.exitCode = 1
})

// Production UI in Chromium, simulated Tauri transport and responses. No account or network.
const assert = require('node:assert/strict')
const { chromium } = require('playwright')
const { join } = require('node:path')
const { pathToFileURL } = require('node:url')

async function exercise(page) {
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.setDefaultTimeout(4000)
  await page.addInitScript(() => {
    const profile = { model: 'deepseek-flash', provider: 'deepseek', thinking: 'high', configured: true, levels: ['off', 'high'] }
    const workspace = '/workspace/list-tools'
    const turns = []
    const text = (text) => ({ type: 'text', text })
    const step = (tool, text) => ({ type: 'step', tool, text, status: 'done' })
    const single = {
      blocks: [
        text('我先检查列表合并和渲染时的顺序。'),
        step('read', 'src/items.ts'), step('edit', 'src/items.ts'),
        { ...step('bash', 'npm test -- items'), command: { number: 1, exit_code: 0, comparison: 'same' } },
        text([
          '**保留首次出现的顺序**，重复项只显示一次。',
          '```ts\nexport function unique(items: string[]) {\n  return [...new Set(items)]\n}\n```',
          '| 用例 | 输入 | 输出 | 结果 |\n|---|---|---|---|\n| 重复项 | `A B A` | `A B` | 通过 |\n| 空列表 | `[]` | `[]` | 通过 |',
        ].join('\n\n')),
      ],
      files: [['src/items.ts', 5, 1]],
      task: { status: 'complete', elapsed_ms: 18500, changes: [{ path: 'src/items.ts', operation: 'modified', preexisting_change: true }] },
    }
    const multi = {
      blocks: [
        step('read', 'src/items.ts'), step('read', 'test/items.test.ts'),
        step('edit', 'test/items.test.ts'), step('write', 'docs/examples.md'),
        text([
          '## 边界用例',
          '用固定输入检查空值、重复项和大小写。保留原始顺序，**不改写输入数组**。',
          '```ts\nconst items = ["prefix", "prefix", "TAIL", "tail"]\nexpect(unique(items)).toEqual(["prefix", "TAIL", "tail"])\n```',
          '| 编号 | 输入 | 期望输出 | 首次出现顺序 | 大小写 | 保留空值 | 输入不变 | 结果 |\n|---:|---|---|---|---|---|---|---|\n' +
            Array.from({ length: 18 }, (_, i) => '| ' + (i + 1) + ' | a b a | a b | 保持 | 区分 | 是 | 是 | 通过 |').join('\n'),
          '文档示例与用例已更新。尚未运行完整测试。',
        ].join('\n\n')),
      ],
      files: [['test/items.test.ts', 7, 2], ['docs/examples.md', 4, 0]],
      task: { status: 'complete', changes: [
        { path: 'test/items.test.ts', operation: 'modified' }, { path: 'docs/examples.md', operation: 'created' },
        { path: 'docs/old.md', operation: 'deleted' },
      ] },
    }
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: async (value) => { window.copied = value } } })
    window.__TAURI__ = {
      event: { listen() {} },
      core: {
        Channel: class {},
        invoke: async (method, { request, events } = {}) => {
          if (method === 'startup') return { user: 'Developer', version: 'fixture' }
          if (method === 'account_usage') return { status: 'unsupported' }
          if (method === 'select_workspace') return workspace
          if (method === 'git_state') return { branch: 'main', dirty: 1 }
          if (method !== 'exchange') throw Error(method)
          if (request.op === 'list') return {
            ...profile, models: [profile], path: workspace, name: 'list-tools', permission: 'default', sessions: [],
            capabilities: ['generate_title'],
          }
          if (request.op === 'generate_title') return { session: 'demo', revision: 4, title: '列表去重与顺序验证' }
          if (request.op !== 'run' || request.provider !== profile.provider || request.model !== profile.model)
            throw Error('Unexpected fixture request')
          if (turns.length === 2) {
            events.onmessage({ type: 'session', session: 'demo' })
            let body = ''
            window.delta = (chunk) => {
              body += chunk
              events.onmessage({ type: 'delta', text: chunk })
            }
            window.delta('```ts\nconst keys = ' + 'item, '.repeat(32))
            await new Promise((resolve) => { window.finish = resolve })
            turns.push({ question: request.text, blocks: [text(body)], task: { status: 'complete', changes: [] } })
          } else turns.push({ question: request.text, ...(turns.length ? multi : single) })
          return { session: 'demo', title: turns[0].question, title_source: 'fallback', status: 'complete', permission: 'default', turns }
        },
      },
    }
  })
  const shot = async (name) => {
    if (process.env.DESIGN_SHOTS)
      await page.screenshot({ path: join(process.env.DESIGN_SHOTS, name + '.png'), animations: 'disabled' })
  }
  const end = async (name, lastRow = '.edits .file:last-child') => {
    await page.locator('#flow').hover()
    await page.mouse.wheel(0, 8000)
    await page.waitForFunction(() => {
      const el = document.querySelector('#flow')
      return el.scrollHeight - el.clientHeight - el.scrollTop <= 1
    })
    const bounds = await page.evaluate((selector) => {
      const rect = (s) => document.querySelector(s).getBoundingClientRect()
      const last = rect('.turn:last-child ' + selector)
      const flow = rect('#flow')
      const composer = rect('#composer')
      const overflow = [...document.querySelectorAll('#flow,#timeline,.turn,.activity,.answer,.turn-files,#composer')]
        .filter((element) => element.scrollWidth > element.clientWidth + 1)
      return { overflow: overflow.length, top: flow.top, lastTop: last.top, lastBottom: last.bottom, flowBottom: flow.bottom, input: composer.top }
    }, lastRow)
    assert.equal(bounds.overflow, 0)
    console.log(name, JSON.stringify(bounds))
    assert.ok(bounds.top <= bounds.lastTop && bounds.lastBottom <= bounds.flowBottom && bounds.flowBottom <= bounds.input)
    await shot(name)
  }
  await page.goto(pathToFileURL(join(__dirname, '../ui/index.html')).href)
  await page.waitForSelector('#open:focus')
  await shot('first-launch')
  await page.keyboard.press('Enter')
  await page.waitForSelector('#input:focus')
  const question = '给列表增加去重处理，展示代码和测试结果。'
  await page.fill('#input', question)
  await page.press('#input', 'Enter')
  await page.waitForSelector('#chat-title:text-is("列表去重与顺序验证")')
  assert.equal(await page.getByRole('columnheader').count(), 4)
  assert.ok(await page.isHidden('.process-body'))
  assert.ok(await page.isHidden('.net-file'))
  assert.equal(await page.innerText('.process > summary'), '用时 19 秒')
  await end('single', 'tbody tr:last-child')
  await page.press('.process > summary', 'Enter')
  assert.equal(await page.innerText('.tool-label >> nth=2'), '已运行 1 条命令')
  await page.press('.steps:last-child summary', 'Enter')
  assert.ok(await page.locator('.tool-label').evaluateAll((labels) => labels.every((el) =>
    el.scrollWidth <= el.clientWidth && parseFloat(getComputedStyle(el).fontSize) >= 14)))
  await page.press('.net summary', 'Enter')
  assert.ok(await page.isVisible('.net[open] .prior'))
  assert.ok(await page.isHidden('.edits .file'))
  assert.equal(await page.getAttribute('.net-file .file', 'aria-description'), '审阅变更')
  await end('single-net', 'tbody tr:last-child')
  const scope = page.getByRole('button', { name: '净变化范围' })
  await page.press('.md-table', 'Tab')
  assert.ok(await scope.evaluate((button) => button.matches(':focus-visible')))
  await page.waitForSelector('#control-tip:has-text("可能包含同期其他改动")')
  await shot('net-scope')
  await page.keyboard.press('Escape')
  assert.ok(await page.isHidden('#control-tip'))
  await page.keyboard.press('Tab')
  await page.waitForSelector('.turn-review:focus-visible')
  await page.press('.edits summary', 'Enter')
  assert.ok(await page.isHidden('.net-file'))
  assert.ok(await page.isVisible('.turn-review'))
  assert.equal(await page.locator('.edits .counts').count(), 1)
  assert.equal(await page.getAttribute('.edits .file', 'aria-description'), '在编辑器中打开当前文件')
  await end('single-expanded')
  await page.locator('.turn [data-copy-prompt]').focus()
  await page.mouse.wheel(0, -8000)
  await page.waitForFunction(() => document.querySelector('#flow').scrollTop === 0)
  await page.waitForSelector('#chat-title:text-is("列表去重与顺序验证")')
  assert.equal(await page.innerText('.user'), question)
  assert.equal(await page.innerText('.thread.active'), '列表去重与顺序验证')
  await shot('first-expanded')
  await page.press('.command-evidence .info-tip', 'Space')
  await page.waitForSelector('#control-tip:has-text("检查覆盖范围未知")')
  await page.press('[data-code]', 'Enter')
  assert.match(await page.evaluate(() => copied), /^export function unique/)
  await page.waitForSelector('#notice', { state: 'hidden' })
  await page.press('.process > summary', 'Enter')
  await page.press('.edits summary', 'Enter')
  await page.locator('.user').scrollIntoViewIfNeeded()
  await shot('first-turn')
  await page.setViewportSize({ width: 600, height: 467 })
  await end('single-folded-compact', 'tbody tr:last-child')
  assert.equal(await page.innerText('#chat-title'), '列表去重与顺序验证')
  await page.press('.edits summary', 'Enter')
  await end('single-compact')
  await page.press('.net summary', 'Enter')
  await end('single-net-compact', '.edits summary')
  assert.ok(await page.isHidden('.edits .file'))
  await page.press('.net-actions .info-tip', 'Enter')
  await page.waitForSelector('#control-tip:has-text("可能包含同期其他改动")')
  await shot('net-scope-compact')
  await page.keyboard.press('Escape')
  await page.press('.md-table', 'Tab')
  await page.waitForSelector('.net-actions .info-tip:focus-visible')
  await page.keyboard.press('Escape')
  await page.locator('tbody tr').last().scrollIntoViewIfNeeded()
  await page.waitForSelector('#control-tip', { state: 'hidden' })
  await shot('table-bottom-compact')
  await page.fill('#input', '再补充边界用例和文档。')
  await page.press('#input', 'Enter')
  await page.waitForSelector('[data-turn="1"] .edits')
  const second = page.locator('[data-turn="1"]')
  assert.equal(await second.locator('.net-file').count(), 3)
  assert.equal(await second.locator('[data-editor]').count(), 2)
  assert.ok(await second.locator('.unchecked').isVisible())
  await end('multiple-folded-compact', 'tbody tr:last-child')
  await second.locator('.net summary').press('Enter')
  await end('multiple-net-compact', '.edits summary')
  await second.locator('.edits summary').press('Space')
  assert.ok(await page.isVisible('[data-turn="0"] .net[open] .file'))
  assert.ok(await second.locator('.net .file').first().isHidden())
  assert.equal(await second.locator('.edit-note .counts').textContent(), '+11−2')
  assert.equal(await second.locator('.edits .file').count(), 2)
  await end('multiple-compact')
  await page.setViewportSize({ width: 1280, height: 860 })
  assert.equal(await page.innerText('#chat-title'), '列表去重与顺序验证')
  await end('multiple')
  await second.locator('.net summary').press('Enter')
  await end('multiple-net', '.edits summary')
  await second.locator('pre').press('Tab')
  await page.waitForSelector('[data-turn="1"] .md-table:focus-visible')
  await page.setViewportSize({ width: 600, height: 467 })
  await page.keyboard.press('ArrowRight')
  await page.waitForFunction(() => document.activeElement.scrollLeft > 0)
  await shot('table-scroll-compact')
  await page.press('#jump-end', 'Enter')
  await page.waitForSelector('#jump-end', { state: 'hidden' })
  await end('keyboard-end-compact', '.edits summary')
  await page.fill('#input', '继续。')
  await page.press('#input', 'Enter')
  await page.waitForSelector('[aria-busy=true] pre')
  const scroll = async (selector) => {
    await page.press(selector, 'ArrowRight')
    await page.waitForFunction(() => document.activeElement.scrollLeft > 0)
  }
  await scroll('[aria-busy=true] pre')
  await page.evaluate(() => delta('end\n'))
  await page.waitForSelector('pre:focus-visible:has-text("end")')
  assert.ok(await page.evaluate(() => document.activeElement.scrollLeft > 0))
  await page.evaluate(() => delta('```\n\n| 文件 | 结果 |\n|---|---|\n| ' + 'file_name_'.repeat(16) + ' | a |\n'))
  await page.waitForSelector('[aria-busy=true] .md-table')
  assert.ok(await page.isVisible('pre:focus-visible'))
  await scroll('[aria-busy=true] .md-table')
  await page.evaluate(() => delta('| b | 末行 |\n'))
  await page.waitForSelector('.md-table:focus-visible:has-text("末行")')
  await page.evaluate(() => finish())
  await page.waitForSelector('[data-turn="2"] [aria-busy=false] .md-table:focus-visible')
  assert.ok(await page.evaluate(() => document.activeElement.scrollLeft > 0))
  assert.ok(await page.locator('[data-turn="2"] pre').evaluate((pre) => pre.scrollLeft > 0))
  await end('stream-end-compact', 'tbody tr:last-child')
  assert.deepEqual(errors, [])
}

;(async () => {
  const browser = await chromium.launch()
  try {
    await exercise(await browser.newPage({ offline: true, viewport: { width: 1280, height: 860 } }))
  } finally {
    await browser.close()
  }
})().catch((error) => {
  console.error(error)
  process.exitCode = 1
})

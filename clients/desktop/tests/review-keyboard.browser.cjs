// Standalone keyboard regression for the production UI. No Git repository or account required.
const assert = require('node:assert/strict')
const { join } = require('node:path')
const { pathToFileURL } = require('node:url')
const { chromium } = require('playwright')

async function exercise(page, width) {
  const errors = []
  page.setDefaultTimeout(4000)
  page.on('pageerror', (error) => errors.push(error.message))
  await page.addInitScript(() => {
    if (innerWidth <= 720) localStorage.setItem('tone', 'night')
    const workspace = '/workspace/duration-kit'
    const files = [
      { path: 'src/format.ts', index: ' ', worktree: 'M' },
      { path: 'tests/format.test.ts', index: 'M', worktree: 'M' },
      { path: 'docs/examples.md', index: '?', worktree: '?' },
    ]
    window.reads = []
    window.__TAURI__ = {
      event: { listen() {} },
      core: {
        Channel: class {},
        invoke: async (method, { request } = {}) => {
          if (method === 'startup') return { user: 'Developer', workspace, version: 'fixture' }
          if (method === 'account_usage') return { status: 'unsupported' }
          if (method === 'git_state') return { branch: 'main', dirty: files.length }
          if (method === 'exchange' && request.op === 'list')
            return { name: 'duration-kit', path: workspace, models: [], sessions: [], permission: 'default' }
          if (method !== 'review') throw Error(method)
          if (request.op === 'list') return { state: 'ok', branch: 'main', files }
          window.reads.push(request)
          if (window.holdNext) {
            window.holdNext = false
            await new Promise((resolve) => { window.release = resolve })
          }
          const content = request.file === 'src/format.ts' ? 'return formatDuration(seconds)'
            : request.file === 'docs/examples.md' ? '示例输出 1 分钟'
              : request.op === 'staged' ? 'expect(minutes).toBe(1)' : 'expect(seconds).toBe(60)'
          if (request.op === 'staged') return {
            state: 'ok', added: 2, removed: 2,
            patch: '@@ -1,42 +1,42 @@\n-old\n+' + content + '\n' + ' context'.repeat(24) + '\n' + ' context\n'.repeat(40) +
              '@@ -67 +67 @@\n-before\n+another change\n',
          }
          return { state: 'ok', patch: '@@ -1 +1 @@\n-old\n+' + content + '\n', added: 1, removed: 1 }
        },
      },
    }
  })
  const press = (key) => page.keyboard.press(key)
  const reads = () => page.evaluate(() => window.reads)
  const filter = page.locator('#review-filter')
  const files = page.locator('#review-files')
  const current = files.locator('button[aria-current=true][tabindex="0"]:focus-visible')
  const diff = page.locator('#review-scroll')
  const shot = async (name) => {
    if (process.env.REVIEW_SHOTS)
      await page.screenshot({ path: join(process.env.REVIEW_SHOTS, 'filter-' + width + '-' + name + '.png'), animations: 'disabled' })
  }
  const pair = 'tests/format.test.ts'
  const checkPair = async (op) => {
    const staged = op === 'staged'
    await diff.getByText(staged ? 'expect(minutes).toBe(1)' : 'expect(seconds).toBe(60)').waitFor()
    assert.equal(await page.innerText('.review-file-head strong'), pair)
    assert.equal(await page.innerText('.review-file-head small'), staged ? 'HEAD → 暂存区' : '暂存区 → 工作区')
    assert.equal(await current.count(), 1)
    assert.equal(await files.locator('[aria-current=true]').count(), 1)
    assert.ok(await current.evaluate((button) => {
      const row = button.getBoundingClientRect()
      const rail = button.parentElement.getBoundingClientRect()
      return row.top >= rail.top - 1 && row.bottom <= rail.bottom + 1
    }))
    assert.deepEqual((await reads()).at(-1), { op, file: pair })
  }
  await page.clock.install({ time: new Date('2026-01-01T00:00:00Z') })
  await page.goto(pathToFileURL(join(__dirname, '../ui/index.html')).href)
  await page.waitForSelector('#input:focus')
  await page.fill('#input', '保留草稿')
  await press('Control+Shift+g')
  await diff.getByText('return formatDuration(seconds)').waitFor()
  await press('/')
  await page.keyboard.type('format.test')
  assert.equal(await files.locator('button').count(), 2)
  assert.equal(await diff.count(), 0, 'filtering out a file must also hide its preview')
  await press('ArrowDown')
  await checkPair('unstaged')
  assert.equal((await reads()).length, 2)
  assert.equal(await files.getByRole('button', { name: /未暂存.*format\.test\.ts/ }).count(), 1)
  assert.equal(await files.getByRole('button', { name: /已暂存.*format\.test\.ts/ }).count(), 1)
  await shot('down')
  await press('Tab')
  assert.ok(await diff.evaluate((el) => el === document.activeElement))
  await press('ArrowLeft')
  await press('ArrowDown')
  await checkPair('staged')
  await shot('staged')
  await press('/')
  await press('ArrowDown')
  await checkPair('unstaged')
  await press('ArrowDown')
  await checkPair('staged')

  // Temporarily filtering out a completed preview preserves its exact comparison.
  await page.getByRole('button', { name: '下一处差异' }).click()
  const offsets = () => diff.evaluate((el) => [el.scrollLeft, el.scrollTop])
  if (width === 1280) await diff.evaluate((el) => { el.scrollLeft = 48 })
  const position = await offsets()
  assert.ok(position[1] > 0)
  if (width === 1280) assert.equal(position[0], 48)
  const before = await reads()
  await press('/')
  await page.keyboard.type('missing')
  await files.getByText('没有匹配的路径').waitFor()
  assert.equal(await page.locator('.review-file-head, #review-scroll').count(), 0)
  await press('ArrowDown')
  await press('Enter')
  assert.ok(await filter.evaluate((el) => el === document.activeElement))
  await press('Tab')
  await shot('empty')
  await press('ArrowLeft')
  assert.ok(await filter.evaluate((el) => el === document.activeElement))
  await press('Tab')
  await press('Enter')
  assert.equal(await filter.inputValue(), '')
  await press('Tab')
  await checkPair('staged')
  assert.deepEqual(await reads(), before)
  assert.equal(await page.innerText('#review-hunks span'), '2 / 2')
  assert.deepEqual(await offsets(), position)
  console.log('Restored second hunk', width, position)
  await shot('restored')
  await page.getByRole('button', { name: '上一处差异' }).click()
  assert.equal(await page.innerText('#review-hunks span'), '1 / 2')

  // Release an obsolete request both before and after a new selection.
  for (const replace of [false, true]) {
    await press('/')
    await page.keyboard.type('examples')
    await page.evaluate(() => { window.release = null; window.holdNext = true })
    await press('Enter')
    await page.waitForFunction(() => !!window.release)
    await press('/')
    await page.keyboard.type('missing')
    if (replace) {
      await filter.fill('format.test')
      await press('Enter')
      await checkPair('unstaged')
    }
    await page.evaluate(() => window.release())
    if (replace) await checkPair('unstaged')
    else {
      await filter.fill('')
      assert.equal(await diff.count(), 0)
      await press('Tab')
      await diff.getByText('return formatDuration(seconds)').waitFor()
    }
  }
  assert.deepEqual((await reads()).slice(before.length), [
    { op: 'unstaged', file: 'docs/examples.md' }, { op: 'unstaged', file: 'src/format.ts' },
    { op: 'unstaged', file: 'docs/examples.md' }, { op: 'unstaged', file: pair },
  ])

  // Advance the debounce explicitly. A skipped row should never reach the host.
  await page.clock.pauseAt(new Date('2026-01-01T01:00:00Z'))
  const count = (await reads()).length
  await press('ArrowDown')
  await press('/')
  await page.keyboard.type('missing')
  await page.clock.fastForward(500)
  assert.equal((await reads()).length, count)
  await filter.fill('format.test')
  await press('ArrowDown')
  await press('ArrowDown')
  await page.clock.fastForward(500)
  await checkPair('staged')
  assert.equal((await reads()).length, count + 1)
  await press('/')
  await page.keyboard.type('examples')
  await press('Tab')
  await page.clock.fastForward(500)
  await diff.getByText('示例输出 1 分钟').waitFor()
  assert.equal((await reads()).length, count + 2)
  await press('/')
  await page.keyboard.type('missing')
  await press('Tab')
  await press('ArrowLeft')
  await press('Escape')
  assert.equal(await page.locator('dialog[open]').count(), 0)
  assert.ok(await page.isVisible('#input:focus'))
  assert.equal(await page.inputValue('#input'), '保留草稿')
  assert.deepEqual(errors, [])
  console.log('Review keyboard', width, JSON.stringify(await reads()))
}

async function reviewKeyboard(browser) {
  for (const [width, height] of [[1280, 800], [720, 560], [600, 467]]) {
    const page = await browser.newPage({ offline: true, reducedMotion: 'reduce', viewport: { width, height } })
    try {
      await exercise(page, width)
    } finally {
      await page.close()
    }
  }
}

module.exports = reviewKeyboard
if (require.main === module) chromium.launch().then(async (browser) => {
  try {
    await reviewKeyboard(browser)
  } finally {
    await browser.close()
  }
}).catch((error) => {
  console.error(error)
  process.exitCode = 1
})

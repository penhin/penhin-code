// Run with Playwright, Chromium and PENHIN_PYTHON pointing at the project environment.
// Only the Tauri transport and unrelated OS/account operations are stubbed.
const assert = require('node:assert/strict')
const { spawn, execFileSync } = require('node:child_process')
const fs = require('node:fs')
const { tmpdir } = require('node:os')
const { join, basename, resolve } = require('node:path')
const { pathToFileURL } = require('node:url')
const { chromium } = require('playwright')
const reviewKeyboard = require('./review-keyboard.browser.cjs')

const python = process.env.PENHIN_PYTHON || 'python3'
const desktop = resolve(__dirname, '..')
const tmp = fs.mkdtempSync(join(tmpdir(), 'penhin-review-'))
const workspace = join(tmp, 'duration-kit')
const clean = join(tmp, 'new-project')
const env = { HOME: tmp, USERPROFILE: tmp, PATH: process.env.PATH, LANG: 'C.UTF-8' }
const flags = ['-I', '-B', '-X', 'utf8']
const errors = []
const requests = []
let fail = false

function host(cwd, filename, request) {
  return new Promise((resolve, reject) => {
    const child = spawn(python, [...flags, join(desktop, filename)], { cwd, env, timeout: 12000 })
    let output = ''
    child.stdout.on('data', (data) => output += data)
    child.stderr.pipe(process.stderr)
    child.once('error', reject)
    child.once('exit', (code) => {
      if (code !== 0) reject(Error(`${filename} exited ${code}`))
    })
    child.once('close', () => {
      try {
        const value = JSON.parse(output.trim().split('\n').at(-1))
        assert.equal(value.type, 'result', JSON.stringify(value))
        resolve(value)
      } catch (error) {
        errors.push(error)
        reject(error)
      }
    })
    child.stdin.end(JSON.stringify(request) + '\n')
  })
}

async function bridge(method, path, request) {
  if (method === 'startup') return { workspace, user: 'Lin', version: 'preview' }
  if (method === 'account_usage') return { status: 'unconfigured' }
  if (method === 'select_workspace') return clean
  assert.ok([workspace, clean].includes(path))
  if (method === 'git_state') {
    return { branch: 'main', branches: ['main'], dirty: path === clean ? 0 : 7 }
  }
  if (method === 'review') {
    requests.push({ path, ...request })
    if (fail) throw Error('private error details')
    return host(path, 'review.py', request)
  }
  assert.equal(method, 'exchange')
  assert.ok(['list', 'read'].includes(request.op))
  return { ...await host(path, 'host.py', request), path, name: basename(path) }
}

async function test(page, fixture) {
  page.setDefaultTimeout(7000)
  page.on('pageerror', (error) => errors.push(error))
  await page.exposeFunction('bridge', bridge)
  await page.addInitScript(() => {
    window.__TAURI__ = {
      core: {
        Channel: class {},
        invoke: async (name, { path, request } = {}) => {
          const result = await window.bridge(name, path, request)
          if (window.holdFile && request?.file === window.holdFile) {
            window.holdFile = null
            await new Promise((resolve) => { window.releasePreview = resolve })
          }
          return result
        },
      },
      event: { listen: () => {} },
    }
  })
  await page.goto(pathToFileURL(join(desktop, 'ui/index.html')).href)
  const click = (selector) => page.locator(selector).click()
  const file = (path) => page.locator(`#review-files button[title="${path}"]`)
  const waitDiff = (text) => page.locator('.diff-lines').filter({ hasText: text }).waitFor()
  const message = (text) => page.locator('#review .review-message').filter({ hasText: text }).waitFor()
  const press = (key) => page.keyboard.press(key)
  const capture = async (name) => {
    const overflow = await page.evaluate(() => {
      const parent = document.querySelector('dialog').getBoundingClientRect()
      const selectors = ['#dialog-title', '#dismiss', '.review-toolbar', '.review-rail', '#review-detail', '#review-scroll']
      return selectors.filter((s) => {
        const box = document.querySelector(s)?.getBoundingClientRect()
        return box && (!box.width || !box.height || box.left < parent.left || box.top < parent.top ||
          box.bottom > parent.bottom || box.right > parent.right || box.right > innerWidth || box.bottom > innerHeight)
      })
    })
    assert.deepEqual(overflow, [])
    if (process.env.REVIEW_SHOTS) {
      await page.screenshot({ path: join(process.env.REVIEW_SHOTS, name + '.png'), scale: 'css' })
    }
  }
  const first = '[data-turn="0"] [data-review="0"]'
  const second = '[data-turn="1"] [data-review="0"]'
  await click('[data-thread="0-1"]')
  await click('[data-turn="0"] .net summary')
  await page.waitForSelector(first)
  const questions = await page.locator('.turn .user').allTextContents()
  assert.equal(questions.length, 2)
  assert.equal(questions[0], questions[1])
  assert.notEqual(fixture.reports[0], fixture.reports[1])
  await page.fill('#input', '保留这条草稿')
  await click(first)
  await waitDiff('Number.isFinite')
  assert.equal(requests.at(-1).report, fixture.reports[0])
  assert.equal(await page.locator('.diff-row.insert').count(), 3)
  assert.equal(await page.locator('.diff-row.remove').count(), 2)
  await capture('task')
  await click('#review-hunks button:last-child')
  assert.equal(await page.textContent('#review-hunks span'), '2 / 2')
  await click('#review-hunks button:first-child')
  await press('Escape')
  assert.equal(await page.inputValue('#input'), '保留这条草稿')
  assert.ok(await page.locator(first).evaluate((b) => document.activeElement === b))
  await click('[data-turn="0"] [data-review="1"]')
  await waitDiff('export const duration')
  assert.equal(await page.locator('.diff-row.insert').count(), 0)
  await press('Escape')

  await page.reload()
  await click('[data-thread="0-1"]')
  await click('[data-turn="1"] .net summary')
  await page.waitForSelector(second)
  await page.fill('#input', '切换工作区后保留')
  await click(second)
  await waitDiff('formatDuration(-1)')
  assert.equal(requests.at(-1).report, fixture.reports[1])
  assert.doesNotMatch(await page.innerText('#review-detail'), /NaN/)
  await press('ArrowDown')
  await message('找不到与记录匹配')
  assert.doesNotMatch(await page.innerText('#review-detail'), /手动补充/)
  await click('[data-source=git]')
  await waitDiff('手动补充')
  const pair = file('tests/format.test.ts')
  assert.equal(await pair.count(), 2)
  await pair.first().click()
  await waitDiff('formatDuration(NaN)')
  await capture('workspace')
  await pair.last().click()
  await waitDiff('formatDuration(-1)')
  assert.doesNotMatch(await page.innerText('#review-detail'), /NaN/)
  await click('[data-source=task]')
  await waitDiff('formatDuration(-1)')
  await click('#dismiss')
  await click('#tone')
  await press('Control+Shift+g')
  await waitDiff('Number.isFinite')
  await capture('dark')
  await page.setViewportSize({ width: 720, height: 560 })
  await capture('narrow')
  await press('/')
  await page.keyboard.type('missing')
  await page.getByText('没有匹配的路径').waitFor()
  await page.fill('#review-filter', '示例')
  await press('Enter')
  await waitDiff('输出 1 分钟')
  await page.fill('#review-filter', '')
  await file('tests/icon.png').click()
  await message('二进制')
  await file('tests/data.txt').click()
  await message('过大')
  await page.setViewportSize({ width: 390, height: 720 })
  await file('src/format.ts').click()
  await waitDiff('Number.isFinite')
  await capture('compact')
  await page.setViewportSize({ width: 1280, height: 800 })

  // A delayed response from a different file and workspace must not overwrite the active view.
  await page.evaluate(() => { window.holdFile = 'src/legacy.ts' })
  await file('src/legacy.ts').click()
  await page.waitForFunction(() => !!window.releasePreview)
  await message('正在读取差异')
  await file('src/format.ts').click()
  await waitDiff('Number.isFinite')
  fail = true
  await click('#review-refresh')
  await message('读取失败')
  assert.doesNotMatch(await page.innerText('#review-detail'), /private error/)
  fail = false
  await click('[data-retry]')
  await waitDiff('Number.isFinite')
  await press('Escape')
  await click('#add-project')
  await page.locator('#projectName').filter({ hasText: 'new-project' }).waitFor()
  await click('.branch')
  await click('#branch-review')
  await message('工作区没有 Git 变更')
  assert.equal(requests.at(-1).path, clean)
  fs.writeFileSync(join(clean, 'demo.html'), '<img src=x onerror=alert(1)>\n')
  await click('#review-refresh')
  await waitDiff('<img src=x')
  await page.evaluate(() => window.releasePreview())
  assert.match(await page.innerText('#review-detail'), /<img src=x/)
  assert.equal(await page.locator('#review img').count(), 0)
  assert.ok(!JSON.stringify(await page.evaluate(() => localStorage)).includes('onerror'))
  await press('Escape')
  await click('[data-folder="1"]')
  await click('[data-turn="0"] .net summary')
  await page.waitForSelector(first)
  assert.equal(await page.inputValue('#input'), '切换工作区后保留')
  await click(first)
  await waitDiff('Number.isFinite')
  assert.equal(requests.at(-1).path, workspace)
  await press('Escape')

  // A legacy report can supply a file list without the hashes needed for a patch.
  const report = join(workspace, '.penhin', 'reports', fixture.session, fixture.reports[0] + '.json')
  const legacy = JSON.parse(fs.readFileSync(report))
  delete legacy.final_digests
  fs.writeFileSync(report, JSON.stringify(legacy))
  await page.reload()
  await click('[data-thread="0-1"]')
  await click('[data-turn="0"] .net summary')
  await click(first)
  await message('记录中缺少')
  assert.equal(await page.locator('#review-files button').count(), 2)
  await click('[data-source=git]')
  await waitDiff('Number.isFinite')
  await press('Escape')
  await page.evaluate(() => localStorage.setItem('language', 'en'))
  // Neither an empty turn nor a missing report should borrow the dirty workspace's diff.
  async function checkTurnReview(expected) {
    await page.reload()
    await click('[data-thread="0-1"]')
    const before = requests.length
    await click('[data-turn="0"] .turn-review')
    await message(expected)
    assert.equal(requests.length, before)
    await click('[data-source=git]')
    await waitDiff('Number.isFinite')
    assert.equal(requests[before].op, 'list')
    assert.equal(await page.locator('#review-files h3').first().innerText(), 'Unstaged')
  }
  fs.writeFileSync(report, JSON.stringify({ ...legacy, changes: [] }))
  await checkTurnReview('No net changes this turn')
  fs.renameSync(report, report + '.missing')
  await checkTurnReview('No reliable record')
  assert.deepEqual(errors, [])
  console.log('Review checks passed with real Git changes, reloaded reports and isolated workspaces')
}

;(async () => {
  fs.mkdirSync(workspace)
  fs.mkdirSync(clean)
  fs.mkdirSync(join(tmp, '.penhin'))
  fs.writeFileSync(join(tmp, '.penhin/config.json'), '{"credential_backend":"file"}')
  execFileSync('git', ['init', '-q', '-b', 'main'], { cwd: clean, env })
  const fixture = JSON.parse(execFileSync(python, [...flags, join(__dirname, 'review_fixture.py'), workspace], { env }))
  const browser = await chromium.launch()
  const page = await browser.newPage({ offline: true, viewport: { width: 1280, height: 800 } })
  try {
    await reviewKeyboard(browser)
    await test(page, fixture)
  } catch (error) {
    console.error(errors, await page.locator('body').innerText())
    throw error
  } finally {
    await browser.close()
    fs.rmSync(tmp, { recursive: true })
  }
})().catch((error) => {
  console.error(error)
  process.exitCode = 1
})

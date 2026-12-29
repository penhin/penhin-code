// Run with Playwright + Chromium. All credentials, models and workspaces are in memory.
const { chromium } = require('playwright')
const { pathToFileURL } = require('node:url')
const assert = require('node:assert/strict')
const path = require('node:path')

async function test(page) {
  const errors = []
  page.on('pageerror', (e) => errors.push(e.message))
  page.setDefaultTimeout(3500)
  await page.addInitScript(() => {
    const gpt = { model: 'gpt-6.3-astra', levels: ['low', 'medium', 'high'], thinking: 'medium' }
    const deep = { model: 'deepseek-flash', levels: ['off', 'high', 'ultra'], thinking: 'high' }
    const providers = [
      { id: 'openai', name: 'OpenAI', method: 'api_key', configured: true, models: [gpt] },
      { id: 'openai-codex', name: 'Codex', method: 'oauth', configured: true, models: [gpt] },
      { id: 'deepseek', name: 'DeepSeek', method: 'api_key', configured: true, models: [deep] },
      { id: 'gemini', name: 'Gemini', configured: false, models: [{ model: 'gemini-4-neon' }] },
    ]
    const config = {
      permission: 'default',
      provider: 'openai-codex',
      model: gpt.model,
      thinking: gpt.thinking,
    }
    window.__TAURI__ = {
      event: { listen() {} },
      core: {
        Channel: class {},
        invoke: async (method, { path, provider, request: r, page } = {}) => {
          if (method === 'open_project_page') {
            window.managed = page
            return
          }
          if (method === 'startup') return { workspace: '/alpha', user: 'Tester', version: '0.1.0' }
          if (method === 'git_state') return { branch: 'main', dirty: 0, branches: ['main'] }
          if (method === 'select_workspace') return '/beta'
          if (method === 'usage_history') {
            if (window.noActivity) return { rows: [] }
            const rows = [1200, 1900, 1000, 1850, 1500, 600, 1250, 1800, 2200].map((n, i) => {
              const date = new Date()
              date.setDate(date.getDate() - i)
              return {
                day: [date.getFullYear(), date.getMonth() + 1, date.getDate()]
                  .map((v) => String(v).padStart(2, '0'))
                  .join('-'),
                // Older responses can omit provider. Across projects the same
                // model can be used via both an API key and a subscription.
                provider: path ? undefined : i % 2 ? 'deepseek' : i === 0 ? 'openai' : 'openai-codex',
                model: i % 2 ? deep.model : gpt.model,
                input_tokens: n * 20,
                output_tokens: n * 5,
                cache_read_input_tokens: n * 8,
                requests: path ? 5 : 10,
              }
            })
            if (path) return { rows }
            return { rows, provider_names: { openai: 'OpenAI', 'openai-codex': 'OpenAI Codex' } }
          }
          if (method === 'account_usage') {
            if (path === '/beta' && provider === 'openai-codex') {
              await new Promise((resolve) => (window.late = resolve))
            }
            if (provider === 'openai') return { provider, kind: 'api', status: 'unsupported' }
            if (provider === 'openai-codex')
              return {
                provider,
                kind: 'subscription',
                status: 'ok',
                plan: 'Pro',
                windows: [
                  { minutes: 300, used: 37, resets_at: Date.now() / 1000 + 3600 },
                  { minutes: 10080, used: 10, resets_at: Date.now() / 1000 + 345600 },
                ],
                credits: '0',
              }
            return { provider, kind: 'api', status: 'ok', balances: [{ currency: 'CNY', amount: '12.34' }] }
          }
          if (method === 'preferences') {
            if (r.op === 'configure') {
              const p = providers.find((p) => p.id === r.provider)
              const m = p.models.find((m) => m.model === r.model)
              if (!m) p.models.unshift({ model: r.model, levels: [], thinking: '' })
              Object.assign(config, {
                provider: p.id,
                model: r.model,
                thinking: r.thinking || m?.thinking || '',
              })
            }
            return structuredClone({ ...config, providers })
          }
          if (method === 'exchange' && r.op === 'list') {
            const models = providers.flatMap(({ id, method, configured, models }) =>
              models.map((m) => ({ ...m, provider: id, method, configured })),
            )
            return { ...config, path, name: path.slice(1), sessions: [], models }
          }
          if (method === 'exchange' && r.op === 'run') {
            window.sent = r
            return { session: 'a', title: 'Test', turns: [], status: 'idle' }
          }
          throw Error('Unexpected ' + method)
        },
      },
    }
  })
  await page.goto(pathToFileURL(path.resolve(__dirname, '../ui/index.html')).href)
  const pick = (label) => page.locator('#menu button').getByText(label, { exact: true }).click()
  await page.waitForSelector('#thinking')
  assert.equal(await page.innerText('#model .ellipsis'), 'GPT-6.3 Astra')
  // Account aliases still open local settings even though they are absent
  // from the chat action picker. Neither sends text nor changes credentials.
  for (const alias of ['/login', '/logout']) {
    await page.fill('#input', alias)
    assert.ok(await page.isHidden('#menu'))
    await page.press('#input', 'Enter')
    await page.waitForSelector('#default-method')
    assert.ok(await page.evaluate(() => !window.sent))
    await page.keyboard.press('Escape')
    await page.waitForSelector('#input')
  }
  await page.waitForSelector('#usage.measured')
  assert.equal(await page.getAttribute('.quota-used', 'stroke-dasharray'), '10 100')
  await page.click('#usage')
  assert.match(await page.innerText('#menu'), /你的 Pro 套餐.*每周限额.*剩余 90%.*额度.*0/s)
  await page.click('#manage-usage')
  await page.waitForSelector('.usage-models')
  assert.equal(await page.innerText('#prefs-title'), '用量')
  assert.equal(await page.locator('.usage-day').count(), 7)
  assert.equal(await page.locator('.usage-models tbody tr').count(), 2)
  assert.equal(await page.locator('.usage-totals strong').last().innerText(), '35')
  assert.deepEqual(
    await page.locator('.account-window progress').evaluateAll((list) => list.map((item) => item.value)),
    [63, 90],
  )
  await page.locator('.usage-day').last().hover()
  assert.match(await page.locator('.day-tip:visible').innerText(), /24,000.*6,000.*5/)
  await page.click('[data-days="30"]')
  assert.equal(await page.locator('.usage-day').count(), 30)
  assert.equal(await page.locator('.usage-totals strong').last().innerText(), '45')
  await page.selectOption('#usage-scope', 'all')
  await page.waitForSelector('.usage-totals strong:text("90")')
  const rows = page.locator('.usage-models tbody tr')
  assert.equal(await rows.count(), 3)
  for (const [name, requests] of [
    ['GPT-6.3 Astra · OpenAI', '10'],
    ['GPT-6.3 Astra · OpenAI Codex', '40'],
    ['Deepseek-flash', '40'],
  ]) {
    const row = rows.filter({ has: page.getByRole('rowheader', { name, exact: true }) })
    assert.equal(await row.count(), 1, name)
    assert.equal(await row.locator('td').nth(2).innerText(), requests, name)
  }
  await page.click('#usage-link')
  assert.equal(await page.evaluate(() => window.managed), 'usage-openai-codex')
  await page.keyboard.press('Escape')
  await page.click('#model')
  assert.deepEqual(await page.locator('#menu button').allInnerTexts(), [
    'GPT-6.3 Astra',
    'Deepseek-flash',
    '推理强度 · 中',
    '管理模型与账号',
  ])
  await pick('Deepseek-flash')
  await page.click('#usage')
  await page.waitForSelector('.usage-row:has-text("¥12.34")')
  assert.deepEqual(await page.locator('#menu span').allTextContents(), ['剩余金额', '¥12.34'])
  assert.equal(await page.locator('#menu button,.usage-source').count(), 0)
  assert.equal(await page.getAttribute('.quota-used', 'stroke-dasharray'), '0 100')
  await page.click('#usage')
  assert.ok(await page.isHidden('#menu'))
  await page.keyboard.press('Control+,')
  await page.click('[data-page=usage]')
  await page.waitForSelector('.account-amount:has-text("¥12.34")')
  assert.equal(await page.locator('.account-window').count(), 0)
  const viewport = page.viewportSize()
  await page.setViewportSize({ width: 720, height: 560 })
  await page.waitForSelector('.usage-day:nth-child(30)')
  assert.ok(await page.locator('#prefs').evaluate((el) => el.scrollWidth <= el.clientWidth))
  await page.locator('[data-days="30"]').focus()
  await page.keyboard.press('Tab')
  await page.waitForSelector('.usage-day:focus-visible .day-tip:visible')
  await page.setViewportSize(viewport)
  await page.evaluate(() => (window.noActivity = true))
  await page.click('#refresh-usage')
  await page.waitForSelector('.usage-empty')
  await page.keyboard.press('Escape')
  await page.click('#model')
  await pick('推理强度 · 高')
  await pick('超高')
  await page.click('#add-project')
  await page.waitForSelector('#projectName:text("beta")')
  assert.equal(await page.innerText('#thinking'), '中')
  await page.click('#model')
  await pick('GPT-6.3 Astra')
  await pick('API')
  assert.equal(await page.evaluate(() => project.provider), 'openai')
  await page.click('#usage')
  await page.evaluate(() => window.late())
  await page.waitForSelector('.usage-row:has-text("无法直接查询余额")')
  assert.equal(await page.locator('.usage-source, #usage.measured').count(), 0)
  await page.keyboard.press('Escape')
  await page.click('.folder:has-text("alpha")')
  assert.equal(await page.innerText('#thinking'), '超高')
  await page.click('#usage')
  await page.waitForSelector('.usage-row:has-text("¥12.34")')
  await page.keyboard.press('Escape')
  await page.fill('#input', 'test')
  await page.click('#send')
  assert.deepEqual(await page.evaluate(() => [sent.provider, sent.model, sent.thinking]), [
    'deepseek',
    'deepseek-flash',
    'ultra',
  ])

  await page.keyboard.press('Control+,')
  await page.click('[data-page=models]')
  await page.waitForSelector('#default-method')
  assert.equal(await page.locator('#default-model optgroup').count(), 0)
  assert.equal(await page.locator('#default-model option[value="gpt-6.3-astra"]').count(), 1)
  await page.selectOption('#default-model', 'deepseek-flash')
  assert.equal(await page.locator('#default-method').count(), 0)
  await page.selectOption('#default-model', 'gpt-6.3-astra')
  await page.click('dialog button:text("订阅")')
  assert.equal(await page.inputValue('#default-method'), 'openai-codex')
  await page.selectOption('#default-method', 'openai')
  await page.selectOption('#default-thinking', 'low')
  assert.equal(await page.inputValue('#default-thinking'), 'low')
  await page.selectOption('#default-model', '')
  await page.fill('#custom-model input', 'local<&>')
  await page.click('#custom-model button')
  assert.equal(await page.inputValue('#default-model'), 'local<&>')
  assert.equal(await page.locator('#default-thinking').count(), 0)
  await page.keyboard.press('Escape')
  assert.equal(await page.innerText('#thinking'), '超高')
  assert.deepEqual(errors, [])
}

;(async () => {
  const browser = await chromium.launch()
  try {
    await test(await browser.newPage({ offline: true }))
    console.log('Desktop model checks passed')
  } finally {
    await browser.close()
  }
})().catch((e) => {
  console.error(e)
  process.exitCode = 1
})

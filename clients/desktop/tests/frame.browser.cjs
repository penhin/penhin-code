// Run with Playwright + Chromium. This verifies WebView behavior and calls to
// Tauri's bridge. Real OS hit testing and window placement require native tests.
const { chromium } = require('playwright')
const { pathToFileURL } = require('node:url')
const assert = require('node:assert/strict')
const path = require('node:path')
const { app } = require('../tauri.conf.json')

async function test(page) {
  const config = app.windows[0]
  assert.equal(config.decorations, false)
  assert.equal(config.shadow, false)
  assert.equal(config.visible, false)
  assert.equal(config.resizable, true)
  const permissions = app.security.capabilities.find((item) => item.identifier === 'main-window').permissions
  for (const operation of ['start-dragging', 'start-resize-dragging', 'toggle-maximize', 'is-maximized', 'close'])
    assert.ok(permissions.includes('core:window:allow-' + operation))
  assert.ok(!permissions.includes('core:window:allow-destroy'))

  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  const shot = (name) => process.env.FRAME_SHOTS &&
    page.screenshot({ path: path.join(process.env.FRAME_SHOTS, name + '.png') })
  await page.addInitScript(() => {
    const listeners = {}
    window.calls = []
    const native = {
      startDragging: async () => calls.push('move'),
      startResizeDragging: async (direction) => calls.push(direction),
      toggleMaximize: async () => {
        calls.push('toggle')
        window.maximized = !window.maximized
      },
      isMaximized: async () => !!window.maximized,
      close: async () => {
        calls.push('close')
        if (window.busy) listeners['penhin-close']()
      },
    }
    window.__TAURI__ = {
      window: { getCurrentWindow: () => native },
      event: { listen: (name, action) => { listeners[name] = action } },
      core: {
        Channel: class {},
        invoke: async (name, options) => {
          calls.push(name)
          if (name === 'startup') {
            if (!sessionStorage.getItem('attempted')) {
              sessionStorage.setItem('attempted', '1')
              await new Promise((_, reject) => { window.failStartup = () => reject('<offline>') })
            }
            return { user: 'Tester', version: '1.0.0' }
          }
          if (name === 'desktop_update' && options.action === 'install') {
            await new Promise((_, reject) => { window.cancelInstall = () => reject('cancelled') })
          }
          if (name !== 'minimize_window') throw Error('Unexpected ' + name)
        },
      },
    }
  })
  await page.goto(pathToFileURL(path.join(__dirname, '../ui/index.html')).href)
  const calls = () => page.evaluate(() => window.calls)
  const press = (key) => page.keyboard.press(key)
  await page.waitForSelector('#startup-screen [role=status]')
  assert.ok(await page.evaluate(() => document.querySelector('#app').inert))
  await press('Control+k')
  assert.ok(await page.isHidden('#dialog'))
  assert.equal(await page.evaluate(() =>
    getComputedStyle(document.querySelector('.startup-track'), '::after').animationName), 'none')
  await shot('startup')
  await page.evaluate(() => failStartup())
  await page.waitForSelector('#startup-screen [role=alert]')
  assert.match(await page.innerText('#startup-screen'), /<offline>/)
  assert.equal(await page.locator('#startup-screen offline').count(), 0)
  await shot('failure')
  await Promise.all([page.waitForEvent('load'), press('Enter')])
  await page.waitForSelector('#open')
  assert.ok(!await page.evaluate(() => document.querySelector('#app').inert))
  assert.ok(await page.isHidden('#startup-screen'))
  await shot('ready')

  await page.mouse.dblclick(320, 17)
  await page.waitForSelector('#window-maximize[aria-label="还原"]')
  assert.deepEqual(await calls(), ['startup', 'move', 'toggle'])
  assert.ok(await page.isHidden('#resize-handles'))
  await page.locator('#window-maximize').focus()
  await press('Enter')
  await page.waitForSelector('#window-maximize[aria-label="最大化"]')
  await press('Shift+Tab')
  await press('Space')
  assert.deepEqual((await calls()).slice(-2), ['toggle', 'minimize_window'])
  await page.evaluate(() => {
    window.maximized = true
    window.dispatchEvent(new Event('resize'))
  })
  await page.waitForSelector('#window-maximize[aria-label="还原"]')
  await page.click('#window-maximize svg:visible')
  await page.waitForSelector('#resize-handles')
  assert.equal((await calls()).filter((action) => action === 'move').length, 1)

  const { width, height } = page.viewportSize()
  for (const [x, y] of [[1, 1], [width / 2, 1], [width - 1, 1], [width - 1, height / 2],
    [width - 1, height - 1], [width / 2, height - 1], [1, height - 1], [1, height / 2]])
    await page.mouse.click(x, y)
  assert.deepEqual((await calls()).slice(-8),
    ['NorthWest', 'North', 'NorthEast', 'East', 'SouthEast', 'South', 'SouthWest', 'West'])

  await page.click('#show-nav')
  await page.hover('#tone')
  await page.waitForSelector('#control-tip')
  assert.equal(await page.innerText('#control-tip'), '切换深色')
  assert.equal(await page.getAttribute('#tone', 'title'), '')
  await page.click('#tone')
  // Allow hit testing of the replacement icon under the stationary pointer.
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  assert.equal(await page.getAttribute('#tone', 'title'), '切换浅色')
  assert.ok(await page.isHidden('#control-tip'))
  await page.mouse.move(320, 17)
  await page.hover('#tone')
  await page.waitForSelector('#control-tip:text-is("切换浅色")')
  assert.equal(await page.getAttribute('#tone', 'title'), '')
  assert.equal(await page.getAttribute('#tone', 'aria-label'), '切换浅色')
  await page.mouse.move(320, 17)
  assert.ok(await page.isHidden('#control-tip'))
  assert.equal(await page.getAttribute('#tone', 'title'), '切换浅色')
  await page.keyboard.press('Escape')
  await page.evaluate(() => {
    localStorage.setItem('language', 'en')
    applyChatLanguage()
    window.busy = true
  })
  await page.getByRole('button', { name: 'Close window' }).click()
  await page.waitForSelector('#dialog[open] #window-controls')
  await shot('busy')
  await page.click('#window-minimize')
  assert.equal((await calls()).at(-1), 'minimize_window')
  await page.click('#keep-going')
  await page.waitForSelector('body > #frame #window-bar')
  assert.ok(!(await calls()).includes('close_idle'))
  await page.evaluate(() => queries.add(23))
  await page.click('#window-close')
  await page.click('#stop-exit')
  assert.match(await page.innerText('#dialog'), /Side questions/)
  await press('Escape')
  await page.waitForSelector('body > #frame #window-bar')
  assert.equal(await page.evaluate(() => {
    queries.delete(23)
    return closing
  }), false)
  assert.ok(!(await calls()).includes('close_idle'))
  await page.evaluate(() => {
    window.busy = false
    signedUpdates = true
    availableRelease = '2.0.0'
    installUpdate()
  })
  await page.waitForSelector('#window-close:disabled')
  await press('Escape')
  await page.evaluate(() => document.querySelector('#window-close').click())
  assert.ok(await page.isVisible('#dialog[open]'))
  assert.equal((await calls()).at(-1), 'desktop_update')
  await page.evaluate(() => cancelInstall())
  await page.waitForSelector('#window-close:enabled')
  await page.click('#window-close')
  assert.equal((await calls()).at(-1), 'close')

  for (const [width, height] of [[720, 560], [1280, 800], [1920, 1080]]) {
    await page.setViewportSize({ width, height })
    assert.ok(await page.evaluate(() => {
      const bar = document.querySelector('#window-bar').getBoundingClientRect()
      const app = document.querySelector('#app').getBoundingClientRect()
      return bar.top === 0 && bar.bottom === app.top && app.bottom <= innerHeight && app.right <= innerWidth
    }))
  }
  assert.deepEqual(errors, [])
  console.log('Desktop window checks passed')
}

;(async () => {
  const browser = await chromium.launch()
  try {
    const page = await browser.newPage({ offline: true, reducedMotion: 'reduce', viewport: { width: 720, height: 560 } })
    page.setDefaultTimeout(5000)
    await test(page)
  } finally {
    await browser.close()
  }
})().catch((error) => {
  console.error(error)
  process.exitCode = 1
})

const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { test } = require('node:test')
const vm = require('node:vm')
const cases = require('./chat-protocol.json')

function desktop(invoke) {
  const noop = () => {}
  const ui = vm.createContext({
    invoke, Channel: class {}, sequence: 0, projects: [], project: { path: '/project', model: 'offline' },
    tr: (_, en) => en, icon: noop, controls: noop, closeMenu: noop, renderNav: noop,
    renderPermission: noop, status: noop,
    $: (id) => id === '#task-list' ? null : { classList: { toggle: noop }, replaceChildren: noop, remove: noop },
  })
  vm.runInContext(readFileSync(join(__dirname, '../ui/tasks.js'), 'utf8'), ui)
  return ui
}

test('a session cannot change under the selected thread, even with an older bridge', async () => {
  for (const name of ['redirected result', 'replaced session', 'malformed result']) {
    const { frames } = cases.invalidStreams.find((item) => item.name === name)
    const seen = []
    const ui = desktop(async (_, { events }) => {
      for (const frame of frames.slice(0, -1)) events.onmessage(frame)
      return frames.at(-1)
    })
    await assert.rejects(ui.exchange('/project', cases.complete.request, (frame) => seen.push(frame)), name)
    assert.deepEqual(seen, [frames[0]])
  }
})

test('losing the approval channel before session delivery only sends a read, never a second reply', async () => {
  const calls = []
  const ui = desktop(async (_, { request }) => {
    calls.push([request.op, request.session])
    throw new Error('channel closed')
  })
  const thread = { id: 'solo', turns: [{ question: 'write' }], status: 'waiting', request: { id: 'approval' } }
  const noop = () => {}
  Object.assign(ui, {
    active: thread, input: { value: 'keep draft' }, flow: {}, trackUsage: () => noop, turnHTML: noop,
    timeline: { lastElementChild: {}, querySelector: noop, querySelectorAll: () => [] },
    document: { hasFocus: () => true }, cancelAnimationFrame: noop, settingsPage: false,
    refreshGit: noop, renderThread: noop, updateThread: noop,
  })
  await ui.run({ op: 'reply', request: 'approval', decision: 'approve' })
  assert.deepEqual(calls, [['reply', 'solo'], ['read', 'solo']])
  assert.equal(thread.needsRefresh, true)
  assert.equal(thread.request, null)
  assert.equal(thread.retry, null)
  assert.equal(thread.status, 'waiting')
  assert.equal(ui.input.value, 'keep draft')
})

test('stopping before the pipe is ready retries only cancel, then awaits the final result', async () => {
  const { request, control, frames } = cases.cancelled
  const calls = []
  let retry, ready, complete
  const ui = desktop((method, { id, events }) => {
    calls.push([method, id])
    if (method === control.op) return calls.length > 2
    return new Promise((resolve) => {
      ready = () => events.onmessage(frames[0])
      complete = () => resolve(frames.at(-1))
    })
  })
  ui.setTimeout = (callback) => { retry = callback }
  const result = ui.exchange('/project', request, () => {})
  await vm.runInContext('cancel()', ui)
  ready()
  assert.equal(await vm.runInContext('currentJob().running', ui), true)
  complete()
  assert.equal(await result, frames.at(-1))
  await retry()
  assert.deepEqual(calls, [['exchange', 1], ['cancel', 1], ['cancel', 1]])
})

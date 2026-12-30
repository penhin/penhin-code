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
    renderPermission: noop, status: noop, replaceTurn: noop, renderChatTitle: noop, workspaceRequest: (_, request) => request,
    $: (id) => id === '#task-list' ? null : { contains: () => false, classList: { toggle: noop }, replaceChildren: noop, remove: noop },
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

for (const delivered of [true, false]) test(`a lost approval reply is read once (update saved: ${delivered})`, async () => {
  const { control, frames } = cases.steering
  const { op, ...update } = control
  const calls = []
  const ui = desktop(async (_, { request }) => {
    calls.push(request)
    if (request.op === 'read' && delivered) return frames.at(-1)
    throw new Error('channel closed')
  })
  const thread = {
    id: 'solo', turns: [{ question: 'Inspect' }], status: 'waiting', request: { id: 'approval' },
    pendingFor: 'approval', updates: [update], draft: 'keep draft',
  }
  const noop = () => {}
  Object.assign(ui, {
    active: thread, input: { value: 'keep draft' }, flow: {}, trackUsage: () => noop, turnHTML: noop,
    timeline: { lastElementChild: {}, querySelector: noop, querySelectorAll: () => [] },
    document: { hasFocus: () => true }, cancelAnimationFrame: noop, settingsPage: false,
    refreshGit: noop, renderThread: noop, sizeInput: noop,
    updateThread: (t, data) => Object.assign(t, data, { needsRefresh: false }),
  })
  await ui.run({ op: 'reply', request: 'approval', decision: 'approve' })
  assert.deepEqual(calls.map((r) => [r.op, r.session]), [['reply', 'solo'], ['read', 'solo']])
  assert.deepEqual(calls[0].steering, [update])
  assert.equal(calls[1].steering, undefined)
  assert.equal(thread.needsRefresh, !delivered)
  assert.equal(thread.request, null)
  assert.equal(thread.retry, null)
  assert.equal(thread.status, delivered ? 'complete' : 'waiting')
  assert.equal(thread.updates.length, 0)
  assert.equal(ui.input.value, delivered ? 'keep draft' : update.text + '\n\nkeep draft')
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

test('a conflicting terminal turn cannot eat a queued draft or trigger a replay', async () => {
  const first = { question: 'Start' }
  const calls = []
  const ui = desktop(async (_, { request }) => {
    calls.push(request)
    if (request.op === 'run') throw new Error('checkpoint changed')
    return { session: 'solo', status: 'complete', turns: [first, { question: 'From terminal' }] }
  })
  const noop = () => {}
  const thread = {
    id: 'solo', turns: [first], status: 'complete', draft: 'keep',
    followUps: [{ text: 'later' }],
  }
  const background = { path: '/other', model: 'offline', capabilities: new Set(['queue']), threads: [thread] }
  Object.assign(ui, {
    active: {}, input: { value: 'foreground' }, trackUsage: () => noop, cancelAnimationFrame: noop,
    document: { hasFocus: () => true }, refreshGit: noop, updateThread: Object.assign,
  })
  await ui.run({ op: 'run', text: 'next', expected_revision: 7 }, true, background, thread)
  assert.deepEqual(calls.map(({ op }) => op), ['run', 'read'])
  assert.equal(calls[0].expected_revision, 7)
  assert.equal(thread.turns.length, 2)
  assert.equal(thread.draft, 'next\n\nlater\n\nkeep')
  assert.equal(ui.input.value, 'foreground')
  assert.equal(thread.retry, null)
})

test('a fork must identify its source and side reads stay tied to the original session', async () => {
  const ui = desktop(async () => ({
    session: 'foreign', revision: 3, status: 'complete', turns: [], forked_from: 'other',
  }))
  const request = { ...require('./session-actions.json').valid.find((item) => item.op === 'fork') }
  await assert.rejects(ui.exchange('/project', request))
  await assert.rejects(ui.actionRequest(ui.project, { op: 'status', session: 'solo' }))
})

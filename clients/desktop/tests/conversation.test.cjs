// Run with node --test clients/desktop/tests/conversation.test.cjs. No npm install needed.
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { test } = require('node:test')
const vm = require('node:vm')

// Exercise the distributed scripts, including the renderer and language bundles.
const ui = vm.createContext({
  document: { querySelectorAll: () => [], querySelector: () => ({ addEventListener() {} }) },
  localStorage: { getItem: () => 'en' },
})
for (const script of ['art', 'i18n', 'vendor/marked.min', 'vendor/highlight.min', 'turn-evidence', 'conversation']) {
  vm.runInContext(readFileSync(join(__dirname, '../ui', script + '.js'), 'utf8'), ui)
}

test('turn evidence needs no WebView and only accepts an explicit final change list', () => {
  const context = vm.createContext({})
  vm.runInContext(readFileSync(join(__dirname, '../ui/turn-evidence.js'), 'utf8'), context)
  const { turnEvidence } = context
  const changes = [{ path: 'note.txt', operation: 'created' }]
  for (const status of ['complete', 'failed', 'cancelled', 'limit']) {
    assert.deepEqual(turnEvidence({ status, changes }).changes, changes)
    assert.deepEqual(turnEvidence({ status, changes: [] }).changes, [])
    for (const value of [undefined, null, {}]) assert.equal(turnEvidence({ status, changes: value }).changes, null)
  }
  for (const status of ['pending', 'waiting', 'running', 'interrupted', 'unknown', 'future']) {
    assert.equal(turnEvidence({ status, changes }).changes, null)
  }
  assert.equal(turnEvidence().changes, null)
})

test('Markdown renders code, quotes and tables without trusting raw HTML or fetching resources', () => {
  const html = ui.renderMarkdown(
    [
      '> **Check** the result',
      '| file | status |\n| --- | --- |\n| index | OK |',
      '```rust\nfn hello() { println!("<tag>"); }\n```',
      '<script src="https://example.invalid/remote.js"></script>',
      '![remote](https://example.invalid/remote.png)',
      '[external](https://example.invalid/) [invalid](javascript:void(0))',
    ].join('\n\n'),
  )
  assert.match(html, /<blockquote>/)
  assert.match(html, /<strong>Check<\/strong>/)
  assert.match(html, /<table>/)
  assert.match(html, /class="hljs-keyword">fn</)
  assert.match(html, /&lt;tag&gt;/)
  assert.match(html, /data-link="https:\/\/example.invalid\/"/)
  assert.doesNotMatch(html, /<(img|script|a)\b|javascript:/i)
})

test('only adjacent tools of the same type share an expandable group', () => {
  const read = { type: 'step', tool: 'read', status: 'done', text: 'main.rs' }
  const turn = ui.turnHTML({
    question: '<img src=x>',
    images: ['data:image/svg+xml;base64,AA==', 'data:image/png;base64,AA==', 'https://example.invalid'],
    blocks: [
      read,
      { ...read, text: 'lib.rs' },
      { type: 'text', text: 'Now editing.' },
      { ...read, status: 'error' },
      { type: 'step', tool: 'edit', status: 'waiting', text: '<iframe>' },
    ],
    files: [
      ['main.rs', 5, 2],
      ['dir/<img>.rs', null, null],
    ],
  })
  assert.equal(turn.match(/<details class="steps"/g).length, 3)
  assert.match(turn, /lib\.rs.*Now editing\..*Failed.*Waiting/s)
  assert.equal(turn.match(/<img\b/g).length, 1)
  assert.doesNotMatch(turn, /<iframe|https:\/\/example\.invalid|image\/svg|NaN/)
  assert.match(turn, /<button class="file flex" title="Open current file in editor · dir\/&lt;img&gt;\.rs"/)
  assert.equal(turn.match(/class="counts"/g).length, 1)
})

test('task outcome, edit activity and net changes have independent meanings', () => {
  const files = [['note.txt', 2, 2]]
  const restored = ui.turnHTML({ files, task: { status: 'complete', changes: [] } }, 1)
  assert.match(restored, /Conversation turn 2.*data-state="complete"/s)
  assert.doesNotMatch(restored, /Completed|turn-number|turn-result/)
  assert.match(restored, /No net changes/)
  assert.match(restored, /No recorded command.*verification unknown/)
  assert.match(restored, /Cumulative edits.*\+2.*−2/s)
  assert.doesNotMatch(restored, /<details class="changes edits" open/)
  const legacy = ui.turnHTML({ files, steps: ['edit note.txt'] })
  assert.match(legacy, /Status unknown/)
  assert.match(legacy, /Net changes unknown/)
  assert.doesNotMatch(legacy, /No net changes|Completed/)
  const incomplete = ui.turnHTML({ task: { status: 'interrupted', changes: [] } })
  assert.match(incomplete, /Outcome unknown/)
  assert.doesNotMatch(incomplete, /No net changes/)
})

test('a user correction stays between steps, separate from Markdown and copied answers', () => {
  const read = { type: 'step', tool: 'read', status: 'done', text: 'main.rs' }
  const turn = { question: 'inspect', blocks: [
    read, { type: 'steering', text: '**keep** <img src=x>\nsecond line' },
    { ...read, text: 'lib.rs' }, { type: 'text', text: '**done**' },
  ] }
  const html = ui.turnHTML(turn)
  assert.match(html, /main\.rs.*\*\*keep\*\* &lt;img src=x&gt;\nsecond line.*lib\.rs.*<strong>done<\/strong>/s)
  assert.doesNotMatch(html, /<img|<strong>keep/)
  assert.equal(html.match(/class="turn"/g).length, 1)
  assert.equal(html.match(/<details class="steps"/g).length, 2)
  assert.equal(ui.conversationParts(turn).filter((p) => p.text).map((p) => p.text).join(''), '**done**')
})

test('command comparisons can be known even when the final file list is missing', () => {
  const blocks = [{ type: 'step', tool: 'bash', status: 'done', command: { exit_code: 0, comparison: 'same' } }]
  for (const status of ['complete', 'failed', 'cancelled', 'limit']) {
    const html = ui.turnHTML({ blocks, task: { status, changes: null } })
    assert.match(html, /Exit 0.*files match.*File comparison scope.*Net changes unknown/s, status)
    const empty = ui.turnHTML({ blocks, task: { status, changes: [] } })
    assert.match(empty, status === 'complete' ? /No net changes this turn/ : /No net changes when stopped/)
  }
})

test('open and unknown turns keep exit codes without claiming a final comparison', () => {
  const blocks = [{ type: 'step', tool: 'bash', status: 'done', command: { exit_code: 0, comparison: 'same' } }]
  const changes = [{ path: 'stale.txt', operation: 'modified' }]
  for (const status of ['running', 'waiting', 'pending']) {
    const html = ui.turnHTML({ blocks, task: { status, changes } })
    assert.match(html, /Exit 0.*Turn still open/s, status)
    assert.doesNotMatch(html, /File comparison scope|turn-files|files match|stale.txt/)
  }
  for (const task of [undefined, { status: 'interrupted', changes }, { status: 'unknown', changes }]) {
    const html = ui.turnHTML({ blocks, task })
    assert.match(html, /Exit 0.*File version unknown.*Net changes unknown/s)
    assert.doesNotMatch(html, /File comparison scope|files match|stale.txt/)
  }
})

test('each command shows its own exit and version scope without equating success with verification', () => {
  const blocks = ['changed', 'before_edit', 'same', 'unknown'].map((comparison, i) => ({
    type: 'step', tool: 'bash', status: i === 2 ? 'error' : 'done', text: 'python',
    command: { number: i + 1, exit_code: [0, 0, 7, null][i], comparison },
  }))
  const task = { status: 'complete', changes: [
    { path: 'a/b.txt', operation: 'modified', preexisting_change: true },
    { path: 'old.txt', operation: 'deleted' },
    { path: 'out/<iframe>.txt', operation: 'created' },
  ] }
  const html = ui.turnHTML({ blocks, task })
  assert.match(html, /class="steps"[^>]* open>/)
  assert.match(html, /#1.*Exit 0.*differ.*#2.*before the last edit.*#3.*Exit 7.*match.*#4.*Exit unknown.*unknown/s)
  assert.match(html, /Previously changed.*Modified.*Deleted.*Created/s)
  assert.doesNotMatch(html, /<iframe|<button[^>]*title="old.txt"|[Vv]erified|[Tt]ests passed|\+0/)
  assert.match(html, /1 failed step/)
  assert.match(html, /Only files edited by file tools.*coverage is unknown/)
  const running = ui.turnHTML({ blocks, task: { ...task, status: 'running' } })
  assert.doesNotMatch(running, /Net changes|files match|files differ/)
})

test('a completed turn collapses its entire process, keeping every final text block intact', () => {
  const command = { type: 'step', tool: 'bash', text: 'git', status: 'done', command: { exit_code: 0 } }
  const final = 'original answer '.repeat(120) + 'END'
  const blocks = [
    { type: 'text', text: 'Reading first.' }, command, command,
    { type: 'steering', text: 'Also check tags' },
    { type: 'text', text: 'Following up.' }, command,
    { type: 'text', text: final }, { type: 'text', text: 'Another result.' },
  ]
  const turn = { blocks, task: { status: 'complete', elapsed_ms: 12000, changes: [] } }
  const html = ui.turnHTML(turn)
  assert.match(html, /<details class="process">.*Worked for 12s.*1 update.*Reading first.*Ran 2 commands.*Also check tags.*Following up.*Ran 1 command/s)
  assert.doesNotMatch(html, /<details class="steps"[^>]* open/)
  const visible = html.slice(html.lastIndexOf('</details>'))
  assert.ok(visible.includes(final) && visible.includes('Another result.'))
  assert.equal(ui.splitReply(turn).reply.map((part) => part.text).join('\n'), final + '\nAnother result.')
  for (const status of ['running', 'waiting', 'pending', 'interrupted', 'cancelled', 'failed', 'limit', 'unknown']) {
    assert.doesNotMatch(ui.turnHTML({ ...turn, task: { status } }), /class="process"/, status)
  }
  assert.doesNotMatch(ui.turnHTML({ ...turn, blocks: blocks.slice(0, -2) }), /class="process"/)
  assert.doesNotMatch(ui.turnHTML({ ...turn, blocks: blocks.slice(-2) }), /class="process"/)
  assert.match(ui.turnHTML({ ...turn, task: { status: 'coordinated' } }), /Activity · 3 steps/)
  for (const elapsed_ms of [null, -1, '12000', Infinity])
    assert.match(ui.turnHTML({ ...turn, task: { status: 'complete', elapsed_ms } }), /Activity · 3 steps/)
})

test('confirmed failures and denials remain in the collapsed summary even after a final answer', () => {
  const blocks = [
    { type: 'step', tool: 'bash', status: 'done', command: { exit_code: 7, comparison: 'changed' } },
    { type: 'step', tool: 'read', status: 'timed_out' },
    { type: 'step', tool: 'edit', status: 'denied' },
    { type: 'text', text: 'The independent check passed.' },
  ]
  const html = ui.turnHTML({ blocks, task: { status: 'complete', changes: [] } })
  const summary = html.slice(0, html.indexOf('</summary>'))
  assert.match(summary, /2 failed steps.*Action denied.*after command/)
  assert.match(html, /Exit 7.*Timed out.*Denied.*The independent check passed/s)
})

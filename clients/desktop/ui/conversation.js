// No raw model HTML, navigation or remote media in a Tauri webview. Links copy their targets.
const chatMarkdown = new marked.Marked({
  renderer: {
    html: ({ text }) => escapeText(text),
    // Marked also marks some text inside pre/script/style as already escaped.
    text: (token) => (token.escaped ? escapeText(token.text) : false),
    image: ({ text }) => escapeText(text || tr('[图片]', '[Image]')),
    link({ href, tokens }) {
      const label = this.parser.parseInline(tokens)
      if (!/^https?:\/\//i.test(href)) return label
      const hint = tr('复制链接', 'Copy link') + ' · ' + href
      return `<button class="md-link" data-link="${escapeText(href)}" title="${escapeText(hint)}">${label}</button>`
    },
    table(token) {
      // Scroll the wrapper so the table keeps its native column and row semantics.
      const table = marked.Renderer.prototype.table.call(this, token)
      return `<div class="md-table" tabindex="0" role="region" aria-label="${tr('表格', 'Table')}">${table}</div>`
    },
    tablecell(token) {
      const cell = marked.Renderer.prototype.tablecell.call(this, token)
      return token.header ? cell.replace(/^<th/, '<th scope="col"') : cell
    },
    code({ text, lang }) {
      const language = (lang || '').trim().split(/\s+/, 1)[0]
      let body = escapeText(text)
      if (text.length <= 32768 && language && hljs.getLanguage(language)) {
        body = hljs.highlight(text, { language, ignoreIllegals: true }).value
      }
      const label = tr('复制代码', 'Copy code')
      const wrap = tr('代码自动换行', 'Wrap code')
      return `<div class="code-block">
        <div class="code-tools flex"><span class="ellipsis">${escapeText(language || tr('代码', 'Code'))}</span>
          <button class="icon" data-wrap aria-pressed="false" aria-label="${wrap}" title="${wrap}">${icon('wrap', 'small')}</button>
          <button class="icon" data-code aria-label="${label}" title="${label}">${icon('copy', 'small')}</button></div>
        <pre tabindex="0" role="region" aria-label="${escapeText(language || tr('代码', 'Code'))}"><code class="hljs">${body}</code></pre></div>`
    },
  },
})

function renderMarkdown(text) {
  try {
    return chatMarkdown.parse(text)
  } catch {
    return `<div class="raw-answer">${escapeText(text)}</div>`
  }
}

function conversationParts(turn) {
  const parts = []
  const blocks = turn.blocks?.length
    ? turn.blocks
    : [
        ...(turn.steps || []).map((text) => ({ type: 'step', tool: '', text, status: 'unknown' })),
        ...(turn.text || []).map((text) => ({ type: 'text', text })),
      ]
  for (const block of blocks) {
    if (block.type === 'text') {
      if (block.text) parts.push({ text: block.text })
    } else if (block.type === 'steering') {
      parts.push({ steering: block.text })
    } else if (block.type === 'step') {
      const last = parts.at(-1)
      if (last?.steps && last.tool === block.tool) last.steps.push(block)
      else parts.push({ tool: block.tool, steps: [block] })
    }
  }
  return parts
}

// Only a terminal answer following tool activity has a reliable boundary.
// Never guess from Markdown, repeated phrases or the length of a reply.
function splitReply(turn) {
  const parts = conversationParts(turn)
  if (['complete', 'coordinated'].includes(turn.task?.status)) {
    const end = parts.findLastIndex((part) => !part.text)
    const process = parts.slice(0, end + 1)
    const reply = parts.slice(end + 1)
    if (reply.some((part) => part.text.trim()) && process.some((part) => part.steps))
      return { process, reply }
  }
  return { process: [], reply: parts }
}

function processLabel(elapsed, count) {
  if (!Number.isSafeInteger(elapsed) || elapsed < 0)
    return tr(`执行过程 · ${count} 步`, `Activity · ${count} ${count === 1 ? 'step' : 'steps'}`)
  if (elapsed < 1000) return tr('用时不到 1 秒', 'Worked for under 1s')
  const seconds = Math.round(elapsed / 1000)
  const minutes = Math.floor(seconds / 60)
  const units = []
  if (minutes) units.push(tr(`${minutes} 分`, `${minutes}m`))
  if (seconds % 60) units.push(tr(`${seconds % 60} 秒`, `${seconds % 60}s`))
  return tr('用时 ', 'Worked for ') + units.join(' ')
}

function processSummary(parts, elapsed) {
  const steps = parts.flatMap((part) => part.steps || [])
  const updates = parts.filter((part) => part.steering != null).length
  const failures = steps.filter(stepFailed).length
  const flags = []
  if (failures) flags.push(tr(`${failures} 步失败`, failures === 1 ? '1 failed step' : `${failures} failed steps`))
  if (steps.some((s) => s.status === 'denied')) flags.push(tr('有操作被拒绝', 'Action denied'))
  if (steps.some((s) => ['cancelled', 'skipped', 'interrupted'].includes(s.status))) flags.push(tr('有未执行完的步骤', 'Incomplete steps'))
  if (steps.some((s) => s.status === 'unknown' || (s.command && !Number.isInteger(s.command.exit_code))))
    flags.push(tr('有结果未知', 'Unknown outcome'))
  if (steps.some((s) => s.command?.comparison === 'changed'))
    flags.push(tr('命令后文件有变化', 'File changes after command'))
  else if (steps.some((s) => s.command?.comparison === 'before_edit'))
    flags.push(tr('命令早于最后一次编辑', 'Command before last edit'))
  return `<summary><span>${processLabel(elapsed, steps.length)}</span>${icon('down', 'arrow small')}
    ${updates ? `<span>${tr(`${updates} 条补充`, updates === 1 ? '1 update' : `${updates} updates`)}</span>` : ''}
    ${flags.length ? `<span class="process-alert">${flags.join(' · ')}</span>` : ''}</summary>`
}

function stepFailed(step) {
  return ['error', 'timed_out'].includes(step.status) ||
    (Number.isInteger(step.command?.exit_code) && step.command.exit_code !== 0)
}

function commandResult(command, evidence) {
  const code = Number.isInteger(command.exit_code)
    ? tr(`退出码 ${command.exit_code}`, `Exit ${command.exit_code}`)
    : tr('退出码未知', 'Exit unknown')
  const comparisons = {
    same: tr('文件版本与本轮结束时一致', 'Edited files match the end of this turn'),
    changed: tr('文件版本与本轮结束时不同', 'Edited files differ from the end of this turn'),
    before_edit: tr('早于最后一次工具编辑，版本未知', 'Ran before the last edit. Version unknown'),
    unknown: tr('文件版本关系未知', 'File version unknown'),
  }
  const comparison = evidence.ended && Object.hasOwn(comparisons, command.comparison)
    ? command.comparison : 'unknown'
  const text = evidence.open
    ? tr('本轮尚未结束', 'Turn still open')
    : comparisons[comparison]
  const scope = evidence.ended ? infoTip(tr('文件比对范围', 'File comparison scope'), tr(
    '仅比对文件工具编辑的文件在命令结束和本轮结束时的内容，检查覆盖范围未知。',
    'Only files edited by file tools are compared at command exit and turn end. Check coverage is unknown.',
  )) : ''
  return `<span class="command-evidence"><span class="exit-code">${code}</span>
    <span class="comparison ${comparison}">${text}</span>${scope}</span>`
}

function toolGroup({ tool, steps }, evidence, nested = false) {
  const operations = {
    read: ['note', tr('读取', 'Read')],
    write: ['edit', tr('写入', 'Write')],
    edit: ['edit', tr('编辑', 'Edit')],
    bash: ['terminal', tr('运行命令', 'Run command')],
    ask_user: ['message', tr('提问', 'Ask')],
    '': ['terminal', tr('执行过程', 'Steps')],
  }
  const [glyph, label] = Object.hasOwn(operations, tool) ? operations[tool] : ['box', tool]
  const states = {
    error: tr('失败', 'Failed'),
    denied: tr('已拒绝', 'Denied'),
    skipped: tr('已跳过', 'Skipped'),
    interrupted: tr('已中断', 'Interrupted'),
    cancelled: tr('已取消', 'Cancelled'),
    timed_out: tr('已超时', 'Timed out'),
    waiting: tr('待确认', 'Waiting'),
    running: tr('执行中', 'Running'),
    unknown: tr('未知', 'Unknown'),
  }
  function badge(status) {
    if (status === 'done') return ''
    if (!Object.hasOwn(states, status)) status = 'unknown'
    return `<span class="tool-state ${status}">${states[status]}</span>`
  }
  const state = Object.keys(states).find((key) => steps.some((step) => step.status === key))
    || (steps.every((step) => step.status === 'done') ? 'done' : 'unknown')
  const single = steps.length === 1
  const rows = steps.map((step) => {
    const command = step.command
    const number = Number.isInteger(command?.number) ? `<span class="command-number">#${command.number}</span>` : ''
    return `<li>${number}${badge(step.status)}<span class="step-target">${escapeText(step.text || label)}</span>${command ? commandResult(command, evidence) : ''}</li>`
  }).join('')
  const failures = steps.filter(stepFailed).length
  const failed = tr(`${failures} 步失败`, failures === 1 ? '1 failed step' : `${failures} failed steps`)
  const ran = tool === 'bash' && state === 'done' && !failures
  const heading = ran ? tr(`已运行 ${steps.length} 条命令`, single ? 'Ran 1 command' : `Ran ${steps.length} commands`) : label
  const summary = ran ? '' : single ? steps[0].text : tr(`${steps.length} 次`, `× ${steps.length}`)
  const open = failures || state !== 'done' || (!nested && !ran && steps.length > 1 && steps.length <= 4)
  return `<details class="steps" data-step-state="${state}"${open ? ' open' : ''}><summary>${icon(glyph)}<span class="tool-label ellipsis">${escapeText(heading)}</span>
    ${summary ? `<span class="tool-target ellipsis${single ? ' single' : ''}">${escapeText(summary)}</span>` : ''}
    ${failures ? `<span class="tool-state error">${failed}</span>` : badge(state)}${icon('down', 'arrow small')}
    </summary><ol>${rows}</ol></details>`
}

function counts(up, down) {
  return `<span class="counts"><span class="add">+${up}</span><span class="del">−${down}</span></span>`
}

function fileRow(path, stats, reviewIndex) {
  const cut = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'))
  const name = path.slice(cut + 1)
  const folder = cut < 0 ? '' : path.slice(0, cut)
  const review = reviewIndex !== undefined
  const action = review ? tr('审阅变更', 'Review changes') : tr('在编辑器中打开当前文件', 'Open current file in editor')
  const title = escapeText(action + ' · ' + path)
  const target = review ? `data-review="${reviewIndex}"` : `data-file="${escapeText(path)}"`
  return `<button class="file flex" title="${title}" aria-description="${action}" ${target}>${name.endsWith('.py') ? pythonIcon : icon('note')}<span class="name ellipsis">${escapeText(name)}</span><span class="path ellipsis">${escapeText(folder)}</span><span class="spacer"></span>${stats}</button>`
}

function editHistory(files, group) {
  if (!files?.length) return ''
  const known = ([, a, d]) => Number.isInteger(a) && Number.isInteger(d)
  const sum = (k) => files.reduce((n, f) => n + f[k], 0)
  const peak = files.reduce((n, f) => (known(f) ? Math.max(n, f[1] + f[2]) : n), 1)
  const rows = files
    .map((f) => {
      const [path, up, down] = f
      let stats = ''
      if (known(f)) {
        const cells = Math.round((6 * (up + down)) / peak)
        const pos = cells ? Math.round((cells * up) / (up + down)) : 0
        const bar = Array.from(
          { length: 6 },
          (_, i) => '<b class="' + (i < pos ? 'inc' : i < cells ? 'dec' : '') + '"></b>',
        ).join('')
        stats = counts(up, down) + '<span aria-hidden="true" class="bar">' + bar + '</span>'
      }
      return fileRow(path, stats)
    })
    .join('')
  const total = files.length > 1 && files.every(known) ? counts(sum(1), sum(2)) : ''
  return `<details class="changes edits" name="${group}"><summary>${icon('down', 'arrow small')}${tr('工具编辑累计', 'Cumulative edits')}</summary>
    <div class="rows"><div class="edit-note flex">${tr('按操作累计，包含后来撤销的编辑。', 'Includes edits later undone.')}<span class="spacer"></span>${total}</div>${rows}</div></details>`
}

function presentTask(task, blocks) {
  const labels = {
    running: tr('运行中', 'Running'),
    waiting: blocks?.some((b) => b.type === 'step' && b.tool === 'ask_user' && b.status === 'waiting')
      ? tr('等待回答', 'Awaiting answer') : tr('等待确认', 'Waiting for input'),
    pending: tr('已暂停', 'Paused'),
    limit: tr('已达执行上限', 'Limit reached'),
    interrupted: tr('执行结果未知', 'Outcome unknown'),
    failed: tr('执行失败', 'Failed'),
    cancelled: tr('已取消', 'Cancelled'),
    coordinated: '',
    complete: '',
    unknown: tr('状态未知', 'Status unknown'),
  }
  const state = Object.hasOwn(labels, task?.status) ? task.status : 'unknown'
  // A finished reply needs no success badge. Keep other states at the end
  // of the activity so they remain in view as the response grows.
  const label = labels[state]
  const glyph = { running: 'running', waiting: 'attention', pending: 'paused', failed: 'warning', interrupted: 'warning' }[state]
  const result = `<span class="turn-result">${glyph ? icon(glyph, 'small') : ''}${label}</span>`
  return { state, status: label ? `<span class="turn-status">${result}</span>` : '' }
}

function fileOutcome({ files, blocks, task }, { open, complete, changes }, index) {
  if (open || task?.scope === 'coordinator') return ''
  const known = changes !== null
  // Native disclosure groups are scoped to one turn. A cumulative edit isn't a net change.
  const group = `changes-${escapeText(index)}`
  const edits = editHistory(files, group)
  const review = `<button class="turn-review" data-review="">${icon('diff', 'small')}${tr('审阅变更', 'Review changes')}</button>`
  const unchecked = known && (edits || changes.length) && !blocks?.some((b) => b.command)
    ? `<span class="unchecked">${tr('未记录命令，检查结果未知', 'No recorded command this turn, verification unknown.')}</span>`
    : ''
  if (!known || !changes.length) {
    const label = !known
      ? tr('文件净变化未知', 'Net changes unknown')
      : complete
        ? tr('本轮没有净变化', 'No net changes this turn')
        : tr('停止时没有净变化', 'No net changes when stopped')
    return `<div class="turn-files"><div class="net-empty flex">${icon('files')}${label}${unchecked}<span class="spacer"></span>${review}</div>${edits}</div>`
  }
  const operations = {
    created: tr('新增', 'Created'),
    modified: tr('修改', 'Modified'),
    deleted: tr('删除', 'Deleted'),
  }
  const rows = changes.map(({ path, operation, preexisting_change }, i) => {
    const prior = preexisting_change ? `<span class="prior">${tr('开始前已有改动', 'Previously changed')}</span>` : ''
    const label = Object.hasOwn(operations, operation) ? operations[operation] : tr('未知', 'Unknown')
    const open = tr('在编辑器中打开当前文件', 'Open current file in editor')
    const editor = operation === 'deleted' ? '' :
      `<button class="icon" data-editor="${i}" title="${open}" aria-label="${open} · ${escapeText(path)}">${icon('edit')}</button>`
    return `<div class="net-file flex">${fileRow(path, prior + `<span class="operation">${label}</span>`, i)}${editor}</div>`
  }).join('')
  const title = complete ? tr('本轮净变化', 'Net changes') : tr('停止时净变化', 'Net changes when stopped')
  const count = changes.length
  const size = tr(`${count} 个文件`, count === 1 ? '1 file' : `${count} files`)
  const scope = infoTip(tr('净变化范围', 'Net change scope'), tr(
    '相对本轮开始时可比对的内容，可能包含同期其他改动。',
    'Compared with the start of this turn. May include concurrent changes.',
  ))
  return `<div class="turn-files">
    <div class="net-actions flex">${scope}${review}</div>
    <details class="changes net" name="${group}"${complete ? '' : ' open'}>
      <summary>${icon('down', 'arrow small')}<strong>${title}</strong><span class="filecount">${size}</span></summary>
      <div class="rows">${rows}</div>
    </details>
    ${unchecked}${edits}</div>`
}

function steeringHTML(text) {
  return `<div class="steering-message"><span>${tr('补充', 'Update')}</span>${escapeText(text)}</div>`
}

function promptBubble(question, images, index) {
  const id = 'prompt-' + escapeText(index)
  const photos = images ? `<div class="turn-images">${images}</div>` : ''
  const text = question ? `<div class="prompt-text" id="${id}"><span>${escapeText(question)}</span></div>` : ''
  const toggle = question ? `<button class="toggle-prompt" aria-controls="${id}" aria-expanded="false" hidden>
    <span>${tr('展开全文', 'Show full message')}</span><span>${tr('收起全文', 'Collapse message')}</span>${icon('down', 'small')}
  </button>` : ''
  return `<div class="prompt-bubble"><div class="user">${photos}${text}</div>${toggle}</div>`
}

// Measure the unclipped text, independently of the thumbnail strip and the button.
// Batch reads before writes when an entire thread reflows.
function fitPrompts(texts) {
  const lines = texts.map((text) => Math.round(text.offsetHeight / parseFloat(getComputedStyle(text).lineHeight)))
  texts.forEach((text, i) => {
    if (!lines[i]) return // The chat can be hidden behind settings.
    const button = text.closest('.user').nextElementSibling
    if (lines[i] < 8 && button === document.activeElement)
      button.closest('.prompt').querySelector('[data-copy-prompt]').focus({ preventScroll: true })
    button.hidden = lines[i] < 8
  })
}

function observePrompts(root) {
  const texts = [...root.querySelectorAll('.prompt-text > span')]
  for (const text of texts) {
    const index = Number(text.closest('.turn').dataset.turn)
    if (active.expandedPrompts?.has(index)) text.closest('.user').nextElementSibling.ariaExpanded = 'true'
    promptSizes.observe(text)
  }
  // Settle heights before restoring the scroll position or keyboard focus.
  fitPrompts(texts)
}

function turnHTML(turn, index = 0) {
  const evidence = turnEvidence(turn.task)
  const { process, reply } = splitReply(turn)
  const renderParts = (parts, nested) => parts
    .map((p) => {
      if (p.steps) return toolGroup(p, evidence, nested)
      if (p.steering != null) return steeringHTML(p.steering)
      return `<div class="answer">${renderMarkdown(p.text)}</div>`
    })
    .join('')
  const toggle = `<button class="toggle-steps" ${process.length || reply.some((p) => p.steps) ? '' : 'hidden'}>
    <span>${tr('展开全部步骤', 'Expand all steps')}</span><span>${tr('收起步骤', 'Collapse steps')}</span>
  </button>`
  const history = process.length ? `<details class="process">
    ${processSummary(process, turn.task.elapsed_ms)}
    ${toggle}
    <div class="process-body">${renderParts(process, true)}</div></details>` : ''
  const copyLabel = tr('复制答复', 'Copy response')
  const copyPrompt = tr('复制我的消息', 'Copy my message')
  const author = tr('你', 'You')
  // Keep a turn-scoped review available even when there is no file activity to show.
  const quietReview = evidence.complete && evidence.changes?.length === 0 &&
    !turn.files?.length && turn.task.scope !== 'coordinator'
  const reviewLabel = tr('审阅变更 · 本轮没有净变化', 'Review changes · No net changes this turn')
  const images = (turn.images || [])
    .filter((url) => /^data:image\/(?:png|jpeg|webp);base64,[a-z0-9+/]+={0,2}$/i.test(url))
    .map(
      (url) =>
        `<button data-image><img src="${url}" alt="${tr('查看图片', 'View image')}" loading="lazy"></button>`,
    )
    .join('')
  const { state, status } = presentTask(turn.task, turn.blocks)
  const title = tr(`第 ${index + 1} 轮对话`, `Conversation turn ${index + 1}`)
  const prompt = turn.question || images ? `<div class="prompt" role="group" aria-label="${author}">
      ${promptBubble(turn.question, images, index)}
      ${turn.question ? `<button class="icon" data-copy-prompt title="${copyPrompt}" aria-label="${copyPrompt}">${icon('copy')}</button>` : ''}
    </div>` : ''
  return `<section data-turn="${escapeText(index)}" class="turn" aria-label="${escapeText(title)}">
    ${prompt}
    <div class="body" role="group" aria-label="Penhin">
      ${mark}
      <div class="activity" aria-busy="${state === 'running'}">${history}${renderParts(reply)}</div>
      <div class="speaker flex" data-state="${state}">
        ${status}
        <button class="icon" data-copy title="${copyLabel}" aria-label="${copyLabel}" ${reply.some((p) => p.text) ? '' : 'hidden'}>${icon('copy')}</button>
        ${quietReview ? `<button class="icon turn-review" data-review="" title="${reviewLabel}" aria-label="${reviewLabel}">${icon('diff')}</button>` : ''}
        ${history ? '' : toggle}
      </div>
      ${quietReview ? '' : fileOutcome(turn, evidence, index)}
    </div>
  </section>`
}

// Both a growing Markdown token and a final checkpoint can replace the element
// the user is reading. Keep the control and each local horizontal position.
function rememberReading(element) {
  const focus = document.activeElement
  const control = element.contains(focus) &&
    ['.steps > summary', 'summary', '.toggle-steps', '.toggle-prompt', '[data-copy]', '[data-copy-prompt]', '[data-code]', '[data-wrap]', 'pre', '.md-table', '.info-tip', '.md-link']
      .find((s) => focus.matches(s))
  const position = control && [...element.querySelectorAll(control)].indexOf(focus)
  const offsets = [...element.querySelectorAll('pre, .md-table')].map((node) => node.scrollLeft)
  const wrapped = [...element.querySelectorAll('[data-wrap]')].map((button) => button.ariaPressed === 'true')
  return (updated) => {
    if (wrapped.some(Boolean)) updated.querySelectorAll('[data-wrap]').forEach((button, i) => {
      if (wrapped[i]) button.ariaPressed = 'true'
    })
    if (control) {
      const target = updated.querySelectorAll(control)[position]
      const process = target?.closest('.process-body')?.parentElement ||
        (control === '.toggle-steps' && updated.querySelector('.process'))
      if (process) process.open = true
      target?.focus({ preventScroll: true })
    }
    if (offsets.some(Boolean)) updated.querySelectorAll('pre, .md-table').forEach((node, i) => {
      if (offsets[i]) node.scrollLeft = offsets[i]
    })
  }
}

// Keep finished Markdown blocks mounted. Only the trailing token can still grow in the stream.
// The host's final snapshot is parsed as a whole, including any late reference definitions.
const liveFragments = new WeakMap()
function streamAnswer(element, text) {
  const previous = liveFragments.get(element)
  if (previous?.text === text) return
  const restore = element.lastElementChild?.querySelector('pre, .md-table, :focus') && rememberReading(element)
  let offset = previous?.offset || 0
  if (!previous || !text.startsWith(previous.text)) {
    element.innerHTML = '<div class="md-tail"></div>'
    offset = 0
  }
  const tail = element.lastElementChild
  const pending = text.slice(offset)
  try {
    const tokens = chatMarkdown.lexer(pending)
    let count = tokens.length - 1
    while (count > 0 && tokens[count].type === 'space') count--
    if (count > 0) {
      const settled = tokens.slice(0, count)
      const raw = settled.map((t) => t.raw).join('')
      if (pending.startsWith(raw)) {
        tail.insertAdjacentHTML('beforebegin', chatMarkdown.parser(settled))
        offset += raw.length
        tokens.splice(0, count)
      }
    }
    tail.innerHTML = chatMarkdown.parser(tokens)
    liveFragments.set(element, { text, offset })
  } catch {
    element.innerHTML = renderMarkdown(text)
    liveFragments.delete(element)
  }
  restore?.(element)
}

function syncLiveTurn(element, turn) {
  const activity = element.querySelector('.activity')
  const evidence = turnEvidence(turn.task)
  const parts = conversationParts(turn)
  element.querySelector('[data-copy]').hidden = !parts.some((p) => p.text)
  element.querySelector('.toggle-steps').hidden = !parts.some((p) => p.steps)
  for (const [index, part] of parts.entries()) {
    let node = activity.children[index]
    if (part.steering != null) {
      if (!node) activity.insertAdjacentHTML('beforeend', steeringHTML(part.steering))
      else if (!node.classList.contains('steering-message')) node.outerHTML = steeringHTML(part.steering)
    } else if (part.steps) {
      const signature = JSON.stringify(part.steps)
      if (node && liveFragments.get(node) === signature) continue
      const expanded = node?.dataset.userToggle ? node.open : undefined
      const focused = node?.contains(document.activeElement)
      if (node) node.outerHTML = toolGroup(part, evidence)
      else activity.insertAdjacentHTML('beforeend', toolGroup(part, evidence))
      node = activity.children[index]
      if (expanded !== undefined) {
        node.dataset.userToggle = 'true'
        node.open = expanded
      }
      if (focused) node.querySelector('summary').focus({ preventScroll: true })
      liveFragments.set(node, signature)
    } else {
      if (!node?.classList.contains('answer')) {
        const answer = document.createElement('div')
        answer.className = 'answer'
        if (node) node.replaceWith(answer)
        else activity.append(answer)
        node = answer
      }
      streamAnswer(node, part.text)
    }
  }
  while (activity.childElementCount > parts.length) activity.lastElementChild.remove()
}

// A checkpoint can fold several screens of activity above the visible paragraph.
// Track the part crossing the top edge, in the same order as conversationParts.
function readingAnchor(turn) {
  const top = flow.getBoundingClientRect().top
  const parts = [...turn.querySelector('.activity').children]
  const index = parts.findIndex((part) => part.getBoundingClientRect().bottom > top)
  if (index < 0 || parts[0].getBoundingClientRect().top > top) return
  const before = parts[index].getBoundingClientRect().top
  const scroll = flow.scrollTop
  return (updated) => {
    const part = updated.querySelectorAll('.activity :is(.answer, .steps, .steering-message)')[index]
    if (!part || part.className !== parts[index].className) return scroll
    const process = part.closest('.process')
    if (process) process.open = true
    // A group expanded by default while running is normally folded in history.
    if (parts[index].open) part.open = true
    return flow.scrollTop + part.getBoundingClientRect().top - before
  }
}

// Replies and final checkpoints replace the live markup. Keep disclosure state
// and keyboard position local to that turn, without scrolling away from the user.
function replaceTurn(element, turn, index) {
  const steps = [...element.querySelectorAll('.steps')]
  const restore = rememberReading(element)
  const parent = element.parentElement
  const text = element.querySelector('.prompt-text > span')
  if (text) promptSizes.unobserve(text)
  element.outerHTML = turnHTML(turn, index)
  const updated = parent.querySelector(`[data-turn="${index}"]`)
  observePrompts(updated)
  const process = updated.querySelector('.process')
  if (process && element.querySelector('.process[open]')) process.open = true
  updated.querySelectorAll('.steps').forEach((step, i) => {
    if (steps[i]?.dataset.userToggle) {
      step.dataset.userToggle = 'true'
      step.open = steps[i].open
    }
  })
  restore(updated)
  return updated
}

$('#timeline').addEventListener('click', (event) => {
  const step = event.target.closest('.steps > summary')
  if (step) step.parentElement.dataset.userToggle = 'true'
  const b = event.target.closest('button')
  if (!b) return
  if (b.matches('.toggle-steps')) {
    const row = b.closest('.turn')
    const expand = !!row.querySelector('.steps:not([open])')
    row.querySelectorAll('.steps').forEach((el) => {
      el.dataset.userToggle = 'true'
      el.open = expand
    })
  } else if (b.matches('.toggle-prompt')) {
    const index = Number(b.closest('.turn').dataset.turn)
    const open = b.ariaExpanded !== 'true'
    const top = b.getBoundingClientRect().top
    active.expandedPrompts ??= new Set()
    if (open) active.expandedPrompts.add(index)
    else active.expandedPrompts.delete(index)
    b.ariaExpanded = String(open)
    // Only compensate for text removed above the viewport.
    if (!open && b.getBoundingClientRect().top < flow.getBoundingClientRect().top)
      flow.scrollTop += b.getBoundingClientRect().top - top
  } else if (b.matches('[data-copy], [data-copy-prompt]')) {
    const turn = visibleTurns(active)[Number(b.closest('.turn').dataset.turn)]
    if (!turn) return
    if (b.hasAttribute('data-copy-prompt')) copy(turn.question)
    else copy(splitReply(turn).reply.filter((p) => p.text).map((p) => p.text).join('\n\n'))
  } else if (b.hasAttribute('data-wrap')) {
    const follow = nearBottom()
    b.ariaPressed = String(b.ariaPressed !== 'true')
    // Keep following short snippets, but don't push the focused button offscreen.
    if (follow && bottomGap() <= b.getBoundingClientRect().top - flow.getBoundingClientRect().top) scrollEnd()
  } else if (b.hasAttribute('data-code')) copy(b.closest('.code-block').querySelector('code').textContent)
  else if (b.hasAttribute('data-link')) copy(b.dataset.link)
  else if (b.hasAttribute('data-image')) openImage(b.querySelector('img').getAttribute('src'))
  else if (b.matches('[data-review], [data-editor]')) {
    const index = Number(b.closest('.turn').dataset.turn)
    const turn = visibleTurns(active)[index]
    if (!turn) return
    const change = turnEvidence(turn.task).changes?.[b.dataset.editor ?? b.dataset.review]
    if (b.hasAttribute('data-editor')) {
      if (change) openChangedFile(change.path)
    } else openReview(project, { turn, index, session: active.id }, change?.path)
  } else if (b.matches('.edits .file')) openChangedFile(b.dataset.file)
})

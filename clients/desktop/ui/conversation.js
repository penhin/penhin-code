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
    code({ text, lang }) {
      const language = (lang || '').trim().split(/\s+/, 1)[0]
      let body = escapeText(text)
      if (text.length <= 32768 && language && hljs.getLanguage(language)) {
        body = hljs.highlight(text, { language, ignoreIllegals: true }).value
      }
      const label = tr('复制代码', 'Copy code')
      return `<div class="code-block">
        <div class="code-tools flex"><span class="ellipsis">${escapeText(language || tr('代码', 'Code'))}</span>
          <button class="icon" data-code aria-label="${label}" title="${label}">${icon('copy', 'small')}</button></div>
        <pre tabindex="0"><code class="hljs">${body}</code></pre></div>`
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
  return `<span class="exit-code">${code}</span><span class="comparison ${comparison}">${text}</span>`
}

function toolGroup({ tool, steps }, evidence) {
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
    done: tr('完成', 'Done'),
    unknown: tr('未知', 'Unknown'),
  }
  function badge(status) {
    if (!Object.hasOwn(states, status)) status = 'unknown'
    return `<span class="tool-state ${status}">${states[status]}</span>`
  }
  const state = Object.keys(states).find((key) => steps.some((step) => step.status === key))
  const rows = steps.map((step) => {
    const command = step.command
    const number = Number.isInteger(command?.number) ? `<span class="command-number">#${command.number}</span>` : ''
    return `<li>${number}${badge(step.status)}<span class="step-target">${escapeText(step.text || label)}</span>${command ? commandResult(command, evidence) : ''}</li>`
  }).join('')
  const summary = steps.length === 1 ? steps[0].text : tr(`${steps.length} 次`, `× ${steps.length}`)
  const failures = steps.filter((s) => ['error', 'timed_out'].includes(s.status)).length
  const failed = tr(`${failures} 步失败`, failures === 1 ? '1 failed step' : `${failures} failed steps`)
  const open = tool === 'bash' || state !== 'done' || (steps.length > 1 && steps.length <= 4)
  const scope = evidence.ended && steps.some((step) => step.command)
    ? `<div class="command-scope">${tr(
        '按命令结束时的内容比对，仅限文件工具编辑的文件。检查覆盖范围未知。',
        'Only files edited by file tools are compared at command exit. Check coverage is unknown.',
      )}</div>`
    : ''
  return `<details class="steps"${open ? ' open' : ''}><summary>${icon(glyph)}${escapeText(label)}
    ${summary ? `<span class="tool-target ellipsis">${escapeText(summary)}</span>` : ''}
    ${failures ? `<span class="tool-state error">${failed}</span>` : state === 'done' ? '' : badge(state)}${icon('down', 'arrow small')}
    </summary><ol>${rows}</ol>${scope}</details>`
}

function counts(up, down) {
  return `<span class="counts"><span class="add">+${up}</span><span class="del">−${down}</span></span>`
}

function fileRow(path, stats, reviewIndex) {
  const cut = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'))
  const name = path.slice(cut + 1)
  const folder = cut < 0 ? '' : path.slice(0, cut)
  const review = reviewIndex !== undefined
  const title = review ? tr('审阅变更', 'Review changes') + ' · ' + path : path
  return `<button class="file flex" title="${escapeText(title)}"${review ? ` data-review="${reviewIndex}"` : ''}>${name.endsWith('.py') ? pythonIcon : icon('note')}<span class="name ellipsis">${escapeText(name)}</span><span class="path ellipsis">${escapeText(folder)}</span><span class="spacer"></span>${stats}</button>`
}

function editHistory(files) {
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
  const total = files.every(known) ? counts(sum(1), sum(2)) : ''
  return `<details class="changes edits"><summary>${icon('edit')}${tr('工具编辑累计', 'Cumulative edits')}${icon('down', 'arrow small')}</summary>
    <div class="rows"><div class="edit-note flex">${tr('按操作累计，包含后来撤销的编辑。', 'Includes edits later undone.')}<span class="spacer"></span>${total}</div>${rows}</div></details>`
}

function taskStatusHTML(task, index) {
  const labels = {
    running: tr('运行中', 'Running'),
    waiting: tr('等待确认', 'Waiting for input'),
    pending: tr('已暂停', 'Paused'),
    limit: tr('已达执行上限', 'Limit reached'),
    interrupted: tr('执行结果未知', 'Outcome unknown'),
    failed: tr('执行失败', 'Failed'),
    cancelled: tr('已取消', 'Cancelled'),
    complete: tr('执行完成', 'Completed'),
    unknown: tr('状态未知', 'Status unknown'),
  }
  const state = Object.hasOwn(labels, task?.status) ? task.status : 'unknown'
  const title = task?.id ? ` title="${escapeText(task.id)}"` : ''
  return `<span class="turn-status" data-state="${state}"${title}>${tr(`第 ${index + 1} 轮`, `Turn ${index + 1}`)} · ${labels[state]}</span>`
}

function fileOutcome({ files, blocks }, { open, complete, changes }) {
  if (open) return ''
  const known = changes !== null
  const edits = editHistory(files)
  const review = `<button class="turn-review" data-review="">${icon('diff', 'small')}${tr('审阅变更', 'Review changes')}</button>`
  const unchecked = known && (edits || changes.length) && !blocks?.some((b) => b.command)
    ? `<span class="unchecked">${tr('本轮未记录命令，检查结果未知。', 'No recorded command this turn, verification unknown.')}</span>`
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
  return `<div class="turn-files"><details class="changes net" open>
    <summary>${icon('files')}<strong>${title}</strong><span class="filecount">${size}</span><span class="spacer"></span>${icon('down', 'arrow small')}</summary>
    <div class="rows">${rows}<div class="net-foot flex"><div class="scope">${tr('相对本轮开始时可比对的内容，可能包含同期其他改动。', 'Compared with the start of this turn. Includes concurrent changes.')} ${unchecked}</div>${review}</div></div>
    </details>${edits}</div>`
}

function steeringHTML(text) {
  return `<div class="steering-message"><span>${tr('补充', 'Update')}</span>${escapeText(text)}</div>`
}

function turnHTML(turn, index = 0) {
  const evidence = turnEvidence(turn.task)
  const parts = conversationParts(turn)
  const activity = parts
    .map((p) => {
      if (p.steps) return toolGroup(p, evidence)
      if (p.steering != null) return steeringHTML(p.steering)
      return `<div class="answer">${renderMarkdown(p.text)}</div>`
    })
    .join('')
  const copyLabel = tr('复制答复', 'Copy response')
  const images = (turn.images || [])
    .filter((url) => /^data:image\/(?:png|jpeg|webp);base64,[a-z0-9+/]+={0,2}$/i.test(url))
    .map(
      (url) =>
        `<button data-image><img src="${url}" alt="${tr('查看图片', 'View image')}" loading="lazy"></button>`,
    )
    .join('')
  return `<section data-turn="${escapeText(index)}" class="turn">
    <div class="user">${images ? `<div class="turn-images">${images}</div>` : ''}${turn.question ? `<span>${escapeText(turn.question)}</span>` : ''}</div>
    <div class="speaker flex">${mark} Penhin ${taskStatusHTML(turn.task, index)}<span class="spacer"></span>
      <button class="toggle-steps" ${parts.some((p) => p.steps) ? '' : 'hidden'}>
        <span>${tr('展开全部步骤', 'Expand all steps')}</span><span>${tr('收起步骤', 'Collapse steps')}</span>
      </button>
      <button class="icon" data-copy title="${copyLabel}" aria-label="${copyLabel}" ${parts.some((p) => p.text) ? '' : 'hidden'}>${icon('copy')}</button>
    </div>
    <div class="body"><div class="activity">${activity}</div>${fileOutcome(turn, evidence)}</div>
  </section>`
}

// Keep finished Markdown blocks mounted. Only the trailing token can still grow in the stream.
// The host's final snapshot is parsed as a whole, including any late reference definitions.
const liveFragments = new WeakMap()
function streamAnswer(element, text) {
  const previous = liveFragments.get(element)
  if (previous?.text === text) return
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
      const expanded = node?.open
      if (node) node.outerHTML = toolGroup(part, evidence)
      else activity.insertAdjacentHTML('beforeend', toolGroup(part, evidence))
      node = activity.children[index]
      if (expanded !== undefined) node.open = expanded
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

$('#timeline').addEventListener('click', (event) => {
  const b = event.target.closest('button')
  if (!b) return
  if (b.matches('.toggle-steps')) {
    const row = b.closest('.turn')
    const expand = !!row.querySelector('.steps:not([open])')
    row.querySelectorAll('.steps').forEach((el) => (el.open = expand))
  } else if (b.hasAttribute('data-copy')) {
    const row = b.closest('.turn')
    const turn = (row.matches(':last-child') && active.live) || active.turns[+row.dataset.turn]
    if (turn)
      copy(
        conversationParts(turn)
          .filter((p) => p.text)
          .map((p) => p.text)
          .join('\n\n'),
      )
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
  } else if (b.matches('.edits .file')) openChangedFile(b.title)
})

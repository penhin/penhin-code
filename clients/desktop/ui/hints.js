// The adapter receives only the current token. It never needs the draft,
// shell command, or text preceding an inline reference.
function editorSuffix(prefix) {
  if (/^[!$][ \t]/.test(prefix)) {
    if (/[\r\n]/.test(prefix)) return ''
    const token = /(?:^|\s)('[^']*(?:'[^'"\s]*)?|"[^"]*(?:"[^'"\s]*)?|[^'"\s]+)$/.exec(prefix)?.[1]
    if (!token?.includes('/') || token.includes('://') || /^['"]?(?:-|[^/]*[=$`])/.test(token)) return ''
    return prefix[0] + ' ' + token
  }
  if (/^\/[\w:-]+$/.test(prefix)) return prefix
  if (/^\s*[/!$]/.test(prefix)) return ''
  const token = /(?:^|\s)(\/[\w:-]+|#[1-9]\d{0,9})$/.exec(prefix)?.[1]
  if (!token || ['`', '```', '~~~'].some((mark) => prefix.split(mark).length % 2 === 0)) return ''
  return '… ' + token
}

// A workspace has one detached query slot. Coalesce rapid edits while the
// previous request finishes, then recheck focus, cursor and menu ownership.
let hintTimer, queuedHint
let fetchingHints = false
async function fetchEditorHints(query) {
  if (fetchingHints) {
    queuedHint = query
    return
  }
  fetchingHints = true
  try {
    if (query.valid()) {
      const { hints } = await actionRequest(query.project, query.request)
      if (query.valid() && hints?.length) query.render(hints)
    }
  } catch {
    // An optional insertion should never replace a draft or interrupt typing.
  } finally {
    fetchingHints = false
    if (queuedHint) {
      const next = queuedHint
      queuedHint = null
      fetchEditorHints(next)
    }
  }
}

function suggestEditorHints() {
  clearTimeout(hintTimer)
  if (!supports('hints') || !active || currentJob() || pendingThread(active)) return
  const t = active, p = project, ticket = referenceToken
  const value = input.value, end = input.selectionStart
  const after = value[end] || ''
  if (end !== input.selectionEnd || (after && !/[\s.,!?，。！？)\]）]/.test(after))) return
  const prefix = value.slice(0, end)
  const before = editorSuffix(prefix)
  if (!before || before.length > 2048) return
  // Preserve the instant, actionable slash menu. Optional insertions only
  // fill in missing fuzzy matches, named skills and references in prose.
  if (!menu.hidden && !before.startsWith('/skill:')) return
  const labels = new Map(discoverableActions().map(([key, label]) => [key, label]))
  const unchanged = () => t === active && p === project && !dialog.open && !settingsPage &&
    !currentJob() && !pendingThread(t) && input.value === value && input.selectionStart === end && input.selectionEnd === end
  const valid = () => ticket === referenceToken && document.activeElement === input && unchanged()
  const request = { op: 'hints', before, after, commands: [...labels.keys()].filter((key) => key.length <= 96).slice(0, 96) }
  const render = (hints) => {
    const rows = hints.slice(0, 20).filter((row) => row.replace && prefix.endsWith(row.replace) &&
      typeof row.text === 'string' && row.text.length <= 4096 && !/[\r\n]/.test(row.text))
    if (!rows.length) return
    popup(input, rows.map((row) => [
      row.label,
      () => {
        if (!unchanged()) return
        input.setRangeText(row.text, end - row.replace.length, end, 'end')
        t.draft = input.value
        sizeInput()
        input.focus()
      },
      row.kind === 'command' ? 'terminal' : row.kind === 'skill' ? 'files' : row.label.endsWith('/') ? 'folder' : 'note',
    ]))
    menu.dataset.anchor = 'editor-hints'
    for (const [index, button] of [...menu.children].entries()) {
      const row = rows[index]
      const description = labels.get(row.text) || row.detail
      if (description) {
        const detail = document.createElement('small')
        detail.className = 'ellipsis'
        detail.textContent = description
        button.append(detail)
      }
      if (index === 0) {
        button.classList.add('chosen')
        const key = document.createElement('kbd')
        key.textContent = 'Tab'
        button.append(key)
      }
    }
    positionMenu(input)
  }
  hintTimer = setTimeout(() => fetchEditorHints({ project: p, valid, request, render }), 180)
}

// app.js owns draft changes, normal Enter, menu navigation and @ attachments.
document.getElementById('input').addEventListener('input', () => {
  if (document.querySelector('#editor-panel, #spelling-panel[data-checked]')) closeComposerPanel(false)
}, true)
document.addEventListener('DOMContentLoaded', () => {
  // Register after app.js has attached its synchronous slash and @ handlers.
  input.addEventListener('input', (event) => {
    if (!event.isComposing) suggestEditorHints()
  })
}, { once: true })
document.getElementById('input').addEventListener('keydown', (event) => {
  if (event.isComposing || menu.hidden || menu.dataset.anchor !== 'editor-hints') return
  if (event.key === 'Tab' && !event.shiftKey && !event.ctrlKey && !event.metaKey && !event.altKey) {
    event.preventDefault()
    event.stopImmediatePropagation()
    menu.firstElementChild.click()
  } else if (['ArrowLeft', 'ArrowRight', 'Home', 'End', 'Enter', 'Tab'].includes(event.key)) {
    closeMenu()
  }
}, true)

// Metered requests are separate from typing and local completion. The user
// chooses the kinds, confirms one request, then reviews an optional insertion.
function showEditorSuggestions() {
  const p = project, t = active, ticket = navigation, draft = input.value
  if (!liveEnabled(p) || !supports('editor') || !t?.id || currentJob() || pendingThread(t) ||
    t.status !== 'complete' || !Number.isSafeInteger(t.revision)) {
    notify(tr('请先打开已完成的会话。', 'Open a completed chat first.'))
    return
  }
  if (!p.provider || !p.model) {
    notify(tr('请先选择模型。', 'Choose a model first.'))
    return
  }
  if (terminalInput(draft.trim()) || isActionText(draft.trim())) {
    notify(tr('请先处理草稿中的命令。', 'Finish the command in your draft first.'))
    return
  }
  const id = t.id, revision = t.revision, mode = t.mode || 'solo', model = connection(p)
  const panel = composerPanel(tr('后续建议', 'Follow-up suggestions'), `
    <section id="editor-panel">
      <p class="note" id="editor-cost"></p>
      <div id="editor-options">
        <label class="flex">${tr('建议一个后续问题', 'Suggest a follow-up question')}
          <input class="pref-switch" type="checkbox" id="editor-follow" aria-describedby="editor-cost" /></label>
        <label class="flex">${tr('检查一处可能遗漏', 'Check for a possible omission')}
          <input class="pref-switch" type="checkbox" id="editor-reminders" aria-describedby="editor-cost" /></label>
      </div>
      <p class="note" role="status" id="editor-status"></p>
      <div id="editor-results"></div>
      <div class="confirm-actions flex">
        <button class="pref-button" id="editor-close">${tr('取消', 'Cancel')}</button>
        <button class="primary" id="editor-generate" disabled aria-describedby="editor-cost">${tr('确认生成一次 · 可能收费', 'Generate once · may cost extra')}</button>
      </div>
    </section>`)
  const follow = panel.querySelector('#editor-follow'), reminders = panel.querySelector('#editor-reminders')
  const generate = panel.querySelector('#editor-generate'), close = panel.querySelector('#editor-close')
  const summary = panel.querySelector('#editor-status')
  const results = panel.querySelector('#editor-results')
  panel.querySelector('#editor-cost').textContent = tr(
    `将最近的对话片段发送给 ${model.provider} / ${model.model}，可能产生费用。两项共用一次请求，草稿不会发出。`,
    `One request to ${model.provider} / ${model.model} uses recent chat context and may cost money. Your draft stays local.`,
  )
  const current = () => panel.isConnected && navigation === ticket && p === project &&
    t === active && t.id === id && t.revision === revision && (t.mode || 'solo') === mode &&
    input.value === draft && !currentJob() && !pendingThread(t) && !settingsPage
  close.onclick = () => closeComposerPanel()
  follow.onchange = reminders.onchange = () => { generate.disabled = !follow.checked && !reminders.checked }
  const offer = (label, insertion) => {
    if (typeof insertion !== 'string' || !insertion) return
    const card = document.createElement('div'), title = document.createElement('strong')
    const body = document.createElement('p'), button = document.createElement('button')
    title.textContent = label
    body.textContent = insertion
    button.className = 'pref-button'
    button.textContent = draft ? tr('追加到草稿', 'Append to draft') : tr('放入草稿', 'Add to draft')
    button.onclick = () => {
      if (!current()) return
      input.value = t.draft = draft ? draft + '\n' + insertion : insertion
      sizeInput()
      closeComposerPanel()
      input.focus()
    }
    card.append(title, body, button)
    results.append(card)
  }
  generate.onclick = async () => {
    if (generate.disabled || generate.hidden || !(follow.checked || reminders.checked) || !current()) return
    const command = {
      op: 'editor', session: id, mode, expected_revision: revision, ...model,
      follow_up: follow.checked, reminders: reminders.checked, language: tr('zh', 'en'),
    }
    follow.disabled = reminders.disabled = generate.disabled = true
    generate.hidden = true
    close.textContent = tr('关闭', 'Close')
    close.focus()
    summary.textContent = tr('正在生成…关闭面板后请求可能仍会计费。', 'Generating… Closing this panel may still incur a charge.')
    try {
      const data = await actionRequest(p, { op: 'live', command })
      if (!current()) return
      if (data.session !== id || data.revision !== revision)
        throw Error(tr('会话已变化，未插入建议。', 'Chat changed. No suggestion was inserted.'))
      panel.querySelector('#editor-options').hidden = true
      panel.querySelector('#editor-cost').hidden = true
      if (command.follow_up) offer(tr('后续问题', 'Follow-up question'), data.prompt)
      if (command.reminders) offer(tr('可能遗漏', 'Possible omission'), data.quote)
      if (results.childElementCount) {
        summary.textContent = tr('选择建议放入草稿，核对后再发送。', 'Select a suggestion, then review the draft before sending.')
        results.querySelector('button').focus()
      } else {
        summary.textContent = data.requested
          ? tr('本次未得到可用建议，仍可能产生费用。', 'No usable suggestion was returned. Charges may still apply.')
          : tr('本次未请求模型。请检查是否已生成、处于冷却期或达到用量限制。', 'No request was sent. This turn may already have suggestions, or a usage limit or cooldown may apply.')
      }
      if (data.metered) summary.textContent += tr(
        ` 此工作区本次启动已回报 ${data.tokens} token。`,
        ` Reported for this workspace since launch: ${data.tokens} tokens.`,
      )
    } catch (error) {
      if (current()) summary.textContent = String(error)
    }
  }
}

// The draft is read only after the user presses Check. A local spelling pass
// does not enable ongoing checks or any of the metered suggestion options.
function showEditorSettings() {
  const p = project, t = active, ticket = navigation
  if (!t || !p || !supports('spelling') || currentJob() || settingsPage) return
  const shortcut = /Mac/.test(navigator.platform) ? '⌘+⌥+S' : 'Ctrl+Alt+S'
  const panel = composerPanel(tr('草稿与拼写', 'Draft and spelling'), `
    <section id="spelling-panel">
      <p class="note" id="spelling-help">${tr(
        '仅在本机检查当前草稿的英文拼写，不调用模型。点选建议才会替换文字。',
        'Check English spelling locally. No model request. Select a correction to apply it.',
      )}</p>
      <div class="flex" id="spelling-controls">
        <button class="primary" id="spelling-check" aria-describedby="spelling-help">${tr('检查当前草稿', 'Check draft')}</button>
        <small>${tr('打开面板', 'Open panel')} · ${shortcut}</small>
      </div>
      <p role="status" id="spelling-status"></p>
      <div id="spelling-results"></div>
      <div id="editor-shortcuts" class="flex"></div>
    </section>`)
  const section = panel.querySelector('#spelling-panel'), button = panel.querySelector('#spelling-check')
  const status = panel.querySelector('#spelling-status'), results = panel.querySelector('#spelling-results')
  const current = () => panel.isConnected && active === t && project === p && navigation === ticket && !settingsPage
  const shortcutButton = (label, action) => {
    const link = document.createElement('button')
    link.textContent = label
    link.onclick = () => {
      if (!current() || currentJob()) return
      closeComposerPanel(false)
      action()
    }
    panel.querySelector('#editor-shortcuts').append(link)
  }
  if (!input.value && supports('opening_prompt')) shortcutButton(tr('起草提交复查请求', 'Draft a commit review'), draftReview)
  if (liveEnabled(p) && supports('editor') && t.id)
    shortcutButton(tr('后续建议 · 可能收费', 'Follow-up · may cost extra'), showEditorSuggestions)
  button.focus()
  button.onclick = async () => {
    if (!current() || button.disabled || currentJob()) return
    let draft = input.value
    if (!draft.trim() || /^[!$/]/.test(draft.trimStart())) {
      status.textContent = tr('请在输入框中填写英文正文。命令不会被检查。', 'Enter English prose below. Commands are skipped.')
      input.focus()
      return
    }
    if (draft.length > 32768 || Array.from(draft).length > 16384) {
      status.textContent = tr('一次最多检查 16,384 个字符。', 'Check up to 16,384 characters at a time.')
      return
    }
    section.dataset.checked = 'true'
    button.disabled = true
    results.replaceChildren()
    status.textContent = tr('正在本机检查…', 'Checking locally…')
    try {
      const data = await actionRequest(p, { op: 'spelling', text: draft })
      if (!current() || input.value !== draft) return
      if (!data.available) {
        status.textContent = tr('当前环境没有可用的本地英文词典。', 'The local English dictionary is unavailable.')
        return
      }
      // Python offsets count code points. WebView selection offsets count UTF-16 units.
      const offsets = [0]
      for (const character of draft) offsets.push(offsets.at(-1) + character.length)
      const matches = []
      for (const item of data.mistakes.slice(0, 12)) {
        const start = offsets[item.start], end = offsets[item.end]
        if (!(start < end) || draft.slice(start, end) !== item.word ||
            typeof item.correction !== 'string' || !/^\p{L}{0,32}$/u.test(item.correction)) continue
        matches.push({ ...item, start, end })
      }
      status.textContent = matches.length
        ? tr('疑似拼写错误，最多显示 12 处。专有名词可能被误标。', 'Up to 12 possible typos. Proper names may be flagged.')
        : tr('未发现明显的英文拼写错误。', 'No English misspellings found.')
      for (const match of matches) {
        const choice = document.createElement('button')
        choice.className = 'pref-button'
        choice.textContent = match.word + ' → ' + (match.correction || tr('定位', 'Locate'))
        choice.onclick = () => {
          if (!current() || currentJob() || input.value !== draft || draft.slice(match.start, match.end) !== match.word) return
          if (!match.correction) {
            closeComposerPanel(false)
            input.focus()
            input.setSelectionRange(match.start, match.end)
            return
          }
          input.setRangeText(match.correction, match.start, match.end, 'end')
          draft = t.draft = input.value
          const delta = match.correction.length - match.word.length
          for (const other of matches) {
            if (other.start < match.end) continue
            other.start += delta
            other.end += delta
          }
          sizeInput()
          choice.remove()
          if (results.childElementCount) results.firstElementChild.focus()
          else {
            closeComposerPanel(false)
            input.focus()
          }
        }
        results.append(choice)
      }
      results.firstElementChild?.focus()
    } catch (error) {
      if (current()) status.textContent = String(error)
    } finally {
      button.disabled = false
    }
  }
}

document.getElementById('input').addEventListener('keydown', (event) => {
  if (event.isComposing || event.repeat || !event.altKey || !(event.ctrlKey || event.metaKey) ||
      event.shiftKey || event.code !== 'KeyS' || event.getModifierState('AltGraph') ||
      !liveEnabled(project) || !supports('spelling') || currentJob()) return
  event.preventDefault()
  showEditorSettings()
})

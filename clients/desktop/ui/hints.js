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
      const result = await actionRequest(query.project, query.request)
      if (query.valid()) query.render(result)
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
  const option = before.startsWith('… #') ? 'issues' : /^[!$]/.test(before) ? 'paths' : 'commands'
  if (!featureEnabled(option)) return
  // Preserve the instant, actionable slash menu. Optional insertions only
  // fill in missing fuzzy matches, named skills and references in prose.
  if (!menu.hidden && !before.startsWith('/skill:')) return
  const labels = new Map(discoverableActions().map(([key, label]) => [key, label]))
  const visit = navigation
  const unchanged = () => t === active && p === project && visit === navigation && !dialog.open && !settingsPage &&
    featureEnabled(option) &&
    !currentJob() && !pendingThread(t) && input.value === value && input.selectionStart === end && input.selectionEnd === end
  const valid = () => ticket === referenceToken && document.activeElement === input && unchanged()
  const request = { op: 'hints', before, after, commands: [...labels.keys()].filter((key) => key.length <= 96).slice(0, 96) }
  const render = ({ hints }) => {
    if (!hints?.length) return
    const rows = hints.slice(0, 20).filter((row) => row.replace && prefix.endsWith(row.replace) &&
      typeof row.text === 'string' && row.text.length <= 4096 && !/[\r\n]/.test(row.text))
    if (!rows.length) return
    popup(input, rows.map((row) => [
      row.label,
      async () => {
        if (!unchanged()) return
        let text = row.text
        if (row.kind === 'issue' && supports('resolve_issue')) {
          // Only a deliberate selection may contact GitHub. The host rechecks
          // the origin before fetching, and an offline host can still return the link.
          const selection = referenceToken
          try {
            const result = await actionRequest(p, { op: 'resolve_issue', repository: row.detail, token: row.replace })
            if (selection !== referenceToken || !unchanged() || !result.text) return
            text = result.text
          } catch {
            if (unchanged()) notify(tr('无法查询议题，已保留草稿。', 'Could not look up the issue. Draft kept.'))
            return
          }
        }
        input.setRangeText(text, end - row.replace.length, end, 'end')
        t.draft = input.value
        sizeInput()
        input.focus()
      },
      row.kind === 'command' ? 'terminal' : row.kind === 'skill' ? 'files' : row.label.endsWith('/') ? 'folder' : 'note',
    ]))
    menu.dataset.anchor = 'editor-hints'
    for (const [index, button] of [...menu.children].entries()) {
      const row = rows[index]
      const description = row.kind === 'issue' && supports('resolve_issue')
        ? row.detail + ' · gh issue view' : labels.get(row.text) || row.detail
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
  if (document.querySelector('#spelling-panel[data-checked]')) closeComposerPanel(false)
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

// Python offsets count code points. WebView selection offsets count UTF-16 units.
function spellingMatches(draft, mistakes) {
  const offsets = [0]
  for (const character of draft) offsets.push(offsets.at(-1) + character.length)
  const matches = []
  for (const item of mistakes.slice(0, 12)) {
    const start = offsets[item.start], end = offsets[item.end]
    if (!(start < end) || draft.slice(start, end) !== item.word ||
        typeof item.correction !== 'string' || !/^\p{L}{0,32}$/u.test(item.correction)) continue
    matches.push({ ...item, start, end })
  }
  return matches
}

// An explicit spelling pass is also available when automatic checks are off.
function showEditorSettings() {
  clearDraftHelp()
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
    </section>`)
  const section = panel.querySelector('#spelling-panel'), button = panel.querySelector('#spelling-check')
  const status = panel.querySelector('#spelling-status'), results = panel.querySelector('#spelling-results')
  const current = () => panel.isConnected && active === t && project === p && navigation === ticket && !settingsPage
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
      const matches = spellingMatches(draft, data.mistakes)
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

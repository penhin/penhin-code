// A result belongs to one visit and one draft. Editing back to the same
// text must still invalidate a pending spelling check or prediction.
const draftHelp = document.getElementById('draft-help')
let draftHelpText = '', draftHelpTimer, draftHelpVersion = 0, prediction

function messagePlaceholder() {
  return prediction?.text || tr('输入消息，或用 / 查找操作…', 'Message Penhin or type / for actions…')
}

function clearDraftHelp() {
  ++draftHelpVersion
  clearTimeout(draftHelpTimer)
  draftHelpText = input.value
  if (prediction) {
    prediction = null
    input.placeholder = messagePlaceholder()
  }
  draftHelp.hidden = true
  draftHelp.replaceChildren()
}

function draftGuard() {
  const p = project, t = active, visit = navigation, version = draftHelpVersion
  const id = t.id, revision = t.revision, text = input.value
  return () => version === draftHelpVersion && visit === navigation && p === project && t === active &&
    t.id === id && t.revision === revision && input.value === text && !settingsPage && !closing &&
    !currentJob() && !pendingThread(t) && !t.live && !dialog.open && !$('#composer-panel')
}

function showSpellingFixes(matches, current) {
  if (!matches.length || !current()) return
  const bottom = nearBottom()
  const dismiss = document.createElement('button')
  dismiss.className = 'icon'
  dismiss.ariaLabel = tr('关闭拼写建议', 'Dismiss spelling suggestions')
  dismiss.innerHTML = icon('close', 'small')
  dismiss.onclick = () => {
    clearDraftHelp()
    input.focus({ preventScroll: true })
  }
  const list = document.createElement('div')
  for (const { word, correction, start, end } of matches) {
    const button = document.createElement('button')
    button.dataset.fix = word
    const name = document.createElement('strong')
    name.textContent = word
    button.append(name, '→ ' + (correction || tr('定位', 'Locate')))
    button.onclick = () => {
      if (!current()) return
      clearDraftHelp()
      if (correction) {
        input.setRangeText(correction, start, end, 'preserve')
        active.draft = input.value
        sizeInput()
        refreshDraftHelp()
      } else input.setSelectionRange(start, end)
      input.focus({ preventScroll: true })
    }
    list.append(button)
  }
  draftHelp.replaceChildren(list, dismiss)
  draftHelp.hidden = false
  if (bottom) scrollEnd()
}

function refreshDraftHelp() {
  clearDraftHelp()
  const text = input.value
  if (!active || !project || !featureEnabled('spelling') || !supports('spelling') ||
      /^[!$/]/.test(text.trimStart()) || !/[a-z]{3}/.test(text) ||
      text.length > 32768 || Array.from(text).length > 16384) return
  const p = project, current = draftGuard()
  const valid = () => current() && menu.hidden
  draftHelpTimer = setTimeout(() => fetchEditorHints({
    project: p, valid, request: { op: 'spelling', text },
    render: ({ available, mistakes }) => {
      if (available) showSpellingFixes(spellingMatches(text, mistakes), valid)
    },
  }), 650)
}

// Automatic requests use the completed turn's model. /editor can request a
// single prediction. Neither path sends draft text or writes to the draft.
function predictInput(p, t, request) {
  if (!t?.id || t !== active || p !== project || !liveEnabled(p) || !supports('editor') ||
      t.status !== 'complete' || !Number.isSafeInteger(t.revision) ||
      t.updates?.length || t.memberRunning || input.value || t.files?.length || t.images?.length) return
  const model = connection(request || p)
  if (!model.model || !model.provider) return
  clearDraftHelp()
  const current = draftGuard()
  const valid = () => current() && !document.hidden && p.model === model.model && p.provider === model.provider &&
    (p.thinking || '') === (model.thinking || '') && !t.files?.length && !t.images?.length
  if (!valid()) return
  const command = {
    op: 'editor', session: t.id, expected_revision: t.revision, mode: t.mode || 'solo',
    ...model, follow_up: true, reminders: false, language: tr('zh', 'en'),
  }
  const generate = async () => {
    if (!valid()) return
    try {
      const data = await exchange(p.path, { op: 'live', command }, null, t)
      if (!valid() || data?.session !== t.id || data.revision !== t.revision ||
          typeof data.prompt !== 'string' || !data.prompt.trim()) return
      prediction = { text: data.prompt, valid }
      input.placeholder = prediction.text
      sizeInput()
    } catch {
      // Never retry a prediction or replace the main task's result.
    }
  }
  if (request) draftHelpTimer = setTimeout(generate, 350)
  else generate()
}

// The live host serializes calls. A new message takes priority over prediction,
// but is never redirected to a different chat while cancellation settles.
function sendAfterPrediction() {
  const job = currentJob(), text = input.value, visit = navigation, t = active, version = draftHelpVersion
  if (!text.trim() || job.thread !== t) return
  job.onSettled = () => {
    if (visit === navigation && active === t && !closing && !settingsPage && !dialog.open &&
        !currentJob() && version === draftHelpVersion && input.value === text) send()
  }
  cancel(job)
}

function handleDraftKey(event) {
  if (event.isComposing || !menu.hidden || $('#composer-panel') ||
      event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return false
  if (event.key === 'Escape' && (prediction || !draftHelp.hidden)) {
    clearDraftHelp()
  } else if (event.key === 'Tab' && !input.value && prediction?.valid()) {
    input.value = active.draft = prediction.text
    clearDraftHelp()
    input.setSelectionRange(input.value.length, input.value.length)
  } else return false
  sizeInput()
  event.preventDefault()
  event.stopPropagation()
  return true
}

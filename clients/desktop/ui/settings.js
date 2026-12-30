// Settings reuse the workspace sidebar and leave the current chat and draft mounted.
let settingsPage = null
let desktopVersion = ''
let prefConfig = null
let prefsOperation = null
let previousScroll = 0
let followOutput = false
let previouslyFolded = false
const pages = {
  general: ['常规', 'General', 'sliders'],
  features: ['功能', 'Features', 'features'],
  appearance: ['外观', 'Appearance', 'palette'],
  models: ['模型', 'Models', 'box'],
  usage: ['用量', 'Usage', 'usage'],
  permissions: ['权限', 'Permissions', 'shield'],
  about: ['关于', 'About', 'info'],
}
Object.assign(lines, {
  features: '<rect x="2.5" y="4" width="19" height="6" rx="3"/><circle cx="16.5" cy="7" r="1"/><rect x="2.5" y="14" width="19" height="6" rx="3"/><circle cx="7.5" cy="17" r="1"/>',
  back: '<path d="M20 12H4m6-6-6 6 6 6"/>',
  sliders:
    '<path d="M3 6h10m4 0h4M3 12h4m4 0h10M3 18h10m4 0h4"/><circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="15" cy="18" r="2"/>',
  palette:
    '<path d="M12 3a9 9 0 0 0 0 18c3.6 0-.8-5 3.4-5H17c3 0 4-2.5 4-5 0-4-4.1-8-9-8Z"/><path stroke-width="3" d="M7 12h.01M10 8h.01M15 8h.01M17 12h.01"/>',
  external: '<path d="M6 18 18 6M7 6h11v11"/>',
  monitor: '<rect x="2" y="4" width="20" height="14" rx="2"/><path d="M12 18v3m-5 0h10"/>',
  minus: '<path d="M5 12h14"/>',
  lock: '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 1 1 8 0v3m-4 4v3"/>',
})

function prefGroup(title, html) {
  return `<section class="pref-group"><h3>${escapeText(title)}</h3>${html}</section>`
}
function prefRow(title, controlHtml, description = '', hint = '') {
  const help = hint ? infoTip(tr(`${title}说明`, `About ${title}`), hint) : ''
  return `<div class="pref-row">
    <div class="pref-label">
      <div class="flex"><strong>${escapeText(title)}</strong>${help}</div>
      ${description ? `<small>${escapeText(description)}</small>` : ''}
    </div>
    ${controlHtml}
  </div>`
}
function prefSelect(id, label, value, options) {
  return `<span class="pref-select"><select id="${id}" aria-label="${escapeText(label)}">${options.map(([key, name]) => `<option value="${escapeText(key)}" ${String(key) === String(value) ? 'selected' : ''}>${escapeText(name)}</option>`).join('')}</select>${icon('down', 'small')}</span>`
}
function prefSwitch(id, label, on, description = '') {
  const detail = description ? `aria-description="${escapeText(description)}"` : ''
  return `<input class="pref-switch" type="checkbox" role="switch" aria-label="${escapeText(label)}" ${detail} id="${id}" ${on ? 'checked' : ''}>`
}
function prefError(error = '') {
  $('#prefs-error').hidden = !error
  $('#prefs-error').textContent = String(error)
}
function bindPreference(id, handler, event = 'click') {
  const target = $('#' + id)
  if (!target) return
  target.addEventListener(event, async (e) => {
    prefError()
    try {
      await handler(target, e)
    } catch (error) {
      prefError(error)
    }
  })
}

function settings(page = 'general') {
  clearDraftHelp()
  closeComposerPanel(false)
  if (!settingsPage) {
    previousScroll = flow.scrollTop
    followOutput = !!active?.live && nearBottom()
    previouslyFolded = app.classList.contains('folded')
    sidebarDismiss()
    app.classList.remove('folded')
    app.classList.add('configuring')
    $('#prefs-nav').hidden = $('#prefs').hidden = false
    prefConfig = null
  }
  closeMenu()
  settingsPage = page
  $('#prefs').scrollTop = 0
  paintWinter(page)
  renderSettings()
  $('#prefs-title').focus({ preventScroll: true })
}
function closeSettings() {
  if (prefsOperation?.writing) return
  settingsPage = null
  app.classList.remove('configuring')
  app.classList.toggle('folded', previouslyFolded)
  $('#prefs-nav').hidden = $('#prefs').hidden = true
  $('#prefs-content').replaceChildren()
  refreshUsage()
  paintWinter()
  sizeInput()
  if (active?.live) renderThread()
  flow.scrollTop = followOutput ? flow.scrollHeight : previousScroll
  feedBottom()
  if (active) input.focus({ preventScroll: true })
  refreshDraftHelp()
}
function renderSettings() {
  if (!settingsPage) return
  const page = settingsPage
  const back = tr('返回工作区', 'Back to workspace')
  $('#prefs-nav').setAttribute('aria-label', tr('设置', 'Settings'))
  $('#prefs-nav').innerHTML = `<button id="prefs-back">${icon('back')}${back}</button>
    ${Object.entries(pages)
      .map(
        ([key, [zh, en, glyph]]) =>
          `<button data-page="${key}" aria-current="${key === page ? 'page' : 'false'}">${icon(glyph)}${tr(zh, en)}</button>`,
      )
      .join('')}`
  $('#prefs-back').onclick = closeSettings
  $('#prefs-nav')
    .querySelectorAll('[data-page]')
    .forEach((b) => (b.onclick = () => settings(b.dataset.page)))
  $('#prefs-close').title = $('#prefs-close').ariaLabel = back + ' (Esc)'
  $('#prefs-close').onclick = closeSettings
  $('#prefs-title').textContent = tr(...pages[page])
  const content = $('#prefs-content')
  prefError()
  if (page === 'general') return generalPage(content)
  if (page === 'features') return featuresPage(content)
  if (page === 'appearance') return appearancePage(content)
  if (page === 'usage') return usagePage(content)
  if (page === 'about') return aboutPage(content)
  if (!prefConfig) {
    content.innerHTML = `<p class="pref-muted" role="status">${tr('正在读取设置…', 'Loading settings…')}</p>`
    if (!prefsOperation) readSettings()
    return
  }
  if (page === 'permissions') permissionsPage(content)
  if (page === 'models') {
    content.innerHTML = modelsPage(prefConfig)
    bindModels(prefConfig)
  }
}

// Settings requests never inherit a project's working directory or .env.
async function preferencesRequest(request, onEvent) {
  if (prefsOperation) throw new Error(tr('请等待当前操作结束。', 'Wait for the current operation to finish.'))
  const id = ++sequence
  const events = new Channel()
  events.onmessage = (event) => {
    if (prefsOperation?.id === id) onEvent?.(event)
  }
  prefsOperation = { id, writing: request.op === 'configure', login: request.setting === 'oauth' }
  $('#prefs-content').inert = prefsOperation.writing
  try {
    return await invoke('preferences', { id, request, events })
  } finally {
    prefsOperation = null
    if (closing) finishClose()
    $('#prefs-content').inert = false
    if (request.op === 'release' && !prefConfig && ['models', 'permissions'].includes(settingsPage))
      renderSettings()
  }
}
async function readSettings() {
  try {
    prefConfig = await preferencesRequest({ op: 'settings' })
    renderPermission(prefConfig.permission)
    if (['models', 'permissions'].includes(settingsPage)) renderSettings()
  } catch (error) {
    if (!['models', 'permissions'].includes(settingsPage)) return
    $('#prefs-content').replaceChildren()
    prefError(error)
  }
}
async function changeSetting(change, onEvent) {
  prefConfig = await preferencesRequest({ op: 'configure', ...change }, onEvent)
  for (const p of projects) p.permission = prefConfig.permission
  renderPermission(prefConfig.permission)
  if (change.setting === 'model') {
    const selected = settingsModels(prefConfig).find(
      (m) => m.provider === prefConfig.provider && m.model === prefConfig.model,
    )
    for (const p of projects) {
      if (!p.models) continue
      let m = p.models.find((m) => m.provider === prefConfig.provider && m.model === prefConfig.model)
      if (!m && selected) {
        m = { ...selected }
        p.models.unshift(m)
      }
      if (p.modelLocked || p.modelOverride) continue
      p.provider = prefConfig.provider
      p.model = prefConfig.model
      p.thinking = prefConfig.thinking
      if (m) m.thinking = p.thinking
    }
    if (project) renderModel()
    else refreshUsage(true)
  } else if (['login', 'oauth', 'logout', 'base_url'].includes(change.setting)) {
    for (const p of projects) {
      for (const m of p.models || []) {
        if (m.project_auth) continue
        const account = prefConfig.providers.find((a) => a.id === m.provider)
        if (account) {
          m.configured = account.configured
          m.method = account.method
        }
      }
    }
    refreshUsage(true)
  }
  renderSettings()
  return prefConfig
}
async function submitAuthCode(text) {
  if (prefsOperation?.login) await invoke('auth_code', { id: prefsOperation.id, text })
}
async function cancelLogin() {
  if (prefsOperation?.login) await invoke('cancel', { id: prefsOperation.id })
}

function trustedWorkspaces() {
  return JSON.parse(localStorage.getItem('trustedWorkspaces') || '[]')
}
function trustWorkspace(path) {
  const paths = new Set(trustedWorkspaces())
  paths.add(path)
  localStorage.setItem('trustedWorkspaces', JSON.stringify([...paths]))
}
function startupWorkspace() {
  const last = localStorage.getItem('restore') === 'on' && localStorage.getItem('lastWorkspace')
  const trusted = trustedWorkspaces()
  return [last, localStorage.getItem('defaultFolder')].find((path) => path && trusted.includes(path))
}
function generalPage(content) {
  const language = tr('界面语言', 'Language')
  const sendKey = tr('发送快捷键', 'Send shortcut')
  const restore = tr('启动时恢复上次工作区', 'Reopen the last workspace on startup')
  const trust = tr('开启后会自动信任打开的工作区。', 'Automatically trusts workspaces you open.')
  const notifications = tr('后台任务通知', 'Background notifications')
  const folder = localStorage.getItem('defaultFolder')
  const path = folder ? escapeText(folder) : tr('选择文件夹', 'Choose folder')
  const choose = folder ? tr('更改默认工作目录', 'Change default folder') + ' · ' + path : path
  const ctrl = /Mac/.test(navigator.platform) ? '⌘' : 'Ctrl'
  content.innerHTML =
    prefRow(
      language,
      prefSelect('pref-lang', language, tr('zh', 'en'), [
        ['zh', '简体中文'],
        ['en', 'English'],
      ]),
    ) +
    prefRow(
      sendKey,
      prefSelect('send-key', sendKey, useModifiedEnter() ? 'mod' : 'enter', [
        ['enter', 'Enter'],
        ['mod', ctrl + ' + Enter'],
      ]),
      '',
      tr('Shift + Enter 始终换行。', 'Shift + Enter always starts a new line.'),
    ) +
    prefRow(
      restore,
      prefSwitch('restore-last', restore, localStorage.getItem('restore') === 'on', trust),
      trust,
      tr('启动时优先打开上次使用的受信任目录。', 'The last trusted folder takes priority over the default folder.'),
    ) +
    prefRow(
      tr('默认工作目录', 'Default folder'),
      `<div class="folder-actions flex">
        <button class="pref-button" id="default-folder" aria-label="${choose}">${icon('folder', 'small')}<span class="ellipsis">${path}</span></button>
        ${folder ? `<button class="icon" id="clear-folder" aria-label="${tr('清除默认目录', 'Clear default folder')}">${icon('close', 'small')}</button>` : ''}
      </div>`,
    ) +
    prefRow(
      notifications,
      prefSwitch('notify-tasks', notifications, localStorage.getItem('notifications') === 'on'),
      '',
      tr(
        '窗口在后台时，任务完成或需要确认会发出系统通知。',
        'Show system notifications when a task finishes or needs approval while the window is in the background.',
      ),
    )
  bindPreference(
    'notify-tasks',
    (el) => localStorage.setItem('notifications', el.checked ? 'on' : 'off'),
    'change',
  )
  bindPreference(
    'pref-lang',
    (el) => {
      localStorage.setItem('language', el.value)
      applyChatLanguage()
      tone()
      renderSettings()
      $('#pref-lang').focus()
    },
    'change',
  )
  bindPreference(
    'send-key',
    (el) => {
      localStorage.setItem('sendKey', el.value)
      controls()
    },
    'change',
  )
  bindPreference(
    'restore-last',
    (el) => {
      localStorage.setItem('restore', el.checked ? 'on' : 'off')
      if (el.checked && project) trustWorkspace(project.path)
    },
    'change',
  )
  bindPreference('default-folder', async () => {
    const path = await invoke('select_workspace')
    if (path) {
      localStorage.setItem('defaultFolder', path)
      trustWorkspace(path)
      renderSettings()
      $('#default-folder')?.focus()
    }
  })
  bindPreference('clear-folder', () => {
    localStorage.removeItem('defaultFolder')
    renderSettings()
    $('#default-folder').focus()
  })
}

// These switches control automatic desktop behavior. Explicit actions stay
// available, and enabling a terminal preference never authorizes a desktop call.
const featureDefaults = {
  prediction: false, spelling: false,
  paths: true, commands: true, issues: true,
}
function featureEnabled(key) {
  const value = localStorage.getItem('feature.' + key)
  return value === null ? featureDefaults[key] : value === 'on'
}
function featuresPage(content) {
  const row = (key, title, description) => prefRow(
    title, prefSwitch('feature-' + key, title, featureEnabled(key), description), description,
  )
  content.innerHTML = prefGroup(tr('编辑辅助', 'Writing assistance'),
    row('prediction', tr('输入预测', 'Input prediction'),
      tr('回复结束后，模型预测下一条消息。按 Tab 填入灰色文字。', 'After a reply, the model predicts your next message. Press Tab to accept the gray text.')) +
    row('spelling', tr('英文拼写检查', 'English spell check'),
      tr('暂停输入时在本机检查拼写，点选建议才替换。', 'Check English locally as you pause. Select a suggestion to replace a word.'))
  ) + prefGroup(tr('输入补全', 'Completions'),
    row('paths', tr('文件与路径', 'Files and paths'),
      tr('输入 @ 引用项目文件，或在本地命令中补全路径。', 'Suggest project files after @ and paths in local commands.')) +
    row('commands', tr('命令与技能', 'Commands and skills'),
      tr('输入 / 时显示可用的操作和技能。', 'Show actions and skills as you type /.')) +
    row('issues', tr('GitHub 议题', 'GitHub issues'),
      tr('输入 # 和编号时显示候选。选中后用 gh 查询议题并填入草稿。', 'Suggest issues after # and a number. Selecting one uses gh to fetch details for the draft.'))
  )
  for (const key of Object.keys(featureDefaults)) {
    bindPreference('feature-' + key, (el) => {
      try {
        localStorage.setItem('feature.' + key, el.checked ? 'on' : 'off')
      } catch (error) {
        el.checked = !el.checked
        throw error
      }
    }, 'change')
  }
}

function applyAppearance() {
  const fonts = { system: 'var(--sans)', mono: 'var(--mono)', serif: 'Georgia, "Songti SC", SimSun, serif' }
  const root = document.documentElement
  root.style.setProperty('--chat-font', fonts[localStorage.getItem('font')] || fonts.system)
  root.style.setProperty('--chat-size', (Number(localStorage.getItem('textSize')) || 16) + 'px')
  $('.winter').hidden = localStorage.getItem('art') === 'off'
  const zoom = Number(localStorage.getItem('zoom')) || 100
  if (zoom !== 100) invoke('zoom', { percent: zoom }).catch(() => localStorage.removeItem('zoom'))
}
function appearancePage(content) {
  const theme = localStorage.getItem('tone') || 'light'
  const themes = [
    ['light', tr('浅色', 'Light'), 'sun'],
    ['night', tr('深色', 'Dark'), 'moon'],
    ['system', tr('跟随系统', 'System'), 'monitor'],
  ]
  const miniature = `<span class="mini"><i></i><b></b><i></i><i></i></span>`
  const themePicker = `<div class="themes">${themes
    .map(
      ([key, label, glyph]) => `<button data-theme="${key}" aria-pressed="${theme === key}">
      <span class="mini-window">${miniature}${key === 'system' ? miniature : ''}</span>
      <span class="flex">${icon(glyph, 'small')}${label}${theme === key ? icon('check', 'small') : ''}</span></button>`,
    )
    .join('')}</div>`
  const font = tr('对话字体', 'Chat font')
  const illustration = tr('侧栏像素画', 'Sidebar artwork')
  const zoom = tr('界面缩放', 'Interface zoom')
  const size = Number(localStorage.getItem('textSize')) || 16
  const stepper = `<div class="pref-stepper flex"><button id="smaller" aria-label="${tr('减小字号', 'Decrease text size')}" ${size <= 13 ? 'disabled' : ''}>${icon('minus', 'small')}</button>
    <span>${size} px</span><button id="larger" aria-label="${tr('增大字号', 'Increase text size')}" ${size >= 22 ? 'disabled' : ''}>${icon('plus', 'small')}</button></div>`
  const preview = `<div class="sample-chat flex" aria-hidden="true">${mark}<span>${tr('对话预览', 'Chat preview')} · Aa Bb 0123</span></div>`
  content.innerHTML =
    prefGroup(tr('主题', 'Theme'), themePicker) +
    prefGroup(
      tr('对话', 'Conversation'),
      preview +
        prefRow(
          font,
          prefSelect('chat-font', font, localStorage.getItem('font') || 'system', [
            ['system', tr('系统默认', 'System default')],
            ['serif', tr('衬线体', 'Serif')],
            ['mono', tr('等宽字体', 'Monospace')],
          ]),
        ) +
        prefRow(tr('对话字号', 'Text size'), stepper),
    ) +
    prefGroup(
      tr('界面', 'Interface'),
      prefRow(
        zoom,
        prefSelect(
          'pref-zoom',
          zoom,
          localStorage.getItem('zoom') || 100,
          [90, 100, 110, 120].map((n) => [n, n + '%']),
        ),
      ) + prefRow(illustration, prefSwitch('pref-art', illustration, !$('.winter').hidden)),
    )
  content.querySelectorAll('[data-theme]').forEach(
    (b) =>
      (b.onclick = () => {
        tone(b.dataset.theme)
        renderSettings()
        content.querySelector('[aria-pressed=true]').focus({ preventScroll: true })
      }),
  )
  bindPreference(
    'chat-font',
    (el) => {
      localStorage.setItem('font', el.value)
      applyAppearance()
    },
    'change',
  )
  for (const [key, delta] of [
    ['smaller', -1],
    ['larger', 1],
  ])
    bindPreference(key, () => {
      localStorage.setItem('textSize', size + delta)
      applyAppearance()
      renderSettings()
      const button = $('#' + key)
      const target = button.disabled ? $('.pref-stepper button:enabled') : button
      target.focus({ preventScroll: true })
    })
  bindPreference(
    'pref-zoom',
    async (el) => {
      try {
        await invoke('zoom', { percent: Number(el.value) })
        localStorage.setItem('zoom', el.value)
      } catch (error) {
        el.value = localStorage.getItem('zoom') || '100'
        throw error
      }
    },
    'change',
  )
  bindPreference(
    'pref-art',
    (el) => {
      localStorage.setItem('art', el.checked ? 'on' : 'off')
      $('.winter').hidden = !el.checked
    },
    'change',
  )
}

function permissionsPage(content) {
  const modes = [
    [
      'default',
      tr('默认权限', 'Default'),
      tr(
        '只读检查直接运行，写入文件和其他命令先询问。',
        'Run read-only checks directly. Ask before file changes and other commands.',
      ),
    ],
    [
      'auto-review',
      tr('自动审核', 'Auto-review'),
      tr(
        '普通项目文件可直接读写，其他命令和受保护文件由模型审核。',
        'Allow ordinary file changes. The model reviews other commands and protected paths.',
      ),
    ],
    [
      'full-access',
      tr('完全访问', 'Full access'),
      tr('跳过工具审批，命令直接在本机执行。', 'Skip approvals and run commands directly on this computer.'),
    ],
  ]
  const rows = modes
    .map(
      ([mode, label, desc]) =>
        `<button class="pref-row pref-mode" data-mode="${mode}" aria-pressed="${mode === prefConfig.permission}"><span class="pref-label"><strong>${label}</strong><small>${desc}</small></span><span class="radio"></span></button>`,
    )
    .join('')
  const trusted = trustedWorkspaces()
  const defaultFolder = localStorage.getItem('defaultFolder')
  const remove = tr('移除信任', 'Remove trust')
  const retained = tr('移除信任会保留文件和会话。', 'Removing trust keeps files and chats.')
  const cleared = tr('若为默认目录，还会清除启动目录设置。', ' For the default folder, this also clears the startup folder setting.')
  const consequence = retained + (trusted.includes(defaultFolder) ? cleared : '')
  const pathRows = trusted
    .map(
      (path, i) => `<div class="trusted-path flex">${icon('folder')}<span class="ellipsis" title="${escapeText(path)}">${escapeText(path)}</span>
      ${path === defaultFolder ? `<small>${tr('默认', 'Default')}</small>` : ''}
      <button class="pref-button" data-forget="${i}" aria-label="${remove} · ${escapeText(path)}"
        aria-description="${path === defaultFolder ? consequence : retained}">${remove}</button></div>`,
    )
    .join('')
  const addFolder = `<button class="pref-button" id="trust-folder">${icon('folderPlus', 'small')}${tr('添加目录', 'Add folder')}</button>`
  content.innerHTML =
    prefGroup(
      tr('工具权限', 'Tool permissions'),
      rows +
        `<p class="pref-muted">${tr('与终端共用。切换模式不会批准待处理的操作。', 'Shared with the CLI. Changing modes does not approve pending requests.')}</p>`,
    ) +
    prefGroup(
      tr('工作区信任', 'Workspace trust'),
      prefRow(tr('允许自动打开的目录', 'Folders allowed at startup'), addFolder, trusted.length ? consequence : '') + pathRows,
    )
  const change = async (permission) => {
    try {
      await changeSetting({ setting: 'permission', permission })
      $('.pref-mode[aria-pressed=true]')?.focus()
    } catch (error) {
      prefError(error)
    }
  }
  content.querySelectorAll('.pref-mode').forEach(
    (b) =>
      (b.onclick = () => {
        const mode = b.dataset.mode
        if (mode === prefConfig.permission) return
        if (mode !== 'full-access') return change(mode)
        modal(
          tr('启用完全访问？', 'Enable full access?'),
          `<p>${tr('桌面端和终端将跳过审批，工具可以直接修改文件、执行命令。', 'The desktop app and CLI will allow tools to edit files and run commands without approval.')}</p>
      <div class="flex confirm-actions"><button class="pref-button" id="cancel-mode">${tr('取消', 'Cancel')}</button><button class="danger" id="confirm-mode">${tr('启用完全访问', 'Enable full access')}</button></div>`,
        )
        $('#cancel-mode').onclick = () => dialog.close()
        $('#confirm-mode').onclick = () => {
          dialog.close()
          change(mode)
        }
      }),
  )
  bindPreference('trust-folder', async () => {
    const path = await invoke('select_workspace')
    if (path) {
      trustWorkspace(path)
      renderSettings()
      $('#trust-folder')?.focus()
    }
  })
  content.querySelectorAll('[data-forget]').forEach(
    (button) =>
      (button.onclick = () => {
        const path = trusted[button.dataset.forget]
        localStorage.setItem('trustedWorkspaces', JSON.stringify(trusted.filter((p) => p !== path)))
        if (path === defaultFolder) localStorage.removeItem('defaultFolder')
        renderSettings()
        $('#trust-folder').focus()
      }),
  )
}

function aboutPage(content) {
  const auto = signedUpdates
    ? tr('自动下载更新', 'Download updates automatically')
    : tr('自动检查更新', 'Automatically check for updates')
  const links = [
    ['repo', tr('GitHub 仓库', 'GitHub repository')],
    ['issues', tr('反馈问题', 'Report an issue')],
    ['releases', tr('版本记录', 'Release notes')],
    ['licenses', tr('开源许可', 'Open source licenses')],
  ]
  content.innerHTML =
    `<div class="pref-group">
      <div class="about-brand flex">${mark}<div><strong>Penhin Code</strong><p>${tr('桌面端', 'Desktop')} ${escapeText(desktopVersion)}</p></div>
        <button class="pref-button" id="check-release">${tr('检查更新', 'Check for updates')}</button>
      </div>
      <p class="pref-muted" id="release-status" role="status" hidden></p>
      ${prefRow(
        auto,
        prefSwitch('auto-check', auto, autoCheckEnabled()),
        signedUpdates
          ? tr('点击更新图标安装并重启。', 'Select the update icon to install and restart.')
          : tr('新版需从「版本记录」手动下载。', 'Download updates manually from Release notes.'),
      )}
    </div>` +
    prefGroup(
      tr('支持与信息', 'Support and information'),
      links
        .map(
          ([key, label]) =>
            `<button class="pref-row about-link" id="about-${key}">${label}${icon(key === 'licenses' ? 'right' : 'external')}</button>`,
        )
        .join(''),
    )
  for (const [key] of links) {
    bindPreference('about-' + key, async () => {
      if (key !== 'licenses') return invoke('open_project_page', { page: key })
      const text = await invoke('licenses')
      modal(tr('开源许可', 'Open source licenses'), `<pre class="license-text">${escapeText(text)}</pre>`)
    })
  }
  bindUpdates()
}

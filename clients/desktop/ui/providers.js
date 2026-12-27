function accountStatus(p) {
  if (!p.configured) return tr('未登录', 'Not signed in')
  if (p.expired) return tr('凭据已过期', 'Expired')
  if (p.source === 'environment') return tr('环境变量', 'Environment')
  return p.method === 'oauth' ? tr('网页登录', 'OAuth') : tr('API 密钥', 'API key')
}

function accountRow(p) {
  const logo = {
    anthropic: 'anthropic',
    openai: 'openai',
    'openai-codex': 'codex-color',
    gemini: 'gemini-color',
    deepseek: 'deepseek-color',
  }[p.id]
  const mark = logo
    ? `<img src="providers/${logo}.svg" alt="" class="${logo.endsWith('-color') ? '' : 'monochrome'}">`
    : icon('box')
  return `<button class="pref-row account-row" data-provider="${escapeText(p.id)}">
    ${mark}<strong class="ellipsis">${escapeText(p.name)}</strong><span class="spacer"></span>
    <small>${p.configured && !p.expired ? icon('check', 'small') : ''}${accountStatus(p)}</small>
    ${icon('right', 'small')}
  </button>`
}

// Keep the exact ID for requests, including IDs entered for custom gateways.
function modelLabel({ model, label }) {
  if (label) return label
  const words = (s) => s.replaceAll('-', ' ').replace(/\b[a-z]/g, (c) => c.toUpperCase())
  if (/^gpt-\d/.test(model)) return 'GPT-' + words(model.slice(4))
  if (/^deepseek-/.test(model)) return 'D' + model.slice(1)
  if (/^claude-/.test(model)) return words(model.replace(/-(\d+)-(\d+)$/, '-$1.$2'))
  if (/^gemini-/.test(model)) return words(model)
  return model
}

function thinkingLabel(level) {
  const labels = {
    off: tr('关闭', 'Off'),
    minimal: tr('最低', 'Minimal'),
    low: tr('低', 'Low'),
    medium: tr('中', 'Medium'),
    high: tr('高', 'High'),
    xhigh: tr('极高', 'Extra high'),
    max: tr('最高', 'Max'),
    ultra: tr('超高', 'Ultra'),
    between_tools: tr('工具调用之间', 'Between tools'),
  }
  return labels[level] || level
}

// One row per model. Only ask about billing when multiple accounts can run it.
function modelChoices(models) {
  const choices = new Map()
  for (const m of models) {
    if (m.configured === false) continue
    if (!choices.has(m.model)) choices.set(m.model, [])
    choices.get(m.model).push(m)
  }
  return choices
}

function accountLabel(m, choices) {
  const method = m.method === 'oauth' ? tr('订阅', 'Subscription') : 'API'
  if (choices.some((other) => other !== m && other.method === m.method))
    return method + ' · ' + (m.account || m.provider)
  return method
}

function settingsModels(config) {
  return config.providers.flatMap((p) =>
    p.models.map((m) => ({
      ...m,
      provider: p.id,
      account: p.name,
      configured: p.configured,
      method: p.method,
    })),
  )
}

function modelsPage(config) {
  const { providers, model, model_locked: locked } = config
  const current = providers.find((p) => p.id === config.provider)
  const profile = current?.models.find((m) => m.model === model)
  const choices = modelChoices(settingsModels(config))
  const accounts = choices.get(model) || []
  const options = Array.from(choices, ([id, [m]]) => [id, modelLabel(m)])
  if (profile && !accounts.length) options.unshift([model, modelLabel(profile)])
  const label = tr('模型', 'Model')
  const signedIn = providers.some((p) => p.configured)
  if (signedIn) options.push(['', tr('自定义模型 ID…', 'Custom model ID…')])
  const select = `<span class="pref-select"><select id="default-model" aria-label="${label}" ${locked || !signedIn ? 'disabled' : ''}>
    <option disabled ${profile ? '' : 'selected'}>${tr('选择模型', 'Choose a model')}</option>
    ${options.map(([id, name]) => `<option value="${escapeText(id)}" ${id && id === model ? 'selected' : ''}>${escapeText(name)}</option>`).join('')}
  </select>${icon('down', 'small')}</span>`
  const description = [
    profile && (!current.configured || current.expired) && accountStatus(current),
    !profile && !signedIn && tr('请先登录服务商', 'Sign in to a provider first'),
    locked && tr('由环境变量指定', 'Set by environment variables'),
  ]
    .filter(Boolean)
    .join(' · ')
  let rows = prefRow(label, select, description)
  if (accounts.length > 1 || (accounts.length && !current?.configured)) {
    const source = tr('使用方式', 'Access')
    const methods = accounts.map((m) => [m.provider, accountLabel(m, accounts)])
    if (!current?.configured) methods.unshift([config.provider, tr('未登录', 'Not signed in')])
    rows += prefRow(source, prefSelect('default-method', source, config.provider, methods))
  }
  if (profile?.levels?.length) {
    const effort = tr('推理强度', 'Reasoning effort')
    const options = profile.levels.map((key) => [key, thinkingLabel(key)])
    rows += prefRow(effort, prefSelect('default-thinking', effort, config.thinking, options))
  }
  return (
    prefGroup(tr('默认模型', 'Default model'), rows) +
    prefGroup(tr('服务商账号', 'Provider accounts'), providers.map(accountRow).join(''))
  )
}

function bindModels(config) {
  const model = $('#default-model')
  const thinking = $('#default-thinking')
  const method = $('#default-method')
  const provider = (id) => config.providers.find((p) => p.id === id)
  for (const row of document.querySelectorAll('#prefs-content .account-row')) {
    row.onclick = () => manageAccount(config, provider(row.dataset.provider))
  }
  if (config.model_locked) {
    if (thinking) thinking.disabled = true
    if (method) method.disabled = true
    return
  }
  const original = model.selectedIndex
  async function setDefault(change) {
    prefError()
    model.disabled = true
    if (thinking) thinking.disabled = true
    if (method) method.disabled = true
    try {
      await changeSetting({ setting: 'model', ...change })
    } catch (e) {
      prefError(e.message || e)
      model.selectedIndex = original
      model.disabled = false
      if (method) {
        method.value = config.provider
        method.disabled = false
      }
      if (thinking) {
        thinking.value = config.thinking
        thinking.disabled = false
      }
    }
  }
  model.onchange = () => {
    if (model.value) {
      const accounts = modelChoices(settingsModels(config)).get(model.value)
      if (!accounts) return
      const use = (m) => setDefault({ provider: m.provider, model: m.model })
      const selected = accounts.find((m) => m.provider === config.provider)
      if (selected || accounts.length === 1) return use(selected || accounts[0])
      // Switching from an unrelated model must not silently start billing the API account.
      model.selectedIndex = original
      modal(escapeText(modelLabel(accounts[0])), '')
      for (const account of accounts) {
        const button = document.createElement('button')
        button.className = 'item'
        button.textContent = accountLabel(account, accounts)
        button.onclick = () => {
          dialog.close()
          use(account)
        }
        dialog.append(button)
      }
      return
    }
    model.selectedIndex = original
    const label = tr('自定义模型 ID', 'Custom model ID')
    const account = tr('服务商账号', 'Provider account')
    const available = config.providers.filter((p) => p.configured).map((p) => [p.id, p.name])
    modal(
      label,
      `<form id="custom-model">
      ${prefRow(account, prefSelect('custom-account', account, config.provider, available))}
      <input required aria-label="${label}" placeholder="${label}" autocomplete="off" spellcheck="false">
      <button class="confirm">${tr('使用此模型', 'Use model')}</button></form>`,
    )
    $('#custom-model').onsubmit = (e) => {
      e.preventDefault()
      const id = $('#custom-model input').value.trim()
      if (!id) return
      dialog.close()
      setDefault({ provider: $('#custom-account').value, model: id })
    }
  }
  if (method) method.onchange = () => setDefault({ provider: method.value, model: config.model })
  if (thinking)
    thinking.onchange = () =>
      setDefault({ provider: config.provider, model: config.model, thinking: thinking.value })
}

function manageAccount(config, p) {
  const api = p.methods.includes('api_key')
  const oauth = p.methods.includes('oauth')
  const needsFile = config.backend === 'file' || !config.store_available
  const endpointLocked = p.base_url_locked || (p.method === 'oauth' && !p.base_url_invalid)
  const invalidUrl = tr(
    '当前地址无效，登录前请修正或清除。',
    'Fix or clear the invalid URL before signing in.',
  )
  const storage = !config.store_available
    ? tr('凭据存储不可用', 'Credential storage unavailable')
    : config.backend === 'file'
      ? tr('明文文件存储', 'Plain text storage')
      : tr('系统密钥环', 'System keyring')
  const endpointHint = p.base_url_locked
    ? tr('当前地址为只读。', 'This address is read-only.')
    : p.method === 'oauth'
      ? tr('网页登录仅支持默认地址。', 'Browser sign-in requires the default address.')
      : tr(
          '密钥会发送到此地址，仅填写可信地址。留空可恢复默认。',
          'Keys are sent to this address. Use a trusted URL or leave blank to restore the default.',
        )
  const keyLabel = tr('API 密钥', 'API key')
  const save = tr('保存', 'Save')
  modal(
    escapeText(p.name),
    `<div id="account">
    <fieldset>
      <div class="flex">
        <span class="note">${accountStatus(p)} · ${storage}</span><span class="spacer"></span>
        ${p.source === 'store' ? `<button id="logout">${tr('退出登录', 'Sign out')}</button>` : ''}
      </div>
      ${p.source === 'environment' ? `<p class="note">${tr('移除相应的环境变量即可退出登录。', 'Remove the environment variable to sign out.')}</p>` : ''}
      ${p.base_url_invalid ? `<p class="account-error">${invalidUrl}</p>` : ''}
      ${
        oauth
          ? `<button class="pref-button" id="browser-login" ${p.base_url || p.base_url_invalid ? 'disabled' : ''}>
        ${tr('在浏览器中登录', 'Sign in with browser')}</button>
        ${p.base_url ? `<p class="note">${tr('请先恢复默认地址。', 'Restore the default URL first.')}</p>` : ''}`
          : ''
      }
      ${
        api
          ? `<form id="key-form" autocomplete="off">
        <label for="new-key">${keyLabel}</label><div class="flex">
          <input id="new-key" required type="password" autocomplete="new-password" spellcheck="false" placeholder="${tr('输入新密钥', 'Enter a new key')}">
          <button class="confirm">${save}</button></div></form>`
          : ''
      }
      ${
        needsFile
          ? `<label class="file-consent"><input type="checkbox" id="use-file">
        ${tr('我同意将凭据明文保存在 ~/.penhin/auth.json，并将文件设为所有服务商的凭据存储。', 'I agree to store credentials as plain text in ~/.penhin/auth.json and use file storage for all providers.')}
      </label>`
          : ''
      }
      ${
        p.supports_base_url
          ? `<form id="url-form" autocomplete="off">
        <label for="base-url">Base URL</label><div class="flex">
          <input id="base-url" type="url" placeholder="${p.base_url_invalid ? tr('无效地址', 'Invalid URL') : tr('默认地址', 'Default URL')}" spellcheck="false" ${endpointLocked ? 'disabled' : ''}>
          ${endpointLocked ? '' : `<button class="pref-button">${save}</button>`}
        </div><p class="note">${endpointHint}</p></form>`
          : ''
      }
    </fieldset>
    <div id="oauth-progress" hidden></div>
    <p class="account-error" role="alert"></p>
  </div>`,
  )
  const account = $('#account')
  const fields = account.querySelector('fieldset')
  const progress = $('#oauth-progress')
  const error = account.querySelector('[role=alert]')
  const endpoint = $('#base-url')
  const key = $('#new-key')
  const consent = $('#use-file')
  if (endpoint) endpoint.value = p.base_url
  if (p.base_url_invalid) {
    if (api)
      $('#key-form')
        .querySelectorAll('input,button')
        .forEach((el) => (el.disabled = true))
    endpoint?.focus()
  } else if (!api) $('#browser-login')?.focus()
  let authorizing = false
  dialog.addEventListener(
    'close',
    () => {
      if (authorizing) cancelLogin().catch((e) => notify(e.message || e))
      account.querySelectorAll('input').forEach((el) => (el.value = ''))
      account.remove()
    },
    { once: true },
  )

  async function saveAccount(change) {
    if (fields.disabled) return
    if (change.setting === 'login' || change.setting === 'oauth') {
      if (p.base_url_invalid) return
      if (endpoint && endpoint.value.trim() !== p.base_url) {
        error.textContent = tr('请先单独保存地址。', 'Save the URL separately before signing in.')
        return
      }
      if (consent?.checked) change.backend = 'file'
      else if (needsFile) {
        error.textContent = tr(
          '请先确认同意明文保存凭据。',
          'File storage requires your consent to save credentials as plain text.',
        )
        return
      }
    }
    if (key) key.value = ''
    fields.disabled = true
    error.textContent = ''
    authorizing = change.setting === 'oauth'
    if (authorizing) {
      fields.hidden = true
      progress.hidden = false
      progress.textContent = tr('正在打开浏览器…', 'Opening browser…')
    }
    try {
      await changeSetting({ provider: p.id, ...change }, (event) => {
        if (event.type === 'auth_url' && authorizing && account.isConnected && dialog.open)
          showBrowserLogin(progress, event.url, error)
      })
      if (account.isConnected) dialog.close()
    } catch (e) {
      const message = String(e.message || e)
      error.textContent =
        change.api_key && message.includes(change.api_key)
          ? tr('未能保存密钥，请重试。', 'Could not save the key. Try again.')
          : message
    } finally {
      authorizing = false
      fields.disabled = false
      fields.hidden = false
      progress.hidden = true
      progress.replaceChildren()
    }
  }
  if (api)
    $('#key-form').onsubmit = (e) => {
      e.preventDefault()
      if (key.value.trim()) saveAccount({ setting: 'login', api_key: key.value.trim() })
    }
  if (oauth) $('#browser-login').onclick = () => saveAccount({ setting: 'oauth' })
  if (endpoint)
    $('#url-form').onsubmit = (e) => {
      e.preventDefault()
      if (!endpointLocked) saveAccount({ setting: 'base_url', base_url: endpoint.value.trim() })
    }
  const logout = $('#logout')
  if (logout)
    logout.onclick = () => {
      logout.textContent = tr('确认移除已保存的凭据', 'Remove saved credentials')
      logout.onclick = () => saveAccount({ setting: 'logout' })
    }
}

function showBrowserLogin(progress, url, error) {
  const code = tr('授权码或回调地址', 'Authorization code or callback URL')
  progress.innerHTML = `<p>${tr('请在浏览器中完成登录。关闭此窗口可取消登录。', 'Finish signing in in your browser. Close this window to cancel.')}</p>
    <button class="pref-button" id="copy-login">${icon('copy', 'small')}${tr('复制登录地址', 'Copy sign-in link')}</button>
    <form autocomplete="off">
      <label for="auth-code">${tr('浏览器没有自动返回时，可手动提交', 'If the browser does not return automatically')}</label>
      <div class="flex"><input id="auth-code" type="password" autocomplete="off" required placeholder="${code}" aria-label="${code}">
      <button class="confirm">${tr('提交', 'Submit')}</button></div>
    </form>`
  const copyLink = $('#copy-login')
  copyLink.onclick = async () => {
    try {
      await navigator.clipboard.writeText(url)
      copyLink.textContent = tr('已复制', 'Copied')
    } catch {
      error.textContent = tr('无法写入剪贴板，请检查权限。', 'Unable to copy. Check clipboard permissions.')
    }
  }
  const form = progress.querySelector('form')
  const input = $('#auth-code')
  form.onsubmit = async (e) => {
    e.preventDefault()
    const value = input.value.trim()
    if (!value || input.disabled) return
    input.value = ''
    input.disabled = true
    form.querySelector('button').disabled = true
    try {
      await submitAuthCode(value)
      form.textContent = tr('正在验证…', 'Verifying…')
    } catch (e) {
      error.textContent = tr('未能提交授权码，请重试。', 'Could not send the authorization code. Try again.')
      input.disabled = false
      form.querySelector('button').disabled = false
    }
  }
}

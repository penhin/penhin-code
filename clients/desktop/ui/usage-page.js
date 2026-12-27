// Account limits are live provider data. The charts only reflect calls made by this desktop.
let usageDays = 7
let historyScope = 'project'
let historyRequest = 0
const usageNumber = (value) => value.toLocaleString(document.documentElement.lang)

function usagePage(content) {
  const scope = tr('统计范围', 'Scope')
  const refresh = tr('刷新用量', 'Refresh usage')
  content.innerHTML = `<div class="usage-sheet">
    <section class="usage-account">
      <div class="flex usage-heading">
        <span id="usage-name" class="ellipsis"></span>
        <span id="usage-plan" hidden></span>
        <span class="spacer"></span>
        <button class="icon" id="refresh-usage" aria-label="${refresh}" title="${refresh}">${icon('refresh')}</button>
        <button id="usage-link" hidden></button>
      </div>
      <div id="account-limits" aria-live="polite"></div>
    </section>
    <section>
      <div class="usage-heading flex">
        <h3>${tr('桌面端用量', 'Desktop usage')}</h3>
        <span class="spacer"></span>
        ${
          project
            ? prefSelect('usage-scope', scope, historyScope, [
                ['project', project.name],
                ['all', tr('全部工作区', 'All workspaces')],
              ])
            : ''
        }
        <div class="usage-range flex" role="group" aria-label="${tr('日期范围', 'Date range')}">
          ${[7, 30].map((n) => `<button data-days="${n}" aria-pressed="${n === usageDays}">${tr(`近 ${n} 天`, `${n} days`)}</button>`).join('')}
        </div>
      </div>
      <div id="usage-history"></div>
    </section>
  </div>`
  $('#refresh-usage').onclick = () => {
    refreshUsage(false, true)
    refreshHistory()
  }
  if (project)
    $('#usage-scope').onchange = (e) => {
      historyScope = e.target.value
      refreshHistory()
    }
  const container = $('#usage-history')
  const tabs = content.querySelectorAll('[data-days]')
  for (const tab of tabs)
    tab.onclick = () => {
      usageDays = Number(tab.dataset.days)
      for (const item of tabs) item.setAttribute('aria-pressed', String(tab === item))
      if (container.rows) renderHistory(container)
    }
  refreshUsage()
  refreshHistory()
}

function renderAccountUsage(data) {
  const section = $('#account-limits')
  if (!section) return
  const name = project?.model ? modelLabel(project) : tr('当前账户', 'Current account')
  const title = $('#usage-name')
  title.title = title.textContent = name
  const source = $('#usage-plan')
  const subscription = data?.kind === 'subscription'
  source.hidden = !data || data.status === 'unconfigured'
  source.textContent = subscription
    ? tr(`${data.plan || ''} 订阅`, `${data.plan || ''} subscription`).trim()
    : 'API Key'
  const pending = !!usageCache.get(usageKey(project))?.pending
  $('#refresh-usage').disabled = pending
  const account = data?.provider || project?.provider
  const configure = !account || data?.custom || ['unconfigured', 'unauthorized'].includes(data?.status)
  const link = $('#usage-link')
  link.hidden = !data
  link.innerHTML = configure
    ? tr('模型设置', 'Model settings') + icon('right', 'small')
    : (subscription ? tr('管理订阅', 'Manage plan') : tr('查看账单', 'Billing')) + icon('external', 'small')
  link.onclick = () => {
    if (configure) return settings('models')
    const page = subscription && account === 'anthropic' ? 'claude' : account
    invoke('open_project_page', { page: 'usage-' + page }).catch(() =>
      notify(tr('无法打开用量页面', 'Unable to open usage page')),
    )
  }
  const detail = (label, value) =>
    `<div class="account-amount"><span>${label}</span><strong>${escapeText(value)}</strong></div>`
  let body = ''
  if (subscription) {
    for (const w of usageWindows(data)) {
      const remaining = Math.round((100 - w.used) * 100) / 100
      const reset =
        w.resets_at &&
        new Date(w.resets_at * 1000).toLocaleString(document.documentElement.lang, {
          month: 'short',
          day: 'numeric',
          hour: '2-digit',
          minute: '2-digit',
        })
      const label = windowLabel(w.minutes)
      body += `<div class="account-window">
        <div class="flex"><span>${label}</span><strong>${tr(`剩余 ${remaining}%`, `${remaining}% left`)}</strong></div>
        <progress aria-label="${label}" value="${remaining}" max="100"></progress>
        ${reset ? `<small>${tr(`${reset} 重置`, `Resets ${reset}`)}</small>` : ''}
      </div>`
    }
    if (data.unlimited || data.credits != null)
      body += detail(tr('剩余额度', 'Credits left'), data.unlimited ? tr('不限', 'Unlimited') : data.credits)
  } else {
    for (const balance of data?.balances || [])
      body += detail(tr('剩余金额', 'Balance'), balanceText(balance))
  }
  section.innerHTML = body || `<span class="pref-muted">${usageMessage(data)}</span>`
}

async function refreshHistory() {
  const target = $('#usage-history')
  if (!target) return
  const ticket = ++historyRequest
  const path = historyScope === 'project' ? project?.path || null : null
  if (target.scope !== path) {
    target.scope = path
    target.rows = null
    target.innerHTML = `<p class="pref-muted">${tr('正在读取记录…', 'Loading activity…')}</p>`
  }
  try {
    const { rows, provider_names } = await invoke('usage_history', { path })
    if (ticket !== historyRequest || !target.isConnected) return
    target.rows = rows
    target.providerNames = new Map(Object.entries(provider_names || {}))
    renderHistory(target)
  } catch {
    if (ticket !== historyRequest || !target.isConnected) return
    target.rows = null
    target.innerHTML = `<p class="pref-muted">${tr('未能读取本机记录，请刷新重试。', 'Unable to read local activity. Refresh to try again.')}</p>`
  }
}

function usageSeries(rows) {
  const blank = () => ({ input_tokens: 0, output_tokens: 0, cache_read_input_tokens: 0, requests: 0 })
  const totals = blank(),
    models = new Map(),
    days = new Map()
  const now = new Date()
  for (let offset = usageDays - 1; offset >= 0; offset--) {
    const date = new Date(now.getFullYear(), now.getMonth(), now.getDate() - offset)
    const month = String(date.getMonth() + 1).padStart(2, '0')
    const day = String(date.getDate()).padStart(2, '0')
    days.set(`${date.getFullYear()}-${month}-${day}`, { ...blank(), label: month + '/' + day })
  }
  for (const row of rows) {
    const day = days.get(row.day)
    if (!day) continue
    const key = JSON.stringify([row.provider, row.model])
    if (!models.has(key)) models.set(key, { ...blank(), model: row.model, provider: row.provider })
    for (const field of Object.keys(totals)) {
      const count = row[field] ?? 0
      totals[field] += count
      day[field] += count
      models.get(key)[field] += count
    }
  }
  const volume = (m) => m.input_tokens + m.output_tokens
  return {
    totals,
    days: [...days.values()],
    models: [...models.values()].sort((a, b) => volume(b) - volume(a)),
  }
}

function renderHistory(target) {
  const { totals, days, models } = usageSeries(target.rows)
  if (!totals.requests) {
    target.innerHTML = `<div class="usage-empty">${icon('usage')}
      <strong>${tr('这段时间暂无调用', 'No activity in this period')}</strong>
      <span>${tr('使用桌面端对话后，用量会按天显示在这里。', 'Activity appears here after you use the desktop app.')}</span></div>`
    return
  }
  const input = tr('输入', 'Input'),
    output = tr('输出', 'Output'),
    requests = tr('调用次数', 'Requests')
  const metrics = [
    [input + ' Token', 'input_tokens', 'in'],
    [output + ' Token', 'output_tokens', 'out'],
    [tr('缓存读取', 'Cache reads'), 'cache_read_input_tokens', ''],
    [requests, 'requests', ''],
  ]
  const modelNames = new Map()
  for (const m of models) modelNames.set(m.model, (modelNames.get(m.model) || 0) + 1)
  const historyLabel = (m) => {
    if (!m.provider || modelNames.get(m.model) === 1) return modelLabel(m)
    return modelLabel(m) + ' · ' + (target.providerNames.get(m.provider) || m.provider)
  }
  const peak = Math.max(1, ...days.map((d) => d.input_tokens + d.output_tokens))
  const unit = 10 ** Math.max(0, Math.floor(Math.log10(peak / 3)))
  const step = Math.ceil(peak / (3 * unit)) * unit
  const scale = new Intl.NumberFormat(document.documentElement.lang, {
    notation: 'compact',
    maximumFractionDigits: 1,
  })
  const labels = days.map((d, i) => (usageDays === 7 || i % 6 === 0 || i === days.length - 1 ? d.label : ''))
  target.innerHTML = `<div class="usage-totals">
    ${metrics.map(([label, key, kind]) => `<div><span class="metric-${kind}">${label}</span><strong>${usageNumber(totals[key])}</strong></div>`).join('')}
    </div>
    <div class="usage-chart">
    <div class="usage-axis" aria-hidden="true">${[3, 2, 1, 0].map((n) => `<span>${scale.format(n * step)}</span>`).join('')}</div>
    <div class="usage-bars" role="group" aria-label="${tr('每日 Token 用量', 'Daily tokens')}">
      ${days
        .map((day, i) => {
          const caption = `${day.label} · ${input} ${usageNumber(day.input_tokens)} · ${output} ${usageNumber(day.output_tokens)} · ${requests} ${usageNumber(day.requests)}`
          return `<div class="usage-day" tabindex="0" role="img" aria-label="${caption}"><span class="day-column"><i></i><b></b></span>
          <span class="day-label">${labels[i]}</span><span class="day-tip" aria-hidden="true">${caption}</span></div>`
        })
        .join('')}
    </div></div>
    <table class="usage-models">
      <thead><tr><th>${tr('模型', 'Model')}</th><th>${input} Token</th><th>${output} Token</th><th>${requests}</th></tr></thead>
      <tbody>${models
        .map(
          (m) => `<tr><th scope="row">${escapeText(historyLabel(m))}</th><td>${usageNumber(m.input_tokens)}</td>
        <td>${usageNumber(m.output_tokens)}</td><td>${usageNumber(m.requests)}</td></tr>`,
        )
        .join('')}</tbody>
    </table>`
  target.querySelectorAll('.day-column').forEach((bar, i) => {
    const d = days[i]
    bar.firstElementChild.style.height = (100 * d.output_tokens) / (3 * step) + '%'
    bar.lastElementChild.style.height = (100 * d.input_tokens) / (3 * step) + '%'
  })
}

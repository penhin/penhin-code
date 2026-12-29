const $ = (s) => document.querySelector(s)
const escapeText = (s) =>
  String(s).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;')
const lines = {
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.5" stroke-width="2.2"/>',
  paused: '<path d="M8 5v14M16 5v14" stroke-width="3"/>',
  running: '<path d="M21 12a9 9 0 1 1-9-9"/>',
  unread: '<circle cx="12" cy="12" r="5" fill="currentColor" stroke="none"/>',
  attention: '<path d="M4 4h16a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H9l-5 4V5a1 1 0 0 1 1-1Z"/><path d="M12 7v4m0 3h.01"/>',
  warning: '<path d="M10.3 4a2 2 0 0 1 3.4 0l8 14a2 2 0 0 1-1.7 3H4a2 2 0 0 1-1.7-3Z"/><path d="M12 9v4m0 4h.01"/>',
  queued: '<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
  diff: '<path d="M13 2H5a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h13a2 2 0 0 0 2-2V9zM13 2v7h7M7 10h5M9.5 7.5v5M7 17h8"/>',
  panel: '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M9 4v16"/>',
  down: '<path d="m6 9 6 6 6-6"/>',
  latest: '<path d="M12 3v13m-6-6 6 6 6-6M5 20h14"/>',
  wrap: '<path d="M3 5h18M3 11h14a4 4 0 0 1 0 8h-5m3-3-3 3 3 3M3 19h4"/>',
  right: '<path d="m9 6 6 6-6 6"/>',
  plus: '<path d="M5 12h14M12 5v14"/>',
  attach: '<path d="m21 11-9.5 9.5a6 6 0 0 1-8.5-8.5l9.2-9.2a4 4 0 0 1 5.7 5.7l-9 9a2 2 0 0 1-2.8-2.8L14.5 6"/>',
  up: '<path d="M12 20V4m-7 7 7-7 7 7"/>',
  update: '<path d="M20 7a9.35 9.35 0 1 0 1 7.6M20 2v5h-5"/><path d="M12 17V9m-3.3 3.3L12 9l3.3 3.3"/>',
  usage: '<path d="M4 20V12m5 8V5m5 15V9m5 11V3"/>',
  refresh: '<path d="M20 9a8.5 8.5 0 0 0-14.8-2L3 10m0-6v6h6m-5 5a8.5 8.5 0 0 0 14.8 2l2.2-3m0 6v-6h-6"/>',
  close: '<path d="m6 6 12 12M6 18 18 6"/>',
  folder: '<path d="M3 18V6a2 2 0 0 1 2-2h5l2.2 2.5H19a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  search: '<circle cx="10.5" cy="10.5" r="7.5"/><path d="m16 16 5 5"/>',
  branch: '<path d="M6 3v12m1 2c8 0 11-4 11-8"/><circle cx="18" cy="6" r="3"/><circle cx="6" cy="18" r="3"/>',
  more: '<path stroke-width="3.3" d="M5 12h.01m6.99 0h.01M19 12h.01"/>',
  settings:
    '<path d="M10 2.7h4l.8 2.3 1.9 1.1 2.4-.4 2 3.4-1.6 1.9v2l1.6 1.9-2 3.4-2.4-.4-1.9 1.1-.8 2.3h-4L9.2 19l-1.9-1.1-2.4.4-2-3.4L4.5 13v-2L2.9 9.1l2-3.4 2.4.4L9.2 5z"/><circle cx="12" cy="12" r="3.5"/>',
  box: '<path d="m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5m-9 5v10M7.5 4.5l9 5"/>',
  mode: '<circle cx="12" cy="7.5" r="4"/><path d="M4.5 21v-1a6 5 0 0 1 6-5h3a6 5 0 0 1 6 5v1"/>',
  team: '<circle cx="8.5" cy="8" r="3.5"/><path d="M2 20v-1a5 5 0 0 1 5-5h3a5 5 0 0 1 5 5v1M15 5a3.5 3.5 0 0 1 0 7m2 2a5 5 0 0 1 5 5v1"/>',
  shield:
    '<path d="M12 2c2.2 2 5.3 3.2 8 3.5V12c0 4.4-3.4 7.5-8 10-4.6-2.5-8-5.6-8-10V5.5C6.7 5.2 9.8 4 12 2Z"/><path d="m8.5 12 2.4 2.4 4.6-4.7"/>',
  moon: '<path d="M20.9 14A9.3 9.3 0 0 1 10 3.1 9.1 9.1 0 1 0 20.9 14Z"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.4 1.4M17.6 17.6 19 19M5 19l1.4-1.4M17.6 6.4 19 5"/>',
  check: '<path d="m5 12 4.5 4.5L19 7"/>',
  terminal: '<rect x="2" y="4" width="20" height="16" rx="3"/><path d="m6.5 9 3.4 3-3.4 3m6 0H17"/>',
  copy: '<rect x="8" y="8" width="13" height="13" rx="2.5"/><path d="M15.5 5V4a2 2 0 0 0-2-2H5a3 3 0 0 0-3 3v8.5a2 2 0 0 0 2 2h1"/>',
  edit: '<path d="m4 15-1 6 6-1 12-12a2 2 0 0 0 0-3l-2-2a2 2 0 0 0-3 0ZM13.5 5.5l5 5"/>',
  files:
    '<path d="M14 2H9a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h9a2 2 0 0 0 2-2V8Zm0 0v6h6M3 7v13a2 2 0 0 0 2 2h11"/>',
  note: '<path d="M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9zM13 2v7h7M8 13h8m-8 4h5"/>',
  message: '<path d="M6 4h12a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3h-9l-6 3V7a3 3 0 0 1 3-3z"/>',
  play: '<path d="M4 10a8 8 0 1 1 2 8M4 4v6h6"/>',
}
lines.folderPlus = lines.folder + '<path d="M12 10v7m-3.5-3.5h7"/>'
function icon(name, style = '') {
  return '<svg class="i ' + style + '" viewBox="0 0 24 24" aria-hidden="true">' + lines[name] + '</svg>'
}
function infoTip(label, description) {
  return `<button type="button" class="icon info-tip" aria-label="${escapeText(label)}"
    aria-description="${escapeText(description)}">${icon('info')}</button>`
}
// Status is conveyed by shape as well as color. Keep the localized name
// available to screen readers and the shared mouse/keyboard tooltip.
function stateIcon(state, label) {
  const glyph = {
    running: 'running', ready: 'unread', paused: 'paused', waiting: 'attention',
    error: 'warning', queued: 'queued', blocked: 'queued', failed: 'warning',
    interrupted: 'warning', complete: 'check',
  }[state] || 'warning'
  return `<span class="state-icon" role="img" aria-label="${escapeText(label)}">${icon(glyph)}</span>`
}
// The brand, empty state and every assistant turn share one pixel penguin.
const mark = `<svg class="mark" aria-hidden="true" viewBox="0 0 29 29" shape-rendering="crispEdges">
 <path fill="#000" stroke="#fff" stroke-width="2" paint-order="stroke fill" d="M10 1h9v2h3v2h2v10h2v3h2v4h-3v-2h-2v4h-2v2h2v2h-7v-2h-3v2H6v-2h2v-2H6v-4H4v2H1v-4h2v-3h2V5h2V3h3z"/>
 <path fill="#fff" d="M10 5h3v2h3V5h3v2h2v15h-2v2h-9v-2H8V7h2z"/>
 <path fill="#000" d="M10 8h2v3h-2zm7 0h2v3h-2z"/>
 <path fill="#ffc400" d="M12 11h5v1h-1v1h-3v-1h-1z"/>
 <path fill="#2684ff" d="M6 14h17v3H12v4H9v-4H6z"/>
</svg>`
const pythonIcon = `<svg viewBox="0 0 20 20" aria-hidden="true">
<path fill="#488bb7" d="M5 4Q5 1 8 1h4q3 0 3 3v3q0 2.3-2.5 2.3H8q-4 0-4 4V15Q1 15 1 12v-4q0-3 3-3h6V4Z"/>
<path fill="#efb94b" d="M15 16q0 3-3 3H8q-3 0-3-3v-3q0-2.3 2.5-2.3H12q4 0 4-4V5q3 0 3 3v4q0 3-3 3h-6v1Z"/>
<circle cx="7.6" cy="3.1" r=".8" fill="white"/><circle cx="12.4" cy="16.9" r=".8" fill="white"/></svg>`
document.querySelectorAll('[data-icon]').forEach((el) => {
  const svg = icon(el.dataset.icon, el.classList.contains('crumb') ? 'small' : '')
  if (el.tagName === 'SPAN')
    el.outerHTML = el.classList.contains('crumb') ? '<span class="crumb">' + svg + '</span>' : svg
  else el.innerHTML = svg
})
document.querySelectorAll('button[aria-label]').forEach((b) => (b.title = b.ariaLabel))

// One pixel per grid cell. The two ends share their colors with the list and footer.
function paintWinter(scene = 'workspace') {
  const canvas = $('.winter'),
    ctx = canvas.getContext('2d')
  const styles = getComputedStyle(canvas)
  const horizon = styles.getPropertyValue('--horizon').trim()
  const forest = styles.getPropertyValue('--forest').trim()
  const night = document.documentElement.dataset.tone === 'night'
  let seed = 352
  const rand = () => (seed = (Math.imul(1664525, seed) + 1013904223) >>> 0) / 4294967296
  function rect(x, y, w, h, color) {
    ctx.fillStyle = color
    ctx.fillRect(Math.floor(x), Math.floor(y), Math.floor(w), Math.floor(h))
  }
  function fade(top, bottom, ...colors) {
    const gradient = ctx.createLinearGradient(0, top, 0, bottom)
    colors.forEach((c, i) => gradient.addColorStop(i / (colors.length - 1), c))
    return gradient
  }
  function glow(x, y, radius, color) {
    const gradient = ctx.createRadialGradient(x, y, 1, x, y, radius)
    gradient.addColorStop(0, color)
    gradient.addColorStop(1, color.slice(0, 7) + '00')
    rect(x - radius, y - radius, 2 * radius, 2 * radius, gradient)
  }
  // Join points along the horizon, keeping the silhouette on the pixel grid.
  function ridge(points, bottom, color) {
    for (let i = 1; i < points.length; i++) {
      const [x0, y0] = points[i - 1],
        [x1, y1] = points[i]
      for (let x = x0; x < x1; x++) {
        const y = Math.round(y0 + ((y1 - y0) * (x - x0)) / (x1 - x0))
        if (y < bottom) rect(x, y, 1, bottom - y, color)
      }
    }
  }
  const snow = night ? '#c7ecff' : '#f1fbff',
    blue = night ? '#558abe' : '#89bce1'
  const frost = night ? '#83b3df' : '#badded',
    shade = night ? '#2a527e' : '#426e9b'
  const ice = night ? '#40759e' : '#699dcb'
  // Each setting has its own skyline and foreground. Keep the edges aligned
  // with the sidebar even where a star or the last reflection meets the edge.
  const settings = {
    general: train,
    appearance: aurora,
    models: observatory,
    usage: weatherStation,
    permissions: watchtower,
    about: penguins,
  }
  if (Object.hasOwn(settings, scene)) {
    settings[scene]()
    rect(0, 109, 174, 18, fade(109, 127, forest + '00', forest))
    rect(0, 0, 174, 1, horizon)
    rect(0, 127, 174, 1, forest)
    return
  }

  function sky(day, evening) {
    rect(0, 0, 174, 128, fade(1, 74, horizon, ...(night ? evening : day)))
    for (let i = 0; i < 68; i++) rect(rand() * 174, 4 + rand() * 59, 1, 1, i % 3 ? '#ffffff80' : snow)
  }
  function oval(x, y, w, h, color) {
    for (let j = -h; j <= h; j++) {
      const dx = Math.round(w * Math.sqrt(1 - (j / (h + 0.3)) ** 2))
      rect(x - dx, y + j, dx * 2 + 1, 1, color)
    }
  }
  function line(x, y, u, v, color) {
    const n = Math.max(Math.abs(x - u), Math.abs(y - v))
    for (let i = 0; i <= n; i++)
      rect(Math.round(x + ((u - x) * i) / n), Math.round(y + ((v - y) * i) / n), 1, 1, color)
  }
  function starlight(x, y) {
    glow(x, y, 7, '#d2ffff66')
    rect(x - 2, y, 5, 1, snow)
    rect(x, y - 2, 1, 5, snow)
    rect(x, y, 1, 1, 'white')
  }
  function glints(top) {
    for (let i = 0; i < 124; i++)
      rect(rand() * 174, top + rand() * (113 - top), 2 + rand() * 10, 1, i % 3 ? '#caffff61' : '#18385f44')
  }
  function train() {
    sky(['#abc7ea', '#f5c6be', '#ffe9bb'], ['#424383', '#9c6990', '#faab86'])
    glow(39, 39, 31, '#ffcb8070')
    oval(39, 39, 11, 11, '#fff4ce')
    // prettier-ignore
    ridge([[0,43],[15,37],[44,61],[62,45],[78,52],[104,31],[129,53],[146,43],[174,61]],91,snow)
    // prettier-ignore
    ridge([[0,46],[15,37],[13,46],[21,45],[45,65],[62,50],[81,57],[104,31],[99,45],[110,42],[131,60],[146,43],[174,62]],91,blue)
    // prettier-ignore
    ridge([[0,53],[17,47],[44,69],[92,48],[107,57],[143,45],[174,53]],91,shade)
    for (let x = 0; x < 174; x += 2) pine(x, 87, 10 + Math.floor(17 * rand()), '#24476a')
    rect(0, 85, 174, 43, fade(85, 125, frost, shade, forest))
    glints(86)
    // Stone viaduct with open arches below the track.
    for (let x = 0; x < 174; x++) {
      const dx = (x % 35) - 17
      const base = Math.abs(dx) > 14 ? 115 : Math.round(98 - Math.sqrt(213 - dx * dx))
      rect(x, 80, 1, base - 80, forest)
      rect(x, 81, 1, base - 83, shade)
      if (dx === 15) rect(x, 90, 1, 24, ice)
    }
    rect(0, 77, 174, 3, forest)
    rect(0, 78, 174, 1, snow)
    for (let i = 0; i < 13; i++) {
      const x = 123 - i * 3.7,
        y = 48 - 8 * Math.log(1 + i) + rand() * 3
      oval(x, y, 2 + i * 0.55, Math.floor(2 + i * 0.37), '#fffaff93')
    }
    for (const x of [24, 57, 90]) {
      rect(x, 58, 31, 16, forest)
      rect(x + 1, 60, 29, 13, '#bf4149')
      rect(x, 58, 31, 2, snow)
      rect(x - 1, 69, 32, 1, '#ffb369')
      for (let k = 0; k < 5; k++) rect(x + 3 + 5 * k, 62, 3, 5, '#ffe9a1')
      for (const k of [6, 24]) oval(x + k, 74, 3, 2, forest)
    }
    rect(108, 66, 23, 9, forest)
    rect(114, 60, 19, 12, forest)
    rect(115, 63, 16, 4, '#316088')
    rect(121, 51, 6, 10, forest)
    rect(119, 49, 10, 3, forest)
    rect(105, 55, 12, 10, forest)
    rect(103, 54, 16, 2, snow)
    rect(108, 57, 6, 6, '#ffd582')
    rect(110, 71, 24, 2, '#de4c49')
    for (const x of [115, 125, 131]) oval(x, 74, 2, 2, forest)
    glow(133, 66, 10, '#ffe3929c')
    rect(132, 64, 3, 4, '#fff5a2')
    // prettier-ignore
    ridge([[0,73],[30,82],[56,107],[98,115],[134,95],[161,78],[174,74]],128,snow)
    // prettier-ignore
    ridge([[0,76],[47,105],[100,118],[174,79]],128,forest)
    for (const x of [2, 8, 19, 25, 39, 145, 151, 164, 172])
      pine(x, 105, Math.floor(rand() * 18 + 30), forest, blue)
  }
  function aurora() {
    sky(['#617bc0', '#a993d6', '#ffcdb8'], ['#212457', '#454689', '#76bfcf'])
    for (const offset of [0, 14]) {
      for (let x = 0; x < 174; x++) {
        const y = 33 + offset + 12 * Math.sin(x / 25) + 4 * Math.cos(x / 12)
        const top = Math.max(4, Math.floor(y - 15 - rand() * 10))
        const color = offset ? '#49ffe2' : '#e0a5ff'
        rect(x, top, 1, y - top, fade(top, y, color + '00', color + '38', color + 'ab', color + '00'))
      }
    }
    for (const [x, y] of [
      [19, 28],
      [124, 17],
      [143, 29],
      [69, 12],
      [99, 40],
    ])
      starlight(x, y)
    // prettier-ignore
    ridge([[0,54],[10,43],[34,62],[41,56],[65,69],[88,60],[102,63],[138,37],[155,51],[174,31]],74,snow)
    // prettier-ignore
    ridge([[0,54],[10,43],[7,52],[34,66],[41,56],[61,71],[88,63],[104,67],[138,37],[133,51],[141,48],[157,56],[174,36]],74,shade)
    // prettier-ignore
    ridge([[0,53],[22,67],[56,73],[64,70],[88,72],[106,67],[126,69],[174,48]],74,forest)
    for (let i = 0; i < 12; i++) rect(94 + rand() * 21, 71 + rand() * 2, 2, 1, '#ffdc90')
    // Reflect the sky one scan line at a time with a slight ripple.
    rect(0, 74, 174, 54, forest)
    for (let y = 0; y < 52; y++)
      ctx.drawImage(canvas, 0, 73 - y, 174, 1, Math.floor(rand() * 6 - 3), 74 + y, 174, 1)
    rect(0, 74, 174, 54, fade(74, 121, '#16497f80', '#217dab35', forest))
    glints(75)
    // prettier-ignore
    ridge([[0,80],[32,89],[12,91],[55,96],[85,108],[98,114],[124,104],[144,95],[160,92],[174,87]],128,frost)
    // prettier-ignore
    ridge([[0,85],[48,97],[94,117],[135,101],[174,93]],128,forest)
    for (const x of [0, 9, 15, 25, 149, 161, 167, 173])
      pine(x, 100, Math.floor(19 + rand() * 34), forest, shade)
  }
  function observatory() {
    sky(['#8fa4e0', '#baa4ce', '#ffd8bb'], ['#242760', '#4f4986', '#c685af'])
    for (const [x, y] of [
      [13, 24],
      [74, 31],
      [122, 12],
      [155, 30],
      [33, 43],
    ])
      starlight(x, y)
    for (let i = 0; i < 24; i++) rect(42 + i, 31 - i * 0.61, 2, 1, '#fefaff88')
    starlight(42, 31)
    // prettier-ignore
    ridge([[0,70],[20,51],[42,65],[79,44],[104,60],[135,45],[162,58],[174,52]],98,snow)
    // prettier-ignore
    ridge([[0,72],[20,51],[18,58],[27,57],[44,68],[79,44],[73,57],[85,53],[102,67],[135,45],[137,56],[144,52],[162,61],[174,53]],98,blue)
    // prettier-ignore
    ridge([[0,64],[23,79],[53,72],[80,64],[102,72],[130,63],[161,68],[174,61]],98,shade)
    // prettier-ignore
    ridge([[0,75],[53,82],[80,89],[140,80],[174,78]],128,fade(80,117,snow,ice))
    function dish(x, y, r) {
      const sx = (u) => Math.round(x + u * r)
      const sy = (v) => Math.round(y + v * r)
      const stroke = (u, v, w, z, c) => line(sx(u), sy(v), sx(w), sy(z), c)
      stroke(-0.72, -0.68, -0.33, 1.09, forest)
      stroke(-0.72, -0.68, 0.28, 1.09, forest)
      stroke(0.88, -0.68, -0.33, 1.09, forest)
      stroke(0.88, -0.68, 0.28, 1.09, forest)
      rect(sx(-0.45), sy(1.05), r * 0.9, r * 0.19, forest)
      rect(sx(-0.35), sy(1.06), r * 0.39, 2, '#f6a461')
      // Parabolic reflector and its feed, pointing up and left.
      for (let k = -r; k <= r; k++) {
        const u = k / r,
          edge = sy(-0.63 * u)
        const depth = Math.ceil(r * 0.48 * (1 - u * u))
        rect(x + k, edge, 1, depth + 2, forest)
        rect(x + k, edge, 1, depth, blue)
        rect(x + k, edge, 1, Math.floor(depth * 0.53), ice)
        rect(x + k, edge - 1, 1, 2, snow)
      }
      stroke(-1, 0.63, -0.39, -0.68, forest)
      stroke(1, -0.63, -0.39, -0.68, forest)
      stroke(0, 0, -0.39, -0.68, forest)
      rect(sx(-0.39) - 2, sy(-0.68) - 1, 5, 3, forest)
      rect(sx(-0.39) - 1, sy(-0.68) - 2, 2, 2, '#ff8751')
    }
    dish(20, 65, 10)
    dish(54, 61, 16)
    dish(111, 49, 32)
    rect(151, 60, 2, 24, forest)
    rect(147, 68, 10, 2, forest)
    glow(152, 59, 5, '#ff9876bd')
    rect(151, 58, 2, 2, '#ff7948')
    for (const x of [6, 35, 58, 142, 156]) {
      rect(x, 84, 14, 7, forest)
      rect(x - 1, 82, 16, 2, snow)
      rect(x + 2, 86, 7, 2, '#ffce6c')
    }
    for (let i = 0; i < 52; i++) rect(rand() * 174, 92 + rand() * 15, 2 + rand() * 13, 1, blue)
    // prettier-ignore
    ridge([[0,89],[49,99],[87,107],[139,95],[174,93]],128,shade)
    // prettier-ignore
    ridge([[0,94],[22,96],[31,102],[92,114],[158,99],[174,97]],128,forest)
  }
  function weatherStation() {
    sky(['#77b3e9', '#b9dfe9', '#ffe1b4'], ['#1d3067', '#38568d', '#84cdd5'])
    // prettier-ignore
    const stars = [[81, 30], [96, 20], [110, 23], [123, 16], [140, 25], [134, 36], [119, 29], [123, 16]]
    for (let i = 1; i < stars.length; i++) line(...stars[i - 1], ...stars[i], '#e4faff61')
    for (const [x, y] of stars.slice(0, -1)) starlight(x, y)
    // Peaks above a narrow channel between two ice shelves.
    // prettier-ignore
    ridge([[0,52],[17,40],[51,68],[74,54],[83,58],[101,33],[118,55],[126,49],[143,65],[160,44],[174,51]],80,snow)
    // prettier-ignore
    ridge([[0,56],[17,40],[14,51],[21,49],[51,73],[74,54],[71,62],[82,62],[101,33],[97,51],[103,46],[116,61],[126,49],[123,60],[144,66],[160,44],[158,55],[174,54]],80,blue)
    // prettier-ignore
    ridge([[0,59],[21,64],[42,60],[56,72],[67,65],[76,69],[93,56],[88,66],[105,52],[110,63],[124,61],[140,68],[174,56]],80,ice)
    // prettier-ignore
    ridge([[0,61],[20,70],[35,67],[72,79],[99,68],[128,72],[148,66],[174,67]],82,shade)
    rect(0, 80, 174, 48, fade(80, 117, frost, night ? '#266393' : '#3397bb', forest))
    glints(80)
    // prettier-ignore
    ridge([[0,78],[20,83],[41,86],[60,94]],95,snow)
    // prettier-ignore
    ridge([[0,82],[20,87],[41,88],[60,94]],96,ice)
    // prettier-ignore
    ridge([[62,105],[82,98],[99,90],[116,86],[145,85],[174,79]],106,snow)
    // prettier-ignore
    ridge([[62,105],[98,98],[110,100],[133,93],[150,95],[174,90]],115,fade(94,115,frost,shade,forest))
    for (let i = 0; i < 46; i++) rect(90 + rand() * 84, 101 + rand() * 5, 1 + rand() * 2, 4 + rand() * 8, ice)
    // Faceted snow dome with amber windows and a wind vane.
    oval(130, 89, 24, 2, blue)
    for (let y = 0; y < 16; y++) {
      const half = Math.round(Math.sqrt(18 ** 2 - (16 - y) ** 2))
      rect(129 - half, 62 + y, 3 + half * 2, 1, forest)
      if (y) rect(130 - half, 62 + y, 1 + half * 2, 1, snow)
      if (y > 3) rect(130 + half - y / 2, 62 + y, y / 2, 1, frost)
    }
    line(123, 71, 137, 71, blue)
    for (const side of [-1, 1]) {
      const x = 130 + side * 7
      line(130, 63, x, 71, blue)
      line(130 + side * 14, 68, x, 71, blue)
      line(x, 71, x - 7, 79, blue)
      line(x, 71, x + 7, 79, blue)
    }
    rect(110, 78, 41, 11, forest)
    rect(111, 84, 39, 4, shade)
    for (let x = 113; x < 148; x += 6) {
      rect(x, 80, 4, 3, '#ffb45f')
      rect(x, 80, 4, 1, '#fff5bd')
    }
    rect(126, 83, 8, 6, forest)
    rect(128, 84, 4, 5, '#ffca70')
    glow(130, 87, 9, '#ffce6761')
    rect(158, 57, 1, 30, forest)
    for (let i = 0; i < 12; i++) rect(159 + i, 58 + i / 4, 1, 6 - i / 3, i % 6 < 3 ? '#fa6d48' : snow)
    // Tethered balloon with curved fabric panels and a suspended instrument.
    line(48, 73, 71, 85, shade)
    line(71, 85, 91, 90, shade)
    line(91, 90, 108, 91, shade)
    rect(106, 89, 4, 3, forest)
    for (const side of [-1, 1]) line(47 + side * 7, 58, 47 + side * 3, 69, forest)
    rect(43, 68, 9, 6, forest)
    rect(44, 69, 7, 3, '#ffb65c')
    rect(46, 70, 3, 2, '#fff5ba')
    const panels = night
      ? ['#963550', '#eed3b4', '#f46750', '#ffe9be', '#c84352', '#e8ac96', '#892f50']
      : ['#ca4750', '#fff9df', '#ff8450', '#ffefd0', '#f4624d', '#f2ccbc', '#b64051']
    for (let y = -21; y <= 28; y++) {
      const w = Math.round(21 * Math.sqrt(1 - (Math.min(y, 9) / 21.1) ** 2) - Math.max(y - 9, 0) * 0.78)
      const edge = [-1, -0.86, -0.57, -0.17, 0.23, 0.66, 0.91, 1].map((t) => Math.round(t * w))
      for (let i = 0; i < panels.length; i++) rect(47 + edge[i], 34 + y, edge[i + 1] - edge[i], 1, panels[i])
    }
    rect(43, 62, 8, 2, forest)
    // prettier-ignore
    ridge([[0,93],[22,99],[41,107],[73,113],[103,111],[140,101],[156,104],[174,97]],128,shade)
    // prettier-ignore
    ridge([[0,96],[34,106],[66,117],[114,113],[140,106],[159,107],[174,102]],128,forest)
  }
  function watchtower() {
    sky(['#6fa8ce', '#a7cde4', '#ffd7a5'], ['#264875', '#336898', '#4e9cb4'])
    glow(137, 24, 22, '#fffdf890')
    oval(137, 24, 9, 9, snow)
    // Massive glacial walls cut by the river.
    // prettier-ignore
    ridge([[0,39],[25,50],[42,41],[89,63],[110,48],[123,56],[139,46],[174,59]],91,snow)
    // prettier-ignore
    ridge([[0,44],[27,58],[42,41],[68,67],[89,69],[111,48],[124,62],[138,48],[174,61]],92,ice)
    rect(0, 90, 174, 38, fade(90, 128, frost, '#4693b9', forest))
    glints(90)
    for (const [x, w, y] of [
      [149, 25, 48],
      [140, 10, 58],
      [130, 11, 61],
      [124, 6, 73],
      [114, 10, 82],
      [0, 74, 71],
      [75, 11, 79],
      [84, 12, 88],
    ]) {
      rect(x, y, w, 92 - y, shade)
      for (let i = 0; i < w; i++)
        rect(x + i, y + Math.floor(rand() * 6), 1, Math.floor(rand() * 18 + 8), rand() < 0.5 ? blue : ice)
      rect(x, y - 2, w, 4, snow)
      for (let i = 0; i < w; i += 3) rect(x + i, y, 2, rand() * 9, frost)
    }
    // A steel lookout with a lantern and a pennant.
    for (let x = 66; x < 137; x++) {
      const half = Math.ceil((x - 66) * 0.2)
      rect(x, 42 - half, 1, 2 * half + 1, '#fff6c45c')
    }
    for (const y of [54, 64]) {
      line(44, y, 63, y + 10, forest)
      line(63, y, 44, y + 10, forest)
      rect(44, y, 21, 2, forest)
    }
    for (const x of [44, 62]) rect(x, 53, 3, 21, forest)
    rect(36, 50, 39, 3, forest)
    rect(39, 35, 31, 15, forest)
    rect(41, 37, 27, 9, '#ffb757')
    glow(55, 41, 20, '#fff19289')
    rect(41, 37, 27, 4, '#fff8c8')
    for (const x of [47, 54, 61]) rect(x, 37, 1, 9, forest)
    rect(36, 33, 37, 3, forest)
    for (let j = 0; j < 8; j++) rect(52 - 2 * j, 25 + j, 4 * j + 5, 1, j < 4 ? snow : blue)
    rect(54, 12, 1, 14, forest)
    for (let j = 0; j < 14; j++) rect(55 + j, 13 + Math.sin(j / 3), 1, 6, '#eb623a')
    // Hanging footbridge over the pass.
    for (let x = 76; x <= 143; x++) {
      const t = (x - 76) / 67,
        y = 77 - t * 8 + Math.sin(t * Math.PI) * 10
      rect(x, y, 1, 2, forest)
      rect(x, y - 6, 1, 1, forest)
      if (x % 5 === 1) rect(x, y - 6, 1, 6, forest)
    }
    // prettier-ignore
    ridge([[0,68],[45,76],[68,74],[87,85],[102,112],[124,102],[159,83],[174,84]],128,frost)
    // prettier-ignore
    ridge([[0,76],[26,81],[56,78],[83,91],[96,116],[149,101],[174,95]],128,forest)
    // prettier-ignore
    for(const [x,h] of [[0,61],[11,39],[25,27],[78,22],[148,23],[160,31],[173,45]])pine(x,99,h,forest,blue)
  }
  function penguins() {
    sky(['#7bc3e1', '#a2e3e9', '#ffeccc'], ['#24558c', '#4987a4', '#8cd0d9'])
    glow(126, 30, 24, '#fff1d393')
    oval(126, 30, 9, 9, night ? snow : '#ffefb9')
    // Shelf ice with sunlit facets.
    // prettier-ignore
    ridge([[0,43],[17,40],[24,49],[35,46],[41,55],[55,56],[62,61],[124,62],[139,53],[146,55],[158,41],[174,37]],71,snow)
    // prettier-ignore
    ridge([[0,47],[17,41],[14,58],[22,49],[29,53],[35,46],[33,60],[41,56],[66,67],[127,70],[140,54],[144,61],[158,45],[162,55],[174,43]],72,blue)
    rect(0, 69, 174, 59, fade(69, 128, night ? '#408caa' : '#50b9ce', '#14628f', forest))
    glints(69)
    function floe(x, y, w, h) {
      oval(x, y + 4, w, h, ice)
      oval(x, y + 2, w, h, frost)
      oval(x, y, w, h, snow)
    }
    floe(9, 80, 21, 3)
    floe(154, 74, 28, 2)
    floe(171, 101, 25, 4)
    floe(74, 90, 62, 11)
    function bird(x, y, s, scarf) {
      oval(x, y + 1, 11 * s, 2 * s, blue)
      const ink = '#0a223b'
      const part = (a, b, w, h, c) =>
        rect(x + Math.round(a * s), y + Math.round(b * s), Math.ceil(w * s), Math.ceil(h * s), c)
      part(-10, -1, 8, 3, '#ffac30')
      part(2, -1, 8, 3, '#ffac30')
      oval(x, y - Math.round(s * 14), Math.round(s * 12), Math.round(s * 14), ink)
      oval(x, y - Math.round(s * 26), Math.round(s * 11), Math.round(s * 11), ink)
      oval(x, y - Math.round(s * 15), Math.round(s * 9), Math.round(s * 13), '#fffdf6')
      for (const k of [-1, 1]) {
        oval(
          x + k * Math.round(4 * s),
          y - Math.round(25 * s),
          Math.round(5 * s),
          Math.round(7 * s),
          '#fffdf6',
        )
        part(k * 5 - 1, -28, 2, 3, ink)
        for (let i = 0; i < 6; i++) part(k * (10 + i) - 1, -18 + i, 4, 4, ink)
      }
      part(-2, -24, 5, 2, '#ffbd30')
      part(-1, -22, 3, 1, '#ffbd30')
      part(-11, -20, 22, 4, scarf)
      part(-7, -18, 4, 8, scarf)
    }
    bird(51, 87, 0.72, '#fc8965')
    bird(88, 87, 1.46, '#2684ff')
    bird(118, 93, 0.53, '#28ae9d')
    bird(66, 96, 0.51, '#ff9e37')
    for (let i = 0; i < 8; i++) rect(24 + i * 3, 91 + (i % 2) * 2, 2, 1, blue)
    for (let i = 0; i < 38; i++) rect(rand() * 174, 34 + rand() * 68, 1, 1, '#ffffffad')
  }

  rect(
    0,
    0,
    174,
    80,
    night
      ? fade(0, 75, horizon, '#305991', '#4c84ac', '#80daca')
      : fade(0, 75, horizon, '#95cbf6', '#cce6f9', '#ffecd2'),
  )
  if (night) {
    for (let x = 0; x < 174; x++) {
      const y = 42 + 8 * Math.sin(x / 24) + 3 * Math.cos(x / 12)
      const h = 18 + 13 * Math.sin(x / 28) ** 2 + rand() * 6
      rect(x, y - h, 1, h, fade(y - h, y, '#66f9ed00', '#6eeeeb26', '#76ffe049', '#76ffe000'))
    }
  }
  for (let i = 0; i < 58; i++) rect(rand() * 174, 3 + rand() * 60, 1, 1, i % 3 ? '#e7faff85' : snow)
  for (const [x, y] of [
    [17, 25],
    [74, 13],
    [131, 31],
    [156, 16],
  ]) {
    rect(x - 1, y, 3, 1, '#bcfaff')
    rect(x, y - 1, 1, 3, '#bcfaff')
    rect(x, y, 1, 1, '#fff')
  }
  glow(42, 35, 30, night ? '#9bdcff66' : '#ffedd489')
  for (let y = -8; y <= 8; y++) {
    const dx = Math.round(Math.sqrt(68 - y * y))
    rect(42 - dx, 35 + y, dx * 2 + 1, 1, night ? '#e3faff' : '#fff3d5')
  }
  for (const [x, y, w] of [
    [0, 46, 24],
    [26, 41, 17],
    [49, 48, 27],
    [129, 39, 24],
    [161, 32, 14],
  ]) {
    rect(x, y, w, 1, '#e8faff7a')
    rect(x + 5, y - 1, w * 0.5, 1, '#e8faff52')
  }

  // The sunlit ridges and the blue faces use separate stepped silhouettes.
  // prettier-ignore
  ridge([[0,53],[11,45],[24,57],[36,53],[48,62],[66,43],[84,54],[105,49],[126,55],[144,44],[153,52],[164,41],[174,47]],80,frost)
  // prettier-ignore
  ridge([[0,56],[11,45],[9,52],[17,52],[27,61],[42,59],[56,64],[66,43],[70,51],[72,50],[85,62],[121,63],[144,44],[148,54],[149,51],[156,58],[164,41],[167,50],[174,48]],80,ice)
  // prettier-ignore
  ridge([[0,60],[13,57],[23,60],[42,48],[51,56],[58,52],[64,56],[81,40],[85,42],[100,25],[105,33],[109,34],[121,47],[127,43],[141,59],[153,54],[163,60],[174,57]],81,snow)
  // prettier-ignore
  ridge([[0,61],[28,63],[42,48],[40,55],[46,54],[55,65],[58,52],[66,62],[81,40],[77,50],[86,45],[100,25],[106,37],[110,36],[123,52],[127,43],[131,54],[134,53],[146,64],[153,54],[174,65]],81,blue)
  // prettier-ignore
  ridge([[0,60],[29,64],[42,50],[43,57],[45,55],[55,68],[64,64],[81,45],[79,55],[90,45],[86,54],[100,30],[99,41],[104,36],[111,46],[111,41],[125,59],[127,47],[137,63],[155,57],[174,62]],81,shade)
  // prettier-ignore
  ridge([[0,62],[34,69],[65,63],[81,50],[76,61],[90,49],[85,59],[99,43],[94,56],[107,47],[114,56],[125,53],[148,67],[174,56]],81,ice)
  // prettier-ignore
  ridge([[0,61],[23,69],[48,60],[59,64],[77,59],[97,72],[118,60],[123,62],[141,55],[160,63],[174,57]],81,fade(55,81,shade,blue))

  function pine(x, y, h, color, cap) {
    rect(x, y - h, 1, h, color)
    for (let level = 0; level < 4; level++) {
      const top = y - h + Math.floor(level * h * 0.17),
        height = Math.ceil(h * (0.24 + level * 0.045))
      for (let j = 0; j < height; j++) {
        const w = Math.floor(j * 0.56)
        rect(x - w, top + j, 2 * w + 1, 1, color)
        if (cap && j < height * 0.74) rect(x - w, top + j, 1 + w + Math.floor(w * 0.45), 1, cap)
      }
    }
  }
  for (let x = 0; x < 174; x += 2)
    pine(x, 81, 4 + Math.floor(rand() * 7 + Math.abs(x - 94) * 0.12), '#285378')
  for (let x = 0; x < 174; x += 3)
    pine(x, 84, 4 + Math.floor(rand() * 5 + Math.abs(x - 94) * 0.14), '#183d59')
  rect(0, 81, 174, 47, fade(81, 118, frost, night ? '#4184aa' : '#68b3d4', '#23496b'))
  for (let i = 0; i < 100; i++)
    rect(rand() * 174, 81 + rand() * 34, 2 + rand() * 16, 1, i % 2 ? '#254d7b40' : '#e2ffff75')
  // prettier-ignore
  ridge([[0,79],[41,78],[65,82],[76,85],[59,88],[72,90],[87,95],[86,98]],99,blue)
  // prettier-ignore
  ridge([[0,79],[41,78],[65,82],[76,85],[59,88],[72,90],[85,95],[86,96]],96,snow)
  // prettier-ignore
  ridge([[120,93],[125,90],[143,85],[137,83],[164,78],[174,76]],94,frost)

  // Snow-covered cabin on the near bank.
  rect(29, 74, 25, 11, '#49343a')
  rect(44, 73, 11, 12, '#79433b')
  rect(34, 61, 3, 10, forest)
  rect(33, 61, 5, 1, snow)
  rect(34, 57, 3, 2, '#e4ffff80')
  rect(31, 54, 5, 2, '#e4ffff68')
  rect(27, 51, 6, 2, '#e4ffff44')
  for (let y = 0; y < 10; y++) {
    rect(35 - y, 65 + y, 15 + y * 2, 1, snow)
    rect(48 - y, 65 + y, 2 * y + 2, 1, forest)
    if (y > 2) rect(50 - y, 65 + y, 2 * y - 2, 1, '#79433b')
  }
  rect(29, 74, 14, 1, shade)
  rect(47, 76, 5, 9, forest)
  for (const [x, y] of [
    [32, 77],
    [38, 77],
    [48, 70],
    [48, 77],
  ]) {
    glow(x + 1, y + 2, 7, '#ff9a3a88')
    rect(x, y, 3, 4, '#ffae50')
    rect(x, y, 2, 3, '#ffef9e')
  }
  rect(32, 84, 22, 1, '#ffd091')
  rect(48, 85, 6, 1, '#ffe2ae')
  for (const [x, y, h] of [
    [3, 87, 35],
    [14, 86, 28],
    [23, 87, 19],
    [62, 86, 13],
    [157, 88, 27],
    [169, 84, 36],
    [147, 90, 18],
  ]) {
    pine(x, y, h, '#183d59', frost)
  }
  // prettier-ignore
  ridge([[0,86],[20,85],[42,91],[68,95],[92,99],[108,105],[102,109],[122,104],[134,96],[149,94],[155,90],[174,86]],128,fade(90,115,snow,ice))
  // prettier-ignore
  ridge([[0,90],[18,91],[51,100],[68,101],[98,109],[117,108],[135,101],[151,98],[174,90]],128,shade)
  // prettier-ignore
  ridge([[0,94],[45,100],[65,107],[92,111],[109,117],[137,105],[162,98],[174,96]],128,forest)
  for (const [x, y, h] of [
    [0, 103, 61],
    [11, 103, 38],
    [23, 103, 24],
    [31, 104, 19],
    [41, 105, 15],
    [133, 113, 13],
    [143, 107, 22],
    [151, 105, 32],
    [164, 106, 55],
    [173, 106, 44],
  ]) {
    pine(x, y, h, forest, shade)
  }
  for (let i = 0; i < 52; i++) rect(rand() * 174, 42 + rand() * 68, 1, 1, '#f6ffffb0')
  rect(0, 105, 174, 23, fade(105, 127, forest + '00', forest))
}

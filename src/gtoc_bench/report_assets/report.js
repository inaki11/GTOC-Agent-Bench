(() => {
  'use strict';
  const D = JSON.parse(document.getElementById('report-data').textContent);
  const auckland = D.team_icons?.theantipodes;
  if (auckland?.src === '#credit-auckland-logo') auckland.src = document.getElementById('credit-auckland-logo').src;
  const NS = 'http://www.w3.org/2000/svg';
  const STORE = 'gtoc-bench-report-v2';
  const AXES = {
    t: { name: 'Time', label: 'Active time (h)', scale: 3600 },
    k: { name: 'Tokens', label: 'Tokens used (M)', scale: 1e6 },
    u: { name: 'Cost', label: 'API-equivalent cost (USD)', scale: 1 },
  };
  const DASHES = ['', '7 4', '2 3', '10 3 2 3', '4 4'];
  const PRIMARY = D.pairs.filter((p) => p.tier === 'primary');
  // Catalogue entries can be selected before their first result. They have no
  // score or run data and only get a status in the index.
  const modelEntries = D.catalog.flatMap((entry) => {
    const measured = PRIMARY.filter((p) => p.series === entry.series);
    return measured.length ? measured : [{ ...entry, key: entry.series, pending: true,
      label: entry.agent_name + ' · ' + entry.model_name }];
  }).concat(PRIMARY.filter((p) => !D.catalog.some((entry) => entry.series === p.series)));
  const PAIRS = Object.fromEntries([...D.pairs, ...modelEntries].map((p) => [p.key, p]));
  const OPTIONAL_MODELS = D.catalog.filter((entry) => entry.default_hidden);
  function optionalModel(pair) {
    const family = pair.model.replace(/-(?:low|medium|high|xhigh|max)$/, '');
    return OPTIONAL_MODELS.find((entry) => entry.series === pair.series || entry.model === pair.model || entry.model === family);
  }
  function modelEnabled(pair) {
    const option = optionalModel(pair);
    return !option || state.addedModels.has(option.series);
  }

  // ---------- state ----------
  const state = {
    addedModels: new Set(),
    sel: new Set(),
    log: true,
    linearParetos: new Set(),
    tab: 'overview',
    progressAxis: {},
    explorer: {},
    timing: {},
    indicesByEdition: new Set(),
  };
  let saved;
  try {
    saved = JSON.parse(localStorage.getItem(STORE) || 'null');
  } catch (e) { /* storage unavailable: defaults */ }
  const addedModels = Array.isArray(saved?.addedModels) ? saved.addedModels : [];
  state.addedModels = new Set(OPTIONAL_MODELS.map((entry) => entry.series).filter((series) => addedModels.includes(series)));
  const previousSelection = Array.isArray(saved?.sel) && Array.isArray(saved?.known);
  state.sel = new Set(modelEntries.filter((p) => {
    if (!modelEnabled(p)) return false;
    if (previousSelection && saved.known.includes(p.key)) return saved.sel.includes(p.key);
    if (previousSelection && saved.known.includes(p.series)) return saved.sel.includes(p.series);
    return !p.default_hidden || Boolean(optionalModel(p));
  }).map((p) => p.key));
  function save() {
    try {
      localStorage.setItem(STORE, JSON.stringify({
        sel: [...state.sel], known: modelEntries.map((p) => p.key), addedModels: [...state.addedModels],
      }));
    } catch (e) { /* ignore */ }
  }

  // ---------- DOM helpers ----------
  function setAttrs(el, attrs) {
    if (!attrs) return;
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'text') el.textContent = v;
      else if (k === 'on') for (const [ev, fn] of Object.entries(v)) el.addEventListener(ev, fn);
      else if (k === 'class') el.setAttribute('class', v);
      else el.setAttribute(k, v === true ? '' : String(v));
    }
  }
  function add(el, kids) {
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.appendChild(typeof kid === 'string' || typeof kid === 'number' ? document.createTextNode(String(kid)) : kid);
    }
    return el;
  }
  const h = (tag, attrs, ...kids) => { const el = document.createElement(tag); setAttrs(el, attrs); return add(el, kids); };
  const s = (tag, attrs, ...kids) => { const el = document.createElementNS(NS, tag); setAttrs(el, attrs); return add(el, kids); };

  // ---------- formatting ----------
  const fmtCache = {};
  function nf(digits) {
    const key = String(digits);
    if (!fmtCache[key]) fmtCache[key] = new Intl.NumberFormat('en-GB', { minimumFractionDigits: digits, maximumFractionDigits: digits });
    return fmtCache[key];
  }
  function fmtNum(v, digits) { return v === null || v === undefined || !isFinite(v) ? '—' : nf(digits).format(v); }
  function fmtScore(v) {
    if (v === null || v === undefined) return '—';
    const a = Math.abs(v);
    return fmtNum(v, a >= 1000 ? 0 : a >= 100 ? 1 : 2);
  }
  function fmtTokens(v) {
    if (v === null || v === undefined) return '—';
    if (v >= 1e9) return fmtNum(v / 1e9, 2) + ' B';
    if (v >= 1e6) return fmtNum(v / 1e6, v >= 1e8 ? 0 : 1) + ' M';
    if (v >= 1e3) return fmtNum(v / 1e3, 0) + ' k';
    return fmtNum(v, 0);
  }
  function fmtUsd(v) {
    if (v === null || v === undefined) return '—';
    return '$' + fmtNum(v, 2);
  }
  const exactUsd = new Intl.NumberFormat('en-GB', { maximumFractionDigits: 10 });
  const detailedUsd = (n) => n == null ? '—' : exactUsd.format(n);
  function knownCost(runs) {
    const priced = runs.filter((run) => run.usd != null);
    const total = priced.length ? priced.reduce((a, run) => a + run.usd, 0) : null;
    return { total, mean: priced.length ? total / priced.length : null, partial: priced.length < runs.length || priced.some((run) => run.price_partial) };
  }
  function costCell(run) {
    const total = (run.price_partial && run.usd !== null ? '≈ ' : '') + fmtUsd(run.usd);
    if (!run.category_usd) return total;
    const labels = { input: 'Standard input', cached_input: 'Cache reads', cache_write: 'Short-lived cache writes', cache_write_long: 'Long-lived cache writes', output: 'Output' };
    const detail = table([
      { label: 'Category', cell: (k) => labels[k] },
      { label: 'Priced tokens', num: true, cell: (k) => fmtNum(run.priced_tokens[k], 0) },
      { label: 'Cost (USD)', num: true, cell: (k) => detailedUsd(run.category_usd[k]) },
    ], Object.keys(labels));
    return h('details', {}, h('summary', { text: total, title: 'Token and cost breakdown' }), detail);
  }
  function fmtHours(sec) {
    if (sec === null || sec === undefined) return '—';
    if (sec < 3600) return fmtNum(sec / 60, 0) + ' min';
    return fmtNum(sec / 3600, 1) + ' h';
  }
  const shortNumber = new Intl.NumberFormat('en-GB', { maximumSignificantDigits: 3 });
  function elapsedLabel(hours) {
    if (hours >= 1) return shortNumber.format(hours) + ' h';
    if (hours * 60 >= 1) return shortNumber.format(hours * 60) + ' min';
    return shortNumber.format(hours * 3600) + ' s';
  }
  function fmtAxisValue(axis, raw) {
    if (axis === 't') return elapsedLabel(raw / 3600);
    if (axis === 'k') return fmtTokens(raw) + ' tokens';
    return raw > 0 && raw < 0.01 ? '$' + shortNumber.format(raw) : fmtUsd(raw);
  }
  const runLabel = (id) => {
    const m = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})/.exec(id);
    return m ? `${m[3]}/${m[2]} ${m[4]}:${m[5]}` : id.slice(0, 15);
  };

  // ---------- colors ----------
  const PROVIDER_NAMES = { openai: 'OpenAI', anthropic: 'Anthropic', google: 'Google' };
  let css = getComputedStyle(document.documentElement);
  const v = (name) => css.getPropertyValue(name).trim();
  function provider(pair) {
    if (pair.model.startsWith('gpt-')) return 'openai';
    if (pair.model.startsWith('claude-')) return 'anthropic';
    if (pair.model.startsWith('gemini-')) return 'google';
    return null;
  }
  function color(pair) {
    const org = provider(pair);
    return org ? v('--' + org) : v('--s' + (pair.slot ?? 0) % 8);
  }
  function dash(pair) { return pair.dashed ? '8 3 2 3 2 3' : DASHES[(pair.slot ?? 0) % DASHES.length]; }
  function orgIcon(pair) {
    const org = provider(pair);
    return org ? h('img', { class: 'org-icon', src: D.icons[org], alt: '', title: PROVIDER_NAMES[org] }) : swatch(pair);
  }
  function teamIcon(team) {
    const icon = D.team_icons?.[team.icon];
    if (!icon) return null;
    const title = icon.style === 'portrait' ? icon.label + ' · ' + team.name : 'Participating institution · ' + icon.label;
    const image = h('img', { class: 'team-icon ' + icon.style, src: icon.src, alt: icon.label, title, width: 24, height: 24 });
    if (!icon.portrait) return image;
    return h('button', { type: 'button', class: 'team-icon-button', 'aria-label': 'Change image for ' + team.name,
      'aria-pressed': 'false', on: { click: (event) => {
        const button = event.currentTarget;
        const showPortrait = button.getAttribute('aria-pressed') === 'false';
        const shown = showPortrait ? icon.portrait : icon;
        button.setAttribute('aria-pressed', String(showPortrait));
        image.className = 'team-icon ' + (showPortrait ? 'portrait' : icon.style);
        image.src = shown.src;
        image.alt = shown.label;
        image.title = showPortrait ? shown.label + ' · ' + team.name : title;
      } } }, image);
  }
  const swatch = (pair) => h('span', { class: 'swatch', style: `background:${color(pair)}` });

  // ---------- tooltip ----------
  const tip = h('div', { class: 'tooltip', role: 'status', hidden: true });
  document.body.appendChild(tip);
  function showTip(evt, title, rows) {
    tip.replaceChildren();
    if (title) tip.appendChild(h('div', { class: 'tt-title', text: title }));
    for (const r of rows) {
      const key = s('svg', { width: 16, height: 8 },
        r.marker ? s('circle', { cx: 8, cy: 4, r: 3.5, fill: r.color })
          : s('line', { x1: 0, x2: 16, y1: 4, y2: 4, stroke: r.color || v('--muted'), 'stroke-width': 2, 'stroke-dasharray': r.dash || null }));
      tip.appendChild(h('div', { class: 'tt-row' }, r.color ? key : null, h('b', { text: r.value }),
        h('span', { class: 'tt-label' }, r.label || '', r.detail ? h('small', { class: 'tt-detail', text: r.detail }) : null)));
    }
    tip.hidden = false;
    const pad = 14, w = tip.offsetWidth, ht = tip.offsetHeight;
    let x = evt.clientX + pad, y = evt.clientY + pad;
    if (x + w > window.innerWidth - 8) x = evt.clientX - w - pad;
    if (y + ht > window.innerHeight - 8) y = evt.clientY - ht - pad;
    tip.style.left = Math.max(4, x) + 'px';
    tip.style.top = Math.max(4, y) + 'px';
  }
  const hideTip = () => { tip.hidden = true; };

  // ---------- scales ----------
  function linear(d0, d1, r0, r1) {
    const k = (r1 - r0) / ((d1 - d0) || 1);
    const f = (x) => r0 + (x - d0) * k;
    f.inv = (p) => d0 + (p - r0) / k;
    f.domain = [d0, d1];
    f.ticks = (n) => niceTicks(d0, d1, n);
    return f;
  }
  function logScale(d0, d1, r0, r1) {
    const l0 = Math.log10(d0), l1 = Math.log10(Math.max(d1, d0 * 1.0001));
    const k = (r1 - r0) / (l1 - l0);
    const f = (x) => r0 + (Math.log10(Math.max(x, d0)) - l0) * k;
    f.inv = (p) => 10 ** (l0 + (p - r0) / k);
    f.domain = [d0, d1];
    f.log = true;
    f.ticks = () => {
      const out = [];
      for (let e = Math.floor(l0); e <= Math.ceil(l1); e++) {
        for (const m of (l1 - l0 < 2.5 ? [1, 2, 5] : [1])) {
          const t = m * 10 ** e;
          if (t >= d0 * 0.999 && t <= d1 * 1.001) out.push(t);
        }
      }
      return out;
    };
    return f;
  }
  function step(span, n) {
    const raw = span / Math.max(1, n);
    const p = 10 ** Math.floor(Math.log10(raw));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= raw) return m * p;
    return 10 * p;
  }
  function niceTicks(a, b, n) {
    if (!(b > a)) return [a];
    const st = step(b - a, n);
    const out = [];
    for (let t = Math.ceil(a / st - 1e-9) * st; t <= b + st * 1e-9; t += st) out.push(Math.round(t / st) * st + 0);
    return out;
  }
  function niceMax(x, n = 5) { if (!(x > 0)) return 1; const st = step(x, n); return Math.ceil(x / st - 1e-9) * st; }
  function tickLabel(t) {
    const a = Math.abs(t);
    if (a >= 1e6) return fmtNum(t / 1e6, 0) + ' M';
    if (a >= 10000) return fmtNum(t / 1000, 0) + ' k';
    if (a >= 100 || Number.isInteger(t)) return fmtNum(t, 0);
    if (a >= 1) return fmtNum(t, 1);
    return fmtNum(t, 2);
  }

  // ---------- data helpers ----------
  function runCurve(run, axis) {
    if (!run.axes[axis].ok || run.horizon[axis] === null) return null;
    const idx = { t: 0, k: 1, u: 2 }[axis];
    const horizon = run.horizon[axis];
    const rows = [[0, 0, null]];
    let best = 0;
    for (const p of run.points) {
      if (p[4] !== 'v' || p[3] === null || !(p[3] > best)) continue;
      best = p[3];
      const x = Math.min(p[idx] ?? 0, horizon);
      if (x === rows[rows.length - 1][0]) rows[rows.length - 1] = [x, best, p];
      else rows.push([x, best, p]);
    }
    if (rows[rows.length - 1][0] < horizon) rows.push([horizon, best, null]);
    return rows;
  }
  function stepAt(rows, x) {
    let lo = 0, hi = rows.length - 1;
    if (x < rows[0][0]) return null;
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (rows[mid][0] <= x) lo = mid; else hi = mid - 1; }
    return rows[lo][1];
  }
  function stepPath(pts, x, y) {
    if (!pts.length) return '';
    let d = `M${x(pts[0][0]).toFixed(1)},${y(pts[0][1]).toFixed(1)}`;
    for (let i = 1; i < pts.length; i++) d += `H${x(pts[i][0]).toFixed(1)}V${y(pts[i][1]).toFixed(1)}`;
    return d;
  }
  const visiblePairs = (panel) => PRIMARY.filter((p) => state.sel.has(p.key) && panel.pairs[p.key]);
  const panelMax = (panel, keys) => {
    let m = 0;
    for (const k of keys) { const s0 = panel.pairs[k]; if (s0) m = Math.max(m, s0.best, s0.mean + (s0.sd || 0)); }
    return m;
  };
  const winningTeam = (panel) => panel.history.available ? panel.history.teams[0] : null;
  const winner = (panel) => winningTeam(panel)?.score ?? null;
  const winnerShare = (score, reference) => score != null && reference > 0 ? score / reference : null;
  function rankLabel(r) { return r === null || r === undefined ? '—' : '#' + r; }
  const tokenKinds = {
    input: { label: 'Uncached input', color: '#2563eb', ink: '#fff' },
    cache: { label: 'Cached input', color: '#f59e0b', ink: '#382400' },
    cacheUnknown: { label: 'Input with unknown cache status', color: '#a78bfa', ink: '#241944' },
    output: { label: 'Output', color: '#14b8a6', ink: '#063f38' },
    unknown: { label: 'Unclassified', color: '#89929b', ink: '#131a20', unclassified: true },
  };
  function breakdownParts(b, total) {
    if (!b) return [{ ...tokenKinds.unknown, value: total }];
    const cached = Math.min(b.cached_input || 0, b.input);
    const cacheUnknown = Math.min(b.input_with_unknown_cache || 0, b.input - cached);
    const parts = [
      { ...tokenKinds.input, value: b.input - cached - cacheUnknown },
      { ...tokenKinds.cache, value: cached },
      { ...tokenKinds.output, value: b.output },
    ];
    if (cacheUnknown > 0) parts.push({ ...tokenKinds.cacheUnknown, value: cacheUnknown });
    // A legacy run can report a known total without a complete classification.
    const remainder = total - (b.input + b.output);
    if (remainder < -0.00001) return [{ ...tokenKinds.unknown, value: total }];
    if (remainder > 0.00001) parts.push({ ...tokenKinds.unknown, value: remainder });
    return parts;
  }
  // ---------- chart frame ----------
  // Charts are drawn at the size they are shown, so text keeps its real size.
  function widthFor(cols, stackAt = 1100) {
    const n = matchMedia(`(max-width: ${stackAt}px)`).matches ? 1 : cols;
    const cardWidth = (view.clientWidth - 16 * (n - 1)) / n;
    const inset = parseFloat(v('--card-inset')) + 1; // horizontal padding and border
    return Math.max(320, Math.round(cardWidth - 2 * inset));
  }
  const heightFor = (w, lo = 260, hi = 360) => Math.round(Math.min(hi, Math.max(lo, w * 0.6)));
  function frame(opts) {
    const W = opts.width || 640, H = opts.height || 340;
    const m = Object.assign({ top: 14, right: 18, bottom: 42, left: 58 }, opts.margin || {});
    const svg = s('svg', { class: 'chart', viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': opts.title || '' });
    const plot = { x0: m.left, x1: W - m.right, y0: H - m.bottom, y1: m.top };
    return { svg, W, H, m, plot };
  }
  function axes(f, x, y, opts) {
    const { svg, plot } = f;
    const g = s('g', {});
    const yt = opts.yTicks || y.ticks(5);
    for (const t of yt) {
      const py = y(t);
      g.appendChild(s('line', { x1: plot.x0, x2: plot.x1, y1: py, y2: py, stroke: v('--grid'), 'stroke-width': 1 }));
      g.appendChild(s('text', { x: plot.x0 - 8, y: py + 4, 'text-anchor': 'end', 'font-size': 11, fill: v('--muted'), text: (opts.yFmt || tickLabel)(t) }));
    }
    const xt = opts.xTicks || x.ticks(6);
    for (const t of xt) {
      const px = x(t);
      if (opts.xGrid) g.appendChild(s('line', { x1: px, x2: px, y1: plot.y0, y2: plot.y1, stroke: v('--grid'), 'stroke-width': 1 }));
      g.appendChild(s('text', { x: px, y: plot.y0 + 16, 'text-anchor': 'middle', 'font-size': 11, fill: v('--muted'), text: (opts.xFmt || tickLabel)(t) }));
    }
    g.appendChild(s('line', { x1: plot.x0, x2: plot.x1, y1: plot.y0, y2: plot.y0, stroke: v('--axis'), 'stroke-width': 1 }));
    if (opts.xLabel) g.appendChild(s('text', { x: (plot.x0 + plot.x1) / 2, y: opts.xLabelY ?? f.H - 6, 'text-anchor': 'middle', 'font-size': 12, fill: v('--ink-2'), text: opts.xLabel }));
    if (opts.yLabel) g.appendChild(s('text', { x: 12, y: (plot.y0 + plot.y1) / 2, transform: `rotate(-90 12 ${(plot.y0 + plot.y1) / 2})`, 'text-anchor': 'middle', 'font-size': 12, fill: v('--ink-2'), text: opts.yLabel }));
    svg.appendChild(g);
  }
  function svgPoint(svg, evt) {
    const pt = svg.createSVGPoint();
    pt.x = evt.clientX; pt.y = evt.clientY;
    const ctm = svg.getScreenCTM();
    return ctm ? pt.matrixTransform(ctm.inverse()) : { x: 0, y: 0 };
  }
  function interactiveMarker(onTip, ...shapes) {
    const g = s('g', { class: 'marker', tabindex: 0 }, ...shapes);
    if (onTip) {
      g.addEventListener('pointerenter', (e) => { e.stopPropagation(); onTip(e); });
      g.addEventListener('pointermove', (e) => { e.stopPropagation(); onTip(e); });
      g.addEventListener('pointerleave', hideTip);
      g.addEventListener('focus', () => { const b = g.getBoundingClientRect(); onTip({ clientX: b.right, clientY: b.bottom }); });
      g.addEventListener('blur', hideTip);
    }
    return g;
  }
  function marker(cx, cy, fill, r, onTip) {
    return interactiveMarker(onTip,
      s('circle', { cx, cy, r: r + 2, fill: v('--surface') }),
      s('circle', { cx, cy, r, fill }),
      s('circle', { cx, cy, r: Math.max(10, r + 6), fill: 'transparent' }));
  }
  // Crosshair: vertical hairline that snaps to the pointer X and lists every series.
  function crosshair(f, x, series, axis) {
    const { svg, plot } = f;
    const line = s('line', { y1: plot.y1, y2: plot.y0, stroke: v('--axis'), 'stroke-width': 1, visibility: 'hidden' });
    svg.appendChild(line);
    const zone = s('rect', { x: plot.x0, y: plot.y1, width: plot.x1 - plot.x0, height: plot.y0 - plot.y1, fill: 'transparent' });
    svg.insertBefore(zone, svg.firstChild);
    svg.addEventListener('pointermove', (e) => {
      if (e.target.closest && e.target.closest('.marker')) return;
      const p = svgPoint(svg, e);
      if (p.x < plot.x0 || p.x > plot.x1 || p.y < plot.y1 - 4 || p.y > plot.y0 + 4) { line.setAttribute('visibility', 'hidden'); hideTip(); return; }
      const xv = x.inv(p.x);
      line.setAttribute('x1', p.x); line.setAttribute('x2', p.x); line.setAttribute('visibility', 'visible');
      const rows = series
        .map((sr) => ({ sr, val: stepAt(sr.rows, xv), end: sr.rows[sr.rows.length - 1][0] }))
        .filter((r) => r.val !== null && xv <= r.end * 1.0001)
        .sort((a, b) => b.val - a.val)
        .map((r) => ({ color: r.sr.color, dash: r.sr.dash, value: fmtScore(r.val), label: r.sr.label }));
      showTip(e, fmtAxisValue(axis, xv * AXES[axis].scale), rows.length ? rows : [{ value: '—', label: 'No data at this point' }]);
    });
    svg.addEventListener('pointerleave', () => { line.setAttribute('visibility', 'hidden'); hideTip(); });
  }
  function legend(items) {
    return h('div', { class: 'legend' }, items.map((it) => h('span', {},
      s('svg', { width: 18, height: 10 }, it.marker
        ? s('circle', { cx: 9, cy: 5, r: 4, fill: it.color })
        : s('line', { x1: 1, x2: 17, y1: 5, y2: 5, stroke: it.color, 'stroke-width': it.width || 2, 'stroke-dasharray': it.dash || null })),
      it.label)));
  }
  function exportButton(getSvg, name) {
    return h('button', {
      class: 'icon-btn', type: 'button', title: 'Download chart as SVG', text: 'SVG',
      on: { click: () => {
        const svg = getSvg();
        if (!svg) return;
        const clone = svg.cloneNode(true);
        clone.setAttribute('style', `background:${v('--surface')};font-family:system-ui,sans-serif`);
        const blob = new Blob([new XMLSerializer().serializeToString(clone)], { type: 'image/svg+xml' });
        const a = h('a', { href: URL.createObjectURL(blob), download: (svg.dataset.exportName || name) + '.svg' });
        document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(a.href), 2000);
      } },
    });
  }
  let expandedChart = null;
  function expandChart(chart, opener, title, sub, legend) {
    const dialog = h('dialog', { class: 'chart-dialog', 'aria-labelledby': 'expanded-chart-title' });
    const place = h('div', { 'aria-hidden': 'true', style: `height:${chart.getBoundingClientRect().height}px` });
    function close() {
      hideTip();
      dialog.close();
      place.replaceWith(chart);
      document.body.appendChild(tip);
      dialog.remove();
      expandedChart = null;
      opener.focus({ preventScroll: true });
    }
    hideTip();
    // Move the live chart so its controls and tooltips also work in the dialog.
    chart.replaceWith(place);
    dialog.append(h('div', { class: 'chart-dialog-content' },
      h('header', { class: 'chart-dialog-head' },
        h('div', {}, h('h2', { id: 'expanded-chart-title', text: title }), sub ? h('p', { text: sub }) : null),
        h('button', { type: 'button', class: 'chart-close', autofocus: true, text: 'Close', on: { click: close } })),
      h('div', { class: 'chart-dialog-plot' }, chart), legend), tip);
    dialog.addEventListener('cancel', (e) => { e.preventDefault(); close(); });
    dialog.addEventListener('click', (e) => { if (e.target === dialog) close(); });
    expandedChart = { id: opener.id, close };
    document.body.appendChild(dialog);
    dialog.showModal();
  }
  function card(title, sub, body, opts = {}) {
    const charts = body.matches('svg.chart') ? [body] : [...body.querySelectorAll('svg.chart')];
    const activeChart = () => charts.find((svg) => !svg.closest('[hidden]'));
    function open() {
      const chart = opts.zoomBody ? body : activeChart();
      if (!chart || expandedChart) return;
      const legend = opts.zoomPairs ? pairLegend(opts.zoomPairs) : !opts.zoomBody && body.querySelector('.legend')?.cloneNode(true);
      expandChart(chart, expandButton, title, sub, legend);
    }
    const expandButton = state.tab !== 'overview' && (charts.length || opts.zoomBody) ? h('button', { id: `zoom-${state.tab}-${opts.file}`, type: 'button', class: 'icon-btn',
      'aria-haspopup': 'dialog', 'aria-label': 'Enlarge ' + title, text: 'Enlarge', on: { click: open } }) : null;
    const download = charts.length && !opts.noExport ? exportButton(activeChart, opts.file || 'chart') : null;
    for (const chart of charts) {
      const box = chart.viewBox.baseVal;
      const width = box.width, height = box.height;
      chart.setAttribute('viewBox', `0 0 ${width} ${height + 24}`);
      if (!chart.getAttribute('aria-label')) chart.setAttribute('aria-label', title);
      chart.appendChild(s('g', { class: 'chart-signature', 'aria-hidden': 'true' },
        s('image', { href: D.icons['gtoc-bench'], x: width - 101, y: height + 3, width: 17, height: 17 }),
        s('text', { x: width - 78, y: height + 16, fill: v('--ink-2'), 'font-size': 12, 'font-weight': 600, text: 'GTOC-Bench' })));
      if (expandButton) {
        chart.classList.add('expandable');
        chart.addEventListener('click', open);
      }
    }
    if (download && opts.zoomBody) {
      const updateDownload = () => { download.disabled = !activeChart(); };
      updateDownload();
      body.addEventListener('change', updateDownload);
    }
    return h('div', { class: 'card chart-card' + (opts.wide ? ' wide' : '') },
      h('div', { class: 'card-head' },
        h('div', { class: 'chart-heading' }, h('h3', { text: title }), sub ? h('p', { class: 'sub', text: sub }) : null),
        h('div', { class: 'tools' }, opts.tools || null, download, expandButton), opts.controls),
      body,
      opts.foot ? h('div', { class: 'card-foot' }, opts.foot) : null);
  }
  function seg(options, current, onPick) {
    return h('div', { class: 'seg', role: 'group' }, options.map(([val, label]) => h('button', {
      type: 'button', 'aria-pressed': String(val === current), text: label, on: { click: () => onPick(val) },
    })));
  }

  function drawWinner(f, y, team, unit) {
    const py = y(team.score), x = f.plot.x0 + 4;
    const icon = D.team_icons?.[team.icon];
    const caption = 'Historical winner · ' + rawScore.format(team.score) + ' ' + unit;
    const labelX = icon ? x + 30 : x;
    f.svg.appendChild(s('g', { class: 'winner-reference', role: 'img', 'aria-label': team.name + ' · ' + caption, 'pointer-events': 'none' },
      s('title', { text: team.name + ' · ' + caption }),
      s('line', { x1: f.plot.x0, x2: f.plot.x1, y1: py, y2: py, stroke: v('--ink-2'), 'stroke-width': 1.5, 'stroke-dasharray': '6 4' }),
      icon ? s('rect', { x, y: py - 29, width: 24, height: 24, rx: 4, fill: '#fff' }) : null,
      icon ? s('image', { href: icon.src, x: x + 1, y: py - 28, width: 22, height: 22 }) : null,
      s('g', { stroke: v('--surface'), 'stroke-width': 3, 'paint-order': 'stroke', 'stroke-linejoin': 'round' },
        s('text', { x: labelX, y: py - 19, 'font-size': 10.5, fill: v('--ink-2'), text: caption }),
        s('text', { x: labelX, y: py - 5, 'font-size': 12, 'font-weight': 600, fill: v('--ink'), text: team.name }))));
    return [x, py - 31, labelX - x + Math.max(caption.length * 6, team.name.length * 7), 31];
  }

  const zeroProgress = 'All values are zero. Switch to a linear scale to see them.';
  function progressScale(plot, axis, positions, timeLimit = 0) {
    let first = Infinity, last = timeLimit;
    for (const value of positions) {
      if (value > 0) {
        first = Math.min(first, value);
        last = Math.max(last, value);
      }
    }
    if (!state.log) return linear(0, axis === 't' ? last || 1 / 3600 : niceMax(last), plot.x0, plot.x1);
    // Start at one minute unless an earlier observation needs to be shown.
    let start = axis === 't'
      ? (first * 3600 >= 60 ? 60 : 10 ** Math.floor(Math.log10(first * 3600))) / 3600
      : 10 ** Math.floor(Math.log10(first));
    if (last <= start * 1.0001) start /= 10;
    return logScale(start, last, plot.x0, plot.x1);
  }
  function logTimeTicks(x) {
    const [start, end] = x.domain;
    const seconds = [1, 5, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400, 28800, 43200, 86400];
    const candidates = [...seconds.map((s) => s / 3600), ...x.ticks().filter((h) => h < 1 / 3600 || h > 24)];
    const ticks = [start];
    for (const hour of candidates.sort((a, b) => a - b)) {
      if (hour > start && hour < end && x(hour) - x(ticks.at(-1)) >= 46 && x(end) - x(hour) >= 46) ticks.push(hour);
    }
    ticks.push(end);
    return ticks;
  }
  function progressAxes(f, panel, x, axis, highestScore) {
    const team = winningTeam(panel);
    const y = linear(0, niceMax(Math.max(highestScore, team?.score ?? 0) * 1.04), f.plot.y0, f.plot.y1);
    const logTime = axis === 't' && x.log;
    axes(f, x, y, { xLabel: (logTime ? 'Active time' : AXES[axis].label) + (x.log ? ' · log scale' : ''), yLabel: 'Score (' + panel.unit + ')',
      xTicks: axis === 't' ? (logTime ? logTimeTicks(x) : niceTicks(0, x.domain[1], Math.min(8, Math.ceil(x.domain[1])))) : null,
      xFmt: logTime ? elapsedLabel : x.log ? shortNumber.format : undefined });
    if (team) drawWinner(f, y, team, panel.unit);
    return y;
  }

  function progressChart(panel, axis, keys, width) {
    const series = [], missing = [], partial = [];
    for (const key of keys) {
      const pair = PAIRS[key], sum = panel.pairs[key], curve = sum.curves[axis];
      const rows = (curve.rows || []).map(([value, mean]) => [value / AXES[axis].scale, mean]);
      if (!rows.length || (state.log && rows.at(-1)[0] <= 0)) {
        missing.push({ label: pair.label, reason: curve.reason || (rows.length ? zeroProgress : 'No progress data') });
        continue;
      }
      const sample = curve.n === sum.n ? String(sum.n) : curve.n + '/' + sum.n;
      if (curve.partial) partial.push(pair.model_name + ' (' + sample + ')');
      series.push({ rows, color: color(pair), dash: dash(pair), label: pair.label + ' · n=' + sample });
    }
    if (!series.length) return h('div', {}, h('p', { class: 'empty progress-empty', style: 'aspect-ratio:' + width + '/' + (heightFor(width) + 24),
      text: 'No curves for the selected models on this axis.' }), notesFor(missing, []));
    const f = frame({ width, height: heightFor(width), margin: { top: 48 }, title: panel.label + ' · Progress by ' + AXES[axis].name.toLowerCase() });
    f.svg.dataset.exportName = panel.id + '-progress-' + AXES[axis].name.toLowerCase();
    const last = series.map((sr) => sr.rows.at(-1));
    const x = progressScale(f.plot, axis, series.flatMap((sr) => sr.rows.map((r) => r[0])), axis === 't' ? panel.wall_hours : 0);
    const y = progressAxes(f, panel, x, axis, Math.max(...last.map((row) => row[1])));
    for (const sr of series) {
      f.svg.appendChild(s('path', { class: 'mean-curve', d: stepPath(sr.rows, x, y), fill: 'none', stroke: sr.color,
        'stroke-width': 2, 'stroke-dasharray': sr.dash || null, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
      if (sr.rows.length === 1) f.svg.appendChild(s('circle', { cx: x(sr.rows[0][0]), cy: y(sr.rows[0][1]), r: 2.5, fill: sr.color }));
    }
    crosshair(f, x, series, axis);
    return h('div', {}, f.svg, notesFor(missing, partial));
  }

  function progressLogControl(id) {
    const input = h('input', { id, type: 'checkbox', checked: state.log, on: { change: (event) => {
      state.log = event.target.checked;
      render();
      document.getElementById(id)?.focus({ preventScroll: true });
    } } });
    return h('label', { class: 'toggle' }, input, 'Log scale');
  }
  function progressCard(panel, keys, width) {
    const id = 'progress-' + state.tab + '-' + panel.id;
    const current = state.progressAxis[id] || 't';
    const picker = h('fieldset', { class: 'progress-switch', 'aria-label': 'Progress axis' });
    const views = Object.entries(AXES).map(([axis, spec]) => {
      const pane = progressChart(panel, axis, keys, width);
      pane.id = id + '-' + axis;
      pane.hidden = axis !== current;
      const input = h('input', { type: 'radio', name: id, value: axis, checked: axis === current, 'aria-controls': pane.id,
        on: { change: () => {
          state.progressAxis[id] = axis;
          for (const view of views) view.hidden = view !== pane;
          hideTip();
        } } });
      picker.appendChild(h('label', {}, input, h('span', { text: spec.name })));
      return pane;
    });
    const body = h('div', { class: 'progress-views' }, ...views, h('div', { class: 'progress-controls' }, picker, progressLogControl(id + '-log')));
    return card('Score over the run', 'Mean best score so far for each agent–model pair', body,
      { file: panel.id + '-progress', zoomBody: true, zoomPairs: keys });
  }
  function notesFor(missing, partial) {
    if (!missing.length && !partial.length) return null;
    return h('div', { class: 'card-foot' },
      Object.entries(missing.reduce((acc, m) => { (acc[m.reason] = acc[m.reason] || []).push(m.label); return acc; }, {}))
        .map(([reason, labels]) => h('p', { text: `No curve on this axis: ${labels.join(', ')}. ${reason}.` })),
      partial.length ? h('details', { class: 'more' }, h('summary', { text: 'Pairs with partial coverage' }),
        h('p', { text: partial.join(' · ') })) : null);
  }

  // ---------- score vs mean cost with Pareto frontier ----------
  const paretoText = document.createElement('canvas').getContext('2d');
  function paretoTextWidth(text, size) {
    paretoText.font = size + 'px system-ui, sans-serif';
    return Math.ceil(paretoText.measureText(text).width);
  }
  function agentGlyph(pair, cx, cy, size) {
    const mark = D.agent_marks[pair.agent];
    if (!mark) {
      const initials = pair.agent_name.split(/[\s_-]+/).slice(0, 2).map((w) => w[0]).join('').toUpperCase();
      return s('text', { x: cx, y: cy + 4, 'text-anchor': 'middle', 'font-size': 12, 'font-weight': 700, fill: v('--ink'), text: initials });
    }
    return s('svg', { x: cx - size / 2, y: cy - size / 2, width: size, height: size, viewBox: mark.viewBox, 'aria-hidden': 'true' },
      s('path', { d: mark.path, fill: mark.color, stroke: pair.agent === 'codex' ? v('--codex-outline') : 'none',
        'stroke-width': 2.8, 'stroke-linejoin': 'round', 'paint-order': 'stroke' }));
  }
  function paretoAgentLegend(points, width) {
    const agents = new Map(points.map(({ pair }) => [pair.agent, pair]));
    const rows = [[]];
    let used = 0;
    for (const pair of agents.values()) {
      const itemWidth = 24 + paretoTextWidth(pair.agent_name, 12);
      if (used && used + 20 + itemWidth > width - 12) { rows.push([]); used = 0; }
      const x = used ? used + 20 : 0;
      used = x + itemWidth;
      rows.at(-1).push({ pair, x, end: used });
    }
    const el = s('g', { class: 'pareto-agent-legend', role: 'list', 'aria-label': 'Agents' });
    rows.forEach((row, i) => {
      const start = (width - row.at(-1).end) / 2;
      const cy = i * 23 + 15;
      for (const { pair, x } of row) {
        el.appendChild(s('g', { role: 'listitem', 'aria-label': pair.agent_name, 'data-agent': pair.agent },
          agentGlyph(pair, start + x + 9, cy, 18),
          s('text', { x: start + x + 24, y: cy + 4, 'font-size': 12, fill: v('--ink-2'), text: pair.agent_name })));
      }
    });
    return { el, height: rows.length * 23 + 4 };
  }
  function paretoLabelBox(plot, placed, cx, cy, label) {
    const w = paretoTextWidth(label, 11) + 4, h = 16;
    const xs = new Set(), ys = new Set();
    const addX = (x) => xs.add(Math.max(plot.x0, Math.min(plot.x1 - w, x)));
    const addY = (y) => ys.add(Math.max(plot.y1, Math.min(plot.y0 - h, y)));
    [cx + 13, cx - w - 13, cx - w / 2, plot.x0, plot.x1 - w].forEach(addX);
    [cy - h / 2, cy - h - 12, cy + 12, plot.y1, plot.y0 - h].forEach(addY);
    // The free space beside another icon or label can be far from a cluster,
    // especially near zero on the linear cost axis.
    for (const [left, top, width, height] of placed) {
      addX(left - w - 2); addX(left + width + 2);
      addY(top - h - 2); addY(top + height + 2);
    }
    let best, penalty = Infinity;
    for (const left of xs) for (const top of ys) {
      let overlap = 0;
      for (const [bx, by, bw, bh] of placed) {
        overlap += Math.max(0, Math.min(left + w, bx + bw) - Math.max(left, bx))
          * Math.max(0, Math.min(top + h, by + bh) - Math.max(top, by));
      }
      const gapX = Math.max(left - cx, cx - left - w, 0), gapY = Math.max(top - cy, cy - top - h, 0);
      const score = overlap * 1000 + Math.hypot(gapX, gapY)
        + 0.16 * Math.abs(top + h / 2 - cy) + 0.02 * Math.abs(left + w / 2 - cx);
      if (score < penalty) { best = [left, top, w, h]; penalty = score; }
    }
    return best;
  }
  function scatterChart(points, opts) {
    const W = Math.max(opts.width, opts.minWidth || 0);
    const priced = points.filter((p) => Number.isFinite(p.x) && p.x >= 0 && Number.isFinite(p.y));
    const inRange = priced.filter((p) => p.x <= (opts.maxCost ?? Infinity));
    const pts = opts.log ? inRange.filter((p) => p.x > 0) : inRange;
    const zeroCosts = inRange.filter((p) => opts.log && p.x === 0);
    const zeroNote = zeroCosts.length
      ? 'Zero cost · ' + zeroCosts.map((p) => p.pair.label).join(', ') + '. Switch to a linear scale to see these results.' : null;
    if (!pts.length) {
      const text = zeroNote || (priced.length ? `No selected pair costs ${fmtUsd(opts.maxCost)} or less per run.`
        : 'No cost data for the selected pairs.');
      return { el: h('p', { class: 'empty', text }), svg: null };
    }
    const agents = paretoAgentLegend(pts, W);
    const f = frame({ width: W, height: opts.height || heightFor(W), margin: { top: opts.team ? 48 : 36, right: 28, bottom: 42 + agents.height },
      title: opts.yLabel + ' vs. mean API cost per run (' + (opts.log ? 'log' : 'linear') + ' scale)' });
    if (opts.minWidth) f.svg.style.minWidth = opts.minWidth + 'px';
    const xs = pts.map((p) => p.x), ys = pts.map((p) => p.y);
    const { x0, x1, y0, y1 } = f.plot;
    const minCost = Math.min(...xs), maxCost = Math.max(...xs);
    const x = opts.log ? logScale(10 ** Math.floor(Math.log10(minCost)), opts.maxCost ?? 10 ** Math.ceil(Math.log10(maxCost * 1.01)), x0, x1)
      : linear(0, opts.maxCost ?? niceMax(maxCost), x0, x1);
    const peak = Math.max(...ys, opts.team?.score ?? opts.refLine?.value ?? 0);
    const upper = opts.minYMax != null && peak <= opts.minYMax ? opts.minYMax : niceMax(peak * 1.05);
    const y = linear(0, upper, y0, y1);
    f.svg.appendChild(s('rect', { class: 'pareto-zone', x: x0, y: y1, width: (x1 - x0) / 2, height: (y0 - y1) / 2, fill: v('--pareto-zone') },
      s('title', { text: 'Upper half of the score axis and lower half of the cost axis.' })));
    f.svg.appendChild(s('g', { fill: v('--ink-2'), 'font-size': 11 },
      s('rect', { x: x0, y: 6, width: 14, height: 11, rx: 2, fill: v('--pareto-zone'), stroke: v('--zone-edge') }),
      s('text', { x: x0 + 20, y: 16, text: 'High score, low cost' }),
      s('line', { x1: x0 + 140, x2: x0 + 158, y1: 12, y2: 12, stroke: v('--ink-2'), 'stroke-width': 2, 'stroke-dasharray': '1 4', 'stroke-linecap': 'round' }),
      s('text', { x: x0 + 165, y: 16, text: 'Pareto frontier' })));
    const xTicks = opts.maxCost == null ? undefined
      : [...x.ticks(6).filter((value) => x1 - x(value) > 32), opts.maxCost];
    axes(f, x, y, { xLabel: 'Mean API cost per run (USD) · ' + (x.log ? 'log' : 'linear'), xLabelY: y0 + 34, yLabel: opts.yLabel, xTicks,
      xGrid: true, xFmt: (value) => '$' + tickLabel(value), yFmt: opts.yFmt, yTicks: opts.minYMax ? y.ticks(6) : undefined });
    const winnerBox = opts.team ? drawWinner(f, y, opts.team, opts.unit) : null;
    const g = s('g', {});
    if (opts.refLine) {
      const py = y(opts.refLine.value);
      g.appendChild(s('line', { x1: f.plot.x0, x2: f.plot.x1, y1: py, y2: py, stroke: v('--muted'), 'stroke-width': 1, 'stroke-dasharray': '3 3' }));
      g.appendChild(s('text', { x: f.plot.x0 + 4, y: py - 4, 'font-size': 10.5, fill: v('--muted'), text: opts.refLine.label }));
    }
    // Pareto frontier: points not beaten by a cheaper (or equal) point with a higher score.
    const frontier = [...pts].sort((a, b) => a.x - b.x || b.y - a.y).reduce((acc, p) => {
      if (!acc.length || p.y > acc[acc.length - 1].y) acc.push(p);
      return acc;
    }, []);
    if (frontier.length > 1) {
      let d = `M${x(frontier[0].x)},${y(frontier[0].y)}`;
      for (let i = 1; i < frontier.length; i++) d += `L${x(frontier[i].x)},${y(frontier[i].y)}`;
      g.appendChild(s('path', { d, fill: 'none', class: 'pareto-frontier', stroke: v('--ink-2'), 'stroke-width': 2, 'stroke-dasharray': '1 5', 'stroke-linecap': 'round' }));
    }
    const placed = pts.map((p) => [x(p.x) - 10, y(p.y) - 10, 20, 20]);
    if (winnerBox) placed.push(winnerBox);
    if (opts.refLine) placed.push([x0, y(opts.refLine.value) - 15, paretoTextWidth(opts.refLine.label, 11) + 8, 15]);
    const leaders = s('g', { stroke: v('--muted'), 'stroke-opacity': 0.72, 'pointer-events': 'none' });
    g.appendChild(leaders);
    for (const p of pts) {
      const cx = x(p.x), cy = y(p.y);
      const label = p.pair.model_name;
      const point = interactiveMarker((e) => showTip(e, label, p.rows),
        s('rect', { x: cx - 11, y: cy - 11, width: 22, height: 22, fill: 'transparent' }), agentGlyph(p.pair, cx, cy, 19));
      point.setAttribute('data-agent', p.pair.agent);
      point.setAttribute('aria-label', [p.pair.label, ...p.rows.map((r) => r.value + ' ' + r.label)].join(' · '));
      g.appendChild(point);
      const box = paretoLabelBox(f.plot, placed, cx, cy, label);
      placed.push(box);
      const [left, top, w, hgt] = box;
      const tx = Math.max(left, Math.min(cx, left + w)), ty = Math.max(top + 2, Math.min(cy, top + hgt - 2));
      const distance = Math.hypot(tx - cx, ty - cy);
      if (distance > 15) leaders.appendChild(s('line', { x1: cx + (tx - cx) * 10 / distance,
        y1: cy + (ty - cy) * 10 / distance, x2: tx, y2: ty }));
      point.appendChild(s('text', { class: 'pareto-label', x: left + 2, y: top + 12, 'font-size': 11, fill: v('--ink'),
        stroke: v('--surface'), 'stroke-width': 3, 'paint-order': 'stroke', text: label }));
    }
    agents.el.setAttribute('transform', `translate(0 ${f.H - agents.height})`);
    f.svg.append(g, agents.el);
    return { el: h('div', {}, h('div', { class: 'chart-scroll' }, f.svg),
      zeroNote ? h('p', { class: 'card-foot', text: zeroNote }) : null), svg: f.svg };
  }

  function paretoCard(title, subtitle, points, opts) {
    const logView = scatterChart(points, { ...opts, log: true });
    const linearView = scatterChart(points, { ...opts, log: false });
    const toggle = h('button', { type: 'button', class: 'axis-toggle', text: 'Log cost axis', on: { click: () => {
      if (state.linearParetos.has(opts.file)) state.linearParetos.delete(opts.file);
      else state.linearParetos.add(opts.file);
      update();
    } } });
    const body = h('div', {}, linearView.svg ? h('div', { class: 'pareto-controls' }, toggle) : null, logView.el, linearView.el);
    function update() {
      const log = !state.linearParetos.has(opts.file);
      toggle.setAttribute('aria-pressed', String(log));
      logView.el.hidden = !log;
      linearView.el.hidden = log;
      hideTip();
      body.dispatchEvent(new Event('change'));
    }
    update();
    return card(title, subtitle, body, { file: opts.file, zoomBody: Boolean(linearView.svg), foot: opts.foot });
  }

  // ---------- mini marks inside table cells ----------
  function runStrip(sum, max, pair) {
    const W = 120, H = 18, x = linear(0, max || 1, 4, W - 4);
    const svg = s('svg', { width: W, height: H, viewBox: `0 0 ${W} ${H}`, 'aria-hidden': 'true' });
    svg.appendChild(s('line', { x1: 4, x2: W - 4, y1: H / 2, y2: H / 2, stroke: v('--grid'), 'stroke-width': 1 }));
    for (const id of sum.runs) svg.appendChild(s('circle', { cx: x(D.runs[id].best), cy: H / 2, r: 3.5, fill: color(pair), stroke: v('--surface'), 'stroke-width': 1.5 }));
    svg.appendChild(s('line', { x1: x(sum.mean), x2: x(sum.mean), y1: 2, y2: H - 2, stroke: v('--ink'), 'stroke-width': 1.5 }));
    return svg;
  }
  const cacheShare = (b) => (b?.input && !b.input_with_unknown_cache ? Math.min(b.cached_input || 0, b.input) / b.input : null);
  const fmtPct = (x, digits = 0) => (x == null ? '—' : fmtNum(100 * x, digits) + '%');
  function tokenTitle(parts, total) {
    return parts.map((p) => `${p.label}: ${fmtTokens(p.value)}`).join('\n') + `\nTotal: ${fmtTokens(total)}`;
  }

  // ---------- sortable table ----------
  function table(columns, rows, opts = {}) {
    let sortCol = opts.sortCol ?? null, dir = opts.dir || 'desc';
    const wrap = h('div', { class: opts.stacked ? 'table-wrap leaderboard-wrap' : 'table-wrap' });
    const groups = [];
    for (const c of columns) {
      if (c.group && groups.at(-1)?.label === c.group) groups.at(-1).span++;
      else groups.push({ label: c.group, span: 1 });
    }
    const grouped = groups.some((g) => g.label);
    const fullLabel = (c) => c.group ? c.group + ' · ' + c.label : c.label;
    const sortSelect = opts.stacked ? h('select', { on: { change: (e) => {
      const [index, direction] = e.target.value.split(':');
      sortCol = Number(index);
      dir = direction;
      draw();
    } } }, columns.flatMap((c, i) => c.sort ? ['desc', 'asc'].map((direction) =>
      h('option', { value: i + ':' + direction, text: fullLabel(c) + (direction === 'desc' ? ' ↓' : ' ↑') })) : [])) : null;
    const sortControl = sortSelect ? h('label', { class: 'leaderboard-sort' }, 'Sort by', sortSelect) : null;
    function draw() {
      const data = [...rows];
      if (sortCol !== null) {
        const col = columns[sortCol];
        data.sort((a, b) => {
          const va = col.sort(a), vb = col.sort(b);
          if (va === null || va === undefined) return 1;
          if (vb === null || vb === undefined) return -1;
          return dir === 'desc' ? (vb > va ? 1 : vb < va ? -1 : 0) : (va > vb ? 1 : va < vb ? -1 : 0);
        });
      }
      const headers = columns.map((c, i) => h('th', {
        class: (c.num ? 'num ' : '') + (c.sort ? 'sortable' : ''),
        scope: 'col',
        rowspan: grouped && !c.group ? 2 : null,
        title: c.title || null,
        'aria-sort': sortCol === i ? (dir === 'desc' ? 'descending' : 'ascending') : null,
        on: c.sort ? { click: () => { if (sortCol === i) dir = dir === 'desc' ? 'asc' : 'desc'; else { sortCol = i; dir = c.dir || 'desc'; } draw(); } } : null,
      }, c.label));
      let thead;
      if (grouped) {
        let index = 0;
        thead = h('thead', {}, h('tr', {}, groups.map((g) => {
          const first = index;
          index += g.span;
          return g.label ? h('th', { colspan: g.span, scope: 'colgroup', class: 'column-group', text: g.label }) : headers[first];
        })), h('tr', {}, headers.filter((_, i) => columns[i].group)));
      } else {
        thead = h('thead', {}, opts.groups ? h('tr', { class: 'edition-head' }, h('td', {}),
          opts.groups.map((name) => h('th', { colspan: 2, scope: 'colgroup', text: name }))) : null, h('tr', {}, headers));
      }
      const tbody = h('tbody', { role: opts.stacked ? 'rowgroup' : null }, data.map((r, idx) => {
        const tr = h('tr', { class: opts.rowClass ? opts.rowClass(r) : null, role: opts.stacked ? 'row' : null }, columns.map((c, i) => {
          const content = c.cell(r, idx);
          return h('td', { class: (c.num ? 'num ' : '') + (c.cls || ''), title: c.cellTitle ? c.cellTitle(r) : null,
            role: opts.stacked ? 'cell' : null },
          opts.stacked && i > 1 ? h('span', { class: 'stacked-label', text: fullLabel(c) }) : null, content);
        }));
        if (opts.onRow) tr.addEventListener('click', () => opts.onRow(r));
        return tr;
      }));
      if (sortSelect) sortSelect.value = sortCol + ':' + dir;
      const grid = h('table', { class: opts.cls || '', role: opts.stacked ? 'table' : null },
        grouped ? groups.map((g) => h('colgroup', { span: g.span })) : null, thead, tbody);
      if (wrap.lastElementChild) wrap.lastElementChild.replaceWith(grid);
      else add(wrap, [sortControl, grid]);
    }
    draw();
    return wrap;
  }
  function pairCell(pair, extra, inspect) {
    const name = [h('span', { text: pair.model_name }), ' ', h('span', { class: 'agent', text: '· ' + pair.agent_name })];
    const label = inspect ? h('button', { type: 'button', class: 'pair-details', 'aria-label': 'Explore runs for ' + pair.label,
      on: { click: (e) => { e.stopPropagation(); inspect(pair.key); } } }, name) : h('span', {}, name);
    return h('div', { class: 'pair-cell' }, orgIcon(pair), label, extra || null);
  }
  function metricStack(main, detail) {
    return h('div', { class: 'metric-stack' }, h('span', { class: 'main' }, main),
      h('small', { class: 'aux' }, detail));
  }
  function rankStack(mean, best) {
    return metricStack(h('span', { class: 'rank', text: rankLabel(mean) }), 'Best ' + rankLabel(best));
  }
  function improvementColumn(getCounts) {
    return { label: 'Improved', num: true,
      title: 'Share of accepted submissions that set a new best score for their run',
      cell: (r) => fmtPct(getCounts(r).improvement_fraction, 2),
      sort: (r) => getCounts(r).improvement_fraction,
      cellTitle: (r) => getCounts(r).improvements + ' improvements in ' + getCounts(r).attempts + ' accepted submissions' };
  }
  function statusPills(sum) {
    const out = [];
    if (sum.finished < sum.n) out.push(h('span', { class: 'pill warn', title: 'An infrastructure issue interrupted at least one run. Its best observed score is included.', text: `${sum.n - sum.finished} interrupted` }));
    if (sum.recovered) out.push(h('span', { class: 'pill', title: 'Later checks confirmed that the controller had stopped', text: 'verified shutdown' }));
    return out;
  }

  // ---------- problem leaderboard ----------
  function leaderboard(panel, keys, onPick) {
    const rows = keys.map((k) => ({ pair: PAIRS[k], sum: panel.pairs[k] }));
    const max = panelMax(panel, keys);
    const reference = winner(panel);
    const relativeMean = (row) => winnerShare(row.sum.mean, reference);
    const order = [...rows].sort((a, b) => b.sum.mean - a.sum.mean);
    const pos = new Map(order.map((r, i) => [r.pair.key, i + 1]));
    const cols = [
      { label: '#', num: true, cell: (r) => String(pos.get(r.pair.key)), sort: (r) => -pos.get(r.pair.key) },
      { label: 'Agent · model', cell: (r) => pairCell(r.pair, statusPills(r.sum), onPick) },
      { label: 'Runs', num: true, cell: (r) => String(r.sum.n), sort: (r) => r.sum.n },
      { label: 'Spread', cls: 'chart-cell', cell: (r) => runStrip(r.sum, max, r.pair), title: 'Each dot is a run. The line marks the mean.' },
      { label: `Mean (${panel.unit})`, num: true, cell: (r) => h('span', {}, h('b', { text: fmtScore(r.sum.mean) }), r.sum.sd !== null ? h('span', { class: 'dim', text: ' ± ' + fmtScore(r.sum.sd) }) : null), sort: (r) => r.sum.mean, title: 'Mean best score across runs ± sample standard deviation' },
      { label: '% of winner', num: true, cell: (r) => fmtPct(relativeMean(r), 1),
        sort: relativeMean, title: 'Mean score as a percentage of the historical winner’s score' },
      { label: 'Best', num: true, cell: (r) => fmtScore(r.sum.best), sort: (r) => r.sum.best },
      { label: 'Evaluations / run', num: true, cell: (r) => fmtNum(r.sum.validations.attempts_per_run, 2), sort: (r) => r.sum.validations.attempts_per_run, title: 'Mean number of submissions accepted by the validator, including runs with none', cellTitle: (r) => fmtNum(r.sum.validations.attempts, 0) + ' accepted submissions across ' + fmtNum(r.sum.n, 0) + ' runs' },
      { label: 'Valid', num: true, cell: (r) => fmtPct(r.sum.validations.valid_fraction, 2), sort: (r) => r.sum.validations.valid_fraction, cellTitle: (r) => r.sum.validations.valid + ' valid out of ' + r.sum.validations.attempts },
      improvementColumn((r) => r.sum.validations),
      { label: 'Mean', group: 'Historical rank', num: true, dir: 'asc',
        title: 'Historical rank of the pair’s mean score',
        cell: (r) => h('span', { class: 'rank', text: rankLabel(r.sum.rank_mean) }),
        sort: (r) => r.sum.rank_mean },
      { label: 'Best', group: 'Historical rank', num: true, dir: 'asc',
        title: 'Historical rank of the pair’s best run',
        cell: (r) => h('span', { class: r.sum.rank_best == null ? 'dim' : 'rank rank-best' + (r.sum.rank_best <= 3 ? ' top3' : ''), text: rankLabel(r.sum.rank_best) }),
        sort: (r) => r.sum.rank_best },
      { label: 'Tokens / run', num: true, cell: (r) => h('span', {}, (r.sum.tokens_partial ? '≈ ' : '') + fmtTokens(r.sum.tokens)), sort: (r) => r.sum.tokens, title: 'Input plus output per run, including cache reads in input', cellTitle: (r) => tokenTitle(breakdownParts(r.sum.breakdown, r.sum.tokens), r.sum.tokens) },
      { label: 'Cache', num: true, cell: (r) => fmtPct(cacheShare(r.sum.breakdown)), sort: (r) => cacheShare(r.sum.breakdown), title: 'Share of input tokens read from cache' },
      { label: 'Output / run', num: true, cell: (r) => (r.sum.breakdown ? fmtTokens(r.sum.breakdown.output) : '—'), sort: (r) => (r.sum.breakdown ? r.sum.breakdown.output : null) },
      { label: 'Cost / run', num: true, cell: (r) => (r.sum.usd_partial && r.sum.usd !== null ? '≈ ' : '') + fmtUsd(r.sum.usd), sort: (r) => r.sum.usd, title: 'Estimated API cost at the listed rates. Subscription charges can differ.' },
    ];
    return table(cols, rows, { sortCol: 4, dir: 'desc', cls: 'leaderboard', stacked: true,
      rowClass: () => 'clickable', onRow: (r) => onPick(r.pair.key) });
  }

  // ---------- run explorer: every run of one agent–model pair ----------
  function explorer(panel, keys, st) {
    if (!keys.includes(st.pair)) st.pair = [...keys].sort((a, b) => panel.pairs[b].n - panel.pairs[a].n || panel.pairs[b].mean - panel.pairs[a].mean)[0];
    const holder = h('div', {});
    const pair = PAIRS[st.pair], sum = panel.pairs[st.pair], axis = st.axis;
    const runs = sum.runs.map((id) => D.runs[id]);
    const c = color(pair), idx = { t: 0, k: 1, u: 2 }[axis], sc = AXES[axis].scale;
    const f = frame({ width: widthFor(1), height: 380, margin: { top: 34, bottom: 60 }, title: pair.label + ' · Runs by ' + AXES[axis].name.toLowerCase() });
    const curves = runs.map((run, i) => ({ run, i, rows: runCurve(run, axis) })).filter((cv) => cv.rows);
    const usable = curves.filter((cv) => !state.log || cv.run.horizon[axis] > 0);
    let chartEl;
    if (!usable.length) {
      chartEl = h('p', { class: 'empty', text: curves.length ? zeroProgress + '.' :
        runs[0].axes[axis].reason || 'No runs for this pair have data on this axis.' });
    } else {
      const segmentAxis = axis === 't' ? 's' : axis;
      const positions = usable.flatMap(({ run }) => {
        const end = run.horizon[axis];
        return [end, ...run.points.map((p) => p[idx]), ...run.segments.slice(1).map((segm) => segm[segmentAxis])]
          .filter((value) => value > 0 && value <= end).map((value) => value / sc);
      });
      const x = progressScale(f.plot, axis, positions);
      const yMax = Math.max(...usable.map((cv) => cv.rows.at(-1)[1]));
      const y = progressAxes(f, panel, x, axis, yMax);
      const g = s('g', {});
      const rugY = f.plot.y0 + 30;
      g.appendChild(s('text', { x: f.plot.x0 - 8, y: rugY + 4, 'text-anchor': 'end', 'font-size': 10.5, fill: v('--muted'), text: 'invalid' }));
      for (const cv of usable) {
        const dash = DASHES[cv.i % DASHES.length];
        const end = cv.rows[cv.rows.length - 1][0];
        // Continuations: where a later segment resumed the same evaluation.
        for (const segm of cv.run.segments.slice(1)) {
          const sx = segm[segmentAxis];
          if (sx == null || sx > end || (x.log && sx <= 0)) continue;
          const px = x(sx / sc);
          const labelOnLeft = px > (f.plot.x0 + f.plot.x1) / 2;
          g.appendChild(s('line', { x1: px, x2: px, y1: f.plot.y1, y2: f.plot.y0, stroke: c, 'stroke-opacity': 0.5, 'stroke-width': 1, 'stroke-dasharray': '2 4' }));
          g.appendChild(s('text', { x: px + (labelOnLeft ? -4 : 4), y: f.plot.y1 + 10, 'text-anchor': labelOnLeft ? 'end' : 'start',
            'font-size': 10.5, fill: v('--muted'), text: '↻ resumed' }));
        }
        // Valid submissions that did not improve the best: the search, not the record.
        for (const p of cv.run.points) {
          const position = Math.min(p[idx] ?? 0, end);
          if (x.log && position <= 0) continue;
          const px = x(position / sc);
          if (p[4] === 'v' && p[3] !== null) {
            g.appendChild(s('circle', { cx: px, cy: y(p[3]), r: 2.2, fill: 'none', stroke: c, 'stroke-opacity': 0.45, 'stroke-width': 1 }));
          } else {
            g.appendChild(s('line', { x1: px, x2: px, y1: rugY - 5, y2: rugY + 5, stroke: p[4] === 'e' ? v('--s7') : v('--muted'), 'stroke-width': 1, 'stroke-opacity': 0.7 }));
          }
        }
        g.appendChild(s('path', { d: stepPath(cv.rows.map((r) => [r[0] / sc, r[1]]), x, y), fill: 'none', stroke: c, 'stroke-width': 2, 'stroke-dasharray': dash || null, 'stroke-linejoin': 'round' }));
        let hito = 0;
        for (const r of cv.rows) {
          if (!r[2]) continue;
          hito += 1;
          if (x.log && r[0] <= 0) continue;
          const n = hito;
          g.appendChild(marker(x(r[0] / sc), y(r[1]), c, 3, (e) => {
            const p = r[2];
            showTip(e, `Run ${cv.i + 1} · ${runLabel(cv.run.id)} · milestone ${n}`, [
              { value: fmtScore(p[3]), label: `new best (${panel.unit})` },
              { value: fmtHours(p[0]), label: 'active time' },
              { value: fmtTokens(p[1]), label: 'cumulative tokens' },
              { value: fmtUsd(p[2]), label: 'cumulative cost' },
            ]);
          }));
        }
        if (!cv.run.finished) {
          const last = cv.rows[cv.rows.length - 1];
          const px = x(last[0] / sc), py = y(last[1]);
          g.appendChild(s('rect', { x: px - 4, y: py - 4, width: 8, height: 8, fill: v('--surface'), stroke: c, 'stroke-width': 2 }));
        }
      }
      f.svg.appendChild(g);
      crosshair(f, x, usable.map((cv) => ({ rows: cv.rows.map((r) => [r[0] / sc, r[1]]), color: c, dash: DASHES[cv.i % DASHES.length], label: `Run ${cv.i + 1} · ${runLabel(cv.run.id)}` })), axis);
      chartEl = h('div', {}, f.svg, legend([
        ...usable.map((cv) => ({ color: c, dash: DASHES[cv.i % DASHES.length], label: `Run ${cv.i + 1} · ${runLabel(cv.run.id)} · best ${fmtScore(cv.run.best)}` })),
        { color: c, marker: true, label: 'Milestone (new best solution)' },
      ]), h('div', { class: 'card-foot' }, h('p', { text: '○ valid submission without improvement · | invalid submission (red marks a validator error) · ↻ resumed run · □ interrupted run' })),
      notesFor(curves.filter((cv) => state.log && cv.run.horizon[axis] === 0).map((cv) => ({ label: 'Run ' + (cv.i + 1), reason: zeroProgress })), []));
    }
    const pick = h('select', { 'aria-label': 'Agent–model pair', on: { change: (e) => { st.pair = e.target.value; rerender(); } } },
      keys.map((k) => h('option', { value: k, selected: k === st.pair ? true : null, text: `${PAIRS[k].label} (${panel.pairs[k].n} run${panel.pairs[k].n > 1 ? 's' : ''})` })));
    const axisSeg = seg([['t', 'Time'], ['k', 'Tokens'], ['u', 'Cost']], axis, (a) => { st.axis = a; rerender(); });
    const runRows = runs.map((run, i) => ({ run, i }));
    const runColumns = [
      { label: 'Run', cell: (r) => h('span', {}, s('svg', { width: 22, height: 10 }, s('line', { x1: 1, x2: 21, y1: 5, y2: 5, stroke: c, 'stroke-width': 2, 'stroke-dasharray': DASHES[r.i % DASHES.length] || null })), ` ${r.i + 1} · ${runLabel(r.run.id)}`), title: 'Start time (UTC)' },
      { label: `Best (${panel.unit})`, num: true, cell: (r) => h('b', { text: fmtScore(r.run.best) }), sort: (r) => r.run.best },
      { label: 'Milestones', num: true, cell: (r) => String(r.run.milestones), sort: (r) => r.run.milestones, title: 'Number of submissions that set a new best score in this run' },
      { label: 'Valid / evaluated', num: true, cell: (r) => r.run.validations.valid + ' / ' + r.run.validations.attempts + ' (' + fmtPct(r.run.validations.valid_fraction, 2) + ')', sort: (r) => r.run.validations.valid_fraction },
      improvementColumn((r) => r.run.validations),
      { label: 'Active time', num: true, cell: (r) => activityCell(r.run), sort: (r) => r.run.seconds },
      { label: 'Tokens', num: true, cell: (r) => (r.run.axes.k.partial ? '≈ ' : '') + fmtTokens(r.run.tokens), sort: (r) => r.run.tokens, cellTitle: (r) => tokenTitle(breakdownParts(r.run.breakdown, r.run.tokens), r.run.tokens) },
      { label: 'Cache', num: true, cell: (r) => fmtPct(cacheShare(r.run.breakdown)), sort: (r) => cacheShare(r.run.breakdown) },
      { label: 'Output', num: true, cell: (r) => (r.run.breakdown ? fmtTokens(r.run.breakdown.output) : '—'), sort: (r) => (r.run.breakdown ? r.run.breakdown.output : null) },
      { label: 'Cost (USD)', num: true, cell: (r) => costCell(r.run), sort: (r) => r.run.usd },
      { label: 'Status', cell: (r) => (r.run.finished ? (r.run.recovered ? h('span', { class: 'pill', text: 'verified shutdown' }) : h('span', { class: 'dim', text: 'completed' })) : h('span', { class: 'pill warn', text: 'interrupted' })) },
      { label: 'Segments', num: true, cell: (r) => String(r.run.segments.length), title: 'Segments joined across resumptions' },
    ];
    if (runs.some((run) => run.segments.some((sg) => sg.audit))) {
      runColumns.push({
        label: 'Audit',
        cell: ({ run }) => h('span', {}, run.segments.map((sg, j) => sg.audit
          ? h('a', { href: sg.audit, text: run.segments.length > 1 ? `segment ${j + 1}` : 'open', style: 'margin-right:8px' })
          : h('span', { class: 'dim', text: 'unavailable ' }))),
      });
    }
    const runTable = table(runColumns, runRows, { sortCol: null });
    const plotBody = h('div', {}, chartEl, h('div', { class: 'progress-controls' }, progressLogControl('runs-' + state.tab + '-' + panel.id + '-log')));
    const runCard = card(`Runs for ${pair.label}`, `${sum.n} run${sum.n > 1 ? 's' : ''} · one line per run, one dot per new best`, plotBody,
      { tools: [pick, axisSeg], file: `${panel.id}-runs-${pair.model}`, zoomBody: true });
    runCard.appendChild(h('div', { style: 'margin-top:10px' }, runTable));
    holder.appendChild(runCard);
    function rerender() { holder.replaceWith(explorer(panel, keys, st)); }
    return holder;
  }

  // ---------- views ----------
  const view = document.getElementById('view');
  const filters = document.getElementById('filters');
  const tabsEl = document.getElementById('tabs');

  function section(title, lede, ...kids) {
    return h('section', { class: 'section' }, h('h2', { text: title }), lede ? h('p', { class: 'lede', text: lede }) : null, ...kids);
  }

  const budgetHourFormat = new Intl.NumberFormat('en-GB', { maximumSignificantDigits: 8 });
  const budgetLabel = (hours) => `Hard limit of ${budgetHourFormat.format(hours)} ${hours === 1 ? 'hour' : 'hours'} per run`;

  function overviewParetoHeight(width) {
    const header = document.querySelector('.top');
    const pinned = getComputedStyle(header).position === 'sticky' ? header.offsetHeight : 0;
    const available = document.documentElement.clientHeight - pinned - 170;
    return Math.max(175, Math.min(390, Math.max(325, Math.round(width * 0.62)), available));
  }

  function renderOverview() {
    const keys = PRIMARY.filter((p) => state.sel.has(p.key)).map((p) => p.key);
    // Each edition pairs the relative scores with their positions on the same official list.
    const cols = [{ label: 'Agent · model', cell: (k) => pairCell(PAIRS[k]) }];
    for (const pn of D.panels) {
      const present = keys.filter((k) => pn.pairs[k]);
      const bestMean = Math.max(...present.map((k) => pn.pairs[k].mean), -Infinity);
      const w = winner(pn);
      cols.push({
        label: 'Mean (% of winner)', num: true, cls: 'edition-start',
        title: pn.label + ' · mean and best run relative to the official winner',
        cell: (k) => {
          const sm = pn.pairs[k];
          if (!sm) return h('span', { class: 'dim', text: 'no runs' });
          return metricStack([
            h('small', { class: 'sample-count', text: 'n=' + sm.n }),
            h('span', { class: sm.mean === bestMean ? 'best' : null, text: fmtPct(winnerShare(sm.mean, w), 1) }),
          ], 'Best ' + fmtPct(winnerShare(sm.best, w), 1));
        },
        sort: (k) => (pn.pairs[k] ? pn.pairs[k].mean : null),
      }, {
        label: 'Rank of mean', num: true, dir: 'asc',
        title: pn.label + ' · historical rank of the mean score and best run',
        cell: (k) => pn.pairs[k] ? rankStack(pn.pairs[k].rank_mean, pn.pairs[k].rank_best) : '—',
        sort: (k) => pn.pairs[k]?.rank_mean,
      });
    }
    const agg = (k) => {
      const rs = D.panels.flatMap((pn) => (pn.pairs[k] ? pn.pairs[k].runs.map((id) => D.runs[id]) : []));
      const rel = D.panels.map((pn) => (pn.pairs[k] && winner(pn) ? pn.pairs[k].mean / winner(pn) : null)).filter((r) => r !== null);
      const cost = knownCost(rs);
      return {
        runs: rs.length,
        tokens: rs.length ? rs.reduce((a, r) => a + (r.tokens || 0), 0) / rs.length : null,
        usd: cost.total, usdRun: cost.mean, usdPartial: cost.partial,
        rel: rel.length ? rel.reduce((a, b) => a + b, 0) / rel.length : null,
        relN: rel.length,
        tokensPartial: rs.some((r) => r.axes.k.partial),
        tokensMeasured: rs.some((r) => r.tokens > 0 || r.axes.k.ok),
        breakdown: rs.some((r) => r.breakdown) ? Object.fromEntries(['input', 'cached_input', 'input_with_unknown_cache', 'output', 'reasoning', 'unclassified_output'].map((field) =>
          [field, rs.reduce((sum, r) => sum + (r.breakdown?.[field] || 0), 0) / rs.length])) : null,
      };
    };
    const A = Object.fromEntries(keys.map((k) => [k, agg(k)]));
    const matrix = table(cols, keys, { sortCol: 1, dir: 'desc', cls: 'matrix', groups: D.panels.map((pn) => pn.label) });
    // Efficiency: relative score vs cost per run, one point per pair.
    const pts = keys.filter((k) => A[k].rel !== null && A[k].usdRun != null).map((k) => ({
      x: A[k].usdRun, y: 100 * A[k].rel, pair: PAIRS[k],
      rows: [
        { value: fmtNum(100 * A[k].rel, 0) + '%', label: `of the historical winner’s score (mean across ${A[k].relN} edition${A[k].relN > 1 ? 's' : ''})` },
        { value: (A[k].usdPartial ? '≈ ' : '') + fmtUsd(A[k].usdRun), label: 'mean cost of runs with known cost' },
        { value: fmtTokens(A[k].tokens), label: 'mean tokens per run' },
      ],
    }));
    const maxCost = 400;
    const aboveLimit = pts.filter((p) => p.x > maxCost).map((p) => p.pair.label);
    const unpriced = keys.filter((k) => A[k].usdRun == null).map((k) => PAIRS[k].label);
    const unranked = keys.filter((k) => A[k].rel == null).map((k) => PAIRS[k].label);
    // Token mix: average tokens per run, split by type.
    const tokRows = keys.map((k) => {
      const summary = A[k];
      const total = summary.tokensMeasured ? summary.tokens : null;
      return { pair: PAIRS[k], total, runs: summary.runs, partial: summary.tokensPartial, breakdown: summary.breakdown,
        parts: total == null ? [] : breakdownParts(summary.breakdown, total) };
    }).sort((a, b) => (b.total ?? -1) - (a.total ?? -1));
    return h('div', {},
      indexCharts(),
      h('section', { class: 'section overview-pareto', 'aria-label': 'Pareto frontier' },
        paretoCard('Score vs. cost', 'Pareto frontier · one point per agent–model pair', pts, {
          file: 'overview-score-cost', width: widthFor(2),
          height: overviewParetoHeight(widthFor(2)),
          maxCost, minYMax: 150,
          yLabel: '% of historical winner', yFmt: (t) => fmtNum(t, 0) + '%', refLine: { value: 100, label: 'historical winner' },
          foot: aboveLimit.length || unpriced.length || unranked.length ? h('div', {},
            aboveLimit.length ? h('p', { text: 'Mean cost above $400 per run · ' + aboveLimit.join(', ') + '.' }) : null,
            unpriced.length ? h('p', { text: 'No known cost for ' + unpriced.join(', ') + '.' }) : null,
            unranked.length ? h('p', { text: 'No historical reference for ' + unranked.join(', ') + '.' }) : null) : null,
        })),
      section('Results against historical winners', null,
        h('div', { class: 'card' }, matrix)),
      section('Historical rankings', 'Models are ranked by their mean score. A model between the first and second teams shares rank #2 with the second team. Scores are percentages of each edition’s winning score.',
        h('div', { class: 'history-grid' }, D.panels.map((pn) => historyCard(pn, keys.filter((k) => pn.pairs[k]), 10, true))),
        h('p', { class: 'notes', text: 'Historical ranks are approximate where the original scoring rules included bonuses.' })),
      section('Token use', null, card('Tokens per run', 'Average per agent–model pair, highest usage first', tokenChart(tokRows),
        { file: 'overview-tokens', noExport: !tokRows.length, foot: 'Input includes cache writes. Output includes reasoning. ≈ marks partially recorded usage.' })));
  }
  const indexPercent = (value) => value == null ? '—' : fmtNum(value, 2) + '%';

  function indexStatus(index, row, edition) {
    const ids = edition == null ? index.panel_ids : [index.panel_ids[edition]];
    if (ids.some((id) => !(index.references[id] > 0))) return 'No reference';
    const counts = edition == null ? row.sample_sizes : [row.sample_sizes[edition]];
    const required = edition == null ? index.target_runs : 1;
    return counts.some((n) => n < required) ? 'Under evaluation' : null;
  }

  function scoreBars(index, rows, id) {
    if (!rows.length) return h('p', { class: 'empty', text: 'Select a model to view the index.' });
    const palette = ['#2563eb', '#14b8a6', '#f59e0b', '#8b5cf6', '#db2777'];
    const colors = index.labels.map((label, i) => {
      const edition = /^GTOC\s*(\d+)/.exec(label);
      return palette[(edition ? Math.abs(Number(edition[1]) - 11) : i) % palette.length];
    });
    const aggregateLegend = '% of official winner';
    const legendWidth = Math.max(51 + aggregateLegend.length * 7, index.labels.reduce((w, name) => w + name.length * 8 + 32, 51));
    const minWidth = Math.max(legendWidth, rows.length * Math.max(108, 28 * index.labels.length + 24) + 65);
    const visibleWidth = widthFor(1), width = Math.max(visibleWidth, minWidth);
    // Give the legend its own line when the in-chart button would cover it.
    const legendOffset = visibleWidth < legendWidth + 180 ? 36 : 0;
    const hasProvisionalPart = rows.some((r) => r.parts.some((part, i) => part != null && r.sample_sizes[i] < index.target_runs));
    const noteHeight = hasProvisionalPart ? 22 : 0;
    const f = frame({ width, height: 315 + legendOffset + noteHeight, margin: { top: 56 + legendOffset, bottom: 68 + noteHeight, left: 50, right: 15 } });
    const { svg, plot } = f;
    svg.id = id;
    svg.style.minWidth = minWidth + 'px';
    const peak = Math.max(100, ...index.rows.flatMap((row) => row.parts.filter((part) => part != null)));
    const upper = peak === 100 ? 100 : niceMax(peak, 4);
    const y = linear(0, upper, plot.y0, plot.y1);
    axes(f, null, y, { xTicks: [], yTicks: upper === 100 ? [0, 25, 50, 75, 100] : niceTicks(0, upper, 5), yFmt: (t) => tickLabel(t) + '%' });
    svg.appendChild(s('line', { x1: plot.x0, x2: plot.x1, y1: y(100), y2: y(100), stroke: v('--axis'), 'stroke-dasharray': '5 4' },
      s('title', { text: '100% of the official winning score' })));
    const slot = (plot.x1 - plot.x0) / rows.length;
    const midX = (i) => plot.x0 + (i + 0.5) * slot;
    const bars = s('g', {});
    svg.appendChild(bars);
    rows.forEach((row, i) => {
      const pair = PAIRS[row.key], mid = midX(i);
      const org = provider(pair);
      if (org) svg.appendChild(s('image', { href: D.icons[org], x: mid - 8, y: plot.y0 + 6, width: 17, height: 17 }));
      const text = s('text', { x: mid, y: plot.y0 + 39, 'text-anchor': 'middle', fill: v('--ink'), 'font-size': 12, 'font-weight': 600 },
        s('tspan', { x: mid, text: pair.model_name }), s('tspan', { x: mid, dy: 16, fill: v('--ink-2'), 'font-size': 11, 'font-weight': 400,
          text: pair.label.replace(pair.model_name, '').split(' · ').filter(Boolean).join(' · ') }));
      svg.appendChild(text);
    });
    const toggle = h('button', { type: 'button', class: 'icon-btn index-view-toggle', 'aria-controls': id,
      on: { click: () => {
        if (state.indicesByEdition.has(id)) state.indicesByEdition.delete(id);
        else state.indicesByEdition.add(id);
        draw();
      } } });
    function draw() {
      const component = state.indicesByEdition.has(id);
      toggle.textContent = component ? 'Show overall index' : 'Show scores by edition';
      svg.dataset.indexView = component ? 'editions' : 'aggregate';
      svg.setAttribute('aria-label', component ? 'Share of the official winning score in each edition' : 'GTOC-Bench Index relative to historical winners');
      const layer = s('g', { class: 'index-layer' });
      let legendX = plot.x0;
      (component ? index.labels : [aggregateLegend]).forEach((name, i) => {
        if (component) layer.appendChild(s('circle', { cx: legendX + 4, cy: 12 + legendOffset, r: 4, fill: colors[i] }));
        layer.appendChild(s('text', { x: legendX + (component ? 14 : 0), y: 16 + legendOffset, fill: v('--ink-2'), 'font-size': 12, text: name }));
        legendX += name.length * 8 + 32;
      });
      const n = component ? index.labels.length : 1;
      const bar = Math.min(component ? 34 : 74, slot * 0.72 / n);
      rows.forEach((row, i) => {
        const pair = PAIRS[row.key];
        (component ? row.parts : [row.score]).forEach((value, j) => {
          const cx = midX(i) + (j - (n - 1) / 2) * bar;
          const provisional = value != null && (component ? row.sample_sizes[j] < index.target_runs : row.provisional);
          const status = indexStatus(index, row, component ? j : null);
          const description = [pair.label, component ? index.labels[j] : 'Historical index', status || indexPercent(value)];
          if (!component && status === 'Under evaluation') {
            description.push(index.labels.map((label, k) => label + ': ' + row.sample_sizes[k] + '/' + index.target_runs).join(', '));
          }
          if (component) description.push('n=' + row.sample_sizes[j]);
          if (provisional) description.push('Provisional');
          const name = description.join(' · ');
          const group = s('g', { class: 'score-bar', role: 'img', 'aria-label': name }, s('title', { text: name }));
          layer.appendChild(group);
          if (status) {
            const badge = s('g', { class: 'index-status', tabindex: 0,
              transform: component ? `translate(${cx} ${plot.y0 - 8}) rotate(-90)` : `translate(${cx} ${plot.y0 - 24})` });
            const w = status === 'Under evaluation' ? 96 : 78;
            const x = component ? 0 : -w / 2;
            badge.append(s('rect', { x, y: -11, width: w, height: 22, rx: 5, fill: v('--surface-2'), stroke: v('--axis'), 'stroke-dasharray': '3 3' }),
              s('text', { x: x + w / 2, y: 4, 'text-anchor': 'middle', 'font-size': 11, fill: v('--ink-2'), text: status }));
            group.appendChild(badge);
            return;
          }
          if (value != null) group.appendChild(s('rect', { x: cx - bar / 2 + 1, y: y(value), width: bar - 2, height: plot.y0 - y(value), rx: 2, fill: component ? colors[j] : color(pair) }));
          const label = component ? fmtNum(value, 1) : indexPercent(value);
          group.appendChild(s('text', { x: cx, y: y(value ?? 0) - 6, 'text-anchor': 'middle', 'font-size': component ? 10.5 : 14, 'font-weight': component ? 500 : 650, fill: v('--ink'), text: label + (provisional ? '*' : '') }));
        });
      });
      if (component && hasProvisionalPart) {
        layer.appendChild(s('text', { x: 2, y: f.H - 3, 'font-size': 11, fill: v('--ink-2'),
          text: `* Fewer than ${index.target_runs} runs in this edition.` }));
      } else if (!component && rows.some((row) => indexStatus(index, row) === 'Under evaluation')) {
        layer.appendChild(s('text', { x: 2, y: f.H - 3, 'font-size': 11, fill: v('--ink-2'),
          text: `The overall index requires ${index.target_runs} runs per edition.` }));
      }
      bars.replaceChildren(layer);
    }
    draw();
    return h('div', { class: 'index-plot' }, toggle, h('div', { class: 'chart-scroll' }, svg));
  }
  function competitionBonusNote(panels) {
    const editions = new Set(panels.map((panel) => panel.problem));
    const timeBonuses = [['gtocx', 'GTOC X', 94], ['gtoc11', 'GTOC 11', 78], ['gtoc13', 'GTOC 13', 13]]
      .filter(([id]) => editions.has(id));
    const intro = h('p', { class: 'index-intro' }, 'Each edition’s winner sets the 100% mark. The index averages each pair’s percentages across editions.');
    if (!timeBonuses.length && !editions.has('gtoc12')) return intro;
    const list = new Intl.ListFormat('en');
    const detail = h('div', { id: 'competition-bonus-detail', class: 'bonus-detail', hidden: true },
      timeBonuses.length ? h('p', { text: 'Human teams could earn early-submission bonuses. AI agents receive no such bonus. Eight hours after submissions opened, the same solution would have earned about '
        + list.format(timeBonuses.map(([, name, gain]) => gain + '% more in ' + name)) + '.' }) : null,
      editions.has('gtoc12') ? h('p', { text: 'In GTOC 12, an asteroid kept its full value if no other team had already submitted a solution that mined it. GTOC-Bench fixes every asteroid’s coefficient at the maximum of 1.' }) : null);
    const toggle = h('button', { type: 'button', class: 'bonus-toggle', 'aria-controls': detail.id, 'aria-expanded': 'false',
      'aria-label': 'How early submissions affected historical scores', title: 'Show the effect of early submission on each edition', text: '*', on: { click: () => {
        detail.hidden = !detail.hidden;
        toggle.setAttribute('aria-expanded', String(!detail.hidden));
      } } });
    intro.appendChild(toggle);
    return h('div', { class: 'competition-bonus' }, intro, detail);
  }
  function indexCharts() {
    return section('GTOC-Bench Index', null,
      competitionBonusNote(D.panels),
      D.indices.map((index) => {
        const byKey = new Map(index.rows.map((r) => [r.key, r]));
        const rows = modelEntries.filter((p) => state.sel.has(p.key)).map(({ key }) =>
          byKey.get(key) || { key, parts: index.labels.map(() => null), sample_sizes: index.labels.map(() => 0), score: null, agent_score: null }
        ).sort((a, b) => {
          const aPending = Boolean(indexStatus(index, a)), bPending = Boolean(indexStatus(index, b));
          return Number(aPending) - Number(bPending) || (aPending ? 0 : b.score - a.score);
        });
        const tokens = index.token_limit == null ? 'no token limit' : fmtTokens(index.token_limit) + ' tokens';
        const measuredPairs = index.rows.filter(({ key }) => state.sel.has(key)).map(({ key }) => PAIRS[key]);
        const levels = [...new Set(measuredPairs.map((pair) => pair.reasoning || 'unrecorded'))].sort();
        const maximumEffort = measuredPairs.every(({ agent, reasoning }) =>
          reasoning === 'max' || (agent === 'antigravity' && reasoning === 'xhigh'));
        const effort = maximumEffort ? 'maximum reasoning effort' : `reasoning effort (${levels.join(', ')})`;
        const subtitle = [budgetLabel(index.hours), index.hours === 8 && '20 logical CPU cores',
          tokens, levels.length && effort].filter(Boolean).join(' · ');
        const file = 'gtoc-index-' + index.hours + '-' + (index.token_limit ?? 'unlimited');
        const missing = index.labels.filter((_, i) => !(index.references[index.panel_ids[i]] > 0));
        const details = table([
          { label: 'Agent · model', cell: (r) => pairCell(PAIRS[r.key]) },
          ...index.labels.map((label, i) => ({ label, num: true, cell: (r) => metricStack(indexStatus(index, r, i) || indexPercent(r.parts[i]), 'n=' + r.sample_sizes[i]) })),
          { label: 'Historical index', num: true, cell: (r) => indexStatus(index, r) || indexPercent(r.score) },
          { label: 'Index relative to other agents', num: true, cell: (r) => fmtNum(r.agent_score, 2), title: 'The best pair average in each edition earns 100 points' },
        ], rows);
        return h('div', { class: 'index-charts' },
          card('Score relative to historical winners', subtitle,
            h('div', {},
              missing.length ? h('p', { class: 'notes', text: 'No positive official reference score for ' + missing.join(', ') + '.' }) : null,
              scoreBars(index, rows, file)),
            { file, zoomBody: true, noExport: !rows.length,
              foot: h('details', { class: 'more' }, h('summary', { text: 'Edition results and index relative to other agents' }), details,
                h('p', { text: 'The best pair average in each edition earns 100 points on this index.' })) }));
      }));
  }

  const timeKinds = [
    ['thinking', 'Reasoning', '--s5', 'Timed reasoning blocks from the agent or model provider. Native Codex requires a provider trace with explicit timings.'],
    ['model_other', 'Other request time', '--s3', 'Time in a model request outside measured reasoning, including generation or waiting. Requires start and end times.'],
    ['command', 'Command', '--s0', 'Elapsed time from a terminal call to its return, including waits. Both events must be recorded.'],
    ['validator', 'Validator', '--s2', 'Time spent validating a submission. Older traces measure from acceptance to verdict.'],
    ['thinking_overlap', 'Reasoning + execution', '--s4', 'Measured reasoning overlaps a command or validation. Requires both timings.'],
    ['model_overlap', 'Other request + execution', '--s6', 'Model request time outside measured reasoning overlaps a command or validation. Requires both timings.'],
    ['unobserved', 'Unattributed', '--muted', 'Active time left unexplained by the available traces. This can include work already in progress.'],
  ];
  function activityLegend(rows) {
    const agents = new Map();
    for (const { pair, sum } of rows) {
      if (!agents.has(pair.agent)) agents.set(pair.agent, { name: pair.agent_name, runs: 0, observed: {} });
      const agent = agents.get(pair.agent);
      agent.runs += sum.n;
      for (const [key] of timeKinds) {
        agent.observed[key] = (agent.observed[key] || 0) + sum.activity.observable_runs[key];
      }
    }
    const columns = [
      { label: 'Category', cell: ([, label, token]) => h('span', { class: 'pair-cell' },
        h('span', { class: 'swatch', style: 'background:var(' + token + ')', 'aria-hidden': 'true' }), label) },
      { label: 'What it measures', cls: 'activity-definition', cell: ([, , , definition]) => definition },
      ...Array.from(agents.values(), (agent) => ({
        label: agent.name, num: true, cell: ([key]) => agent.observed[key] + ' / ' + agent.runs,
      })),
    ];
    return h('details', { class: 'more activity-legend' },
      h('summary', { text: 'Categories and coverage by agent' }),
      h('p', { class: 'notes', text: 'Counts show measured runs out of selected runs. Validation within a command is counted once, as validation. Overlap requires both timings, even when it lasts zero seconds.' }),
      table(columns, timeKinds));
  }
  function activityCell(run) {
    const a = run.activity;
    const detail = table([
      { label: 'Activity', cell: ([, label]) => label },
      { label: 'Seconds', num: true, cell: ([k]) => a.observable[k] ? fmtNum(a.exclusive_seconds[k], 1) : '—' },
      { label: '% of active time', num: true, cell: ([k]) => a.observable[k] && a.seconds ? fmtPct(a.exclusive_seconds[k] / a.seconds, 2) : '—' },
    ], timeKinds);
    return h('details', {}, h('summary', { text: fmtHours(run.seconds), title: 'Time breakdown for this run' }), detail);
  }
  const formatDuration = (seconds) => seconds > 0 && seconds < 1
    ? shortNumber.format(seconds * 1000) + ' ms' : shortNumber.format(seconds) + ' s';
  function durationAxis(values, plot) {
    const high = Math.max(...values), first = Math.min(...values.filter((value) => value > 0));
    if (high < first * 100) return { y: linear(0, niceMax(high), plot.y0, plot.y1), label: 'Duration' };
    const low = 10 ** Math.floor(Math.log10(first)), top = 10 ** Math.ceil(Math.log10(high));
    const log = logScale(low, top, plot.y0, plot.y1);
    if (!values.includes(0)) return { y: log, label: 'Duration · log scale' };
    // log(1 + t / low) keeps measured zeros on the axis even across several orders of magnitude.
    const shifted = logScale(low, top + low, plot.y0, plot.y1);
    const y = (value) => shifted(value + low);
    return { y, ticks: [0, ...log.ticks().filter((t) => y(0) - y(t) >= 16)], label: 'Duration · zero-adjusted log scale' };
  }
  const trendShapes = [
    'M-3.5 0a3.5 3.5 0 1 0 7 0a3.5 3.5 0 1 0 -7 0', 'M-3.2 -3.2h6.4v6.4h-6.4Z',
    'M0 -4.2l4 7h-8Z', 'M0 -4.4l4.4 4.4L0 4.4l-4.4 -4.4Z',
  ];
  function trendMarker(pair, x, y) {
    return s('path', { d: trendShapes[(pair.slot ?? 0) % trendShapes.length], transform: `translate(${x} ${y})`,
      fill: color(pair), stroke: v('--surface'), 'stroke-width': 1 });
  }
  function trendLegend(series, layers, missingLabel) {
    let highlighted = null;
    function highlight(entry) {
      highlighted = highlighted === entry ? null : entry;
      for (const row of series) {
        row.layer?.setAttribute('opacity', highlighted && row !== highlighted ? 0.22 : 1);
        row.button?.setAttribute('aria-pressed', String(row === highlighted));
      }
      if (highlighted) layers.appendChild(highlighted.layer);
    }
    return h('div', { class: 'trend-legend', role: 'group', 'aria-label': 'Models and chart coverage' }, series.map((row) => {
      const { pair, runs, total } = row;
      const name = h('span', { class: 'trend-key-text' }, pair.label,
        h('small', { text: runs ? runs + '/' + total + ' runs' : missingLabel }));
      if (!row.layer) return h('div', { class: 'trend-key missing', title: row.reason },
        h('span', { class: 'trend-key-empty', 'aria-hidden': 'true', text: '—' }), name);
      const sample = s('svg', { width: 24, height: 14, 'aria-hidden': 'true' },
        s('line', { x1: 0, x2: 24, y1: 7, y2: 7, stroke: color(pair), 'stroke-width': 2, 'stroke-dasharray': dash(pair) || null }),
        trendMarker(pair, 12, 7));
      row.button = h('button', { type: 'button', class: 'trend-key', 'aria-pressed': 'false', title: 'Highlight ' + pair.label,
        on: { click: () => highlight(row) } }, sample, name);
      return row.button;
    }));
  }
  function decileChart(panel, keys, opts) {
    const series = keys.map((key) => {
      const sum = panel.pairs[key];
      return { pair: PAIRS[key], points: opts.points(sum), total: sum.n,
        runs: sum.runs.filter((id) => opts.observed(D.runs[id])).length, reason: opts.reason(sum) };
    });
    const values = series.flatMap((row) => row.points.filter(Boolean).map((p) => p.value));
    const width = widthFor(3), height = 285;
    const layers = s('g', {});
    let chart;
    if (values.length) {
      const f = frame({ width, height, margin: { left: 64 }, title: opts.title });
      const x = linear(0, 100, f.plot.x0, f.plot.x1);
      const { y, ticks, label } = opts.percentage
        ? { y: linear(0, 100, f.plot.y0, f.plot.y1), ticks: [0, 25, 50, 75, 100], label: 'Submissions that improved (%)' }
        : durationAxis(values, f.plot);
      axes(f, x, y, { xLabel: 'Time budget used (%)', yLabel: label,
        xTicks: [0, 20, 40, 60, 80, 100], yTicks: ticks, yFmt: opts.percentage ? tickLabel : formatDuration });
      for (const row of series) {
        const { pair, points } = row;
        if (!points.some(Boolean)) continue;
        const path = [], dots = [];
        points.forEach((p, i) => {
          if (!p) return;
          const px = x(5 + i * 10), py = y(p.value);
          path.push((points[i - 1] ? 'L' : 'M') + px + ',' + py);
          dots.push(trendMarker(pair, px, py));
        });
        row.layer = s('g', { class: 'trend-series', 'data-key': pair.key },
          s('title', { text: pair.label }),
          s('path', { class: 'trend-line', d: path.join(' '), fill: 'none', stroke: color(pair), 'stroke-width': 2, 'stroke-dasharray': dash(pair) || null }), ...dots);
        layers.appendChild(row.layer);
      }
      f.svg.setAttribute('role', 'group');
      f.svg.appendChild(layers);
      // One target per decile keeps coincident points readable by pointer and keyboard.
      for (let i = 0; i < 10; i++) {
        const start = i * 10, title = start + '–' + (start + 10) + '% of time budget';
        const rows = series.map(({ pair, points }) => {
          const p = points[i];
          return { label: pair.label, value: p ? opts.format(p.value) : opts.missing,
            detail: p?.detail, color: color(pair), dash: dash(pair) };
        });
        const target = s('rect', { class: 'trend-interval', x: x(start), width: x(start + 10) - x(start), y: f.plot.y1,
          height: f.plot.y0 - f.plot.y1, fill: 'transparent', tabindex: 0, role: 'img',
          'aria-label': title + '. ' + rows.map((r) => r.label + ', ' + r.value).join('. '),
          on: { pointermove: (e) => showTip(e, title, rows), pointerleave: hideTip, blur: hideTip,
            focus: (e) => { const b = e.target.getBoundingClientRect(); showTip({ clientX: b.left + b.width / 2, clientY: b.top }, title, rows); } } });
        f.svg.appendChild(target);
      }
      chart = f.svg;
    } else {
      chart = h('p', { class: 'empty trend-empty', style: 'aspect-ratio:' + width + '/' + (height + 24), text: opts.empty });
    }
    const reasons = [...new Set(series.filter((row) => !row.layer).map((row) => row.reason))];
    const body = h('div', { class: 'trend-body', 'data-metric': opts.metric }, chart, trendLegend(series, layers, opts.missing),
      reasons.length ? h('p', { class: 'trend-note', text: reasons.join(' ') }) : null);
    return card(opts.title, opts.subtitle, body, { controls: opts.controls, zoomBody: Boolean(values.length), file: panel.id + '-' + opts.metric });
  }
  function timingTrend(panel, keys, choices) {
    const choice = state.timing[choices[0][0]] || choices[0][0];
    const between = choice === 'thinking_per_validation';
    const pick = seg(choices.map(([key, , short]) => [key, short]), choice, (value) => { state.timing[choices[0][0]] = value; render(); });
    const [, title, , subtitle] = choices.find(([key]) => key === choice);
    const missing = choice === 'submission_interval' ? 'No submissions' : 'No timing data';
    return decileChart(panel, keys, {
      title, subtitle, metric: choice, controls: pick, format: formatDuration, missing,
      empty: 'No selected model has timing data for this view.',
      observed: (run) => run.activity.trend.some((bucket) => bucket[choice].n > 0),
      reason: (sum) => {
        if (between && sum.activity.thinking_runs) return 'No measured reasoning intervals ending in a submission.';
        if (between || choice === 'thinking') return 'Models without reasoning timings can still show the total time between submissions. Select “Total interval” to see it.';
        if (choice === 'submission_interval') return 'At least one submission within the time budget is required.';
        return choice === 'command' ? 'No complete command timings.' : 'Validation start or end times are missing.';
      },
      points: (sum) => sum.activity.trend.map((bucket, i) => {
        const d = bucket[choice];
        const count = between ? d.n + '/' + sum.activity.admissions_per_decile[i] + ' measured submissions' : d.n + ' observations';
        return d.n ? { value: d.seconds, detail: count + ' · ' + d.runs + '/' + sum.n + ' runs' } : null;
      }),
    });
  }
  function improvementTrend(panel, keys) {
    return decileChart(panel, keys, {
      title: 'Submissions that improved', subtitle: 'Share of accepted submissions that set a new best score for their run',
      metric: 'improvements', percentage: true, format: (value) => shortNumber.format(value) + '%', missing: 'No submissions',
      empty: 'No selected model recorded an accepted submission.', reason: () => 'At least one accepted submission is required.',
      observed: (run) => run.validations.attempts > 0,
      points: (sum) => sum.validations.by_decile.map((d) => d.attempts ? {
        value: 100 * d.improvements / d.attempts, detail: d.improvements + '/' + d.attempts + ' improvements · ' + d.runs + '/' + sum.n + ' runs',
      } : null),
    });
  }

  function activitySection(panel, keys) {
    const rows = keys.map((k) => ({ pair: PAIRS[k], sum: panel.pairs[k] }));
    const f = frame({ width: widthFor(1), height: 32 + rows.length * 28, margin: { left: 132, right: 24 }, title: 'Breakdown of observed active time' });
    const x = linear(0, 1, f.plot.x0, f.plot.x1);
    rows.forEach(({ pair, sum }, i) => {
      const y = 17 + i * 28;
      f.svg.appendChild(s('text', { x: 0, y: y + 4, fill: v('--ink'), 'font-size': 12, text: pair.model_name + (pair.dashed ? ' · ' + pair.agent_name : '') }));
      let offset = 0;
      for (const [key, label, token] of timeKinds) {
        const fraction = sum.activity.fraction[key] || 0;
        if (!fraction) continue;
        const bar = s('rect', { x: x(offset), y: y - 7, width: fraction * (x(1) - x(0)), height: 14, fill: v(token) });
        bar.appendChild(s('title', { text: pair.label + ' · ' + label + ' · ' + fmtNum(100 * fraction, 2) + '%' }));
        f.svg.appendChild(bar); offset += fraction;
      }
    });
    const timeTable = table([
      { label: 'Agent · model', cell: (r) => pairCell(r.pair) },
      ...timeKinds.map(([key, label]) => ({
        label, num: true, cell: (r) => {
          const part = r.sum.activity.fraction[key];
          return r.sum.activity.observable_runs[key] ? fmtNum(100 * part, 1) + '%' : '—';
        },
      })),
      { label: 'Runs with reasoning / command timings', cell: (r) => r.sum.activity.thinking_runs + '/' + r.sum.n + ' · ' + r.sum.activity.command_runs + '/' + r.sum.n },
    ], rows);
    return section('Activity during the run', null,
      card('Active time breakdown', 'Share of active time by activity for each agent–model pair', h('div', {}, f.svg,
        legend(timeKinds.map(([, label, token]) => ({ label, color: v(token), marker: true }))),
        activityLegend(rows),
        h('details', { class: 'more' }, h('summary', { text: 'Percentages and coverage by pair' }), timeTable)),
        { file: panel.id + '-active-time' }),
      h('div', { class: 'activity-evolution' },
        h('h3', { text: 'Activity over time' }),
        h('p', { text: 'Each interval covers 10% of the time budget. Durations are medians of run medians. Select a model in the legend to highlight it.' }),
        h('div', { class: 'grid three activity-trends' },
          timingTrend(panel, keys, [
            ['thinking_per_validation', 'Reasoning between submissions', 'Between submissions', 'Measured reasoning time since the previous submission'],
            ['thinking', 'Reasoning block duration', 'Per block', 'Duration of each recorded reasoning block'],
            ['submission_interval', 'Time between submissions', 'Total interval', 'Active time between submissions, measured from run start for the first'],
          ]),
          timingTrend(panel, keys, [
            ['command', 'Command duration', 'Command', 'Time from a terminal call to its return'],
            ['validator', 'Validation time', 'Validator', 'Time spent validating each submission'],
          ]),
          improvementTrend(panel, keys))));
  }

  function pairLegend(keys) {
    return h('div', { class: 'legend', style: 'margin:0 0 10px' }, keys.map((k) => h('span', {},
      s('svg', { width: 22, height: 10 }, s('line', { x1: 1, x2: 21, y1: 5, y2: 5, stroke: color(PAIRS[k]), 'stroke-width': 2.5, 'stroke-dasharray': dash(PAIRS[k]) || null })),
      orgIcon(PAIRS[k]), PAIRS[k].label)));
  }
  function tokenSegmentHeights(parts, totalHeight, minimum) {
    let space = Math.max(totalHeight, parts.length * minimum);
    let tokens = parts.reduce((sum, part) => sum + part.value, 0);
    const heights = new Map();
    // Reserve the smallest segments first. The rest share the remaining height proportionally.
    for (const part of [...parts].sort((a, b) => a.value - b.value)) {
      const height = Math.max(minimum, space * part.value / tokens);
      heights.set(part, height);
      space -= height;
      tokens -= part.value;
    }
    return heights;
  }

  function tokenChart(rows) {
    if (!rows.length) return h('p', { class: 'empty', text: 'Select a model to see token use.' });
    const minSegmentHeight = 3;
    const kinds = [tokenKinds.output, tokenKinds.cache, tokenKinds.input];
    if (rows.some((row) => row.breakdown?.input_with_unknown_cache > 0)) kinds.push(tokenKinds.cacheUnknown);
    if (rows.some((row) => row.parts.some((p) => p.unclassified))) kinds.push(tokenKinds.unknown);
    const minWidth = Math.max(112 * rows.length + 70, kinds.reduce((w, k) => w + 27 + k.label.length * 7, 24));
    const f = frame({ width: Math.max(widthFor(1), minWidth), height: 435,
      margin: { top: 63, right: 16, bottom: 108, left: 58 }, title: 'Tokens per run' });
    const { svg, plot } = f;
    svg.style.minWidth = minWidth + 'px';
    let legendX = 7;
    for (const kind of kinds) {
      svg.appendChild(s('circle', { cx: legendX + 4, cy: 11, r: 4, fill: kind.color }));
      svg.appendChild(s('text', { x: legendX + 14, y: 15, fill: v('--ink'), 'font-size': 12, text: kind.label }));
      legendX += 27 + kind.label.length * 7;
    }
    svg.appendChild(s('text', { x: 7, y: 35, fill: v('--ink-2'), 'font-size': 11,
      text: `Each nonzero category is at least ${minSegmentHeight} px tall. Labels show actual token counts.` }));
    const max = Math.max(...rows.map((r) => r.total ?? 0));
    const y = linear(0, niceMax(max), plot.y0, plot.y1);
    axes(f, null, y, { xTicks: [], yTicks: max ? y.ticks(5) : [0], yFmt: fmtTokens });
    const slot = (plot.x1 - plot.x0) / rows.length, width = Math.min(110, slot * 0.74);
    rows.forEach(({ pair, total, runs, partial, parts, breakdown }, i) => {
      const mid = plot.x0 + (i + 0.5) * slot;
      const label = total == null ? 'No data' : (partial ? '≈ ' : '') + fmtTokens(total);
      const values = parts.map((p) => ({ color: p.color, marker: true, value: fmtNum(p.value, 0), label: p.label }));
      values.push({ value: total == null ? 'No data' : fmtNum(total, 0), label: 'known total per run' });
      if (breakdown?.reasoning > 0) values.push({ value: fmtNum(breakdown.reasoning, 0), label: 'of output, reported as reasoning' });
      if (breakdown?.unclassified_output > 0) values.push({ value: fmtNum(breakdown.unclassified_output, 0), label: 'of output, unclassified' });
      const title = pair.label + ' · ' + runs + (runs === 1 ? ' run' : ' runs');
      const group = s('g', { class: 'token-stack', tabindex: 0 },
        s('title', { text: title + '\n' + values.map((p) => p.label + ' · ' + p.value).join('\n') }));
      const positive = parts.filter((part) => part.value > 0);
      const heights = tokenSegmentHeights(positive, plot.y0 - y(total ?? 0), minSegmentHeight);
      let top = plot.y0;
      for (const p of positive) {
        const height = heights.get(p);
        top -= height;
        group.appendChild(s('rect', { x: mid - width / 2, y: top, width, height, fill: p.color }));
        if (height >= 19) group.appendChild(s('text', { x: mid, y: top + height / 2 + 4, 'text-anchor': 'middle', 'font-size': 12, 'font-weight': 600, fill: p.ink, text: fmtTokens(p.value) }));
      }
      group.appendChild(s('text', { x: mid, y: top - 7, 'text-anchor': 'middle', 'font-size': 13, 'font-weight': 600, fill: v('--ink'), text: label }));
      group.addEventListener('pointermove', (e) => showTip(e, title, values));
      group.addEventListener('pointerleave', hideTip);
      group.addEventListener('focus', () => { const box = group.getBoundingClientRect(); showTip({clientX: box.right, clientY: box.top}, title, values); });
      group.addEventListener('blur', hideTip);
      svg.appendChild(group);
      const org = provider(pair);
      if (org) svg.appendChild(s('image', { href: D.icons[org], x: mid - 8, y: plot.y0 + 6, width: 17, height: 17 }));
      svg.appendChild(s('text', { transform: `translate(${mid},${plot.y0 + 34}) rotate(-55)`, 'text-anchor': 'end', fill: v('--ink'), 'font-size': 12 },
        s('tspan', { x: 0, 'font-weight': 600, text: pair.model_name }),
        s('tspan', { x: 0, dy: 14, fill: v('--ink-2'), text: pair.label.replace(pair.model_name, '').split(' · ').filter(Boolean).join(' · ') })));
    });
    return h('div', { class: 'chart-scroll' }, svg);
  }

  function costPareto(panel, keys, width) {
    const points = [], unpriced = [];
    for (const key of keys) {
      const pair = PAIRS[key], summary = panel.pairs[key];
      if (summary.usd == null) { unpriced.push(pair.label); continue; }
      const priced = summary.runs.filter((id) => D.runs[id].usd != null).length;
      points.push({
        x: summary.usd, y: summary.mean, pair,
        rows: [
          { value: rawScore.format(summary.mean), label: 'mean final score (' + panel.unit + ')' },
          { value: (summary.usd_partial ? '≈ ' : '') + fmtUsd(summary.usd), label: 'mean API cost per run' },
          { value: priced + '/' + summary.n, label: 'runs with known cost' },
        ],
      });
    }
    return paretoCard('Score vs. cost', 'Mean score and mean cost per agent–model pair', points, {
      file: panel.id + '-pareto', width, team: winningTeam(panel), unit: panel.unit, yLabel: 'Mean score (' + panel.unit + ')',
      foot: unpriced.length ? 'No known cost for ' + unpriced.join(', ') + '.' : null,
    });
  }

  function progressSection(panel, keys) {
    const width = widthFor(2, 900);
    const id = state.tab + '-' + panel.id;
    const st = state.explorer[id] ||= { open: false, pair: null, axis: 't' };
    const holder = h('div', {});
    const summary = h('summary', { text: 'Explore individual runs by model' });
    const detail = h('details', { class: 'more run-explorer', open: st.open }, summary, holder);
    const drawRuns = () => holder.replaceChildren(explorer(panel, keys, st));
    if (st.open) drawRuns();
    detail.addEventListener('toggle', () => {
      if (!detail.isConnected) return;
      st.open = detail.open;
      if (st.open && !holder.firstChild) drawRuns();
    });
    function inspect(key) {
      st.pair = key;
      st.open = true;
      detail.open = true;
      drawRuns();
      summary.focus({ preventScroll: true });
      detail.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth', block: 'start' });
    }
    return { inspect, el: section('Progress', null, pairLegend(keys),
      h('div', { class: 'grid progress-grid' }, progressCard(panel, keys, width), costPareto(panel, keys, width)), detail) };
  }

  function renderPanel(panel) {
    const keys = visiblePairs(panel).map((p) => p.key);
    const absent = PRIMARY.filter((p) => state.sel.has(p.key) && !panel.pairs[p.key]).map((p) => p.label);
    const progress = keys.length ? progressSection(panel, keys) : null;
    return h('div', {},
      section('Summary for ' + panel.label, null, h('p', { class: 'run-time-limit', text: budgetLabel(panel.wall_hours) }),
        progress ? h('div', { class: 'card' }, leaderboard(panel, keys, progress.inspect))
          : !absent.length && h('p', { class: 'empty', text: 'No selected model has runs in this edition.' }),
        absent.length ? h('p', { class: 'notes', text: 'No runs in ' + panel.label + ' for ' + absent.join(', ') + '.' }) : null),
      section('Historical ranking', null, historyCard(panel, keys, 20, false)),
      progress?.el, progress ? activitySection(panel, keys) : null);
  }
  const rawScore = new Intl.NumberFormat('en-GB', { maximumFractionDigits: 6 });
  function historyCard(panel, keys, limit, relative) {
    const history = panel.history;
    const title = relative ? panel.label : 'Top ' + limit + ' teams and models';
    const sub = relative ? 'Top ' + limit + ' teams' : 'Original scores for ' + panel.label;
    const shell = h('article', { class: 'card history-card' },
      h('header', { class: 'card-head' }, h('h3', { text: title }), h('span', { class: 'sub', text: sub })));
    if (!history.available) {
      shell.appendChild(h('p', { class: 'empty', text: 'No historical ranking available.' }));
      return shell;
    }
    const w = winner(panel);
    const formatRelative = (value) => fmtPct(winnerShare(value, w), 1);
    const scoreColumn = relative ? 'num' : 'num history-score';
    const format = relative ? formatRelative : (value) => rawScore.format(value);
    const rows = history.teams.slice(0, limit).map((t) => ({ ...t, id: 'team/' + t.rank + '/' + t.name }));
    for (const key of keys) {
      const sm = panel.pairs[key];
      rows.push({ id: 'model/' + key, pair: PAIRS[key], score: sm.mean, rank: sm.rank_mean, rankBest: sm.rank_best, best: sm.best });
    }
    rows.sort((a, b) => b.score - a.score || Number(Boolean(a.pair)) - Number(Boolean(b.pair)) || a.rank - b.rank);
    const body = h('tbody', {});
    for (const row of rows) {
      const p = row.pair;
      const who = p ? h('div', { class: 'pair-cell' }, orgIcon(p), h('span', {},
        h('strong', { text: p.model_name }), h('small', { class: 'harness', text: p.label.split(' · ').filter((part) => part !== p.model_name).join(' · ') })))
        : h('span', { class: 'history-team-name' }, teamIcon(row), h('span', { text: row.name }));
      body.appendChild(h('tr', { 'data-entry': row.id, class: [p ? 'history-model' : 'history-team', row.rank > limit ? 'outside-top' : ''].join(' '),
        style: p ? '--provider-color:' + color(p) : null },
        h('td', { class: 'num' }, p ? rankStack(row.rank, row.rankBest) : rankLabel(row.rank)),
        h('th', { scope: 'row' }, who),
        h('td', { class: scoreColumn }, p && !relative ? metricStack(format(row.score), 'Best ' + format(row.best)) : format(row.score)),
        !relative && h('td', { class: 'num history-percent', text: formatRelative(row.score) })));
    }
    shell.appendChild(h('div', { class: 'history-wrap' },
      h('table', { class: 'history-board', 'data-history': panel.id + '-' + limit, 'aria-label': panel.label + ' · top ' + limit + ' and selected models' },
        h('thead', {}, h('tr', {},
          h('th', { scope: 'col', class: 'num', text: 'Rank' }),
          h('th', { scope: 'col', text: 'Team or model' }),
          h('th', { scope: 'col', class: scoreColumn, text: relative ? '% of winner' : 'Score' }),
          !relative && h('th', { scope: 'col', class: 'num history-percent', text: '% of winner',
            title: 'Team score or mean model score as a percentage of the historical winner’s score' }))),
        body)));
    if (!relative) shell.appendChild(h('div', { class: 'card-foot' },
      !history.comparable ? h('p', { text: 'Historical ranks are approximate because the scoring rules differ.' }) : null,
      /^https:\/\//.test(history.source || '') ? h('a', { href: history.source, text: 'Full official ranking' }) : null));
    return shell;
  }

  function historyLayout() {
    const layout = new Map();
    for (const board of view.querySelectorAll('table[data-history]')) {
      const wrap = board.parentElement, box = wrap.getBoundingClientRect();
      const rows = new Map(Array.from(board.tBodies[0].rows, (row) =>
        [row.dataset.entry, { row, top: row.getBoundingClientRect().top - box.top }]));
      layout.set(board.dataset.history, { wrap, height: box.height, rows });
    }
    return layout;
  }
  function animateHistory(previous) {
    const motion = { duration: 260, easing: 'cubic-bezier(.22,.7,.25,1)' };
    for (const [key, next] of historyLayout()) {
      const before = previous.get(key);
      if (!before) continue;
      if (before.height !== next.height) next.wrap.animate([{ height: before.height + 'px' }, { height: next.height + 'px' }], motion);
      for (const [id, { row, top }] of next.rows) {
        const old = before.rows.get(id);
        if (!old) row.animate([{ opacity: 0, transform: 'translateY(-7px)' }, { opacity: 1, transform: 'none' }], motion);
        else if (old.top !== top) row.animate([{ transform: 'translateY(' + (old.top - top) + 'px)' }, { transform: 'none' }], motion);
      }
      // Only the outgoing visual copy survives the filter. It cannot receive focus or table navigation.
      for (const [id, { row, top }] of before.rows) {
        if (next.rows.has(id)) continue;
        const ghost = h('table', { class: 'history-board history-exit', style: 'top:' + top + 'px', 'aria-hidden': 'true', inert: true },
          h('tbody', {}, row));
        next.wrap.appendChild(ghost);
        const fade = ghost.animate([{ opacity: 1 }, { opacity: 0, transform: 'translateY(-6px)' }], { duration: 180, fill: 'forwards' });
        fade.onfinish = () => ghost.remove();
      }
    }
  }

  function renderMethod() {
    const issues = Object.values(D.runs).filter((r) => PAIRS[r.pair] && (r.axes.k.partial || r.axes.u.partial || !r.axes.k.ok || !r.axes.u.ok || !r.finished || r.recovered || r.notes.length));
    const panelOf = Object.fromEntries(D.panels.map((p) => [p.id, p.label]));
    const qual = table([
      { label: 'Edition', cell: (r) => panelOf[r.panel] },
      { label: 'Agent · model', cell: (r) => pairCell(PAIRS[r.pair]) },
      { label: 'Run', cell: (r) => r.id },
      { label: 'Status', cell: (r) => (r.finished ? (r.recovered ? 'verified shutdown' : 'completed') : 'interrupted') },
      { label: 'Tokens', cell: (r) => (!r.axes.k.ok ? 'no curve' : r.axes.k.partial ? 'partial' : 'complete') },
      { label: 'Cost', cell: (r) => (!r.axes.u.ok ? 'no curve' : r.axes.u.partial ? 'partial' : 'complete') },
      { label: 'Notes', cell: (r) => h('span', { style: 'white-space:normal', text: [...new Set([r.axes.k.reason, r.axes.u.reason, ...r.notes].filter(Boolean))].join(' · ') }) },
    ], issues);
    const excl = table([
      { label: 'Run', cell: (r) => r.id || '—' },
      { label: 'Reason', cell: (r) => r.reason },
      ...(D.excluded.some((r) => r.detail || r.path) ? [{ label: 'Details', cell: (r) => h('span', { style: 'white-space:normal', text: r.detail || r.path }) }] : []),
    ], D.excluded);
    const prices = table([
      { label: 'Model', cell: (r) => (r.source && /^https:\/\//.test(r.source) ? h('a', { href: r.source, text: r.model }) : r.model) },
      { label: 'Standard input', num: true, cell: (r) => detailedUsd(r.input) },
      { label: 'Cache reads', num: true, cell: (r) => detailedUsd(r.cached) },
      { label: 'Short-lived cache writes', num: true, cell: (r) => detailedUsd(r.write) },
      { label: 'Long-lived cache writes', num: true, cell: (r) => detailedUsd(r.write_long) },
      { label: 'Output', num: true, cell: (r) => detailedUsd(r.output) },
      { label: 'Long context per request', cell: (r) => r.long_context ? `> ${fmtNum(r.long_context.threshold, 0)} tokens · input and cache ×${detailedUsd(r.long_context.input_multiplier)} · output ×${detailedUsd(r.long_context.output_multiplier)}` : '—' },
    ], D.prices);
    const files = D.downloads ?? [['comparison.json', 'Full data and sources'], ['summary.csv', 'Summary by pair'], ['runs.csv', 'Summary by run'], ['activity.csv', 'Timings per run and tenth of the time budget'], ['progress.csv', 'All submissions'], ['curves.csv', 'Mean curves'], ['coverage.csv', 'Chart coverage'], ['harnesses.csv', 'Same model across agents'], ['prices.json', 'Price list']];
    return h('div', {},
      section('How to read this report', null, h('ul', { class: 'notes' },
        h('li', { text: 'Each run has a hard time limit. At the deadline the agent stops and submissions close. Resumed runs use only the remaining time. Active time, tokens and cost carry over across segments.' }),
        h('li', { text: 'A run’s score is its best valid solution. Means and sample standard deviations use independent runs. A single run has no dispersion estimate.' }),
        h('li', { text: 'A milestone is a valid submission that beats the run’s previous best, starting at zero. The improvement rate is the share of all accepted submissions that set a new best. The activity chart calculates this rate for each tenth of the time budget.' }),
        h('li', { text: 'Token totals combine reported input and output. Input includes cache reads. Output includes reasoning.' }),
        h('li', { text: 'Costs use a fixed list of API prices. Hardware, tools and subscription fees are excluded.' }),
        h('li', { text: 'Mean curves end at the last point shared by all runs of a pair. Interrupted runs contribute their best score up to the cutoff. Runs awaiting continuation are listed under Excluded runs.' }),
        h('li', { text: 'Segments without a working validator and their continuations are excluded. Their usage remains in the audit. Reruns start at the last usable checkpoint or from scratch if the fault was present from the start.' }),
        h('li', { text: 'Reasoning time comes from timed Claude Code blocks, Antigravity SDK steps or explicit provider timings. Batched messages from native Codex alone cannot establish duration. Unmeasured time is left unattributed.' }),
        h('li', { text: 'Historical rank is one plus the number of official teams with a strictly higher score.' }))),
      section('Research background', null,
        h('p', { class: 'notes', text: 'GTOC-Bench grew out of our earlier study of AI agents on GTOC 12.' }),
        h('p', { class: 'notes' },
          'Del Campo Sánchez-Hermosilla, I., Cuervo, P., Rodriguez-Fernandez, V., Armellin, R., & Yarndley, J. (2026). ',
          h('cite', { text: 'Can LLMs Do Rocket Science? Exploring the Limits of Complex Reasoning with GTOC 12' }),
          '. AIAA SciTech 2026 Forum.'),
        h('div', { class: 'downloads' },
          h('a', { href: 'https://doi.org/10.2514/6.2026-2379', text: 'DOI 10.2514/6.2026-2379' }),
          h('a', { href: 'https://arxiv.org/abs/2602.03630', text: 'Extended version on arXiv' }))),
      section('Data and reproduction', null,
        h('p', {}, h('a', { href: 'https://github.com/inaki11/GTOC-Agent-Bench', text: 'Source code on GitHub' })),
        h('p', { class: 'notes', text: 'With saved runs, run this command from ' + D.reproduce.workdir + '.' }),
        h('pre', { text: D.reproduce.command }),
        h('div', { class: 'downloads' }, files.map(([f, l]) => h('a', { href: f, text: l })))),
      section('Data quality', issues.length ? 'These runs have incomplete usage records, interruptions or recovered data. ≈ marks partially known values.' : 'All runs have complete data.', issues.length ? h('div', { class: 'card' }, qual) : null),
      section('Excluded runs', `${D.excluded.length} runs excluded · ${D.duplicates} duplicate copies removed.`, h('details', { class: 'more' }, h('summary', { text: 'Show runs' }), h('div', { class: 'card' }, excl))),
      section('API prices', `USD per million tokens, rates dated ${D.prices_as_of}. Expand a run’s cost to see its tokens and charges by category.`, h('div', { class: 'card' }, prices)));
  }

  // ---------- chrome: tabs and global filters ----------
  function tabs() {
    const list = [
      ['overview', 'Overview'],
      ['gtocx', 'GTOC X', true],
      ...D.panels.filter((panel) => panel.problem !== 'gtocx').map((panel) => [panel.id, panel.label]),
      ['methods', 'Methods and data'],
    ];
    if (!list.some(([id, , disabled]) => id === state.tab && !disabled)) {
      state.tab = 'overview';
      try { history.replaceState(null, '', '#overview'); } catch (e) { /* file: */ }
    }
    tabsEl.replaceChildren(...list.map(([id, label, disabled]) => h('button', {
      type: 'button', role: 'tab', disabled, 'aria-selected': String(id === state.tab),
      on: disabled ? null : { click: () => { state.tab = id; try { history.replaceState(null, '', '#' + id); } catch (e) { /* file: */ } render(); window.scrollTo({ top: 0 }); } },
    }, label, disabled ? h('small', { text: 'Under construction' }) : null)));
  }

  function modelGroups() {
    const groups = new Map();
    for (const pair of modelEntries) {
      const org = provider(pair) || 'other';
      if (!groups.has(org)) groups.set(org, { org, name: PROVIDER_NAMES[org] || 'Other', entries: [] });
      groups.get(org).entries.push(pair);
    }
    return [...groups.values()];
  }
  const availableKeys = () => modelEntries.filter(modelEnabled).map((p) => p.key);
  const selectedCount = (keys) => keys.filter((key) => state.sel.has(key)).length;
  const selectionLabel = (keys) => selectedCount(keys) + '/' + keys.length;
  const visibleKeys = (items) => items.filter((item) => !item.row.hidden && item.pair.key).map((item) => item.pair.key);

  function openModelSelector() {
    const dialog = h('dialog', { class: 'model-picker', 'aria-labelledby': 'model-picker-title' });
    const search = h('input', { type: 'search', placeholder: 'Search models…', 'aria-label': 'Search by model, agent or provider' });
    const empty = h('p', { class: 'empty', hidden: true, text: 'No matching models.' });
    const total = h('span', { class: 'model-total', 'aria-live': 'polite' });
    function select(keys, enabled) {
      for (const key of keys) {
        if (enabled) state.sel.add(key);
        else state.sel.delete(key);
      }
      modelsChanged();
      refresh();
    }
    const sections = modelGroups().map((group) => {
      const count = h('span', { class: 'model-count' });
      const items = group.entries.map((pair) => {
        const checkbox = h('input', { type: 'checkbox', 'data-model-key': pair.key,
          on: { change: () => select([pair.key], checkbox.checked) } });
        const name = pair.label.split(' · ').slice(1).join(' · ');
        const row = h('label', { class: 'model-option', title: pair.versions?.join(', ') },
          checkbox, h('span', {}, h('strong', { text: name }), h('small', { text: pair.agent_name })),
          pair.pending && h('small', { class: 'model-unavailable', text: 'No completed runs' }));
        return { row, checkbox, pair, terms: [name, pair.model, pair.agent_name, group.name].join(' ').toLowerCase() };
      });
      const toggle = h('input', { type: 'checkbox', 'aria-label': 'Select models from ' + group.name,
        on: { change: () => select(visibleKeys(items), toggle.checked) } });
      const section = h('section', { class: 'model-provider-group', style: '--provider-color:var(--' + (group.org === 'other' ? 'ink-2' : group.org) + ')',
        'aria-labelledby': 'model-group-' + group.org },
        h('header', {}, h('label', {}, toggle, orgIcon(group.entries[0]), h('strong', { id: 'model-group-' + group.org, text: group.name })), count),
        items.map(({ row }) => row));
      return { section, items, toggle, count };
    });
    const allVisible = () => sections.flatMap((group) => visibleKeys(group.items));
    const all = h('button', { type: 'button', class: 'link-btn', text: 'All', on: { click: () => select(allVisible(), true) } });
    const none = h('button', { type: 'button', class: 'link-btn', text: 'None', on: { click: () => select(allVisible(), false) } });
    function refresh() {
      const keys = availableKeys();
      total.textContent = selectedCount(keys) + ' of ' + keys.length + ' selected';
      const tokens = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
      for (const group of sections) {
        for (const item of group.items) {
          item.row.hidden = !modelEnabled(item.pair) || !tokens.every((token) => item.terms.includes(token));
          item.checkbox.checked = state.sel.has(item.pair.key);
        }
        group.section.hidden = group.items.every((item) => item.row.hidden);
        const shown = visibleKeys(group.items);
        const n = selectedCount(shown);
        group.toggle.disabled = !shown.length;
        group.toggle.checked = n > 0 && n === shown.length;
        group.toggle.indeterminate = n > 0 && n < shown.length;
        group.count.textContent = selectionLabel(shown);
      }
      empty.hidden = sections.some((group) => !group.section.hidden);
      const shown = allVisible();
      all.disabled = shown.length === selectedCount(shown);
      none.disabled = selectedCount(shown) === 0;
    }
    const extras = OPTIONAL_MODELS.length ? h('details', { class: 'model-extras' },
      h('summary', {}, s('svg', { width: 17, height: 17, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.6, 'stroke-linejoin': 'round', 'aria-hidden': 'true' },
        s('path', { d: 'M10 2h4l.6 3a7 7 0 0 1 1.6.9l2.9-1 2 3.5-2.3 2a7 7 0 0 1 0 1.9l2.3 2-2 3.5-2.9-1a7 7 0 0 1-1.6.9l-.6 3h-4l-.6-3a7 7 0 0 1-1.6-.9l-2.9 1-2-3.5 2.3-2a7 7 0 0 1 0-1.9l-2.3-2 2-3.5 2.9 1A7 7 0 0 1 9.4 5Z' }),
        s('circle', { cx: 12, cy: 11.35, r: 3.1 })), 'Additional models'),
      h('div', {}, OPTIONAL_MODELS.map((entry) => h('label', { class: 'toggle' },
        h('input', { type: 'checkbox', checked: state.addedModels.has(entry.series), on: { change: (event) => {
          const enabled = event.target.checked;
          if (enabled) state.addedModels.add(entry.series);
          else state.addedModels.delete(entry.series);
          select(modelEntries.filter((pair) => optionalModel(pair)?.series === entry.series).map((pair) => pair.key), enabled);
        } } }), orgIcon(entry), entry.model_name)))) : null;
    search.addEventListener('input', refresh);
    dialog.appendChild(h('div', { class: 'model-picker-content' },
      h('header', { class: 'chart-dialog-head' }, h('div', {}, h('h2', { id: 'model-picker-title', text: 'Select models' }), total),
        h('button', { class: 'chart-close', type: 'button', text: 'Close', on: { click: () => dialog.close() } })),
      h('div', { class: 'model-picker-tools' }, search, all, none),
      h('div', { class: 'model-picker-list' }, h('div', { class: 'model-picker-groups' }, sections.map((group) => group.section), empty), extras)));
    dialog.addEventListener('click', (e) => { if (e.target === dialog) dialog.close(); });
    dialog.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') { event.preventDefault(); dialog.close(); }
    });
    dialog.addEventListener('close', () => {
      dialog.remove();
      document.getElementById('model-selector-button')?.focus({ preventScroll: true });
    });
    refresh();
    document.body.appendChild(dialog);
    dialog.showModal();
    search.focus();
  }
  function filterBar() {
    filters.hidden = state.tab === 'methods';
    const keys = availableKeys();
    filters.replaceChildren(h('button', { id: 'model-selector-button', type: 'button', class: 'model-trigger',
      'aria-haspopup': 'dialog', 'aria-label': 'Select models · ' + selectedCount(keys) + ' of ' + keys.length + ' selected',
      on: { click: openModelSelector } }, h('span', { class: 'model-trigger-label', text: 'Select models' }),
      h('span', { class: 'model-trigger-short', text: 'Models' }), h('span', { class: 'model-count', text: selectionLabel(keys) }),
      s('svg', { width: 12, height: 12, viewBox: '0 0 12 12', fill: 'none', 'aria-hidden': 'true' },
        s('path', { d: 'm2 4 4 4 4-4', stroke: 'currentColor', 'stroke-width': 1.5, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }))));
  }
  function modelsChanged() {
    const before = Element.prototype.animate && !matchMedia('(prefers-reduced-motion: reduce)').matches ? historyLayout() : null;
    save();
    render();
    if (before) animateHistory(before);
  }
  function render() {
    const zoomId = expandedChart?.id;
    expandedChart?.close();
    css = getComputedStyle(document.documentElement);
    hideTip();
    tabs();
    filterBar();
    let content;
    if (state.tab === 'overview') content = renderOverview();
    else if (state.tab === 'methods') content = renderMethod();
    else content = renderPanel(D.panels.find((p) => p.id === state.tab));
    view.replaceChildren(content);
    if (zoomId) document.getElementById(zoomId)?.click();
  }
  const allRuns = Object.values(D.runs);
  const cost = knownCost(allRuns);
  const tokens = allRuns.reduce((total, r) => total + (r.tokens || 0), 0);
  document.getElementById('consumption').textContent = `Recorded usage across all included runs · ${fmtTokens(tokens)} tokens · ${cost.partial && cost.total !== null ? '≈ ' : ''}${fmtUsd(cost.total)} in estimated API cost (rates dated ${D.prices_as_of}).`;
  function tabFromHash() {
    const id = location.hash.slice(1);
    return id === 'resumen' ? 'overview' : id === 'metodo' ? 'methods' : id;
  }
  const fromHash = tabFromHash();
  if (fromHash) state.tab = fromHash;
  window.addEventListener('hashchange', () => { const t = tabFromHash() || 'overview'; if (t !== state.tab) { state.tab = t; render(); } });
  try { window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', render); } catch (e) { /* old browsers */ }
  let resizeTimer = null;
  let lastWidth = document.documentElement.clientWidth, lastHeight = document.documentElement.clientHeight;
  window.addEventListener('resize', () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      const { clientWidth: w, clientHeight: h } = document.documentElement;
      if (w !== lastWidth || (state.tab === 'overview' && h !== lastHeight)) {
        lastWidth = w; lastHeight = h; render();
      }
    }, 200);
  });
  render();
})();

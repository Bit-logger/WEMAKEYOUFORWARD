// The chart on the admin's first page: one number over time, compared with the period before it.
(function () {
  const root = document.querySelector('[data-ad-overview]');
  if (!root) return;
  const data = JSON.parse(document.getElementById('ad-overview-data').textContent);
  const box = root.querySelector('.ad-chart');
  const tabs = [...root.querySelectorAll('[data-metric]')];
  const HEIGHT = 230;
  const PAD = { top: 14, right: 10, bottom: 26, left: 46 };
  let chosen = 0;

  const svg = (tag, attrs, text) => {
    const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
    Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
    if (text !== undefined) el.textContent = text;
    return el;
  };
  const show = (n, s) => (s.money ? `$${n.toLocaleString('en-AU', { minimumFractionDigits: n % 1 ? 2 : 0, maximumFractionDigits: 2 })}` : n.toLocaleString('en-AU'));

  // The smallest round step that needs at most four lines above zero; never less than 1 for things that are counted.
  function scale(max, money) {
    const raw = Math.max(max, money ? 0.04 : 4) / 4;
    const size = 10 ** Math.floor(Math.log10(raw));
    const step = Math.max([1, 2, 2.5, 5, 10].map((k) => k * size).find((x) => x >= raw), money ? 0 : 1);
    const whole = money ? step : Math.ceil(step);
    return { step: whole, top: whole * Math.max(1, Math.ceil(max / whole)) };
  }

  function draw() {
    const s = data.series[chosen];
    const n = data.steps.length;
    const wide = Math.max(280, box.clientWidth - 40);
    const { step, top } = scale(Math.max(...s.now, ...s.earlier), s.money);
    const x = (i) => PAD.left + (i * (wide - PAD.left - PAD.right)) / Math.max(1, n - 1);
    const y = (v) => HEIGHT - PAD.bottom - (v / top) * (HEIGHT - PAD.top - PAD.bottom);
    const line = (values) => values.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join('');
    const art = svg('svg', { viewBox: `0 0 ${wide} ${HEIGHT}`, height: HEIGHT, role: 'img', tabindex: '0',
      'aria-label': `${s.label}, last ${data.label}: ${show(s.total, s)}. The period before: ${show(s.before, s)}. Use the arrow keys to read every ${data.step}.` });
    for (let v = 0; v <= top + step / 100; v += step) {
      art.append(svg('path', { d: `M${PAD.left} ${y(v)}H${wide - PAD.right}`, stroke: v ? 'rgba(148,163,255,.12)' : 'rgba(148,163,255,.32)' }));
      art.append(svg('text', { x: PAD.left - 9, y: y(v) + 4, 'text-anchor': 'end' }, show(Math.round(v * 100) / 100, s)));
    }
    const every = Math.ceil(n / Math.max(2, Math.floor(wide / (n > 13 ? 90 : 120))));
    for (let i = 0; i < n; i += every) {
      art.append(svg('text', { x: x(i), y: HEIGHT - 6, 'text-anchor': i === 0 ? 'start' : i > n - 2 ? 'end' : 'middle' }, data.steps[i].split(' to ')[0]));
    }
    art.append(svg('path', { d: line(s.earlier), fill: 'none', stroke: '#7F8BB5', 'stroke-width': 2, 'stroke-dasharray': '4 4', 'stroke-linejoin': 'round' }));
    art.append(svg('path', { d: `${line(s.now)}L${x(n - 1)} ${y(0)}L${x(0)} ${y(0)}Z`, fill: '#4C86FF', 'fill-opacity': 0.1 }));
    art.append(svg('path', { d: line(s.now), fill: 'none', stroke: '#4C86FF', 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
    const cross = svg('g', { visibility: 'hidden' });
    const bar = svg('path', { stroke: 'rgba(148,163,255,.4)' });
    const dot = svg('circle', { r: 5, fill: '#4C86FF', stroke: '#0F1732', 'stroke-width': 2 });
    cross.append(bar, dot);
    art.append(cross);

    const legend = document.createElement('p');
    legend.className = 'ad-legend';
    [['', `Last ${data.label}`], ['is-before', `The ${data.label} before`]].forEach(([name, text]) => {
      const item = document.createElement('span');
      item.className = name;
      item.append(document.createElement('i'), text);
      legend.append(item);
    });
    const tip = document.createElement('div');
    tip.className = 'ad-tip';
    tip.hidden = true;
    box.replaceChildren(legend, art, tip);

    let at = -1;
    function point(i) {
      at = Math.max(0, Math.min(n - 1, i));
      cross.setAttribute('visibility', 'visible');
      bar.setAttribute('d', `M${x(at)} ${PAD.top}V${HEIGHT - PAD.bottom}`);
      dot.setAttribute('cx', x(at)); dot.setAttribute('cy', y(s.now[at]));
      const now = document.createElement('b');
      now.textContent = show(s.now[at], s);
      tip.replaceChildren(data.steps[at], document.createElement('br'), now, document.createElement('br'), `Before: ${show(s.earlier[at], s)}`);
      tip.hidden = false;
      const left = 20 + x(at) * (art.clientWidth / wide);
      tip.style.left = `${left + tip.offsetWidth + 24 > box.clientWidth ? left - tip.offsetWidth - 12 : left + 12}px`;
      tip.style.top = `${art.getBoundingClientRect().top - box.getBoundingClientRect().top + 10}px`;
    }
    const away = () => { cross.setAttribute('visibility', 'hidden'); tip.hidden = true; at = -1; };
    art.addEventListener('pointermove', (e) => {
      const r = art.getBoundingClientRect();
      point(Math.round((((e.clientX - r.left) * wide) / r.width - PAD.left) / ((wide - PAD.left - PAD.right) / Math.max(1, n - 1))));
    });
    art.addEventListener('pointerleave', away);
    art.addEventListener('blur', away);
    art.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
      e.preventDefault();
      point(at < 0 ? n - 1 : at + (e.key === 'ArrowRight' ? 1 : -1));
    });
    values(s);
  }

  function values(s) {
    const table = document.createElement('table');
    const row = (tag, cells) => { const tr = document.createElement('tr'); cells.forEach((c) => { const td = document.createElement(tag); td.textContent = c; tr.append(td); }); table.append(tr); };
    row('th', [data.step === 'day' ? 'Day' : 'Days', s.label, 'The period before']);
    data.steps.forEach((name, i) => row('td', [name, show(s.now[i], s), show(s.earlier[i], s)]));
    root.querySelector('.ad-values div').replaceChildren(table);
  }

  function choose(i, focus) {
    chosen = (i + tabs.length) % tabs.length;
    tabs.forEach((t, k) => { t.setAttribute('aria-selected', String(k === chosen)); t.tabIndex = k === chosen ? 0 : -1; });
    box.setAttribute('aria-labelledby', tabs[chosen].id);
    if (focus) tabs[chosen].focus();
    draw();
  }
  tabs.forEach((t, i) => {
    t.addEventListener('click', () => choose(i));
    t.addEventListener('keydown', (e) => { if (e.key === 'ArrowRight') choose(i + 1, true); else if (e.key === 'ArrowLeft') choose(i - 1, true); });
  });
  let width = 0;
  new ResizeObserver(() => { if (box.clientWidth !== width) { width = box.clientWidth; draw(); } }).observe(box);
})();

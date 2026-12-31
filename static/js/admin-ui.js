// Shared by every admin page: windows instead of the browser's own boxes, menus, the search window, waiting counts,
// files to download. Loaded before admin-auth.js, also on the signed-out admin pages (which use only JFDialog).
(function () {
  const make = (tag, className, text) => {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  };

  // ------------------------------------------------------------------------------------------ windows --
  // Resolves to null when it is cancelled, else to the text of the field ('' without a field).
  function open({ title, text, ok, danger, field, cancel = true }) {
    return new Promise((resolve) => {
      const box = make('dialog', 'ad-dialog');
      const form = make('form');
      form.method = 'dialog';
      const head = make('h2', '', title);
      head.id = 'ad-dialog-title';
      box.setAttribute('aria-labelledby', head.id);
      form.append(head);
      if (text) form.append(make('p', '', text));
      let input;
      if (field) {
        const label = make('label', '', field.label);
        input = make(field.short ? 'input' : 'textarea');
        if (field.short) input.type = 'text'; else input.rows = 3;
        input.maxLength = field.max || 500;
        input.required = Boolean(field.required);
        label.append(input);
        form.append(label);
        if (field.picks && field.picks.length) {
          const picks = make('div', 'ad-picks');
          field.picks.forEach((pick) => {
            const b = make('button', '', pick);
            b.type = 'button';
            b.addEventListener('click', () => { input.value = [input.value.trim(), pick].filter(Boolean).join(' ').slice(0, input.maxLength); input.focus(); });
            picks.append(b);
          });
          form.append(picks);
        }
      }
      const foot = make('footer');
      if (cancel) {
        const no = make('button', 'btn btn-outline', 'Cancel');
        no.type = 'button';
        no.addEventListener('click', () => box.close());
        foot.append(no);
      }
      const yes = make('button', `btn ${danger ? 'btn-danger' : 'btn-primary'}`, ok || 'OK');
      yes.type = 'submit';
      foot.append(yes);
      form.append(foot);
      box.append(form);
      let answer = null;
      form.addEventListener('submit', () => { answer = input ? input.value.trim() : ''; });
      box.addEventListener('close', () => { box.remove(); resolve(answer); });
      document.body.append(box);
      box.showModal();
      (input || yes).focus();
    });
  }

  const DANGER = /^(delete|remove|revoke|end|reject|suspend|expire|sign out|log out|reset)/i;

  window.JFDialog = {
    open,
    // The question becomes the title, what follows it the text; the button repeats what was pressed.
    confirm(question, button) {
      const cut = question.indexOf('?') + 1;
      const ok = ((button && button.textContent) || '').trim() || 'Continue';
      return open({ title: cut ? question.slice(0, cut) : question, text: cut ? question.slice(cut).trim() : '', ok, danger: DANGER.test(ok) })
        .then((answer) => answer !== null);
    },
    say(text) { return open({ title: text, ok: 'Close', cancel: false }); },
  };

  // -------------------------------------------------------------------------------------------- menus --
  // The browser opens and closes [popover] by itself; here it only gets its place next to the button.
  document.addEventListener('toggle', (e) => {
    const menu = e.target;
    if (!menu.matches || !menu.matches('.ad-menu') || e.newState !== 'open') return;
    const at = document.querySelector(`[popovertarget="${menu.id}"]`).getBoundingClientRect();
    const below = at.bottom + 6 + menu.offsetHeight < window.innerHeight;
    menu.style.top = `${below ? at.bottom + 6 : Math.max(8, at.top - 6 - menu.offsetHeight)}px`;
    menu.style.left = `${Math.max(8, Math.min(at.right - menu.offsetWidth, window.innerWidth - menu.offsetWidth - 8))}px`;
  }, true);
  window.addEventListener('scroll', (e) => {
    const menu = document.querySelector('.ad-menu:popover-open');
    if (menu && !menu.contains(e.target)) menu.hidePopover();
  }, { capture: true, passive: true });

  const base = document.querySelector('meta[name="admin-base"]');
  if (!base || !document.querySelector('.ad-side')) return;          // a signed-out page

  // ----------------------------------------------------------------------------------- waiting counts --
  async function counts() {
    let data;
    try { data = await (await fetch(`${base.content}/waiting.json`, { headers: { Accept: 'application/json' } })).json(); } catch (e) { return; }
    document.querySelectorAll('[data-ad-count]').forEach((el) => {
      const n = data[el.dataset.adCount] || 0;
      el.textContent = n > 99 ? '99+' : n;
      el.setAttribute('aria-label', `${n} waiting`);
      el.hidden = !n;
    });
  }
  window.JFAdminCounts = counts;
  counts();

  // ------------------------------------------------------------------------------------ search window --
  const finder = document.getElementById('ad-finder');
  const input = finder.querySelector('input');
  const found = document.getElementById('ad-found');
  const pages = [...document.querySelectorAll('.ad-side .ad-link')].map((a) => ({ label: a.querySelector('span').textContent, url: a.getAttribute('href') }));
  pages.push({ label: 'My security', url: `${base.content}/security` });
  let on = 0;
  let asked = 0;

  const items = () => [...found.querySelectorAll('a, button')];
  function mark(n) {
    const all = items();
    on = all.length ? (n + all.length) % all.length : 0;
    all.forEach((el, i) => el.classList.toggle('is-on', i === on));
    if (all[on]) all[on].scrollIntoView({ block: 'nearest' });
  }
  function rows(title, list) {
    if (!list.length) return;
    found.append(make('h3', '', title));
    list.forEach((r) => {
      const a = make('a', '', r.label);
      a.href = r.url;
      if (r.detail) a.append(make('small', '', r.detail));
      found.append(a);
    });
  }
  function draw() {
    asked += 1;
    const q = input.value.trim();
    found.replaceChildren();
    rows('Pages', pages.filter((p) => p.label.toLowerCase().includes(q.toLowerCase())));
    if (q && finder.dataset.records) {
      const b = make('button', '', `Search jobs and people for “${q}”`);
      b.type = 'button';
      b.addEventListener('click', records);
      found.append(b);
    } else if (!items().length) found.append(make('p', '', 'No page has this name.'));
    mark(0);
  }
  // Names and email addresses are personal data: sent only when asked for, and never in a web address.
  async function records() {
    const q = input.value.trim();
    const mine = ++asked;
    found.replaceChildren(make('p', '', 'Searching…'));
    let data = {};
    try {
      data = await (await fetch('/api/admin/search', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ q }) })).json();
    } catch (e) { data = {}; }
    if (mine !== asked) return;
    found.replaceChildren();
    if (!data.ok) { found.append(make('p', '', data.error || 'The search did not work. Try again.')); return; }
    if (!data.found.length) { found.append(make('p', '', `Nothing found for “${q}”. Check the spelling, or search for one word only.`)); return; }
    [...new Set(data.found.map((r) => r.group))].forEach((g) => rows(g, data.found.filter((r) => r.group === g).map((r) => ({ ...r, url: base.content + r.url }))));
    mark(0);
  }
  function find() { if (finder.open) return; input.value = ''; draw(); finder.showModal(); input.focus(); }
  input.addEventListener('input', draw);
  finder.querySelector('form').addEventListener('submit', (e) => { e.preventDefault(); if (items()[on]) items()[on].click(); });
  finder.addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    e.preventDefault();
    mark(on + (e.key === 'ArrowDown' ? 1 : -1));
  });
  finder.addEventListener('click', (e) => { if (e.target === finder) finder.close(); });
  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'k' && !document.querySelector('dialog[open]')) { e.preventDefault(); find(); }
  });
  document.querySelector('[data-ad-find]').addEventListener('click', find);

  // ----------------------------------------------------------------------------------------- download --
  document.addEventListener('click', async (e) => {
    const button = e.target.closest('[data-export]');
    if (!button) return;
    if (button.dataset.confirm && !await window.JFDialog.confirm(button.dataset.confirm, button)) return;
    button.disabled = true;
    let data = {};
    try {
      data = await (await fetch(`/api/admin/export/${button.dataset.export}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })).json();
    } catch (err) { data = {}; }
    button.disabled = false;
    if (!data.ok) { window.JFDialog.say(data.error || 'The file was not made. Please try again.'); return; }
    const a = make('a');
    a.href = URL.createObjectURL(new Blob([data.text], { type: 'text/csv;charset=utf-8' }));
    a.download = data.name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    window.showToast(data.message, { icon: 'download' });
  });
})();

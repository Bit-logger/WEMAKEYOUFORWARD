// Check jobs: read one ad after the other. A decision takes the ad off the list and opens the next one.
(function () {
  const desk = document.querySelector('[data-ad-desk]');
  if (!desk) return;
  const lines = () => [...desk.querySelectorAll('[data-pick]')];
  const article = (id) => desk.querySelector(`[data-ad-job="${id}"]`);
  const line = (id) => desk.querySelector(`[data-pick="${id}"]`);
  const chosen = () => [...desk.querySelectorAll('[data-pick] input:checked')].map((x) => Number(x.value));
  const all = desk.querySelector('[data-pick-all]');
  const MESSAGE = { check: 'marked as checked', approve: 'approved', reject: 'rejected', suspend: 'suspended' };
  let now = Number(lines()[0].dataset.pick);
  let busy = false;

  function show(id, focus) {
    now = id;
    lines().forEach((li) => {
      const on = Number(li.dataset.pick) === id;
      li.classList.toggle('is-on', on);
      const b = li.querySelector('button');
      if (on) b.setAttribute('aria-current', 'true'); else b.removeAttribute('aria-current');
      article(li.dataset.pick).hidden = !on;
      if (on) li.scrollIntoView({ block: 'nearest' });
      if (on && focus) b.focus({ preventScroll: true });
    });
    const top = article(id).getBoundingClientRect().top;
    if (top < 60 || top > window.innerHeight - 200) window.scrollBy({ top: top - 76 });
  }

  function step(by) {
    const ids = lines().map((li) => Number(li.dataset.pick));
    const next = ids[ids.indexOf(now) + by];
    if (next) show(next, true);
  }

  function count() {
    const n = chosen().length;
    desk.querySelector('[data-picked]').textContent = n ? `${n} chosen` : 'Choose several';
    desk.querySelector('[data-bulk]').hidden = !n;
    all.checked = n > 0 && n === lines().length;
    all.indeterminate = n > 0 && n < lines().length;
  }

  async function decide(action, ids) {
    if (busy || !ids.length) return;
    busy = true;
    try {
      let reason = '';
      const what = ids.length === 1 ? `“${article(ids[0]).dataset.title}”` : `${ids.length} job ads`;
      if (action === 'reject' || action === 'suspend') {
        const word = action === 'reject' ? 'Reject' : 'Suspend';
        reason = await window.JFDialog.open({ title: `${word} ${what}?`, ok: word, danger: true,
          text: action === 'reject' ? 'Job seekers can’t see it. The employer can correct it and send it again.' : 'Job seekers can’t see it, and the employer can’t change it.',
          field: { label: 'Reason for the employer (optional)', max: 300, picks: window.JFReasons } });
        if (reason === null) return;
      } else if (ids.length > 1 && !await window.JFDialog.confirm(`${action === 'check' ? 'Mark' : 'Approve'} ${what}${action === 'check' ? ' as checked' : ''}?`, { textContent: action === 'check' ? 'Mark as checked' : 'Approve' })) return;
      let data = {};
      try {
        data = await (await fetch('/api/admin/jobs/bulk', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids, action, reason }) })).json();
      } catch (e) { data = { error: 'No connection. Reload the page to see what was changed.' }; }
      if (!data.ok) { window.JFDialog.say(data.error || 'Nothing was changed. Please try again.'); return; }
      const order = lines().map((li) => Number(li.dataset.pick));
      data.done.forEach((id) => { if (line(id)) { line(id).remove(); article(id).remove(); } });
      const move = (tab, by) => { if (tab) tab.textContent = Math.max(0, Number(tab.textContent) + by); };
      move(document.querySelector('main [aria-label="Filter"] [aria-current] [data-n]'), -data.done.length);
      if (action === 'reject' || action === 'suspend') move(document.querySelector('main [aria-label="Filter"] [href="?show=stopped"] [data-n]'), data.done.length);
      if (data.done.length) window.showToast(data.done.length === 1 ? `Job ${MESSAGE[action]}.` : `${data.done.length} jobs ${MESSAGE[action]}.`, { icon: 'clipboard-check' });
      if (window.JFAdminCounts) window.JFAdminCounts();
      if (!lines().length) { window.location.reload(); return; }
      count();
      if (!line(now)) show(order.slice(order.indexOf(now)).concat(order).find((id) => line(id)), true);
      if (data.failed.length) window.JFDialog.say(data.failed.map((f) => `Job ${f.id}: ${f.error}`).join(' '));
    } finally { busy = false; }
  }

  desk.addEventListener('click', (e) => {
    const button = e.target.closest('[data-decide]');
    if (button) { decide(button.dataset.decide, button.closest('[data-bulk]') ? chosen() : [now]); return; }
    const pick = e.target.closest('[data-pick] > button');
    if (pick) show(Number(pick.parentElement.dataset.pick));
  });
  desk.addEventListener('change', (e) => {
    if (e.target === all) desk.querySelectorAll('[data-pick] input').forEach((x) => { x.checked = all.checked; });
    count();
  });
  document.addEventListener('keydown', (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || document.querySelector('dialog[open]')) return;
    if (e.target.matches('input:not([type="checkbox"]), textarea, select')) return;
    const key = e.key.toLowerCase();
    if (key === 'j') step(1);
    else if (key === 'k') step(-1);
    else if (key === 'a' || key === 'r') {
      const button = [...article(now).querySelectorAll('[data-decide]')].find((b) => (key === 'r' ? b.dataset.decide === 'reject' : ['check', 'approve'].includes(b.dataset.decide)));
      if (button) { e.preventDefault(); button.click(); }
    }
  });
})();

// Critical admin actions ask for the passkey again (base.html adds the form token to every request).
(function () {
  const nativeFetch = window.fetch.bind(window);
  window.fetch = async function (url, opts) {
    opts = opts || {};
    const isAdminApi = typeof url === 'string' && url.startsWith('/api/admin/');
    let resp = await nativeFetch(url, opts);
    // Critical actions (deletions, settings) need a fresh passkey check: run it, then retry the request once.
    if (isAdminApi && resp.status === 401 && window.JFAdmin) {
      let data = {};
      try { data = await resp.clone().json(); } catch (e) { data = {}; }
      if (data.reauth_required) {
        try { await window.JFAdmin.reauth(); } catch (e) { return resp; }
        resp = await nativeFetch(url, opts);
      }
    }
    return resp;
  };
})();

(function () {
  try { window.JFReasons = JSON.parse(document.getElementById('ad-reasons').textContent); } catch (e) { window.JFReasons = []; }
  const DONE = 'jf-admin-done';           // admin-manage.js shows it after the page has loaded again
  const DECIDED = { approve: 'Job approved. It is online now.', reject: 'Job rejected. It is offline.',
    review: 'Job is under review and offline.', suspend: 'Job suspended. It is offline.' };

  async function send(url, body) {
    try {
      const resp = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
      const data = await resp.json().catch(() => ({}));
      return resp.ok && data.ok ? data : { error: data.error || data.message || 'Nothing was changed. Please try again.' };
    } catch (e) { return { error: 'No connection. Nothing was changed.' }; }
  }

  function finish(data, message, next) {
    if (data.error) { window.JFDialog.say(data.error); return; }
    try { sessionStorage.setItem(DONE, message); } catch (e) { /* private window: no message */ }
    if (next) window.location.assign(next); else window.location.reload();
  }

  const reason = (title, text, ok) => window.JFDialog.open({ title, text, ok, danger: true,
    field: { label: 'Reason for the employer (optional)', max: 300, picks: window.JFReasons } });

  async function moderate({ moderateId: id, moderateAction: action, title, next }) {
    const name = title ? `“${title}”` : `job ${id}`;
    if (action === 'delete') {
      const why = await reason(`Delete ${name}?`, 'The job and all its applications are gone for good. The employer gets a message.', 'Delete');
      if (why !== null) finish(await send(`/api/admin/jobs/${id}/delete`, { reason: why }), 'Job deleted.', next);
      return;
    }
    let why = '';
    if (action === 'reject') why = await reason(`Reject ${name}?`, 'Job seekers can’t see it. The employer can correct it and send it again.', 'Reject');
    if (action === 'suspend') why = await reason(`Suspend ${name}?`, 'Job seekers can’t see it, and the employer can’t change it.', 'Suspend');
    if (why !== null) finish(await send(`/api/admin/jobs/${id}/moderate`, { action, reason: why }), DECIDED[action]);
  }

  async function deleteUser({ deleteUser: id, userType, email, next }) {
    const employer = userType === 'employer';
    const why = await window.JFDialog.open({ title: `Delete the account of ${email}?`, ok: 'Delete', danger: true,
      text: employer ? 'The company, its job ads and all applications to them are gone for good.' : 'The profile, the CV and all applications are gone for good.',
      field: employer ? { label: 'Reason for the employer (optional). They get it by email.', max: 300 } : null });
    if (why !== null) finish(await send(`/api/admin/users/${userType}/${id}/delete`, { reason: why }), 'Account deleted.', next);
  }

  async function employerHistory(button) {
    const row = button.closest('tr');
    const open = button.getAttribute('aria-expanded') === 'true';
    button.setAttribute('aria-expanded', String(!open));
    if (open) { row.nextElementSibling.remove(); return; }
    const cell = document.createElement('td');
    cell.colSpan = row.cells.length;
    cell.textContent = 'Loading…';
    const line = document.createElement('tr');
    line.append(cell);
    row.after(line);
    let data;
    try { data = await (await fetch(`/api/admin/employers/${button.dataset.employerHistory}/history`)).json(); } catch (err) { data = {}; }
    if (!data.ok) { cell.textContent = data.error || 'The history could not be loaded.'; return; }
    if (!data.history.length) { cell.textContent = 'Nothing has happened yet.'; return; }
    const list = document.createElement('ul');
    list.className = 'space-y-2 max-h-96 overflow-y-auto';
    data.history.forEach((entry) => {
      const item = document.createElement('li');
      item.className = 'break-words';
      const what = document.createElement('strong');
      what.textContent = `${entry.what}, ${entry.at.slice(0, 16).replace('T', ' ')} UTC`;
      item.append(what, document.createElement('br'), entry.detail || '');
      list.append(item);
    });
    cell.replaceChildren(list);
  }

  async function messageEmployer(button) {
    const message = await window.JFDialog.open({ title: `Message to ${button.dataset.email}`, ok: 'Send message',
      text: 'They get it as a notification and by email.', field: { label: 'Your message', required: true, max: 500 } });
    if (!message) return;
    finish(await send(`/api/admin/employers/${button.dataset.employerMessage}/message`, { message }), 'Message sent.');
  }

  document.addEventListener('click', async (e) => {
    const button = e.target.closest('[data-moderate-id], [data-resolve-report], [data-employer-history], [data-employer-message], [data-delete-user], [data-delete-resume]');
    if (!button) return;
    const d = button.dataset;
    if (d.moderateId) moderate(d);
    else if (d.resolveReport) finish(await send(`/api/admin/reports/${d.resolveReport}/resolve`), 'Report marked resolved.');
    else if (d.employerHistory) employerHistory(button);
    else if (d.employerMessage) messageEmployer(button);
    else if (d.deleteUser) deleteUser(d);
    else if (await window.JFDialog.confirm(`Delete the CV of ${d.email}? Their account stays. This cannot be undone.`, button)) {
      finish(await send(`/api/admin/users/seeker/${d.deleteResume}/resume/delete`), 'CV deleted.');
    }
  });
})();


// Settings: where locations can be searched (Australia only / worldwide)
(function () {
  const card = document.getElementById('location-scope-card');
  if (!card) return;
  const buttons = card.querySelectorAll('[data-scope]');
  const paint = (scope) => buttons.forEach((b) => b.setAttribute('aria-checked', String(b.dataset.scope === scope)));
  buttons.forEach((b) => b.addEventListener('click', async () => {
    if (b.getAttribute('aria-checked') === 'true') return;
    buttons.forEach((x) => { x.disabled = true; });
    try {
      const res = await fetch('/api/admin/settings/location-scope', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ scope: b.dataset.scope }) });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'The setting was not saved.');
      paint(data.scope);
      window.showToast(data.scope === 'WORLD' ? 'Locations are now worldwide.' : 'Locations are now limited to Australia.', { icon: 'globe-2' });
    } catch (e) { window.JFDialog.say(e.message); }
    buttons.forEach((x) => { x.disabled = false; });
  }));
})();

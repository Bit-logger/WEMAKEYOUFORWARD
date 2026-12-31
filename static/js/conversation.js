// An open conversation: new messages appear by themselves; block and report. Texts are set with textContent, never as HTML.
(function () {
  const thread = document.getElementById('thread');
  if (!thread) return;
  const { url, role, person } = thread.dataset;
  let last = Number(thread.dataset.last);
  const EVERY = 8000;                                     // milliseconds between two questions to the server

  document.getElementById('reply')?.scrollIntoView({ block: 'end' });

  function show(m) {
    const li = document.createElement('li');
    li.className = 'jf-message' + (m.sender === role ? ' is-mine' : '');
    if (m.body) {
      const p = document.createElement('p');
      p.className = 'whitespace-pre-wrap break-words text-sm';
      p.textContent = m.body;
      li.append(p);
    }
    if (m.file) {
      const a = document.createElement('a');
      a.className = 'auth-link text-sm break-all';
      a.href = m.file.url;
      a.textContent = m.file.name;
      li.append(a);
    }
    const when = document.createElement('p');
    when.className = 'text-xs text-ink/50 mt-1';
    when.textContent = `${m.sender === role ? 'You' : person} · ${new Date(m.created_at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}`;
    li.append(when);
    thread.append(li);
    document.getElementById('no-messages')?.classList.add('hidden');
  }

  let busy = false;
  async function look() {
    if (document.hidden || busy) return;
    busy = true;
    try {
      const res = await fetch(`${url}?after=${last}`, { credentials: 'same-origin' });
      const data = await res.json();
      if (data.ok) data.messages.forEach((m) => { if (m.id > last) { last = m.id; show(m); } });
    } catch (e) { /* no connection: the next try may work */ }
    busy = false;
  }
  window.setInterval(look, EVERY);
  document.addEventListener('visibilitychange', look);

  const form = document.querySelector('form#reply');
  form?.addEventListener('submit', (e) => {
    if (!form.body.value.trim() && !form.file.files.length) {
      e.preventDefault();
      showToast('Write a message or choose a file.', { icon: 'alert-circle' });
      return;
    }
    form.querySelector('[type="submit"]').disabled = true;           // no second message on a double click
  });

  document.addEventListener('click', async (e) => {
    const button = e.target.closest('[data-conversation]');
    if (!button) return;
    const action = button.dataset.conversation;
    let body = { blocked: button.dataset.blocked === 'true' };
    if (action === 'report') {
      const reason = window.prompt('What is wrong with this conversation? Our team reads your answer.');
      if (!reason) return;
      body = { reason };
    } else if (body.blocked && !window.confirm('Block this conversation? Nobody can write here until you unblock it.')) return;
    let data = {};
    try {
      const res = await fetch(`${url}/${action}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      data = await res.json();
    } catch (err) { data = { error: 'No connection. Please try again.' }; }
    showToast(data.message || data.error, { icon: data.ok ? 'check-circle-2' : 'alert-circle' });
    if (data.ok && action === 'block') window.location.reload();
  });
})();

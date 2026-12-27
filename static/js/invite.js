/* Employer dashboard: recommended candidates and "Invite to apply". Texts are set with textContent, never as HTML. */
(function () {
  const box = document.querySelector('[data-recommended]');
  if (!box) return;

  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  };

  const note = (text) => box.replaceChildren(el('p', 'text-xs text-cream/55', text));

  async function invite(candidate, button) {
    button.disabled = true;
    let result = {};
    try {
      const res = await fetch(`/api/employer/jobs/${candidate.job_id}/invite`, {
        method: 'POST', body: JSON.stringify({ candidate_id: candidate.id }),
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]').content },
      });
      result = await res.json();
    } catch (err) { result = { error: 'No connection. Please try again.' }; }
    if (result.ok) button.textContent = 'Invited';
    else button.disabled = false;
    showToast(result.ok ? result.message : result.error || 'Something went wrong. Please try again.',
      { icon: result.ok ? 'mail-check' : 'alert-circle' });
  }

  function card(c) {
    const item = el('article', 'min-w-0 rounded-2xl p-4 border border-white/10 bg-white/[0.035] flex flex-col');
    const top = el('div', 'flex items-center gap-3');
    top.append(el('span', 'nx-avatar', c.initials));
    const who = el('div', 'min-w-0 flex-1');
    who.append(el('p', 'text-sm font-semibold text-white truncate', c.name),
      el('p', 'text-[11px] text-cream/55 truncate', [c.headline, c.location].filter(Boolean).join(' · ')));
    top.append(who, el('span', 'text-[10px] px-2 py-0.5 rounded-full bg-mint/15 text-mint font-bold shrink-0 whitespace-nowrap', `${c.score}% Match`));
    const skills = el('div', 'flex flex-wrap gap-1.5 mt-3');
    c.matched.forEach((s) => skills.append(el('span', 'px-2 py-0.5 rounded-md text-[10.5px] bg-mint/15 text-mint', s)));
    const button = el('button', 'btn btn-primary btn-sm w-full justify-center', c.invited ? 'Invited' : 'Invite to apply');
    button.type = 'button';
    button.disabled = c.invited;
    button.setAttribute('aria-label', `Invite ${c.name} to apply for ${c.job_title}`);
    button.addEventListener('click', () => invite(c, button));
    const foot = el('div', 'mt-auto pt-3');
    foot.append(el('p', 'text-xs text-cream/70 truncate mb-3', `Best fit: ${c.job_title}`), button);
    item.append(top, skills, foot);
    return item;
  }

  fetch(box.dataset.recommended, { credentials: 'same-origin' })
    .then((res) => res.json())
    .then((data) => {
      if (!data.ok) note(data.error || 'This is not available right now.');
      else if (data.candidates.length) box.replaceChildren(...data.candidates.map(card));
      else note('No matching candidates yet. They appear here when job seekers with the right skills join, or when you have a live job.');
    })
    .catch(() => note('This is not available right now. Please try again later.'));
})();

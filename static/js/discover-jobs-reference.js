(function () {
  'use strict';
  const opts = window.JOBFLEX_FILTER_OPTIONS || window.NEXORA_FILTER_OPTIONS || {};
  const savedIds = new Set((window.JOBFLEX_SAVED || window.NEXORA_SAVED || []).map(Number));
  const appliedIds = new Set((window.JOBFLEX_APPLIED || window.NEXORA_APPLIED || []).map(Number));
  const state = { keyword: '', used: '', location: '', type: '', experience: '', modes: new Set(), types: new Set(), industries: new Set(), minSalary: 0, sort: 'relevance' };
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const fmt = value => Number(value || 0).toLocaleString('en-AU');
  const postedLabel = days => Number(days) <= 0 ? 'Today' : Number(days) === 1 ? '1 day ago' : Number(days) < 7 ? `${days} days ago` : Number(days) < 14 ? '1 week ago' : `${Math.floor(Number(days) / 7)} weeks ago`;
  const TYPING_PAUSE = 300;                 // search once, this many ms after the last key
  const words = text => String(text ?? '').toLowerCase().replace(/[^a-z0-9+#.\s]/g, ' ').split(/\s+/).filter(word => word.length > 1);

  function hl(text) {
    const safe = escapeHtml(text);
    const toks = words(state.used);
    if (!toks.length) return safe;
    const re = new RegExp('(' + toks.map(t => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|') + ')', 'ig');
    return safe.replace(re, '<mark class="nx-hl">$1</mark>');
  }

  function card(job) {
    const id = Number(job.id);
    const isSaved = savedIds.has(id);
    const isApplied = appliedIds.has(id);
    const tags = (Array.isArray(job.tags) ? job.tags : []).slice(0, 4).map(t => `<span class="nx-discover-tag">${escapeHtml(t)}</span>`).join('');
    const featured = job.featured ? '<span class="nx-discover-featured"><i data-lucide="star"></i>Featured</span>' : '';
    const urgent = job.urgent ? '<span class="nx-discover-featured nx-discover-urgent">Urgent hire</span>' : '';
    const logoColor = /^#[0-9a-f]{6}$/i.test(String(job.company_color || '')) ? job.company_color : '#147de5';
    const isEmployer = (window.JOBFLEX_ROLE || window.NEXORA_ROLE) === 'employer';
    const showQuickApply = !isEmployer;
    const viewBtn = isEmployer ? `<a class="nx-discover-apply-button" href="/jobs/${id}">View job <i data-lucide="arrow-right"></i></a>` : '';
    return `<article class="nx-discover-job-card" data-job-card="${id}">
      <span class="nx-discover-job-logo" style="background:${logoColor};color:${inkOn(logoColor)}" aria-hidden="true">${job.company_logo ? `<img class="jf-logo" src="${escapeHtml(job.company_logo)}" alt="" loading="lazy">` : escapeHtml(job.company_initials)}</span>
      <div class="nx-discover-job-info">
        <div class="nx-discover-job-title-row"><a class="nx-discover-job-title" href="/jobs/${id}">${hl(job.title)}</a>${featured}${urgent}</div>
        <div class="nx-discover-company">${escapeHtml(job.company)}</div>
        <div class="nx-discover-tags">${tags}</div>
      </div>
      <div class="nx-discover-job-meta">
        <span class="nx-discover-salary"><i data-lucide="briefcase-business"></i><strong>A$${fmt(job.salary_min)} – ${fmt(job.salary_max)}</strong></span>
        <span><i data-lucide="map-pin"></i>${escapeHtml(job.location)}</span>
        <span><i data-lucide="briefcase"></i>${escapeHtml(job.type)} · ${escapeHtml(job.mode)}</span>
        <span><i data-lucide="clock-3"></i>${escapeHtml(postedLabel(job.posted_days_ago))}</span>
      </div>
      <div class="nx-discover-job-actions">
        ${isEmployer ? viewBtn : ''}${isEmployer ? '' : `<button type="button" class="nx-discover-save-button ${isSaved ? 'is-saved' : ''}" data-save-btn="${id}"><i data-lucide="bookmark" ${isSaved ? 'fill="currentColor"' : ''}></i><span data-save-label>${isSaved ? 'Saved' : 'Save'}</span></button>`}
        ${showQuickApply ? (isApplied ? '<button type="button" class="nx-discover-apply-button" disabled>Applied</button>' : `<button type="button" class="nx-discover-apply-button" data-apply="${id}">Apply Now <i data-lucide="arrow-right"></i></button>`) : ''}
      </div>
    </article>`;
  }

  function syncActiveChips() {
    $$('[data-work-mode]').forEach(button => button.classList.toggle('is-active', state.modes.has(button.dataset.workMode)));
    $$('[data-job-type]').forEach(button => button.classList.toggle('is-active', state.types.has(button.dataset.jobType)));
    $$('[data-popular-query]').forEach(button => button.classList.toggle('is-active', state.keyword.toLowerCase() === button.dataset.popularQuery.toLowerCase()));
    $$('[data-industry-filter]').forEach(input => input.checked = state.industries.has(input.value));
  }

  /* ---- the server searches and sends 25 jobs at a time (search_jobs in api.py); the first ones come with the page ---- */
  const SKELETON = `<div class="nx-discover-job-card nx-discover-loading" aria-hidden="true"><span class="skeleton nx-discover-job-logo"></span>
    <div><i class="skeleton"></i><i class="skeleton"></i></div><div><i class="skeleton"></i><i class="skeleton"></i></div><i class="skeleton"></i></div>`;
  let page = 1, latest = 0;

  function show(answer, more) {
    const list = $('#job-list'), note = $('#discover-corrected'), better = answer.corrected_to;
    page = answer.page;
    state.used = better || state.keyword;
    note.hidden = !better;
    note.innerHTML = better ? `No results for “${escapeHtml(state.keyword.trim())}”. Showing results for <strong>${escapeHtml(better)}</strong>.` : '';
    $('#results-count').textContent = answer.total.toLocaleString('en-AU');
    const cards = answer.jobs.map(card).join('');
    if (more) list.insertAdjacentHTML('beforeend', cards); else list.innerHTML = cards;
    list.removeAttribute('aria-busy');
    $('#empty-state').hidden = answer.total > 0;
    $('#discover-more-jobs').hidden = page * answer.per_page >= answer.total;
    if (window.lucide) window.lucide.createIcons();
  }

  async function load(more) {
    const mine = ++latest, list = $('#job-list'), button = $('#discover-more-jobs'), problem = $('#load-problem');
    const query = searchParams();
    query.set('sort', state.sort);
    query.set('page', more ? page + 1 : 1);
    problem.hidden = true; $('#empty-state').hidden = true; button.disabled = true;
    list.setAttribute('aria-busy', 'true');
    const slow = window.setTimeout(() => {          // a quick answer needs no placeholder
      if (more) list.insertAdjacentHTML('beforeend', SKELETON); else { list.innerHTML = SKELETON.repeat(4); button.hidden = true; }
    }, 150);
    let answer, said = '';
    try {
      const response = await fetch(`/api/jobs?${query}`, { headers: { Accept: 'application/json' } });
      answer = await response.json();
      if (!answer.ok) { said = answer.error; answer = null; }
    } catch (_) { answer = null; }
    window.clearTimeout(slow);
    if (mine !== latest) return;                    // a newer search is on its way
    $$('.nx-discover-loading', list).forEach(el => el.remove());
    button.disabled = false;
    if (answer) { show(answer, more); return; }
    list.removeAttribute('aria-busy');
    if (!more) { list.innerHTML = ''; $('#results-count').textContent = '–'; }
    button.hidden = true;
    problem.hidden = false;
    $('#load-problem-text').textContent = said || 'Check your internet connection, then try again.';
    $('#discover-try-again').onclick = () => load(more);
  }

  function render() {
    state.used = state.keyword;
    syncActiveChips();
    renderActiveFilters();
    syncUrl();
    load(false);
  }

  function activeFilterList() {
    const out = [];
    if (state.keyword.trim()) out.push({ label: `“${state.keyword.trim()}”`, clear: () => { state.keyword = ''; $('#filter-keyword').value = ''; const g = $('#nx-discover-global-query'); if (g) g.value = ''; } });
    if (state.location.trim()) out.push({ label: state.location.trim(), clear: () => { state.location = ''; $('#filter-location').value = ''; } });
    if (state.type) out.push({ label: state.type, clear: () => { state.type = ''; $('#discover-filter-type').value = ''; } });
    if (state.experience) out.push({ label: state.experience, clear: () => { state.experience = ''; $('#discover-filter-experience').value = ''; } });
    state.modes.forEach(v => out.push({ label: v, clear: () => state.modes.delete(v) }));
    state.types.forEach(v => out.push({ label: v, clear: () => state.types.delete(v) }));
    state.industries.forEach(v => out.push({ label: v, clear: () => state.industries.delete(v) }));
    if (state.minSalary) out.push({ label: `A$${fmt(state.minSalary)}+`, clear: () => { state.minSalary = 0; $('#discover-min-salary').value = '0'; $('#discover-min-salary-label').textContent = 'A$0+'; } });
    return out;
  }

  function renderActiveFilters() {
    const box = $('#active-filters'); if (!box) return;
    const list = activeFilterList();
    box.hidden = !list.length;
    box.innerHTML = list.map((f, i) => `<button type="button" class="nx-active-chip" data-chip="${i}">${escapeHtml(f.label)}<i data-lucide="x"></i></button>`).join('') + (list.length ? '<button type="button" class="nx-active-clear" id="active-clear-all">Clear all</button>' : '');
    $$('[data-chip]', box).forEach(b => b.addEventListener('click', () => { list[Number(b.dataset.chip)].clear(); render(); }));
    $('#active-clear-all')?.addEventListener('click', clearFilters);
  }

  function currentFilters() {
    return { industries: [...state.industries], types: [...new Set([...state.types, state.type].filter(Boolean))], modes: [...state.modes],
      experience: state.experience, min_salary: state.minSalary };
  }

  function searchParams(params = new URLSearchParams()) {
    const filters = currentFilters();
    const values = { q: [state.keyword.trim()], location: [state.location.trim()], type: filters.types, mode: filters.modes,
      industry: filters.industries, experience: [filters.experience], salary: [filters.min_salary || ''] };
    Object.entries(values).forEach(([name, list]) => {
      params.delete(name);
      list.filter(Boolean).forEach(value => params.append(name, value));
    });
    return params;
  }

  function syncUrl() {
    try {
      const url = new URL(window.location.href);
      searchParams(url.searchParams);
      window.history.replaceState(null, '', url);
    } catch (_) { /* non-critical */ }
  }

  function collectFields() {
    state.keyword = $('#filter-keyword')?.value || '';
    state.location = $('#filter-location')?.value || '';
    state.type = $('#discover-filter-type')?.value || '';
    state.experience = $('#discover-filter-experience')?.value || '';
    state.sort = $('#discover-sort')?.value || 'relevance';
  }

  function clearFilters() {
    state.keyword = ''; state.location = ''; state.type = ''; state.experience = '';
    state.modes.clear(); state.types.clear(); state.industries.clear(); state.minSalary = 0; state.sort = 'relevance';
    $('#filter-keyword').value = ''; $('#filter-location').value = '';
    const g = $('#nx-discover-global-query'); if (g) g.value = '';
    $('#discover-filter-type').value = ''; $('#discover-filter-experience').value = '';
    $('#discover-sort').value = 'relevance'; $('#discover-min-salary').value = '0'; $('#discover-min-salary-label').textContent = 'A$0+';
    $('#discover-more-panel').hidden = true; $('#discover-more-toggle').setAttribute('aria-expanded', 'false');
    render();
  }

  document.addEventListener('click', event => {
    const save = event.target.closest('[data-save-btn]'), apply = event.target.closest('[data-apply]');
    if (save) remember(savedIds, save.dataset.saveBtn, () => window.toggleSaveJob(Number(save.dataset.saveBtn)), () => save.classList.contains('is-saved'));
    if (apply) remember(appliedIds, apply.dataset.apply, () => window.quickApply(Number(apply.dataset.apply), apply), () => apply.disabled);
  });
  async function remember(ids, id, work, isOn) {    // the next search must show the button as it is now
    await work();
    if (isOn()) ids.add(Number(id)); else ids.delete(Number(id));
  }

  async function createAlert() {
    const result = await seekerPost('/api/seeker/searches', { keywords: state.used, location: state.location,
      filters: currentFilters(), frequency: $('#discover-alert-frequency').value });
    if (!result) return;
    const link = document.createElement('a');
    link.className = 'nx-discover-saved-search'; link.href = result.search.url;
    link.innerHTML = `<span class="nx-side-search-icon"><i data-lucide="search"></i></span><span><strong>${escapeHtml(result.search.name)}</strong><small>${escapeHtml(result.search.details || 'Anywhere')}</small></span>`;
    $('#discover-saved-list').prepend(link);
    $('#discover-no-searches')?.remove();
    if (window.lucide) window.lucide.createIcons();
    showToast('Job alert created. New matching jobs will show up under the bell and in your email.', { icon: 'bell-ring' });
  }

  document.addEventListener('DOMContentLoaded', function () {
    const params = new URLSearchParams(window.location.search);
    if (params.get('q')) $('#filter-keyword').value = params.get('q');
    if (params.get('location')) $('#filter-location').value = params.get('location');
    params.getAll('industry').forEach(v => state.industries.add(v));
    params.getAll('type').forEach(v => state.types.add(v));
    params.getAll('mode').forEach(v => state.modes.add(v));
    if ((opts.experienceLevels || []).includes(params.get('experience'))) $('#discover-filter-experience').value = params.get('experience');
    state.minSalary = Math.max(0, Number(params.get('salary')) || 0);
    $('#discover-min-salary').value = String(state.minSalary);
    $('#discover-min-salary-label').textContent = `A$${fmt(state.minSalary)}+`;
    const globalQuery = $('#nx-discover-global-query');
    if (globalQuery) globalQuery.value = params.get('q') || '';
    collectFields();

    $('#discover-search-form').addEventListener('submit', event => { event.preventDefault(); collectFields(); render(); });
    $('#nx-discover-global-form')?.addEventListener('submit', event => {
      event.preventDefault(); $('#filter-keyword').value = globalQuery.value || ''; collectFields(); render();
      const y = $('.nx-discover-search-panel').getBoundingClientRect().top + window.scrollY - 95; window.scrollTo({ top: y, behavior: 'smooth' });
    });
    ['filter-keyword','filter-location','discover-filter-type','discover-filter-experience'].forEach(id => {
      const el = document.getElementById(id); el?.addEventListener('change', () => { collectFields(); render(); });
    });
    let typingTimer;
    ['filter-keyword','filter-location'].forEach(id => {
      document.getElementById(id)?.addEventListener('input', () => { window.clearTimeout(typingTimer); typingTimer = window.setTimeout(() => { collectFields(); render(); }, TYPING_PAUSE); });
    });
    $('#filter-keyword')?.addEventListener('keydown', e => { if (e.key === 'Escape') { e.target.value = ''; collectFields(); render(); } });
    globalQuery?.addEventListener('input', () => { window.clearTimeout(typingTimer); typingTimer = window.setTimeout(() => { $('#filter-keyword').value = globalQuery.value; collectFields(); render(); }, TYPING_PAUSE); });
    $('#discover-sort').addEventListener('change', () => { collectFields(); render(); });
    $$('[data-work-mode]').forEach(button => button.addEventListener('click', () => { const value = button.dataset.workMode; state.modes.has(value) ? state.modes.delete(value) : state.modes.add(value); render(); }));
    $$('[data-job-type]').forEach(button => button.addEventListener('click', () => { const value = button.dataset.jobType; state.types.has(value) ? state.types.delete(value) : state.types.add(value); render(); }));
    $$('[data-popular-query]').forEach(button => button.addEventListener('click', () => { $('#filter-keyword').value = button.dataset.popularQuery; collectFields(); render(); }));
    $$('[data-industry-filter]').forEach(input => input.addEventListener('change', () => { input.checked ? state.industries.add(input.value) : state.industries.delete(input.value); render(); }));
    $$('[data-category]').forEach(button => button.addEventListener('click', () => { const value = button.dataset.category; state.industries.has(value) ? state.industries.delete(value) : state.industries.add(value); $('#discover-more-panel').hidden = false; $('#discover-more-toggle').setAttribute('aria-expanded','true'); render(); $('.nx-discover-more-panel').scrollIntoView({ behavior:'smooth', block:'nearest' }); }));
    $('#discover-min-salary').addEventListener('input', event => { $('#discover-min-salary-label').textContent = `A$${fmt(event.target.value)}+`; });
    $('#discover-min-salary').addEventListener('change', event => { state.minSalary = Number(event.target.value); render(); });
    $('#discover-more-jobs').addEventListener('click', () => load(true));
    $('#discover-more-toggle').addEventListener('click', () => { const panel = $('#discover-more-panel'); panel.hidden = !panel.hidden; $('#discover-more-toggle').setAttribute('aria-expanded', String(!panel.hidden)); });
    $('#discover-clear-filters').addEventListener('click', clearFilters); $('#discover-empty-clear').addEventListener('click', clearFilters);
    $('#discover-create-alert')?.addEventListener('click', createAlert);
    $('#discover-view-categories').addEventListener('click', event => { event.preventDefault(); $('#discover-more-panel').hidden = false; $('#discover-more-toggle').setAttribute('aria-expanded','true'); $('#discover-more-panel').scrollIntoView({ behavior: 'smooth', block: 'center' }); });
    syncActiveChips(); renderActiveFilters();
    show(window.JOBFLEX_FIRST);
  });
})();

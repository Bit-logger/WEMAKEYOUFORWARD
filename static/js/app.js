// ---------------------------------------------------------------- Toasts
function showToast(message, opts = {}) {
  const container = document.getElementById('toast-container');
  if (!container) return;
  const icon = opts.icon || 'check-circle-2';
  const el = document.createElement('div');
  el.className = 'toast';
  const iconEl = document.createElement('i');
  iconEl.setAttribute('data-lucide', icon);
  iconEl.className = 'w-4 h-4 text-mint shrink-0';
  const text = document.createElement('span');
  text.textContent = message;          // textContent: messages are never parsed as HTML
  el.append(iconEl, text);
  container.appendChild(el);
  if (window.lucide) lucide.createIcons({ nodes: [el] });
  setTimeout(() => {
    el.classList.add('leaving');
    setTimeout(() => el.remove(), 250);
  }, 3200);
}

// ---------------------------------------------------------------- Demo role
async function setDemoRole(role) {
  try {
    const res = await fetch('/api/demo-role', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ role }),
    });
    const data = await res.json();
    if (data && data.redirect) {
      window.location.href = data.redirect;
      return;
    }
  } catch (e) { /* demo only */ }
  const destinations = {
    guest: '/',
    seeker: '/dashboard/seeker',
    employer: '/dashboard/employer',
  };
  window.location.href = destinations[role] || '/';
}

function toggleDemoMenu() {
  document.getElementById('demo-menu').classList.toggle('hidden');
}
document.addEventListener('click', (e) => {
  const menu = document.getElementById('demo-menu');
  const btn = document.getElementById('demo-switcher-btn');
  if (menu && !menu.classList.contains('hidden') && !menu.contains(e.target) && e.target !== btn && !btn.contains(e.target)) {
    menu.classList.add('hidden');
  }
});

// ---------------------------------------------------------------- Employer user menu
function toggleUserMenu(force) {
  const panel = document.getElementById('user-menu-panel');
  const btn = document.getElementById('user-menu-btn');
  if (!panel || !btn) return;
  const open = typeof force === 'boolean' ? force : panel.classList.contains('hidden');
  panel.classList.toggle('hidden', !open);
  btn.setAttribute('aria-expanded', String(open));
}
document.addEventListener('click', (e) => {
  const menu = document.getElementById('user-menu');
  if (menu && !menu.contains(e.target)) toggleUserMenu(false);
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    const modal = document.querySelector('.nx-modal.open');
    if (modal) { document.getElementById(modal.id + '-overlay')?.click(); return; }      // the same as a click beside it
    toggleUserMenu(false);
    document.getElementById('user-menu-btn')?.focus();
    if (document.getElementById('mobile-nav-drawer')?.classList.contains('open')) {
      closeMobileNav();
      document.getElementById('mobile-nav-btn')?.focus();
    }
  }
});

// Menu entries for pages that aren't built yet
// ---------------------------------------------------------------- Mobile nav
function openMobileNav() {
  document.getElementById('mobile-nav-overlay').classList.add('open');
  document.getElementById('mobile-nav-drawer').classList.add('open');
}
function closeMobileNav() {
  document.getElementById('mobile-nav-overlay').classList.remove('open');
  document.getElementById('mobile-nav-drawer').classList.remove('open');
}
document.getElementById('mobile-nav-btn')?.addEventListener('click', openMobileNav);

// ---------------------------------------------------------------- Shared layout actions
// No page has onclick attributes: the security policy blocks inline code (see security.py).
const UI_ACTIONS = {
  'close-nav': () => closeMobileNav(),
  'user-menu': () => toggleUserMenu(),
  'demo-menu': () => toggleDemoMenu(),
  'tour': () => window.startWebsiteTour(),
};
document.querySelectorAll('[data-ui-action]').forEach((el) => {
  el.addEventListener('click', () => UI_ACTIONS[el.dataset.uiAction]?.());
});
// Dates are stored in UTC and shown in the visitor's own time zone.
document.querySelectorAll('time[data-local]').forEach((el) => {
  const when = new Date(el.dateTime);
  if (!Number.isNaN(when.getTime())) el.textContent = when.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
});
document.querySelectorAll('[data-demo-role]').forEach((el) => {
  el.addEventListener('click', () => setDemoRole(el.dataset.demoRole));
});
document.querySelectorAll('[data-select-on-click]').forEach((el) => el.addEventListener('click', () => el.select()));
document.querySelectorAll('[data-submit-on-change]').forEach((el) => el.addEventListener('change', () => el.form.submit()));
document.addEventListener('click', (e) => {
  const el = e.target.closest('[data-open-modal], [data-close-modal], [data-page-action]');
  if (!el) return;
  if (el.dataset.openModal) openModal(el.dataset.openModal);
  if (el.dataset.closeModal) closeModal(el.dataset.closeModal);
  if (el.dataset.pageAction === 'print') window.print();
  if (el.dataset.pageAction === 'reload') window.location.reload();
});
// A picture that can't be loaded: show its replacement, or hide it (country flags) until another one loads.
document.querySelectorAll('img[data-fallback], img[data-flag-for]').forEach((img) => {
  const failed = () => {
    if (img.dataset.fallback) { img.src = img.dataset.fallback; delete img.dataset.fallback; }
    else img.style.display = 'none';
  };
  img.addEventListener('error', failed);
  img.addEventListener('load', () => { img.style.display = ''; });
  if (img.complete && !img.naturalWidth) failed();
});
document.querySelectorAll('form[data-no-submit]').forEach((el) => el.addEventListener('submit', (e) => e.preventDefault()));

// ---------------------------------------------------------------- Modal / Drawer helpers
let modalOpener = null;                 // where the keyboard was before
function openModal(id) {
  const modal = document.getElementById(id);
  if (!modal) return;
  modalOpener = document.activeElement;
  document.getElementById(id + '-overlay')?.classList.add('open');
  modal.classList.add('open');
  modal.tabIndex = -1;
  modal.focus({ preventScroll: true });
}
function closeModal(id) {
  document.getElementById(id + '-overlay')?.classList.remove('open');
  document.getElementById(id)?.classList.remove('open');
  modalOpener?.focus?.({ preventScroll: true });
  modalOpener = null;
}
// The Tab key stays inside an open pop-up.
document.addEventListener('keydown', (e) => {
  const modal = e.key === 'Tab' && document.querySelector('.nx-modal.open');
  if (!modal) return;
  const fields = [...modal.querySelectorAll('a[href], button, input, select, textarea')].filter((x) => !x.disabled && x.getClientRects().length);
  const edge = e.shiftKey ? fields[0] : fields[fields.length - 1];
  if (!edge || (document.activeElement !== edge && modal.contains(document.activeElement) && document.activeElement !== modal)) return;
  if (document.activeElement === modal && !e.shiftKey) return;
  e.preventDefault();
  (e.shiftKey ? fields[fields.length - 1] : fields[0]).focus();
});
function openDrawer(id) {
  document.getElementById(id + '-overlay')?.classList.add('open');
  document.getElementById(id)?.classList.add('open');
}
function closeDrawer(id) {
  document.getElementById(id + '-overlay')?.classList.remove('open');
  document.getElementById(id)?.classList.remove('open');
}

// ---------------------------------------------------------------- Save / Apply (job seekers)
// Visitors are sent to the job-seeker login and brought back here afterwards.
function goToSeekerLogin() {
  window.location.href = '/seeker/login?next=' + encodeURIComponent(window.location.pathname + window.location.search);
}
async function seekerPost(url, body) {
  const res = await fetch(url, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}),
  });
  if (res.status === 401) { goToSeekerLogin(); return null; }
  const data = await res.json().catch(() => ({}));
  if (res.status === 403) { showToast(data.error || 'Use a job seeker account for this.', { icon: 'alert-circle' }); return null; }
  if (!data.ok && data.next) { window.location.href = data.next; return null; }      // this job has questions: they are on its own page
  if (!res.ok) { showToast(data.error || 'Something went wrong. Please try again.', { icon: 'alert-circle' }); return null; }
  return data;
}

async function toggleSaveJob(jobId) {
  const data = await seekerPost(`/api/jobs/${jobId}/save`);
  if (!data) return;
  document.querySelectorAll(`[data-save-btn="${jobId}"]`).forEach((el) => {
    el.classList.toggle('is-saved', data.saved);
    const icon = el.querySelector('i, svg');
    if (icon) icon.setAttribute('fill', data.saved ? 'currentColor' : 'none');
    const label = el.querySelector('[data-save-label]');
    if (label) label.textContent = data.saved ? 'Saved' : 'Save';
  });
  document.querySelectorAll('[data-saved-count]').forEach((el) => { el.textContent = data.saved_count; });
  showToast(data.saved ? 'Job saved to your list.' : 'Removed from saved jobs.', { icon: data.saved ? 'bookmark-check' : 'bookmark-minus' });
  if (window.lucide) lucide.createIcons();
}

// One-click apply from lists (Find Jobs, Job Matches)
async function quickApply(jobId, btn) {
  const data = await seekerPost(`/api/jobs/${jobId}/apply`);
  if (!data) return;
  if (btn) { btn.disabled = true; btn.textContent = 'Applied'; }
  document.querySelectorAll(`[data-apply="${jobId}"]`).forEach((el) => { el.disabled = true; el.textContent = 'Applied'; });
  showToast(data.already_applied ? 'You already applied to this job.' : 'Application submitted. Track it in My Applications.', { icon: 'check-circle-2' });
}

// Animated counters for dashboard metrics
function animateCounter(el, target, opts = {}) {
  const duration = opts.duration || 900;
  const prefix = opts.prefix || '';
  const suffix = opts.suffix || '';
  const start = 0;
  const startTime = performance.now();
  function tick(now) {
    const progress = Math.min((now - startTime) / duration, 1);
    const eased = 1 - Math.pow(1 - progress, 3);
    const value = Math.round(start + (target - start) * eased);
    el.textContent = prefix + value.toLocaleString() + suffix;
    if (progress < 1) requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
}
// Letters on a company colour: dark ones on a light colour, so that everybody can read them.
function inkOn(hex) {
  const [r, g, b] = [1, 3, 5].map((i) => { const x = parseInt(hex.slice(i, i + 2), 16) / 255; return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4; });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.18 ? '#0B1230' : '#fff';
}
document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('[data-bg]').forEach((el) => {
    if (el.dataset.bg) { el.style.backgroundColor = el.dataset.bg; el.style.color = inkOn(el.dataset.bg); }
  });
  document.querySelectorAll('[data-color]').forEach((el) => {
    const c = el.dataset.color;
    if (c) { el.style.backgroundColor = c + '22'; el.style.color = c; }
  });
  document.querySelectorAll('[data-company-color]').forEach((el) => {
    if (el.dataset.companyColor) { el.style.setProperty('--company-color', el.dataset.companyColor); el.style.color = inkOn(el.dataset.companyColor); }
  });
  document.querySelectorAll('[data-counter]').forEach((el) => {
    const target = parseInt(el.dataset.counter, 10) || 0;
    animateCounter(el, target, { prefix: el.dataset.prefix || '', suffix: el.dataset.suffix || '' });
  });
});

// ---------------------------------------------------------------- Bell and message numbers, without a reload
(function () {
  const badges = document.querySelectorAll('[data-unread]');
  if (!badges.length) return;
  window.setInterval(async () => {
    if (document.hidden) return;
    try {
      const res = await fetch('/api/unread', { credentials: 'same-origin' });
      const data = await res.json();
      if (data.ok) badges.forEach((el) => {
        const n = data[el.dataset.unread] || 0;
        el.textContent = n < 100 ? n : '99+';
        el.hidden = !n;
      });
    } catch (e) { /* no connection: the next try may work */ }
  }, 60000);
})();

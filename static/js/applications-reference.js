(function () {
  function closeMenus(except) {
    document.querySelectorAll('[data-app-menu]').forEach((menu) => {
      if (menu === except) return;
      menu.classList.remove('is-open');
      menu.parentElement.querySelector('[data-menu-btn]').setAttribute('aria-expanded', 'false');
    });
  }
  document.querySelectorAll('[data-menu-btn]').forEach((button) => button.addEventListener('click', (event) => {
    event.stopPropagation();
    const menu = button.parentElement.querySelector('[data-app-menu]');
    closeMenus(menu);
    button.setAttribute('aria-expanded', String(menu.classList.toggle('is-open')));
  }));
  document.addEventListener('click', () => closeMenus());
  document.addEventListener('keydown', (event) => { if (event.key === 'Escape') closeMenus(); });

  document.querySelectorAll('[data-remove]').forEach((button) => button.addEventListener('click', async () => {
    if (!window.confirm('Withdraw this application? The employer will no longer see it, and your messages about it are deleted.')) return;
    if (await seekerPost(`/api/seeker/applications/${button.dataset.remove}/remove`)) window.location.reload();
  }));
})();

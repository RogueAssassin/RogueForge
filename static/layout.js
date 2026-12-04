// Small layout helpers for phones and tablets.
// - Tablet: the sidebar is an icon rail, so every item needs a tooltip.
// - Phone: the bottom bar's "More" opens the full menu; tapping outside closes it.
(() => {
  const sidebar = document.getElementById('sidebar');
  if (!sidebar) return;

  sidebar.querySelectorAll('.nav-item').forEach(item => {
    if (item.title) return;
    const label = item.querySelector('span:nth-child(2)');
    if (label) item.title = label.textContent.trim();
  });

  const more = document.getElementById('tabbarMore');
  const setOpen = open => {
    sidebar.classList.toggle('open', open);
    document.body.classList.toggle('menu-open', open);
    if (more) more.setAttribute('aria-expanded', String(open));
  };
  if (more) more.addEventListener('click', () => setOpen(!sidebar.classList.contains('open')));

  document.addEventListener('click', event => {
    if (!sidebar.classList.contains('open')) return;
    if (event.target.closest('#sidebar, #tabbarMore, #menuButton')) return;
    setOpen(false);
  });
  document.addEventListener('keydown', event => { if (event.key === 'Escape' && sidebar.classList.contains('open')) setOpen(false); });

  // The existing menu button and view changes toggle the class directly; keep body state in step.
  new MutationObserver(() => document.body.classList.toggle('menu-open', sidebar.classList.contains('open')))
    .observe(sidebar, { attributes: true, attributeFilter: ['class'] });
})();

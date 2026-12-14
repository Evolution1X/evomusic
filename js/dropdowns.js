'use strict';

(() => {
  const selector = '[data-dropdown]';
  const getTrigger = root => root?.querySelector('[data-dropdown-trigger]');
  const getMenu = root => root?.querySelector('[data-dropdown-menu]');
  const isOpen = root => root instanceof HTMLDetailsElement
    ? root.open
    : !!root?.classList.contains('open');

  function setOpen(root, open) {
    if (!root) return;
    if (root instanceof HTMLDetailsElement) root.open = open;
    else {
      root.classList.toggle('open', open);
      getMenu(root)?.classList.toggle('open', open);
    }
    root.closest('.track')?.classList.toggle('dropdown-open', open);
    getTrigger(root)?.setAttribute('aria-expanded', String(open));
  }

  function closeAll(except = null) {
    document.querySelectorAll(selector).forEach(root => {
      if (root !== except && isOpen(root)) setOpen(root, false);
    });
  }

  function focusItem(root, index = 0) {
    const items = [...(getMenu(root)?.querySelectorAll('[role="menuitem"]:not([aria-disabled="true"]):not(:disabled)') || [])];
    if (!items.length) return;
    items[(index + items.length) % items.length].focus();
  }

  document.addEventListener('click', event => {
    const trigger = event.target.closest('[data-dropdown-trigger]');
    if (trigger) {
      const root = trigger.closest(selector);
      if (!root) return;
      closeAll(root);
      setOpen(root, !isOpen(root));
      if (isOpen(root) && event.detail === 0) focusItem(root);
      event.preventDefault();
      return;
    }

    const menu = event.target.closest('[data-dropdown-menu]');
    if (menu) {
      const root = menu.closest(selector);
      if (event.target.closest('[role="menuitem"]')) setOpen(root, false);
      closeAll(root);
      return;
    }

    closeAll();
  });

  document.addEventListener('focusin', event => {
    const root = event.target.closest(selector);
    closeAll(root);
  });

  document.addEventListener('keydown', event => {
    const root = event.target.closest(selector);
    if (event.key === 'Escape') {
      const openRoot = root && isOpen(root)
        ? root
        : [...document.querySelectorAll(selector)].find(isOpen);
      if (!openRoot) return;
      event.preventDefault();
      setOpen(openRoot, false);
      getTrigger(openRoot)?.focus();
      return;
    }

    if (!root) return;
    const menu = getMenu(root);
    const trigger = getTrigger(root);
    const item = event.target.closest('[role="menuitem"]');
    const items = [...(menu?.querySelectorAll('[role="menuitem"]:not([aria-disabled="true"]):not(:disabled)') || [])];
    if (!items.length) return;

    if (event.target === trigger && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
      event.preventDefault();
      closeAll(root);
      setOpen(root, true);
      focusItem(root, event.key === 'ArrowUp' ? -1 : 0);
      return;
    }
    if (!item) return;
    const index = items.indexOf(item);
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp' || event.key === 'Home' || event.key === 'End') {
      event.preventDefault();
      const next = event.key === 'Home' ? 0
        : event.key === 'End' ? items.length - 1
          : index + (event.key === 'ArrowDown' ? 1 : -1);
      focusItem(root, next);
    }
  });

  window.MusifyDropdowns = { close: node => setOpen(node?.closest(selector), false), closeAll };
})();

/*
 * Musify UI Kit motion helper.
 * Adds a subtle pointer spotlight to cards and primary controls.
 * This is original CSS-variable motion, not a magnetic or outline effect.
 */

const SPOTLIGHT_SELECTOR = [
  '.btn-primary',
  '.sign-in',
  '.play-btn',
  '.res-play',
  '.card-art .card-play',
  '.empty-state-action',
  '.pl-empty-action',
  '.music-card',
  '.track',
  '.person-card',
  '.pl-card',
  '.metric',
  '.chart-card',
  '.modal',
  '.auth-card',
  '.shelf-panel'
].join(',');

function installUiKitMotion() {
  if (typeof window === 'undefined' || typeof document === 'undefined') return () => {};
  if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return () => {};
  if (window.matchMedia?.('(hover: none)').matches) return () => {};

  let frame = 0;
  let latest = null;

  const apply = event => {
    const target = event.target instanceof Element ? event.target.closest(SPOTLIGHT_SELECTOR) : null;
    if (!target) return;
    const rect = target.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const x = Math.max(0, Math.min(100, ((event.clientX - rect.left) / rect.width) * 100));
    const y = Math.max(0, Math.min(100, ((event.clientY - rect.top) / rect.height) * 100));
    target.style.setProperty('--ui-px', `${x.toFixed(2)}%`);
    target.style.setProperty('--ui-py', `${y.toFixed(2)}%`);
  };

  const onPointerMove = event => {
    if (event.pointerType === 'touch') return;
    latest = event;
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      if (latest) apply(latest);
    });
  };

  const clear = event => {
    const target = event.target instanceof Element ? event.target.closest(SPOTLIGHT_SELECTOR) : null;
    if (!target) return;
    target.style.removeProperty('--ui-px');
    target.style.removeProperty('--ui-py');
  };

  window.addEventListener('pointermove', onPointerMove, { passive: true });
  document.addEventListener('pointerout', clear, { passive: true });

  return () => {
    window.removeEventListener('pointermove', onPointerMove);
    document.removeEventListener('pointerout', clear);
    if (frame) cancelAnimationFrame(frame);
  };
}

installUiKitMotion();

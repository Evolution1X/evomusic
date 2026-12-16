import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { HugeiconsIcon } from '@hugeicons/react';
import { ArrowDown01Icon, Tick02Icon } from '@hugeicons/core-free-icons';
import './GlideSelect.css';

const SIZES = {
  sm: { chip: 32, row: 28, font: 12 },
  md: { chip: 38, row: 34, font: 13 },
  lg: { chip: 44, row: 40, font: 14 }
};
const GAP = 1;
const MENU_GAP = 6;
const DEFAULT_OPTIONS = ['One', 'Two', 'Three'];

const norm = option => (typeof option === 'string' ? { value: option, label: option } : option);
const textOf = item => (typeof item.label === 'string' ? item.label : item.value);
const typeaheadIndex = (items, from, character) => {
  const search = character.toLowerCase();
  for (let offset = 1; offset <= items.length; offset += 1) {
    const index = (from + offset) % items.length;
    if (textOf(items[index]).toLowerCase().startsWith(search)) return index;
  }
  return from;
};

export default function GlideSelect({
  options = DEFAULT_OPTIONS,
  value,
  defaultValue,
  onChange,
  placeholder = 'Select…',
  showTags = true,
  accentColor = '#f5f5f5',
  surfaceColor = '#1c1c1f',
  highlightColor = '#303033',
  textColor = '#f5f5f5',
  size = 'md',
  radius = 12,
  menuWidth = 176,
  placement = 'bottom',
  align = 'left',
  popDuration = 180,
  glideDuration = 220,
  rememberPosition = true,
  disabled = false,
  ariaLabel = 'Select',
  className = '',
  leadingIcon = '',
  iconOnly = false,
  portal = false
}) {
  const items = options.map(norm);
  const [inner, setInner] = useState(defaultValue ?? '');
  const current = value ?? inner;
  const selected = items.findIndex(item => item.value === current);
  const [phase, setPhase] = useState('closed');
  const [active, setActive] = useState(null);
  const [side, setSide] = useState(placement);
  const [portalStyle, setPortalStyle] = useState(null);
  const rootRef = useRef(null);
  const triggerRef = useRef(null);
  const menuRef = useRef(null);
  const pillRef = useRef(null);
  const instant = useRef(false);
  const closeTimer = useRef(undefined);
  const scrub = useRef(null);
  const id = useId();
  const dimensions = SIZES[size] || SIZES.md;
  const step = dimensions.row + GAP;
  const popOut = Math.round(popDuration * 2 / 3);

  useLayoutEffect(() => {
    if (phase !== 'open') return;
    const menu = menuRef.current;
    const root = rootRef.current;
    if (!menu || !root) return;
    const rect = root.getBoundingClientRect();
    const needed = menu.offsetHeight + MENU_GAP;
    setSide(
      placement === 'bottom' && rect.bottom + needed > window.innerHeight
        ? 'top'
        : placement === 'top' && rect.top - needed < 0
          ? 'bottom'
          : placement
    );
    menu.style.transitionDuration = instant.current ? '0ms' : '';
    menu.dataset.state = 'closed';
    void menu.offsetHeight;
    menu.dataset.state = 'open';
    const pill = pillRef.current;
    if (pill) {
      pill.style.transition = 'none';
      pill.style.transform = `translateY(${Math.max(0, selected) * step}px)`;
      pill.style.opacity = '0';
      void pill.offsetHeight;
      pill.style.transition = '';
    }
  }, [phase]);

  useLayoutEffect(() => {
    if (!portal || phase !== 'open') return undefined;
    const updatePosition = () => {
      const menu = menuRef.current;
      const root = rootRef.current;
      if (!menu || !root) return;
      const rect = root.getBoundingClientRect();
      const width = Math.min(menu.offsetWidth || menuWidth, window.innerWidth - 24);
      const height = menu.offsetHeight;
      const nextSide = placement === 'bottom' && rect.bottom + height + MENU_GAP > window.innerHeight
        ? 'top'
        : placement === 'top' && rect.top - height - MENU_GAP < 0
          ? 'bottom'
          : placement;
      const left = align === 'right' ? rect.right - width : rect.left;
      const top = nextSide === 'bottom' ? rect.bottom + MENU_GAP : rect.top - height - MENU_GAP;
      setSide(currentSide => currentSide === nextSide ? currentSide : nextSide);
      setPortalStyle({
        position: 'fixed',
        top: Math.max(12, Math.min(top, window.innerHeight - height - 12)),
        left: Math.max(12, Math.min(left, window.innerWidth - width - 12)),
        right: 'auto',
        bottom: 'auto',
        width
      });
    };
    updatePosition();
    window.addEventListener('resize', updatePosition);
    document.addEventListener('scroll', updatePosition, true);
    return () => {
      window.removeEventListener('resize', updatePosition);
      document.removeEventListener('scroll', updatePosition, true);
    };
  }, [align, menuWidth, phase, placement, portal, side]);

  useLayoutEffect(() => {
    const pill = pillRef.current;
    if (!pill || phase !== 'open') return;
    if (active === null) {
      pill.style.opacity = '0';
      return;
    }
    const jump = instant.current || pill.style.opacity !== '1';
    pill.style.transitionDuration = jump ? '0ms, 150ms' : '';
    pill.style.transform = `translateY(${active * step}px)`;
    pill.style.opacity = '1';
    instant.current = false;
  }, [active, phase, step]);

  const open = viaKey => {
    if (disabled || !items.length) return;
    clearTimeout(closeTimer.current);
    instant.current = viaKey;
    setActive(selected >= 0 ? selected : viaKey ? 0 : null);
    setPhase('open');
  };
  const close = mode => {
    setActive(null);
    clearTimeout(closeTimer.current);
    const menu = menuRef.current;
    if (mode === 'instant' || !menu) {
      setPhase('closed');
      return;
    }
    menu.style.transitionDuration = '';
    menu.dataset.state = 'closed';
    setPhase('closing');
    closeTimer.current = setTimeout(() => setPhase('closed'), popOut + 20);
  };
  const pick = (index, viaKey) => {
    const item = items[index];
    if (!item) {
      close('instant');
      return;
    }
    if (item.value !== current) {
      if (value === undefined) setInner(item.value);
      onChange?.(item.value, item);
      if (!viaKey && rootRef.current) rootRef.current.dataset.swap = '';
    }
    close(viaKey ? 'instant' : 'pop');
    triggerRef.current?.focus({ preventScroll: true });
  };

  const onTriggerKey = event => {
    const { key } = event;
    const currentIndex = active ?? Math.max(0, selected);
    if (phase !== 'open') {
      if (['Enter', ' ', 'ArrowDown', 'ArrowUp'].includes(key)) {
        event.preventDefault();
        open(true);
      }
      return;
    }
    const go = index => {
      event.preventDefault();
      instant.current = true;
      setActive(Math.min(items.length - 1, Math.max(0, index)));
    };
    if (key === 'ArrowDown' || key === 'ArrowUp') {
      go(active === null ? currentIndex : currentIndex + (key === 'ArrowDown' ? 1 : -1));
    } else if (key === 'Home' || key === 'End') {
      go(key === 'Home' ? 0 : items.length - 1);
    } else if (key === 'Enter' || key === ' ') {
      event.preventDefault();
      pick(currentIndex, true);
    } else if (key === 'Escape' || key === 'Tab') {
      if (key === 'Escape') event.preventDefault();
      close('instant');
    } else if (key.length === 1 && !event.metaKey && !event.ctrlKey && !event.altKey) {
      go(typeaheadIndex(items, currentIndex, key));
    }
  };

  useEffect(() => {
    if (phase === 'closed') return undefined;
    const onDown = event => {
      if (rootRef.current && !rootRef.current.contains(event.target) && !menuRef.current?.contains(event.target)) close('pop');
    };
    document.addEventListener('pointerdown', onDown, true);
    return () => document.removeEventListener('pointerdown', onDown, true);
  }, [phase]);

  useEffect(() => {
    if (disabled && phase !== 'closed') close('instant');
  }, [disabled]);

  useEffect(() => {
    const root = rootRef.current;
    if (!root) return undefined;
    const forceClose = () => close('instant');
    root.addEventListener('glide-select:close', forceClose);
    return () => root.removeEventListener('glide-select:close', forceClose);
  }, [phase]);

  useEffect(() => () => clearTimeout(closeTimer.current), []);

  const rowAt = y => {
    const pointer = scrub.current;
    if (!pointer) return null;
    const index = Math.floor((y - pointer.top) / step);
    return index >= 0 && index < items.length ? index : null;
  };
  const onListDown = event => {
    if (scrub.current || event.button !== 0 || !event.isPrimary) return;
    event.preventDefault();
    if (event.currentTarget.setPointerCapture) {
      event.currentTarget.setPointerCapture(event.pointerId);
    }
    scrub.current = { id: event.pointerId, top: event.currentTarget.getBoundingClientRect().top };
    instant.current = true;
    setActive(rowAt(event.clientY));
  };
  const onListMove = event => {
    if (!scrub.current || scrub.current.id !== event.pointerId) return;
    const index = rowAt(event.clientY);
    if (index !== active) setActive(index);
  };
  const onListUp = event => {
    if (!scrub.current || scrub.current.id !== event.pointerId) return;
    const index = event.type === 'pointerup' ? rowAt(event.clientY) : null;
    scrub.current = null;
    if (index !== null) pick(index, false);
    else if (!rememberPosition) setActive(null);
  };
  const onListOver = event => {
    if (event.pointerType === 'touch' || scrub.current) return;
    const row = event.target.closest('[data-index]');
    if (!row) return;
    const index = Number(row.dataset.index);
    if (index !== active) setActive(index);
  };

  const origin = `${side === 'bottom' ? 'top' : 'bottom'} ${align}`;
  const selectedLabel = selected >= 0 ? items[selected].label : placeholder;
  const menuContent = phase !== 'closed' ? (
    <div
      ref={menuRef}
      className="glide-select__menu"
      data-state={phase === 'open' ? 'open' : 'closed'}
      data-side={side}
      data-align={align}
      data-portal={portal ? '' : undefined}
      style={portal ? portalStyle || { position: 'fixed', visibility: 'hidden' } : undefined}
    >
      <div
        id={`${id}-list`}
        role="listbox"
        aria-label={ariaLabel}
        className="glide-select__list"
        data-live={active !== null ? '' : undefined}
        onPointerOver={onListOver}
        onPointerLeave={() => {
          if (!scrub.current && !rememberPosition) setActive(null);
        }}
        onPointerDown={onListDown}
        onPointerMove={onListMove}
        onPointerUp={onListUp}
        onPointerCancel={onListUp}
        onLostPointerCapture={onListUp}
      >
        <span ref={pillRef} className="glide-select__pill" aria-hidden="true" />
        {items.map((item, index) => (
          <div
            key={item.value}
            id={`${id}-${index}`}
            role="option"
            aria-selected={index === selected}
            onClick={event => {
              if (event.detail === 0) pick(index, true);
            }}
            data-index={index}
            className="glide-select__option"
          >
            {item.icon ? <span className="side-ico glide-select__option-icon" aria-hidden="true">{item.icon}</span> : null}
            <span className="glide-select__name">{item.label}</span>
            {showTags && item.tag ? <span className="glide-select__tag">{item.tag}</span> : null}
            <span className="glide-select__check" data-on={index === selected ? '' : undefined} aria-hidden="true">
              <HugeiconsIcon icon={Tick02Icon} size={15} strokeWidth={2.4} />
            </span>
          </div>
        ))}
      </div>
    </div>
  ) : null;
  return (
    <div
      ref={rootRef}
      className={`glide-select${className ? ` ${className}` : ''}`}
      data-size={size}
      data-disabled={disabled ? '' : undefined}
      data-icon-only={iconOnly ? '' : undefined}
      style={{
        '--gs-accent': accentColor,
        '--gs-surface': surfaceColor,
        '--gs-highlight': highlightColor,
        '--gs-text': textColor,
        '--gs-radius': `${radius}px`,
        '--gs-inner-radius': `${Math.max(3, radius - 4)}px`,
        '--gs-chip': `${dimensions.chip}px`,
        '--gs-row': `${dimensions.row}px`,
        '--gs-font': `${dimensions.font}px`,
        '--gs-menu-w': `${menuWidth}px`,
        '--gs-pop': `${popDuration}ms`,
        '--gs-pop-out': `${popOut}ms`,
        '--gs-glide': `${glideDuration}ms`,
        '--gs-origin': origin
      }}
      onAnimationEnd={event => {
        if (event.animationName === 'gs-swap' && rootRef.current) delete rootRef.current.dataset.swap;
      }}
    >
      <button
        ref={triggerRef}
        type="button"
        role="combobox"
        aria-haspopup="listbox"
        aria-expanded={phase === 'open'}
        aria-controls={`${id}-list`}
        aria-activedescendant={active !== null ? `${id}-${active}` : undefined}
        aria-label={ariaLabel}
        disabled={disabled}
        className="glide-select__trigger"
        onPointerDown={event => {
          if (event.button !== 0 || disabled) return;
          event.currentTarget.focus({ preventScroll: true });
          if (phase === 'open') close('pop');
          else open(false);
        }}
        onClick={event => {
          if (event.detail !== 0) return;
          if (phase === 'open') close('instant');
          else open(true);
        }}
        onKeyDown={onTriggerKey}
      >
        {leadingIcon ? <span className="glide-select__leading side-ico" aria-hidden="true">{leadingIcon}</span> : null}
        {!iconOnly ? (
          <span className="glide-select__label" key={current} data-empty={selected < 0 ? '' : undefined}>
            {selectedLabel}
          </span>
        ) : null}
        <span className="glide-select__chevron" aria-hidden="true">
          <HugeiconsIcon icon={ArrowDown01Icon} size={15} strokeWidth={2} />
        </span>
      </button>
      {portal ? (menuContent ? createPortal(menuContent, document.body) : null) : menuContent}
    </div>
  );
}

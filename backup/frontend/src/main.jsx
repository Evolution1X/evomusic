import { createRoot } from 'react-dom/client';
import { useLayoutEffect, useState } from 'react';
import LegacyPage from './LegacyPage.jsx';
import GlideSelect from './GlideSelect.jsx';
import markup from '../../html/index.html?raw';
import '../../css/app.css';
import '../../css/ui-kit.css';
import './uiKit.js';
import SiteBackground from './SiteBackground.jsx';
import { mountPlayerSliders } from './playerSliders.jsx';

const dropdownRoots = new Map();
const sliderRoots = new Map();
function mountSlider(host, element) {
  if (!host) return null;
  const previous = sliderRoots.get(host);
  if (previous) previous.unmount();
  const root = createRoot(host);
  sliderRoots.set(host, root);
  root.render(element);
  return root;
}
const themeProps = {
  accentColor: 'var(--ui-primary)',
  surfaceColor: 'rgba(24, 27, 34, 0.96)',
  highlightColor: 'rgba(105, 159, 255, 0.16)',
  textColor: '#ffffff'
};

function NativeSelectBridge({ select, label }) {
  const [value, setValue] = useState(select.value);
  useLayoutEffect(() => {
    const sync = () => setValue(select.value);
    select.addEventListener('musify:sync-value', sync);
    return () => select.removeEventListener('musify:sync-value', sync);
  }, [select]);

  const options = Array.from(select.options, option => ({
    value: option.value,
    label: option.textContent
  }));
  return (
    <GlideSelect
      {...themeProps}
      options={options}
      value={value}
      onChange={next => {
        setValue(next);
        select.value = next;
        select.dispatchEvent(new Event('change', { bubbles: true }));
      }}
      ariaLabel={label}
      className="glide-select--settings"
      menuWidth={190}
      size="md"
      portal
    />
  );
}

function mount(host, element) {
  if (!host) return null;
  const previous = dropdownRoots.get(host);
  if (previous) previous.unmount();
  host.dataset.glideHost = '';
  const root = createRoot(host);
  dropdownRoots.set(host, root);
  root.render(element);
  return root;
}

function mountAction(host, options, onChange, props = {}) {
  return mount(host, (
    <GlideSelect
      {...themeProps}
      value=""
      options={options}
      onChange={(value, option) => queueMicrotask(() => onChange?.(value, option))}
      placeholder={props.placeholder || 'More'}
      ariaLabel={props.ariaLabel || 'More options'}
      size={props.size || 'md'}
      menuWidth={props.menuWidth || 208}
      align={props.align || 'left'}
      showTags={false}
      leadingIcon={props.leadingIcon || 'more_horiz'}
      iconOnly={!!props.iconOnly}
      className={props.className || 'glide-select--compact'}
      portal
    />
  ));
}

function mountNativeSelect(id, label) {
  const select = document.getElementById(id);
  const host = document.querySelector(`[data-glide-control="${id}"]`);
  if (!select || !host) return;
  mount(host, <NativeSelectBridge select={select} label={label} />);
}

function setupMainPage() {
  const accountActions = [
    { value: 'mobile', label: 'Download mobile app', icon: 'smartphone' },
    { value: 'settings', label: 'Settings', icon: 'settings' },
    { value: 'help', label: 'Help & Feedback', icon: 'help' },
    { value: 'logout', label: 'Log out', icon: 'logout' }
  ];
  mountAction(document.getElementById('userMenu'), accountActions, value => {
    const ids = { mobile: 'menuMobile', settings: 'menuSettings', help: 'menuHelp', logout: 'menuLogout' };
    document.getElementById(ids[value])?.click();
  }, { ariaLabel: 'Account options', iconOnly: true, size: 'sm', menuWidth: 216, className: 'glide-select--compact' });

  const playlistActions = [
    { value: 'cover', label: 'Change cover', icon: 'add_photo_alternate' },
    { value: 'share', label: 'Share playlist', icon: 'share' },
    { value: 'privacy', label: 'Change visibility', icon: 'public' },
    { value: 'rename', label: 'Rename playlist', icon: 'edit' },
    { value: 'delete', label: 'Delete playlist', icon: 'delete_forever', tag: 'Delete' }
  ];
  mountAction(document.getElementById('playlistActions'), playlistActions, value => {
    const ids = { cover: 'plCoverBtn', share: 'plShareBtn', privacy: 'plPrivacyBtn', rename: 'plRename', delete: 'plDelete' };
    document.getElementById(ids[value])?.click();
  }, { placeholder: 'Options', ariaLabel: 'Playlist options', size: 'md', menuWidth: 220 });

  mountNativeSelect('langSel', 'Language');
  mountNativeSelect('voiceSel', 'Voice');
  mountNativeSelect('sleepSel', 'Sleep timer');
  mountPlayerSliders(mountSlider);
}

window.MusifyGlideSelect = {
  mountAction,
  unmountWithin(container) {
    for (const [host, root] of dropdownRoots) {
      if (container === host || container.contains(host)) {
        root.unmount();
        dropdownRoots.delete(host);
      }
    }
  },
  syncNativeSelect(select) {
    select?.dispatchEvent(new Event('musify:sync-value'));
  }
};
window.MusifyDropdowns = {
  close(node) {
    node?.dispatchEvent?.(new Event('glide-select:close', { bubbles: true }));
  },
  closeAll() {
    document.querySelectorAll('[data-glide-host]').forEach(host => {
      host.dispatchEvent(new Event('glide-select:close', { bubbles: true }));
    });
  }
};

createRoot(document.getElementById('root')).render(
  <>
    <SiteBackground />
    <LegacyPage markup={markup} setup={setupMainPage} scripts={['/js/app.js?v=6']} />
  </>
);

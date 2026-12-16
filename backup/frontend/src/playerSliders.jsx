import { useEffect, useState } from 'react';
import ElasticSlider from './ElasticSlider.jsx';
import './playerSliders.css';

const sliderState = { seek: 0, duration: 0, volume: 100 };
const listeners = new Set();
const clamp = (value, min, max) => Math.min(max, Math.max(min, value));

function emit() {
  listeners.forEach(listener => listener());
}

function updateSlider(name, value) {
  const next = name === 'duration'
    ? Math.max(0, Number.isFinite(value) ? value : 0)
    : name === 'seek'
      ? clamp(Number(value) || 0, 0, 100)
      : clamp(Number(value) || 0, 0, 100);
  if (sliderState[name] === next) return;
  sliderState[name] = next;
  emit();
}

function useSliderValue(name) {
  const [, setTick] = useState(0);
  useEffect(() => {
    const listener = () => setTick(tick => tick + 1);
    listeners.add(listener);
    return () => listeners.delete(listener);
  }, []);
  return sliderState[name];
}

export function formatClock(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return '0:00';
  const total = Math.floor(seconds);
  const minutes = Math.floor(total / 60);
  const secs = total % 60;
  return `${minutes}:${String(secs).padStart(2, '0')}`;
}

if (typeof window !== 'undefined') {
  window.MusifySliders = {
    setSeek(value) { updateSlider('seek', value); },
    setDuration(value) { updateSlider('duration', value); },
    setVolume(value) { updateSlider('volume', value); },
    getState() { return { ...sliderState }; }
  };
}

function dispatchSlider(name, value) {
  window.dispatchEvent(new CustomEvent(name, { detail: { value } }));
}

function SeekSlider({ mini = false }) {
  const seek = useSliderValue('seek');
  const duration = useSliderValue('duration');
  const value = clamp(seek, 0, 100);
  return (
    <ElasticSlider
      value={value}
      startingValue={0}
      maxValue={100}
      leftIcon={null}
      rightIcon={null}
      valuePosition={mini ? 'none' : 'bubble'}
      formatValue={v => formatClock((v / 100) * duration)}
      ariaLabel="Seek through track"
      className={mini ? 'player-elastic player-elastic--mini' : 'player-elastic player-elastic--seek'}
      thickness={mini ? 4 : 5}
      activeThickness={mini ? 9 : 10}
      thumb
      thumbColor="#ffffff"
      rangeColor="var(--ui-primary, #699fff)"
      trackColor="rgba(255,255,255,.18)"
      fillContentColor="#0b1020"
      maxStretch={mini ? 24 : 50}
      restOpacity={0.82}
      onChange={v => dispatchSlider('musify:seek-input', v)}
      onChangeEnd={v => dispatchSlider('musify:seek-commit', v)}
    />
  );
}

function VolumeSlider() {
  const volume = useSliderValue('volume');
  return (
    <ElasticSlider
      value={clamp(volume, 0, 100)}
      startingValue={0}
      maxValue={100}
      leftIcon={null}
      rightIcon={null}
      valuePosition="none"
      formatValue={v => `${Math.round(v)}%`}
      ariaLabel="Volume"
      className="player-elastic player-elastic--vol"
      thickness={5}
      activeThickness={10}
      thumb
      thumbColor="#ffffff"
      rangeColor="var(--ui-primary, #699fff)"
      trackColor="rgba(255,255,255,.18)"
      fillContentColor="#0b1020"
      maxStretch={24}
      restOpacity={0.82}
      onChange={v => dispatchSlider('musify:volume-input', v)}
    />
  );
}

export function mountPlayerSliders(mount) {
  mount(document.getElementById('seekHost'), <SeekSlider />);
  mount(document.getElementById('volHost'), <VolumeSlider />);
  mount(document.getElementById('pcBarHost'), <SeekSlider mini />);
}

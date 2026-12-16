import { createRoot } from 'react-dom/client';
import { useEffect, useRef, useState } from 'react';
import '../../css/status.css';
import '../../css/ui-kit.css';
import './uiKit.js';
import SiteBackground from './SiteBackground.jsx';

const number = value => new Intl.NumberFormat().format(value);
const EMPTY_HISTORY = [];

function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '—';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(unit ? 1 : 0)} ${units[unit]}`;
}

function formatUptime(seconds) {
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return days ? `${days}d ${hours}h` : hours ? `${hours}h ${minutes}m` : `${minutes}m`;
}

const chartSpecs = [
  { key: 'requests', title: 'HTTP requests', color: '#699fff', label: 'Hourly HTTP requests' },
  { key: 'plays', title: 'Song plays', color: '#ff5500', label: 'Hourly song plays' },
  { key: 'active_users', title: 'Active users', color: '#ffd166', label: 'Hourly active users' },
  { key: 'uptime_seconds', title: 'Process uptime', color: '#999999', label: 'Hourly process uptime', uptime: true }
];

function drawChart(canvas, history, spec, setSummary) {
  const context = canvas?.getContext('2d');
  if (!context) return;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  context.scale(ratio, ratio);
  context.clearRect(0, 0, width, height);

  const present = history.map(point => Number.isFinite(point[spec.key]) ? point[spec.key] : null);
  const max = Math.max(1, ...present.filter(value => value !== null));
  const left = 42;
  const right = 8;
  const top = 8;
  const bottom = 25;
  const chartWidth = Math.max(1, width - left - right);
  const chartHeight = Math.max(1, height - top - bottom);
  const format = spec.uptime ? formatUptime : number;

  context.font = '10px system-ui, sans-serif';
  context.textAlign = 'right';
  context.textBaseline = 'middle';
  context.strokeStyle = '#303030';
  context.fillStyle = '#858585';
  for (let tick = 0; tick <= 4; tick += 1) {
    const y = top + chartHeight * tick / 4;
    context.beginPath();
    context.moveTo(left, y);
    context.lineTo(width - right, y);
    context.stroke();
    context.fillText(format(max * (4 - tick) / 4), left - 6, y);
  }

  const step = chartWidth / Math.max(1, present.length);
  if (spec.uptime) {
    context.beginPath();
    context.strokeStyle = spec.color;
    context.lineWidth = 2;
    let drawing = false;
    present.forEach((value, index) => {
      if (value === null) {
        drawing = false;
        return;
      }
      const x = left + index * step + step / 2;
      const y = top + chartHeight * (1 - value / max);
      if (drawing) context.lineTo(x, y);
      else context.moveTo(x, y);
      drawing = true;
    });
    context.stroke();
  } else {
    context.fillStyle = spec.color;
    present.forEach((value, index) => {
      const x = left + index * step;
      const barHeight = value === null ? 0 : chartHeight * value / max;
      context.fillRect(x, top + chartHeight - barHeight, Math.max(1, step - 1), barHeight);
    });
  }

  context.textAlign = 'center';
  context.textBaseline = 'top';
  for (let day = 0; day < 7; day += 1) {
    const index = Math.min(present.length - 1, day * 24);
    const date = new Date(history[index]?.hour * 1000);
    if (!Number.isNaN(date.getTime())) {
      context.fillText(date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }), left + index * step, top + chartHeight + 7);
    }
  }

  const recorded = present.filter(value => value !== null);
  const total = recorded.reduce((sum, value) => sum + value, 0);
  const formatter = spec.uptime ? formatUptime : number;
  const summary = !recorded.length
    ? 'No history recorded yet.'
    : spec.uptime
      ? `Latest sample: ${formatter(recorded.at(-1))} · ${number(recorded.length)} hourly records`
      : `${formatter(total)} total · ${number(recorded.length)} hourly records`;
  setSummary(summary);
  canvas.setAttribute('aria-label', `${spec.label}: ${formatter(total)} total over the last seven days.`);
}

function StatusPage() {
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  const [updatedAt, setUpdatedAt] = useState('');
  const [summaries, setSummaries] = useState({});
  const chartRefs = useRef({});
  const history = Array.isArray(data?.history) ? data.history : EMPTY_HISTORY;

  useEffect(() => {
    let active = true;
    const refresh = async () => {
      try {
        const response = await fetch('/api/status', { cache: 'no-store' });
        if (!response.ok) throw new Error(`Status request failed (${response.status})`);
        const result = await response.json();
        if (!active) return;
        setData(result);
        setFailed(false);
        setUpdatedAt(new Date(result.updated_at * 1000).toLocaleTimeString());
      } catch (error) {
        console.error('Unable to load public status metrics:', error);
        if (active) setFailed(true);
      }
    };
    refresh();
    const timer = window.setInterval(refresh, 30_000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    const render = () => {
      chartSpecs.forEach(spec => {
        drawChart(chartRefs.current[spec.key], history, spec,
          summary => setSummaries(current => current[spec.key] === summary ? current : { ...current, [spec.key]: summary }));
      });
    };
    render();
    window.addEventListener('resize', render);
    return () => window.removeEventListener('resize', render);
  }, [history]);

  const metrics = data ? [
    ['Active accounts', number(data.active_accounts), 'Registered accounts in active status'],
    ['Recent listeners', number(data.listeners_last_5m), 'Listeners who played music in the last 5 minutes'],
    ['Library tracks', number(data.library_tracks), 'Tracks currently available'],
    ['Process memory', `${number(data.process_memory_mb)} MB`, 'RAM used by the music service process'],
    ['System RAM', `${formatBytes(data.ram_used_bytes)} / ${formatBytes(data.ram_total_bytes)}`, 'Used / total system memory'],
    ['Music storage', `${formatBytes(data.music_storage_used_bytes)} / ${formatBytes(data.music_storage_total_bytes)}`, 'Filesystem used / total capacity'],
    ['Database storage', `${formatBytes(data.database_storage_used_bytes)} / ${formatBytes(data.database_storage_total_bytes)}`, 'Filesystem used / total capacity'],
    ['Process uptime', formatUptime(data.uptime_seconds), 'Time since the service process started']
  ] : [
    ['Active accounts', '—', 'Registered accounts in active status'],
    ['Recent listeners', '—', 'Listeners who played music in the last 5 minutes'],
    ['Library tracks', '—', 'Tracks currently available'],
    ['Process memory', '—', 'RAM used by the music service process'],
    ['System RAM', '—', 'Used / total system memory'],
    ['Music storage', '—', 'Filesystem used / total capacity'],
    ['Database storage', '—', 'Filesystem used / total capacity'],
    ['Process uptime', '—', 'Time since the service process started']
  ];

  return (
    <>
      <SiteBackground />
      <main className="status-page">
      <header className="top">
        <a className="brand" href="/"><img src="/appimages/icon.png?v=11" alt="" /><span>Musify</span></a>
        <a className="back" href="/">Back to music</a>
      </header>
      <section className="intro">
        <p className="eyebrow">PUBLIC SERVICE STATUS</p>
        <div className={`state${failed ? ' error' : ''}`}>
          <span className="state-dot" />
          <h1>{failed ? 'Status unavailable' : data?.status === 'operational' ? 'All systems operational' : data ? 'Service issue' : 'Loading status…'}</h1>
        </div>
        <p className="message" aria-live="polite">
          {failed ? 'Could not load service metrics. Retrying shortly.' : 'Service metrics refresh automatically.'}
        </p>
      </section>
      <section className="metrics" aria-label="Public service metrics">
        {metrics.map(([label, value, note]) => (
          <article className="metric" key={label}><span>{label}</span><strong>{value}</strong><small>{note}</small></article>
        ))}
      </section>
      <section className="history" aria-label="Seven-day service history">
        <h2>History · last 7 days</h2>
        <div className="charts">
          {chartSpecs.map(spec => (
            <article className="chart-card" key={spec.key}>
              <h3>{spec.title}</h3>
              <canvas ref={node => { chartRefs.current[spec.key] = node; }} role="img" aria-label={`${spec.label} over the last seven days`}>
                {spec.label}
              </canvas>
              <p className="chart-summary">{summaries[spec.key] || ''}</p>
            </article>
          ))}
        </div>
      </section>
      <footer>
        Metrics are aggregate only. No account names or personal listening details are shown.
        <span>{updatedAt ? `Last updated ${updatedAt}` : ''}</span>
      </footer>
      </main>
    </>
  );
}

createRoot(document.getElementById('root')).render(<StatusPage />);

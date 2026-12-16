'use strict';

const byId = id => document.getElementById(id);
const number = value => new Intl.NumberFormat().format(value);
let statusHistory = [];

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

function drawChart(canvasId, summaryId, key, color, label, formatter = number) {
  const canvas = byId(canvasId);
  const context = canvas.getContext('2d');
  if (!context) return;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  context.scale(ratio, ratio);
  context.clearRect(0, 0, width, height);

  const values = statusHistory.map(point => point[key]);
  const present = values.map(value => Number.isFinite(value) ? value : null);
  const max = Math.max(1, ...present.filter(value => value !== null));
  const left = 42;
  const right = 8;
  const top = 8;
  const bottom = 25;
  const chartWidth = Math.max(1, width - left - right);
  const chartHeight = Math.max(1, height - top - bottom);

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
    context.fillText(formatter(max * (4 - tick) / 4), left - 6, y);
  }

  const step = chartWidth / Math.max(1, present.length);
  if (key === 'uptime_seconds') {
    context.beginPath();
    context.strokeStyle = color;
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
    context.fillStyle = color;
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
    const date = new Date(statusHistory[index]?.hour * 1000);
    if (!Number.isNaN(date.getTime())) {
      context.fillText(date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }),
        left + index * step, top + chartHeight + 7);
    }
  }

  const total = present.reduce((sum, value) => sum + (value ?? 0), 0);
  const recorded = present.filter(value => value !== null);
  const samples = recorded.length;
  if (!samples) {
    byId(summaryId).textContent = 'No history recorded yet.';
  } else if (key === 'uptime_seconds') {
    byId(summaryId).textContent = `Latest sample: ${formatter(recorded[samples - 1])} · ${number(samples)} hourly records`;
  } else {
    byId(summaryId).textContent = `${formatter(total)} total · ${number(samples)} hourly records`;
  }
  canvas.setAttribute('aria-label', `${label}: ${formatter(total)} total over the last seven days.`);
}

function renderHistory(history) {
  statusHistory = history;
  drawChart('requestsChart', 'requestsSummary', 'requests', '#1ed760', 'HTTP requests');
  drawChart('playsChart', 'playsSummary', 'plays', '#55a9ff', 'Song plays');
  drawChart('usersChart', 'usersSummary', 'active_users', '#ffb84d', 'Active users');
  drawChart('uptimeChart', 'uptimeSummary', 'uptime_seconds', '#bc8cff', 'Process uptime', formatUptime);
}

async function refreshStatus() {
  try {
    const response = await fetch('/api/status', { cache: 'no-store' });
    if (!response.ok) throw new Error(`Status request failed (${response.status})`);
    const data = await response.json();
    byId('stateLabel').textContent = data.status === 'operational' ? 'All systems operational' : 'Service issue';
    byId('statusMessage').textContent = 'Service metrics refresh automatically.';
    byId('activeAccounts').textContent = number(data.active_accounts);
    byId('listeners').textContent = number(data.listeners_last_5m);
    byId('tracks').textContent = number(data.library_tracks);
    byId('memory').textContent = `${number(data.process_memory_mb)} MB`;
    byId('ram').textContent = `${formatBytes(data.ram_used_bytes)} / ${formatBytes(data.ram_total_bytes)}`;
    byId('musicStorage').textContent = `${formatBytes(data.music_storage_used_bytes)} / ${formatBytes(data.music_storage_total_bytes)}`;
    byId('databaseStorage').textContent = `${formatBytes(data.database_storage_used_bytes)} / ${formatBytes(data.database_storage_total_bytes)}`;
    byId('uptime').textContent = formatUptime(data.uptime_seconds);
    byId('updatedAt').textContent = `Last updated ${new Date(data.updated_at * 1000).toLocaleTimeString()}`;
    renderHistory(data.history);
    document.querySelector('.state').classList.remove('error');
  } catch (error) {
    console.error('Unable to load public status metrics:', error);
    byId('stateLabel').textContent = 'Status unavailable';
    byId('statusMessage').textContent = 'Could not load service metrics. Retrying shortly.';
    document.querySelector('.state').classList.add('error');
  }
}

refreshStatus();
window.setInterval(refreshStatus, 30_000);
window.addEventListener('resize', () => renderHistory(statusHistory));

import { createRoot } from 'react-dom/client';
import { useEffect, useRef, useState } from 'react';
import '../../css/popout.css';
import '../../css/ui-kit.css';
import './uiKit.js';
import SiteBackground from './SiteBackground.jsx';
import ElasticSlider from './ElasticSlider.jsx';

const EMPTY_TRACK = {
  title: 'Waiting for Musify…',
  artist: 'Press play in the app',
  time: '0:00 / 0:00',
  progress: 0,
  playing: false,
  cover: '',
  disc: ''
};

function Popout() {
  const [track, setTrack] = useState(EMPTY_TRACK);
  const canvasRef = useRef(null);

  useEffect(() => {
    let receivedState = false;
    let accent = '#0000ee';
    let levels = new Array(48).fill(0);
    const canvas = canvasRef.current;
    const context = canvas?.getContext('2d');

    const draw = () => {
      if (!canvas || !context) return;
      context.clearRect(0, 0, window.innerWidth, 70);
      const barWidth = window.innerWidth / levels.length;
      const gradient = context.createLinearGradient(0, 70, 0, 0);
      gradient.addColorStop(0, accent);
      gradient.addColorStop(1, `${accent}00`);
      context.fillStyle = gradient;
      levels.forEach((value, index) => {
        const height = Math.max(2, (value || 0) * 62);
        context.beginPath();
        context.roundRect(index * barWidth + barWidth * 0.22, 70 - height, barWidth * 0.56, height, 3);
        context.fill();
      });
    };

    const resize = () => {
      if (!canvas || !context) return;
      const ratio = window.devicePixelRatio || 1;
      canvas.width = window.innerWidth * ratio;
      canvas.height = 70 * ratio;
      context.setTransform(ratio, 0, 0, ratio, 0, 0);
      draw();
    };
    const send = (action, value) => {
      if (window.opener && !window.opener.closed) {
        window.opener.postMessage({ __m: 'cmd', action, value }, window.location.origin);
      }
    };
    const ask = () => send('need');
    const onMessage = event => {
      if (event.source !== window.opener || event.origin !== window.location.origin) return;
      const message = event.data;
      if (!message || message.__m !== 'state') return;
      receivedState = true;
      accent = message.accent || accent;
      levels = Array.isArray(message.freq) ? message.freq : levels;
      if (!message.playing && !message.freq?.length) levels = levels.map(() => 0);
      setTrack({
        title: message.title || 'Nothing playing',
        artist: message.artist || 'Musify',
        time: message.time || '0:00 / 0:00',
        progress: Math.max(0, Math.min(1, Number(message.progress) || 0)),
        playing: Boolean(message.playing),
        cover: message.cover || '',
        disc: typeof message.disc === 'string' && /^<svg[\s>]/i.test(message.disc) ? message.disc : ''
      });
      document.documentElement.style.setProperty('--accent', accent);
      draw();
    };

    window.addEventListener('resize', resize);
    window.addEventListener('message', onMessage);
    resize();
    const requestTimer = window.setInterval(ask, 800);
    const waitingTimer = window.setTimeout(() => {
      if (!receivedState) {
        setTrack(current => ({
          ...current,
          title: window.opener ? 'Waiting for playback…' : 'Open this from Musify',
          artist: window.opener ? 'Start a song in the main window' : 'Use the pop-out button in the player'
        }));
      }
    }, 2500);
    ask();

    return () => {
      window.removeEventListener('resize', resize);
      window.removeEventListener('message', onMessage);
      window.clearInterval(requestTimer);
      window.clearTimeout(waitingTimer);
      send('closed');
    };
  }, []);

  useEffect(() => {
    document.title = `${track.title || 'Musify'} · Musify`;
  }, [track.title]);

  const sendSeek = value => {
    window.opener?.postMessage({ __m: 'cmd', action: 'seek', value: Math.max(0, Math.min(1, value)) }, window.location.origin);
  };
  const discImage = track.disc ? `data:image/svg+xml;charset=utf-8,${encodeURIComponent(track.disc)}` : '';

  return (
    <>
      <SiteBackground />
      <canvas id="cv" ref={canvasRef} aria-hidden="true" />
      <main className="p">
        <div className={`art${track.playing ? ' spin' : ''}`}>
          {track.cover ? <img src={track.cover} alt="" /> : discImage ? <img src={discImage} alt="" /> : null}
        </div>
        <div className="mid">
          <div className="tt">{track.title}</div>
          <div className="ar">{track.artist}</div>
          <ElasticSlider
            value={Math.max(0, Math.min(100, track.progress * 100))}
            startingValue={0}
            maxValue={100}
            leftIcon={null}
            rightIcon={null}
            valuePosition="none"
            formatValue={v => `${Math.round(v)}%`}
            ariaLabel="Seek through current track"
            className="popout-elastic-slider"
            thickness={4}
            activeThickness={9}
            thumb
            thumbColor="#ffffff"
            rangeColor="var(--ui-primary, #699fff)"
            trackColor="rgba(255,255,255,.16)"
            fillContentColor="#0b1020"
            maxStretch={28}
            restOpacity={0.84}
            onChange={v => sendSeek(v / 100)}
            onChangeEnd={v => sendSeek(v / 100)}
          />
          <div className="tm">{track.time}</div>
          <div className="btns">
            <button type="button" aria-label="Previous track" title="Previous" onClick={() => window.opener?.postMessage({ __m: 'cmd', action: 'prev' }, window.location.origin)}>
              <span className="ms">skip_previous</span>
            </button>
            <button type="button" id="play" aria-label={track.playing ? 'Pause' : 'Play'} title="Play/Pause" onClick={() => window.opener?.postMessage({ __m: 'cmd', action: 'toggle' }, window.location.origin)}>
              <span className="ms">{track.playing ? 'pause' : 'play_arrow'}</span>
            </button>
            <button type="button" aria-label="Next track" title="Next" onClick={() => window.opener?.postMessage({ __m: 'cmd', action: 'next' }, window.location.origin)}>
              <span className="ms">skip_next</span>
            </button>
          </div>
        </div>
      </main>
    </>
  );
}

createRoot(document.getElementById('root')).render(<Popout />);

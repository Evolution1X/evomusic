import { createRoot } from 'react-dom/client';
import '../../css/404.css';
import '../../css/ui-kit.css';
import './uiKit.js';
import SiteBackground from './SiteBackground.jsx';

function NotFound() {
  return (
    <>
      <SiteBackground />
      <main className="wrap">
        <div className="badge"><i aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M12 3v10.55A4 4 0 1014 17V7h4V3h-6z" /></svg></i>MUSIFY</div>
        <div className="code" aria-hidden="true">404</div>
        <h1>This track isn’t in the library</h1>
        <p>The page you were looking for has been moved, deleted, or never existed. The music is still playing — let’s get you back.</p>
        <div className="row">
          <a className="btn" href="/">Back to Musify</a>
          <a className="btn ghost" href="/popout">Mini player</a>
        </div>
        <div className="tips">Looking for a shared playlist? <b>Ask the owner for a fresh link.</b></div>
      </main>
    </>
  );
}

createRoot(document.getElementById('root')).render(<NotFound />);

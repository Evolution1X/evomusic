import { useEffect } from 'react';
import parse from 'html-react-parser';

function bodyMarkup(documentMarkup) {
  const body = documentMarkup.match(/<body\b[^>]*>([\s\S]*?)<\/body\s*>/i)?.[1];
  if (body === undefined) throw new Error('Legacy page has no body markup.');
  return body.replace(/<script\b[^>]*>[\s\S]*?<\/script\s*>/gi, '');
}

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = src;
    script.onload = resolve;
    script.onerror = () => reject(new Error(`Unable to load ${src}`));
    document.body.appendChild(script);
  });
}

export default function LegacyPage({ markup, scripts, setup }) {
  useEffect(() => {
    let active = true;
    (async () => {
      setup?.();
      for (const src of scripts) {
        await loadScript(src);
      }
    })().catch(error => {
      if (active) console.error('Unable to initialize the page controller:', error);
    });
    return () => { active = false; };
  }, [scripts, setup]);

  return parse(bodyMarkup(markup));
}

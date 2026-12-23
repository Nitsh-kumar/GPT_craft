const { invoke } = window.__TAURI__.core, { listen } = window.__TAURI__.event;
let buf = '', next = 0, gaps = 0, maxGapMs = 0, last = performance.now();
(async () => {
  await listen('data', (e) => {
    const now = performance.now(); if (next) maxGapMs = Math.max(maxGapMs, now - last); last = now;
    buf += e.payload; let i;
    while ((i = buf.indexOf('\n')) >= 0) {
      const n = Number(buf.slice(0, i)); buf = buf.slice(i + 1);
      if (n !== next) gaps++; next = n + 1; document.getElementById('s').textContent = String(next);
    }
  });
  await listen('end', () => invoke('report', { received: next, gaps, maxGapMs: Math.round(maxGapMs), hidden: document.hidden }));
  await invoke('ui_ready');
})();

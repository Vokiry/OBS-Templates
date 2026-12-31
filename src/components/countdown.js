(() => {
  const params = new URLSearchParams(location.search);
  const rawMinutes = parseFloat(params.get('minutes'));
  const minutes = Number.isFinite(rawMinutes) ? Math.max(0, rawMinutes) : 10;
  const labelParam = params.get('label');
  const el = document.querySelector('.countdown__value');
  const labelEl = document.querySelector('.countdown__label');
  if (labelParam && labelEl) labelEl.textContent = labelParam;
  if (!el) return;

  let initialLeft = Math.round(minutes * 60);
  let remainingSec = initialLeft;
  let endAtMs = Date.now() + remainingSec * 1000;
  let isPaused = false;
  let tickTimer = null;

  function computeRemaining() {
    if (isPaused) return Math.max(0, remainingSec);
    return Math.max(0, Math.round((endAtMs - Date.now()) / 1000));
  }

  function render() {
    const left = computeRemaining();
    const m = String(Math.floor(left / 60)).padStart(2, '0');
    const s = String(left % 60).padStart(2, '0');
    el.textContent = m + ':' + s;
    return left;
  }

  function stopTimer() {
    if (tickTimer !== null) {
      clearInterval(tickTimer);
      tickTimer = null;
    }
  }

  function syncTimer() {
    const left = render();
    if (isPaused || left <= 0) {
      stopTimer();
      return;
    }
    if (tickTimer === null) {
      tickTimer = setInterval(() => {
        const cur = render();
        if (isPaused || cur <= 0) {
          stopTimer();
        }
      }, 1000);
    }
  }

  syncTimer();

  SystemWS.connect({
    topics: ['theme_update', 'countdown_control', 'countdown_state'],
    onMessage: (data) => {
      if (data.type === 'countdown_state') {
        if (Number.isFinite(Number(data.initialSec))) {
          initialLeft = Math.max(0, Math.round(Number(data.initialSec)));
        }
        isPaused = Boolean(data.paused);
        if (Number.isFinite(Number(data.remainingSec))) {
          remainingSec = Math.max(0, Math.round(Number(data.remainingSec)));
        }
        if (Number.isFinite(Number(data.endAtMs))) {
          endAtMs = Number(data.endAtMs);
        } else {
          endAtMs = Date.now() + remainingSec * 1000;
        }
        syncTimer();
        return;
      }
      if (data.type === 'countdown_control') {
        if (data.action === 'set') {
          const mins = Number(data.minutes);
          if (!Number.isFinite(mins)) return;
          initialLeft = Math.max(0, Math.round(mins * 60));
          remainingSec = initialLeft;
          endAtMs = Date.now() + remainingSec * 1000;
          isPaused = false;
          syncTimer();
        } else if (data.action === 'reset') {
          remainingSec = initialLeft;
          endAtMs = Date.now() + remainingSec * 1000;
          isPaused = false;
          syncTimer();
        } else if (data.action === 'pause') {
          if (!isPaused) {
            remainingSec = computeRemaining();
            isPaused = true;
          }
          syncTimer();
        } else if (data.action === 'resume') {
          if (isPaused) {
            isPaused = false;
            endAtMs = Date.now() + remainingSec * 1000;
          }
          syncTimer();
        } else if (data.action === 'toggle_pause') {
          if (isPaused) {
            isPaused = false;
            endAtMs = Date.now() + remainingSec * 1000;
          } else {
            remainingSec = computeRemaining();
            isPaused = true;
          }
          syncTimer();
        } else if (data.action === 'adjust') {
          const delta = Math.round(Number(data.deltaSeconds) || 0);
          if (isPaused) {
            remainingSec = Math.max(0, remainingSec + delta);
          } else {
            remainingSec = Math.max(0, computeRemaining() + delta);
            endAtMs = Date.now() + remainingSec * 1000;
          }
          syncTimer();
        }
      }
    },
  });
})();
(() => {
  const params = new URLSearchParams(location.search);
  const rawMinutes = parseFloat(params.get('minutes'));
  const minutes = Number.isFinite(rawMinutes) ? rawMinutes : 10;
  const el = document.querySelector('.countdown__value');
  if (!el) return;

  let left = Math.max(0, Math.round(minutes * 60));
  let initialLeft = left;
  let isPaused = false;
  let tickTimer = null;

  function render() {
    const m = String(Math.floor(left / 60)).padStart(2, '0');
    const s = String(left % 60).padStart(2, '0');
    el.textContent = m + ':' + s;
  }

  function stopTimer() {
    if (tickTimer !== null) {
      clearInterval(tickTimer);
      tickTimer = null;
    }
  }

  function syncTimer() {
    if (isPaused || left <= 0) {
      stopTimer();
      return;
    }
    if (tickTimer === null) {
      tickTimer = setInterval(() => {
        if (isPaused || left <= 0) {
          stopTimer();
          return;
        }
        left -= 1;
        if (left <= 0) {
          left = 0;
          el.textContent = '00:00';
          stopTimer();
          return;
        }
        render();
      }, 1000);
    }
  }

  render();
  syncTimer();

  SystemWS.connect({
    topics: ['theme_update', 'countdown_control'],
    onMessage: (data) => {
      if (data.type === 'countdown_control') {
        if (data.action === 'set' && typeof data.minutes === 'number' && Number.isFinite(data.minutes)) {
          left = Math.max(0, Math.round(data.minutes * 60));
          initialLeft = left;
          isPaused = false;
          render();
          syncTimer();
        } else if (data.action === 'reset') {
          left = initialLeft;
          isPaused = false;
          render();
          syncTimer();
        } else if (data.action === 'pause') {
          isPaused = true;
          syncTimer();
        } else if (data.action === 'resume') {
          isPaused = false;
          syncTimer();
        } else if (data.action === 'toggle_pause') {
          isPaused = !isPaused;
          syncTimer();
        } else if (data.action === 'adjust') {
          left = Math.max(0, left + (Number(data.deltaSeconds) || 0));
          render();
          syncTimer();
        }
      }
    },
  });
})();
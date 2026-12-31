/**
 * SYSTEM Broadcast Templates — OBS Custom Dock Control Panel
 * State switching, countdown timer controls, media queue, alert management, and diagnostics.
 */

(() => {
  'use strict';

  try {
    const cachedTheme = localStorage.getItem('system_theme');
    if (cachedTheme) document.documentElement.dataset.theme = cachedTheme;
  } catch (e) {}

  const API_BASE = window.location.origin;
  let toastTimer = null;
  let lastKnownState = 'main';
  let isTimerPaused = false;
  let isMediaPaused = false;
  let isDndActive = false;
  let currentStreamStats = null;
  let statsInterval = null;
  let healthPollTimer = null;
  let healthPollInFlight = false;
  let testPollState = 0;
  let testPollAutoTimer = null;
  let testPredState = 0;
  let testPredAutoTimer = null;

  async function sendNotify(payload, successToast = 'OK') {
    try {
      const res = await SystemAPI.fetch(`${API_BASE}/notify`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      if (res.ok) {
        if (successToast) showToast(successToast);
        return true;
      }
      showToast(res.status === 401 ? 'Нет доступа' : 'Ошибка');
      return false;
    } catch (err) {
      showToast('Офлайн');
      return false;
    }
  }

  function showToast(text) {
    const el = document.getElementById('toast');
    if (!el) return;
    if (toastTimer !== null) {
      clearTimeout(toastTimer);
      toastTimer = null;
    }
    el.textContent = text;
    toastTimer = setTimeout(() => {
      el.textContent = '';
      toastTimer = null;
    }, 1800);
  }

  function renderStateButtons(state) {
    document.querySelectorAll('#dock-state-grid .dock__btn').forEach(b => {
      b.classList.toggle('dock__btn--active', b.dataset.state === state);
    });
  }

  async function setState(state) {
    const prevState = lastKnownState;
    lastKnownState = state;
    renderStateButtons(state);
    const ok = await sendNotify({ type: 'status', state });
    if (!ok) {
      lastKnownState = prevState;
      renderStateButtons(prevState);
    }
  }

  function setTimer(minutes) {
    isTimerPaused = false;
    const btn = document.getElementById('btn-timer-pause');
    if (btn) btn.textContent = 'Пауза';
    sendNotify({ type: 'countdown_control', action: 'set', minutes: Number(minutes) }, `Таймер: ${minutes} мин`);
  }

  function adjustTimer(deltaSeconds) {
    sendNotify({ type: 'countdown_control', action: 'adjust', deltaSeconds }, deltaSeconds > 0 ? '+1 мин' : '-1 мин');
  }

  async function toggleTimerPause() {
    const prevPaused = isTimerPaused;
    isTimerPaused = !isTimerPaused;
    const btn = document.getElementById('btn-timer-pause');
    if (btn) btn.textContent = isTimerPaused ? 'Дальше' : 'Пауза';
    const ok = await sendNotify({ type: 'countdown_control', action: isTimerPaused ? 'pause' : 'resume' }, isTimerPaused ? 'Таймер на паузе' : 'Таймер запущен');
    if (!ok) {
      isTimerPaused = prevPaused;
      if (btn) btn.textContent = isTimerPaused ? 'Дальше' : 'Пауза';
    }
  }

  function resetTimer() {
    isTimerPaused = false;
    const btn = document.getElementById('btn-timer-pause');
    if (btn) btn.textContent = 'Пауза';
    sendNotify({ type: 'countdown_control', action: 'reset' }, 'Таймер сброшен');
  }

  async function toggleMediaPause() {
    const nextPaused = !isMediaPaused;
    const action = nextPaused ? 'pause' : 'resume';
    const btn = document.getElementById('btn-media-pause');
    try {
      const res = await SystemAPI.fetch(`${API_BASE}/api/media/control`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action })
      });
      const data = res.ok ? await res.json().catch(() => ({})) : {};
      if (res.ok && data.ok !== false) {
        isMediaPaused = nextPaused;
        if (btn) btn.textContent = isMediaPaused ? 'Дальше' : 'Пауза';
        showToast(isMediaPaused ? 'Медиа на паузе' : 'Воспроизведение');
      } else {
        showToast(res.status === 401 ? 'Нет доступа' : 'Плеер не найден');
      }
    } catch (e) {
      const ok = await sendNotify({ type: 'media_control', action }, nextPaused ? 'Медиа на паузе' : 'Воспроизведение');
      if (ok) {
        isMediaPaused = nextPaused;
        if (btn) btn.textContent = isMediaPaused ? 'Дальше' : 'Пауза';
      }
    }
  }

  async function skipMedia() {
    const btn = document.getElementById('btn-media-pause');
    try {
      const res = await SystemAPI.fetch(`${API_BASE}/api/media/skip`, { method: 'POST' });
      const data = res.ok ? await res.json().catch(() => ({})) : {};
      if (res.ok && data.ok !== false) {
        isMediaPaused = false;
        if (btn) btn.textContent = 'Пауза';
        showToast('Трек пропущен');
      } else {
        showToast(res.status === 401 ? 'Нет доступа' : 'Нет трека');
      }
    } catch (e) {
      const ok = await sendNotify({ type: 'media_control', action: 'skip' }, 'Трек пропущен');
      if (ok) {
        isMediaPaused = false;
        if (btn) btn.textContent = 'Пауза';
      }
    }
  }

  async function skipAlert() {
    try {
      const res = await SystemAPI.fetch(`${API_BASE}/api/donations/skip`, { method: 'POST' });
      const data = res.ok ? await res.json().catch(() => ({})) : {};
      showToast(res.ok && data.ok !== false ? 'Алерт пропущен' : (res.status === 401 ? 'Нет доступа' : 'Ошибка'));
    } catch (e) {
      sendNotify({ type: 'alert_skip' }, 'Алерт пропущен');
    }
  }

  function clearChat() {
    sendNotify({ type: 'chat_clear' }, 'Чат очищен');
  }

  function replayAlert() {
    sendNotify({ type: 'alert_replay' }, 'Повтор отправлен');
  }

  function renderDndState() {
    const btn = document.getElementById('btn-dnd');
    if (!btn) return;
    btn.textContent = isDndActive ? 'Тихо: вкл' : 'Тихо: выкл';
    btn.classList.toggle('dock__btn--active', isDndActive);
    btn.style.color = isDndActive ? 'var(--vk-warning)' : '';
  }

  async function toggleDND() {
    const prevDnd = isDndActive;
    isDndActive = !isDndActive;
    renderDndState();
    const ok = await sendNotify({ type: 'dnd_control', active: isDndActive }, isDndActive ? 'Тихий режим включён' : 'Звуки включены');
    if (!ok) {
      isDndActive = prevDnd;
      renderDndState();
    }
  }

  async function stopTTS() {
    try {
      const res = await SystemAPI.fetch(`${API_BASE}/api/tts/stop`, { method: 'POST' });
      const data = res.ok ? await res.json().catch(() => ({})) : {};
      showToast(res.ok && data.ok !== false ? 'Озвучка остановлена' : (res.status === 401 ? 'Нет доступа' : 'Ошибка'));
    } catch (e) {
      sendNotify({ type: 'tts_stop' }, 'Озвучка остановлена');
    }
  }

  // Dev Simulation Triggers
  function sendAlert(kind, user, message) {
    if (kind === 'donate') {
      const parts = String(user || '').split('·').map(s => s.trim());
      sendNotify({
        type: 'alert',
        kind: 'donate',
        user: parts[0] || 'test_donor',
        amount: parts[1] || '$25.00',
        message: message || '',
        isTest: true
      });
      return;
    }
    sendNotify({ kind, user, message, isTest: true });
  }

  function sendYouTubeTest() {
    sendNotify({
      type: 'media_request',
      user: 'MusicFan',
      amount: '250 ₽',
      message: 'Track request test',
      youtubeId: 'jfKfPfyJRdk',
      title: 'Lofi Hip Hop Radio — Beats to Relax'
    });
  }

  function sendChat(user, text, color) {
    sendNotify({ type: 'chat', user, text, color });
  }

  function sendAnnouncement(user, text, color = 'PRIMARY') {
    sendNotify({
      type: 'chat',
      subtype: 'announcement',
      user: user,
      text: text,
      announcementColor: color
    });
  }

  function sendTestPoll() {
    testPollState = (testPollState + 1) % 3;
    if (testPollAutoTimer) { clearTimeout(testPollAutoTimer); testPollAutoTimer = null; }

    if (testPollState === 1) {
      const ends = new Date(Date.now() + 12000).toISOString();
      sendNotify({
        type: 'poll',
        action: 'begin',
        id: 'test_poll_1',
        title: 'Играем сегодня в хоррор?',
        choices: [
          { id: '1', title: 'Да, обязательно!', votes: 14, percent: 70 },
          { id: '2', title: 'Нет, давай чилл', votes: 6, percent: 30 }
        ],
        totalVotes: 20,
        status: 'active',
        endsAt: ends
      }, 'POLL STARTED');

      testPollAutoTimer = setTimeout(() => {
        if (testPollState === 1) sendTestPoll();
      }, 5000);
    } else if (testPollState === 2) {
      sendNotify({
        type: 'poll',
        action: 'progress',
        id: 'test_poll_1',
        title: 'Играем сегодня в хоррор?',
        choices: [
          { id: '1', title: 'Да, обязательно!', votes: 32, percent: 80 },
          { id: '2', title: 'Нет, давай чилл', votes: 8, percent: 20 }
        ],
        totalVotes: 40,
        status: 'active',
        endsAt: new Date(Date.now() + 7000).toISOString()
      }, 'POLL UPDATED');
    } else {
      sendNotify({
        type: 'poll',
        action: 'end',
        id: 'test_poll_1',
        title: 'Играем сегодня в хоррор?',
        choices: [
          { id: '1', title: 'Да, обязательно!', votes: 45, percent: 82 },
          { id: '2', title: 'Нет, давай чилл', votes: 10, percent: 18 }
        ],
        totalVotes: 55,
        status: 'completed'
      }, 'POLL ENDED');
    }
  }

  function sendTestPrediction() {
    testPredState = (testPredState + 1) % 3;
    if (testPredAutoTimer) { clearTimeout(testPredAutoTimer); testPredAutoTimer = null; }

    if (testPredState === 1) {
      sendNotify({
        type: 'prediction',
        action: 'begin',
        id: 'test_pred_1',
        title: 'Выиграем следующую катку?',
        status: 'ACTIVE',
        outcomes: [
          { id: '1', title: 'Победа', color: 'blue', points: 34200, percent: 65, users: 48 },
          { id: '2', title: 'Поражение', color: 'pink', points: 18400, percent: 35, users: 24 }
        ],
        totalPoints: 52600
      }, 'PRED STARTED');

      testPredAutoTimer = setTimeout(() => {
        if (testPredState === 1) {
          sendTestPrediction();
          testPredAutoTimer = setTimeout(() => {
            if (testPredState === 2) sendTestPrediction();
          }, 5000);
        }
      }, 6000);
    } else if (testPredState === 2) {
      sendNotify({
        type: 'prediction',
        action: 'lock',
        id: 'test_pred_1',
        title: 'Выиграем следующую катку?',
        status: 'LOCKED',
        outcomes: [
          { id: '1', title: 'Победа', color: 'blue', points: 51200, percent: 68, users: 70 },
          { id: '2', title: 'Поражение', color: 'pink', points: 24100, percent: 32, users: 35 }
        ],
        totalPoints: 75300
      }, 'PRED LOCKED');
    } else {
      sendNotify({
        type: 'prediction',
        action: 'end',
        id: 'test_pred_1',
        title: 'Выиграем следующую катку?',
        status: 'RESOLVED',
        winningOutcomeId: '1',
        outcomes: [
          { id: '1', title: 'Победа', color: 'blue', points: 51200, percent: 68, users: 70, isWinner: true },
          { id: '2', title: 'Поражение', color: 'pink', points: 24100, percent: 32, users: 35 }
        ],
        totalPoints: 75300
      }, 'PRED RESOLVED');
    }
  }

  function sendTestReward() {
    sendNotify({
      type: 'chat',
      subtype: 'reward',
      user: 'LoyalViewer',
      rewardTitle: 'Попить воды',
      rewardCost: 350,
      text: 'Держи водный баланс на стриме!'
    }, 'REWARD SENT');
  }

  function sendTestTTS() {
    sendNotify({
      type: 'tts_test',
      user: 'Tester',
      text: 'Привет, стрим! Проверка озвучки сообщений.'
    }, 'TTS SENT');
  }

  function syncStatsTicker() {
    if (currentStreamStats && currentStreamStats.live) {
      if (statsInterval === null) {
        statsInterval = setInterval(updateStatsDisplay, 1000);
      }
    } else if (statsInterval !== null) {
      clearInterval(statsInterval);
      statsInterval = null;
    }
  }

  function formatUptime(startedAt) {
    if (!startedAt) return '00:00:00';
    const startMs = Date.parse(startedAt);
    if (isNaN(startMs)) return '00:00:00';
    const diffSec = Math.max(0, Math.floor((Date.now() - startMs) / 1000));
    const h = String(Math.floor(diffSec / 3600)).padStart(2, '0');
    const m = String(Math.floor((diffSec % 3600) / 60)).padStart(2, '0');
    const s = String(diffSec % 60).padStart(2, '0');
    return `${h}:${m}:${s}`;
  }

  function setDockTagLamp(el, lampKind, statusClass, text, title = null) {
    if (!el) return;
    el.classList.remove('is-ok', 'is-warn', 'is-error', 'is-off');
    if (statusClass) el.classList.add(statusClass);
    el.style.color = '';
    el.textContent = '';
    const lamp = document.createElement('span');
    lamp.className = `vk-lamp vk-lamp--${lampKind}`;
    const label = document.createElement('span');
    label.textContent = text;
    el.append(lamp, label);
    if (title !== null) el.title = title;
  }

  function updateStatsDisplay() {
    const el = document.getElementById('stream-stats');
    if (!el) return;
    if (!currentStreamStats || !currentStreamStats.live) {
      el.textContent = 'Офлайн';
      el.classList.remove('is-live');
      return;
    }
    const v = currentStreamStats.viewers ?? 0;
    const c = currentStreamStats.chatters;
    const audience = (c !== null && c !== undefined) ? `${v} (${c})` : `${v}`;
    const uptime = formatUptime(currentStreamStats.started_at);
    el.textContent = '';
    const lamp = document.createElement('span');
    lamp.className = 'vk-lamp vk-lamp--live';
    const txt = document.createElement('span');
    txt.textContent = `LIVE · ${audience} · ${uptime}`;
    el.append(lamp, txt);
    el.classList.add('is-live');
  }

  async function pollHealth() {
    if (healthPollInFlight) return;
    healthPollInFlight = true;
    try {
      const res = await SystemAPI.fetch(`${API_BASE}/health`);
      if (res.ok) {
        const data = await res.json();
        const ovl = document.getElementById('tag-ovl');
        if (ovl) ovl.textContent = `${data.overlays ?? 0} оверл.`;

        const setTag = (id, label, detail, fallbackActive) => {
          const el = document.getElementById(id);
          if (!el) return;

          let status = 'off';
          let err = null;
          if (detail && typeof detail === 'object') {
            status = detail.status || (detail.connected ? 'connected' : (detail.enabled ? 'error' : 'off'));
            err = detail.error;
          } else {
            status = fallbackActive ? 'connected' : 'off';
          }

          if (status === 'connected') {
            setDockTagLamp(el, 'ok', 'is-ok', label, `${label}: Подключено и работает`);
          } else if (status === 'error') {
            setDockTagLamp(el, 'danger', 'is-error', label, `${label}: Ошибка (${err || 'ошибка сети / таймаут'})`);
          } else if (status === 'connecting') {
            setDockTagLamp(el, 'warn', 'is-warn', label, `${label}: Подключение...`);
          } else {
            setDockTagLamp(el, 'off', 'is-off', label, `${label}: Отключено в настройках`);
          }
        };

        const details = data.adapter_details || {};
        setTag('tag-tw', 'TW', details.twitch, data.adapters?.twitch);
        setTag('tag-chat', 'Чат', details.twitch_chat, data.adapters?.twitch_chat);
        setTag('tag-da', 'DA', details.donationalerts, data.adapters?.donationalerts);
        setTag('tag-dx', 'DX', details.donatex, data.adapters?.donatex);

        const cfgBtn = document.getElementById('dock-config-btn');
        const panelsBtn = document.getElementById('dock-panels-btn');
        if (cfgBtn) cfgBtn.style.display = data.settings_enabled ? 'inline-block' : 'none';
        if (panelsBtn) panelsBtn.style.display = data.settings_enabled ? 'inline-block' : 'none';

        const badge = document.getElementById('bridge-status');
        if (data.auth_required && data.authenticated === false) {
          setDockTagLamp(badge, 'warn', 'is-warn', 'Нужен ключ', 'Требуется API-ключ (?key=...) для управления');
        } else {
          setDockTagLamp(badge, 'ok', 'is-ok', 'Онлайн', 'Мост подключён');
        }

        if (typeof data.dnd_active === 'boolean' && data.dnd_active !== isDndActive) {
          isDndActive = data.dnd_active;
          renderDndState();
        }

        if (data.theme && document.documentElement.dataset.theme !== data.theme) {
          document.documentElement.dataset.theme = data.theme;
          if (document.body) document.body.dataset.theme = data.theme;
          try { localStorage.setItem('system_theme', data.theme); } catch (e) {}
        }

        if (data.state) {
          lastKnownState = data.state;
          renderStateButtons(data.state);
        }

        if (data.stream_stats !== undefined) {
          currentStreamStats = data.stream_stats;
          updateStatsDisplay();
          syncStatsTicker();
        }
      } else {
        currentStreamStats = null;
        updateStatsDisplay();
        syncStatsTicker();
        const badge = document.getElementById('bridge-status');
        setDockTagLamp(badge, 'danger', 'is-error', (res.status === 401 || res.status === 403) ? 'Нет доступа' : 'Ошибка');
      }
    } catch (e) {
      currentStreamStats = null;
      updateStatsDisplay();
      syncStatsTicker();
      const badge = document.getElementById('bridge-status');
      setDockTagLamp(badge, 'danger', 'is-error', 'Офлайн');
    } finally {
      healthPollInFlight = false;
    }
  }

  function scheduleHealthPoll(delayMs = 3000) {
    if (healthPollTimer !== null) {
      clearTimeout(healthPollTimer);
      healthPollTimer = null;
    }
    if (document.hidden) return;
    healthPollTimer = setTimeout(async () => {
      healthPollTimer = null;
      await pollHealth();
      scheduleHealthPoll(3000);
    }, delayMs);
  }

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      pollHealth().then(() => scheduleHealthPoll(3000));
    } else if (healthPollTimer !== null) {
      clearTimeout(healthPollTimer);
      healthPollTimer = null;
    }
  });

  // Expose handlers referenced by inline onclick attributes in index.html
  Object.assign(window, {
    setState,
    setTimer,
    adjustTimer,
    toggleTimerPause,
    resetTimer,
    toggleMediaPause,
    skipMedia,
    skipAlert,
    clearChat,
    replayAlert,
    toggleDND,
    stopTTS,
    sendAlert,
    sendYouTubeTest,
    sendChat,
    sendAnnouncement,
    sendTestPoll,
    sendTestPrediction,
    sendTestReward,
    sendTestTTS,
  });

  pollHealth().then(() => scheduleHealthPoll(3000));
})();

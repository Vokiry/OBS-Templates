/**
 * SYSTEM Broadcast Templates — OBS Custom Dock Control Panel
 * State switching, countdown timer controls, media queue, alert management, and diagnostics.
 */

try {
  const cachedTheme = localStorage.getItem('system_theme');
  if (cachedTheme) document.documentElement.dataset.theme = cachedTheme;
} catch (e) {}

const API_BASE = window.location.origin;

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
    showToast(res.status === 401 ? 'AUTH ERR' : 'ERR');
    return false;
  } catch (err) {
    showToast('OFFLINE');
    return false;
  }
}

function showToast(text) {
  const el = document.getElementById('toast');
  el.textContent = `[ ${text} ]`;
  setTimeout(() => { if (el.textContent === `[ ${text} ]`) el.textContent = ''; }, 1800);
}

function setState(state) {
  document.querySelectorAll('#dock-state-grid .dock__btn').forEach(b => {
    b.classList.toggle('dock__btn--active', b.dataset.state === state);
  });
  sendNotify({ type: 'status', state });
}

function setTimer(minutes) {
  sendNotify({ type: 'countdown_control', action: 'set', minutes: Number(minutes) });
}

function adjustTimer(deltaSeconds) {
  sendNotify({ type: 'countdown_control', action: 'adjust', deltaSeconds });
}

let isTimerPaused = false;
function toggleTimerPause() {
  isTimerPaused = !isTimerPaused;
  const btn = document.getElementById('btn-timer-pause');
  if (btn) btn.textContent = isTimerPaused ? 'RESUME' : 'PAUSE';
  sendNotify({ type: 'countdown_control', action: isTimerPaused ? 'pause' : 'resume' });
}

function resetTimer() {
  isTimerPaused = false;
  const btn = document.getElementById('btn-timer-pause');
  if (btn) btn.textContent = 'PAUSE';
  sendNotify({ type: 'countdown_control', action: 'reset' });
}

let isMediaPaused = false;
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
      if (btn) btn.textContent = isMediaPaused ? 'RESUME' : 'PAUSE';
      showToast(isMediaPaused ? 'MEDIA PAUSED' : 'MEDIA RESUMED');
    } else {
      showToast(res.status === 401 ? 'AUTH ERR' : 'NO PLAYER');
    }
  } catch (e) {
    sendNotify({ type: 'media_control', action }, nextPaused ? 'MEDIA PAUSED' : 'MEDIA RESUMED');
  }
}

async function skipMedia() {
  try {
    const res = await SystemAPI.fetch(`${API_BASE}/api/media/skip`, { method: 'POST' });
    const data = res.ok ? await res.json().catch(() => ({})) : {};
    showToast(res.ok && data.ok !== false ? 'TRACK SKIPPED' : (res.status === 401 ? 'AUTH ERR' : 'NO TRACK'));
  } catch (e) {
    sendNotify({ type: 'media_control', action: 'skip' }, 'TRACK SKIPPED');
  }
}

async function skipAlert() {
  try {
    const res = await SystemAPI.fetch(`${API_BASE}/api/donations/skip`, { method: 'POST' });
    const data = res.ok ? await res.json().catch(() => ({})) : {};
    showToast(res.ok && data.ok !== false ? 'ALERT SKIPPED' : (res.status === 401 ? 'AUTH ERR' : 'ERR'));
  } catch (e) {
    sendNotify({ type: 'alert_skip' }, 'ALERT SKIPPED');
  }
}

function clearChat() {
  sendNotify({ type: 'chat_clear' }, 'CHAT CLEARED');
}

function replayAlert() {
  sendNotify({ type: 'alert_replay' }, 'REPLAY SENT');
}

let isDndActive = false;
function renderDndState() {
  const btn = document.getElementById('btn-dnd');
  if (!btn) return;
  btn.textContent = isDndActive ? 'DND: ON' : 'DND: OFF';
  btn.classList.toggle('dock__btn--active', isDndActive);
  btn.style.color = isDndActive ? 'var(--vk-warning)' : '';
}
function toggleDND() {
  isDndActive = !isDndActive;
  renderDndState();
  sendNotify({ type: 'dnd_control', active: isDndActive }, isDndActive ? 'DND: SILENT' : 'DND: NORMAL');
}

async function stopTTS() {
  try {
    const res = await SystemAPI.fetch(`${API_BASE}/api/tts/stop`, { method: 'POST' });
    const data = res.ok ? await res.json().catch(() => ({})) : {};
    showToast(res.ok && data.ok !== false ? 'TTS STOPPED' : (res.status === 401 ? 'AUTH ERR' : 'ERR'));
  } catch (e) {
    sendNotify({ type: 'tts_stop' }, 'TTS STOPPED');
  }
}

// Dev Simulation Triggers
function sendAlert(kind, user, message) {
  sendNotify({ kind, user, message });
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

let testPollState = 0;
let testPollAutoTimer = null;
function sendTestPoll() {
  testPollState = (testPollState + 1) % 3;
  if (testPollAutoTimer) { clearTimeout(testPollAutoTimer); testPollAutoTimer = null; }

  if (testPollState === 1) {
    // Quick 12-second test countdown so test poll auto-resolves and dismisses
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
    });
    showToast('POLL STARTED');

    // Auto-progress at 5s to show live voting animation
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
    });
    showToast('POLL UPDATED');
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
    });
    showToast('POLL ENDED');
  }
}

let testPredState = 0;
let testPredAutoTimer = null;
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
    });
    showToast('PRED STARTED');

    // Auto-progress test simulation so it doesn't stay stuck forever if clicked once
    testPredAutoTimer = setTimeout(() => {
      if (testPredState === 1) {
        sendTestPrediction(); // advances to lock
        testPredAutoTimer = setTimeout(() => {
          if (testPredState === 2) sendTestPrediction(); // advances to resolved/end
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
    });
    showToast('PRED LOCKED');
  } else {
    if (testPredAutoTimer) { clearTimeout(testPredAutoTimer); testPredAutoTimer = null; }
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
    });
    showToast('PRED RESOLVED');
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

let currentStreamStats = null;
let statsInterval = null;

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
    el.textContent = '[ OFFLINE ]';
    el.classList.remove('is-live');
    return;
  }
  const v = currentStreamStats.viewers ?? 0;
  const c = currentStreamStats.chatters;
  const audience = (c !== null && c !== undefined) ? `${v} [${c}]` : `${v}`;
  const uptime = formatUptime(currentStreamStats.started_at);
  el.textContent = '';
  const lamp = document.createElement('span');
  lamp.className = 'vk-lamp vk-lamp--live';
  const txt = document.createElement('span');
  txt.textContent = `[ LIVE // ${audience} // ${uptime} ]`;
  el.append(lamp, txt);
  el.classList.add('is-live');
}

async function pollHealth() {
  try {
    const res = await SystemAPI.fetch(`${API_BASE}/health`);
    if (res.ok) {
      const data = await res.json();
      const ovl = document.getElementById('tag-ovl');
      if (ovl) ovl.textContent = `${data.overlays ?? 0} OVL`;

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
      setTag('tag-chat', 'CHAT', details.twitch_chat, data.adapters?.twitch_chat);
      setTag('tag-da', 'DA', details.donationalerts, data.adapters?.donationalerts);
      setTag('tag-dx', 'DX', details.donatex, data.adapters?.donatex);

      const cfgBtn = document.getElementById('dock-config-btn');
      const panelsBtn = document.getElementById('dock-panels-btn');
      if (cfgBtn) {
        cfgBtn.style.display = data.settings_enabled ? 'inline-block' : 'none';
      }
      if (panelsBtn) {
        panelsBtn.style.display = data.settings_enabled ? 'inline-block' : 'none';
      }

      const badge = document.getElementById('bridge-status');
      setDockTagLamp(badge, 'ok', 'is-ok', 'ONLINE');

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
        document.querySelectorAll('#dock-state-grid .dock__btn').forEach(b => {
          b.classList.toggle('dock__btn--active', b.dataset.state === data.state);
        });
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
      setDockTagLamp(badge, 'danger', 'is-error', (res.status === 401 || res.status === 403) ? 'AUTH ERR' : 'ERR');
    }
  } catch (e) {
    currentStreamStats = null;
    updateStatsDisplay();
    syncStatsTicker();
    const badge = document.getElementById('bridge-status');
    setDockTagLamp(badge, 'danger', 'is-error', 'OFFLINE');
  }
}

pollHealth();
setInterval(pollHealth, 3000);

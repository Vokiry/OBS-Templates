/**
 * SYSTEM Broadcast Templates — Web Settings & Configuration Controller
 * Handles 2-column widescreen TUI modules: Twitch Chat, EventSub, DonationAlerts,
 * DonateX, Yandex TTS (Alice), System Doctor, Backups, and live Theme Presets.
 */

const API_BASE = window.location.origin;
let configData = {};
let availableSoundFiles = [];
let currentPreviewAudio = null;
let maskedSecrets = {};
let configLoaded = false;
let isSaving = false;
let isDirty = false;
let goalCurrentEdited = false;
let statusTimer = null;

const SECRET_INPUT_IDS = [
  'twitch-client-secret',
  'da-client-secret',
  'da-access-token',
  'dx-token',
  'tts-http-api-key',
];

const DEFAULT_TTS_VOICES = {
  "shitova.us": "Алиса (Татьяна Шитова)",
  "jane": "Джейн",
  "oksana": "Оксана",
  "alyss": "Алисса",
  "omazh": "Омаж",
  "ermil": "Ермил",
  "zahar": "Захар",
  "kolya": "Коля",
  "kostya": "Костя",
  "valtz": "Вальц",
  "sasha": "Саша",
  "krosh": "Крош (Смешарики)",
  "robot": "Робот"
};
let ttsVoicesMap = DEFAULT_TTS_VOICES;
let ttsProvidersState = null;

// Module toggles
const modules = {
  chat: true,
  twitch: true,
  da: true,
  dx: true,
  goal: true,
  tts: false,
  transitions: true,
  media: false
};

const THEME_PREVIEWS = {
  'glacial-harmony': { base: '#11111b', surface: '#181825', accent: '#89dceb', secondary: '#cba6f7', label: 'Glacial Harmony' },
  'mocha-teal': { base: '#11111b', surface: '#181825', accent: '#94e2d5', secondary: '#89dceb', label: 'Mocha Teal' },
  'mocha-harmony': { base: '#11111b', surface: '#181825', accent: '#cba6f7', secondary: '#94e2d5', label: 'Mocha Harmony' },
  'mocha-mauve': { base: '#11111b', surface: '#181825', accent: '#cba6f7', secondary: '#b4befe', label: 'Mocha Mauve' },
  'mocha-sky': { base: '#11111b', surface: '#181825', accent: '#89dceb', secondary: '#74c7ec', label: 'Mocha Sky' },
  'classic': { base: '#0B0F14', surface: '#151C24', accent: '#63E6BE', secondary: '#38bdf8', label: 'SYSTEM Classic' }
};

const VALID_SECTIONS = new Set(['doctor', 'appearance', 'chat-tts', 'alerts-goal', 'integrations', 'media-network']);

function switchSection(sectionId) {
  const target = VALID_SECTIONS.has(sectionId) ? sectionId : 'doctor';
  document.querySelectorAll('.settings-section').forEach(sec => {
    sec.classList.toggle('is-active', sec.dataset.section === target);
  });
  document.querySelectorAll('.nav-item[data-section]').forEach(btn => {
    btn.classList.toggle('is-active', btn.dataset.section === target);
  });
  try {
    sessionStorage.setItem('vokiry_settings_section', target);
    if (history.replaceState) history.replaceState(null, '', `#${target}`);
  } catch (e) {}
  window.scrollTo({ top: 0, behavior: 'auto' });
}

(function initInitialSection() {
  let initial = '';
  try {
    const hash = location.hash.replace(/^#/, '');
    initial = VALID_SECTIONS.has(hash) ? hash : (sessionStorage.getItem('vokiry_settings_section') || 'doctor');
  } catch (e) {
    initial = 'doctor';
  }
  switchSection(initial);
})();

function setLampPill(el, lampKind, text) {
  if (!el) return;
  el.textContent = '';
  const lamp = document.createElement('span');
  lamp.className = `vk-lamp vk-lamp--${lampKind}`;
  const label = document.createElement('span');
  label.textContent = text;
  el.append(lamp, label);
}

function setDoctorBadge(id, lampKind, badgeClass, text, title = '') {
  const el = document.getElementById(id);
  if (!el) return;
  el.className = `doctor-badge ${badgeClass}`;
  el.title = title;
  setLampPill(el, lampKind, text);
}

function applyThemeUI(themeKey, persist = false) {
  const info = THEME_PREVIEWS[themeKey] || THEME_PREVIEWS['glacial-harmony'];
  document.documentElement.dataset.theme = themeKey;
  if (document.body) document.body.dataset.theme = themeKey;
  if (persist) {
    try { localStorage.setItem('system_theme', themeKey); } catch (e) {}
  }
  const tag = document.getElementById('theme-active-tag');
  setLampPill(tag, 'sky', info.label);
  const sBase = document.getElementById('swatch-base');
  const sSurf = document.getElementById('swatch-surface');
  const sAcc = document.getElementById('swatch-accent');
  const sSec = document.getElementById('swatch-secondary');
  if (sBase) sBase.style.backgroundColor = info.base;
  if (sSurf) sSurf.style.backgroundColor = info.surface;
  if (sAcc) sAcc.style.backgroundColor = info.accent;
  if (sSec) sSec.style.backgroundColor = info.secondary;
}

function setServerStatus(online, label) {
  const el = document.getElementById('server-status');
  if (!el) return;
  const cleanLabel = (label || (online ? 'Онлайн' : 'Офлайн')).replace(/^\[|\]$/g, '').trim();
  setLampPill(el, online ? 'ok' : 'danger', cleanLabel);
  el.style.color = online ? 'var(--vk-success)' : 'var(--vk-danger)';
}

// Immediately paint palette swatches before /api/config resolves
try {
  const cachedTheme = localStorage.getItem('system_theme');
  applyThemeUI(cachedTheme && THEME_PREVIEWS[cachedTheme] ? cachedTheme : 'glacial-harmony', false);
} catch (e) {
  applyThemeUI('glacial-harmony', false);
}

function setSelectWithFallback(selectEl, value, suffix = '') {
  if (!selectEl) return;
  const strVal = String(value);
  const exists = Array.from(selectEl.options).some(o => o.value === strVal);
  if (!exists) {
    const opt = document.createElement('option');
    opt.value = strVal;
    opt.textContent = `${strVal}${suffix} (из config.toml)`;
    selectEl.appendChild(opt);
  }
  selectEl.value = strVal;
}

function setToggleState(id, isActive) {
  const btn = document.getElementById(id);
  if (!btn) return;
  if (btn.classList.contains('vk-switch')) {
    btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');
  } else {
    btn.textContent = isActive ? 'Вкл' : 'Выкл';
  }
  btn.classList.toggle('is-active', !!isActive);
}

function toggleModule(mod) {
  modules[mod] = !modules[mod];
  const map = {
    chat: 'btn-chat-toggle',
    twitch: 'btn-twitch-toggle',
    da: 'btn-da-toggle',
    dx: 'btn-dx-toggle',
    goal: 'btn-goal-toggle',
    tts: 'btn-tts-toggle',
    transitions: 'btn-transitions-toggle',
    media: 'btn-media-toggle'
  };
  setToggleState(map[mod], modules[mod]);
  if (mod === 'tts') {
    const modeSel = document.getElementById('tts-mode');
    if (modules.tts) {
      if (modeSel.value === 'off') modeSel.value = 'all';
    } else {
      modeSel.value = 'off';
    }
  }
}

function onTtsModeChange() {
  const modeSel = document.getElementById('tts-mode');
  modules.tts = modeSel.value !== 'off';
  setToggleState('btn-tts-toggle', modules.tts);
}

function getProviderEntry(id) {
  const list = Array.isArray(ttsProvidersState?.providers) ? ttsProvidersState.providers : [];
  return list.find(p => p.id === id) || null;
}

function onTtsProviderChange() {
  const provider = document.getElementById('tts-provider')?.value || 'yandex';
  const yandexPanel = document.getElementById('tts-yandex-panel');
  const localPanel = document.getElementById('tts-local-panel');
  const httpPanel = document.getElementById('tts-http-panel');
  if (yandexPanel) yandexPanel.style.display = (provider === 'yandex' || provider === 'auto') ? 'flex' : 'none';
  if (localPanel) localPanel.style.display = (provider === 'local' || provider === 'auto') ? 'flex' : 'none';
  if (httpPanel) httpPanel.style.display = (provider === 'custom_http') ? 'flex' : 'none';
}

function populateLocalVoiceSelect(selectedVal) {
  const voiceSel = document.getElementById('tts-local-voice');
  if (!voiceSel) return;
  const engineId = document.getElementById('tts-local-engine')?.value || 'sherpa';
  const entry = getProviderEntry(engineId);
  const voices = (entry && entry.voices && typeof entry.voices === 'object') ? entry.voices : {};
  const entries = Object.entries(voices);
  voiceSel.innerHTML = '';

  if (entries.length === 0) {
    const opt = document.createElement('option');
    opt.value = selectedVal || 'ru_dmitri';
    opt.textContent = 'Нет установленных моделей (скачайте ниже)';
    voiceSel.appendChild(opt);
    return;
  }

  for (const [id, label] of entries) {
    const opt = document.createElement('option');
    opt.value = id;
    opt.textContent = `${label} [${id}]`;
    voiceSel.appendChild(opt);
  }
  if (selectedVal && voices[selectedVal]) {
    voiceSel.value = selectedVal;
  } else {
    voiceSel.value = entries[0][0];
  }
}

function onTtsLocalEngineChange() {
  const cur = document.getElementById('tts-local-voice')?.value || 'ru_dmitri';
  populateLocalVoiceSelect(cur);
  renderTtsLocalModels();
}

function renderTtsProvidersUI(providersPayload, cfgTts = null) {
  if (!providersPayload) return;
  ttsProvidersState = providersPayload;

  // Populate dynamic external plugins in provider & local-engine selectors
  const provSel = document.getElementById('tts-provider');
  const localEngSel = document.getElementById('tts-local-engine');
  const plugins = Array.isArray(providersPayload.plugins) ? providersPayload.plugins : [];

  if (provSel) {
    const prevVal = cfgTts?.provider || provSel.value || 'yandex';
    Array.from(provSel.querySelectorAll('option[data-plugin="1"]')).forEach(o => o.remove());
    plugins.forEach(p => {
      const opt = document.createElement('option');
      opt.value = p.id;
      opt.dataset.plugin = '1';
      opt.textContent = `${p.label || p.id} [plugin]`;
      provSel.appendChild(opt);
    });
    setSelectWithFallback(provSel, prevVal);
  }

  if (localEngSel) {
    const prevEng = cfgTts?.local_engine || localEngSel.value || 'sherpa';
    Array.from(localEngSel.querySelectorAll('option[data-plugin="1"]')).forEach(o => o.remove());
    plugins.filter(p => p.is_local).forEach(p => {
      const opt = document.createElement('option');
      opt.value = p.id;
      opt.dataset.plugin = '1';
      opt.textContent = `${p.id} — ${p.label || p.id} [plugin]`;
      localEngSel.appendChild(opt);
    });
    setSelectWithFallback(localEngSel, prevEng);
  }

  populateLocalVoiceSelect(cfgTts?.local_voice || document.getElementById('tts-local-voice')?.value || 'ru_dmitri');
  renderTtsLocalModels();
  onTtsProviderChange();
}

function renderTtsLocalModels() {
  const engineId = document.getElementById('tts-local-engine')?.value || 'sherpa';
  const entry = getProviderEntry(engineId);
  const statusPill = document.getElementById('tts-runtime-status');
  const installBtn = document.getElementById('btn-tts-install-runtime');
  const listEl = document.getElementById('tts-models-list');

  if (statusPill) {
    if (entry?.available && entry?.compat_warning) {
      setLampPill(statusPill, 'warn', `${engineId.toUpperCase()} v${entry.version || '2+'} (НУЖЕН <2)`);
      statusPill.style.color = 'var(--vk-warning)';
    } else if (entry?.available) {
      const verTag = entry.version ? ` v${entry.version}` : '';
      setLampPill(statusPill, 'ok', `${engineId.toUpperCase()}${verTag} READY`);
      statusPill.style.color = 'var(--vk-success)';
    } else {
      setLampPill(statusPill, 'warn', `${engineId.toUpperCase()} НЕ УСТАНОВЛЕН`);
      statusPill.style.color = 'var(--vk-warning)';
    }
  }
  if (installBtn) {
    const needsInstall = engineId === 'sherpa' && (!entry?.available || Boolean(entry?.compat_warning));
    installBtn.style.display = needsInstall ? 'inline-block' : 'none';
  }
  if (!listEl) return;

  listEl.textContent = '';
  const catalog = Array.isArray(entry?.catalog) ? entry.catalog : [];
  if (catalog.length === 0) return;

  catalog.forEach(item => {
    const row = document.createElement('div');
    row.className = 'tts-model-row';

    const meta = document.createElement('div');
    meta.className = 'tts-model-row__meta';
    const lamp = document.createElement('span');
    lamp.className = `vk-lamp ${item.installed ? 'vk-lamp--ok' : 'vk-lamp--off'}`;
    const label = document.createElement('span');
    label.textContent = item.label || item.id;
    meta.append(lamp, label);

    const actions = document.createElement('div');
    actions.className = 'tts-model-row__actions';

    if (item.size_mb) {
      const sz = document.createElement('span');
      sz.className = 'tts-model-row__size';
      sz.textContent = `~${item.size_mb} MB`;
      actions.appendChild(sz);
    }

    if (item.installed) {
      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'vip-voice-del-btn';
      delBtn.textContent = 'УДАЛИТЬ';
      delBtn.onclick = () => removeSherpaModel(item.id, delBtn);
      actions.appendChild(delBtn);
    } else {
      const dlBtn = document.createElement('button');
      dlBtn.type = 'button';
      dlBtn.className = 'btn-action';
      dlBtn.style.cssText = 'padding: 3px 8px; font-size: 10px;';
      dlBtn.textContent = item.installing ? 'Загрузка' : 'Скачать';
      dlBtn.disabled = !!item.installing;
      dlBtn.onclick = () => installSherpaModel(item.id, dlBtn);
      actions.appendChild(dlBtn);
    }

    row.append(meta, actions);
    listEl.appendChild(row);
  });
}

async function installLocalTtsRuntime() {
  const btn = document.getElementById('btn-tts-install-runtime');
  const statusEl = document.getElementById('tts-local-status');
  if (btn) btn.disabled = true;
  if (statusEl) {
    statusEl.textContent = 'Установка Sherpa-ONNX...';
    statusEl.className = 'test-status-line is-pending';
  }
  try {
    const res = await SystemAPI.fetch(`${API_BASE}/api/tts/runtime/install`, { method: 'POST' });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
    if (data.providers) renderTtsProvidersUI(data.providers);
    if (statusEl) {
      statusEl.textContent = 'Sherpa-ONNX установлен';
      statusEl.className = 'test-status-line is-success';
    }
    runSystemDoctor();
  } catch (err) {
    if (statusEl) {
      statusEl.textContent = `Ошибка установки: ${err.message}`;
      statusEl.className = 'test-status-line is-error';
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function installSherpaModel(voiceId, btnEl) {
  const statusEl = document.getElementById('tts-local-status');
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = 'Загрузка';
  }
  if (statusEl) {
    statusEl.textContent = `Загрузка модели ${voiceId}...`;
    statusEl.className = 'test-status-line is-pending';
  }
  try {
    const res = await SystemAPI.fetch(`${API_BASE}/api/tts/models/install`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ voice_id: voiceId })
    });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
    if (data.providers) renderTtsProvidersUI(data.providers, { local_voice: voiceId });
    if (statusEl) {
      statusEl.textContent = `Модель ${voiceId} установлена`;
      statusEl.className = 'test-status-line is-success';
    }
    runSystemDoctor();
  } catch (err) {
    if (statusEl) {
      statusEl.textContent = `Ошибка загрузки ${voiceId}: ${err.message}`;
      statusEl.className = 'test-status-line is-error';
    }
    renderTtsLocalModels();
  }
}

async function removeSherpaModel(voiceId, btnEl) {
  if (!confirm(`Удалить локальную модель "${voiceId}" с диска?`)) return;
  const statusEl = document.getElementById('tts-local-status');
  if (btnEl) btnEl.disabled = true;
  try {
    const res = await SystemAPI.fetch(`${API_BASE}/api/tts/models/${encodeURIComponent(voiceId)}`, {
      method: 'DELETE'
    });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
    if (data.providers) renderTtsProvidersUI(data.providers);
    if (statusEl) {
      statusEl.textContent = `Модель ${voiceId} удалена`;
      statusEl.className = 'test-status-line is-success';
    }
    runSystemDoctor();
  } catch (err) {
    if (statusEl) {
      statusEl.textContent = `Ошибка удаления: ${err.message}`;
      statusEl.className = 'test-status-line is-error';
    }
    if (btnEl) btnEl.disabled = false;
  }
}

function populateTtsSelect(selectEl, selectedVal) {
  if (!selectEl) return;
  selectEl.innerHTML = '';

  const yandexGroup = document.createElement('optgroup');
  yandexGroup.label = 'Yandex Cloud';
  for (const [id, label] of Object.entries(ttsVoicesMap)) {
    const opt = document.createElement('option');
    opt.value = id;
    opt.textContent = `${label} [${id}]`;
    yandexGroup.appendChild(opt);
  }
  selectEl.appendChild(yandexGroup);

  const providers = Array.isArray(ttsProvidersState?.providers) ? ttsProvidersState.providers : [];
  providers.filter(p => p.id !== 'yandex' && p.voices && typeof p.voices === 'object').forEach(p => {
    const entries = Object.entries(p.voices);
    if (!entries.length) return;
    const grp = document.createElement('optgroup');
    grp.label = p.label || p.id;
    entries.forEach(([id, label]) => {
      const opt = document.createElement('option');
      opt.value = id;
      opt.textContent = `${label} [${id}]`;
      grp.appendChild(opt);
    });
    selectEl.appendChild(grp);
  });

  if (selectedVal) {
    setSelectWithFallback(selectEl, selectedVal);
  }
}

function addVipVoiceRow(username = '', voice = 'krosh') {
  const container = document.getElementById('vip-voices-container');
  if (!container) return;
  if (container.children.length >= 10) {
    showStatus('Максимум 10 закреплённых голосов');
    return;
  }
  const row = document.createElement('div');
  row.className = 'vip-voice-row';

  const nickInput = document.createElement('input');
  nickInput.type = 'text';
  nickInput.className = 'form-input vip-nick-input';
  nickInput.placeholder = 'Ник чаттера';
  nickInput.value = username;

  const voiceSelect = document.createElement('select');
  voiceSelect.className = 'form-select vip-voice-select';
  populateTtsSelect(voiceSelect, voice);

  const delBtn = document.createElement('button');
  delBtn.type = 'button';
  delBtn.className = 'vip-voice-del-btn';
  delBtn.textContent = 'УДАЛИТЬ';
  delBtn.onclick = () => row.remove();

  row.appendChild(nickInput);
  row.appendChild(voiceSelect);
  row.appendChild(delBtn);
  container.appendChild(row);
}

function togglePeek(inputId) {
  const el = document.getElementById(inputId);
  if (!el) return;
  const isPwd = el.type === 'password';
  el.type = isPwd ? 'text' : 'password';
  const btn = el.parentElement ? el.parentElement.querySelector('.peek-btn') : null;
  if (btn) btn.textContent = isPwd ? 'Скрыть' : 'Показать';
}

function populateSelect(selectId, files, selectedVal) {
  const el = document.getElementById(selectId);
  if (!el) return;
  el.innerHTML = '';
  files.forEach(f => {
    const opt = document.createElement('option');
    opt.value = f;
    opt.textContent = f;
    el.appendChild(opt);
  });
  if (selectedVal) {
    if (files.includes(selectedVal)) {
      el.value = selectedVal;
      el.style.borderColor = '';
      el.title = '';
    } else {
      const missOpt = document.createElement('option');
      missOpt.value = selectedVal;
      missOpt.textContent = `${selectedVal} (файл не найден)`;
      el.appendChild(missOpt);
      el.value = selectedVal;
      el.style.borderColor = 'var(--vk-warning)';
      el.title = `Файл ${selectedVal} отсутствует в src/sounds/`;
    }
  } else {
    el.style.borderColor = '';
    el.title = '';
  }
}

function testSound(selectId) {
  const el = document.getElementById(selectId);
  if (!el || !el.value) return;
  if (currentPreviewAudio) {
    currentPreviewAudio.pause();
    currentPreviewAudio.currentTime = 0;
  }
  const masterPct = parseInt(document.getElementById('alerts-volume')?.value || '70', 10);
  currentPreviewAudio = new Audio(`../sounds/${encodeURIComponent(el.value)}`);
  currentPreviewAudio.volume = Math.max(0, Math.min(1, (Number.isFinite(masterPct) ? masterPct : 70) / 100));
  currentPreviewAudio.play().catch(e => {
    console.warn('Preview error:', e);
    showStatus(`Не удалось воспроизвести ${el.value}`);
  });
}

async function handleSoundUpload(input) {
  if (!input.files || input.files.length === 0) return;
  const file = input.files[0];
  const formData = new FormData();
  formData.append('file', file);

  showStatus(`Загрузка ${file.name}...`);
  try {
    const res = await SystemAPI.fetch(`${API_BASE}/api/sounds/upload`, {
      method: 'POST',
      body: formData
    });
    const data = await res.json();
    if (res.ok && data.filename) {
      showStatus(`Файл ${data.filename} добавлен`);
      if (!availableSoundFiles.includes(data.filename)) {
        availableSoundFiles.push(data.filename);
        availableSoundFiles.sort();
      }
      // Refresh all selects
      const soundTypes = ['donate', 'sub', 'resub', 'gift', 'raid', 'cheer', 'follow', 'default'];
      soundTypes.forEach(t => {
        const sel = document.getElementById(`snd-${t}`);
        const curVal = sel ? sel.value : null;
        populateSelect(`snd-${t}`, availableSoundFiles, curVal);
      });
    } else {
      showStatus(`Ошибка загрузки: ${data.error || 'неизвестно'}`);
    }
  } catch (e) {
    showStatus('Ошибка сети при загрузке файла');
  }
  input.value = '';
}

async function connectDonationAlerts() {
  try {
    const { ok, status, data } = await SystemAPI.requestJson(`${API_BASE}/api/da/auth-url`);
    if (ok && data.url) {
      window.open(data.url, '_blank', 'noopener,noreferrer');
    } else {
      showStatus(`DonationAlerts: ${data.error || `HTTP ${status}`}`);
    }
  } catch (e) {
    showStatus('Ошибка получения ссылки DonationAlerts');
  }
}

function showStatus(text) {
  const el = document.getElementById('save-status');
  if (!el) return;
  if (statusTimer !== null) {
    clearTimeout(statusTimer);
    statusTimer = null;
  }
  el.textContent = text;
  el.style.opacity = '1';
  statusTimer = setTimeout(() => {
    if (el.textContent === text) {
      el.style.opacity = '0';
    }
    statusTimer = null;
  }, 3500);
}

const TEST_ALERT_PAYLOADS = {
  donate: { type: 'alert', kind: 'donate', user: 'system_dev', amount: '500 ₽', message: 'Тестовый донат из панели настроек', isTest: true },
  sub: { type: 'alert', kind: 'sub', user: 'subscriber_test', body: 'subscriber_test · tier 1' },
  resub: { type: 'alert', kind: 'resub', user: 'veteran_viewer', body: 'veteran_viewer · 12 months' },
  gift: { type: 'alert', kind: 'gift', user: 'generous_gifter', body: 'generous_gifter × 5' },
  raid: { type: 'alert', kind: 'raid', user: 'streamer_friend', body: 'streamer_friend · 84 viewers' },
  cheer: { type: 'alert', kind: 'cheer', user: 'bits_hero', body: 'bits_hero · 500 bits' },
  follow: { type: 'alert', kind: 'follow', user: 'new_follower', body: 'new_follower' }
};

let testAlertDebounce = false;

async function fireTestAlert(kind) {
  if (testAlertDebounce) return;
  const payload = TEST_ALERT_PAYLOADS[kind];
  if (!payload) return;

  testAlertDebounce = true;
  setTimeout(() => { testAlertDebounce = false; }, 800);

  const statusEl = document.getElementById('test-alert-status');
  try {
    if (statusEl) {
      statusEl.textContent = `Отправка: ${kind}...`;
      statusEl.className = 'test-status-line is-pending';
    }
    const res = await SystemAPI.fetch(`${API_BASE}/notify`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    if (res.ok) {
      if (statusEl) {
        statusEl.textContent = `Алерт ${kind} отправлен в OBS`;
        statusEl.className = 'test-status-line is-success';
        setTimeout(() => {
          if (statusEl.className.includes('is-success')) statusEl.textContent = '';
        }, 3500);
      }
    } else {
      throw new Error(`HTTP ${res.status}`);
    }
  } catch (err) {
    if (statusEl) {
      statusEl.textContent = `Ошибка отправки: ${err.message}`;
      statusEl.className = 'test-status-line is-error';
    }
  }
}

async function testTtsVoice() {
  const textInput = document.getElementById('tts-test-input');
  const text = textInput ? textInput.value.trim() : '';
  if (!text) return;
  const provider = document.getElementById('tts-provider')?.value || 'yandex';
  const localEngine = document.getElementById('tts-local-engine')?.value || 'sherpa';
  const localVoice = document.getElementById('tts-local-voice')?.value || 'ru_dmitri';
  const localThreads = parseInt(document.getElementById('tts-local-threads')?.value || '2', 10) || 2;
  const yandexVoice = document.getElementById('tts-voice')?.value || 'shitova.us';
  const httpUrl = document.getElementById('tts-http-url')?.value.trim() || '';
  const httpModel = document.getElementById('tts-http-model')?.value.trim() || 'tts-1';
  const httpVoice = document.getElementById('tts-http-voice')?.value.trim() || 'default';
  const voice = provider === 'local' ? localVoice : (provider === 'custom_http' ? httpVoice : yandexVoice);
  const speed = document.getElementById('tts-speed')?.value || '1.0';
  const emotion = document.getElementById('tts-emotion')?.value || 'neutral';
  const statusEl = document.getElementById('tts-test-status');
  try {
    if (statusEl) {
      statusEl.textContent = `Проверка озвучки (${provider})...`;
      statusEl.className = 'test-status-line is-pending';
    }
    const { ok, status, data } = await SystemAPI.requestJson(`${API_BASE}/api/tts/test`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        user: 'Streamer',
        text: text,
        provider: provider,
        local_engine: localEngine,
        local_voice: localVoice,
        local_threads: localThreads,
        custom_http_url: httpUrl,
        custom_http_model: httpModel,
        custom_http_voice: httpVoice,
        voice: voice,
        speed: speed,
        emotion: emotion
      })
    });
    if (ok && data.ok) {
      if (statusEl) {
        statusEl.textContent = `Озвучка готова (${data.provider || provider} · ${data.voice || voice})`;
        statusEl.className = 'test-status-line is-success';
        setTimeout(() => { if (statusEl.className.includes('is-success')) statusEl.textContent = ''; }, 4000);
      }
    } else {
      throw new Error(data.error || `HTTP ${status}`);
    }
  } catch (err) {
    if (statusEl) {
      statusEl.textContent = `Ошибка: ${err.message}`;
      statusEl.className = 'test-status-line is-error';
    }
  }
}

function copyDockUrl() {
  const url = SystemAPI.withKey(`${API_BASE}/dock`);
  if (navigator.clipboard) {
    navigator.clipboard.writeText(url)
      .then(() => showStatus(`URL пульта скопирован: ${url}`))
      .catch(() => prompt('Скопируйте URL дока:', url));
  } else {
    prompt('Скопируйте URL дока:', url);
  }
}

async function sendTestChatMessage() {
  const input = document.getElementById('chat-test-input');
  const text = input ? input.value.trim() : '';
  if (!text) return;
  const statusEl = document.getElementById('chat-test-status');
  try {
    if (statusEl) {
      statusEl.textContent = 'Отправка...';
      statusEl.className = 'test-status-line is-pending';
    }
    const userNick = document.getElementById('chat-channel')?.value.trim() || 'Streamer';
    const accentColor = getComputedStyle(document.documentElement).getPropertyValue('--color-accent').trim() || '#89dceb';
    const res = await SystemAPI.fetch(`${API_BASE}/notify`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        type: 'chat',
        subtype: 'message',
        user: userNick,
        text: text,
        color: accentColor
      })
    });
    if (res.ok) {
      if (statusEl) {
        statusEl.textContent = 'Отправлено в чат';
        statusEl.className = 'test-status-line is-success';
        setTimeout(() => { if (statusEl.className.includes('is-success')) statusEl.textContent = ''; }, 3000);
      }
    } else {
      throw new Error(`HTTP ${res.status}`);
    }
  } catch (e) {
    if (statusEl) {
      statusEl.textContent = 'Ошибка отправки';
      statusEl.className = 'test-status-line is-error';
    }
  }
}

async function downloadBackupZip() {
  const btn = document.getElementById('btn-backup-export');
  if (btn) btn.disabled = true;
  try {
    showStatus('Подготовка архива бэкапа...');
    const filename = await SystemAPI.downloadFile(`${API_BASE}/api/backup/export`, 'SYSTEM_Backup.zip');
    showStatus(`Бэкап скачан: ${filename}`);
  } catch (e) {
    showStatus(`Ошибка экспорта бэкапа: ${e.message}`);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function handleBackupRestore(input) {
  if (!input.files || input.files.length === 0) return;
  const file = input.files[0];
  if (!confirm(`Восстановить конфигурацию, звуки и сцены из бэкапа "${file.name}"?`)) {
    input.value = '';
    return;
  }
  showStatus(`Восстановление из ${file.name}...`);
  const formData = new FormData();
  formData.append('file', file);
  try {
    const { ok, data } = await SystemAPI.requestJson(`${API_BASE}/api/backup/import`, {
      method: 'POST',
      body: formData
    });
    if (ok && data.ok) {
      isDirty = false;
      goalCurrentEdited = false;
      await loadConfig();
      showStatus('Бэкап восстановлен и применён');
    } else {
      showStatus(`Ошибка восстановления: ${data.error || 'неизвестно'}`);
    }
  } catch (e) {
    showStatus('Ошибка сети при загрузке бэкапа');
  }
  input.value = '';
}

async function runSystemDoctor() {
  try {
    const res = await SystemAPI.fetch(`${API_BASE}/api/doctor`);
    if (!res.ok) {
      setServerStatus(false, (res.status === 401 || res.status === 403) ? 'Ошибка доступа' : 'Ошибка сервера');
      return;
    }
    const d = await res.json();
    setServerStatus(true);

    const srv = d.server || {};
    setDoctorBadge('doc-server', 'ok', 'is-ok', `Сервер: ${srv.host || '127.0.0.1'}:${srv.port || 8787}`);

    const cnt = d.overlays?.count || 0;
    setDoctorBadge(
      'doc-overlays',
      cnt > 0 ? 'ok' : 'warn',
      cnt > 0 ? 'is-ok' : 'is-warn',
      `Оверлеи OBS: ${cnt} подключено`
    );

    const tc = d.twitch_chat || {};
    if (!tc.enabled) {
      setDoctorBadge('doc-chat', 'off', 'is-off', 'Чат: выключен');
    } else if (!tc.channel) {
      setDoctorBadge('doc-chat', 'warn', 'is-warn', 'Чат: не указан канал');
    } else if (tc.connected) {
      setDoctorBadge('doc-chat', 'ok', 'is-ok', `Чат: #${tc.channel} (${tc.emotes_count || 0} 7TV)`);
    } else if (tc.error) {
      setDoctorBadge('doc-chat', 'danger', 'is-error', 'Чат: ошибка подключения', tc.error);
    } else {
      setDoctorBadge('doc-chat', 'warn', 'is-warn', `Чат: подключение к #${tc.channel}`);
    }

    const tw = d.twitch || {};
    if (!tw.enabled) {
      setDoctorBadge('doc-twitch', 'off', 'is-off', 'События Twitch: выключены');
    } else if (tw.connected) {
      setDoctorBadge('doc-twitch', 'ok', 'is-ok', 'События Twitch: подключено');
    } else if (tw.error) {
      setDoctorBadge('doc-twitch', 'danger', 'is-error', 'События Twitch: ошибка', tw.error);
    } else if (tw.authenticated) {
      setDoctorBadge('doc-twitch', 'warn', 'is-warn', 'События Twitch: подключение');
    } else if (tw.configured) {
      setDoctorBadge('doc-twitch', 'warn', 'is-warn', 'События Twitch: нужен вход');
    } else {
      setDoctorBadge('doc-twitch', 'off', 'is-off', 'События Twitch: не настроены');
    }

    const da = d.donationalerts || {};
    if (!da.enabled) {
      setDoctorBadge('doc-da', 'off', 'is-off', 'DonationAlerts: выключен');
    } else if (da.connected) {
      setDoctorBadge('doc-da', 'ok', 'is-ok', 'DonationAlerts: подключено');
    } else if (da.error) {
      setDoctorBadge('doc-da', 'danger', 'is-error', 'DonationAlerts: ошибка сети', da.error);
    } else if (da.authenticated) {
      setDoctorBadge('doc-da', 'warn', 'is-warn', 'DonationAlerts: подключение');
    } else if (da.configured) {
      setDoctorBadge('doc-da', 'warn', 'is-warn', 'DonationAlerts: нужен вход');
    } else {
      setDoctorBadge('doc-da', 'off', 'is-off', 'DonationAlerts: не настроен');
    }

    const dx = d.donatex || {};
    if (!dx.enabled) {
      setDoctorBadge('doc-dx', 'off', 'is-off', 'DonateX: выключен');
    } else if (dx.connected) {
      setDoctorBadge('doc-dx', 'ok', 'is-ok', 'DonateX: подключено');
    } else if (dx.error) {
      setDoctorBadge('doc-dx', 'danger', 'is-error', 'DonateX: ошибка сети', dx.error);
    } else if (dx.configured) {
      setDoctorBadge('doc-dx', 'warn', 'is-warn', 'DonateX: подключение');
    } else {
      setDoctorBadge('doc-dx', 'off', 'is-off', 'DonateX: не настроен');
    }

    const snd = d.sounds || {};
    const rawVol = Number(snd.master_volume);
    const volPct = Math.round((Number.isFinite(rawVol) ? rawVol : 0.7) * 100);
    setDoctorBadge('doc-sounds', 'ok', 'is-ok', `Звуки: ${snd.count ?? 0} шт. · ${volPct}%`);

    const tts = d.tts || {};
    if (tts.mode && tts.mode !== 'off') {
      const provTag = String(tts.provider || 'yandex');
      if (tts.ready === false) {
        setDoctorBadge('doc-tts', 'warn', 'is-warn', `TTS: ${provTag}, не готов`);
      } else {
        setDoctorBadge('doc-tts', 'ok', 'is-ok', `TTS: ${provTag} · ${tts.voice || 'default'}`);
      }
    } else {
      setDoctorBadge('doc-tts', 'off', 'is-off', 'TTS: выключен');
    }

    const med = d.media || {};
    if (med.enabled) {
      if (med.status === 'Playing') {
        const lrcTag = med.has_lyrics ? ' · текст' : '';
        const pName = med.player || 'Медиа';
        setDoctorBadge('doc-media', 'ok', 'is-ok', `Медиа: ${pName} · ${med.track}${lrcTag}`);
      } else if (med.status === 'Paused') {
        setDoctorBadge('doc-media', 'warn', 'is-warn', `Медиа: ${med.player || 'пауза'}`);
      } else {
        setDoctorBadge('doc-media', 'warn', 'is-warn', 'Медиа: нет активного трека');
      }
    } else {
      setDoctorBadge('doc-media', 'off', 'is-off', 'Медиа: выключен');
    }

    const dpiTag = document.getElementById('network-dpi-tag');
    const net = d.network || {};
    const transportLabel = String(net.transport || 'auto');
    const dpiTools = Array.isArray(net.systemDpiBypass?.tools) ? net.systemDpiBypass.tools : [];
    if (net.ytDlpAvailable) {
      const dpiHint = dpiTools.length ? ` · ${dpiTools[0]}` : '';
      setDoctorBadge('doc-network', 'ok', 'is-ok', `YouTube релей: ${transportLabel} · yt-dlp${dpiHint}`);
    } else {
      setDoctorBadge('doc-network', 'warn', 'is-warn', `YouTube: ${transportLabel} · без yt-dlp`);
    }
    if (dpiTag) {
      if (dpiTools.length) {
        setLampPill(dpiTag, 'ok', `Обход: ${dpiTools.join(', ')}`);
        dpiTag.style.color = 'var(--vk-success)';
      } else if (net.tlsSplitRunning) {
        setLampPill(dpiTag, 'sky', 'TLS-Split активен');
        dpiTag.style.color = 'var(--color-accent)';
      } else {
        setLampPill(dpiTag, 'off', transportLabel);
        dpiTag.style.color = 'var(--vk-text-dim)';
      }
    }
  } catch (e) {
    setServerStatus(false);
    console.warn('System doctor error:', e);
  }
}

async function loadConfig() {
  const saveBtn = document.getElementById('btn-save-config');
  try {
    const { ok, status, data } = await SystemAPI.requestJson(`${API_BASE}/api/config`);
    if (!ok) {
      configLoaded = false;
      if (saveBtn) saveBtn.disabled = true;
      setServerStatus(false, (status === 401 || status === 403) ? 'Ошибка доступа' : 'Ошибка сервера');
      throw new Error('HTTP ' + status);
    }
    setServerStatus(true);
    configData = data.config || {};
    SECRET_INPUT_IDS.forEach(id => {
      const el = document.getElementById(id);
      if (el) delete el.dataset.touched;
    });
    goalCurrentEdited = false;
    const sounds = data.sounds || {};
    availableSoundFiles = sounds.available_files || [];
    const mapping = sounds.mapping || {};

    // 0. Appearance & Theme
    const appCfg = configData.appearance || {};
    const curTheme = appCfg.theme || 'glacial-harmony';
    const themeSel = document.getElementById('appearance-theme');
    if (themeSel) {
      themeSel.value = curTheme;
    }
    applyThemeUI(curTheme, true);

    // 0b. Ending Card
    const endCfg = configData.ending || {};
    const endMsgEl = document.getElementById('ending-message');
    const endNextEl = document.getElementById('ending-next');
    const endTwEl = document.getElementById('ending-twitch');
    const endDcEl = document.getElementById('ending-discord');
    if (endMsgEl) endMsgEl.value = endCfg.message || 'thanks for watching';
    if (endNextEl) endNextEl.value = endCfg.next_stream ?? '';
    if (endTwEl) endTwEl.value = endCfg.twitch ?? '';
    if (endDcEl) endDcEl.value = endCfg.discord ?? '';

    // 1. Chat
    const tc = configData.twitch_chat || {};
    modules.chat = tc.enabled === true;
    setToggleState('btn-chat-toggle', modules.chat);
    document.getElementById('chat-channel').value = tc.channel || '';
    document.getElementById('chat-7tv-source').value = tc.seven_tv_source || 'direct';
    document.getElementById('chat-7tv-mirror').value = tc.seven_tv_mirror || 'https://enhanced.jeetbot.cc';
    const fadeSecVal = tc.fade_seconds !== undefined ? String(tc.fade_seconds) : '45';
    const fadeSel = document.getElementById('chat-fade-seconds');
    setSelectWithFallback(fadeSel, fadeSecVal, ' сек');
    runSystemDoctor();

    // 2. Twitch Events
    const tw = configData.twitch || {};
    modules.twitch = tw.enabled === true;
    setToggleState('btn-twitch-toggle', modules.twitch);
    document.getElementById('twitch-client-id').value = tw.client_id || '';
    document.getElementById('twitch-client-secret').value = tw.client_secret || '';
    maskedSecrets['twitch-client-secret'] = tw.client_secret || '';
    document.getElementById('twitch-follows').checked = !!tw.include_follows;

    const twAuthStatus = document.getElementById('twitch-auth-status');
    if (data.auth?.twitch) {
      twAuthStatus.textContent = 'Авторизован';
      twAuthStatus.classList.add('btn-auth-ok');
      twAuthStatus.title = 'Токен .twitch_token.json найден';
    } else {
      twAuthStatus.textContent = 'Нужен вход при запуске';
      twAuthStatus.classList.remove('btn-auth-ok');
      twAuthStatus.title = 'Включите события Twitch, сохраните Client ID и Secret и перезапустите мост';
    }

    // 3. DonationAlerts
    const da = configData.donationalerts || {};
    modules.da = da.enabled === true;
    setToggleState('btn-da-toggle', modules.da);
    document.getElementById('da-client-id').value = da.client_id || '';
    document.getElementById('da-client-secret').value = da.client_secret || '';
    maskedSecrets['da-client-secret'] = da.client_secret || '';
    document.getElementById('da-access-token').value = da.access_token || '';
    maskedSecrets['da-access-token'] = da.access_token || '';
    const daAuthStatus = document.getElementById('da-auth-status');
    if (daAuthStatus) {
      daAuthStatus.textContent = data.auth?.donationalerts
        ? 'Токен .da_token.json подключён'
        : 'Не авторизован. Укажите ключи, сохраните и нажмите «Подключить DonationAlerts».';
      daAuthStatus.style.color = data.auth?.donationalerts ? 'var(--vk-success)' : '';
    }

    // 4. DonateX
    const dx = configData.donatex || {};
    modules.dx = dx.enabled === true;
    setToggleState('btn-dx-toggle', modules.dx);
    const dxTokenVal = dx.token || dx.api_key || '';
    document.getElementById('dx-token').value = dxTokenVal;
    maskedSecrets['dx-token'] = dxTokenVal;

    // 5. Goal
    const goal = configData.goal || {};
    modules.goal = goal.enabled === true;
    setToggleState('btn-goal-toggle', modules.goal);
    document.getElementById('goal-title').value = goal.title || 'Сбор на цель';
    document.getElementById('goal-currency').value = goal.currency || 'RUB';
    document.getElementById('goal-current').value = goal.current !== undefined ? goal.current : 0;
    document.getElementById('goal-target').value = goal.target !== undefined ? goal.target : 10000;

    // 9. Scene Transitions
    const tr = configData.transitions || {};
    modules.transitions = tr.enabled !== false;
    setToggleState('btn-transitions-toggle', modules.transitions);
    document.getElementById('transitions-effect').value = tr.effect || 'doom-melt';
    document.getElementById('transitions-duration').value = tr.duration_ms !== undefined ? tr.duration_ms : 600;
    document.getElementById('transitions-dur-hint').textContent = tr.duration_ms !== undefined ? tr.duration_ms : 600;

    // 10. Media Player & Lyrics
    const med = configData.media || {};
    modules.media = med.enabled === true;
    setToggleState('btn-media-toggle', modules.media);
    const mPlayer = document.getElementById('media-player');
    if (mPlayer) mPlayer.value = med.player || 'auto';
    const mPause = document.getElementById('media-auto-pause');
    if (mPause) mPause.checked = med.auto_pause !== false;
    const mLyrics = document.getElementById('media-show-lyrics');
    if (mLyrics) mLyrics.checked = med.show_lyrics !== false;
    const mIgnore = document.getElementById('media-ignore');
    if (mIgnore) mIgnore.value = Array.isArray(med.ignore) ? med.ignore.join(', ') : 'firefox';
    const mYtDomain = document.getElementById('media-youtube-domain');
    if (mYtDomain) mYtDomain.value = med.youtube_domain || 'youtube-nocookie.com';

    // 11. Network / YouTube DPI Bypass
    const net = configData.network || {};
    const netPlayback = document.getElementById('network-playback-mode');
    if (netPlayback) netPlayback.value = net.playback_mode || 'auto';
    const netTransport = document.getElementById('network-transport');
    if (netTransport) netTransport.value = net.transport || 'auto';
    const netProxy = document.getElementById('network-proxy-url');
    if (netProxy) netProxy.value = net.proxy_url || '';
    const netIpv4 = document.getElementById('network-force-ipv4');
    if (netIpv4) netIpv4.checked = net.force_ipv4 !== false;

    // 6. Sounds Mapping
    const soundTypes = ['donate', 'sub', 'resub', 'gift', 'raid', 'cheer', 'follow', 'default'];
    soundTypes.forEach(t => {
      populateSelect(`snd-${t}`, availableSoundFiles, mapping[t]);
    });
    const masterVol = typeof sounds.masterVolume === 'number' ? Math.round(sounds.masterVolume * 100) : 70;
    document.getElementById('alerts-volume').value = masterVol;
    document.getElementById('alerts-volume-val').textContent = masterVol + '%';

    // 7. TTS (Modular: Yandex Cloud / Sherpa-ONNX Local / Custom HTTP / Plugins)
    if (data.tts_voices) {
      ttsVoicesMap = data.tts_voices;
    }
    populateTtsSelect(document.getElementById('tts-voice'), 'shitova.us');

    const tts = configData.tts || {};
    const ttsMode = tts.mode || 'off';
    modules.tts = ttsMode !== 'off';
    setToggleState('btn-tts-toggle', modules.tts);
    document.getElementById('tts-mode').value = ttsMode;
    if (data.tts_providers) {
      renderTtsProvidersUI(data.tts_providers, tts);
    } else {
      setSelectWithFallback(document.getElementById('tts-provider'), tts.provider || 'yandex');
      setSelectWithFallback(document.getElementById('tts-local-engine'), tts.local_engine || 'sherpa');
      onTtsProviderChange();
    }
    setSelectWithFallback(document.getElementById('tts-local-threads'), String(tts.local_threads ?? 2));
    const httpUrlEl = document.getElementById('tts-http-url');
    const httpModelEl = document.getElementById('tts-http-model');
    const httpVoiceEl = document.getElementById('tts-http-voice');
    const httpKeyEl = document.getElementById('tts-http-api-key');
    if (httpUrlEl) httpUrlEl.value = tts.custom_http_url || '';
    if (httpModelEl) httpModelEl.value = tts.custom_http_model || 'tts-1';
    if (httpVoiceEl) httpVoiceEl.value = tts.custom_http_voice || 'default';
    if (httpKeyEl) {
      httpKeyEl.value = tts.custom_http_api_key || '';
      maskedSecrets['tts-http-api-key'] = tts.custom_http_api_key || '';
    }
    document.getElementById('tts-reward-name').value = tts.reward_name || 'TTS';
    if (tts.voice) setSelectWithFallback(document.getElementById('tts-voice'), tts.voice);
    const spVal = tts.speed ? (String(tts.speed) === '1' ? '1.0' : String(tts.speed)) : '1.0';
    setSelectWithFallback(document.getElementById('tts-speed'), spVal, 'x');
    document.getElementById('tts-emotion').value = tts.emotion || 'neutral';
    const ttsVol = typeof tts.volume === 'number' ? Math.round(tts.volume * 100) : 80;
    document.getElementById('tts-volume').value = ttsVol;
    document.getElementById('tts-volume-val').textContent = ttsVol + '%';
    document.getElementById('tts-max-length').value = tts.max_length !== undefined ? tts.max_length : 200;
    const blInput = document.getElementById('tts-blacklist');
    if (blInput) {
      blInput.value = Array.isArray(tts.blacklist) ? tts.blacklist.join(', ') : '';
    }

    const vipContainer = document.getElementById('vip-voices-container');
    if (vipContainer) {
      vipContainer.innerHTML = '';
      const vip = tts.vip_voices || {};
      for (const [nick, voice] of Object.entries(vip)) {
        addVipVoiceRow(nick, voice);
      }
    }

    configLoaded = true;
    isDirty = false;
    if (saveBtn) saveBtn.disabled = false;
    showStatus('Настройки готовы');
  } catch (e) {
    configLoaded = false;
    if (saveBtn) saveBtn.disabled = true;
    setServerStatus(false);
    showStatus('Ошибка загрузки конфигурации, сохранение заблокировано');
    console.error('Config load failed:', e);
  }
}

// Return the field value only if config was hydrated AND the user actually modified it.
// If unchanged/untouched, return undefined so the server preserves the original secret.
function getSecretValue(inputId) {
  if (!configLoaded) return undefined;
  const el = document.getElementById(inputId);
  if (!el) return undefined;
  if (el.dataset.touched !== '1') return undefined;
  const val = el.value.trim();
  if (val === maskedSecrets[inputId]) return undefined;
  return val;
}

async function saveConfiguration() {
  if (!configLoaded) {
    showStatus('Сохранение заблокировано: конфигурация ещё не загружена');
    return;
  }
  if (isSaving) return;
  isSaving = true;
  const saveBtn = document.getElementById('btn-save-config');
  if (saveBtn) saveBtn.disabled = true;
  showStatus('Сохранение настроек...');
  const soundTypes = ['donate', 'sub', 'resub', 'gift', 'raid', 'cheer', 'follow', 'default'];
  const soundMapping = {};
  soundTypes.forEach(t => {
    const sel = document.getElementById(`snd-${t}`);
    if (sel && sel.value) soundMapping[t] = sel.value;
  });

  const parseIntOr = (val, fallback) => {
    const n = parseInt(val, 10);
    return Number.isFinite(n) ? n : fallback;
  };
  const parseFloatOr = (val, fallback) => {
    const n = parseFloat(val);
    return Number.isFinite(n) ? n : fallback;
  };
  const mediaIgnoreEl = document.getElementById('media-ignore');
  const mediaIgnoreRaw = mediaIgnoreEl ? mediaIgnoreEl.value : 'firefox';

  const payload = {
    server: {
      host: configData.server?.host || '127.0.0.1',
      port: configData.server?.port || 8787
    },
    twitch_chat: {
      enabled: modules.chat,
      channel: document.getElementById('chat-channel').value.trim(),
      seven_tv_source: document.getElementById('chat-7tv-source').value,
      seven_tv_mirror: document.getElementById('chat-7tv-mirror').value.trim(),
      fade_seconds: Math.max(0, parseIntOr(document.getElementById('chat-fade-seconds')?.value, 45))
    },
    twitch: {
      enabled: modules.twitch,
      client_id: document.getElementById('twitch-client-id').value.trim(),
      include_follows: document.getElementById('twitch-follows').checked,
      redirect_url: configData.twitch?.redirect_url || 'http://localhost:3000'
    },
    donationalerts: {
      enabled: modules.da,
      client_id: document.getElementById('da-client-id').value.trim(),
    },
    donatex: {
      enabled: modules.dx,
    },
    goal: {
      enabled: modules.goal,
      title: document.getElementById('goal-title').value.trim() || 'Сбор на цель',
      currency: document.getElementById('goal-currency').value.trim() || 'RUB',
      ...(goalCurrentEdited
        ? { current: Math.max(0, parseFloatOr(document.getElementById('goal-current').value, 0)) }
        : {}),
      target: Math.max(0.01, parseFloatOr(document.getElementById('goal-target').value, 10000))
    },
    transitions: {
      enabled: modules.transitions,
      effect: document.getElementById('transitions-effect')?.value || 'doom-melt',
      duration_ms: Math.max(1, parseIntOr(document.getElementById('transitions-duration')?.value, 600))
    },
    media: {
      enabled: modules.media,
      player: document.getElementById('media-player')?.value.trim() || 'auto',
      auto_pause: document.getElementById('media-auto-pause')?.checked ?? true,
      show_lyrics: document.getElementById('media-show-lyrics')?.checked ?? true,
      ignore: mediaIgnoreRaw.split(',').map(s => s.trim()).filter(Boolean),
      youtube_domain: document.getElementById('media-youtube-domain')?.value || 'youtube-nocookie.com'
    },
    network: {
      transport: document.getElementById('network-transport')?.value || 'auto',
      proxy_url: document.getElementById('network-proxy-url')?.value.trim() || '',
      force_ipv4: document.getElementById('network-force-ipv4')?.checked ?? true,
      playback_mode: document.getElementById('network-playback-mode')?.value || 'auto'
    },
    sounds: {
      mapping: soundMapping,
      masterVolume: Math.max(0, Math.min(100, parseIntOr(document.getElementById('alerts-volume').value, 70))) / 100
    },
    appearance: {
      theme: document.getElementById('appearance-theme')?.value || 'glacial-harmony'
    },
    ending: {
      message: document.getElementById('ending-message')?.value.trim() || 'thanks for watching',
      next_stream: document.getElementById('ending-next')?.value.trim() || '',
      twitch: document.getElementById('ending-twitch')?.value.trim() || '',
      discord: document.getElementById('ending-discord')?.value.trim() || ''
    }
  };

  // Collect VIP voices
  const vipVoices = {};
  document.querySelectorAll('#vip-voices-container .vip-voice-row').forEach(row => {
    const nick = row.querySelector('.vip-nick-input')?.value.trim();
    const voice = row.querySelector('.vip-voice-select')?.value;
    if (nick && voice) {
      vipVoices[nick] = voice;
    }
  });

  payload.tts = {
    mode: modules.tts ? document.getElementById('tts-mode').value : 'off',
    provider: document.getElementById('tts-provider')?.value || 'yandex',
    local_engine: document.getElementById('tts-local-engine')?.value || 'sherpa',
    local_voice: document.getElementById('tts-local-voice')?.value || 'ru_dmitri',
    local_threads: Math.max(1, Math.min(8, parseIntOr(document.getElementById('tts-local-threads')?.value, 2))),
    custom_http_url: document.getElementById('tts-http-url')?.value.trim() || '',
    custom_http_model: document.getElementById('tts-http-model')?.value.trim() || 'tts-1',
    custom_http_voice: document.getElementById('tts-http-voice')?.value.trim() || 'default',
    voice: document.getElementById('tts-voice').value,
    speed: document.getElementById('tts-speed').value,
    emotion: document.getElementById('tts-emotion').value,
    volume: Math.max(0, Math.min(100, parseIntOr(document.getElementById('tts-volume').value, 80))) / 100,
    max_length: Math.max(1, parseIntOr(document.getElementById('tts-max-length').value, 200)),
    reward_name: document.getElementById('tts-reward-name').value.trim() || 'TTS',
    vip_voices: vipVoices,
    blacklist: (document.getElementById('tts-blacklist')?.value || '').split(',').map(s => s.trim()).filter(Boolean),
  };
  const ttsHttpKey = getSecretValue('tts-http-api-key');
  if (ttsHttpKey !== undefined) payload.tts.custom_http_api_key = ttsHttpKey;
  // auth_token is intentionally never returned by the server; omission preserves it.
  if (configData.tts?.random_pool) payload.tts.random_pool = configData.tts.random_pool;

  // Only include secrets that were actually changed by the user
  const twSecret = getSecretValue('twitch-client-secret');
  if (twSecret !== undefined) payload.twitch.client_secret = twSecret;

  const daSecret = getSecretValue('da-client-secret');
  if (daSecret !== undefined) payload.donationalerts.client_secret = daSecret;

  const daToken = getSecretValue('da-access-token');
  if (daToken !== undefined) payload.donationalerts.access_token = daToken;

  const dxToken = getSecretValue('dx-token');
  if (dxToken !== undefined) {
    payload.donatex.token = dxToken;
    payload.donatex.api_key = '';
  }

  try {
    const { ok, data } = await SystemAPI.requestJson(`${API_BASE}/api/config`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    if (ok && data.ok) {
      await loadConfig();
      showStatus('Настройки сохранены и применены');
    } else {
      showStatus(`Ошибка сохранения: ${data.error || 'неизвестно'}`);
    }
  } catch (e) {
    showStatus('Ошибка сети при сохранении');
    console.error('Save failed:', e);
  } finally {
    isSaving = false;
    if (saveBtn && configLoaded) saveBtn.disabled = false;
  }
}

SECRET_INPUT_IDS.forEach(id => {
  document.getElementById(id)?.addEventListener('input', (e) => {
    e.currentTarget.dataset.touched = '1';
    isDirty = true;
  });
});

document.getElementById('goal-current')?.addEventListener('input', () => {
  goalCurrentEdited = true;
  isDirty = true;
});

document.querySelector('.settings-page')?.addEventListener('input', () => {
  if (configLoaded) isDirty = true;
});
document.querySelector('.settings-page')?.addEventListener('change', () => {
  if (configLoaded) isDirty = true;
});
window.addEventListener('beforeunload', (e) => {
  if (isDirty) {
    e.preventDefault();
    e.returnValue = '';
  }
});

document.getElementById('appearance-theme')?.addEventListener('change', (e) => {
  applyThemeUI(e.target.value);
});

// Transitions: sync hint with duration input
document.getElementById('transitions-duration')?.addEventListener('input', (e) => {
  const hint = document.getElementById('transitions-dur-hint');
  if (hint) hint.textContent = e.target.value || '600';
});

function openTransitionsPreview() {
  const url = `${API_BASE}/src/transitions/preview.html`;
  if (navigator.clipboard) {
    navigator.clipboard.writeText(url)
      .then(() => showStatus(`URL превью скопирован: ${url}`))
      .catch(() => {});
  }
  window.open(url, '_blank', 'noopener,noreferrer');
}

async function regenerateTransitions() {
  const btn = document.getElementById('btn-transitions-regen');
  const statusEl = document.getElementById('transitions-regen-status');
  if (btn) btn.disabled = true;
  if (statusEl) {
    statusEl.textContent = 'Пересборка .mp4 через ffmpeg...';
    statusEl.className = 'test-status-line is-pending';
  }
  try {
    const { ok, status, data } = await SystemAPI.requestJson(`${API_BASE}/api/transitions/regenerate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ effect: 'all' }),
    });
    if (ok && data.ok) {
      const count = Array.isArray(data.generated) ? data.generated.length : 0;
      if (statusEl) {
        statusEl.textContent = `Пересобрано масок: ${count}`;
        statusEl.className = 'test-status-line is-success';
      }
      showStatus(`Пересобрано масок: ${count}`);
    } else {
      throw new Error(data.error || `HTTP ${status}`);
    }
  } catch (err) {
    if (statusEl) {
      statusEl.textContent = `Ошибка: ${err.message}`;
      statusEl.className = 'test-status-line is-error';
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

function copyMediaOverlayUrl(variant) {
  let rawUrl = `${API_BASE}/src/overlays/now-playing.html?variant=${encodeURIComponent(variant)}&fit=1`;
  if (variant === 'starting-soon' || variant === 'compact') {
    rawUrl += '&pos=top-left';
  } else {
    rawUrl += '&pos=bottom-left';
  }
  const url = SystemAPI.withKey(rawUrl);
  if (navigator.clipboard) {
    navigator.clipboard.writeText(url)
      .then(() => showStatus(`URL оверлея скопирован: ${url}`))
      .catch(() => prompt('Скопируйте URL оверлея:', url));
  } else {
    prompt('Скопируйте URL оверлея:', url);
  }
}

async function detectLocalProxiesUI() {
  const out = document.getElementById('network-diag-output');
  const proxyInput = document.getElementById('network-proxy-url');
  if (out) {
    out.style.display = 'block';
    out.textContent = 'Сканирование локальных прокси (10808, 10809, 2080, 12334, 7890, 1080)...';
  }
  try {
    const res = await SystemAPI.fetch(`${API_BASE}/api/network/proxies`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    if (!out) return;
    out.textContent = '';

    const proxies = Array.isArray(data.detected_proxies) ? data.detected_proxies : [];
    const dpiTools = Array.isArray(data.system_dpi_bypass?.tools) ? data.system_dpi_bypass.tools : [];

    const header = document.createElement('div');
    header.style.marginBottom = '6px';
    header.style.color = 'var(--color-text)';
    header.textContent = proxies.length
      ? `Найдено локальных прокси: ${proxies.length}`
      : 'Активные локальные прокси на 127.0.0.1 не обнаружены.';
    out.appendChild(header);

    proxies.forEach(p => {
      const row = document.createElement('div');
      row.style.cssText = 'display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-top: 4px;';
      const label = document.createElement('span');
      label.textContent = `> ${p.label} — ${p.url}`;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn-action';
      btn.style.cssText = 'padding: 2px 8px; font-size: 10px;';
      btn.textContent = 'Выбрать';
      btn.onclick = () => {
        if (proxyInput) proxyInput.value = p.url;
        showStatus(`Прокси ${p.url} подставлен, нажмите «Сохранить настройки»`);
      };
      row.appendChild(label);
      row.appendChild(btn);
      out.appendChild(row);
    });

    if (dpiTools.length) {
      const dpiRow = document.createElement('div');
      dpiRow.style.cssText = 'margin-top: 6px; color: var(--vk-success);';
      dpiRow.textContent = `Обнаружен системный обход DPI: ${dpiTools.join(', ')}`;
      out.appendChild(dpiRow);
    }
  } catch (err) {
    if (out) out.textContent = `Ошибка сканирования: ${err.message}`;
  }
}

async function runYouTubeDiagnostic() {
  const btn = document.getElementById('btn-yt-diagnose');
  const out = document.getElementById('network-diag-output');
  const proxyUrl = document.getElementById('network-proxy-url')?.value.trim() || '';
  const forceIpv4 = document.getElementById('network-force-ipv4')?.checked ?? true;
  if (btn) btn.disabled = true;
  if (out) {
    out.style.display = 'block';
    out.textContent = 'Выполняется проверка YouTube (Direct, TLS-Split, Local Proxy)...';
  }
  try {
    const res = await SystemAPI.fetch(`${API_BASE}/api/network/diagnose`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ proxy_url: proxyUrl, force_ipv4: forceIpv4 })
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    if (!out) return;
    out.textContent = '';

    const steps = Array.isArray(data.steps) ? data.steps : [];
    steps.forEach(step => {
      const line = document.createElement('div');
      line.style.marginBottom = '3px';
      line.style.color = step.ok ? 'var(--color-accent)' : 'var(--color-muted)';
      const icon = step.ok ? 'OK' : 'ERR';
      const ms = step.latency_ms ? ` (${step.latency_ms} мс)` : '';
      line.textContent = `[${icon}] ${step.label}: ${step.detail}${ms}`;
      out.appendChild(line);
    });

    const summary = document.createElement('div');
    summary.style.cssText = 'margin-top: 8px; padding-top: 6px; border-top: 1px solid var(--vk-seam, var(--color-border-faint)); color: var(--color-text);';
    summary.textContent = data.summary || '';
    out.appendChild(summary);

    const meta = document.createElement('div');
    meta.style.cssText = 'margin-top: 4px; font-size: 11px; color: var(--color-muted);';
    const dpiTools = Array.isArray(data.system_dpi_bypass?.tools) ? data.system_dpi_bypass.tools : [];
    meta.textContent = `yt-dlp: ${data.yt_dlp_available ? 'установлен' : 'не найден (будет использован iframe)'}`
      + (dpiTools.length ? ` · Системный обход: ${dpiTools.join(', ')}` : '');
    out.appendChild(meta);

    if (data.recommended_mode) {
      const applyBtn = document.createElement('button');
      applyBtn.type = 'button';
      applyBtn.className = 'btn-action';
      applyBtn.style.cssText = 'margin-top: 8px; font-size: 11px;';
      applyBtn.textContent = `Применить режим: ${data.recommended_mode}`;
      applyBtn.onclick = () => {
        const trSel = document.getElementById('network-transport');
        if (trSel) trSel.value = data.recommended_mode;
        if (data.recommended_proxy_url) {
          const pIn = document.getElementById('network-proxy-url');
          if (pIn) pIn.value = data.recommended_proxy_url;
        }
        showStatus('Режим подставлен, нажмите «Сохранить настройки»');
      };
      out.appendChild(applyBtn);
    }
  } catch (err) {
    if (out) out.textContent = `Ошибка диагностики: ${err.message}`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

loadConfig();

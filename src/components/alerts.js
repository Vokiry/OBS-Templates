const SPIN_FRAMES = ['|', '/', '-', '\\'];
const TYPE_INTERVAL_MS = 24;
const SPIN_INTERVAL_MS = 90;
const BAR_WIDTH = 12;
const BAR_FILLED = '#';
const BAR_EMPTY = '-';
const EXIT_FALLBACK_MS = 600;
const NEXT_DELAY_MS = 150;

const DEFAULT_SOUNDS = {
  donate: { file: '../sounds/donate.wav', volume: 0.8 },
  sub: { file: '../sounds/sub.wav', volume: 0.7 },
  resub: { file: '../sounds/sub.wav', volume: 0.7 },
  gift: { file: '../sounds/sub.wav', volume: 0.7 },
  raid: { file: '../sounds/raid.wav', volume: 0.9 },
  cheer: { file: '../sounds/cheer.wav', volume: 0.6 },
  follow: { file: '../sounds/follow.wav', volume: 0.5 },
  default: { file: '../sounds/default.wav', volume: 0.7 },
};

function readHoldMs() {
  const raw = getComputedStyle(document.documentElement).getPropertyValue('--alert-duration');
  const parsed = parseFloat(raw);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 4200;
}

class AlertQueue {
  constructor(container, opts = {}) {
    this.container = container;
    this.maxVisible = opts.maxVisible ?? 3;
    this.holdMs = opts.holdMs ?? readHoldMs();
    this.sfx = opts.sfx ?? true;
    this.masterVolume = typeof opts.volume === 'number' ? Math.max(0, Math.min(1, opts.volume)) : 0.7;
    this.soundMap = { ...DEFAULT_SOUNDS, ...(opts.sounds || {}) };
    this.reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    this.queue = [];
    this.activeAlerts = [];
    this.activeCount = 0;
    this.loadSoundConfig();
  }

  async loadSoundConfig() {
    try {
      const fetchFn = window.SystemAPI ? window.SystemAPI.fetch : fetch;
      const resp = await fetchFn('../sounds/sounds.json?t=' + Date.now(), { cache: 'no-store' });
      if (resp.ok) {
        const data = await resp.json();
        this.updateSoundConfig(data);
      }
    } catch (e) {}
  }

  updateSoundConfig(data) {
    if (!data) return;
    if (typeof data.masterVolume === 'number') {
      this.masterVolume = data.masterVolume;
    }
    if (data.sounds) {
      this.soundMap = { ...this.soundMap, ...data.sounds };
    }
  }

  resolveKind(event) {
    if (event.kind) return event.kind.toLowerCase();
    const t = (event.title || '').toLowerCase();
    if (t.includes('resub')) return 'resub';
    if (t.includes('gift')) return 'gift';
    if (t.includes('sub')) return 'sub';
    if (t.includes('raid')) return 'raid';
    if (t.includes('cheer') || t.includes('bit')) return 'cheer';
    if (t.includes('donat')) return 'donate';
    if (t.includes('follow')) return 'follow';
    return 'default';
  }

  playSound(kind, audios = null) {
    if (!this.sfx || this.masterVolume <= 0) return null;
    const soundConfig = this.soundMap[kind] || this.soundMap.default;
    if (!soundConfig || !soundConfig.file) return null;
    try {
      const audio = new Audio(soundConfig.file);
      const vol = (soundConfig.volume ?? 0.8) * this.masterVolume;
      audio.volume = Math.max(0, Math.min(1, vol));
      if (Array.isArray(audios)) audios.push(audio);
      audio.play().catch(e => console.warn('[SYSTEM alerts] audio play failed:', soundConfig.file, e));
      return audio;
    } catch (e) {
      return null;
    }
  }

  enqueue(event) {
    this.queue.push(event);
    this.next();
  }

  next() {
    if (!this.queue.length || this.activeCount >= this.maxVisible) return;
    this.show(this.queue.shift());
  }

  show(event) {
    this.activeCount += 1;
    const kind = this.resolveKind(event);
    const timers = [];
    const audios = [];
    if (!event.dnd) {
      timers.push(setTimeout(() => this.playSound(kind, audios), 50));
    }

    const el = document.createElement('div');
    el.className = `alert alert--${kind}`;
    if (kind === 'donate') {
      el.classList.add('alert--donation');
    }

    const title = document.createElement('span');
    title.className = 'alert__title';
    const spinner = document.createElement('span');
    spinner.className = 'alert__spinner';
    const titleText = document.createElement('span');
    titleText.textContent = ' ';
    const cursor = document.createElement('span');
    cursor.className = 'alert__cursor';
    cursor.textContent = '_';
    title.append(spinner, titleText, cursor);

    const body = document.createElement('span');
    body.className = 'alert__body';
    body.textContent = event.body;

    const progress = document.createElement('span');
    progress.className = 'alert__progress';

    if (event.message) {
      const msgEl = document.createElement('div');
      msgEl.className = 'alert__message';
      msgEl.textContent = event.message;
      el.append(title, body, msgEl);
    } else {
      el.append(title, body);
    }

    if (event.voiceUrl) {
      const voiceBadge = document.createElement('span');
      voiceBadge.className = 'alert__voice-badge';
      el.append(voiceBadge);
    }

    if (event.aiResponse) {
      const aiEl = document.createElement('div');
      aiEl.className = 'alert__ai';
      const aiLabel = document.createElement('span');
      aiLabel.className = 'alert__ai-label';
      aiLabel.textContent = '[ ai // response ]:';
      aiEl.append(aiLabel, document.createTextNode(' ' + event.aiResponse));
      el.append(aiEl);
    }

    el.append(progress);

    // Dynamic voice & AI audio handling
    let voiceAudio = null;
    let aiAudio = null;
    let activeHoldMs = this.holdMs;
    let dismissTimeout = null;

    const scheduleDismiss = (ms) => {
      if (dismissTimeout) clearTimeout(dismissTimeout);
      dismissTimeout = setTimeout(() => this.dismiss(el, timers, audios), ms);
      timers.push(dismissTimeout);
    };

    if (event.voiceUrl && this.masterVolume > 0) {
      try {
        voiceAudio = new Audio(event.voiceUrl);
        voiceAudio.volume = Math.min(1, Math.max(0, this.masterVolume * 0.95));
        audios.push(voiceAudio);

        voiceAudio.onloadedmetadata = () => {
          if (el.dataset.dismissed === '1') return;
          if (voiceAudio.duration && isFinite(voiceAudio.duration)) {
            const neededMs = Math.round(voiceAudio.duration * 1000) + 1200;
            if (neededMs > activeHoldMs) {
              activeHoldMs = neededMs;
              scheduleDismiss(activeHoldMs);
            }
          }
        };

        // Start voice after initial alert sound (450ms)
        timers.push(setTimeout(() => {
          if (el.dataset.dismissed !== '1') {
            voiceAudio.play().catch(() => {});
          }
        }, 450));

        voiceAudio.onended = () => {
          if (el.dataset.dismissed === '1') return;
          if (aiAudio) {
            aiAudio.play().catch(() => {});
          } else {
            scheduleDismiss(800);
          }
        };

        voiceAudio.onerror = () => {
          if (el.dataset.dismissed === '1') return;
          scheduleDismiss(this.holdMs);
        };
      } catch (e) {}
    }

    if (event.aiVoiceUrl && this.masterVolume > 0) {
      try {
        aiAudio = new Audio(event.aiVoiceUrl);
        aiAudio.volume = Math.min(1, Math.max(0, this.masterVolume * 0.95));
        audios.push(aiAudio);

        aiAudio.onloadedmetadata = () => {
          if (el.dataset.dismissed === '1') return;
          if (aiAudio.duration && isFinite(aiAudio.duration)) {
            activeHoldMs += Math.round(aiAudio.duration * 1000);
            scheduleDismiss(activeHoldMs);
          }
        };

        aiAudio.onended = () => {
          if (el.dataset.dismissed === '1') return;
          scheduleDismiss(800);
        };
      } catch (e) {}
    }

    const safeTitle = String(event.title || '');
    // Pre-populate text to measure accurate targetHeight including progress bar and title
    titleText.textContent = ' ' + safeTitle;
    progress.textContent = this.bar(1);

    el.style.opacity = '0';
    this.container.prepend(el);

    el.style.height = 'auto';
    const targetHeight = el.offsetHeight;
    el.style.height = '0px';
    void el.offsetHeight;

    // Reset for typewriter animation
    titleText.textContent = ' ';

    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        el.style.height = targetHeight + 'px';
        el.style.opacity = '1';
      });
    });

    // Once opened, release fixed height to auto so text is never cut off
    timers.push(setTimeout(() => {
      if (el.dataset.dismissed !== '1' && el.style.height !== '0px') {
        el.style.height = 'auto';
      }
    }, 320));

    if (this.reducedMotion || safeTitle.length === 0) {
      spinner.replaceWith(this.doneMark());
      cursor.remove();
      titleText.textContent = ' ' + safeTitle;
    } else {
      let frame = 0;
      let typed = 0;
      const spinTimer = setInterval(() => {
        frame = (frame + 1) % SPIN_FRAMES.length;
        spinner.textContent = SPIN_FRAMES[frame];
      }, SPIN_INTERVAL_MS);
      timers.push(spinTimer);

      const typeTimer = setInterval(() => {
        typed += 1;
        titleText.textContent = ' ' + safeTitle.slice(0, typed);
        if (typed >= safeTitle.length) {
          clearInterval(spinTimer);
          clearInterval(typeTimer);
          spinner.replaceWith(this.doneMark());
          cursor.remove();
        }
      }, TYPE_INTERVAL_MS);
      timers.push(typeTimer);
    }

    if (this.reducedMotion) {
      progress.textContent = this.bar(0);
    } else {
      const start = performance.now();
      timers.push(setInterval(() => {
        const left = Math.max(0, 1 - (performance.now() - start) / activeHoldMs);
        progress.textContent = this.bar(left);
      }, 100));
    }

    scheduleDismiss(activeHoldMs);
    this.activeAlerts.push({ el, timers, audios });
  }

  skipCurrent() {
    if (this.activeAlerts.length > 0) {
      const target = this.activeAlerts[0];
      this.dismiss(target.el, target.timers, target.audios);
    }
  }

  doneMark() {
    const mark = document.createElement('span');
    mark.className = 'alert__done';
    mark.textContent = '>';
    return mark;
  }

  bar(fractionLeft) {
    const filled = Math.round(BAR_WIDTH * fractionLeft);
    return '[' + BAR_FILLED.repeat(filled) + BAR_EMPTY.repeat(BAR_WIDTH - filled) + ']';
  }

  dismiss(el, timers, audios = []) {
    if (!el || el.dataset.dismissed === '1') return;
    el.dataset.dismissed = '1';
    this.activeAlerts = this.activeAlerts.filter(a => a.el !== el);
    // clearTimeout works for both setTimeout and setInterval IDs (shared ID pool)
    timers.forEach(id => clearTimeout(id));
    if (Array.isArray(audios)) {
      audios.forEach(a => {
        if (!a) return;
        a.onended = null;
        a.onerror = null;
        a.onloadedmetadata = null;
        if (typeof a.pause === 'function') {
          try {
            a.pause();
            a.removeAttribute('src');
            a.load();
          } catch (e) {}
        }
      });
    }
    el.style.height = el.offsetHeight + 'px';
    void el.offsetHeight;
    requestAnimationFrame(() => {
      el.style.height = '0px';
      el.style.opacity = '0';
    });
    el.addEventListener('transitionend', () => el.remove(), { once: true });
    setTimeout(() => el.remove(), EXIT_FALLBACK_MS);
    this.activeCount = Math.max(0, this.activeCount - 1);
    setTimeout(() => this.next(), NEXT_DELAY_MS);
  }
}
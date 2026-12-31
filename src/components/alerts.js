(() => {
  const EXIT_FALLBACK_MS = 280;
  const NEXT_DELAY_MS = 120;
  const ALLOWED_KINDS = new Set(['donate', 'sub', 'resub', 'gift', 'raid', 'cheer', 'follow', 'default']);

  const TITLE_MAP = {
    'new donation': 'Новый донат',
    'donation': 'Новый донат',
    'new sub': 'Подписка',
    'sub': 'Подписка',
    'resub': 'Продление подписки',
    'gift sub': 'Подарочная подписка',
    'gift subs': 'Подарочные подписки',
    'raid': 'Рейд',
    'cheer': 'Чир',
    'new follow': 'Новый фолловер',
    'follow': 'Новый фолловер',
    'alert': 'Событие',
  };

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

  function isSafeHttpUrl(url) {
    return typeof url === 'string' && /^https?:\/\//i.test(url.trim());
  }

  function clamp01(val, fallback) {
    const num = Number(val);
    if (!Number.isFinite(num)) return fallback;
    return Math.max(0, Math.min(1, num));
  }

  function formatAlertTitle(rawTitle) {
    const clean = String(rawTitle || '').trim();
    if (!clean) return 'Событие';
    return TITLE_MAP[clean.toLowerCase()] || clean;
  }

  class AlertQueue {
    constructor(container, opts = {}) {
      this.container = container;
      const rawMax = Number(opts.maxVisible);
      this.maxVisible = Number.isFinite(rawMax) && rawMax > 0 ? Math.min(10, Math.floor(rawMax)) : 3;
      const rawHold = Number(opts.holdMs);
      this.holdMs = Number.isFinite(rawHold) && rawHold > 0 ? rawHold : readHoldMs();
      this.sfx = opts.sfx ?? true;
      this.hasExplicitVolume = typeof opts.volume === 'number' && Number.isFinite(opts.volume);
      this.masterVolume = this.hasExplicitVolume ? clamp01(opts.volume, 0.7) : 0.7;
      this.soundMap = { ...DEFAULT_SOUNDS, ...(opts.sounds || {}) };
      this.reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      this.queue = [];
      this.activeAlerts = [];
      this.activeCount = 0;
      if (!opts.deferSoundLoad) {
        this.loadSoundConfig();
      }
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
      if (!this.hasExplicitVolume && typeof data.masterVolume === 'number' && Number.isFinite(data.masterVolume)) {
        this.masterVolume = clamp01(data.masterVolume, this.masterVolume);
      }
      if (data.sounds && typeof data.sounds === 'object') {
        this.soundMap = { ...this.soundMap, ...data.sounds };
      }
    }

    resolveKind(event) {
      const rawKind = String(event.kind || '').trim().toLowerCase();
      if (ALLOWED_KINDS.has(rawKind)) return rawKind;
      if (rawKind === 'donation') return 'donate';
      const t = String(event.title || '').toLowerCase();
      if (t.includes('resub') || t.includes('продлен')) return 'resub';
      if (t.includes('gift') || t.includes('подар')) return 'gift';
      if (t.includes('sub') || t.includes('подпис')) return 'sub';
      if (t.includes('raid') || t.includes('рейд')) return 'raid';
      if (t.includes('cheer') || t.includes('bit') || t.includes('чир')) return 'cheer';
      if (t.includes('donat') || t.includes('донат')) return 'donate';
      if (t.includes('follow') || t.includes('фоллов')) return 'follow';
      return 'default';
    }

    enqueue(event) {
      this.queue.push(event);
      this.next();
    }

    next() {
      if (!this.queue.length || this.activeCount >= this.maxVisible) return;
      this.show(this.queue.shift());
    }

    _playAudioTrack(url, volume, audios, signal, onDuration) {
      return new Promise((resolve) => {
        if (signal.aborted || !url) {
          resolve(false);
          return;
        }
        let settled = false;
        let audio = null;
        const finish = (ok) => {
          if (settled) return;
          settled = true;
          signal.removeEventListener('abort', onAbort);
          if (audio) {
            audio.onended = null;
            audio.onerror = null;
            audio.onloadedmetadata = null;
          }
          resolve(ok);
        };
        const onAbort = () => {
          if (audio) {
            try {
              audio.pause();
              audio.removeAttribute('src');
              audio.load();
            } catch (e) {}
          }
          finish(false);
        };
        signal.addEventListener('abort', onAbort, { once: true });
        try {
          audio = new Audio(url);
          audio.volume = clamp01(volume, 0.7);
          audios.push(audio);
          audio.onloadedmetadata = () => {
            if (!signal.aborted && audio.duration && Number.isFinite(audio.duration) && onDuration) {
              onDuration(Math.round(audio.duration * 1000));
            }
          };
          audio.onended = () => finish(true);
          audio.onerror = () => finish(false);
          const playPromise = audio.play();
          if (playPromise && typeof playPromise.catch === 'function') {
            playPromise.catch((err) => {
              console.warn('[SYSTEM alerts] audio play failed:', url, err);
              finish(false);
            });
          }
        } catch (e) {
          finish(false);
        }
      });
    }

    show(event) {
      this.activeCount += 1;
      const kind = this.resolveKind(event);
      const isSticky = Boolean(event.sticky);
      const timers = [];
      const audios = [];
      const controller = new AbortController();

      const el = document.createElement('div');
      el.className = `alert alert--${kind}`;
      if (kind === 'donate') {
        el.classList.add('alert--donation');
      }

      const header = document.createElement('div');
      header.className = 'alert__header';
      const title = document.createElement('span');
      title.className = 'alert__title';
      title.textContent = formatAlertTitle(event.title);
      header.append(title);

      const voiceUrl = isSafeHttpUrl(event.voiceUrl) ? event.voiceUrl.trim() : '';
      const aiVoiceUrl = isSafeHttpUrl(event.aiVoiceUrl) ? event.aiVoiceUrl.trim() : '';
      if (voiceUrl) {
        const voiceBadge = document.createElement('span');
        voiceBadge.className = 'alert__voice-badge';
        voiceBadge.textContent = 'Голос';
        header.append(voiceBadge);
      }

      const body = document.createElement('span');
      body.className = 'alert__body';
      body.textContent = event.body || '';

      el.append(header, body);

      if (event.message) {
        const msgEl = document.createElement('div');
        msgEl.className = 'alert__message';
        msgEl.textContent = event.message;
        el.append(msgEl);
      }

      if (event.aiResponse) {
        const aiEl = document.createElement('div');
        aiEl.className = 'alert__ai';
        const aiLabel = document.createElement('span');
        aiLabel.className = 'alert__ai-label';
        aiLabel.textContent = 'Ответ';
        aiEl.append(aiLabel, document.createTextNode(event.aiResponse));
        el.append(aiEl);
      }

      const meter = document.createElement('div');
      meter.className = 'alert__meter';
      const meterFill = document.createElement('div');
      meterFill.className = 'alert__meter-fill';
      meter.append(meterFill);
      el.append(meter);

      let activeHoldMs = this.holdMs;
      let dismissTimeout = null;
      const start = performance.now();

      const startMeterTransition = (remainingMs) => {
        if (this.reducedMotion || isSticky) {
          meterFill.style.transition = 'none';
          meterFill.style.transform = isSticky ? 'scaleX(0.68)' : 'scaleX(0)';
          return;
        }
        const safeMs = Math.max(100, remainingMs);
        meterFill.style.transition = `transform ${safeMs}ms linear`;
        requestAnimationFrame(() => {
          meterFill.style.transform = 'scaleX(0)';
        });
      };

      const scheduleDismiss = (ms) => {
        if (isSticky || controller.signal.aborted) return;
        if (dismissTimeout) clearTimeout(dismissTimeout);
        dismissTimeout = setTimeout(() => this.dismiss(el, timers, audios, controller), ms);
        timers.push(dismissTimeout);
      };

      const extendHold = (neededTotalMs) => {
        if (isSticky) return;
        if (neededTotalMs > activeHoldMs) {
          activeHoldMs = neededTotalMs;
          const remaining = Math.max(800, activeHoldMs - (performance.now() - start));
          scheduleDismiss(remaining);
          startMeterTransition(remaining);
        }
      };

      // Unified sequential audio pipeline: SFX -> voiceUrl -> aiVoiceUrl
      const runAudioPipeline = async () => {
        if (isSticky || event.dnd || !this.sfx || this.masterVolume <= 0) return;
        const soundConfig = this.soundMap[kind] || this.soundMap.default;
        const hasVoice = Boolean(voiceUrl || aiVoiceUrl);

        if (soundConfig && soundConfig.file) {
          const sfxVol = clamp01(soundConfig.volume ?? 0.8, 0.8) * this.masterVolume;
          await this._playAudioTrack(soundConfig.file, sfxVol, audios, controller.signal, null);
        }
        if (controller.signal.aborted || !hasVoice) return;

        const voiceVol = clamp01(this.masterVolume * 0.95, 0.7);
        if (voiceUrl) {
          await this._playAudioTrack(
            voiceUrl,
            voiceVol,
            audios,
            controller.signal,
            (durMs) => extendHold((performance.now() - start) + durMs + 1200)
          );
        }
        if (controller.signal.aborted) return;

        if (aiVoiceUrl) {
          await this._playAudioTrack(
            aiVoiceUrl,
            voiceVol,
            audios,
            controller.signal,
            (durMs) => extendHold((performance.now() - start) + durMs + 1000)
          );
        }
        if (!controller.signal.aborted) {
          scheduleDismiss(800);
          startMeterTransition(800);
        }
      };

      if (!isSticky && !event.dnd && this.sfx && this.masterVolume > 0) {
        timers.push(setTimeout(() => { runAudioPipeline(); }, 50));
      }

      this.container.prepend(el);
      requestAnimationFrame(() => {
        el.classList.add('is-visible');
        startMeterTransition(activeHoldMs);
      });

      if (!isSticky) {
        scheduleDismiss(activeHoldMs);
      }
      this.activeAlerts.push({ el, timers, audios, controller });
    }

    skipCurrent() {
      if (this.activeAlerts.length > 0) {
        const target = this.activeAlerts[0];
        this.dismiss(target.el, target.timers, target.audios, target.controller);
      }
    }

    dismiss(el, timers, audios = [], controller = null) {
      if (!el || el.dataset.dismissed === '1') return;
      el.dataset.dismissed = '1';
      if (controller && !controller.signal.aborted) {
        controller.abort();
      }
      this.activeAlerts = this.activeAlerts.filter(a => a.el !== el);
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
      el.classList.remove('is-visible');
      el.classList.add('is-exiting');
      setTimeout(() => {
        el.remove();
      }, EXIT_FALLBACK_MS);
      this.activeCount = Math.max(0, this.activeCount - 1);
      setTimeout(() => this.next(), NEXT_DELAY_MS);
    }
  }

  window.AlertQueue = AlertQueue;
})();

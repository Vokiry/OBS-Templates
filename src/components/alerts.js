(() => {
  const SPIN_FRAMES = ['|', '/', '-', '\\'];
  const TYPE_INTERVAL_MS = 24;
  const SPIN_INTERVAL_MS = 90;
  const BAR_WIDTH = 12;
  const BAR_FILLED = '█';
  const BAR_EMPTY = '░';
  const EXIT_FALLBACK_MS = 600;
  const NEXT_DELAY_MS = 150;
  const ALLOWED_KINDS = new Set(['donate', 'sub', 'resub', 'gift', 'raid', 'cheer', 'follow', 'default']);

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
      if (t.includes('resub')) return 'resub';
      if (t.includes('gift')) return 'gift';
      if (t.includes('sub')) return 'sub';
      if (t.includes('raid')) return 'raid';
      if (t.includes('cheer') || t.includes('bit')) return 'cheer';
      if (t.includes('donat')) return 'donate';
      if (t.includes('follow')) return 'follow';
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
      const timers = [];
      const audios = [];
      const controller = new AbortController();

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

      const voiceUrl = isSafeHttpUrl(event.voiceUrl) ? event.voiceUrl.trim() : '';
      const aiVoiceUrl = isSafeHttpUrl(event.aiVoiceUrl) ? event.aiVoiceUrl.trim() : '';

      if (voiceUrl) {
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

      let activeHoldMs = this.holdMs;
      let dismissTimeout = null;
      const start = performance.now();

      const scheduleDismiss = (ms) => {
        if (controller.signal.aborted) return;
        if (dismissTimeout) clearTimeout(dismissTimeout);
        dismissTimeout = setTimeout(() => this.dismiss(el, timers, audios, controller), ms);
        timers.push(dismissTimeout);
      };

      const extendHold = (neededTotalMs) => {
        if (neededTotalMs > activeHoldMs) {
          activeHoldMs = neededTotalMs;
          const remaining = Math.max(800, activeHoldMs - (performance.now() - start));
          scheduleDismiss(remaining);
        }
      };

      // Unified sequential audio pipeline: SFX -> voiceUrl -> aiVoiceUrl
      const runAudioPipeline = async () => {
        if (event.dnd || !this.sfx || this.masterVolume <= 0) return;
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
        }
      };

      if (!event.dnd && this.sfx && this.masterVolume > 0) {
        timers.push(setTimeout(() => { runAudioPipeline(); }, 50));
      }

      const safeTitle = String(event.title || '');
      titleText.textContent = ' ' + safeTitle;
      progress.textContent = this.bar(1);

      el.style.opacity = '0';
      this.container.prepend(el);

      el.style.height = 'auto';
      const targetHeight = el.offsetHeight;
      el.style.height = '0px';
      void el.offsetHeight;

      titleText.textContent = ' ';

      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          el.style.height = targetHeight + 'px';
          el.style.opacity = '1';
        });
      });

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
        timers.push(setInterval(() => {
          const left = Math.max(0, 1 - (performance.now() - start) / activeHoldMs);
          progress.textContent = this.bar(left);
        }, 100));
      }

      scheduleDismiss(activeHoldMs);
      this.activeAlerts.push({ el, timers, audios, controller });
    }

    skipCurrent() {
      if (this.activeAlerts.length > 0) {
        const target = this.activeAlerts[0];
        this.dismiss(target.el, target.timers, target.audios, target.controller);
      }
    }

    doneMark() {
      const mark = document.createElement('span');
      mark.className = 'alert__done';
      mark.textContent = '>';
      return mark;
    }

    bar(fractionLeft) {
      const clamped = clamp01(fractionLeft, 0);
      const filled = Math.round(BAR_WIDTH * clamped);
      return '[' + BAR_FILLED.repeat(filled) + BAR_EMPTY.repeat(BAR_WIDTH - filled) + ']';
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
      el.style.height = el.offsetHeight + 'px';
      void el.offsetHeight;
      requestAnimationFrame(() => {
        el.style.height = '0px';
        el.style.opacity = '0';
      });
      const onEnd = (e) => {
        if (e.target === el && e.propertyName === 'height') {
          el.removeEventListener('transitionend', onEnd);
          el.remove();
        }
      };
      el.addEventListener('transitionend', onEnd);
      setTimeout(() => {
        el.removeEventListener('transitionend', onEnd);
        el.remove();
      }, EXIT_FALLBACK_MS);
      this.activeCount = Math.max(0, this.activeCount - 1);
      setTimeout(() => this.next(), NEXT_DELAY_MS);
    }
  }

  window.AlertQueue = AlertQueue;
})();

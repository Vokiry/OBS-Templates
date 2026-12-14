(() => {
  // 1. Positioning logic based on ?pos= and compact ?fit=1 URL parameters
  const params = new URLSearchParams(location.search);
  const pos = params.get('pos');
  const fit = params.get('fit') === '1' || params.get('fit') === 'true';
  const cleanPos = pos ? pos.trim().replace(/[^a-z0-9_-]/gi, '') : '';
  const overlay = document.querySelector('.overlay');
  if (overlay) {
    if (cleanPos) {
      overlay.className = overlay.className.replace(/\boverlay--\S+/g, '').trim();
      overlay.classList.add('overlay--' + cleanPos);
    } else if (!overlay.className.includes('overlay--')) {
      overlay.classList.add('overlay--top-left');
    }
    if (fit) {
      overlay.classList.add('overlay--fit');
    }
  }
  if (fit) {
    document.documentElement.classList.add('is-fit');
    if (document.body) document.body.classList.add('is-fit');
  }

  // 2. Anti-Freeze Repaint Trigger for OBS Browser (CEF OSR)
  // On Linux with software rendering, OBS CEF destroys GPU textures when an overlay is hidden.
  // To recreate the texture when returning to the scene, Chromium MUST generate a paint event.
  let canvas = null;
  let ctx = null;
  let toggle = false;
  let obsVisible = true;
  let keepaliveTimer = null;

  function ensureCanvas() {
    if (!canvas && document.body) {
      canvas = document.createElement('canvas');
      canvas.width = 1;
      canvas.height = 1;
      canvas.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:1px;opacity:0.01;pointer-events:none;z-index:-999;';
      canvas.setAttribute('aria-hidden', 'true');
      document.body.appendChild(canvas);
      ctx = canvas.getContext('2d');
    }
  }

  function touchCompositor() {
    ensureCanvas();
    if (ctx) {
      toggle = !toggle;
      ctx.clearRect(0, 0, 1, 1);
      ctx.fillStyle = toggle ? 'rgba(255,255,255,0.01)' : 'rgba(0,0,0,0.01)';
      ctx.fillRect(0, 0, 1, 1);
      if (canvas) {
        canvas.style.opacity = toggle ? '0.01' : '0.02';
      }
    }
  }

  function triggerWakeup() {
    if (!window.obsstudio) return;
    touchCompositor();
    let frame = 0;
    const burst = () => {
      touchCompositor();
      frame++;
      if (frame < 3) {
        requestAnimationFrame(burst);
      }
    };
    requestAnimationFrame(burst);
  }

  function syncObsKeepalive() {
    // Keep-alive pulse runs strictly inside OBS CEF and only while the source is visible.
    if (!window.obsstudio) return;
    if (obsVisible && !document.hidden) {
      if (keepaliveTimer === null) {
        keepaliveTimer = setInterval(() => {
          if (obsVisible && !document.hidden) touchCompositor();
        }, 2500);
      }
    } else if (keepaliveTimer !== null) {
      clearInterval(keepaliveTimer);
      keepaliveTimer = null;
    }
  }

  window.systemWakeup = triggerWakeup;

  // OBS Studio native callback (called directly by obs-browser C++ layer)
  function attachObsCallbacks() {
    if (window.obsstudio) {
      window.obsstudio.onVisibilityChange = function(visible) {
        obsVisible = Boolean(visible);
        syncObsKeepalive();
        if (obsVisible) triggerWakeup();
      };
      window.obsstudio.onActiveChange = function(active) {
        if (active) {
          obsVisible = true;
          syncObsKeepalive();
          triggerWakeup();
        }
      };
      syncObsKeepalive();
      triggerWakeup();
    }
  }

  attachObsCallbacks();

  // In case window.obsstudio is defined asynchronously by CEF
  let _obs = window.obsstudio;
  try {
    Object.defineProperty(window, 'obsstudio', {
      configurable: true,
      enumerable: true,
      get() { return _obs; },
      set(val) {
        _obs = val;
        attachObsCallbacks();
      }
    });
  } catch (e) {}

  // Native OBS Browser events
  window.addEventListener('obsSourceVisibleChanged', (e) => {
    if (e && e.detail && typeof e.detail.visible === 'boolean') {
      obsVisible = e.detail.visible;
      syncObsKeepalive();
      if (obsVisible) triggerWakeup();
    }
  });

  window.addEventListener('obsSourceActiveChanged', (e) => {
    if (e && e.detail && e.detail.active) {
      obsVisible = true;
      syncObsKeepalive();
      triggerWakeup();
    }
  });

  window.addEventListener('obsSceneChanged', () => {
    triggerWakeup();
  });

  // Standard web visibility events
  document.addEventListener('visibilitychange', () => {
    syncObsKeepalive();
    if (!document.hidden) {
      triggerWakeup();
    }
  });

  window.addEventListener('pageshow', triggerWakeup);
  window.addEventListener('focus', triggerWakeup);

  // Initial wake-up on load (OBS only)
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => {
      syncObsKeepalive();
      triggerWakeup();
    });
  } else {
    syncObsKeepalive();
    triggerWakeup();
  }

  // 3. Theme management (Catppuccin Mocha presets & Classic)
  function applyTheme(themeName) {
    if (!themeName) return;
    document.documentElement.dataset.theme = themeName;
    if (document.body) document.body.dataset.theme = themeName;
    try {
      localStorage.setItem('system_theme', themeName);
    } catch (e) {}
    window.dispatchEvent(new CustomEvent('systemThemeChanged', { detail: { theme: themeName } }));
  }

  // Pre-apply theme from URL parameter (?theme=...) or cached theme to prevent flash of unstyled content
  const themeParam = params.get('theme') || (() => {
    try { return localStorage.getItem('system_theme'); } catch(e) { return null; }
  })();
  if (themeParam) {
    applyTheme(themeParam);
  }

  window.systemApplyTheme = applyTheme;

  // 4. Unified WebSocket client (single JSON.parse, wss/ws aware, ?topics= filtering, SystemAPI key)
  function buildWsUrl(customUrl, topics) {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const baseUrl = customUrl || `${proto}//${location.host || '127.0.0.1:8787'}/events`;
    let urlStr = baseUrl;
    try {
      const u = new URL(baseUrl, location.href);
      if (Array.isArray(topics) && topics.length > 0 && !u.searchParams.has('topics')) {
        const unique = Array.from(new Set(['theme_update', ...topics].map(t => String(t).trim()).filter(Boolean)));
        u.searchParams.set('topics', unique.join(','));
      }
      urlStr = u.toString();
    } catch (e) {}
    if (window.SystemAPI && typeof window.SystemAPI.withKey === 'function') {
      try {
        urlStr = window.SystemAPI.withKey(urlStr);
      } catch (e) {}
    }
    return urlStr;
  }

  function connectWs(options = {}) {
    const wsParam = params.get('ws');
    if (wsParam === 'off' && !options.force) {
      return { getSocket: () => null, close: () => {} };
    }
    const customUrl = options.customUrl !== undefined
      ? options.customUrl
      : (wsParam && wsParam !== 'off' ? wsParam : null);
    const topics = Array.isArray(options.topics) ? options.topics : null;
    const url = buildWsUrl(customUrl, topics);
    const initialDelay = options.initialDelay || 1000;
    const maxDelay = options.maxDelay || 10000;
    let retryDelay = initialDelay;
    let socket = null;
    let retryTimer = null;
    let closed = false;

    const connect = () => {
      if (closed) return;
      socket = new WebSocket(url);
      socket.onopen = () => {
        retryDelay = initialDelay;
        if (typeof options.onOpen === 'function') {
          try { options.onOpen(socket); } catch (e) {}
        }
      };
      socket.onmessage = (event) => {
        let data;
        try {
          data = JSON.parse(event.data);
        } catch (e) {
          return;
        }
        if (!data || typeof data !== 'object') return;
        if (data.type === 'theme_update' && data.theme && !params.get('theme')) {
          applyTheme(data.theme);
        }
        if (typeof options.onMessage === 'function') {
          try {
            options.onMessage(data, socket);
          } catch (e) {
            console.warn('[SystemWS] onMessage error:', e);
          }
        }
      };
      socket.onclose = () => {
        const prev = socket;
        socket = null;
        if (typeof options.onClose === 'function') {
          try { options.onClose(prev); } catch (e) {}
        }
        if (!closed) {
          retryTimer = setTimeout(connect, retryDelay);
          retryDelay = Math.min(retryDelay * 2, maxDelay);
        }
      };
      socket.onerror = () => {
        try { if (socket) socket.close(); } catch (e) {}
      };
    };

    connect();
    return {
      getSocket: () => socket,
      close: () => {
        closed = true;
        if (retryTimer) {
          clearTimeout(retryTimer);
          retryTimer = null;
        }
        if (socket) {
          try { socket.close(); } catch (e) {}
          socket = null;
        }
      },
    };
  }

  window.SystemWS = {
    buildUrl: buildWsUrl,
    connect: connectWs,
  };
})();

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

  window.systemWakeup = triggerWakeup;

  // OBS Studio native callback (called directly by obs-browser C++ layer)
  function attachObsCallbacks() {
    if (window.obsstudio) {
      window.obsstudio.onVisibilityChange = function(visible) {
        if (visible) triggerWakeup();
      };
      window.obsstudio.onActiveChange = function(active) {
        if (active) triggerWakeup();
      };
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
    if (e && e.detail && e.detail.visible) {
      triggerWakeup();
    }
  });

  window.addEventListener('obsSourceActiveChanged', (e) => {
    if (e && e.detail && e.detail.active) {
      triggerWakeup();
    }
  });

  window.addEventListener('obsSceneChanged', () => {
    triggerWakeup();
  });

  // Standard web visibility events
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      triggerWakeup();
    }
  });

  window.addEventListener('pageshow', triggerWakeup);
  window.addEventListener('focus', triggerWakeup);

  // Keep-alive pulse (1 tick every 2.5s when visible) prevents Chromium OSR from deep-sleeping
  setInterval(() => {
    if (!document.hidden) touchCompositor();
  }, 2500);

  // Initial wake-up on load
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', triggerWakeup);
  } else {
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

  // Intercept WebSocket creation to automatically receive theme_update on all overlays
  try {
    const OriginalWebSocket = window.WebSocket;
    if (OriginalWebSocket) {
      window.WebSocket = function(...args) {
        const ws = new OriginalWebSocket(...args);
        ws.addEventListener('message', (event) => {
          try {
            const data = JSON.parse(event.data);
            if (data && data.type === 'theme_update' && data.theme) {
              if (!params.get('theme')) {
                applyTheme(data.theme);
              }
            }
          } catch (e) {}
        });
        return ws;
      };
      window.WebSocket.prototype = OriginalWebSocket.prototype;
      window.WebSocket.CONNECTING = OriginalWebSocket.CONNECTING;
      window.WebSocket.OPEN = OriginalWebSocket.OPEN;
      window.WebSocket.CLOSING = OriginalWebSocket.CLOSING;
      window.WebSocket.CLOSED = OriginalWebSocket.CLOSED;
    }
  } catch (e) {}
})();

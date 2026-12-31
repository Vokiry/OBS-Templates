/** Optional session-key support and safe fetch helpers for OBS-Templates UIs. */
(() => {
  const params = new URLSearchParams(location.search);
  const suppliedKey = params.get('key') || '';
  let apiKey = suppliedKey;
  try {
    if (suppliedKey) sessionStorage.setItem('system_api_key', suppliedKey);
    else apiKey = sessionStorage.getItem('system_api_key') || '';
  } catch (e) {}

  if (suppliedKey) {
    params.delete('key');
    const query = params.toString();
    history.replaceState(null, '', `${location.pathname}${query ? `?${query}` : ''}${location.hash}`);
  }

  function isSameOrigin(urlOrRequest) {
    try {
      const raw = typeof urlOrRequest === 'string'
        ? urlOrRequest
        : (urlOrRequest && typeof urlOrRequest.url === 'string' ? urlOrRequest.url : '');
      if (!raw) return false;
      const target = new URL(raw, location.href);
      const targetProto = target.protocol === 'ws:' ? 'http:' : (target.protocol === 'wss:' ? 'https:' : target.protocol);
      const locProto = location.protocol;
      const targetPort = target.port || (targetProto === 'https:' ? '443' : '80');
      const locPort = location.port || (locProto === 'https:' ? '443' : '80');
      return (
        targetProto === locProto &&
        target.hostname.toLowerCase() === location.hostname.toLowerCase() &&
        targetPort === locPort
      );
    } catch (e) {
      return false;
    }
  }

  function withKey(url) {
    if (!apiKey || !isSameOrigin(url)) return url;
    const target = new URL(url, location.href);
    target.searchParams.set('key', apiKey);
    return target.toString();
  }

  async function apiFetch(input, init = {}) {
    const baseHeaders = (input instanceof Request && !init.headers) ? input.headers : (init.headers || {});
    const headers = new Headers(baseHeaders);
    if (apiKey && isSameOrigin(input)) {
      headers.set('Authorization', `Bearer ${apiKey}`);
    }
    return fetch(input, { ...init, headers });
  }

  async function requestJson(input, init = {}) {
    const res = await apiFetch(input, init);
    const text = await res.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (e) {
        data = { error: text.slice(0, 200) };
      }
    }
    return { ok: res.ok, status: res.status, data: data || {} };
  }

  async function downloadFile(url, fallbackFilename) {
    const res = await apiFetch(url);
    if (!res.ok) {
      const errText = await res.text().catch(() => '');
      throw new Error(errText || `HTTP ${res.status}`);
    }
    const cd = res.headers.get('Content-Disposition') || '';
    const match = cd.match(/filename\*?=(?:UTF-8'')?["']?([^"';]+)["']?/i);
    const filename = match ? decodeURIComponent(match[1].trim()) : (fallbackFilename || 'download.bin');
    const blob = await res.blob();
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = objUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(objUrl), 2000);
    return filename;
  }

  window.SystemAPI = {
    key: apiKey,
    isSameOrigin,
    withKey,
    fetch: apiFetch,
    requestJson,
    downloadFile,
  };

  if (apiKey) {
    document.querySelectorAll('a[href]').forEach(link => {
      const href = link.getAttribute('href');
      if (
        href &&
        href.startsWith('/') &&
        !href.startsWith('//') &&
        !href.startsWith('/api/backup/export')
      ) {
        link.href = withKey(href);
      }
    });
  }
})();

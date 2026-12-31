/**
 * SYSTEM Broadcast Templates — Overlay Chat Widget
 * Supports IRC PRIVMSG, 7TV / Twitch global emotes, graphical badges,
 * rich media cards (Drisnya, Tenor, Giphy), polls, predictions, announcements, and channel rewards.
 */

(() => {
  const params = new URLSearchParams(location.search);
  const chatBody = document.querySelector('.chat__body');
  const maxMessages = parseInt(params.get('max'), 10) || 20;
  let hasLiveMessage = false;

  let cdnBase = 'https://cdn.7tv.app/emote';
  if (params.get('source') === 'mirror') {
    cdnBase = 'https://enhanced.jeetbot.cc/https://cdn.7tv.app/emote';
  }

  function get7TvEmoteUrl(id) {
    return `${cdnBase}/${id}/2x.webp`;
  }

  const SEED_IDS = {
    RainTime: '01FCY771D800007PQ2DF3GDTN6',
    catJAM: '01F00YT2CR0007E4VV006YKSK6',
    peepoHappy: '60ae3e542597b2219c9b46c6',
    OMEGALUL: '60abf171870d317bef23d399',
  };

  const TWITCH_GLOBALS = {
    Kappa: 'https://static-cdn.jtvnw.net/emoticons/v2/25/default/dark/2.0',
    LUL: 'https://static-cdn.jtvnw.net/emoticons/v2/425618/default/dark/2.0',
    PogChamp: 'https://static-cdn.jtvnw.net/emoticons/v2/305954156/default/dark/2.0',
    BibleThump: 'https://static-cdn.jtvnw.net/emoticons/v2/86/default/dark/2.0',
    Kreygasm: 'https://static-cdn.jtvnw.net/emoticons/v2/41/default/dark/2.0',
    VoHiYo: 'https://static-cdn.jtvnw.net/emoticons/v2/81274/default/dark/2.0',
    HeyGuys: 'https://static-cdn.jtvnw.net/emoticons/v2/30259/default/dark/2.0',
    WutFace: 'https://static-cdn.jtvnw.net/emoticons/v2/28087/default/dark/2.0',
    NotLikeThis: 'https://static-cdn.jtvnw.net/emoticons/v2/58765/default/dark/2.0',
    ResidentSleeper: 'https://static-cdn.jtvnw.net/emoticons/v2/245/default/dark/2.0',
  };

  const emotesMap = new Map(Object.entries(TWITCH_GLOBALS));
  function refreshSeedEmotes() {
    for (const [name, id] of Object.entries(SEED_IDS)) {
      const cur = emotesMap.get(name);
      if (!cur || cur.includes('7tv')) {
        emotesMap.set(name, get7TvEmoteUrl(id));
      }
    }
  }
  refreshSeedEmotes();

  const SEED_BADGES = {
    "broadcaster/1": "https://static-cdn.jtvnw.net/badges/v1/5527c58c-fb7d-422d-b71b-f309dcb85cc1/2",
    "moderator/1": "https://static-cdn.jtvnw.net/badges/v1/3267646d-33f0-4b17-b3df-f923a41db1d0/2",
    "vip/1": "https://static-cdn.jtvnw.net/badges/v1/b817aba4-fad8-49e2-b88a-7cc744dfa6ec/2",
    "subscriber/0": "https://static-cdn.jtvnw.net/badges/v1/5d9f2208-5dd8-11e7-8513-2ff4b9e6b4f5/2",
    "subscriber/1": "https://static-cdn.jtvnw.net/badges/v1/5d9f2208-5dd8-11e7-8513-2ff4b9e6b4f5/2",
    "partner/1": "https://static-cdn.jtvnw.net/badges/v1/d12a2e27-16f6-41d0-ab77-b780518f00a3/2",
    "turbo/1": "https://static-cdn.jtvnw.net/badges/v1/bd444ec6-8794-4c9f-8640-f759d9869422/2",
    "premium/1": "https://static-cdn.jtvnw.net/badges/v1/bbbe0db0-a598-423e-86d0-f9fb98ca1933/2",
    "sub-gifter/1": "https://static-cdn.jtvnw.net/badges/v1/f1d2543e-a1cf-41c1-be5a-2cb79f1c7d7e/2",
    "bits/1": "https://static-cdn.jtvnw.net/badges/v1/73b5c3fb-245e-4f5c-add5-bdae25160bdf/2",
    "artist-badge/1": "https://static-cdn.jtvnw.net/badges/v1/4300a897-d3c8-43e6-ac07-55e2d1eb97d1/2",
  };
  const badgesMap = new Map(Object.entries(SEED_BADGES));

  const chatEl = document.querySelector('.chat');
  if (params.get('width') && chatEl) {
    const w = parseInt(params.get('width'), 10);
    if (Number.isFinite(w) && w > 0) chatEl.style.width = w + 'px';
  }
  if (params.get('height') && chatEl) {
    const h = parseInt(params.get('height'), 10);
    if (Number.isFinite(h) && h > 0) chatEl.style.height = h + 'px';
  }
  const posParam = params.get('pos');
  if (posParam === 'main-right' && chatEl) {
    chatEl.classList.add('chat--main-sidebar');
  }
  const layout = params.get('layout');
  const isHalfLayout = layout === 'half';
  if (layout && chatEl) {
    chatEl.dataset.layout = layout;
    if (isHalfLayout) {
      chatEl.classList.add('chat--half');
      const headerTitle = document.querySelector('.chat__header-title');
      if (headerTitle) headerTitle.textContent = 'Чат до начала эфира';
    }
  }

  // Inactivity Auto-Fade (hides chat when idle, reveals on new message)
  // Starting Soon (isHalfLayout) is the pre-stream lobby and MUST NEVER FADE!
  const defaultFade = isHalfLayout ? 0 : 45;
  const fadeParam = params.get('fade');
  const hasExplicitFade = params.has('fade');
  const parsedFadeParam = fadeParam !== null ? parseInt(fadeParam, 10) : NaN;
  let fadeSeconds = isHalfLayout ? 0 : (fadeParam !== null
    ? (fadeParam === 'off' || fadeParam === '0' ? 0 : Math.max(5, Number.isFinite(parsedFadeParam) ? parsedFadeParam : defaultFade))
    : defaultFade);

  let idleTimer = null;

  function hasActivePinnedWidget() {
    return !!(document.getElementById('pinned-poll') || document.getElementById('pinned-pred'));
  }

  function setIdleVideosPaused(paused) {
    if (!chatBody) return;
    chatBody.querySelectorAll('video').forEach(video => {
      try {
        if (paused) video.pause();
        else video.play().catch(() => {});
      } catch (e) {}
    });
  }

  function resetIdleTimer() {
    if (idleTimer) {
      clearTimeout(idleTimer);
      idleTimer = null;
    }
    if (chatEl) {
      chatEl.classList.remove('is-idle');
      setIdleVideosPaused(false);
    }
    if (isHalfLayout || fadeSeconds <= 0) {
      return; // Pre-stream lobby or fade off never hides
    }
    if (fadeSeconds > 0 && chatEl && !hasActivePinnedWidget()) {
      idleTimer = setTimeout(() => {
        if (!hasActivePinnedWidget() && chatEl && !isHalfLayout) {
          chatEl.classList.add('is-idle');
          setIdleVideosPaused(true);
        }
      }, fadeSeconds * 1000);
    }
  }

  resetIdleTimer();
  window.addEventListener('pointermove', resetIdleTimer, { passive: true });

  const apiFetch = (url, init) => (window.SystemAPI ? window.SystemAPI.fetch(url, init) : fetch(url, init));
  const isOfflineMode = params.get('ws') === 'off';

  let hasLoadedTwitchBadges = false;
  let badgesLoadPromise = null;
  function loadTwitchBadges() {
    if (isOfflineMode) return Promise.resolve();
    if (badgesLoadPromise) return badgesLoadPromise;
    badgesLoadPromise = (async () => {
      try {
        const resp = await apiFetch('/api/twitch/badges');
        if (resp.ok) {
          const data = await resp.json();
          if (data && typeof data === 'object') {
            for (const [k, v] of Object.entries(data)) {
              if (typeof v === 'string') badgesMap.set(k, v);
            }
            hasLoadedTwitchBadges = true;
          }
        }
      } catch (e) {}
    })().finally(() => { badgesLoadPromise = null; });
    return badgesLoadPromise;
  }
  const initialBadgesReady = isOfflineMode ? Promise.resolve() : loadTwitchBadges();

  let hasLoadedGlobalEmotes = false;
  let emotesLoadPromise = null;
  function loadGlobalEmotes() {
    if (isOfflineMode) return Promise.resolve();
    if (emotesLoadPromise) return emotesLoadPromise;
    emotesLoadPromise = (async () => {
      try {
        const cfgResp = await apiFetch('/api/7tv/config');
        if (cfgResp.ok) {
          const cfg = await cfgResp.json();
          if (cfg.cdnBase && !params.get('source')) {
            cdnBase = cfg.cdnBase;
            refreshSeedEmotes();
          }
        }
      } catch (e) {}

      const urls = [
        '/api/7tv/global',
        'https://7tv.io/v3/emote-sets/global',
        'https://enhanced.jeetbot.cc/https://7tv.io/v3/emote-sets/global'
      ];
      for (const url of urls) {
        try {
          const resp = url.startsWith('/') ? await apiFetch(url) : await fetch(url);
          if (resp.ok) {
            const serverCdn = resp.headers.get('X-7TV-CDN-Base');
            if (serverCdn && !params.get('source')) cdnBase = serverCdn;
            const data = await resp.json();
            for (const emote of data.emotes || []) {
              if (emote.id && emote.name) {
                emotesMap.set(emote.name, get7TvEmoteUrl(emote.id));
              }
            }
            refreshSeedEmotes();
            hasLoadedGlobalEmotes = true;
            break;
          }
        } catch (e) {}
      }
    })().finally(() => { emotesLoadPromise = null; });
    return emotesLoadPromise;
  }
  const initialEmotesReady = isOfflineMode ? Promise.resolve() : loadGlobalEmotes();
  const initialAssetsReady = Promise.allSettled([initialBadgesReady, initialEmotesReady]);

  async function loadChannelEmotes(roomId) {
    if (!roomId || isOfflineMode) return;
    const urls = [
      `/api/7tv/channel/${encodeURIComponent(roomId)}`,
      `https://7tv.io/v3/users/twitch/${encodeURIComponent(roomId)}`,
      `https://enhanced.jeetbot.cc/https://7tv.io/v3/users/twitch/${encodeURIComponent(roomId)}`
    ];
    for (const url of urls) {
      try {
        const resp = url.startsWith('/') ? await apiFetch(url) : await fetch(url);
        if (resp.ok) {
          const data = await resp.json();
          for (const emote of (data.emote_set?.emotes || [])) {
            if (emote.id && emote.name) {
              emotesMap.set(emote.name, get7TvEmoteUrl(emote.id));
            }
          }
          break;
        }
      } catch (e) {}
    }
  }

  if (params.get('room') && !isOfflineMode) {
    loadChannelEmotes(params.get('room'));
  }

  // Media allowlist: JeetBot/PicDrisnya upload domains, Tenor, Giphy, Imgur
  const ALLOWED_MEDIA_REGEX = /(https?:\/\/(?:[a-zA-Z0-9-]+\.)*drisnya\.online\/[^\s]+|https?:\/\/(?:[a-zA-Z0-9-]+\.)*tenor\.com\/[^\s]+|https?:\/\/(?:[a-zA-Z0-9-]+\.)*giphy\.com\/[^\s]+|https?:\/\/(?:[a-zA-Z0-9-]+\.)*imgur\.com\/[^\s]+)/i;

  function extractMedia(text) {
    const match = text.match(ALLOWED_MEDIA_REGEX);
    if (!match) return { cleanText: text, mediaUrl: null };
    let mediaUrl = match[1].replace(/[.,!?;:)\"]+$/, "");
    const cleanText = text.replace(match[1], '').replace(/\s+/g, ' ').trim();
    return { cleanText, mediaUrl };
  }

  function isDrisnyaPostUrl(rawUrl) {
    try {
      const u = new URL(rawUrl);
      const host = u.hostname.toLowerCase();
      return (host === 'drisnya.online' || host.endsWith('.drisnya.online')) && u.pathname.startsWith('/post/');
    } catch (e) {
      return false;
    }
  }

  async function resolveMediaUrl(rawUrl) {
    if (!rawUrl) return null;
    if (isDrisnyaPostUrl(rawUrl) && !isOfflineMode) {
      try {
        const res = await apiFetch(`/api/resolve-media?url=${encodeURIComponent(rawUrl)}`);
        if (res.ok) {
          const data = await res.json();
          if (data.url && data.url !== rawUrl) return data.url;
        }
      } catch (e) {}
    }
    return rawUrl;
  }

  function releaseNodeMedia(node) {
    if (!node || typeof node.querySelectorAll !== 'function') return;
    node.querySelectorAll('video').forEach(video => {
      try {
        video.onerror = null;
        video.pause();
        video.removeAttribute('src');
        video.load();
      } catch (e) {}
    });
  }

  function clearChatBody() {
    if (!chatBody) return;
    releaseNodeMedia(chatBody);
    chatBody.innerHTML = '';
  }

  function restoreFallbackLink(mediaContainer, fallbackUrl) {
    mediaContainer.textContent = '';
    if (fallbackUrl && isSafeHttpUrl(fallbackUrl)) {
      const linkText = document.createElement('span');
      linkText.className = 'chat__text';
      linkText.textContent = fallbackUrl;
      mediaContainer.append(linkText);
      mediaContainer.classList.remove('chat__media--hidden');
    } else {
      mediaContainer.classList.add('chat__media--hidden');
    }
  }

  function populateMediaContainer(mediaContainer, mediaUrl, fallbackUrl = mediaUrl) {
    if (!mediaUrl || !isSafeHttpUrl(mediaUrl)) {
      restoreFallbackLink(mediaContainer, fallbackUrl);
      return;
    }
    const isVideo = /\.(mp4|webm)(\?[^\s]*)?$/i.test(mediaUrl);
    if (isVideo) {
      const video = document.createElement('video');
      video.src = mediaUrl;
      video.autoplay = true;
      video.loop = true;
      video.muted = true;
      video.playsInline = true;
      video.onerror = () => { restoreFallbackLink(mediaContainer, fallbackUrl); };
      mediaContainer.append(video);
    } else {
      const img = document.createElement('img');
      img.src = mediaUrl;
      img.alt = 'media';
      img.loading = 'lazy';
      img.referrerPolicy = 'no-referrer';
      img.onerror = () => { restoreFallbackLink(mediaContainer, fallbackUrl); };
      mediaContainer.append(img);
    }
    mediaContainer.classList.remove('chat__media--hidden');
  }

  function isSafeHttpUrl(url) {
    return typeof url === 'string' && /^https?:\/\//i.test(url);
  }

  function appendTextChunkWith7TV(fragment, chunk) {
    if (!chunk) return;
    const words = chunk.split(' ');
    for (let i = 0; i < words.length; i++) {
      if (i > 0) fragment.appendChild(document.createTextNode(' '));
      const w = words[i];
      const emoteUrl = w ? emotesMap.get(w) : null;
      if (emoteUrl && isSafeHttpUrl(emoteUrl)) {
        const img = document.createElement('img');
        img.className = 'chat__emote';
        img.src = emoteUrl;
        img.alt = w;
        img.title = w;
        fragment.appendChild(img);
      } else {
        fragment.appendChild(document.createTextNode(w));
      }
    }
  }

  function renderTextWithEmotes(text, twitchEmotes = []) {
    const fragment = document.createDocumentFragment();
    if (!text) return fragment;

    // 1. Slice text cleanly around valid, non-overlapping native Twitch emote ranges
    const validRanges = Array.isArray(twitchEmotes)
      ? twitchEmotes
          .filter(e => e && Number.isInteger(e.start) && Number.isInteger(e.end) && e.start >= 0 && e.end > e.start && e.end <= text.length && isSafeHttpUrl(e.url))
          .sort((a, b) => a.start - b.start)
      : [];

    let cursor = 0;
    for (const e of validRanges) {
      if (e.start < cursor) continue;
      if (e.start > cursor) {
        appendTextChunkWith7TV(fragment, text.slice(cursor, e.start));
      }
      const img = document.createElement('img');
      img.className = 'chat__emote';
      img.src = e.url;
      img.alt = text.slice(e.start, e.end) || 'emote';
      fragment.appendChild(img);
      cursor = e.end;
    }

    if (cursor < text.length) {
      appendTextChunkWith7TV(fragment, text.slice(cursor));
    }
    return fragment;
  }

  function addMessage(user, rawText, color, twitchEmotes = [], subtype = 'message', extra = {}) {
    if (!chatBody) return;
    if (!hasLiveMessage) {
      clearChatBody();
      hasLiveMessage = true;
    }

    const { cleanText, mediaUrl: rawMediaUrl } = extractMedia(rawText || '');

    const msg = document.createElement('div');
    msg.className = 'chat__msg';
    if (extra.msgId) msg.dataset.msgId = String(extra.msgId);
    if (user) msg.dataset.user = String(user).toLowerCase();
    if (!extra.skipAnimation) {
      msg.classList.add('chat__msg--animated');
    }

    if (subtype === 'message' && Array.isArray(extra.badges) && extra.badges.length > 0) {
      const badgeSets = new Set(extra.badges.map(b => b && b.set));
      if (badgeSets.has('broadcaster')) msg.classList.add('chat__msg--role-broadcaster');
      else if (badgeSets.has('moderator')) msg.classList.add('chat__msg--role-mod');
      else if (badgeSets.has('vip')) msg.classList.add('chat__msg--role-vip');
      else if (badgeSets.has('subscriber') || badgeSets.has('founder')) msg.classList.add('chat__msg--role-sub');
    }

    if (subtype === 'announcement') {
      msg.classList.add('chat__msg--announcement');
      const annColor = (extra.announcementColor || 'primary').toLowerCase();
      msg.dataset.color = annColor;

      const headerEl = document.createElement('div');
      headerEl.className = 'chat__announcement-header';
      headerEl.textContent = `Объявление · ${user}`;
      msg.append(headerEl);
    } else if (subtype === 'reward') {
      msg.classList.add('chat__msg--reward');

      const headerEl = document.createElement('div');
      headerEl.className = 'chat__reward-header';
      const costStr = extra.rewardCost ? ` · ${extra.rewardCost}` : '';
      const titleStr = extra.rewardTitle ? ` · ${extra.rewardTitle}` : '';
      headerEl.textContent = `Награда · ${user}${titleStr}${costStr}`;
      msg.append(headerEl);
    } else {
      const userEl = document.createElement('span');
      userEl.className = 'chat__user';

      // Render graphical Twitch badges
      if (extra.badges && extra.badges.length > 0) {
        const badgesEl = document.createElement('span');
        badgesEl.className = 'chat__badges';
        for (const b of extra.badges) {
          const badgeUrl = badgesMap.get(`${b.set}/${b.version}`)
            || badgesMap.get(`${b.set}/1`)
            || badgesMap.get(`${b.set}/0`);
          if (badgeUrl && isSafeHttpUrl(badgeUrl)) {
            const img = document.createElement('img');
            img.className = 'chat__badge';
            img.src = badgeUrl;
            img.alt = b.set;
            img.title = `${b.set} (${b.version})`;
            img.onerror = () => img.remove();
            badgesEl.append(img);
          }
        }
        if (badgesEl.childNodes.length > 0) {
          userEl.prepend(badgesEl);
        }
      }

      const nameNode = document.createTextNode(user);
      userEl.append(nameNode);
      if (color) userEl.style.color = color;
      msg.append(userEl);
    }

    const contentEl = document.createElement('div');
    contentEl.className = 'chat__content';

    if (cleanText || !rawMediaUrl) {
      const textEl = document.createElement('span');
      textEl.className = 'chat__text';
      textEl.appendChild(renderTextWithEmotes(cleanText || rawText, twitchEmotes));
      contentEl.append(textEl);
    }

    if (rawMediaUrl) {
      const mediaContainer = document.createElement('div');
      mediaContainer.className = 'chat__media';
      if (isDrisnyaPostUrl(rawMediaUrl)) {
        mediaContainer.classList.add('chat__media--hidden');
        resolveMediaUrl(rawMediaUrl).then(resolvedUrl => {
          if (!msg.isConnected) return;
          populateMediaContainer(mediaContainer, resolvedUrl, rawMediaUrl);
          if (chatBody) chatBody.scrollTop = chatBody.scrollHeight;
        });
      } else {
        populateMediaContainer(mediaContainer, rawMediaUrl, rawMediaUrl);
      }
      contentEl.append(mediaContainer);
    }

    msg.append(contentEl);
    chatBody.append(msg);

    while (chatBody.children.length > maxMessages) {
      const oldest = chatBody.firstElementChild;
      releaseNodeMedia(oldest);
      oldest.remove();
    }
    chatBody.scrollTop = chatBody.scrollHeight;
    resetIdleTimer();
  }

  const pinnedContainer = document.getElementById('chat-pinned');
  let pollTimerInterval = null;
  let pollDismissTimer = null;
  let predDismissTimer = null;

  function dismissPoll(delayMs = 6000) {
    if (pollTimerInterval) {
      clearInterval(pollTimerInterval);
      pollTimerInterval = null;
    }
    if (pollDismissTimer) clearTimeout(pollDismissTimer);
    pollDismissTimer = setTimeout(() => {
      const p = document.getElementById('pinned-poll');
      if (p) p.remove();
      resetIdleTimer();
    }, delayMs);
  }

  function highlightPollWinner(pollBox, choices) {
    if (!pollBox) return;
    const choicesContainer = pollBox.querySelector('.chat__poll-choices');
    if (!choicesContainer) return;

    if (choices && choices.length) {
      const maxVotes = Math.max(...choices.map(c => c.votes || 0));
      choicesContainer.querySelectorAll('.chat__poll-choice').forEach((el, idx) => {
        const ch = choices[idx];
        if (ch && (ch.votes || 0) === maxVotes && maxVotes > 0) {
          el.classList.add('is-winner');
        }
      });
    } else {
      let max = -1;
      let bestEl = null;
      choicesContainer.querySelectorAll('.chat__poll-choice').forEach(el => {
        const txt = el.querySelector('.chat__poll-choice-label span:last-child')?.textContent || '';
        const match = txt.match(/\((\d+)\)/);
        const val = match ? parseInt(match[1], 10) : 0;
        if (val > max) { max = val; bestEl = el; }
      });
      if (bestEl && max > 0) bestEl.classList.add('is-winner');
    }
  }

  function handlePollEvent(data) {
    if (!pinnedContainer) return;
    let pollBox = document.getElementById('pinned-poll');
    const pollStatus = String(data.status || '').toLowerCase();
    let endsTimestamp = data.endsAt ? new Date(data.endsAt).getTime() : 0;
    const isExpired = endsTimestamp > 0 && (endsTimestamp <= Date.now());

    if (data.action === 'end' || pollStatus === 'completed' || pollStatus === 'terminated' || isExpired) {
      if (!pollBox) return;
      highlightPollWinner(pollBox, data.choices);
      const timerEl = pollBox.querySelector('.chat__poll-timer');
      if (timerEl) timerEl.textContent = 'Завершён';
      dismissPoll(6000);
      return;
    }

    if (!pollBox) {
      pollBox = document.createElement('div');
      pollBox.id = 'pinned-poll';
      pollBox.className = 'chat__pinned-box chat__pinned-box--poll';
      pinnedContainer.prepend(pollBox);
    }
    resetIdleTimer();

    const totalVotes = data.totalVotes || (data.choices ? data.choices.reduce((a, b) => a + (b.votes || 0), 0) : 0);
    function formatTimer() {
      if (!endsTimestamp) return '';
      const diff = Math.max(0, Math.round((endsTimestamp - Date.now()) / 1000));
      const m = String(Math.floor(diff / 60)).padStart(2, '0');
      const s = String(diff % 60).padStart(2, '0');
      return `${m}:${s}`;
    }

    const choices = Array.isArray(data.choices) ? data.choices : [];
    const pollKey = String(data.id || '') + '|' + choices.map(c => c.id || c.title).join(',');
    let choicesContainer = pollBox.querySelector('.chat__poll-choices');
    if (pollBox.dataset.key !== pollKey || !choicesContainer) {
      pollBox.dataset.key = pollKey;
      pollBox.textContent = '';

      const header = document.createElement('div');
      header.className = 'chat__poll-header';
      const titleSpan = document.createElement('span');
      titleSpan.className = 'chat__poll-title';
      titleSpan.textContent = `Опрос · ${data.title || 'Голосование'}`;
      const timerSpan = document.createElement('span');
      timerSpan.className = 'chat__poll-timer';
      timerSpan.textContent = formatTimer();
      header.append(titleSpan, timerSpan);

      choicesContainer = document.createElement('div');
      choicesContainer.className = 'chat__poll-choices';
      choices.forEach((c, idx) => {
        const chDiv = document.createElement('div');
        chDiv.className = 'chat__poll-choice';
        const lbl = document.createElement('div');
        lbl.className = 'chat__poll-choice-label';
        const nameSpan = document.createElement('span');
        nameSpan.textContent = `${idx + 1}. ${c.title || ''}`;
        const statSpan = document.createElement('span');
        statSpan.className = 'chat__poll-choice-stat';
        lbl.append(nameSpan, statSpan);
        const bar = document.createElement('div');
        bar.className = 'chat__poll-bar';
        const fill = document.createElement('div');
        fill.className = 'chat__poll-bar-fill';
        bar.append(fill);
        chDiv.append(lbl, bar);
        choicesContainer.append(chDiv);
      });
      pollBox.append(header, choicesContainer);
    } else {
      const titleSpan = pollBox.querySelector('.chat__poll-title');
      if (titleSpan) titleSpan.textContent = `Опрос · ${data.title || 'Голосование'}`;
      const timerSpan = pollBox.querySelector('.chat__poll-timer');
      if (timerSpan) timerSpan.textContent = formatTimer();
    }

    const choiceEls = choicesContainer.querySelectorAll('.chat__poll-choice');
    choices.forEach((c, idx) => {
      const el = choiceEls[idx];
      if (!el) return;
      const rawPct = c.percent !== undefined ? Number(c.percent) : (totalVotes > 0 ? Math.round((Number(c.votes) || 0) / totalVotes * 100) : 0);
      const pct = Number.isFinite(rawPct) ? Math.max(0, Math.min(100, rawPct)) : 0;
      const votes = Number.isFinite(Number(c.votes)) ? Number(c.votes) : 0;
      const statSpan = el.querySelector('.chat__poll-choice-stat');
      if (statSpan) statSpan.textContent = `${pct}% (${votes})`;
      const fill = el.querySelector('.chat__poll-bar-fill');
      if (fill) fill.style.width = `${pct}%`;
    });

    if (pollTimerInterval) clearInterval(pollTimerInterval);
    if (endsTimestamp) {
      const checkPollTimer = () => {
        const curPoll = document.getElementById('pinned-poll');
        if (!curPoll) {
          clearInterval(pollTimerInterval);
          pollTimerInterval = null;
          return;
        }
        const remainingSec = Math.round((endsTimestamp - Date.now()) / 1000);
        const tEl = curPoll.querySelector('.chat__poll-timer');
        if (remainingSec <= 0) {
          if (tEl) tEl.textContent = 'Завершён';
          highlightPollWinner(curPoll, data.choices);
          dismissPoll(6000);
        } else {
          if (tEl) tEl.textContent = formatTimer();
        }
      };

      checkPollTimer();
      if (endsTimestamp > Date.now()) {
        pollTimerInterval = setInterval(checkPollTimer, 1000);
      }
    }
  }

  function dismissPrediction(delayMs = 6000) {
    if (predDismissTimer) clearTimeout(predDismissTimer);
    predDismissTimer = setTimeout(() => {
      const p = document.getElementById('pinned-pred');
      if (p) p.remove();
      resetIdleTimer();
    }, delayMs);
  }

  function handlePredictionEvent(data) {
    if (!pinnedContainer) return;
    let predBox = document.getElementById('pinned-pred');
    const statusStr = String(data.status || '').toLowerCase();

    function predStatusLabel(raw) {
      const map = { active: 'Идёт', locked: 'Закрыт', resolved: 'Завершён', canceled: 'Отменён' };
      return map[String(raw || '').toLowerCase()] || 'Идёт';
    }

    if (data.action === 'end' || statusStr === 'resolved' || statusStr === 'canceled') {
      if (!predBox) return;
      const statusEl = predBox.querySelector('.chat__pred-status');
      if (statusEl) statusEl.textContent = predStatusLabel(statusStr);
      
      if (data.winningOutcomeId) {
        predBox.querySelectorAll('.chat__pred-outcome').forEach(el => {
          if (el.dataset.id === String(data.winningOutcomeId)) el.classList.add('is-winner');
        });
      }

      dismissPrediction(6000);
      return;
    }

    if (!predBox) {
      predBox = document.createElement('div');
      predBox.id = 'pinned-pred';
      predBox.className = 'chat__pinned-box chat__pinned-box--prediction';
      pinnedContainer.prepend(predBox);
    }
    resetIdleTimer();

    const totalPoints = data.totalPoints || (data.outcomes ? data.outcomes.reduce((a, b) => a + (b.points || 0), 0) : 0);
    const outcomes = Array.isArray(data.outcomes) ? data.outcomes : [];
    const predKey = String(data.id || '') + '|' + outcomes.map(o => o.id || o.title).join(',');
    let outcomesContainer = predBox.querySelector('.chat__pred-outcomes');
    if (predBox.dataset.key !== predKey || !outcomesContainer) {
      predBox.dataset.key = predKey;
      predBox.textContent = '';

      const header = document.createElement('div');
      header.className = 'chat__pred-header';
      const titleSpan = document.createElement('span');
      titleSpan.className = 'chat__pred-title';
      titleSpan.textContent = `Прогноз · ${data.title || 'Ставка'}`;
      const statusSpan = document.createElement('span');
      statusSpan.className = 'chat__pred-status';
      statusSpan.textContent = predStatusLabel(data.status);
      header.append(titleSpan, statusSpan);

      outcomesContainer = document.createElement('div');
      outcomesContainer.className = 'chat__pred-outcomes';
      outcomes.forEach((o, idx) => {
        const rawColor = String(o.color || (idx === 0 ? 'blue' : 'pink')).toLowerCase();
        const colorClass = rawColor === 'pink' ? 'pink' : 'blue';
        const outDiv = document.createElement('div');
        outDiv.className = `chat__pred-outcome chat__pred-outcome--${colorClass}`;
        outDiv.dataset.id = String(o.id || '');
        const topRow = document.createElement('div');
        topRow.style.cssText = 'display:flex; justify-content:space-between; font-weight:600;';
        const nameSpan = document.createElement('span');
        nameSpan.textContent = o.title || '';
        const pctSpan = document.createElement('span');
        pctSpan.className = 'chat__pred-outcome-pct';
        topRow.append(nameSpan, pctSpan);
        const ptsRow = document.createElement('div');
        ptsRow.className = 'chat__pred-outcome-pts';
        ptsRow.style.cssText = 'font-size:11px; color:var(--color-muted);';
        outDiv.append(topRow, ptsRow);
        outcomesContainer.append(outDiv);
      });
      predBox.append(header, outcomesContainer);
    } else {
      const titleSpan = predBox.querySelector('.chat__pred-title');
      if (titleSpan) titleSpan.textContent = `Прогноз · ${data.title || 'Ставка'}`;
      const statusSpan = predBox.querySelector('.chat__pred-status');
      if (statusSpan) statusSpan.textContent = predStatusLabel(data.status);
    }

    const outEls = outcomesContainer.querySelectorAll('.chat__pred-outcome');
    outcomes.forEach((o, idx) => {
      const el = outEls[idx];
      if (!el) return;
      const rawPct = o.percent !== undefined ? Number(o.percent) : (totalPoints > 0 ? Math.round((Number(o.points) || 0) / totalPoints * 100) : 0);
      const pct = Number.isFinite(rawPct) ? Math.max(0, Math.min(100, rawPct)) : 0;
      const pts = Number.isFinite(Number(o.points)) ? Number(o.points) : 0;
      const pctSpan = el.querySelector('.chat__pred-outcome-pct');
      if (pctSpan) pctSpan.textContent = `${pct}%`;
      const ptsRow = el.querySelector('.chat__pred-outcome-pts');
      if (ptsRow) ptsRow.textContent = pts ? `${pts.toLocaleString()} pts` : '0 pts';
    });
  }

  const demoMode = params.get('demo');
  if (demoMode === 'static') {
    const STATIC_CHAT = [
      ['vokiry', 'Привет всем, запускаем проверку нового интерфейса', '#f38ba8', [], 'message', { badges: [{ set: 'broadcaster', version: '1' }], skipAnimation: true }],
      ['mod_guy', 'Рамки и отступы выглядят намного спокойнее', '#89dceb', [], 'message', { badges: [{ set: 'moderator', version: '1' }], skipAnimation: true }],
      ['kuro_dev', 'Лирика в OLED-окошке вообще отлично читается', '#cba6f7', [], 'message', { badges: [{ set: 'vip', version: '1' }, { set: 'subscriber', version: '12' }], skipAnimation: true }],
      ['lin_arch', '0% CPU в простое на месте?', '#94e2d5', [], 'message', { badges: [{ set: 'subscriber', version: '1' }], skipAnimation: true }],
    ];
    STATIC_CHAT.forEach(item => addMessage(item[0], item[1], item[2], item[3], item[4], item[5]));
    if (idleTimer) {
      clearTimeout(idleTimer);
      idleTimer = null;
    }
  } else if (demoMode) {
    const DEMO_CHAT = [
      ['vokiry', 'Всем привет на эфире RainTime', '#f38ba8', [], 'message', { badges: [{ set: 'broadcaster', version: '1' }] }],
      ['alice', 'Привет чат PogChamp', '#89dceb', [], 'message', { badges: [{ set: 'moderator', version: '1' }] }],
      ['bob', 'Зацените кота https://media.tenor.com/2l3mQ2s3h38AAAAC/cat-jam.gif LUL', '#cba6f7', [], 'message', { badges: [{ set: 'vip', version: '1' }, { set: 'subscriber', version: '12' }] }],
      ['carol', 'Классный трек OMEGALUL', '#94e2d5', [], 'message', { badges: [{ set: 'subscriber', version: '1' }] }],
      ['dave', 'Привет из чата', '#cdd6f4', [], 'message', { badges: [] }],
    ];
    let i = 0;
    setInterval(() => {
      const item = DEMO_CHAT[i % DEMO_CHAT.length];
      i++;
      addMessage(item[0], item[1], item[2], item[3], item[4], item[5]);
    }, 3500);
  }

  SystemWS.connect({
    topics: [
      'theme_update',
      'chat',
      'chat_history',
      'chat_clear',
      'chat_delete',
      'chat_delete_user',
      'chat_config',
      '7tv_emotes',
      'twitch_badges',
      'poll',
      'prediction',
    ],
    onOpen: () => {
      if (!hasLoadedGlobalEmotes) {
        loadGlobalEmotes();
      }
      if (!hasLoadedTwitchBadges) {
        loadTwitchBadges();
      }
    },
    onMessage: (data) => {
      if (data.type === 'chat_clear') {
        clearChatBody();
      } else if (data.type === 'chat_delete' && data.msgId) {
        const target = String(data.msgId);
        chatBody?.querySelectorAll('.chat__msg').forEach(node => {
          if (node.dataset.msgId === target) {
            releaseNodeMedia(node);
            node.remove();
          }
        });
      } else if (data.type === 'chat_delete_user' && data.user) {
        const targetUser = String(data.user).toLowerCase();
        chatBody?.querySelectorAll('.chat__msg').forEach(node => {
          if (node.dataset.user === targetUser) {
            releaseNodeMedia(node);
            node.remove();
          }
        });
      } else if (data.type === 'chat_history' && Array.isArray(data.messages)) {
        const snapshot = data.messages.slice();
        initialAssetsReady.then(() => {
          clearChatBody();
          hasLiveMessage = true;
          for (const m of snapshot) {
            if (m && m.user) {
              addMessage(m.user, m.text || '', m.color, m.emotes, m.subtype || 'message', {
                msgId: m.msgId,
                announcementColor: m.announcementColor,
                rewardTitle: m.rewardTitle,
                rewardCost: m.rewardCost,
                badges: m.badges,
                skipAnimation: true
              });
            }
          }
        });
      } else if (data.type === '7tv_emotes') {
        if (data.cdnBase && !params.get('source')) {
          cdnBase = data.cdnBase;
        }
        if (data.emotes && typeof data.emotes === 'object') {
          for (const [k, v] of Object.entries(data.emotes)) {
            if (typeof v === 'string') emotesMap.set(k, v);
          }
          refreshSeedEmotes();
        }
      } else if (data.type === 'twitch_badges' && data.badges && typeof data.badges === 'object') {
        for (const [k, v] of Object.entries(data.badges)) {
          if (typeof v === 'string') badgesMap.set(k, v);
        }
      } else if (data.type === 'chat_config') {
        if (!isHalfLayout && !hasExplicitFade && data.fadeSeconds !== undefined) {
          const parsed = parseInt(data.fadeSeconds, 10);
          if (Number.isFinite(parsed) && parsed >= 0) {
            fadeSeconds = parsed;
            if (fadeSeconds === 0) {
              if (chatEl) {
                chatEl.classList.remove('is-idle');
                setIdleVideosPaused(false);
              }
              if (idleTimer) { clearTimeout(idleTimer); idleTimer = null; }
            } else {
              resetIdleTimer();
            }
          }
        }
      } else if (data.type === 'poll') {
        handlePollEvent(data);
      } else if (data.type === 'prediction') {
        handlePredictionEvent(data);
      } else if (data.type === 'chat' && data.user) {
        addMessage(data.user, data.text || '', data.color, data.emotes, data.subtype || 'message', {
          msgId: data.msgId,
          announcementColor: data.announcementColor,
          rewardTitle: data.rewardTitle,
          rewardCost: data.rewardCost,
          badges: data.badges
        });
      }
    },
  });
})();

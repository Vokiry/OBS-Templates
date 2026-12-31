/**
 * SYSTEM Broadcast Templates — Twitch Panel Generator & Constructor
 * Pure Canvas 2D engine, multi-format cards & banners, dynamic block builder.
 */

(() => {
  'use strict';

  // Sync active theme preset from URL param, localStorage, and live bridge /health
  const urlThemeParam = (() => {
    try { return new URLSearchParams(location.search).get('theme'); } catch (e) { return null; }
  })();
  function applyPanelsTheme(theme, rerender = false) {
    if (!theme) return;
    document.documentElement.dataset.theme = theme;
    if (document.body) document.body.dataset.theme = theme;
    try { localStorage.setItem('system_theme', theme); } catch (e) {}
    if (rerender && Array.isArray(panels)) {
      panels.forEach(p => renderPreview(p));
    }
  }
  try {
    const cached = urlThemeParam || localStorage.getItem('system_theme');
    if (cached) applyPanelsTheme(cached, false);
  } catch (e) {}

  const STORAGE_KEY = 'system24_twitch_panels_v2';
  let globalMode = 'card'; // 'card' or 'banner'
  let panels = [];
  let nextId = 1;
  let sharedMeasureCtx = null;

  function getMeasureCtx() {
    if (!sharedMeasureCtx) {
      sharedMeasureCtx = document.createElement('canvas').getContext('2d');
    }
    return sharedMeasureCtx;
  }

  function wrapText(ctx, textStr, maxWidth) {
    const raw = String(textStr ?? '');
    if (!raw) return [''];
    const paragraphs = raw.split('\n');
    const lines = [];
    for (const para of paragraphs) {
      if (!para.trim()) {
        lines.push('');
        continue;
      }
      const words = para.split(/\s+/);
      let cur = '';
      for (const word of words) {
        const candidate = cur ? `${cur} ${word}` : word;
        if (ctx.measureText(candidate).width <= maxWidth) {
          cur = candidate;
          continue;
        }
        if (cur) lines.push(cur);
        if (ctx.measureText(word).width <= maxWidth) {
          cur = word;
        } else {
          // Break overlong single word/URL cleanly
          let chunk = '';
          for (const ch of word) {
            if (chunk && ctx.measureText(chunk + ch).width > maxWidth) {
              lines.push(chunk);
              chunk = ch;
            } else {
              chunk += ch;
            }
          }
          cur = chunk;
        }
      }
      if (cur) lines.push(cur);
    }
    return lines.length ? lines : [''];
  }

  const CYR_MAP = {
    а:'a',б:'b',в:'v',г:'g',д:'d',е:'e',ё:'yo',ж:'zh',з:'z',и:'i',й:'y',к:'k',л:'l',м:'m',
    н:'n',о:'o',п:'p',р:'r',с:'s',т:'t',у:'u',ф:'f',х:'h',ц:'ts',ч:'ch',ш:'sh',щ:'sch',
    ъ:'',ы:'y',ь:'',э:'e',ю:'yu',я:'ya'
  };
  function makeSlug(str) {
    const lower = String(str || 'panel').toLowerCase();
    let out = '';
    for (const ch of lower) {
      out += Object.prototype.hasOwnProperty.call(CYR_MAP, ch) ? CYR_MAP[ch] : ch;
    }
    return out.replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '') || 'panel';
  }

  async function ensureCanvasFonts() {
    if (!document.fonts || typeof document.fonts.load !== 'function') return;
    const sample = 'VOKIRY ПРОВЕРКА 0123';
    try {
      await Promise.allSettled([
        document.fonts.load('700 13px "JetBrains Mono"', sample),
        document.fonts.load('600 10px "JetBrains Mono"', sample),
        document.fonts.load('400 12px "Geologica"', sample),
        document.fonts.load('700 13px "Geologica"', sample),
        document.fonts.load('700 18px "Unbounded"', sample),
      ]);
      await document.fonts.ready;
    } catch (e) {}
  }

  // ──────────────────────────────────────────────
  // Standard Templates with Pre-Configured Blocks
  // ──────────────────────────────────────────────
  const TEMPLATES = {
    about: () => ({
      title: 'ABOUT',
      tag: 'INFO',
      mode: 'card',
      bannerVariant: 'standard',
      blocks: [
        { type: 'text', content: 'YOUR CHANNEL', style: 'lead' },
        { type: 'text', content: 'streamer · developer · creative', style: 'normal' },
        { type: 'text', content: 'variety gaming · tech & live coding', style: 'normal' },
        { type: 'text', content: 'stream starts ~19:00', style: 'dim' },
        { type: 'divider', style: 'solid' },
        { type: 'tags', tags: ['VARIETY', 'JUST CHATTING', 'LIVE CODING', '1080P60'] }
      ]
    }),

    schedule: () => ({
      title: 'SCHEDULE',
      tag: 'TIME',
      mode: 'card',
      bannerVariant: 'standard',
      blocks: [
        { type: 'kv', key: 'MON', value: '—', highlight: false },
        { type: 'kv', key: 'TUE', value: '—', highlight: false },
        { type: 'kv', key: 'WED', value: '19:00', highlight: true },
        { type: 'kv', key: 'THU', value: '—', highlight: false },
        { type: 'kv', key: 'FRI', value: '19:00', highlight: true },
        { type: 'kv', key: 'SAT', value: '16:00', highlight: true },
        { type: 'kv', key: 'SUN', value: '16:00', highlight: true }
      ]
    }),

    donate: () => ({
      title: 'DONATE',
      tag: 'SUPPORT',
      mode: 'card',
      bannerVariant: 'standard',
      blocks: [
        { type: 'text', content: 'Support the broadcast', style: 'lead' },
        { type: 'text', content: 'Все донаты идут на развитие стрима и обновление оборудования.', style: 'normal' },
        { type: 'divider', style: 'solid' },
        { type: 'link', label: 'DonationAlerts', url: 'https://www.donationalerts.com/r/your_channel' }
      ]
    }),

    specs: () => ({
      title: 'PC SPECS',
      tag: 'HARDWARE',
      mode: 'card',
      bannerVariant: 'standard',
      blocks: [
        { type: 'kv', key: 'CPU', value: 'Ryzen 7 / Core i7', highlight: false },
        { type: 'kv', key: 'GPU', value: 'RTX Series', highlight: false },
        { type: 'kv', key: 'RAM', value: '32 GB DDR5', highlight: false },
        { type: 'kv', key: 'OS', value: 'Linux / Windows', highlight: false },
        { type: 'kv', key: 'MIC', value: 'Studio USB/XLR Mic', highlight: false },
        { type: 'kv', key: 'MOUSE', value: 'Wireless Gaming Mouse', highlight: false }
      ]
    }),

    faq: () => ({
      title: 'FAQ',
      tag: 'Q&A',
      mode: 'card',
      bannerVariant: 'standard',
      blocks: [
        { type: 'qa', q: 'Расскажи коротко о себе?', a: 'Здесь можно указать имя, город и формат канала.' },
        { type: 'qa', q: 'Во что играешь на стримах?', a: 'Variety: сюжетные игры, инди, шутеры и лайвкодинг.' },
        { type: 'qa', q: 'Какие программы для стрима?', a: 'OBS Studio + VOKIRY Broadcast Templates.' },
        { type: 'qa', q: 'Когда следующий стрим?', a: 'Смотри панель расписания выше или анонсы в Telegram.' }
      ]
    }),

    social: () => ({
      title: 'SOCIAL',
      tag: 'LINKS',
      mode: 'card',
      bannerVariant: 'standard',
      blocks: [
        { type: 'link', label: 'Discord', url: 'https://discord.gg/your_server' },
        { type: 'link', label: 'Telegram', url: 'https://t.me/your_channel' },
        { type: 'link', label: 'GitHub', url: 'https://github.com/your_handle' },
        { type: 'link', label: 'YouTube', url: 'https://youtube.com/@your_channel' }
      ]
    }),

    rules: () => ({
      title: 'RULES',
      tag: 'NOTICE',
      mode: 'card',
      bannerVariant: 'standard',
      blocks: [
        {
          type: 'list',
          bullet: 'num',
          items: [
            'Будьте вежливы ко всем участникам чата',
            'Без спама, флуда и несогласованного пиара',
            'Без политики, оскорблений и провокаций',
            'Слушайте модераторов и стримера',
            'Приятного просмотра!'
          ]
        }
      ]
    }),

    commands: () => ({
      title: 'COMMANDS',
      tag: 'BOT',
      mode: 'card',
      bannerVariant: 'standard',
      blocks: [
        { type: 'kv', key: '!discord', value: 'Ссылка на наш Discord сервер', highlight: true },
        { type: 'kv', key: '!specs', value: 'Характеристики компьютера', highlight: true },
        { type: 'kv', key: '!donate', value: 'Ссылка на поддержку трансляции', highlight: true },
        { type: 'kv', key: '!tg', value: 'Телеграм-канал с анонсами', highlight: true }
      ]
    }),

    custom: () => ({
      title: 'CUSTOM',
      tag: 'MODULE',
      mode: 'card',
      bannerVariant: 'standard',
      blocks: [
        { type: 'text', content: 'Custom Section Header', style: 'lead' },
        { type: 'text', content: 'Добавь любые блоки через панель ниже.', style: 'normal' }
      ]
    })
  };

  // ──────────────────────────────────────────────
  // Expose Global Testing Hooks
  // ──────────────────────────────────────────────
  window.getPanels = () => panels;
  window.panelToCanvas = renderCardToCanvas;
  window.setGlobalMode = setGlobalMode;

  // ──────────────────────────────────────────────
  // Canvas 2D Engine (Pixel-Perfect 640px @ 2x)
  // ──────────────────────────────────────────────
  function getThemeCanvasColors() {
    const cs = getComputedStyle(document.documentElement);
    const pick = (name, fallback) => cs.getPropertyValue(name).trim() || fallback;
    return {
      bg: pick('--color-surface', '#181825'),
      oled: pick('--vk-surface-oled', '#0b0b13'),
      border: pick('--color-border', 'rgba(205, 214, 244, 0.19)'),
      borderFaint: pick('--color-border-faint', 'rgba(205, 214, 244, 0.095)'),
      accent: pick('--color-accent', '#89dceb'),
      accentDeep: pick('--vk-accent-deep', '#74c7ec'),
      soul: pick('--vk-soul', '#cba6f7'),
      telemetry: pick('--vk-telemetry', '#94e2d5'),
      accentDim: pick('--color-accent-dim', 'rgba(137, 220, 235, 0.45)'),
      text: pick('--color-text', '#cdd6f4'),
      muted: pick('--color-muted', '#a6adc8'),
      headerTint: pick('--color-hover-tint', 'rgba(205, 214, 244, 0.04)'),
    };
  }

  function drawVokiryMark(ctx, x, y, size, colors) {
    const s = size / 36;
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(s, s);

    const grad = ctx.createLinearGradient(15, 6, 32, 30);
    grad.addColorStop(0, colors.accent);
    grad.addColorStop(0.55, colors.accentDeep);
    grad.addColorStop(1, colors.soul);

    // Left structural stem (\)
    ctx.fillStyle = colors.text;
    ctx.beginPath();
    ctx.moveTo(3, 6);
    ctx.lineTo(9, 6);
    ctx.lineTo(17, 30);
    ctx.lineTo(11, 30);
    ctx.closePath();
    ctx.fill();

    // Inner parallel slash (/)
    ctx.fillStyle = grad;
    ctx.beginPath();
    ctx.moveTo(19, 6);
    ctx.lineTo(24.5, 6);
    ctx.lineTo(17.85, 25.95);
    ctx.lineTo(15.1, 17.7);
    ctx.closePath();
    ctx.fill();

    // Outer parallel slash (/)
    ctx.beginPath();
    ctx.moveTo(27, 6);
    ctx.lineTo(33, 6);
    ctx.lineTo(25, 30);
    ctx.lineTo(19, 30);
    ctx.closePath();
    ctx.fill();

    ctx.restore();
  }

  function drawSpecularBeam(ctx, x, y, width, height, colors) {
    const beam = ctx.createLinearGradient(x, y, x + width, y);
    beam.addColorStop(0, colors.accent);
    beam.addColorStop(0.5, colors.accentDeep);
    beam.addColorStop(0.85, colors.soul);
    beam.addColorStop(1, 'transparent');
    ctx.fillStyle = beam;
    ctx.fillRect(x, y, width, height);
  }

  function layoutPanel(panel, width, font, bodyFont) {
    const mCtx = getMeasureCtx();
    const laidOut = [];
    let height = 58; // header (36) + top padding (22)
    const contentW = width - 28;

    for (const block of panel.blocks) {
      if (block.type === 'text') {
        const fontSpec = block.style === 'lead'
          ? `700 13.5px ${bodyFont}`
          : (block.style === 'dim' ? `400 11.5px ${bodyFont}` : `400 12.5px ${bodyFont}`);
        mCtx.font = fontSpec;
        const lines = wrapText(mCtx, block.content || '', contentW);
        laidOut.push({ type: 'text', block, fontSpec, lines, lineH: 20 });
        height += lines.length * 20 + 4;
      } else if (block.type === 'kv') {
        mCtx.font = `500 11.5px ${font}`;
        const keyW = Math.min(120, mCtx.measureText(block.key || 'KEY').width + 10);
        mCtx.font = `600 12px ${font}`;
        const valLines = wrapText(mCtx, block.value || '—', Math.max(80, contentW - keyW));
        laidOut.push({ type: 'kv', block, valLines, lineH: 18 });
        height += Math.max(1, valLines.length) * 18 + 6;
      } else if (block.type === 'qa') {
        mCtx.font = `700 12px ${bodyFont}`;
        const qLines = wrapText(mCtx, `Q: ${block.q || 'Вопрос?'}`, contentW);
        mCtx.font = `400 12px ${bodyFont}`;
        const aLines = wrapText(mCtx, block.a || 'Ответ...', contentW - 10);
        laidOut.push({ type: 'qa', block, qLines, aLines, lineH: 18 });
        height += qLines.length * 18 + aLines.length * 18 + 10;
      } else if (block.type === 'list') {
        const items = block.items || [];
        const indent = block.bullet === 'num' ? 42 : (block.bullet === 'check' ? 42 : 30);
        const itemMaxW = width - 14 - indent;
        mCtx.font = `400 12.5px ${bodyFont}`;
        const wrappedItems = items.map((it, idx) => {
          let prefix = '•';
          if (block.bullet === 'arrow') prefix = '→';
          else if (block.bullet === 'num') prefix = `${String(idx + 1).padStart(2, '0')}.`;
          else if (block.bullet === 'check') prefix = '[✓]';
          return { prefix, lines: wrapText(mCtx, it, itemMaxW) };
        });
        laidOut.push({ type: 'list', block, indent, wrappedItems, lineH: 19 });
        const totalLines = wrappedItems.reduce((acc, wi) => acc + wi.lines.length, 0);
        height += Math.max(1, totalLines) * 19 + items.length * 3;
      } else if (block.type === 'tags') {
        mCtx.font = `700 10px ${font}`;
        let curX = 14;
        let rowIdx = 0;
        const placed = [];
        for (const t of (block.tags || [])) {
          const pw = Math.min(contentW, mCtx.measureText(t).width + 12);
          if (curX > 14 && curX + pw > width - 14) {
            curX = 14;
            rowIdx += 1;
          }
          placed.push({ text: t, x: curX, row: rowIdx, w: pw });
          curX += pw + 6;
        }
        const rows = placed.length ? rowIdx + 1 : 1;
        laidOut.push({ type: 'tags', block, placed, rows });
        height += rows * 22 + 8;
      } else if (block.type === 'link') {
        laidOut.push({ type: 'link', block });
        height += 26;
      } else if (block.type === 'divider') {
        laidOut.push({ type: 'divider', block });
        height += 16;
      } else if (block.type === 'progress') {
        laidOut.push({ type: 'progress', block });
        height += 48;
      }
    }

    return { items: laidOut, height: height + 10 };
  }

  function renderCardToCanvas(panel, forceMode) {
    const mode = forceMode || panel.mode || globalMode;
    const scale = 2; // 2x Retina scale
    const width = 320;
    const font = '"JetBrains Mono", ui-monospace, monospace';
    const bodyFont = '"Geologica", sans-serif';
    const displayFont = '"Unbounded", "Geologica", sans-serif';
    const colors = getThemeCanvasColors();
    const bg = colors.bg;
    const border = colors.border;
    const accent = colors.accent;
    const text = colors.text;
    const muted = colors.muted;

    let height = 80;
    let cardLayout = null;

    if (mode === 'banner') {
      const v = panel.bannerVariant || 'standard';
      if (v === 'mini') height = 50;
      else if (v === 'hero') height = 110;
      else height = 80;
    } else {
      cardLayout = layoutPanel(panel, width, font, bodyFont);
      height = cardLayout.height;
    }

    const canvas = document.createElement('canvas');
    canvas.width = width * scale;
    canvas.height = height * scale;
    const ctx = canvas.getContext('2d');
    ctx.scale(scale, scale);

    // 1. Background & Subtle Border
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, width, height);

    ctx.strokeStyle = border;
    ctx.lineWidth = 1;
    ctx.strokeRect(0.5, 0.5, width - 1, height - 1);

    const title = String(panel.title || 'UNTITLED');
    const tag = String(panel.tag || 'VOKIRY').toUpperCase();
    const firstTextBlock = Array.isArray(panel.blocks)
      ? panel.blocks.find(b => b && b.type === 'text' && String(b.content || '').trim())
      : null;

    if (mode === 'banner') {
      const v = panel.bannerVariant || 'standard';

      if (v === 'mini') {
        drawSpecularBeam(ctx, 1, 1, width - 2, 1.5, colors);
        ctx.fillStyle = accent;
        ctx.fillRect(1, 1, 2, height - 2);
        drawVokiryMark(ctx, 12, 16, 18, colors);

        ctx.font = `600 13px ${displayFont}`;
        ctx.fillStyle = text;
        ctx.textAlign = 'left';
        ctx.fillText(title.toUpperCase(), 38, 30, width - 116);

        ctx.font = `500 10px ${font}`;
        ctx.fillStyle = muted;
        ctx.textAlign = 'right';
        ctx.fillText(tag, width - 14, 30);
      } else if (v === 'hero') {
        drawSpecularBeam(ctx, 1, 1, width - 2, 2, colors);
        drawVokiryMark(ctx, 14, 14, 18, colors);

        ctx.font = `500 10px ${font}`;
        ctx.fillStyle = muted;
        ctx.textAlign = 'left';
        ctx.fillText(`VOKIRY · ${tag}`, 38, 27);

        ctx.font = `600 20px ${displayFont}`;
        ctx.fillStyle = text;
        ctx.fillText(title.toUpperCase(), 14, 64, width - 44);

        const heroSub = firstTextBlock ? String(firstTextBlock.content).trim() : '';
        if (heroSub) {
          ctx.font = `400 11.5px ${bodyFont}`;
          ctx.fillStyle = muted;
          ctx.fillText(heroSub, 14, 90, width - 28);
        }

        ctx.fillStyle = accent;
        ctx.fillRect(width - 20, 52, 6, 6);
      } else {
        drawSpecularBeam(ctx, 1, 1, width - 2, 1.5, colors);
        drawVokiryMark(ctx, 14, 12, 16, colors);

        ctx.font = `500 10px ${font}`;
        ctx.fillStyle = muted;
        ctx.textAlign = 'left';
        ctx.fillText(`VOKIRY · ${tag}`, 36, 24);

        ctx.font = `600 17px ${displayFont}`;
        ctx.fillStyle = text;
        ctx.fillText(title.toUpperCase(), 14, 56, width - 44);

        ctx.fillStyle = accent;
        ctx.fillRect(width - 20, 48, 6, 6);
      }
    } else {
      ctx.fillStyle = colors.headerTint;
      ctx.fillRect(1, 1, width - 2, 36);
      drawSpecularBeam(ctx, 1, 1, width - 2, 1.5, colors);
      drawVokiryMark(ctx, 14, 11, 16, colors);

      ctx.font = `600 13px ${bodyFont}`;
      ctx.fillStyle = text;
      ctx.textAlign = 'left';
      ctx.fillText(title.toUpperCase(), 38, 24, width - 116);

      ctx.font = `500 10px ${font}`;
      ctx.fillStyle = muted;
      ctx.textAlign = 'right';
      ctx.fillText(tag, width - 14, 23);

      ctx.strokeStyle = colors.borderFaint;
      ctx.beginPath();
      ctx.moveTo(1, 37.5);
      ctx.lineTo(width - 1, 37.5);
      ctx.stroke();

      let y = 58;
      ctx.textAlign = 'left';

      for (const entry of cardLayout.items) {
        const block = entry.block;
        if (entry.type === 'text') {
          ctx.font = entry.fontSpec;
          if (block.style === 'lead') {
            ctx.fillStyle = text;
          } else if (block.style === 'dim') {
            ctx.fillStyle = muted;
            ctx.globalAlpha = 0.72;
          } else {
            ctx.fillStyle = muted;
          }
          for (const line of entry.lines) {
            ctx.fillText(line, 14, y);
            y += entry.lineH;
          }
          ctx.globalAlpha = 1;
          y += 4;
        } else if (entry.type === 'kv') {
          ctx.font = `500 11.5px ${font}`;
          ctx.fillStyle = muted;
          ctx.fillText(block.key || 'KEY', 14, y);

          ctx.textAlign = 'right';
          ctx.font = `600 12px ${font}`;
          ctx.fillStyle = block.highlight ? accent : text;
          entry.valLines.forEach((vl, li) => {
            ctx.fillText(vl, width - 14, y + li * entry.lineH);
          });
          ctx.textAlign = 'left';
          y += Math.max(1, entry.valLines.length) * entry.lineH + 6;
        } else if (entry.type === 'qa') {
          ctx.font = `700 12px ${bodyFont}`;
          ctx.fillStyle = accent;
          for (const ql of entry.qLines) {
            ctx.fillText(ql, 14, y);
            y += entry.lineH;
          }
          ctx.font = `400 12px ${bodyFont}`;
          ctx.fillStyle = text;
          for (const al of entry.aLines) {
            ctx.fillText(al, 24, y);
            y += entry.lineH;
          }
          y += 10;
        } else if (entry.type === 'list') {
          for (const wi of entry.wrappedItems) {
            ctx.font = `700 11.5px ${font}`;
            ctx.fillStyle = accent;
            ctx.fillText(wi.prefix, 14, y);

            ctx.font = `400 12.5px ${bodyFont}`;
            ctx.fillStyle = text;
            for (const line of wi.lines) {
              ctx.fillText(line, entry.indent, y);
              y += entry.lineH;
            }
            y += 3;
          }
        } else if (entry.type === 'tags') {
          ctx.font = `500 10px ${font}`;
          for (const p of entry.placed) {
            const ty = y + p.row * 22;
            ctx.fillStyle = 'rgba(137, 220, 235, 0.08)';
            ctx.fillRect(p.x, ty - 11.5, p.w, 16);
            ctx.strokeStyle = colors.accentDim;
            ctx.strokeRect(p.x + 0.5, ty - 11.5, p.w, 16);
            ctx.fillStyle = accent;
            ctx.fillText(p.text, p.x + 6, ty, p.w - 12);
          }
          y += entry.rows * 22 + 8;
        } else if (entry.type === 'link') {
          ctx.font = `600 12px ${font}`;
          ctx.fillStyle = accent;
          ctx.fillText('→', 14, y);

          ctx.font = `500 12.5px ${bodyFont}`;
          ctx.fillStyle = text;
          const labelStr = String(block.label || 'Ссылка');
          ctx.fillText(labelStr, 30, y, 126);

          if (block.url) {
            ctx.textAlign = 'right';
            ctx.font = `400 11px ${font}`;
            ctx.fillStyle = muted;
            const maxUrlW = width - 166;
            let cleanUrl = String(block.url).replace(/^https?:\/\//i, '');
            while (cleanUrl.length > 4 && ctx.measureText(cleanUrl).width > maxUrlW) {
              cleanUrl = cleanUrl.slice(0, -2) + '…';
            }
            ctx.fillText(cleanUrl, width - 14, y, maxUrlW);
            ctx.textAlign = 'left';
          }
          y += 26;
        } else if (entry.type === 'divider') {
          ctx.strokeStyle = colors.borderFaint;
          ctx.beginPath();
          ctx.moveTo(14, y - 4);
          ctx.lineTo(width - 14, y - 4);
          ctx.stroke();
          y += 14;
        } else if (entry.type === 'progress') {
          const cur = parseFloat(block.current || 0);
          const tgt = Math.max(0.01, parseFloat(block.target || 100));
          const pct = Math.min(100, Math.max(0, (cur / tgt) * 100));
          const unit = block.unit || '₽';

          ctx.font = `600 11px ${font}`;
          ctx.fillStyle = muted;
          ctx.fillText((block.label || 'PROGRESS').toUpperCase(), 14, y, 150);

          ctx.textAlign = 'right';
          ctx.fillStyle = text;
          ctx.fillText(`${cur} / ${tgt} ${unit}`, width - 14, y);
          ctx.textAlign = 'left';
          y += 18;

          const barW = 20;
          const filled = Math.round((pct / 100) * barW);
          const empty = Math.max(0, barW - filled);
          const ascii = `[${'█'.repeat(filled)}${'░'.repeat(empty)}]`;

          ctx.font = `700 11px ${font}`;
          ctx.fillStyle = colors.telemetry;
          ctx.fillText(ascii, 14, y);

          ctx.textAlign = 'right';
          ctx.fillText(`${pct.toFixed(0)}%`, width - 14, y);
          ctx.textAlign = 'left';
          y += 26;
        }
      }
    }

    return canvas;
  }

  // ──────────────────────────────────────────────
  // Markdown Generator
  // ──────────────────────────────────────────────
  function panelToMarkdown(panel) {
    const lines = [];
    lines.push(`### ${panel.title || 'UNTITLED'}`);

    for (const block of panel.blocks) {
      if (block.type === 'text') {
        if (block.style === 'lead') lines.push(`**${block.content || ''}**`);
        else if (block.style === 'dim') lines.push(`*${block.content || ''}*`);
        else lines.push(block.content || '');

      } else if (block.type === 'kv') {
        lines.push(`* **${block.key || 'KEY'}:** ${block.value || '—'}`);

      } else if (block.type === 'qa') {
        lines.push(`**Q: ${block.q || ''}**\n> A: ${block.a || ''}`);

      } else if (block.type === 'list') {
        const items = block.items || [];
        items.forEach((it, idx) => {
          if (block.bullet === 'num') lines.push(`${idx + 1}. ${it}`);
          else if (block.bullet === 'check') lines.push(`- [x] ${it}`);
          else lines.push(`* ${it}`);
        });

      } else if (block.type === 'tags') {
        const tags = (block.tags || []).map(t => `\`${t}\``).join(' ');
        lines.push(tags);

      } else if (block.type === 'link') {
        const rawUrl = String(block.url || '').trim();
        const safeUrl = /^https?:\/\//i.test(rawUrl) ? rawUrl : '#';
        lines.push(`[${block.label || 'Link'}](${safeUrl})`);

      } else if (block.type === 'divider') {
        lines.push('---');

      } else if (block.type === 'progress') {
        lines.push(`**${block.label || 'Goal'}:** ${block.current || 0} / ${block.target || 100} ${block.unit || ''}`);
      }
    }

    return lines.join('\n\n');
  }

  function generateAllMarkdown() {
    const parts = [
      '# TWITCH CHANNEL PROFILE // VOKIRY PANELS',
      'Generated via VOKIRY OBS Templates twitch-panels module\n'
    ];

    panels.forEach((p, idx) => {
      parts.push(`<!-- PANEL ${String(idx + 1).padStart(2, '0')}: ${p.title} -->`);
      parts.push(panelToMarkdown(p));
      parts.push('\n---\n');
    });

    return parts.join('\n');
  }

  // ──────────────────────────────────────────────
  // State & LocalStorage Management
  // ──────────────────────────────────────────────
  const BLOCK_TYPES = new Set(['text', 'kv', 'qa', 'list', 'tags', 'link', 'divider', 'progress']);
  function text(value, fallback = '') {
    return value === undefined || value === null ? fallback : String(value).slice(0, 10000);
  }
  function number(value, fallback = 0) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : fallback;
  }
  function normalizeBlock(raw) {
    if (!raw || typeof raw !== 'object' || !BLOCK_TYPES.has(raw.type)) return null;
    const block = { type: raw.type };
    if (raw.type === 'text') {
      block.content = text(raw.content);
      block.style = ['normal', 'lead', 'dim'].includes(raw.style) ? raw.style : 'normal';
    } else if (raw.type === 'kv') {
      block.key = text(raw.key, 'KEY'); block.value = text(raw.value, '—'); block.highlight = raw.highlight === true;
    } else if (raw.type === 'qa') {
      block.q = text(raw.q); block.a = text(raw.a);
    } else if (raw.type === 'list') {
      block.bullet = ['num', 'arrow', 'dot', 'check'].includes(raw.bullet) ? raw.bullet : 'num';
      block.items = Array.isArray(raw.items) ? raw.items.slice(0, 200).map(item => text(item)) : [];
    } else if (raw.type === 'tags') {
      block.tags = Array.isArray(raw.tags) ? raw.tags.slice(0, 100).map(item => text(item)) : [];
    } else if (raw.type === 'link') {
      block.label = text(raw.label, 'Link'); block.url = text(raw.url);
    } else if (raw.type === 'divider') {
      block.style = 'solid';
    } else if (raw.type === 'progress') {
      block.label = text(raw.label, 'Goal');
      block.current = number(raw.current); block.target = number(raw.target, 1000); block.unit = text(raw.unit);
    }
    return block;
  }
  function normalizePanels(input) {
    if (!Array.isArray(input)) return [];
    const usedIds = new Set();
    return input.slice(0, 100).map((raw, index) => {
      const source = raw && typeof raw === 'object' ? raw : {};
      let id = Math.trunc(number(source.id, index + 1));
      if (id < 1 || usedIds.has(id)) id = index + 1;
      while (usedIds.has(id)) id += 1;
      usedIds.add(id);
      return {
        id,
        title: text(source.title, 'UNTITLED').slice(0, 200),
        tag: text(source.tag, 'VOKIRY').slice(0, 100),
        mode: ['card', 'banner'].includes(source.mode) ? source.mode : 'card',
        bannerVariant: ['mini', 'standard', 'hero'].includes(source.bannerVariant) ? source.bannerVariant : 'standard',
        blocks: Array.isArray(source.blocks) ? source.blocks.map(normalizeBlock).filter(Boolean) : []
      };
    });
  }

  function saveState() {
    try {
      const serialized = JSON.stringify({ globalMode, panels, nextId });
      localStorage.setItem(STORAGE_KEY, serialized);
    } catch (e) {}
  }

  function loadState() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed.panels) && parsed.panels.length > 0) {
          panels = normalizePanels(parsed.panels);
          nextId = Math.max(number(parsed.nextId, 1), ...panels.map(panel => panel.id + 1));
          if (['card', 'banner'].includes(parsed.globalMode)) globalMode = parsed.globalMode;
          return true;
        }
      }
    } catch (e) {}
    return false;
  }

  // ──────────────────────────────────────────────
  // Global Actions
  // ──────────────────────────────────────────────
  function setGlobalMode(mode) {
    if (!['card', 'banner'].includes(mode)) return;
    globalMode = mode;
    panels.forEach(p => { p.mode = mode; });
    const cardBtn = document.getElementById('global-mode-card');
    const bannerBtn = document.getElementById('global-mode-banner');
    if (cardBtn) cardBtn.classList.toggle('is-active', mode === 'card');
    if (bannerBtn) bannerBtn.classList.toggle('is-active', mode === 'banner');
    renderAll();
    saveState();
  }

  window.setPreviewBg = function(theme) {
    const scroll = document.getElementById('preview-scroll');
    const darkBtn = document.getElementById('preview-bg-dark');
    const lightBtn = document.getElementById('preview-bg-light');
    if (scroll) {
      scroll.classList.toggle('is-dark', theme !== 'light');
      scroll.classList.toggle('is-light', theme === 'light');
    }
    if (darkBtn) darkBtn.classList.toggle('is-active', theme !== 'light');
    if (lightBtn) lightBtn.classList.toggle('is-active', theme === 'light');
  };

  window.addPanel = function(type) {
    const factory = TEMPLATES[type];
    if (!factory) return;
    const data = factory();
    data.id = nextId++;
    panels.push(data);
    renderAll();
    saveState();
    showToast(`+ Added ${data.title} panel`);
  };

  window.removePanel = function(id) {
    panels = panels.filter(p => p.id !== id);
    renderAll();
    saveState();
    showToast('Panel removed');
  };

  window.movePanel = function(id, dir) {
    const idx = panels.findIndex(p => p.id === id);
    const newIdx = idx + dir;
    if (newIdx < 0 || newIdx >= panels.length) return;
    [panels[idx], panels[newIdx]] = [panels[newIdx], panels[idx]];
    renderAll();
    saveState();
  };

  window.updatePanelMeta = function(id, field, value) {
    const panel = panels.find(p => p.id === id);
    if (!panel) return;
    panel[field] = value;
    if (field === 'title') {
      const titleEl = document.querySelector(`#editor-${id} .panel-editor__title`);
      if (titleEl) titleEl.textContent = value || 'UNTITLED';
    }
    if (field === 'bannerVariant') {
      renderAll();
    } else {
      renderPreview(panel);
    }
    saveState();
  };

  window.togglePanelMode = function(id) {
    const panel = panels.find(p => p.id === id);
    if (!panel) return;
    const cur = panel.mode || globalMode;
    panel.mode = cur === 'card' ? 'banner' : 'card';
    renderAll();
    saveState();
  };

  // ──────────────────────────────────────────────
  // Block Item Manipulation
  // ──────────────────────────────────────────────
  window.addBlock = function(panelId, blockType) {
    const panel = panels.find(p => p.id === panelId);
    if (!panel) return;

    let newBlock = { type: blockType };
    if (blockType === 'text') newBlock = { type: 'text', content: 'New text content', style: 'normal' };
    else if (blockType === 'kv') newBlock = { type: 'kv', key: 'KEY', value: 'Value', highlight: false };
    else if (blockType === 'qa') newBlock = { type: 'qa', q: 'Новый вопрос?', a: 'Ответ на вопрос...' };
    else if (blockType === 'list') newBlock = { type: 'list', bullet: 'num', items: ['Пункт списка 1', 'Пункт списка 2'] };
    else if (blockType === 'tags') newBlock = { type: 'tags', tags: ['TAG1', 'TAG2'] };
    else if (blockType === 'link') newBlock = { type: 'link', label: 'Ссылка', url: 'https://' };
    else if (blockType === 'divider') newBlock = { type: 'divider', style: 'solid' };
    else if (blockType === 'progress') newBlock = { type: 'progress', label: 'Сбор', current: 500, target: 5000, unit: '₽' };

    panel.blocks.push(newBlock);
    renderAll();
    saveState();
    showToast(`+ Added ${blockType.toUpperCase()} block`);
  };

  window.removeBlock = function(panelId, blockIdx) {
    const panel = panels.find(p => p.id === panelId);
    if (!panel) return;
    panel.blocks.splice(blockIdx, 1);
    renderAll();
    saveState();
  };

  window.moveBlock = function(panelId, blockIdx, dir) {
    const panel = panels.find(p => p.id === panelId);
    if (!panel) return;
    const newIdx = blockIdx + dir;
    if (newIdx < 0 || newIdx >= panel.blocks.length) return;
    [panel.blocks[blockIdx], panel.blocks[newIdx]] = [panel.blocks[newIdx], panel.blocks[blockIdx]];
    renderAll();
    saveState();
  };

  window.updateBlockProp = function(panelId, blockIdx, prop, value) {
    const panel = panels.find(p => p.id === panelId);
    if (!panel || !panel.blocks[blockIdx]) return;
    panel.blocks[blockIdx][prop] = value;
    renderPreview(panel);
    saveState();
  };

  // ──────────────────────────────────────────────
  // Markdown Actions
  // ──────────────────────────────────────────────
  window.copySingleMarkdown = function(panelId) {
    const panel = panels.find(p => p.id === panelId);
    if (!panel) return;
    const md = panelToMarkdown(panel);
    navigator.clipboard.writeText(md).then(() => {
      showToast(`✓ Copied Markdown: ${panel.title}`);
    }).catch(() => showToast('✗ Clipboard error'));
  };

  window.openMarkdownModal = function() {
    const modal = document.getElementById('markdown-modal');
    const textarea = document.getElementById('markdown-bundle-text');
    textarea.value = generateAllMarkdown();
    modal.classList.add('is-active');
  };

  window.closeMarkdownModal = function() {
    document.getElementById('markdown-modal').classList.remove('is-active');
  };

  window.copyMarkdownBundle = function() {
    const textarea = document.getElementById('markdown-bundle-text');
    navigator.clipboard.writeText(textarea.value).then(() => {
      showToast('✓ All Markdown copied to clipboard!');
    }).catch(() => showToast('✗ Clipboard error'));
  };

  window.downloadMarkdownFile = function() {
    const md = generateAllMarkdown();
    const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' });
    downloadBlob(blob, 'twitch-channel-panels.md');
    showToast('✓ Saved twitch-channel-panels.md');
  };

  // ──────────────────────────────────────────────
  // JSON Import / Export
  // ──────────────────────────────────────────────
  window.exportConfigJson = function() {
    const data = { version: '2.0', globalMode, panels };
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
    downloadBlob(blob, 'system24-twitch-panels-config.json');
    showToast('✓ Exported panels config JSON');
  };

  window.importConfigJson = function(e) {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = (ev) => {
      try {
        const parsed = JSON.parse(ev.target.result);
        if (Array.isArray(parsed.panels)) {
          panels = normalizePanels(parsed.panels);
          nextId = panels.reduce((max, p) => Math.max(max, p.id), 0) + 1;
          if (['card', 'banner'].includes(parsed.globalMode)) globalMode = parsed.globalMode;
          renderAll();
          saveState();
          showToast(`✓ Imported ${panels.length} panels from JSON!`);
        }
      } catch (err) {
        showToast('✗ Invalid JSON config file');
      }
    };
    reader.readAsText(file);
    e.target.value = '';
  };

  window.resetToDefaults = function(force = false) {
    if (!force && panels.length > 0 && !confirm('Сбросить все панели к стандартным шаблонам?')) {
      return;
    }
    panels = [];
    nextId = 1;
    const order = ['about', 'schedule', 'donate', 'specs', 'faq', 'social', 'rules', 'commands'];
    order.forEach(t => {
      const item = TEMPLATES[t]();
      item.id = nextId++;
      panels.push(item);
    });
    renderAll();
    saveState();
    if (!force) showToast('✓ Restored all standard templates');
  };

  // ──────────────────────────────────────────────
  // PNG Download
  // ──────────────────────────────────────────────
  function downloadBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  window.downloadPanel = async function(id) {
    const panel = panels.find(p => p.id === id);
    if (!panel) return;
    await ensureCanvasFonts();
    const canvas = renderCardToCanvas(panel);
    const mode = panel.mode || globalMode;
    const slug = makeSlug(panel.title);
    const filename = `twitch-panel-${slug}-${mode}.png`;

    canvas.toBlob(blob => {
      if (!blob) {
        showToast('✗ Export error');
        return;
      }
      downloadBlob(blob, filename);
      showToast(`✓ Downloaded ${filename}`);
    }, 'image/png');
  };

  window.downloadAll = async function() {
    if (panels.length === 0) return;
    await ensureCanvasFonts();
    for (let i = 0; i < panels.length; i++) {
      const panel = panels[i];
      const canvas = renderCardToCanvas(panel);
      const mode = panel.mode || globalMode;
      const slug = makeSlug(panel.title);
      const filename = `twitch-panel-${String(i + 1).padStart(2, '0')}-${slug}-${mode}.png`;

      await new Promise(resolve => {
        canvas.toBlob(blob => {
          if (blob) downloadBlob(blob, filename);
          resolve();
        }, 'image/png');
      });
      await new Promise(r => setTimeout(r, 220));
    }
    showToast(`✓ Downloaded all ${panels.length} PNGs!`);
  };

  // ──────────────────────────────────────────────
  // Rendering Workflow
  // ──────────────────────────────────────────────
  function renderAll() {
    const editorList = document.getElementById('editor-list');
    const previewList = document.getElementById('preview-list');
    editorList.innerHTML = '';
    previewList.innerHTML = '';

    document.getElementById('dock-panel-count').textContent = panels.length;

    if (panels.length === 0) {
      editorList.innerHTML = `<div style="background: var(--vk-grad-cell); box-shadow: inset 0 1px 0 var(--vk-specular-top); color: var(--color-muted); font-size: 12px; padding: 28px 20px;">
        No panels configured. Click one of the buttons above to add a panel or restore standard templates.
      </div>`;
    }

    panels.forEach(panel => {
      editorList.appendChild(createPanelEditor(panel));

      const previewContainer = document.createElement('div');
      previewContainer.className = 'panel-preview';
      previewContainer.id = `preview-${panel.id}`;
      previewList.appendChild(previewContainer);

      renderPreview(panel);
    });
  }

  function renderPreview(panel) {
    const container = document.getElementById(`preview-${panel.id}`);
    if (!container) return;
    container.innerHTML = '';

    const canvas = renderCardToCanvas(panel);
    canvas.style.width = '320px';
    canvas.style.height = (canvas.height / 2) + 'px';
    canvas.style.display = 'block';
    canvas.title = `Click to download PNG: ${panel.title}`;
    canvas.style.cursor = 'pointer';
    canvas.onclick = () => window.downloadPanel(panel.id);

    container.appendChild(canvas);
  }

  function createPanelEditor(panel) {
    const div = document.createElement('div');
    div.className = 'panel-editor';
    div.id = `editor-${panel.id}`;

    const activeMode = panel.mode || globalMode;
    const isCard = activeMode === 'card';

    // Header Bar
    let html = `<div class="panel-editor__header">
      <div class="panel-editor__title-wrap">
        <span class="panel-editor__title">${esc(panel.title)}</span>
        <span class="panel-editor__index">#${panel.id}</span>
      </div>
      <div class="panel-editor__actions">
        <button type="button" class="panel-editor__btn ${isCard ? 'panel-editor__btn--active' : ''}" onclick="togglePanelMode(${panel.id})">${isCard ? 'Карточка' : 'Баннер'}</button>
        <button type="button" class="panel-editor__btn" onclick="copySingleMarkdown(${panel.id})" title="Скопировать Markdown">Markdown</button>
        <button type="button" class="panel-editor__btn" onclick="movePanel(${panel.id}, -1)" title="Поднять выше">↑</button>
        <button type="button" class="panel-editor__btn" onclick="movePanel(${panel.id}, 1)" title="Опустить ниже">↓</button>
        <button type="button" class="panel-editor__btn panel-editor__btn--download" onclick="downloadPanel(${panel.id})" title="Скачать PNG">PNG</button>
        <button type="button" class="panel-editor__btn panel-editor__btn--danger" onclick="removePanel(${panel.id})" title="Удалить панель">Удалить</button>
      </div>
    </div>`;

    // Metadata (Title, Tag)
    html += `<div class="panel-editor__meta">
      <div>
        <label class="field__label">Заголовок</label>
        <input class="field__input" type="text" value="${esc(panel.title)}"
          oninput="updatePanelMeta(${panel.id}, 'title', this.value)">
      </div>
      <div>
        <label class="field__label">Категория</label>
        <input class="field__input" type="text" value="${esc(panel.tag)}"
          oninput="updatePanelMeta(${panel.id}, 'tag', this.value)">
      </div>
    </div>`;

    // Banner Variant Strip (if Banner mode)
    if (!isCard) {
      const curV = panel.bannerVariant || 'standard';
      html += `<div class="panel-editor__mode-strip">
        <span class="panel-editor__mode-label">Высота баннера:</span>
        <button type="button" class="panel-editor__btn ${curV === 'mini' ? 'panel-editor__btn--active' : ''}" onclick="updatePanelMeta(${panel.id}, 'bannerVariant', 'mini')">Мини (50px)</button>
        <button type="button" class="panel-editor__btn ${curV === 'standard' ? 'panel-editor__btn--active' : ''}" onclick="updatePanelMeta(${panel.id}, 'bannerVariant', 'standard')">Стандарт (80px)</button>
        <button type="button" class="panel-editor__btn ${curV === 'hero' ? 'panel-editor__btn--active' : ''}" onclick="updatePanelMeta(${panel.id}, 'bannerVariant', 'hero')">Большой (110px)</button>
      </div>`;
    }

    // Dynamic Blocks List
    html += `<div class="blocks-list">`;
    panel.blocks.forEach((block, bIdx) => {
      html += createBlockEditorHtml(panel.id, block, bIdx);
    });
    html += `</div>`;

    // Add Block Bar
    html += `<div class="add-block-bar">
      <span class="add-block-bar__label">Добавить блок:</span>
      <button type="button" class="add-block-bar__btn" onclick="addBlock(${panel.id}, 'text')">Текст</button>
      <button type="button" class="add-block-bar__btn" onclick="addBlock(${panel.id}, 'kv')">Ключ-значение</button>
      <button type="button" class="add-block-bar__btn" onclick="addBlock(${panel.id}, 'qa')">Вопрос-ответ</button>
      <button type="button" class="add-block-bar__btn" onclick="addBlock(${panel.id}, 'list')">Список</button>
      <button type="button" class="add-block-bar__btn" onclick="addBlock(${panel.id}, 'tags')">Теги</button>
      <button type="button" class="add-block-bar__btn" onclick="addBlock(${panel.id}, 'link')">Ссылка</button>
      <button type="button" class="add-block-bar__btn" onclick="addBlock(${panel.id}, 'divider')">Разделитель</button>
      <button type="button" class="add-block-bar__btn" onclick="addBlock(${panel.id}, 'progress')">Прогресс</button>
    </div>`;

    div.innerHTML = html;
    return div;
  }

  function createBlockEditorHtml(panelId, block, bIdx) {
    const BLOCK_LABELS = {
      text: 'Текст',
      kv: 'Ключ-значение',
      qa: 'Вопрос-ответ',
      list: 'Список',
      tags: 'Теги',
      link: 'Ссылка',
      divider: 'Разделитель',
      progress: 'Прогресс',
    };
    let bHtml = `<div class="block-item">
      <div class="block-item__header">
        <span class="block-item__tag">${esc(BLOCK_LABELS[block.type] || block.type)}</span>
        <div class="block-item__actions">
          <button type="button" class="block-item__btn" onclick="moveBlock(${panelId}, ${bIdx}, -1)" title="Выше">↑</button>
          <button type="button" class="block-item__btn" onclick="moveBlock(${panelId}, ${bIdx}, 1)" title="Ниже">↓</button>
          <button type="button" class="block-item__btn block-item__btn--del" onclick="removeBlock(${panelId}, ${bIdx})" title="Удалить">Удалить</button>
        </div>
      </div>`;

    if (block.type === 'text') {
      bHtml += `<div class="block-item__grid-2" style="margin-bottom:6px;">
        <div>
          <label class="field__label">Style</label>
          <select class="field__select" onchange="updateBlockProp(${panelId}, ${bIdx}, 'style', this.value)">
            <option value="normal" ${block.style === 'normal' ? 'selected' : ''}>Normal Text</option>
            <option value="lead" ${block.style === 'lead' ? 'selected' : ''}>Bold / Accent Header</option>
            <option value="dim" ${block.style === 'dim' ? 'selected' : ''}>Muted / Dim</option>
          </select>
        </div>
      </div>
      <textarea class="field__textarea" placeholder="Text paragraph..."
        oninput="updateBlockProp(${panelId}, ${bIdx}, 'content', this.value)">${esc(block.content || '')}</textarea>`;

    } else if (block.type === 'kv') {
      bHtml += `<div class="block-item__grid-2">
        <div>
          <label class="field__label">Key (Label)</label>
          <input class="field__input" type="text" value="${esc(block.key)}" placeholder="CPU / MON / COMMAND"
            oninput="updateBlockProp(${panelId}, ${bIdx}, 'key', this.value)">
        </div>
        <div>
          <label class="field__label">Value</label>
          <input class="field__input" type="text" value="${esc(block.value)}" placeholder="Ryzen 7 / 19:00 MSK"
            oninput="updateBlockProp(${panelId}, ${bIdx}, 'value', this.value)">
        </div>
      </div>
      <label style="display:inline-flex; align-items:center; gap:6px; margin-top:6px; font-size:10px; color:var(--color-muted); cursor:pointer;">
        <input type="checkbox" ${block.highlight ? 'checked' : ''}
          onchange="updateBlockProp(${panelId}, ${bIdx}, 'highlight', this.checked)">
        <span>Highlight value (Accent)</span>
      </label>`;

    } else if (block.type === 'qa') {
      bHtml += `<div style="margin-bottom:6px;">
        <label class="field__label">Question (Q)</label>
        <input class="field__input" type="text" value="${esc(block.q || '')}" placeholder="Вопрос..."
          oninput="updateBlockProp(${panelId}, ${bIdx}, 'q', this.value)">
      </div>
      <div>
        <label class="field__label">Answer (A)</label>
        <input class="field__input" type="text" value="${esc(block.a || '')}" placeholder="Ответ..."
          oninput="updateBlockProp(${panelId}, ${bIdx}, 'a', this.value)">
      </div>`;

    } else if (block.type === 'list') {
      const rawItems = (block.items || []).join('\n');
      bHtml += `<div class="block-item__grid-2" style="margin-bottom:6px;">
        <div>
          <label class="field__label">Bullet Type</label>
          <select class="field__select" onchange="updateBlockProp(${panelId}, ${bIdx}, 'bullet', this.value)">
            <option value="num" ${block.bullet === 'num' ? 'selected' : ''}>Numbered (01, 02)</option>
            <option value="arrow" ${block.bullet === 'arrow' ? 'selected' : ''}>Arrow (→)</option>
            <option value="dot" ${block.bullet === 'dot' ? 'selected' : ''}>Bullet (•)</option>
            <option value="check" ${block.bullet === 'check' ? 'selected' : ''}>Checkmark [✓]</option>
          </select>
        </div>
      </div>
      <div>
        <label class="field__label">Items (1 per line)</label>
        <textarea class="field__textarea" placeholder="Item 1&#10;Item 2"
          oninput="updateBlockProp(${panelId}, ${bIdx}, 'items', this.value.split('\\n').filter(Boolean))">${esc(rawItems)}</textarea>
      </div>`;

    } else if (block.type === 'tags') {
      const rawTags = (block.tags || []).join(', ');
      bHtml += `<div>
        <label class="field__label">Tags (comma-separated)</label>
        <input class="field__input" type="text" value="${esc(rawTags)}" placeholder="ARCH LINUX, PYTHON, 1080P60"
          oninput="updateBlockProp(${panelId}, ${bIdx}, 'tags', this.value.split(',').map(s => s.trim()).filter(Boolean))">
      </div>`;

    } else if (block.type === 'link') {
      bHtml += `<div class="block-item__grid-2">
        <div>
          <label class="field__label">Link Label</label>
          <input class="field__input" type="text" value="${esc(block.label || '')}" placeholder="Discord / DonationAlerts"
            oninput="updateBlockProp(${panelId}, ${bIdx}, 'label', this.value)">
        </div>
        <div>
          <label class="field__label">Target URL</label>
          <input class="field__input" type="text" value="${esc(block.url || '')}" placeholder="https://..."
            oninput="updateBlockProp(${panelId}, ${bIdx}, 'url', this.value)">
        </div>
      </div>`;

    } else if (block.type === 'divider') {
      bHtml += `<div style="font-size:10px; color:var(--color-muted); padding:4px 0;">Solid TUI Separator Line (1px)</div>`;

    } else if (block.type === 'progress') {
      bHtml += `<div class="block-item__grid-2" style="margin-bottom:6px;">
        <div>
          <label class="field__label">Goal Title</label>
          <input class="field__input" type="text" value="${esc(block.label || '')}" placeholder="Сбор на микрофон"
            oninput="updateBlockProp(${panelId}, ${bIdx}, 'label', this.value)">
        </div>
        <div>
          <label class="field__label">Currency / Unit</label>
          <input class="field__input" type="text" value="${esc(block.unit || '')}" placeholder="₽ / $ / subs"
            oninput="updateBlockProp(${panelId}, ${bIdx}, 'unit', this.value)">
        </div>
      </div>
      <div class="block-item__grid-2">
        <div>
          <label class="field__label">Current Progress</label>
          <input class="field__input" type="number" value="${esc(block.current)}"
            oninput="updateBlockProp(${panelId}, ${bIdx}, 'current', parseFloat(this.value) || 0)">
        </div>
        <div>
          <label class="field__label">Target Amount</label>
          <input class="field__input" type="number" value="${esc(block.target)}"
            oninput="updateBlockProp(${panelId}, ${bIdx}, 'target', parseFloat(this.value) || 1)">
        </div>
      </div>`;
    }

    bHtml += `</div>`;
    return bHtml;
  }

  // ──────────────────────────────────────────────
  // Helper Utilities
  // ──────────────────────────────────────────────
  function esc(str) {
    if (str === null || str === undefined) return '';
    const d = document.createElement('div');
    d.textContent = String(str);
    return d.innerHTML.replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function showToast(msg) {
    const el = document.getElementById('toast');
    el.textContent = msg;
    el.classList.add('is-visible');
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.remove('is-visible'), 2400);
  }

  // ──────────────────────────────────────────────
  // Initialization
  // ──────────────────────────────────────────────
  const restored = loadState();
  if (!restored) {
    window.resetToDefaults(true);
  } else {
    renderAll();
  }
  ensureCanvasFonts().then(() => {
    panels.forEach(p => renderPreview(p));
  });
  if (!urlThemeParam && window.SystemAPI) {
    SystemAPI.fetch('/health')
      .then(r => (r.ok ? r.json() : null))
      .then(data => {
        if (data && data.theme && document.documentElement.dataset.theme !== data.theme) {
          applyPanelsTheme(data.theme, true);
        }
      })
      .catch(() => {});
  }
})();

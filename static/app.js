/* LanChat 前端逻辑：原生 JavaScript，无任何构建依赖 */
(() => {
  'use strict';

  const STORAGE_KEY = 'lanchat.identity.v1';
  const MAX_NAME_LENGTH = 20;
  const MAX_QUEUE_ITEMS = 30;
  const GROUP_WINDOW_MS = 5 * 60 * 1000;
  const IMAGE_PREVIEW_LIMIT = 8 * 1024 * 1024;
  const MEDIA_EXTENSIONS = {
    image: new Set(['png', 'jpg', 'jpeg', 'jfif', 'gif', 'webp', 'bmp', 'svg', 'avif', 'heic', 'heif', 'ico']),
    video: new Set(['mp4', 'm4v', 'mov', 'webm', 'ogv', 'mkv', 'avi', 'flv', '3gp', 'ts']),
    audio: new Set(['mp3', 'wav', 'ogg', 'oga', 'm4a', 'aac', 'flac', 'opus', 'weba', 'amr', 'mid', 'midi']),
  };

  const AVATAR_PALETTES = [
    ['#128579', '#0b665d'],
    ['#3d7fd9', '#285cb0'],
    ['#8767d6', '#6444b2'],
    ['#d4762e', '#b0551b'],
    ['#d35b78', '#ac3c59'],
    ['#2d9a6f', '#1b7652'],
    ['#4b7d9a', '#335d76'],
    ['#ad693d', '#874a25'],
  ];

  const el = {};
  let queueSeq = 0;

  const state = {
    identity: { id: '', name: '' },
    online: [],
    messages: [],
    messageIds: new Set(),
    ws: null,
    connState: 'connecting',
    reconnectAttempts: 0,
    reconnectTimer: null,
    cache: null,
    join: null,
    joinTarget: '',
    queue: [],
    isSending: false,
    isClearing: false,
    handledClearEvents: new Set(),
    dragDepth: 0,
    sidebarOpen: false,
  };

  let mobileMq = null;

  // ------------------------------------------------------------------------
  // 小工具
  // ------------------------------------------------------------------------
  function iconSvg(name) {
    return `<svg class="icon" aria-hidden="true"><use href="#i-${name}"></use></svg>`;
  }

  function randomId() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') {
      return window.crypto.randomUUID();
    }
    const bytes = new Uint8Array(16);
    if (window.crypto && typeof window.crypto.getRandomValues === 'function') {
      window.crypto.getRandomValues(bytes);
    } else {
      for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
    }
    return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
  }

  function sanitizeName(value) {
    return String(value == null ? '' : value)
      .replace(/[\u0000-\u001f\u007f]/g, '')
      .replace(/\s+/g, ' ')
      .trim()
      .slice(0, MAX_NAME_LENGTH);
  }

  function defaultDeviceName() {
    const ua = navigator.userAgent || '';
    let prefix = '电脑';
    if (/iPad|Tablet/i.test(ua)) prefix = '平板';
    else if (/Mobi|Android|iPhone/i.test(ua)) prefix = '手机';
    const token = randomId().replace(/[^a-zA-Z0-9]/g, '').slice(0, 4).toUpperCase().padEnd(4, '0');
    return `${prefix}-${token}`;
  }

  function saveIdentity(identity) {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(identity));
    } catch (error) {
      /* 隐私模式等场景下 localStorage 不可用，退化为仅当前页面有效的内存身份 */
    }
  }

  function loadIdentity() {
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        const id = parsed && typeof parsed.id === 'string' && /^[A-Za-z0-9_-]{4,64}$/.test(parsed.id)
          ? parsed.id
          : randomId();
        const name = sanitizeName(parsed && parsed.name) || defaultDeviceName();
        const identity = { id, name };
        saveIdentity(identity);
        return identity;
      }
    } catch (error) {
      /* 读取失败时重新生成身份 */
    }
    const identity = { id: randomId(), name: defaultDeviceName() };
    saveIdentity(identity);
    return identity;
  }

  function hashString(text) {
    let hash = 2166136261;
    const value = String(text || '');
    for (let i = 0; i < value.length; i += 1) {
      hash ^= value.charCodeAt(i);
      hash = Math.imul(hash, 16777619);
    }
    return hash >>> 0;
  }

  function paintAvatar(node, id, name) {
    if (!node) return;
    const palette = AVATAR_PALETTES[hashString(id) % AVATAR_PALETTES.length];
    node.style.setProperty('--avatar-a', palette[0]);
    node.style.setProperty('--avatar-b', palette[1]);
    const first = Array.from(String(name || '').trim())[0];
    node.textContent = first ? first.toUpperCase() : '?';
  }

  function formatBytes(bytes) {
    const value = Number(bytes);
    if (!Number.isFinite(value) || value < 0) return '0 B';
    if (value < 1024) return `${Math.round(value)} B`;
    const units = ['KB', 'MB', 'GB', 'TB'];
    let current = value;
    let unitIndex = -1;
    do {
      current /= 1024;
      unitIndex += 1;
    } while (current >= 1024 && unitIndex < units.length - 1);
    let rounded;
    if (current >= 100) rounded = Math.round(current).toString();
    else if (current >= 10) rounded = current.toFixed(1).replace(/\.0$/, '');
    else rounded = current.toFixed(2).replace(/\.?0+$/, '');
    return `${rounded} ${units[unitIndex]}`;
  }

  function extensionLabel(fileName) {
    const match = /\.([A-Za-z0-9]{1,5})$/.exec(String(fileName || '').trim());
    return match ? match[1].toUpperCase() : 'FILE';
  }

  function parseTimestamp(value) {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? null : date;
  }

  function sameDay(a, b) {
    return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
  }

  function formatClock(date) {
    return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
  }

  function formatDayLabel(date) {
    const today = new Date();
    const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
    if (sameDay(date, today)) return '今天';
    if (sameDay(date, yesterday)) return '昨天';
    if (date.getFullYear() === today.getFullYear()) return `${date.getMonth() + 1}月${date.getDate()}日`;
    return `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日`;
  }

  function prefersReducedMotion() {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  }

  function extractErrorMessage(data, status) {
    if (data) {
      if (typeof data.detail === 'string' && data.detail) return data.detail;
      if (typeof data.message === 'string' && data.message) return data.message;
      if (Array.isArray(data.detail) && data.detail[0] && typeof data.detail[0].msg === 'string') {
        return data.detail[0].msg;
      }
    }
    if (status === 413) return '文件超过大小上限';
    if (status === 409) return '缓存已被清除，请重新发送';
    if (status === 404) return '文件不存在或已被清除';
    if (status === 0) return '网络错误，请检查连接';
    return `请求失败（HTTP ${status}）`;
  }

  function isRenderableMessage(message) {
    return Boolean(
      message &&
        typeof message === 'object' &&
        (message.type === 'text' || message.type === 'file') &&
        typeof message.content === 'string' &&
        typeof message.timestamp === 'string'
    );
  }

  // ------------------------------------------------------------------------
  // Toast 提示
  // ------------------------------------------------------------------------
  function showToast(message, type = 'info', duration = 3800) {
    if (!el.toastRegion) return;
    const kind = type === 'success' || type === 'error' ? type : 'info';
    while (el.toastRegion.children.length >= 4) {
      el.toastRegion.firstElementChild.remove();
    }
    const toast = document.createElement('div');
    toast.className = `toast toast-${kind}`;
    if (kind === 'error') toast.setAttribute('role', 'alert');

    const iconWrap = document.createElement('span');
    iconWrap.className = 'toast-icon';
    iconWrap.innerHTML = iconSvg(kind === 'success' ? 'check' : kind === 'error' ? 'alert' : 'info');

    const text = document.createElement('span');
    text.className = 'toast-message';
    text.textContent = String(message);

    toast.append(iconWrap, text);
    el.toastRegion.appendChild(toast);

    window.setTimeout(() => {
      toast.classList.add('is-leaving');
      window.setTimeout(() => toast.remove(), 230);
    }, Math.max(1200, duration));
  }

  // ------------------------------------------------------------------------
  // 消息渲染
  // ------------------------------------------------------------------------
  function createEmptyState() {
    const wrap = document.createElement('div');
    wrap.className = 'empty-state';
    wrap.innerHTML = `
      <div class="empty-art" aria-hidden="true">
        <svg viewBox="0 0 160 126" fill="none" xmlns="http://www.w3.org/2000/svg">
          <circle cx="84" cy="61" r="50" fill="#E1F1ED"/>
          <circle cx="36" cy="30" r="6" fill="#F2D6A8" fill-opacity=".9"/>
          <circle cx="135" cy="91" r="9" fill="#D6EAE5"/>
          <rect x="27" y="33" width="76" height="48" rx="17" fill="#FFFFFF" stroke="#CFE2DD" stroke-width="2"/>
          <path d="M45 81v14l16-14" fill="#FFFFFF"/>
          <path d="M45 81v14l16-14" stroke="#CFE2DD" stroke-width="2" stroke-linejoin="round"/>
          <path d="M45 80h16" stroke="#FFFFFF" stroke-width="3"/>
          <circle cx="49" cy="57" r="3.3" fill="#0E7A6F"/>
          <circle cx="63" cy="57" r="3.3" fill="#0E7A6F" fill-opacity=".7"/>
          <circle cx="77" cy="57" r="3.3" fill="#0E7A6F" fill-opacity=".4"/>
          <rect x="92" y="46" width="42" height="34" rx="13" fill="#0F7C70"/>
          <path d="M121 80v12l-14-12" fill="#0F7C70"/>
          <path d="M104 59h18M104 66h11" stroke="#FFFFFF" stroke-width="2.4" stroke-linecap="round" stroke-opacity=".92"/>
          <g transform="rotate(22 122 38)">
            <rect x="111" y="26" width="24" height="22" rx="7" fill="#FFFFFF" stroke="#B8D8D1" stroke-width="2"/>
            <path d="M119 32h8M119 37h6" stroke="#0E7A6F" stroke-width="2" stroke-linecap="round" stroke-opacity=".75"/>
          </g>
        </svg>
      </div>
      <h3>还没有消息</h3>
      <p>发一句话，或把文件拖到下方。<br>同一局域网内的设备会立刻收到。</p>
      <div class="empty-chips" aria-hidden="true">
        <span class="empty-chip">${iconSvg('send')}实时文本</span>
        <span class="empty-chip">${iconSvg('paperclip')}文件直传</span>
        <span class="empty-chip">${iconSvg('database')}历史回放</span>
      </div>
    `;
    return wrap;
  }

  function needsDateDivider(prevMessage, message) {
    const date = parseTimestamp(message.timestamp);
    if (!date) return false;
    const prevDate = prevMessage ? parseTimestamp(prevMessage.timestamp) : null;
    return !prevDate || !sameDay(prevDate, date);
  }

  function isGrouped(prevMessage, message) {
    if (!prevMessage || prevMessage.from !== message.from) return false;
    const prevDate = parseTimestamp(prevMessage.timestamp);
    const date = parseTimestamp(message.timestamp);
    if (!prevDate || !date || !sameDay(prevDate, date)) return false;
    const diff = date.getTime() - prevDate.getTime();
    return diff >= 0 && diff < GROUP_WINDOW_MS;
  }

  function createDateDivider(message) {
    const date = parseTimestamp(message.timestamp);
    const divider = document.createElement('div');
    divider.className = 'date-divider';
    const label = document.createElement('span');
    label.textContent = date ? formatDayLabel(date) : '';
    divider.appendChild(label);
    return divider;
  }

  function createTextBubble(message) {
    const bubble = document.createElement('div');
    bubble.className = 'bubble bubble-text';
    bubble.textContent = String(message.content == null ? '' : message.content);
    return bubble;
  }

  function fileDownloadUrl(message) {
    return typeof message.download_url === 'string' && /^\/api\/files\/[0-9a-f]{32}$/.test(message.download_url)
      ? message.download_url
      : '';
  }

  function mediaKind(message) {
    if (!fileDownloadUrl(message)) return '';
    const mime = String(message.mime || '').toLowerCase();
    if (mime.indexOf('image/') === 0) return 'image';
    if (mime.indexOf('video/') === 0) return 'video';
    if (mime.indexOf('audio/') === 0) return 'audio';
    const name = String(message.file_name || message.content || '');
    const match = /\.([A-Za-z0-9]{1,5})$/.exec(name);
    const ext = match ? match[1].toLowerCase() : '';
    if (!ext) return '';
    if (MEDIA_EXTENSIONS.image.has(ext)) return 'image';
    if (MEDIA_EXTENSIONS.video.has(ext)) return 'video';
    if (MEDIA_EXTENSIONS.audio.has(ext)) return 'audio';
    return '';
  }

  // ---- 图片灯箱 ----
  function openLightbox(message, fileName) {
    const base = fileDownloadUrl(message);
    if (!base || !el.lightbox) return;
    el.lightboxImg.src = `${base}?inline=1`;
    el.lightboxImg.alt = fileName;
    el.lightboxName.textContent = `${fileName} · ${formatBytes(message.size)}`;
    el.lightboxDownload.href = base;
    el.lightboxDownload.setAttribute('download', fileName);
    if (typeof el.lightbox.showModal === 'function') {
      if (!el.lightbox.open) el.lightbox.showModal();
      window.setTimeout(() => {
        if (el.lightbox.open) el.lightboxCloseBtn.focus();
      }, 0);
    } else {
      window.open(`${base}?inline=1`, '_blank', 'noopener');
    }
  }

  function closeLightbox() {
    if (!el.lightbox || !el.lightbox.open) return;
    el.lightbox.close();
  }

  // ---- 视频缩略图：进入视口后加载元数据，跳到首帧附近截到 canvas 作为 poster ----
  function applyVideoAspect(video) {
    const wrap = video.closest('.media-video-wrap');
    if (wrap && video.videoWidth > 0 && video.videoHeight > 0) {
      wrap.style.aspectRatio = `${video.videoWidth} / ${video.videoHeight}`;
    }
  }

  let videoObserver = null;

  function initVideoPreview(video) {
    if (!video || video.dataset.mediaReady === '1') return;
    video.dataset.mediaReady = '1';
    const src = video.dataset.src || '';
    if (!src) return;
    const wrap = video.closest('.media-video-wrap');
    let captured = false;
    let seekRequested = false;

    const capturePoster = () => {
      if (captured || !video.videoWidth || !video.videoHeight) return;
      try {
        const maxSide = 480;
        const scale = Math.min(1, maxSide / Math.max(video.videoWidth, video.videoHeight));
        const canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
        canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
        const context = canvas.getContext('2d');
        if (!context) return;
        context.drawImage(video, 0, 0, canvas.width, canvas.height);
        video.poster = canvas.toDataURL('image/jpeg', 0.74);
        captured = true;
      } catch (error) {
        /* 截帧失败时保留视频首帧 */
      }
    };

    video.addEventListener('loadedmetadata', () => {
      applyVideoAspect(video);
      const duration = Number(video.duration);
      const target = Number.isFinite(duration) && duration > 0.15 ? Math.min(0.2, duration / 3) : 0;
      if (target > 0.02) {
        seekRequested = true;
        try {
          video.currentTime = target;
        } catch (error) {
          seekRequested = false;
        }
      }
    }, { once: true });

    video.addEventListener('loadeddata', () => {
      applyVideoAspect(video);
      if (!seekRequested) capturePoster();
    }, { once: true });

    video.addEventListener('seeked', () => {
      if (seekRequested) capturePoster();
    }, { once: true });

    video.addEventListener('error', () => {
      if (!wrap) return;
      wrap.classList.add('is-failed');
      const hint = wrap.querySelector('.media-fallback');
      if (hint) hint.hidden = false;
    });

    video.addEventListener('play', () => {
      if (!wrap) return;
      wrap.classList.add('is-playing');
      wrap.classList.add('has-started');
    });

    video.preload = 'metadata';
    video.src = src;
    try {
      video.load();
    } catch (error) {
      /* 忽略 */
    }
  }

  function createVideoObserver() {
    if (typeof window.IntersectionObserver !== 'function') return null;
    return new window.IntersectionObserver((entries, observer) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        observer.unobserve(entry.target);
        initVideoPreview(entry.target);
      }
    }, { root: null, rootMargin: '160px 0px', threshold: 0.01 });
  }

  function resetVideoObserver() {
    if (videoObserver) {
      try {
        videoObserver.disconnect();
      } catch (error) {
        /* 忽略 */
      }
    }
    videoObserver = createVideoObserver();
  }

  function queueVideoPreview(video) {
    if (!videoObserver) {
      initVideoPreview(video);
      return;
    }
    window.requestAnimationFrame(() => {
      if (!video.isConnected) {
        initVideoPreview(video);
        return;
      }
      videoObserver.observe(video);
    });
  }

  function disposeRenderedMedia() {
    if (!el.messagesInner) return;
    for (const node of el.messagesInner.querySelectorAll('video, audio')) {
      try {
        node.pause();
        node.removeAttribute('src');
        node.load();
      } catch (error) {
        /* 忽略 */
      }
    }
  }

  function createMediaPreview(message, kind, fileName, baseUrl) {
    const inlineUrl = `${baseUrl}?inline=1`;

    if (kind === 'image') {
      const preview = document.createElement('div');
      preview.className = 'media-preview';
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'media-image-btn';
      button.title = '点击查看大图';
      button.setAttribute('aria-label', `查看大图 ${fileName}`);
      const img = document.createElement('img');
      img.className = 'media-image';
      img.src = inlineUrl;
      img.alt = fileName;
      img.loading = 'lazy';
      img.decoding = 'async';
      img.draggable = false;
      const fallback = document.createElement('p');
      fallback.className = 'media-fallback';
      fallback.textContent = '图片无法预览，可能是格式不受支持，请下载查看。';
      fallback.hidden = true;
      img.addEventListener('error', () => {
        button.hidden = true;
        fallback.hidden = false;
      });
      button.addEventListener('click', () => openLightbox(message, fileName));
      button.appendChild(img);
      preview.append(button, fallback);
      return preview;
    }

    if (kind === 'video') {
      const wrap = document.createElement('div');
      wrap.className = 'media-video-wrap';
      const video = document.createElement('video');
      video.className = 'media-video';
      video.controls = true;
      video.playsInline = true;
      video.preload = 'none';
      video.dataset.src = inlineUrl;
      const playBtn = document.createElement('button');
      playBtn.type = 'button';
      playBtn.className = 'video-play-btn';
      playBtn.setAttribute('aria-label', `播放视频 ${fileName}`);
      playBtn.innerHTML = iconSvg('play');
      playBtn.addEventListener('click', () => {
        initVideoPreview(video);
        try {
          const promise = video.play();
          if (promise && typeof promise.catch === 'function') promise.catch(() => {});
        } catch (error) {
          /* 忽略 */
        }
      });
      const fallback = document.createElement('p');
      fallback.className = 'media-fallback';
      fallback.textContent = '当前浏览器无法播放该视频，请下载后查看。';
      fallback.hidden = true;
      wrap.append(video, playBtn, fallback);
      queueVideoPreview(video);
      return wrap;
    }

    const wrap = document.createElement('div');
    wrap.className = 'media-audio-wrap';
    const badge = document.createElement('span');
    badge.className = 'media-audio-badge';
    badge.setAttribute('aria-hidden', 'true');
    badge.innerHTML = iconSvg('audio');
    const audio = document.createElement('audio');
    audio.className = 'media-audio';
    audio.controls = true;
    audio.preload = 'metadata';
    audio.src = inlineUrl;
    const fallback = document.createElement('p');
    fallback.className = 'media-fallback';
    fallback.textContent = '当前浏览器无法播放该音频，请下载后查看。';
    fallback.hidden = true;
    audio.addEventListener('error', () => {
      audio.hidden = true;
      fallback.hidden = false;
      wrap.classList.add('is-failed');
    });
    wrap.append(badge, audio, fallback);
    return wrap;
  }

  function createFileBubble(message) {
    const fileName = typeof message.file_name === 'string' && message.file_name
      ? message.file_name
      : (message.content || '未命名文件');
    const baseUrl = fileDownloadUrl(message);
    const kind = baseUrl ? mediaKind(message) : '';
    const bubble = document.createElement('div');
    bubble.className = `bubble bubble-file${kind ? ` bubble-media media-kind-${kind}` : ''}`;

    if (kind) bubble.appendChild(createMediaPreview(message, kind, fileName, baseUrl));

    const card = document.createElement('div');
    card.className = 'file-card';

    const badge = document.createElement('div');
    badge.className = 'file-badge';
    badge.textContent = extensionLabel(fileName);
    badge.setAttribute('aria-hidden', 'true');

    const info = document.createElement('div');
    info.className = 'file-info';

    const nameEl = document.createElement('div');
    nameEl.className = 'file-name';
    nameEl.textContent = fileName;
    nameEl.title = fileName;

    const sizeEl = document.createElement('div');
    sizeEl.className = 'file-size';
    sizeEl.textContent = formatBytes(message.size);

    info.append(nameEl, sizeEl);
    card.append(badge, info);

    if (baseUrl) {
      const link = document.createElement('a');
      link.className = 'file-download';
      link.href = baseUrl;
      link.download = fileName;
      link.title = '下载文件';
      link.setAttribute('aria-label', `下载 ${fileName}`);
      link.innerHTML = iconSvg('download');
      card.append(link);
    }

    bubble.appendChild(card);
    return bubble;
  }

  function createMessageElement(message, prevMessage) {
    const mine = message.from === state.identity.id;
    const grouped = isGrouped(prevMessage, message);

    const row = document.createElement('div');
    row.className = `msg-row ${mine ? 'is-mine' : 'is-other'}${grouped ? ' is-grouped' : ''}`;
    if (message.id) row.dataset.id = String(message.id);

    const senderName = mine ? (state.identity.name || '我') : (message.from_name || '未知设备');

    const avatar = document.createElement('div');
    avatar.className = `avatar msg-avatar${grouped ? ' is-ghost' : ''}`;
    paintAvatar(avatar, message.from, senderName);

    const stack = document.createElement('div');
    stack.className = 'msg-stack';

    const meta = document.createElement('div');
    meta.className = 'msg-meta';

    const author = document.createElement('span');
    author.className = 'msg-author';
    author.textContent = mine ? '我' : senderName;

    const time = document.createElement('time');
    time.className = 'msg-time';
    const date = parseTimestamp(message.timestamp);
    if (date) {
      time.dateTime = date.toISOString();
      time.textContent = formatClock(date);
      time.title = date.toLocaleString('zh-CN', { hour12: false });
    }

    meta.append(author, time);
    const bubble = message.type === 'file' ? createFileBubble(message) : createTextBubble(message);
    stack.append(meta, bubble);
    row.append(avatar, stack);
    return row;
  }

  function isNearBottom(threshold = 130) {
    const box = el.messages;
    return box.scrollHeight - box.scrollTop - box.clientHeight <= threshold;
  }

  function scrollToBottom(smooth) {
    const behavior = smooth && !prefersReducedMotion() ? 'smooth' : 'auto';
    el.messages.scrollTo({ top: el.messages.scrollHeight, behavior });
  }

  function updateScrollButton() {
    if (!el.scrollBottomBtn) return;
    const distance = el.messages.scrollHeight - el.messages.scrollTop - el.messages.clientHeight;
    el.scrollBottomBtn.hidden = !(state.messages.length > 0 && distance > 260);
  }

  function renderAllMessages(scrollToEnd) {
    const inner = el.messagesInner;
    disposeRenderedMedia();
    resetVideoObserver();
    inner.replaceChildren();
    inner.classList.add('is-batch');

    state.messageIds = new Set();
    if (!state.messages.length) {
      inner.appendChild(createEmptyState());
      window.requestAnimationFrame(() => {
        inner.classList.remove('is-batch');
        updateScrollButton();
      });
      return;
    }

    let prev = null;
    for (const message of state.messages) {
      if (!isRenderableMessage(message)) continue;
      if (needsDateDivider(prev, message)) inner.appendChild(createDateDivider(message));
      inner.appendChild(createMessageElement(message, prev));
      if (message.id) state.messageIds.add(message.id);
      prev = message;
    }

    window.requestAnimationFrame(() => {
      inner.classList.remove('is-batch');
      if (scrollToEnd) scrollToBottom(false);
      updateScrollButton();
    });
  }

  function appendIncomingMessage(message) {
    if (!isRenderableMessage(message)) return;
    if (message.id && state.messageIds.has(message.id)) return;

    const stickToBottom = isNearBottom() || message.from === state.identity.id;
    const prev = state.messages.length ? state.messages[state.messages.length - 1] : null;

    if (!state.messages.length) el.messagesInner.replaceChildren();
    if (needsDateDivider(prev, message)) el.messagesInner.appendChild(createDateDivider(message));
    el.messagesInner.appendChild(createMessageElement(message, prev));

    state.messages.push(message);
    if (message.id) state.messageIds.add(message.id);

    window.requestAnimationFrame(() => {
      if (stickToBottom) scrollToBottom(true);
      updateScrollButton();
    });
  }

  // ------------------------------------------------------------------------
  // 在线设备与缓存信息
  // ------------------------------------------------------------------------
  function renderOnline() {
    el.onlineCount.textContent = String(state.online.length);
    el.deviceList.replaceChildren();

    if (!state.online.length) {
      const placeholder = document.createElement('li');
      placeholder.className = 'device-placeholder';
      placeholder.textContent = state.connState === 'offline' ? '连接已断开，正在重连…' : '正在连接…';
      el.deviceList.appendChild(placeholder);
      return;
    }

    const sorted = [...state.online].sort((a, b) => {
      const aSelf = a.id === state.identity.id;
      const bSelf = b.id === state.identity.id;
      if (aSelf !== bSelf) return aSelf ? -1 : 1;
      return String(a.name || '').localeCompare(String(b.name || ''), 'zh-CN');
    });

    for (const user of sorted) {
      const mine = user.id === state.identity.id;
      const displayName = mine ? state.identity.name : (user.name || '未命名设备');

      const item = document.createElement('li');
      item.className = `device-item${mine ? ' is-self' : ''}`;

      const avatarWrap = document.createElement('div');
      avatarWrap.className = 'device-avatar-wrap';
      const avatar = document.createElement('div');
      avatar.className = 'avatar avatar-md';
      paintAvatar(avatar, user.id, displayName);
      const dot = document.createElement('span');
      dot.className = 'online-dot';
      dot.setAttribute('aria-hidden', 'true');
      avatarWrap.append(avatar, dot);

      const meta = document.createElement('div');
      meta.className = 'device-meta';
      const nameLine = document.createElement('div');
      nameLine.className = 'device-name-line';
      const nameEl = document.createElement('span');
      nameEl.className = 'device-name';
      nameEl.textContent = displayName;
      nameEl.title = displayName;
      nameLine.appendChild(nameEl);
      if (mine) {
        const tag = document.createElement('span');
        tag.className = 'self-tag';
        tag.textContent = '本机';
        nameLine.appendChild(tag);
      }

      const sub = document.createElement('div');
      sub.className = 'device-sub';
      const connections = Number(user.connections) || 1;
      if (mine) sub.textContent = connections > 1 ? `当前设备 · ${connections} 个窗口` : '当前设备';
      else sub.textContent = connections > 1 ? `在线 · ${connections} 个窗口` : '在线';

      meta.append(nameLine, sub);
      item.append(avatarWrap, meta);
      el.deviceList.appendChild(item);
    }
  }

  function updateSelfUI() {
    paintAvatar(el.meAvatar, state.identity.id, state.identity.name);
    if (document.activeElement !== el.nameInput) el.nameInput.value = state.identity.name;
  }

  function updateCacheUI() {
    const cache = state.cache;
    if (!cache) return;
    if (typeof cache.dir === 'string' && cache.dir) {
      el.cachePath.textContent = cache.dir;
      el.cachePath.title = cache.dir;
      el.clearDialogPath.textContent = cache.dir;
    }
    const replayLimit = Number(cache.replay_limit);
    if (Number.isFinite(replayLimit) && replayLimit > 0) el.replayLimit.textContent = String(replayLimit);
    const maxBytes = Number(cache.max_upload_bytes);
    if (Number.isFinite(maxBytes) && maxBytes > 0) el.maxUploadLabel.textContent = formatBytes(maxBytes);
  }

  // ------------------------------------------------------------------------
  // 扫码加入
  // ------------------------------------------------------------------------
  function recommendedJoinTarget(join) {
    if (!join) return 'lan';
    if (join.lan_available) return 'lan';
    if (join.mdns_enabled) return 'domain';
    return 'lan';
  }

  function joinUrlForTarget(join, target) {
    if (!join) return '';
    return target === 'domain' ? (join.domain_url || '') : (join.lan_url || '');
  }

  function applyJoinInfo(join) {
    if (!join || typeof join !== 'object') return;
    state.join = join;
    if (!state.joinTarget) state.joinTarget = recommendedJoinTarget(join);
    if (state.joinTarget === 'domain' && !join.mdns_enabled) {
      state.joinTarget = recommendedJoinTarget(join);
    }
    if (el.joinTargetDomain) {
      el.joinTargetDomain.disabled = !join.mdns_enabled;
      el.joinTargetDomain.title = join.mdns_enabled ? '' : 'mDNS 广播未启用，其他设备无法通过该域名访问';
    }
    if (el.joinBtn) el.joinBtn.title = `扫码加入：${join.recommended_url || join.lan_url || ''}`;
    if (el.joinDialog && el.joinDialog.open) renderJoinDialog();
  }

  async function refreshJoinInfo() {
    try {
      const response = await fetch('/api/join', { cache: 'no-store' });
      if (!response.ok) return null;
      const data = await response.json();
      if (data && data.ok) applyJoinInfo(data);
      return data;
    } catch (error) {
      return null;
    }
  }

  function renderJoinDialog() {
    const join = state.join;
    if (!join || !el.joinQrImg) return;
    let target = state.joinTarget || recommendedJoinTarget(join);
    if (target === 'domain' && !join.mdns_enabled) target = recommendedJoinTarget(join);
    state.joinTarget = target;

    const url = joinUrlForTarget(join, target) || '';
    const qrSrc = `/api/join/qr.svg?target=${encodeURIComponent(target)}`;
    if (el.joinQrImg.getAttribute('src') !== qrSrc) el.joinQrImg.src = qrSrc;
    el.joinUrlText.textContent = url || '—';
    el.joinUrlText.title = url || '';
    el.joinTargetLan.classList.toggle('is-active', target === 'lan');
    el.joinTargetDomain.classList.toggle('is-active', target === 'domain');
    el.joinTargetLan.setAttribute('aria-pressed', target === 'lan' ? 'true' : 'false');
    el.joinTargetDomain.setAttribute('aria-pressed', target === 'domain' ? 'true' : 'false');
    el.joinTargetDomain.disabled = !join.mdns_enabled;

    let warning = '';
    if (!join.lan_available) {
      warning = `未检测到可用的局域网 IP（当前为 ${join.lan_ip || '127.0.0.1'}）。请确认本机已连接 Wi-Fi 或网线；多网卡环境可用 --lan-ip 指定正确地址后重启。`;
    }
    el.joinWarning.textContent = warning;
    el.joinWarning.hidden = !warning;

    let footnote = '扫码设备需与本机处于同一局域网；首次访问如果弹出防火墙提示，请选择允许“专用网络”。';
    if (target === 'domain') {
      footnote = '部分 Android 或旧版 Windows 可能无法解析 mDNS 域名；打不开时请切换为“局域网 IP”二维码。';
    } else if (!join.mdns_enabled) {
      footnote = 'mDNS 广播未启用，请使用局域网 IP 二维码；扫码设备需与本机连接同一 Wi-Fi。';
    }
    el.joinFootnote.textContent = footnote;
  }

  async function openJoinDialog() {
    if (!state.join) await refreshJoinInfo();
    if (!state.join) {
      showToast('无法获取加入地址，请确认服务连接正常', 'error');
      return;
    }
    renderJoinDialog();
    if (typeof el.joinDialog.showModal === 'function') {
      if (!el.joinDialog.open) el.joinDialog.showModal();
      window.setTimeout(() => {
        if (el.joinDialog.open) el.joinCloseBtn.focus();
      }, 0);
    } else {
      showToast(`请在其他设备浏览器打开：${joinUrlForTarget(state.join, state.joinTarget)}`, 'info', 6000);
    }
  }

  function fallbackCopyText(text) {
    try {
      const area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', '');
      area.style.position = 'fixed';
      area.style.top = '-1000px';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.select();
      const ok = document.execCommand('copy');
      area.remove();
      return ok;
    } catch (error) {
      return false;
    }
  }

  async function copyJoinUrl() {
    const url = el.joinUrlText.textContent;
    if (!url || url === '—') return;
    let copied = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(url);
        copied = true;
      }
    } catch (error) {
      copied = false;
    }
    if (!copied) copied = fallbackCopyText(url);
    if (copied) showToast('链接已复制，可在其他设备浏览器中打开', 'success');
    else showToast('复制失败，请长按或手动选择链接复制', 'error');
  }

  function anyDialogOpen() {
    return Boolean(
      (el.clearDialog && el.clearDialog.open) ||
      (el.joinDialog && el.joinDialog.open) ||
      (el.lightbox && el.lightbox.open)
    );
  }

  // ------------------------------------------------------------------------
  // WebSocket 连接与事件
  // ------------------------------------------------------------------------
  function isSocketOpen() {
    return Boolean(state.ws && state.ws.readyState === WebSocket.OPEN);
  }

  function sendWsJson(payload) {
    if (!isSocketOpen()) return false;
    try {
      state.ws.send(JSON.stringify(payload));
      return true;
    } catch (error) {
      return false;
    }
  }

  function setConnectionState(next) {
    const value = next === 'online' || next === 'offline' ? next : 'connecting';
    const changed = state.connState !== value;
    state.connState = value;
    el.connPill.dataset.state = value;
    el.connText.textContent = value === 'online' ? '已连接' : value === 'offline' ? '重连中…' : '连接中';
    if (changed && !state.online.length) renderOnline();
  }

  function scheduleReconnect() {
    if (state.reconnectTimer) return;
    const delay = Math.min(5000, Math.round(700 * Math.pow(1.7, state.reconnectAttempts)));
    state.reconnectAttempts += 1;
    state.reconnectTimer = window.setTimeout(() => {
      state.reconnectTimer = null;
      connect();
    }, delay);
  }

  function onSocketDown() {
    state.online = [];
    setConnectionState('offline');
    renderOnline();
    scheduleReconnect();
  }

  function connect() {
    if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    if (state.reconnectTimer) {
      window.clearTimeout(state.reconnectTimer);
      state.reconnectTimer = null;
    }
    if (state.connState !== 'offline') setConnectionState('connecting');

    const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws';
    const params = new URLSearchParams({ client_id: state.identity.id, name: state.identity.name });
    const url = `${scheme}://${window.location.host}/ws?${params.toString()}`;

    let ws;
    try {
      ws = new WebSocket(url);
    } catch (error) {
      onSocketDown();
      return;
    }
    state.ws = ws;

    ws.addEventListener('open', () => {
      if (state.ws !== ws) return;
      state.reconnectAttempts = 0;
      // 真正的“已连接”状态在收到 init 快照（含历史与在线列表）后才切换。
    });

    ws.addEventListener('message', (event) => {
      if (state.ws !== ws) return;
      let payload;
      try {
        payload = JSON.parse(event.data);
      } catch (error) {
        return;
      }
      handleServerEvent(payload);
    });

    ws.addEventListener('close', () => {
      if (state.ws !== ws) return;
      state.ws = null;
      onSocketDown();
    });

    ws.addEventListener('error', () => {
      /* 浏览器会紧接着触发 close 事件，在那里统一重连 */
    });
  }

  function handleServerEvent(payload) {
    if (!payload || typeof payload !== 'object') return;
    switch (payload.type) {
      case 'init':
        handleInit(payload);
        break;
      case 'presence':
        state.online = Array.isArray(payload.online) ? payload.online : [];
        renderOnline();
        break;
      case 'message':
        if (payload.message) appendIncomingMessage(payload.message);
        break;
      case 'cache_cleared':
        applyCacheCleared(payload);
        break;
      case 'error':
        showToast(payload.message || '操作失败，请重试', 'error');
        break;
      case 'pong':
        break;
      default:
        break;
    }
  }

  function handleInit(payload) {
    const you = payload.you && typeof payload.you === 'object' ? payload.you : {};
    const nextId = typeof you.id === 'string' && /^[A-Za-z0-9_-]{4,64}$/.test(you.id)
      ? you.id
      : state.identity.id;
    const nextName = sanitizeName(you.name) || state.identity.name;
    if (nextId !== state.identity.id || nextName !== state.identity.name) {
      state.identity = { id: nextId, name: nextName };
      saveIdentity(state.identity);
    }

    state.online = Array.isArray(payload.online) ? payload.online : [];
    state.messages = (Array.isArray(payload.history) ? payload.history : []).filter(isRenderableMessage);
    state.cache = payload.cache && typeof payload.cache === 'object' ? payload.cache : state.cache;
    if (payload.join && typeof payload.join === 'object') applyJoinInfo(payload.join);

    updateSelfUI();
    updateCacheUI();
    renderOnline();
    renderAllMessages(true);
    setConnectionState('online');
  }

  // ------------------------------------------------------------------------
  // 设备名称
  // ------------------------------------------------------------------------
  function commitName() {
    const nextName = sanitizeName(el.nameInput.value);
    if (!nextName) {
      showToast('设备名称不能为空', 'error');
      el.nameInput.value = state.identity.name;
      return;
    }
    if (nextName === state.identity.name) {
      el.nameInput.value = nextName;
      return;
    }

    state.identity = { ...state.identity, name: nextName };
    saveIdentity(state.identity);
    el.nameInput.value = nextName;
    if (document.activeElement === el.nameInput) el.nameInput.blur();

    paintAvatar(el.meAvatar, state.identity.id, state.identity.name);
    const selfUser = state.online.find((user) => user.id === state.identity.id);
    if (selfUser) {
      selfUser.name = nextName;
      renderOnline();
    }
    // 在线时通过 WebSocket 立即通知服务端；离线时新名字会在重连参数中带上。
    if (isSocketOpen()) sendWsJson({ type: 'rename', name: nextName });
    showToast('设备名称已更新', 'success');
  }

  // ------------------------------------------------------------------------
  // 待发送文件队列与上传
  // ------------------------------------------------------------------------
  function nextQueueId() {
    queueSeq += 1;
    return `q${Date.now().toString(36)}${queueSeq.toString(36)}`;
  }

  function revokePreview(item) {
    if (item && item.previewUrl) {
      try {
        URL.revokeObjectURL(item.previewUrl);
      } catch (error) {
        /* 忽略 */
      }
      item.previewUrl = '';
    }
  }

  function queueStatusText(item) {
    const sizeText = formatBytes(item.file.size);
    if (item.status === 'uploading') {
      const percent = Math.min(99, Math.round((Number(item.progress) || 0) * 100));
      return `${sizeText} · 上传中 ${percent}%`;
    }
    if (item.status === 'error') return `发送失败：${item.error || '请重试'}`;
    if (item.status === 'done') return `${sizeText} · 已发送`;
    return `${sizeText} · 等待发送`;
  }

  function updateQueueTitle() {
    if (!state.queue.length) return;
    const total = state.queue.reduce((sum, item) => sum + (Number(item.file.size) || 0), 0);
    el.queueTitle.textContent = state.isSending
      ? `正在发送文件…（共 ${state.queue.length} 个，${formatBytes(total)}）`
      : `发送队列 · ${state.queue.length} 个文件（${formatBytes(total)}）`;
  }

  function applyQueueItemState(row, item) {
    if (!row || !item) return;
    row.classList.toggle('is-error', item.status === 'error');
    const bar = row.querySelector('.queue-progress > i');
    if (bar) {
      const percent = Math.min(100, Math.max(0, Math.round((Number(item.progress) || 0) * 100)));
      bar.style.width = `${percent}%`;
    }
    const status = row.querySelector('.queue-status-text');
    if (status) status.textContent = queueStatusText(item);
    const remove = row.querySelector('.queue-remove');
    if (remove) remove.disabled = state.isSending || item.status === 'uploading';
  }

  function createQueueItemElement(item) {
    const row = document.createElement('div');
    row.className = 'queue-item';
    row.dataset.queueId = item.localId;

    let visual;
    if (item.previewUrl) {
      visual = document.createElement('img');
      visual.className = 'queue-thumb';
      visual.src = item.previewUrl;
      visual.alt = '';
    } else {
      visual = document.createElement('div');
      visual.className = 'queue-file-icon';
      visual.textContent = extensionLabel(item.file.name);
      visual.setAttribute('aria-hidden', 'true');
    }

    const main = document.createElement('div');
    main.className = 'queue-main';

    const name = document.createElement('div');
    name.className = 'queue-name';
    name.textContent = item.file.name;
    name.title = item.file.name;

    const meta = document.createElement('div');
    meta.className = 'queue-meta';
    const status = document.createElement('span');
    status.className = 'queue-status-text';
    meta.appendChild(status);

    const progress = document.createElement('div');
    progress.className = 'queue-progress';
    const bar = document.createElement('i');
    progress.appendChild(bar);
    main.append(name, meta, progress);

    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'queue-remove';
    remove.title = '移除';
    remove.setAttribute('aria-label', `移除 ${item.file.name}`);
    remove.innerHTML = iconSvg('close');
    remove.addEventListener('click', () => {
      if (state.isSending || item.status === 'uploading') return;
      dropQueueItem(item, true);
    });

    row.append(visual, main, remove);
    applyQueueItemState(row, item);
    return row;
  }

  function renderQueue() {
    if (!state.queue.length) {
      el.fileQueue.hidden = true;
      el.queueList.replaceChildren();
      updateSendButton();
      return;
    }
    el.fileQueue.hidden = false;
    updateQueueTitle();
    el.queueList.replaceChildren(...state.queue.map(createQueueItemElement));
    updateSendButton();
  }

  function syncQueueItem(item) {
    updateQueueTitle();
    const row = el.queueList.querySelector(`[data-queue-id="${item.localId}"]`);
    if (row) applyQueueItemState(row, item);
    else renderQueue();
    updateSendButton();
  }

  function dropQueueItem(item, rerender = true) {
    const index = state.queue.indexOf(item);
    if (index === -1) return;
    state.queue.splice(index, 1);
    revokePreview(item);
    if (rerender) renderQueue();
  }

  function addFiles(fileList) {
    if (state.isSending) {
      showToast('文件正在发送中，请稍候', 'info');
      return;
    }
    const incoming = Array.from(fileList || []).filter(Boolean);
    if (!incoming.length) return;

    const maxBytes = Number(state.cache && state.cache.max_upload_bytes) || 0;
    let added = 0;
    let tooLarge = 0;
    let overflow = 0;

    for (const file of incoming) {
      if (state.queue.length >= MAX_QUEUE_ITEMS) {
        overflow += 1;
        continue;
      }
      if (maxBytes > 0 && file.size > maxBytes) {
        tooLarge += 1;
        continue;
      }
      const item = {
        localId: nextQueueId(),
        file,
        status: 'pending',
        progress: 0,
        error: '',
        previewUrl: '',
      };
      if (
        file.type &&
        file.type.indexOf('image/') === 0 &&
        file.size <= IMAGE_PREVIEW_LIMIT &&
        typeof URL !== 'undefined' &&
        typeof URL.createObjectURL === 'function'
      ) {
        try {
          item.previewUrl = URL.createObjectURL(file);
        } catch (error) {
          item.previewUrl = '';
        }
      }
      state.queue.push(item);
      added += 1;
    }

    if (added > 0) renderQueue();
    if (tooLarge > 0) {
      showToast(`${tooLarge} 个文件超过单文件上限 ${formatBytes(maxBytes)}，未加入队列`, 'error');
    }
    if (overflow > 0) {
      showToast(`一次最多添加 ${MAX_QUEUE_ITEMS} 个文件，${overflow} 个未加入队列`, 'error');
    }
  }

  function autoGrowInput() {
    const input = el.messageInput;
    input.style.height = 'auto';
    const maxHeight = window.innerWidth <= 880 ? 120 : 144;
    if (input.value) input.style.height = `${Math.min(input.scrollHeight, maxHeight)}px`;
  }

  function updateSendButton() {
    const hasText = el.messageInput.value.trim().length > 0;
    const pendingCount = state.queue.filter(
      (item) => item.status === 'pending' || item.status === 'error'
    ).length;
    const canSend = hasText || pendingCount > 0;

    el.sendBtn.disabled = state.isSending || !canSend;
    el.sendBtn.classList.toggle('is-loading', state.isSending);
    el.sendLabel.textContent = state.isSending ? '发送中' : '发送';
    el.sendBtn.setAttribute('aria-label', state.isSending ? '正在发送' : '发送消息或文件');
  }

  function uploadQueueItem(item) {
    return new Promise((resolve) => {
      item.status = 'uploading';
      item.progress = 0;
      item.error = '';
      syncQueueItem(item);

      const xhr = new XMLHttpRequest();
      let settled = false;
      const finish = (ok) => {
        if (settled) return;
        settled = true;
        resolve(ok);
      };
      const fail = (message) => {
        if (settled) return;
        item.status = 'error';
        item.error = message;
        item.progress = 0;
        syncQueueItem(item);
        finish(false);
      };

      xhr.open('POST', '/api/upload', true);
      xhr.upload.addEventListener('progress', (event) => {
        if (settled || item.status !== 'uploading') return;
        if (event.lengthComputable && event.total > 0) {
          item.progress = Math.min(0.99, event.loaded / event.total);
          syncQueueItem(item);
        }
      });
      xhr.addEventListener('load', () => {
        let data = null;
        try {
          data = JSON.parse(xhr.responseText);
        } catch (error) {
          data = null;
        }
        if (xhr.status >= 200 && xhr.status < 300) {
          // 文件消息由 WebSocket 广播回来；这里只把已成功的队列项移除。
          dropQueueItem(item, false);
          finish(true);
        } else {
          fail(extractErrorMessage(data, xhr.status));
        }
      });
      xhr.addEventListener('error', () => fail('网络错误，请检查连接'));
      xhr.addEventListener('timeout', () => fail('上传超时，请重试'));
      xhr.addEventListener('abort', () => fail('上传已取消'));

      const form = new FormData();
      form.append('file', item.file, item.file.name);
      form.append('from_id', state.identity.id);
      form.append('from_name', state.identity.name);
      form.append('to', 'all');
      try {
        xhr.send(form);
      } catch (error) {
        fail('无法发起上传');
      }
    });
  }

  async function handleSend() {
    if (state.isSending) return;

    const text = el.messageInput.value.trim();
    const pending = state.queue.filter((item) => item.status === 'pending' || item.status === 'error');
    if (!text && !pending.length) {
      updateSendButton();
      return;
    }
    if (!isSocketOpen()) {
      showToast('连接已断开，正在重连，请稍后再试', 'error');
      return;
    }

    state.isSending = true;
    el.attachBtn.disabled = true;
    for (const item of pending) {
      item.status = 'pending';
      item.error = '';
      item.progress = 0;
    }
    renderQueue();

    try {
      // 先发文本，再按队列顺序逐个上传文件；上传成功与否由 WebSocket 回显生成消息气泡。
      if (text) {
        const sent = sendWsJson({ type: 'text', content: text, to: 'all' });
        if (sent) {
          el.messageInput.value = '';
          autoGrowInput();
        } else {
          showToast('文本消息发送失败，请稍后重试', 'error');
        }
      }

      for (const item of pending) {
        if (!isSocketOpen()) {
          item.status = 'error';
          item.error = '连接已断开，请稍后重试';
          syncQueueItem(item);
          continue;
        }
        await uploadQueueItem(item);
      }
    } finally {
      state.isSending = false;
      el.attachBtn.disabled = false;
      renderQueue();
      updateSendButton();
    }
  }

  // ------------------------------------------------------------------------
  // 清除缓存
  // ------------------------------------------------------------------------
  function setClearingUI(clearing) {
    state.isClearing = clearing;
    el.clearConfirmBtn.disabled = clearing;
    el.clearCancelBtn.disabled = clearing;
    el.clearCacheBtn.disabled = clearing;
    el.clearConfirmLabel.textContent = clearing ? '正在清除…' : '确认清除';
  }

  function openClearDialog() {
    if (state.isClearing) return;
    el.clearDialogPath.textContent = (state.cache && state.cache.dir) || '（连接服务后显示）';
    if (typeof el.clearDialog.showModal === 'function') {
      if (!el.clearDialog.open) el.clearDialog.showModal();
      window.setTimeout(() => {
        if (el.clearDialog.open) el.clearCancelBtn.focus();
      }, 0);
    } else if (window.confirm('将清空聊天记录和已上传文件，且不可恢复。确定继续吗？')) {
      confirmClearCache();
    }
  }

  function applyCacheCleared(payload) {
    const eventId = typeof payload.event_id === 'string' ? payload.event_id : '';
    if (eventId) {
      if (state.handledClearEvents.has(eventId)) return;
      state.handledClearEvents.add(eventId);
      if (state.handledClearEvents.size > 60) {
        const oldest = state.handledClearEvents.values().next().value;
        state.handledClearEvents.delete(oldest);
      }
    }

    // 服务端已清空历史：立即同步清空当前页面，不论事件来自本机 HTTP 响应还是其他设备的广播。
    state.messages = [];
    state.messageIds = new Set();
    closeLightbox();
    renderAllMessages(false);

    if (el.clearDialog.open) {
      try {
        el.clearDialog.close();
      } catch (error) {
        /* 忽略 */
      }
    }

    const messagesRemoved = Number(payload.messages_removed) || 0;
    const filesRemoved = Number(payload.files_removed) || 0;
    const scope = payload.scope || 'all';
    let scopeText = '聊天记录和已上传文件';
    if (scope === 'messages') scopeText = '聊天记录';
    else if (scope === 'files') scopeText = '已上传文件';
    showToast(
      `缓存已清除：${scopeText}已清空（${messagesRemoved} 条消息、${filesRemoved} 个文件）`,
      'success',
      5200
    );
  }

  async function confirmClearCache() {
    if (state.isClearing) return;
    setClearingUI(true);
    try {
      const response = await fetch('/api/cache/clear', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ scope: 'all' }),
        cache: 'no-store',
      });
      let data = null;
      try {
        data = await response.json();
      } catch (error) {
        data = null;
      }
      if (!response.ok) throw new Error(extractErrorMessage(data, response.status));

      // 若 WebSocket 广播先到，这里会因 event_id 去重；若广播丢失，则由 HTTP 响应兜底清空。
      applyCacheCleared({
        event_id: data.event_id,
        scope: data.scope,
        messages_removed: data.messages_removed,
        files_removed: data.files_removed,
        timestamp: data.timestamp,
      });
    } catch (error) {
      showToast(`清除缓存失败：${error && error.message ? error.message : '网络错误'}`, 'error');
    } finally {
      setClearingUI(false);
    }
  }

  // ------------------------------------------------------------------------
  // 移动端抽屉
  // ------------------------------------------------------------------------
  function isMobileLayout() {
    return Boolean(mobileMq && mobileMq.matches);
  }

  function openSidebar() {
    if (!isMobileLayout()) return;
    state.sidebarOpen = true;
    el.sidebar.inert = false;
    el.sidebar.classList.add('is-open');
    el.sidebarOverlay.classList.add('is-visible');
    el.openSidebarBtn.setAttribute('aria-expanded', 'true');
    window.setTimeout(() => {
      if (state.sidebarOpen) el.closeSidebarBtn.focus();
    }, 40);
  }

  function closeSidebar(restoreFocus = true) {
    if (!state.sidebarOpen) return;
    state.sidebarOpen = false;
    el.sidebar.classList.remove('is-open');
    el.sidebarOverlay.classList.remove('is-visible');
    el.openSidebarBtn.setAttribute('aria-expanded', 'false');
    if (isMobileLayout()) el.sidebar.inert = true;
    if (restoreFocus) el.openSidebarBtn.focus();
  }

  function syncSidebarLayout() {
    if (isMobileLayout()) {
      el.sidebar.inert = !state.sidebarOpen;
      el.sidebar.classList.toggle('is-open', state.sidebarOpen);
      el.sidebarOverlay.classList.toggle('is-visible', state.sidebarOpen);
    } else {
      state.sidebarOpen = false;
      el.sidebar.inert = false;
      el.sidebar.classList.remove('is-open');
      el.sidebarOverlay.classList.remove('is-visible');
      el.openSidebarBtn.setAttribute('aria-expanded', 'false');
    }
  }

  // ------------------------------------------------------------------------
  // 拖拽 / 粘贴文件
  // ------------------------------------------------------------------------
  function dragHasFiles(event) {
    const dt = event.dataTransfer;
    if (!dt) return false;
    if (dt.types) {
      for (let i = 0; i < dt.types.length; i += 1) {
        if (dt.types[i] === 'Files') return true;
      }
    }
    return false;
  }

  function clearDragState() {
    state.dragDepth = 0;
    el.composer.classList.remove('is-dragover');
  }

  function bindDragAndDrop() {
    el.composer.addEventListener('dragenter', (event) => {
      if (!dragHasFiles(event)) return;
      event.preventDefault();
      if (state.isSending) return;
      state.dragDepth += 1;
      el.composer.classList.add('is-dragover');
    });

    el.composer.addEventListener('dragover', (event) => {
      if (!dragHasFiles(event)) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.dataTransfer) event.dataTransfer.dropEffect = state.isSending ? 'none' : 'copy';
    });

    el.composer.addEventListener('dragleave', () => {
      if (state.dragDepth === 0) return;
      state.dragDepth -= 1;
      if (state.dragDepth === 0) el.composer.classList.remove('is-dragover');
    });

    el.composer.addEventListener('drop', (event) => {
      if (!dragHasFiles(event)) return;
      event.preventDefault();
      event.stopPropagation();
      clearDragState();
      if (state.isSending) {
        showToast('文件正在发送中，请稍候', 'info');
        return;
      }
      addFiles(event.dataTransfer && event.dataTransfer.files);
    });

    // 拖到输入区以外时阻止浏览器直接打开文件，并清除高亮。
    window.addEventListener('dragover', (event) => {
      if (dragHasFiles(event)) event.preventDefault();
    });
    window.addEventListener('drop', (event) => {
      if (dragHasFiles(event)) {
        event.preventDefault();
        clearDragState();
      }
    });
  }

  // ------------------------------------------------------------------------
  // 事件绑定与初始化
  // ------------------------------------------------------------------------
  function bindEvents() {
    // 网络恢复 / 页面回到前台时立即尝试重连
    window.addEventListener('online', () => {
      if (!state.ws) connect();
    });
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && !state.ws) connect();
    });

    // 消息滚动与“回到底部”
    el.messages.addEventListener('scroll', updateScrollButton, { passive: true });
    el.scrollBottomBtn.addEventListener('click', () => scrollToBottom(true));

    // 扫码加入按钮与弹窗
    el.joinBtn.addEventListener('click', openJoinDialog);
    el.joinCloseBtn.addEventListener('click', () => el.joinDialog.close());
    el.joinDialog.addEventListener('click', (event) => {
      if (event.target === el.joinDialog) el.joinDialog.close();
    });
    el.joinTargetLan.addEventListener('click', () => {
      state.joinTarget = 'lan';
      renderJoinDialog();
    });
    el.joinTargetDomain.addEventListener('click', () => {
      if (!state.join || !state.join.mdns_enabled) return;
      state.joinTarget = 'domain';
      renderJoinDialog();
    });
    el.joinCopyBtn.addEventListener('click', copyJoinUrl);

    // 图片灯箱
    el.lightboxCloseBtn.addEventListener('click', closeLightbox);
    el.lightbox.addEventListener('click', (event) => {
      if (event.target === el.lightbox || event.target === el.lightboxInner) closeLightbox();
    });
    el.lightbox.addEventListener('close', () => {
      el.lightboxImg.removeAttribute('src');
    });
    el.lightboxImg.addEventListener('error', () => {
      if (el.lightbox.open) showToast('图片无法加载，可能已被清除或格式不受支持', 'error');
    });

    // 设备名称
    el.nameForm.addEventListener('submit', (event) => {
      event.preventDefault();
      commitName();
    });
    el.nameInput.addEventListener('blur', commitName);
    el.nameInput.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        el.nameInput.value = state.identity.name;
        el.nameInput.blur();
      }
    });

    // 同一设备多开窗口时同步重命名（localStorage 的 storage 事件只会在其他标签页触发）
    window.addEventListener('storage', (event) => {
      if (event.key !== STORAGE_KEY || !event.newValue) return;
      try {
        const parsed = JSON.parse(event.newValue);
        if (!parsed || parsed.id !== state.identity.id) return;
        const nextName = sanitizeName(parsed.name);
        if (!nextName || nextName === state.identity.name) return;
        state.identity = { ...state.identity, name: nextName };
        updateSelfUI();
        const selfUser = state.online.find((user) => user.id === state.identity.id);
        if (selfUser) {
          selfUser.name = nextName;
          renderOnline();
        }
      } catch (error) {
        /* 忽略损坏的存储内容 */
      }
    });

    // 清除缓存按钮与弹窗
    el.clearCacheBtn.addEventListener('click', openClearDialog);
    el.clearCancelBtn.addEventListener('click', () => {
      if (!state.isClearing) el.clearDialog.close();
    });
    el.clearConfirmBtn.addEventListener('click', confirmClearCache);
    el.clearDialog.addEventListener('click', (event) => {
      if (event.target === el.clearDialog && !state.isClearing) el.clearDialog.close();
    });
    el.clearDialog.addEventListener('cancel', (event) => {
      if (state.isClearing) event.preventDefault();
    });

    // 输入框与发送
    el.messageInput.addEventListener('input', () => {
      autoGrowInput();
      updateSendButton();
    });
    el.messageInput.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter' || event.shiftKey) return;
      if (event.isComposing || event.keyCode === 229) return;
      // 触屏设备保留回车换行，由“发送”按钮提交；桌面键盘 Enter 发送。
      if (!window.matchMedia('(hover: hover) and (pointer: fine)').matches) return;
      event.preventDefault();
      handleSend();
    });
    el.messageInput.addEventListener('paste', (event) => {
      const files = event.clipboardData && event.clipboardData.files;
      if (files && files.length) {
        event.preventDefault();
        addFiles(files);
      }
    });
    el.sendBtn.addEventListener('click', handleSend);

    // 选择文件
    el.attachBtn.addEventListener('click', () => {
      if (!state.isSending) el.fileInput.click();
    });
    el.fileInput.addEventListener('change', () => {
      addFiles(el.fileInput.files);
      el.fileInput.value = '';
    });

    // 拖拽文件
    bindDragAndDrop();

    // 移动端抽屉
    el.openSidebarBtn.addEventListener('click', openSidebar);
    el.closeSidebarBtn.addEventListener('click', () => closeSidebar(true));
    el.sidebarOverlay.addEventListener('click', () => closeSidebar(true));
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && state.sidebarOpen && !anyDialogOpen()) closeSidebar(true);
    });
    if (mobileMq) {
      if (typeof mobileMq.addEventListener === 'function') mobileMq.addEventListener('change', syncSidebarLayout);
      else if (typeof mobileMq.addListener === 'function') mobileMq.addListener(syncSidebarLayout);
    }
  }

  function collectElements() {
    const ids = [
      'sidebarOverlay', 'sidebar', 'closeSidebarBtn', 'openSidebarBtn', 'meAvatar',
      'nameForm', 'nameInput', 'onlineCount', 'deviceList', 'replayLimit', 'cachePath',
      'clearCacheBtn', 'connPill', 'connText', 'messages', 'messagesInner',
      'scrollBottomBtn', 'fileQueue', 'queueTitle', 'queueList', 'composer',
      'messageInput', 'attachBtn', 'fileInput', 'sendBtn', 'sendLabel',
      'maxUploadLabel', 'clearDialog', 'clearDialogPath', 'clearCancelBtn',
      'clearConfirmBtn', 'clearConfirmLabel', 'toastRegion',
      'joinBtn', 'joinDialog',
      'joinCloseBtn', 'joinQrImg', 'joinTargets', 'joinTargetLan',
      'joinTargetDomain', 'joinWarning', 'joinUrlText', 'joinCopyBtn', 'joinFootnote',
      'lightbox', 'lightboxInner', 'lightboxImg', 'lightboxCloseBtn', 'lightboxName',
      'lightboxDownload',
    ];
    for (const id of ids) el[id] = document.getElementById(id);
  }

  function init() {
    collectElements();
    state.identity = loadIdentity();
    state.messageIds = new Set();
    mobileMq = window.matchMedia('(max-width: 880px)');

    bindEvents();
    updateSelfUI();
    el.nameInput.value = state.identity.name;
    if (!window.matchMedia('(hover: hover) and (pointer: fine)').matches) {
      // 触屏设备没有拖拽操作，把占位提示换成点击回形针添加文件。
      el.messageInput.placeholder = '输入消息，点击回形针添加文件…';
    }
    syncSidebarLayout();
    setConnectionState('connecting');
    resetVideoObserver();
    renderOnline();
    renderAllMessages(false);
    connect();
    refreshJoinInfo();

    // 应用层心跳：部分移动浏览器/代理会清理长时间静默的 WebSocket，保持轻量活跃。
    window.setInterval(() => {
      if (isSocketOpen()) sendWsJson({ type: 'ping' });
    }, 25000);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();

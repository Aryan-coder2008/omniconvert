(() => {
  'use strict';

  const OMNI_TOKEN =
    document.querySelector('meta[name="omni-token"]')?.getAttribute('content') || '';

  const CATS = [
    ['all', 'All'],
    ['IMG', 'Images'],
    ['PDF', 'Documents'],
    ['DATA', 'Data'],
    ['VID', 'Video'],
    ['AUD', 'Audio'],
    ['SUB', 'Subtitles'],
    ['BOOK', 'E-books'],
    ['ARC', 'Archives'],
    ['SEC', 'Security'],
  ];

  const THEMES = [
    {
      id: 'green',
      name: 'Forest Green',
      type: 'dark',
      swatches: [
        'var(--themes-green-accent)',
        'var(--themes-green-bg-canvas)',
        'var(--themes-green-bg-card)',
        'var(--themes-green-text-primary)',
      ],
    },
    {
      id: 'blue',
      name: 'Midnight Blue',
      type: 'dark',
      swatches: [
        'var(--themes-blue-accent)',
        'var(--themes-blue-bg-canvas)',
        'var(--themes-blue-bg-card)',
        'var(--themes-blue-text-primary)',
      ],
    },
    {
      id: 'orange',
      name: 'Carbon',
      type: 'dark',
      swatches: [
        'var(--themes-orange-accent)',
        'var(--themes-orange-bg-canvas)',
        'var(--themes-orange-bg-card)',
        'var(--themes-orange-text-primary)',
      ],
    },
    {
      id: 'mono',
      name: 'Pure Black',
      type: 'dark',
      swatches: [
        'var(--themes-mono-accent)',
        'var(--themes-mono-bg-canvas)',
        'var(--themes-mono-bg-card)',
        'var(--themes-mono-text-primary)',
      ],
    },
    {
      id: 'light',
      name: 'Crisp Light',
      type: 'light',
      swatches: [
        'var(--themes-light-accent)',
        'var(--themes-light-bg-canvas)',
        'var(--themes-light-bg-card)',
        'var(--themes-light-text-primary)',
      ],
    },
    {
      id: 'violet',
      name: 'Amethyst',
      type: 'dark',
      swatches: ['#c4a5ff', '#171225', '#221a34', '#f5ecff'],
    },
    {
      id: 'teal',
      name: 'Deep Teal',
      type: 'dark',
      swatches: ['#73e2d1', '#0d2024', '#152d32', '#e8faf7'],
    },
    {
      id: 'rose',
      name: 'Rose Paper',
      type: 'light',
      swatches: ['#a13965', '#f9eff2', '#fff8fa', '#321c28'],
    },
  ];

  const HISTORY_KEY = 'omniconvert-history';
  const HISTORY_LIMIT = 50;
  const HISTORY_ANDROID_DATA_LIMIT = 48 * 1024 * 1024;

  const state = {
    tools: [],
    toolsLoading: true,
    toolsError: '',
    health: null,
    healthLoading: true,
    healthError: '',
    presets: [],
    activeCat: 'all',
    showAllTools: false,
    activePane: 'convert',
    selectedId: 'img_convert',
    currentTheme: 'green',
    themeFilter: 'all',
    preserveOriginal: true,
    queue: [],
    importingSharedFiles: false,
    historyLog: [],
    toolParams: {},
    busy: false,
    convertStartedAt: 0,
    convertTimer: null,
    convertHideTimer: null,
    toastTimer: null,
    lastFocused: null,
    releaseTrap: null,
  };

  const dom = {
    pageTitle: document.getElementById('page-title'),
    openSearch: document.getElementById('open-search'),
    fileDrop: document.getElementById('file-drop'),
    fileDropTitle: document.getElementById('file-drop-title'),
    fileDropHint: document.getElementById('file-drop-hint'),
    fileDropQueue: document.getElementById('file-drop-queue'),
    catTabsWrap: document.getElementById('cat-tabs-wrap'),
    catTabs: document.getElementById('cat-tabs'),
    dropSub: document.getElementById('drop-sub'),
    filePicker: document.getElementById('file-picker'),
    btnAddFiles: document.getElementById('btn-add-files'),
    btnClear: document.getElementById('btn-clear'),
    bannerOk: document.getElementById('banner-ok'),
    bannerErr: document.getElementById('banner-err'),
    visualGrid: document.getElementById('visual-grid'),
    toolFilterBar: document.getElementById('tool-filter-bar'),
    toolFilterStatus: document.getElementById('tool-filter-status'),
    btnToggleToolFilter: document.getElementById('btn-toggle-tool-filter'),
    btnRunQueue: document.getElementById('btn-run-queue'),
    btnClearQueue: document.getElementById('btn-clear-queue'),
    queueViewBody: document.getElementById('queue-view-body'),
    historyViewBody: document.getElementById('history-view-body'),
    swPreserve: document.getElementById('sw-preserve'),
    settingsOutputDir: document.getElementById('settings-output-dir'),
    settingsOutputChip: document.getElementById('settings-output-chip'),
    settingsEngines: document.getElementById('settings-engines'),
    btnRefreshHealth: document.getElementById('btn-refresh-health'),
    themeList: document.getElementById('theme-list'),
    sheet: document.getElementById('tool-sheet'),
    sheetTitle: document.getElementById('sheet-title'),
    sheetDesc: document.getElementById('sheet-desc'),
    closeSheet: document.getElementById('close-sheet'),
    sheetSubtools: document.getElementById('sheet-subtools'),
    sheetDropzone: document.getElementById('sheet-dropzone'),
    sheetAcceptsNote: document.getElementById('sheet-accepts-note'),
    sheetFileInput: document.getElementById('sheet-file-input'),
    sheetAddFiles: document.getElementById('sheet-add-files'),
    sheetSampleBtn: document.getElementById('sheet-sample-btn'),
    sheetInspectBtn: document.getElementById('sheet-inspect-btn'),
    sheetQueueNote: document.getElementById('sheet-queue-note'),
    sheetLocalPaths: document.getElementById('sheet-local-paths'),
    localPathLabel: document.getElementById('local-path-label'),
    sheetInspectOut: document.getElementById('sheet-inspect-out'),
    sheetParams: document.getElementById('sheet-params'),
    sheetErr: document.getElementById('sheet-err'),
    sheetOk: document.getElementById('sheet-ok'),
    btnRun: document.getElementById('btn-run'),
    dockNav: document.getElementById('glass-pill-nav'),
    dockSlider: document.getElementById('dock-slider'),
    btnFab: document.getElementById('btn-fab'),
    toast: document.getElementById('glass-toast'),
    convertTimer: document.getElementById('convert-timer'),
    convertTimerLabel: document.getElementById('convert-timer-label'),
    convertTimerValue: document.getElementById('convert-timer-value'),
    searchModal: document.getElementById('search-modal'),
    searchTitle: document.getElementById('search-title'),
    closeSearch: document.getElementById('close-search'),
    modalSearchInput: document.getElementById('modal-search-input'),
    modalList: document.getElementById('modal-list'),
  };

  function escapeHtml(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function normalizeCategory(cat, toolId = '') {
    const raw = String(cat || '').trim().toLowerCase();
    if (raw === 'img' || raw.startsWith('image')) return 'IMG';
    if (raw === 'pdf' || raw.startsWith('doc') || raw.includes('pdf')) return 'PDF';
    if (raw === 'data' || raw.includes('sheet') || raw.includes('code')) return 'DATA';
    if (raw === 'vid' || raw.startsWith('video')) return 'VID';
    if (raw === 'aud' || raw.startsWith('audio')) return 'AUD';
    if (raw === 'sub' || raw.startsWith('subtitle')) return 'SUB';
    if (raw === 'book' || raw.startsWith('e-book')) return 'BOOK';
    if (raw === 'arc' || raw.includes('archive') || raw.includes('font')) return 'ARC';
    if (raw === 'sec' || raw.includes('secur') || raw.includes('util') || raw.includes('privacy')) {
      return 'SEC';
    }
    const id = String(toolId || '').toLowerCase();
    if (id.startsWith('img_')) return 'IMG';
    if (id.startsWith('pdf_') || id.startsWith('doc')) return 'PDF';
    if (id.startsWith('data_')) return 'DATA';
    if (id.startsWith('vid_')) return 'VID';
    if (id.startsWith('aud_')) return 'AUD';
    if (id.startsWith('arc_') || id.startsWith('font_')) return 'ARC';
    if (id.startsWith('util_')) return 'SEC';
    return 'SEC';
  }

  function normalizeTool(raw) {
    return {
      id: raw.id,
      category: normalizeCategory(raw.category, raw.id),
      rawCategory: raw.category,
      name: raw.name || raw.id,
      description: raw.description || '',
      engine: raw.engine || '',
      accepts: Array.isArray(raw.accepts) ? raw.accepts : [],
      multi_input: Boolean(raw.multi_input),
      params: Array.isArray(raw.params) ? raw.params : [],
    };
  }

  function getSelectedTool() {
    return state.tools.find((t) => t.id === state.selectedId) || state.tools[0] || null;
  }

  function initToolParams(tool) {
    if (!tool) return {};
    if (!state.toolParams[tool.id]) {
      const defaults = {};
      for (const p of tool.params) {
        defaults[p.name] = p.default;
      }
      state.toolParams[tool.id] = defaults;
    }
    return state.toolParams[tool.id];
  }

  function toast(message) {
    dom.toast.textContent = message;
    dom.toast.classList.add('show');
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => dom.toast.classList.remove('show'), 2200);
  }

  function authHeaders(extra = {}) {
    const headers = { ...extra };
    if (OMNI_TOKEN && OMNI_TOKEN !== '__OMNI_TOKEN__') {
      headers['X-Omni-Token'] = OMNI_TOKEN;
    }
    return headers;
  }

  function hideBanners() {
    for (const el of [dom.bannerOk, dom.bannerErr, dom.sheetOk, dom.sheetErr]) {
      el.hidden = true;
      el.textContent = '';
    }
  }

  function showError(message) {
    hideBanners();
    for (const el of [dom.bannerErr, dom.sheetErr]) {
      el.textContent = message;
      el.hidden = false;
    }
    toast(message);
  }

  function extractBaseName(pathOrUrl) {
    const parts = String(pathOrUrl || '').split(/[\\/]/);
    return decodeURIComponent(parts[parts.length - 1] || 'output');
  }

  function extractDownloadLinks(result) {
    const items = [];
    if (Array.isArray(result?.downloads)) {
      for (const entry of result.downloads) {
        if (entry && entry.androidDataUrl) {
          items.push({
            name: entry.name || 'converted-image',
            androidDataUrl: entry.androidDataUrl,
            mime: entry.mime || 'application/octet-stream',
          });
        } else if (entry && entry.url) {
          items.push({
            name: entry.name || entry.filename || extractBaseName(entry.url),
            url: entry.url,
          });
        }
      }
      if (items.length) return items;
    }
    if (Array.isArray(result?.download_urls)) {
      for (const url of result.download_urls) {
        items.push({ name: extractBaseName(url), url });
      }
      if (items.length) return items;
    }
    const outputs = Array.isArray(result?.outputs) ? result.outputs : [];
    const session = result?.session || result?.session_id || '';
    for (const out of outputs) {
      const text = String(out || '');
      if (text.startsWith('/api/download/') || text.startsWith('http://') || text.startsWith('https://')) {
        items.push({ name: extractBaseName(text), url: text });
      } else if (session) {
        const name = extractBaseName(text);
        items.push({
          name,
          url: `/api/download/${encodeURIComponent(session)}/${encodeURIComponent(name)}`,
        });
      } else if (text) {
        items.push({ name: extractBaseName(text), url: null, path: text });
      }
    }
    return items;
  }

  function renderBannerLinks(container, summaryText, links, dataObj = null) {
    container.innerHTML = '';
    const msg = document.createElement('div');
    msg.textContent = summaryText;
    container.appendChild(msg);
    if (links.length) {
      const row = document.createElement('div');
      row.className = 'download-row';
      for (const item of links) {
        if (item.revealId) {
          const button = outputAction(row, 'Show in folder', async () => {
            try {
              const response = await fetch('/api/show-output', {
                method: 'POST',
                headers: authHeaders({ 'Content-Type': 'application/json' }),
                body: JSON.stringify({ id: item.revealId }),
              });
              const result = await response.json();
              if (!result.ok) throw new Error(result.error?.message || 'Could not open the output folder.');
            } catch (error) {
              toast(error.message || 'Could not open the output folder.');
            }
          });
          button.title = item.folder;
        } else if (item.androidDataUrl && window.OmniConvertAndroid?.isAndroid) {
          const android = window.OmniConvertAndroid;
          const canSaveToDownloads = android.canSaveToDownloads?.();
          let folderButton;
          if (canSaveToDownloads) {
            outputAction(row, `Save ${item.name} to Downloads`, () => {
              const result = JSON.parse(android.saveToDownloads(item.androidDataUrl, item.name, item.mime));
              if (!result.ok) {
                toast(result.error?.message || 'Could not save the file to Downloads.');
                return;
              }
              item.savedToDownloads = true;
              folderButton.hidden = false;
              saveConversionHistory();
              toast(`Saved ${result.name} to Downloads`);
            });
          }
          outputAction(row, `Share ${item.name}`, () => {
            if (!android.save(item.androidDataUrl, item.name, item.mime || 'application/octet-stream')) {
              toast(`Could not share ${item.name}.`);
            }
          });
          if (canSaveToDownloads) {
            folderButton = outputAction(row, 'Show in folder', () => android.showDownloads());
            folderButton.hidden = !item.savedToDownloads;
          }
        } else if (item.savedToDownloads && window.OmniConvertAndroid?.showDownloads) {
          outputAction(row, `Show ${item.name} in Downloads`, () => window.OmniConvertAndroid.showDownloads());
        } else if (item.url) {
          const link = document.createElement('a');
          link.className = 'download-link';
          link.href = item.url;
          link.setAttribute('download', item.name);
          link.textContent = `Download ${item.name}`;
          row.appendChild(link);
        } else {
          const span = document.createElement('span');
          span.className = 'ok-chip';
          span.textContent = item.path || item.name;
          row.appendChild(span);
        }
      }
      container.appendChild(row);
    }
    if (dataObj && typeof dataObj === 'object' && Object.keys(dataObj).length > 0) {
      const pre = document.createElement('pre');
      pre.className = 'inspect-box';
      const raw = JSON.stringify(dataObj, null, 2);
      pre.textContent = raw.length > 1600 ? `${raw.slice(0, 1600)}\n...` : raw;
      container.appendChild(pre);
    }
    container.hidden = false;
  }

  function outputAction(row, label, onClick) {
    const button = document.createElement('button');
    button.className = 'download-link';
    button.type = 'button';
    button.textContent = label;
    button.addEventListener('click', onClick);
    row.appendChild(button);
    return button;
  }

  function showSuccess(summaryText, links, dataObj = null) {
    hideBanners();
    renderBannerLinks(dom.bannerOk, summaryText, links, dataObj);
    renderBannerLinks(dom.sheetOk, summaryText, links, dataObj);
  }

  function trapFocus(container, onClose) {
    const getFocusable = () =>
      Array.from(
        container.querySelectorAll(
          'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])'
        )
      ).filter((el) => !el.hidden && el.offsetParent !== null);

    function onKeydown(e) {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
        return;
      }
      if (e.key !== 'Tab') return;
      const list = getFocusable();
      if (!list.length) return;
      const first = list[0];
      const last = list[list.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    }

    container.addEventListener('keydown', onKeydown);
    return () => container.removeEventListener('keydown', onKeydown);
  }

  function positionSlider(instant = false) {
    const activeTab = dom.dockNav.querySelector(`.dock-tab[data-pane="${state.activePane}"]`);
    if (!activeTab || !dom.dockSlider) return;
    const pad = parseFloat(getComputedStyle(dom.dockNav).paddingLeft) || 6;
    if (instant) dom.dockSlider.style.transition = 'none';
    dom.dockSlider.style.width = `${activeTab.offsetWidth}px`;
    dom.dockSlider.style.transform = `translateX(${activeTab.offsetLeft - pad}px)`;
    if (instant) {
      void dom.dockSlider.offsetWidth;
      dom.dockSlider.style.transition = '';
    }
  }

  function positionCatUnderline(instant = false) {
    const activeTab = dom.catTabs.querySelector(`.cat-tab[data-cat="${state.activeCat}"]`);
    const line = document.getElementById('cat-underline');
    if (!activeTab || !line) return;
    if (instant) line.style.transition = 'none';
    line.style.width = `${activeTab.offsetWidth}px`;
    line.style.transform = `translateX(${activeTab.offsetLeft}px)`;
    if (instant) {
      void line.offsetWidth;
      line.style.transition = '';
    }
  }

  function renderCats() {
    const total = state.tools.length;
    dom.catTabs.innerHTML =
      '<div class="cat-underline" id="cat-underline" aria-hidden="true"></div>' +
      CATS.filter(([id]) => !window.OmniConvertAndroid?.isAndroid || id === 'all' ||
        state.tools.some((tool) => tool.category === id)).map(([id, label]) => {
        const text = id === 'all' && total > 0 ? `${label} \u00b7 ${total}` : label;
        const selected = state.activeCat === id;
        return `<button class="cat-tab" type="button" role="tab" data-cat="${id}" aria-selected="${selected}" tabindex="${selected ? '0' : '-1'}">${escapeHtml(text)}</button>`;
      }).join('');
    requestAnimationFrame(() => positionCatUnderline());
  }

  function matchingTools(inputNames) {
    if (!inputNames.length) return [];
    const androidBatch = window.OmniConvertAndroid?.isAndroid && inputNames.length > 1;
    const specific = [];
    const general = [];
    for (const tool of state.tools) {
      if (androidBatch && !tool.multi_input) continue;
      const accepts = tool.accepts.map((ext) => ext.toLowerCase());
      const extensions = accepts.filter((ext) => ext.startsWith('.'));
      if (inputNames.every((name) => extensions.some((ext) => name.endsWith(ext)))) {
        specific.push(tool);
      } else if (accepts.includes('*')) {
        general.push(tool);
      }
    }
    return specific.length ? specific : general;
  }

  function renderGrid() {
    dom.toolFilterBar.hidden = true;
    dom.catTabsWrap.hidden = true;
    if (state.toolsLoading) {
      dom.visualGrid.innerHTML =
        '<div class="empty-state grid-span-full"><div>Loading offline conversion tools...</div></div>';
      return;
    }
    if (state.toolsError) {
      dom.visualGrid.innerHTML = `<div class="empty-state grid-span-full"><div>${escapeHtml(state.toolsError)}</div><button class="btn btn-solid" id="btn-retry-tools" type="button">Retry</button></div>`;
      return;
    }

    const inputNames = [...state.queue.map((item) => item.name), ...getLocalPaths()]
      .map((path) => (path.split(/[\\/]/).pop() || '').toLowerCase());
    const showMatches = inputNames.length > 0 && !state.showAllTools;
    const matches = showMatches ? matchingTools(inputNames) : [];
    dom.catTabsWrap.hidden = showMatches || state.activeCat === 'all';
    if (!dom.catTabsWrap.hidden) requestAnimationFrame(() => positionCatUnderline());
    if (inputNames.length) {
      dom.toolFilterBar.hidden = false;
      dom.toolFilterStatus.hidden = !showMatches;
      dom.toolFilterStatus.textContent = `${matches.length} matching tool${matches.length === 1 ? '' : 's'}`;
      dom.btnToggleToolFilter.textContent = showMatches ? 'Show all tools' : 'Show matching tools';
    }

    if (!showMatches && state.activeCat === 'all') {
      dom.visualGrid.innerHTML = CATS.filter(([id]) => state.tools.some((tool) => tool.category === id))
        .map(([id, label]) =>
          `<button class="widget-card category-card" type="button" data-family-cat="${id}"><span class="widget-name">${escapeHtml(label)}</span><span aria-hidden="true">›</span></button>`
        ).join('');
      return;
    }

    const filtered = showMatches ? matches : state.tools.filter((t) => t.category === state.activeCat);
    if (!filtered.length) {
      const message = showMatches
        ? 'No tool matches every queued input. Try a single file or files of the same type.'
        : 'No tools available in this category.';
      dom.visualGrid.innerHTML = `<div class="empty-state grid-span-full"><div>${message}</div></div>`;
      return;
    }

    dom.visualGrid.innerHTML = filtered
      .map(
        (t) =>
          `<button class="widget-card${state.selectedId === t.id ? ' selected' : ''}" type="button" data-tool-id="${escapeHtml(t.id)}"><span class="widget-name">${escapeHtml(t.name)}</span><span class="widget-meta">${escapeHtml(t.description)}</span></button>`
      )
      .join('');
  }

  function getLocalPaths() {
    if (window.OmniConvertAndroid?.isAndroid) return [];
    return String(dom.sheetLocalPaths.value || '')
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
  }

  function androidSelectedFile(item) {
    if (!window.OmniConvertAndroid?.isAndroid) return Promise.resolve(null);
    if (!item?.file || item.file.size > 24 * 1024 * 1024) {
      return Promise.reject(new Error('Android tools support files up to 24 MB.'));
    }
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve({ dataUrl: String(reader.result), name: item.name });
      reader.onerror = () => reject(new Error(`Could not read ${item.name}`));
      reader.readAsDataURL(item.file);
    });
  }

  function updateQueueSummary() {
    const fileCount = state.queue.length;
    const pathCount = getLocalPaths().length;
    const totalCount = fileCount + pathCount;

    dom.fileDropQueue.hidden = !totalCount;
    if (!totalCount) {
      dom.btnClear.hidden = true;
      dom.btnClearQueue.hidden = true;
      dom.dropSub.textContent = '';
      dom.sheetQueueNote.textContent = 'No files queued';
    } else {
      dom.btnClear.hidden = false;
      dom.btnClearQueue.hidden = false;
      const parts = [];
      if (fileCount) {
        parts.push(`${fileCount} file${fileCount === 1 ? '' : 's'} (${[...new Set(state.queue.map((f) => f.ext))].join(', ')})`);
      }
      if (pathCount) {
        parts.push(`${pathCount} local path${pathCount === 1 ? '' : 's'}`);
      }
      const summary = parts.join(' + ');
      dom.dropSub.textContent = `${summary} ready`;
      dom.sheetQueueNote.textContent = `${summary} ready for conversion`;
    }
  }

  function renderQueue() {
    updateQueueSummary();
    const localPaths = getLocalPaths();
    if (!state.queue.length && !localPaths.length) state.showAllTools = false;
    renderGrid();
    if (!state.queue.length && !localPaths.length) {
      dom.queueViewBody.textContent =
        'Queue is empty. Add files on the Convert page.';
      return;
    }

    const parts = [];
    state.queue.forEach((item, idx) => {
      parts.push(
        `<div class="queue-item"><div class="queue-item-meta"><span class="queue-item-name">${escapeHtml(item.name)}</span></div><div class="queue-item-actions"><span class="ok-chip">Queued</span><button class="text-action text-action-compact" type="button" data-remove-queue="${idx}">Remove</button></div></div>`
      );
    });

    localPaths.forEach((p, idx) => {
      parts.push(
        `<div class="queue-item"><div class="queue-item-meta"><span class="queue-item-name">${escapeHtml(p)}</span></div><div class="queue-item-actions"><span class="ok-chip">Path</span><button class="text-action text-action-compact" type="button" data-remove-path="${idx}">Remove</button></div></div>`
      );
    });

    dom.queueViewBody.innerHTML = parts.join('');
  }

  function renderHistory() {
    dom.historyViewBody.textContent = state.historyLog.length ? '' : 'No completed conversions yet.';
    for (const entry of state.historyLog) {
      const row = document.createElement('article');
      row.className = 'queue-item';
      const details = document.createElement('div');
      details.className = 'queue-item-meta';
      renderBannerLinks(details, entry.summary, entry.links);
      details.firstElementChild.className = 'queue-item-name';
      const time = document.createElement('time');
      time.className = 'card-sub';
      time.dateTime = entry.completedAt;
      time.textContent = new Date(entry.completedAt).toLocaleString();
      details.insertBefore(time, details.children[1] || null);
      row.appendChild(details);
      dom.historyViewBody.appendChild(row);
    }
  }

  function recordConversion(summary, links) {
    state.historyLog.unshift({ summary, links, completedAt: new Date().toISOString() });
    state.historyLog.length = Math.min(state.historyLog.length, HISTORY_LIMIT);
    let retainedAndroidData = 0;
    for (const entry of state.historyLog) {
      entry.links = entry.links.map((link) => {
        if (!link.androidDataUrl) return link;
        if (retainedAndroidData + link.androidDataUrl.length > HISTORY_ANDROID_DATA_LIMIT) {
          return { name: link.name, savedToDownloads: link.savedToDownloads };
        }
        retainedAndroidData += link.androidDataUrl.length;
        return link;
      });
    }
    saveConversionHistory();
    if (state.activePane === 'history') renderHistory();
  }

  function saveConversionHistory() {
    try {
      const records = state.historyLog.map(({ summary, completedAt, links }) => ({
        summary, completedAt,
        links: links.filter((item) => !item.revealId)
          .map(({ name, savedToDownloads }) => ({ name, savedToDownloads })),
      }));
      localStorage.setItem(HISTORY_KEY, JSON.stringify(records));
    } catch (_) {
      // History is still available in this session if storage is unavailable.
    }
  }

  function formatStep(param) {
    if (param.kind === 'int') return '1';
    const span =
      param.min_val !== null &&
      param.min_val !== undefined &&
      param.max_val !== null &&
      param.max_val !== undefined
        ? Math.abs(param.max_val - param.min_val)
        : 10;
    if (span <= 2) return '0.05';
    if (span <= 20) return '0.1';
    return '0.5';
  }

  function renderParams(tool) {
    if (!tool) {
      dom.sheetParams.innerHTML = '';
      return;
    }
    const values = initToolParams(tool);
    if (!tool.params.length) {
      dom.sheetParams.innerHTML =
        '<div class="inset-box"><div class="card-sub">No configurable options required for this tool.</div></div>';
      return;
    }

    const html = tool.params
      .map((p) => {
        const cur = values[p.name] !== undefined ? values[p.name] : p.default;
        const fieldId = `param-${p.name}`;
        const helpHtml = p.help ? `<div class="field-help">${escapeHtml(p.help)}</div>` : '';

        if (p.kind === 'choice' || (Array.isArray(p.choices) && p.choices.length > 0)) {
          const pills = (p.choices || [])
            .map((choice) => {
              const active = String(cur) === String(choice);
              return `<button class="seg-pill${active ? ' active' : ''}" type="button" data-param-name="${escapeHtml(p.name)}" data-param-choice="${escapeHtml(choice)}" aria-pressed="${active}">${escapeHtml(choice)}</button>`;
            })
            .join('');
          return `<div class="inset-box"><div class="field-label">${escapeHtml(p.label || p.name)}</div><div class="seg-pills param-controls-top">${pills}</div>${helpHtml}</div>`;
        }

        if (p.kind === 'int' || p.kind === 'float') {
          const hasBounds =
            p.min_val !== null &&
            p.min_val !== undefined &&
            p.max_val !== null &&
            p.max_val !== undefined;
          if (hasBounds) {
            const numericVal = cur !== null && cur !== undefined && cur !== '' ? cur : p.min_val;
            return `<div class="inset-box"><div class="param-head"><label class="field-label" for="${escapeHtml(fieldId)}">${escapeHtml(p.label || p.name)}</label><span class="slider-val" id="readout-${escapeHtml(p.name)}">${escapeHtml(numericVal)}</span></div><input id="${escapeHtml(fieldId)}" class="range-input" type="range" min="${escapeHtml(p.min_val)}" max="${escapeHtml(p.max_val)}" step="${formatStep(p)}" value="${escapeHtml(numericVal)}" data-param-range="${escapeHtml(p.name)}" data-param-kind="${escapeHtml(p.kind)}">${helpHtml}</div>`;
          }
          const valAttr = cur === null || cur === undefined ? '' : cur;
          return `<div class="inset-box"><label class="field-label" for="${escapeHtml(fieldId)}">${escapeHtml(p.label || p.name)}</label><input id="${escapeHtml(fieldId)}" class="search-input param-input-top" type="number" step="${p.kind === 'int' ? '1' : 'any'}" value="${escapeHtml(valAttr)}" placeholder="${p.default === null ? 'Optional' : ''}" data-param-num="${escapeHtml(p.name)}" data-param-kind="${escapeHtml(p.kind)}">${helpHtml}</div>`;
        }

        if (p.kind === 'bool') {
          const lockedBySafety = p.name === 'overwrite' && state.preserveOriginal;
          const checked = lockedBySafety ? false : Boolean(cur);
          const extraNote = lockedBySafety
            ? '<div class="field-help">Locked by Preserve Original Files in Settings.</div>'
            : helpHtml;
          return `<div class="inset-box"><div class="param-switch-row"><label class="field-label" for="${escapeHtml(fieldId)}">${escapeHtml(p.label || p.name)}</label><button class="switch-btn" id="${escapeHtml(fieldId)}" type="button" role="switch" aria-checked="${checked}" data-param-bool="${escapeHtml(p.name)}"${lockedBySafety ? ' disabled aria-disabled="true"' : ''}><span class="switch-knob" aria-hidden="true"></span></button></div>${extraNote}</div>`;
        }

        const inputType = p.kind === 'password' ? 'password' : 'text';
        const valText = cur === null || cur === undefined ? '' : String(cur);
        return `<div class="inset-box"><label class="field-label" for="${escapeHtml(fieldId)}">${escapeHtml(p.label || p.name)}</label><input id="${escapeHtml(fieldId)}" class="search-input param-input-top" type="${inputType}" value="${escapeHtml(valText)}" autocomplete="off" data-param-str="${escapeHtml(p.name)}">${helpHtml}</div>`;
      })
      .join('');

    let presetsHtml = '';
    if (tool.id === 'util_pipeline') {
      const presetBtns = state.presets.length
        ? state.presets
            .map(
              (pr) =>
                `<button class="seg-pill" type="button" data-apply-preset="${escapeHtml(pr.name || pr.id || '')}">${escapeHtml(pr.name || pr.id || 'Preset')}</button>`
            )
            .join('')
        : '<span class="card-sub">No saved presets yet.</span>';
      presetsHtml = `<div class="inset-box"><div class="param-head"><span class="field-label">Saved Presets</span><button class="text-action text-action-compact" type="button" id="btn-save-preset">Save Current</button></div><div class="seg-pills">${presetBtns}</div></div>`;
    }

    dom.sheetParams.innerHTML = html + presetsHtml;
  }

  function syncSheet() {
    const tool = getSelectedTool();
    if (!tool) {
      return;
    }
    dom.sheetTitle.textContent = tool.name;
    dom.sheetDesc.textContent = tool.description;
    dom.sheetInspectBtn.hidden = Boolean(window.OmniConvertAndroid?.isAndroid && tool.category !== 'IMG');
    dom.sheetAcceptsNote.textContent = tool.accepts.length
      ? `Accepts: ${tool.accepts.join(', ')}${tool.multi_input ? ' (multi-file)' : ''}`
      : 'Optional input files or parameter-only mode';

    const catTools = state.tools.filter((t) => t.category === tool.category);
    dom.sheetSubtools.innerHTML = catTools
      .map(
        (t) =>
          `<button class="subtool-chip${t.id === tool.id ? ' active' : ''}" type="button" data-subtool-id="${escapeHtml(t.id)}">${escapeHtml(t.name)}</button>`
      )
      .join('');

    renderParams(tool);
  }

  function renderThemes() {
    dom.themeList.innerHTML = THEMES.filter(
      (t) => state.themeFilter === 'all' || t.type === state.themeFilter
    )
      .map(
        (t) =>
          `<button class="theme-row${state.currentTheme === t.id ? ' active' : ''}" type="button" data-apply-theme="${t.id}" data-theme-name="${escapeHtml(t.name)}"><div><div class="theme-name">${escapeHtml(t.name)}</div><div class="card-sub">${t.type === 'light' ? 'Light mode' : 'Dark mode'}</div></div><div class="swatch-dots">${t.swatches.map((c) => `<span class="swatch-dot" style="background:${c};"></span>`).join('')}</div></button>`
      )
      .join('');
  }

  function renderHealth() {
    if (state.healthLoading) {
      dom.settingsEngines.innerHTML = '<div class="card-sub">Checking local engines...</div>';
      return;
    }
    if (state.healthError) {
      dom.settingsEngines.innerHTML = `<div class="banner err">${escapeHtml(state.healthError)}</div>`;
      return;
    }

    const h = state.health || {};
    const eng = h.engines || h.capabilities || h;

    const pyOk =
      typeof eng.python === 'object' ? Boolean(eng.python?.available ?? true) : eng.python !== false;
    const pyLabel = h.python_version || eng.python?.version || (typeof eng.python === 'string' ? eng.python : '');
    const ffmpegOk = Boolean(
      typeof eng.ffmpeg === 'object' ? eng.ffmpeg?.available : eng.ffmpeg ?? h.ffmpeg
    );
    const sevenZipOk = Boolean(
      typeof eng['7z'] === 'object'
        ? eng['7z']?.available
        : eng['7z'] ?? eng.sevenzip ?? eng['7zip'] ?? h['7z'] ?? h.sevenzip
    );
    const woff2Ok = Boolean(
      typeof eng.woff2 === 'object'
        ? eng.woff2?.available
        : eng.woff2 ?? eng.brotli ?? h.woff2 ?? h.brotli
    );

    if (h.output_dir) {
      dom.settingsOutputDir.textContent = String(h.output_dir);
    }

    const rows = [
      {
        label: pyLabel ? `Python Core (${pyLabel})` : 'Python Core (PIL / PDF / Data)',
        ok: pyOk,
        text: pyOk ? 'OK' : 'Missing',
      },
      {
        label: 'FFmpeg',
        ok: ffmpegOk,
        text: ffmpegOk ? 'OK' : 'Missing',
      },
      {
        label: '7-Zip (7z)',
        ok: sevenZipOk,
        text: sevenZipOk ? 'OK' : 'Missing',
      },
      {
        label: 'WOFF2 (brotli)',
        ok: woff2Ok,
        text: woff2Ok ? 'OK' : 'Unavailable',
      },
    ];

    dom.settingsEngines.innerHTML = (window.OmniConvertAndroid?.isAndroid ? rows.slice(0, 1) : rows)
      .map(
        (r) =>
          `<div class="setting-row"><span>${escapeHtml(r.label)}</span><span class="ok-chip ${r.ok ? 'is-ok' : 'is-err'}">${escapeHtml(r.text)}</span></div>`
      )
      .join('');
  }

  function applyTheme(id, name, silent = false) {
    state.currentTheme = id;
    if (id === 'green') {
      document.documentElement.removeAttribute('data-theme');
    } else {
      document.documentElement.setAttribute('data-theme', id);
    }
    try {
      localStorage.setItem('omniconvert-theme', id);
    } catch (_) {
      /* ignore storage restriction */
    }
    renderThemes();
    if (!silent) toast(`Theme '${name}' applied`);
  }

  function switchPane(pane) {
    state.activePane = pane;
    dom.pageTitle.textContent =
      { convert: 'Convert', queue: 'Queue', history: 'History', settings: 'Settings', themes: 'Themes' }[pane] ||
      'Convert';
    document.querySelectorAll('.view-pane').forEach((el) => {
      const active = el.id === `pane-${pane}`;
      el.hidden = !active;
      el.classList.toggle('active', active);
    });
    document.querySelectorAll('.dock-tab').forEach((btn) => {
      btn.setAttribute('aria-pressed', String(btn.dataset.pane === pane));
    });
    if (pane === 'convert') {
      requestAnimationFrame(() => positionCatUnderline(true));
    }
    if (pane === 'history') renderHistory();
    requestAnimationFrame(() => positionSlider());
  }

  function openToolSheet(toolId) {
    if (!state.tools.length) {
      toast('Waiting for tools catalog');
      return;
    }
    state.lastFocused = document.activeElement;
    if (toolId) state.selectedId = toolId;
    hideBanners();
    dom.sheetInspectOut.hidden = true;
    syncSheet();
    renderGrid();
    dom.sheet.hidden = false;
    dom.sheet.classList.add('open');
    if (state.releaseTrap) state.releaseTrap();
    state.releaseTrap = trapFocus(dom.sheet, closeToolSheet);
    dom.closeSheet.focus();
  }

  function closeToolSheet() {
    dom.sheet.classList.remove('open');
    dom.sheet.hidden = true;
    if (state.releaseTrap) {
      state.releaseTrap();
      state.releaseTrap = null;
    }
    if (state.lastFocused && typeof state.lastFocused.focus === 'function') {
      state.lastFocused.focus();
    }
  }

  function renderModalList(query) {
    const q = (query || '').trim().toLowerCase();
    const matches = state.tools.filter((t) => {
      if (!q) return true;
      return (
        t.id.toLowerCase().includes(q) ||
        t.name.toLowerCase().includes(q) ||
        t.description.toLowerCase().includes(q) ||
        t.category.toLowerCase().includes(q) ||
        t.accepts.some((a) => a.toLowerCase().includes(q))
      );
    });

    if (!matches.length) {
      dom.modalList.innerHTML =
        '<div class="empty-state"><div>No tools match that query.</div></div>';
      return;
    }

    dom.modalList.innerHTML = matches
      .slice(0, 24)
      .map(
        (t) =>
          `<button class="widget-card modal-tool-card" type="button" data-jump-tool="${escapeHtml(t.id)}" data-jump-cat="${escapeHtml(t.category)}"><div class="modal-tool-row"><span class="modal-tool-name">${escapeHtml(t.name)}</span></div><div class="widget-meta">${escapeHtml(t.description)}</div></button>`
      )
      .join('');
  }

  function openSearch() {
    state.lastFocused = document.activeElement;
    const countLabel = state.tools.length ? `${state.tools.length} Tools` : 'Tools';
    dom.searchTitle.textContent = `Search ${countLabel}`;
    dom.searchModal.hidden = false;
    dom.searchModal.classList.add('open');
    dom.modalSearchInput.value = '';
    renderModalList('');
    if (state.releaseTrap) state.releaseTrap();
    state.releaseTrap = trapFocus(dom.searchModal, closeSearch);
    dom.modalSearchInput.focus();
  }

  function closeSearch() {
    dom.searchModal.classList.remove('open');
    dom.searchModal.hidden = true;
    if (state.releaseTrap) {
      state.releaseTrap();
      state.releaseTrap = null;
    }
    if (state.lastFocused && typeof state.lastFocused.focus === 'function') {
      state.lastFocused.focus();
    }
  }

  function addFilesToQueue(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    hideBanners();
    for (const file of files) {
      const extMatch = file.name.match(/\.([^.]+)$/);
      const ext = extMatch ? extMatch[1].toUpperCase() : 'FILE';
      state.queue.push({ file, name: file.name, ext });
    }
    state.showAllTools = false;
    renderQueue();
    toast(`${files.length} file(s) queued`);
  }

  async function importAndroidSharedFiles() {
    if (state.importingSharedFiles) return;
    state.importingSharedFiles = true;
    const files = [];
    let remaining = 24 * 1024 * 1024;
    let error = '';
    try {
      while (true) {
        const entry = JSON.parse(window.OmniConvertAndroid.readSharedInput(remaining));
        if (!entry) break;
        if (entry.error) {
          error = entry.error;
          continue;
        }
        const raw = atob(entry.base64);
        const bytes = Uint8Array.from(raw, (char) => char.charCodeAt(0));
        files.push(new File([bytes], entry.name, { type: entry.mime }));
        remaining -= bytes.length;
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
      if (files.length || error) switchPane('convert');
      addFilesToQueue(files);
      if (error) showError(error);
    } finally {
      state.importingSharedFiles = false;
    }
  }

  function crc32Bytes(bytes) {
    let crc = 0xffffffff;
    for (let i = 0; i < bytes.length; i += 1) {
      crc ^= bytes[i];
      for (let j = 0; j < 8; j += 1) {
        crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0);
      }
    }
    return (crc ^ 0xffffffff) >>> 0;
  }

  function buildStoreZip(entries) {
    const enc = new TextEncoder();
    const localParts = [];
    const centralParts = [];
    let offset = 0;

    for (const entry of entries) {
      const nameBytes = enc.encode(entry.name);
      const data = typeof entry.data === 'string' ? enc.encode(entry.data) : entry.data;
      const crc = crc32Bytes(data);

      const local = new Uint8Array(30 + nameBytes.length + data.length);
      const lv = new DataView(local.buffer);
      lv.setUint32(0, 0x04034b50, true);
      lv.setUint16(4, 20, true);
      lv.setUint16(8, 0, true);
      lv.setUint32(14, crc, true);
      lv.setUint32(18, data.length, true);
      lv.setUint32(22, data.length, true);
      lv.setUint16(26, nameBytes.length, true);
      local.set(nameBytes, 30);
      local.set(data, 30 + nameBytes.length);
      localParts.push(local);

      const central = new Uint8Array(46 + nameBytes.length);
      const cv = new DataView(central.buffer);
      cv.setUint32(0, 0x02014b50, true);
      cv.setUint16(4, 20, true);
      cv.setUint16(6, 20, true);
      cv.setUint32(16, crc, true);
      cv.setUint32(20, data.length, true);
      cv.setUint32(24, data.length, true);
      cv.setUint16(28, nameBytes.length, true);
      cv.setUint32(42, offset, true);
      central.set(nameBytes, 46);
      centralParts.push(central);

      offset += local.length;
    }

    const centralSize = centralParts.reduce((sum, p) => sum + p.length, 0);
    const eocd = new Uint8Array(22);
    const ev = new DataView(eocd.buffer);
    ev.setUint32(0, 0x06054b50, true);
    ev.setUint16(8, entries.length, true);
    ev.setUint16(10, entries.length, true);
    ev.setUint32(12, centralSize, true);
    ev.setUint32(16, offset, true);

    return new Blob([...localParts, ...centralParts, eocd], { type: 'application/zip' });
  }

  function makeSamplePngFile(name = 'sample_cover.png', altColor = false) {
    return new Promise((resolve) => {
      const canvas = document.createElement('canvas');
      canvas.width = 240;
      canvas.height = 160;
      const ctx = canvas.getContext('2d');
      if (ctx && canvas.toBlob) {
        const bg = getComputedStyle(document.documentElement).getPropertyValue('--color-bg-inset').trim();
        const accent = getComputedStyle(document.documentElement).getPropertyValue('--color-accent').trim();
        const fg = getComputedStyle(document.documentElement).getPropertyValue('--color-text-primary').trim();
        ctx.fillStyle = bg || 'black';
        ctx.fillRect(0, 0, 240, 160);
        ctx.fillStyle = accent || 'green';
        ctx.fillRect(altColor ? 48 : 24, 28, 120, 88);
        ctx.fillStyle = fg || 'white';
        ctx.font = 'bold 16px sans-serif';
        ctx.fillText('OmniConvert', 28, 140);
        canvas.toBlob((blob) => {
          if (blob) {
            resolve(new File([blob], name, { type: 'image/png' }));
            return;
          }
          resolve(fallbackPngFile(name));
        }, 'image/png');
        return;
      }
      resolve(fallbackPngFile(name));
    });
  }

  function fallbackPngFile(name) {
    const b64 =
      'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAEklEQVR42mNk+M9QzwAEjAwMAA8AAwE2L3gLAAAAAElFTkSuQmCC';
    const raw = atob(b64);
    const bytes = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i);
    return new File([bytes], name, { type: 'image/png' });
  }

  function makeSamplePdfFile(name = 'sample_manual.pdf', label = 'OmniConvert Sample PDF') {
    const objs = [
      '1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n',
      '2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n',
      '3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n',
      `4 0 obj\n<< /Length ${26 + label.length} >>\nstream\nBT /F1 18 Tf 72 720 Td (${label}) Tj ET\nendstream\nendobj\n`,
      '5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n',
    ];
    let body = '%PDF-1.4\n';
    const offsets = [0];
    for (const obj of objs) {
      offsets.push(body.length);
      body += obj;
    }
    const xrefStart = body.length;
    body += `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n`;
    for (let i = 1; i < offsets.length; i += 1) {
      body += `${String(offsets[i]).padStart(10, '0')} 00000 n \n`;
    }
    body += `trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${xrefStart}\n%%EOF\n`;
    return new File([body], name, { type: 'application/pdf' });
  }

  function makeSampleWavFile(name = 'sample_tone.wav', freq = 440) {
    const sampleRate = 22050;
    const samples = Math.floor(sampleRate * 0.4);
    const buf = new ArrayBuffer(44 + samples * 2);
    const view = new DataView(buf);
    const writeStr = (off, s) => {
      for (let i = 0; i < s.length; i += 1) view.setUint8(off + i, s.charCodeAt(i));
    };
    writeStr(0, 'RIFF');
    view.setUint32(4, 36 + samples * 2, true);
    writeStr(8, 'WAVE');
    writeStr(12, 'fmt ');
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, sampleRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, 'data');
    view.setUint32(40, samples * 2, true);
    for (let i = 0; i < samples; i += 1) {
      const val = Math.sin((2 * Math.PI * freq * i) / sampleRate);
      view.setInt16(44 + i * 2, Math.floor(val * 12000), true);
    }
    return new File([buf], name, { type: 'audio/wav' });
  }

  function makeSampleDocxFile(name = 'sample_doc.docx') {
    const blob = buildStoreZip([
      {
        name: '[Content_Types].xml',
        data: '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
      },
      {
        name: '_rels/.rels',
        data: '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
      },
      {
        name: 'word/document.xml',
        data: '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>OmniConvert Offline Sample Document</w:t></w:r></w:p></w:body></w:document>',
      },
    ]);
    return new File([blob], name, {
      type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    });
  }

  async function buildSamplesForTool(tool) {
    const id = tool?.id || 'img_convert';
    const cat = tool?.category || 'IMG';
    const files = [];

    if (id === 'pdf_merge') {
      files.push(makeSamplePdfFile('sample_part1.pdf', 'Part 1'), makeSamplePdfFile('sample_part2.pdf', 'Part 2'));
    } else if (id === 'docx_convert' || id === 'doc_office_pdf') {
      files.push(makeSampleDocxFile());
    } else if (id === 'sub_convert') {
      files.push(new File(['1\n00:00:00,000 --> 00:00:02,000\nSample subtitle\n'], 'sample.srt', { type: 'application/x-subrip' }));
    } else if (id === 'doc_rst_convert') {
      files.push(new File(['Sample Title\n============\n\nOffline RST text.\n'], 'sample_notes.rst', { type: 'text/plain' }));
    } else if (id === 'doc_html_extract') {
      files.push(new File(['<!DOCTYPE html><html><body><h1>Sample</h1><p>Offline HTML extract.</p></body></html>'], 'sample_page.html', { type: 'text/html' }));
    } else if (id === 'doc_md_html' || id === 'doc_to_pdf') {
      files.push(new File(['# OmniConvert Sample\n\nLocal offline document.\n'], 'sample_notes.md', { type: 'text/markdown' }));
    } else if (cat === 'PDF') {
      files.push(makeSamplePdfFile());
    } else if (id === 'data_tabular_convert' || id === 'data_to_xlsx' || id === 'data_table_clean' || id === 'data_xlsx_sheets') {
      files.push(new File(['id,name,score\n1,Alpha,95\n2,Beta,88\n3,Alpha,95\n'], 'sample_table.csv', { type: 'text/csv' }));
      if (id === 'data_xlsx_sheets') {
        files.push(new File(['id,city\n1,Pune\n2,Tokyo\n'], 'sample_cities.csv', { type: 'text/csv' }));
      }
    } else if (id === 'data_env_ini') {
      files.push(new File(['[app]\nname=OmniConvert\noffline=true\n'], 'sample_config.ini', { type: 'text/plain' }));
    } else if (id === 'data_diff') {
      files.push(
        new File(['{"name":"OmniConvert","version":1}\n'], 'sample_a.json', { type: 'application/json' }),
        new File(['{"name":"OmniConvert","version":2}\n'], 'sample_b.json', { type: 'application/json' })
      );
    } else if (id === 'data_yaml_toml_xml') {
      files.push(new File(['app: OmniConvert\nversion: 1\noffline: true\n'], 'sample_config.yaml', { type: 'text/yaml' }));
    } else if (cat === 'DATA') {
      files.push(new File(['{"app":"OmniConvert","version":1,"offline":true,"items":[{"name":"alpha","count":3},{"name":"beta","count":7}]}'], 'sample_config.json', { type: 'application/json' }));
    } else if (cat === 'AUD') {
      files.push(makeSampleWavFile('sample_tone1.wav', 440));
      if (tool?.multi_input) files.push(makeSampleWavFile('sample_tone2.wav', 554));
    } else if (id === 'arc_create') {
      files.push(
        await makeSamplePngFile('sample_cover.png'),
        new File(['OmniConvert archive item.\n'], 'sample_readme.txt', { type: 'text/plain' })
      );
    } else if (id.startsWith('arc_')) {
      const zipBlob = buildStoreZip([
        { name: 'hello.txt', data: 'OmniConvert sample archive payload\n' },
        { name: 'meta.json', data: '{"offline":true}\n' },
      ]);
      files.push(new File([zipBlob], 'sample_bundle.zip', { type: 'application/zip' }));
    } else {
      files.push(await makeSamplePngFile('sample_cover.png', false));
      if (tool?.multi_input) {
        files.push(await makeSamplePngFile('sample_alt.png', true));
      }
    }
    return files;
  }

  async function loadSamples() {
    hideBanners();
    const tool = getSelectedTool();
    if (tool && (tool.category === 'VID' || tool.id.startsWith('font_') || tool.id === 'data_xlsx_export' || tool.id === 'data_sqlite')) {
      toast('Add a local file or path matching this tool');
    }
    const sampleFiles = await buildSamplesForTool(tool);
    state.queue = sampleFiles.map((file) => {
      const extMatch = file.name.match(/\.([^.]+)$/);
      return { file, name: file.name, ext: extMatch ? extMatch[1].toUpperCase() : 'FILE' };
    });
    state.showAllTools = false;
    renderQueue();
    toast(`${state.queue.length} sample file(s) queued`);
  }

  function formatClock(ms) {
    const total = Math.max(0, Math.floor(Number(ms) / 1000));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const seconds = total % 60;
    if (hours) {
      return `${hours}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
    }
    return `${minutes}:${String(seconds).padStart(2, '0')}`;
  }

  function formatNeeded(ms) {
    const value = Math.max(0, Number(ms) || 0);
    if (value < 1000) return `${Math.round(value)} ms`;
    if (value < 60000) return `${(value / 1000).toFixed(1)} s`;
    return formatClock(value);
  }

  function renderConvertTimer(label, value) {
    if (!dom.convertTimer) return;
    dom.convertTimer.hidden = false;
    dom.convertTimerLabel.textContent = label;
    dom.convertTimerValue.textContent = value;
  }

  function hideConvertTimer() {
    if (state.convertHideTimer) {
      clearTimeout(state.convertHideTimer);
      state.convertHideTimer = null;
    }
    if (dom.convertTimer) dom.convertTimer.hidden = true;
  }

  function startConvertTimer(toolName) {
    hideConvertTimer();
    state.convertStartedAt = Date.now();
    const tick = () => {
      const elapsed = Date.now() - state.convertStartedAt;
      renderConvertTimer(`Converting ${toolName}`, formatClock(elapsed));
      if (state.busy) {
        dom.btnRun.textContent = `Converting ${formatClock(elapsed)}`;
      }
    };
    tick();
    state.convertTimer = setInterval(tick, 250);
  }

  function stopConvertTimer(finalMs, ok) {
    if (state.convertTimer) {
      clearInterval(state.convertTimer);
      state.convertTimer = null;
    }
    const elapsed = finalMs ?? (Date.now() - state.convertStartedAt);
    renderConvertTimer(ok ? 'Time needed' : 'Stopped after', formatNeeded(elapsed));
    state.convertHideTimer = setTimeout(hideConvertTimer, 8000);
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function setBusy(isBusy) {
    state.busy = isBusy;
    dom.btnRun.disabled = isBusy;
    dom.btnRunQueue.disabled = isBusy;
    dom.btnRun.setAttribute('aria-busy', String(isBusy));
    if (!isBusy) dom.btnRun.textContent = 'Convert Files';
  }

  function buildEffectiveParams(tool) {
    const raw = { ...initToolParams(tool) };
    const clean = {};
    for (const p of tool.params) {
      let val = raw[p.name];
      if (val === '' && p.default === null) {
        val = null;
      } else if (p.kind === 'int' && val !== null && val !== undefined && val !== '') {
        val = parseInt(val, 10);
      } else if (p.kind === 'float' && val !== null && val !== undefined && val !== '') {
        val = parseFloat(val);
      } else if (p.kind === 'bool') {
        val = Boolean(val);
      }
      clean[p.name] = val;
    }
    if ('overwrite' in clean && state.preserveOriginal) {
      clean.overwrite = false;
    }
    return clean;
  }

  async function waitForAndroidJob(startPayload) {
    const started = typeof startPayload === 'string' ? JSON.parse(startPayload) : startPayload;
    if (!started?.ok || !started.job_id) {
      return started;
    }
    while (true) {
      await sleep(200);
      const status = JSON.parse(window.OmniConvertAndroid.conversionStatus(started.job_id));
      if (status.elapsed_ms !== undefined) {
        renderConvertTimer(dom.convertTimerLabel?.textContent || 'Converting', formatClock(status.elapsed_ms));
      }
      if (status.status === 'running') continue;
      if (status.result) return status.result;
      return {
        ok: false,
        error: status.error || { message: 'Conversion failed.' },
        duration_ms: status.elapsed_ms,
      };
    }
  }

  function attachAndroidDownloads(tool, response) {
    if (response.ok && response.outputs?.length) {
      response.downloads = response.outputs.map((output) => ({
        name: output.name,
        androidDataUrl: output.data_url,
        mime: output.data_url.slice(5, output.data_url.indexOf(';')),
      }));
    }
    if (tool.id === 'img_inspect' && response.ok) response.data = { files: response.files };
    return response;
  }

  async function waitForServerJob(jobId) {
    while (true) {
      const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, {
        headers: authHeaders(),
      });
      const status = await res.json();
      if (status.elapsed_ms !== undefined && state.busy) {
        renderConvertTimer(dom.convertTimerLabel?.textContent || 'Converting', formatClock(status.elapsed_ms));
      }
      if (status.status === 'running') {
        await sleep(200);
        continue;
      }
      if (status.result) return status.result;
      return {
        ok: false,
        error: status.error || { message: 'Conversion failed on local server.' },
        duration_ms: status.elapsed_ms,
      };
    }
  }

  async function postRunRequest(tool, useBatch, queuedFiles, localPaths) {
    const params = buildEffectiveParams(tool);
    if (window.OmniConvertAndroid?.isAndroid) {
      const nativeStart = {
        'Media3 Transformer': 'startRunMedia',
        'Android PDF / ML Kit': 'startRunDocument',
      }[tool.engine];
      const nativeSync = {
        'Media3 Transformer': 'runMedia',
        'Android PDF / ML Kit': 'runDocument',
      }[tool.engine];
      if (nativeStart) {
        if (queuedFiles.length !== 1) throw new Error('Select one file at a time.');
        const input = await androidSelectedFile(queuedFiles[0]);
        const bridge = window.OmniConvertAndroid;
        const start = bridge[nativeStart]
          ? bridge[nativeStart](tool.id, input.dataUrl, input.name, JSON.stringify(params))
          : bridge[nativeSync](tool.id, input.dataUrl, input.name, JSON.stringify(params));
        return attachAndroidDownloads(tool, await waitForAndroidJob(start));
      }
      if (!['img_convert', 'img_resize', 'img_inspect'].includes(tool.id)) {
        const totalBytes = queuedFiles.reduce((sum, item) => sum + item.file.size, 0);
        if (totalBytes > 24 * 1024 * 1024) throw new Error('Android jobs support up to 24 MB of input.');
        const inputs = await Promise.all(queuedFiles.map(androidSelectedFile));
        const start = window.OmniConvertAndroid.startRunExtra
          ? window.OmniConvertAndroid.startRunExtra(tool.id, JSON.stringify(inputs), JSON.stringify(params))
          : window.OmniConvertAndroid.runExtra(tool.id, JSON.stringify(inputs), JSON.stringify(params));
        return attachAndroidDownloads(tool, await waitForAndroidJob(start));
      }
      if (queuedFiles.length !== 1) throw new Error('Select one file at a time in the Android edition.');
      const item = await androidSelectedFile(queuedFiles[0]);
      const start = window.OmniConvertAndroid.startRun
        ? window.OmniConvertAndroid.startRun(tool.id, item.dataUrl, item.name, JSON.stringify(params))
        : window.OmniConvertAndroid.run(tool.id, item.dataUrl, item.name, JSON.stringify(params));
      return attachAndroidDownloads(tool, await waitForAndroidJob(start));
    }
    const endpoint = `/api/jobs${useBatch ? '?batch=1' : ''}`;

    let startRes;
    if (queuedFiles.length > 0) {
      const form = new FormData();
      form.append('tool_id', tool.id);
      form.append('params', JSON.stringify(params));
      for (const item of queuedFiles) {
        form.append('files', item.file, item.name);
      }
      if (localPaths.length) {
        form.append('local_paths', JSON.stringify(localPaths));
      }
      startRes = await fetch(endpoint, {
        method: 'POST',
        headers: authHeaders(),
        body: form,
      });
    } else {
      startRes = await fetch(endpoint, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({
          tool_id: tool.id,
          local_paths: localPaths,
          params,
        }),
      });
    }
    const started = await startRes.json();
    if (!started?.ok || !started.job_id) return started;
    return waitForServerJob(started.job_id);
  }

  async function runConvert(forceBatch = false) {
    if (state.busy) return;
    hideBanners();
    const tool = getSelectedTool();
    if (!tool) {
      showError('Tools catalog is not loaded yet.');
      return;
    }

    const queuedFiles = [...state.queue];
    const localPaths = getLocalPaths();
    const totalInputs = queuedFiles.length + localPaths.length;
    const requiresInput = tool.accepts.length > 0;
    if (requiresInput && totalInputs === 0) {
      showError(window.OmniConvertAndroid?.isAndroid
        ? 'Add files or choose Load Sample.'
        : 'Add files or enter a local path.');
      return;
    }

    const useBatch = Boolean((forceBatch && !tool.multi_input) || (!tool.multi_input && totalInputs > 1));
    setBusy(true);
    startConvertTimer(tool.name);
    let finishedOk = false;
    let finishedMs = 0;
    try {
      const payload = await postRunRequest(tool, useBatch, queuedFiles, localPaths);
      finishedMs = payload?.duration_ms ?? (Date.now() - state.convertStartedAt);
      if (!payload || payload.ok === false) {
        const msg =
          payload?.error?.message || payload?.message || 'Conversion failed on local server.';
        showError(msg);
        return;
      }

      const links = extractDownloadLinks(payload);
      const outCount = links.length || (Array.isArray(payload.outputs) ? payload.outputs.length : 0);
      const timing = ` in ${formatNeeded(finishedMs)}`;
      const summary = `Completed ${tool.name} (${outCount} output${outCount === 1 ? '' : 's'}${timing})`;
      finishedOk = true;
      const folders = new Set();
      for (const location of payload.output_locations || []) {
        const folder = location.folder;
        const key = folder.toLowerCase();
        if (folders.has(key)) continue;
        folders.add(key);
        links.push({ revealId: location.id, folder });
      }
      showSuccess(summary, links, payload.data || null);
      recordConversion(summary, links);

      // Server batch results are in request order: uploaded files, then local paths.
      const batchItems = useBatch ? payload.items : null;
      const completedFiles = new Set(queuedFiles.filter((item, index) =>
        !batchItems || batchItems[index]?.ok));
      state.queue = state.queue.filter((item) => !completedFiles.has(item));

      const completedPaths = new Map();
      localPaths.forEach((path, index) => {
        if (!batchItems || batchItems[queuedFiles.length + index]?.ok) {
          completedPaths.set(path, (completedPaths.get(path) || 0) + 1);
        }
      });
      if (completedPaths.size) {
        dom.sheetLocalPaths.value = getLocalPaths().filter((path) => {
          const count = completedPaths.get(path) || 0;
          if (!count) return true;
          completedPaths.set(path, count - 1);
          return false;
        }).join('\n');
      }
      renderQueue();
      toast(`${tool.name} finished`);
    } catch (err) {
      finishedMs = Date.now() - state.convertStartedAt;
      showError(`Request failed: ${err?.message || 'Local server unreachable'}`);
    } finally {
      stopConvertTimer(finishedMs, finishedOk);
      setBusy(false);
    }
  }

  async function inspectQueuedInputs() {
    hideBanners();
    const localPaths = getLocalPaths();
    if (!state.queue.length && !localPaths.length) {
      showError('Add a file or local path first to inspect.');
      return;
    }

    dom.sheetInspectOut.hidden = false;
    dom.sheetInspectOut.textContent = 'Inspecting input...';
    try {
      if (window.OmniConvertAndroid?.isAndroid) {
        if (state.queue.length !== 1) throw new Error('Select one image at a time in the Android edition.');
        const item = await androidSelectedFile(state.queue[0]);
        const data = JSON.parse(window.OmniConvertAndroid.inspect(item.dataUrl, item.name));
        if (!data.ok) throw new Error(data.error?.message || 'Inspection failed.');
        dom.sheetInspectOut.textContent = JSON.stringify(data, null, 2);
        return;
      }
      let res;
      if (state.queue.length > 0) {
        const form = new FormData();
        for (const item of state.queue) {
          form.append('files', item.file, item.name);
        }
        if (localPaths.length) {
          form.append('local_paths', JSON.stringify(localPaths));
        }
        res = await fetch('/api/inspect', {
          method: 'POST',
          headers: authHeaders(),
          body: form,
        });
      } else {
        res = await fetch('/api/inspect', {
          method: 'POST',
          headers: authHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ local_paths: localPaths }),
        });
      }
      const data = await res.json();
      if (!data || data.ok === false) {
        dom.sheetInspectOut.textContent = data?.error?.message || 'Inspection failed.';
        return;
      }
      dom.sheetInspectOut.textContent = JSON.stringify(data, null, 2);
    } catch (err) {
      dom.sheetInspectOut.textContent = `Inspect error: ${err?.message || 'Unavailable'}`;
    }
  }

  async function fetchTools() {
    state.toolsLoading = true;
    state.toolsError = '';
    renderGrid();
    try {
      if (window.OmniConvertAndroid?.isAndroid) {
        dom.localPathLabel.hidden = true;
        dom.sheetLocalPaths.hidden = true;
        dom.settingsOutputDir.closest('.setting-row').hidden = true;
        dom.swPreserve.closest('.setting-row').hidden = true;
        const payload = JSON.parse(window.OmniConvertAndroid.listTools());
        if (window.OmniConvertAndroid.additionalImageExtensions) {
          const extensions = JSON.parse(window.OmniConvertAndroid.additionalImageExtensions());
          for (const tool of payload.tools) tool.accepts.push(...extensions);
        }
        if (window.OmniConvertAndroid.mediaTools) {
          payload.tools.push(...JSON.parse(window.OmniConvertAndroid.mediaTools()));
        }
        if (window.OmniConvertAndroid.documentTools) {
          payload.tools.push(...JSON.parse(window.OmniConvertAndroid.documentTools()));
        }
        if (window.OmniConvertAndroid.extraTools) {
          payload.tools.push(...JSON.parse(window.OmniConvertAndroid.extraTools()));
        }
        state.tools = (payload.tools || []).map(normalizeTool);
        if (!state.tools.some((t) => t.id === state.selectedId) && state.tools.length) state.selectedId = state.tools[0].id;
        state.toolsLoading = false;
        dom.openSearch.setAttribute('aria-label', `Search ${state.tools.length} tools`);
        renderCats();
        renderGrid();
        positionCatUnderline(true);
        syncSheet();
        positionSlider(true);
        return;
      }
      dom.localPathLabel.hidden = false;
      dom.sheetLocalPaths.hidden = false;
      const res = await fetch('/api/tools');
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const payload = await res.json();
      const rawList = Array.isArray(payload) ? payload : payload?.tools || [];
      state.tools = rawList.map(normalizeTool);
      if (!state.tools.some((t) => t.id === state.selectedId) && state.tools.length) {
        state.selectedId = state.tools[0].id;
      }
      state.toolsLoading = false;
      dom.openSearch.setAttribute('aria-label', `Search ${state.tools.length} tools`);
      renderCats();
      positionCatUnderline(true);
      syncSheet();
      renderGrid();
      positionSlider(true);
    } catch (err) {
      state.toolsLoading = false;
      state.toolsError = `Could not load tools from local server (${err?.message || 'network error'}).`;
      renderCats();
      renderGrid();
    }
  }

  async function fetchHealth() {
    state.healthLoading = true;
    state.healthError = '';
    renderHealth();
    try {
      if (window.OmniConvertAndroid?.isAndroid) {
        state.health = JSON.parse(window.OmniConvertAndroid.health());
        state.healthLoading = false;
        renderHealth();
        return;
      }
      const res = await fetch('/api/health');
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      state.health = await res.json();
      state.healthLoading = false;
      renderHealth();
    } catch (err) {
      state.healthLoading = false;
      state.healthError = `Health check failed (${err?.message || 'local server unreachable'}).`;
      renderHealth();
    }
  }

  async function fetchPresets() {
    if (window.OmniConvertAndroid?.isAndroid) return;
    try {
      const res = await fetch('/api/presets');
      if (!res.ok) return;
      const data = await res.json();
      const raw = data?.presets ?? data;
      if (Array.isArray(raw)) {
        state.presets = raw;
      } else if (raw && typeof raw === 'object') {
        state.presets = Object.entries(raw).map(([name, steps]) => ({
          name,
          params: {
            action: 'run_preset',
            preset_name: name,
            steps: JSON.stringify(steps),
          },
        }));
      }
      if (state.selectedId === 'util_pipeline') syncSheet();
    } catch (_) {
      /* optional presets endpoint */
    }
  }

  async function saveCurrentPreset() {
    const tool = getSelectedTool();
    if (!tool) return;
    const name = window.prompt('Preset name:');
    if (!name || !name.trim()) return;
    try {
      const res = await fetch('/api/presets', {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({
          name: name.trim(),
          tool_id: tool.id,
          params: buildEffectiveParams(tool),
        }),
      });
      const data = await res.json();
      if (!res.ok || data?.ok === false) {
        showError(data?.error?.message || 'Could not save preset.');
        return;
      }
      toast(`Saved preset '${name.trim()}'`);
      await fetchPresets();
    } catch (err) {
      showError(`Preset save failed: ${err?.message || 'error'}`);
    }
  }

  function setupDropzone(el) {
    if (!el) return;
    el.addEventListener('dragover', (e) => {
      e.preventDefault();
      el.classList.add('drop-active');
    });
    el.addEventListener('dragleave', (e) => {
      if (!el.contains(e.relatedTarget)) {
        el.classList.remove('drop-active');
      }
    });
    el.addEventListener('drop', (e) => {
      e.preventDefault();
      el.classList.remove('drop-active');
      if (e.dataTransfer?.files?.length) {
        addFilesToQueue(e.dataTransfer.files);
      }
    });
  }

  function bindEvents() {
    document.querySelectorAll('.dock-tab').forEach((btn) => {
      btn.addEventListener('click', () => switchPane(btn.dataset.pane));
    });

    dom.catTabs.addEventListener('click', (e) => {
      const btn = e.target.closest('.cat-tab');
      if (!btn) return;
      state.showAllTools = Boolean(state.queue.length || getLocalPaths().length);
      state.activeCat = btn.dataset.cat;
      if (state.activeCat !== 'all') {
        const first = state.tools.find((t) => t.category === state.activeCat);
        if (first) state.selectedId = first.id;
      }
      renderCats();
      syncSheet();
      renderGrid();
      if (dom.catTabsWrap.hidden) dom.visualGrid.querySelector('[data-family-cat]')?.focus();
      else dom.catTabs.querySelector('[aria-selected="true"]')?.focus();
    });

    dom.catTabs.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
      const tabs = Array.from(dom.catTabs.querySelectorAll('.cat-tab'));
      const idx = tabs.indexOf(document.activeElement);
      if (idx === -1) return;
      e.preventDefault();
      const next = e.key === 'ArrowRight' ? (idx + 1) % tabs.length : (idx - 1 + tabs.length) % tabs.length;
      tabs[next].focus();
      tabs[next].click();
    });

    dom.btnToggleToolFilter.addEventListener('click', () => {
      state.showAllTools = !state.showAllTools;
      if (state.showAllTools) {
        state.activeCat = 'all';
        renderCats();
      }
      renderGrid();
    });

    dom.visualGrid.addEventListener('click', (e) => {
      if (e.target.closest('#btn-retry-tools')) {
        fetchTools();
        return;
      }
      const fam = e.target.closest('[data-family-cat]');
      if (fam) {
        state.activeCat = fam.dataset.familyCat;
        renderCats();
        renderGrid();
        dom.catTabs.querySelector('[aria-selected="true"]')?.focus();
        return;
      }
      const card = e.target.closest('[data-tool-id]');
      if (card) {
        openToolSheet(card.dataset.toolId);
      }
    });

    dom.btnAddFiles.addEventListener('click', () => dom.filePicker.click());
    dom.sheetAddFiles.addEventListener('click', () => dom.sheetFileInput.click());
    dom.filePicker.addEventListener('change', (e) => {
      addFilesToQueue(e.target.files);
      e.target.value = '';
    });
    dom.sheetFileInput.addEventListener('change', (e) => {
      addFilesToQueue(e.target.files);
      e.target.value = '';
    });

    setupDropzone(dom.fileDrop);
    setupDropzone(dom.sheetDropzone);

    dom.sheetSampleBtn.addEventListener('click', loadSamples);
    dom.sheetInspectBtn.addEventListener('click', inspectQueuedInputs);

    const clearAll = () => {
      state.queue = [];
      dom.sheetLocalPaths.value = '';
      dom.sheetInspectOut.hidden = true;
      hideBanners();
      renderQueue();
      toast('Queue cleared');
    };
    dom.btnClear.addEventListener('click', clearAll);
    dom.btnClearQueue.addEventListener('click', clearAll);

    dom.btnRun.addEventListener('click', () => runConvert(false));
    dom.btnRunQueue.addEventListener('click', () => runConvert(true));
    dom.btnFab.addEventListener('click', () => openToolSheet(state.selectedId));
    dom.closeSheet.addEventListener('click', closeToolSheet);
    dom.sheet.addEventListener('click', (e) => {
      if (e.target === dom.sheet) closeToolSheet();
    });

    dom.sheetSubtools.addEventListener('click', (e) => {
      const chip = e.target.closest('[data-subtool-id]');
      if (!chip) return;
      state.selectedId = chip.dataset.subtoolId;
      hideBanners();
      syncSheet();
      renderGrid();
    });

    dom.sheetLocalPaths.addEventListener('input', () => {
      state.showAllTools = false;
      renderQueue();
    });

    dom.sheetParams.addEventListener('click', (e) => {
      const pill = e.target.closest('[data-param-choice]');
      if (pill) {
        const tool = getSelectedTool();
        if (!tool) return;
        const params = initToolParams(tool);
        params[pill.dataset.paramName] = pill.dataset.paramChoice;
        renderParams(tool);
        return;
      }

      const sw = e.target.closest('[data-param-bool]');
      if (sw) {
        const tool = getSelectedTool();
        if (!tool) return;
        const params = initToolParams(tool);
        const next = sw.getAttribute('aria-checked') !== 'true';
        params[sw.dataset.paramBool] = next;
        sw.setAttribute('aria-checked', String(next));
        return;
      }

      const presetBtn = e.target.closest('[data-apply-preset]');
      if (presetBtn) {
        const found = state.presets.find(
          (p) => (p.name || p.id) === presetBtn.dataset.applyPreset
        );
        if (found) {
          const tool = getSelectedTool();
          if (tool && found.params) {
            state.toolParams[tool.id] = { ...initToolParams(tool), ...found.params };
            renderParams(tool);
            toast(`Loaded preset '${found.name || found.id}'`);
          }
        }
        return;
      }

      if (e.target.closest('#btn-save-preset')) {
        saveCurrentPreset();
      }
    });

    dom.sheetParams.addEventListener('input', (e) => {
      const tool = getSelectedTool();
      if (!tool) return;
      const params = initToolParams(tool);

      if (e.target.dataset.paramRange) {
        const name = e.target.dataset.paramRange;
        const kind = e.target.dataset.paramKind;
        params[name] = kind === 'int' ? parseInt(e.target.value, 10) : parseFloat(e.target.value);
        const readout = document.getElementById(`readout-${name}`);
        if (readout) readout.textContent = e.target.value;
      } else if (e.target.dataset.paramNum) {
        const name = e.target.dataset.paramNum;
        const kind = e.target.dataset.paramKind;
        params[name] =
          e.target.value === ''
            ? null
            : kind === 'int'
              ? parseInt(e.target.value, 10)
              : parseFloat(e.target.value);
      } else if (e.target.dataset.paramStr) {
        params[e.target.dataset.paramStr] = e.target.value;
      }
    });

    dom.queueViewBody.addEventListener('click', (e) => {
      const remFile = e.target.closest('[data-remove-queue]');
      if (remFile) {
        state.queue.splice(Number(remFile.dataset.removeQueue), 1);
        hideBanners();
        renderQueue();
        return;
      }
      const remPath = e.target.closest('[data-remove-path]');
      if (remPath) {
        const paths = getLocalPaths();
        paths.splice(Number(remPath.dataset.removePath), 1);
        dom.sheetLocalPaths.value = paths.join('\n');
        hideBanners();
        renderQueue();
      }
    });

    dom.swPreserve.addEventListener('click', () => {
      state.preserveOriginal = !state.preserveOriginal;
      dom.swPreserve.setAttribute('aria-checked', String(state.preserveOriginal));
      syncSheet();
      toast(state.preserveOriginal ? 'Original files preserved' : 'Overwrite allowed if supported');
    });

    dom.btnRefreshHealth.addEventListener('click', fetchHealth);

    document.querySelectorAll('[data-theme-filter]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.themeFilter = btn.dataset.themeFilter;
        document.querySelectorAll('[data-theme-filter]').forEach((other) => {
          other.setAttribute('aria-pressed', String(other === btn));
        });
        renderThemes();
      });
    });

    dom.themeList.addEventListener('click', (e) => {
      const row = e.target.closest('[data-apply-theme]');
      if (!row) return;
      applyTheme(row.dataset.applyTheme, row.dataset.themeName);
    });

    dom.openSearch.addEventListener('click', openSearch);
    dom.closeSearch.addEventListener('click', closeSearch);
    dom.modalSearchInput.addEventListener('input', (e) => renderModalList(e.target.value));
    dom.searchModal.addEventListener('click', (e) => {
      if (e.target === dom.searchModal) closeSearch();
    });
    dom.modalList.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-jump-tool]');
      if (!btn) return;
      state.activeCat = btn.dataset.jumpCat;
      closeSearch();
      switchPane('convert');
      renderCats();
      openToolSheet(btn.dataset.jumpTool);
    });

    document.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        openSearch();
        return;
      }
      if (e.key === 'Escape') {
        if (!dom.searchModal.hidden || dom.searchModal.classList.contains('open')) {
          e.preventDefault();
          closeSearch();
          return;
        }
        if (!dom.sheet.hidden || dom.sheet.classList.contains('open')) {
          e.preventDefault();
          closeToolSheet();
        }
      }
    });

    window.addEventListener('resize', () => {
      requestAnimationFrame(() => {
        positionSlider(true);
        positionCatUnderline(true);
      });
    });

    if (window.ResizeObserver) {
      const ro = new ResizeObserver(() => {
        requestAnimationFrame(() => {
          positionSlider(true);
          positionCatUnderline(true);
        });
      });
      ro.observe(dom.dockNav);
      ro.observe(dom.catTabsWrap);
    }
  }

  function bootstrap() {
    try {
      const records = JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]');
      if (Array.isArray(records)) state.historyLog = records.slice(0, HISTORY_LIMIT);
    } catch (_) {
      /* ignore unreadable history */
    }
    try {
      const saved = localStorage.getItem('omniconvert-theme');
      const found = THEMES.find((t) => t.id === saved);
      if (found) applyTheme(found.id, found.name, true);
    } catch (_) {
      /* ignore */
    }

    renderCats();
    renderGrid();
    renderQueue();
    renderThemes();
    renderHealth();
    if (window.OmniConvertAndroid?.isAndroid) {
      dom.fileDropTitle.textContent = 'Choose files';
      dom.fileDropHint.hidden = true;
    }
    bindEvents();
    positionSlider(true);
    positionCatUnderline(true);
    requestAnimationFrame(() => {
      positionSlider(true);
      positionCatUnderline(true);
    });
    if (document.fonts?.ready) {
      document.fonts.ready.then(() => {
        positionSlider(true);
        positionCatUnderline(true);
      });
    }

    fetchTools();
    fetchHealth();
    fetchPresets();
  }

  if (window.OmniConvertAndroid?.readSharedInput) {
    window.omniImportSharedFiles = importAndroidSharedFiles;
  }
  bootstrap();
})();

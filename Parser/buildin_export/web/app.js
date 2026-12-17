/* Buildin → Markdown — интерфейс. Читабельный просмотр: локальные marked + DOMPurify. */
(function () {
  'use strict';

  var STORAGE_KEY = 'buildin-md-exporter.last-job';
  var numberFormat = new Intl.NumberFormat('ru-RU');
  var ui = {};
  var state = {
    job: null,
    jobId: null,
    followToken: 0,
    timer: null,
    pollAttempts: 0,
    loadedJobId: null,
    selectedPageId: null,
    selectedPath: null,
    previewCache: new Map(),
    previewToken: 0,
    currentMarkdown: '',
    lastLogKey: '',
    toastTimer: null,
    view: 'reader',
    sourceMode: false,
    tocCount: 0,
    graphBuiltForJobId: null,
    graphData: null,
    graphNodes: new Map(),
    graphEdges: new Map(),
    graphZoom: 1,
    graphFitPending: true
  };

  function byId(id) { return document.getElementById(id); }

  function cacheUi() {
    ui.form = byId('export-form');
    ui.urlField = byId('url-field');
    ui.urlInput = byId('url-input');
    ui.submitBtn = byId('submit-button');
    ui.submitLabel = ui.submitBtn.querySelector('.btn-label');
    ui.formError = byId('form-error');
    ui.exampleBtn = byId('example-button');
    ui.maxPages = byId('max-pages');
    ui.maxDepth = byId('max-depth');
    ui.maxAsset = byId('max-asset-mb');
    ui.follow = byId('follow-links');
    ui.settingsSummary = byId('settings-summary');
    ui.workspace = byId('workspace');

    ui.progressPanel = byId('progress-panel');
    ui.pkicker = byId('progress-kicker');
    ui.ptitle = byId('progress-title');
    ui.pmessage = byId('progress-message');
    ui.percentValue = byId('percent-value');
    ui.progressBar = byId('progress-bar');
    ui.pstatPages = byId('pstat-pages');
    ui.pstatAssets = byId('pstat-assets');
    ui.pstatDownloaded = byId('pstat-downloaded');
    ui.pstatLinks = byId('pstat-links');
    ui.logBox = byId('log-box');
    ui.logList = byId('log-list');
    ui.logCount = byId('log-count');

    ui.errorPanel = byId('error-panel');
    ui.errorMessage = byId('error-message');
    ui.retryBtn = byId('retry-button');
    ui.errorNewBtn = byId('error-new-button');

    ui.resultPanel = byId('result-panel');
    ui.resultTitle = byId('result-title');
    ui.resultSpace = byId('result-space');
    ui.resultSource = byId('result-source');
    ui.resultPagesChip = byId('result-pages-chip');
    ui.resultAssetsChip = byId('result-assets-chip');
    ui.resultWordsChip = byId('result-words-chip');
    ui.downloadArchive = byId('download-archive');
    ui.archiveName = byId('archive-name');
    ui.archiveSize = byId('archive-size');
    ui.noticeBox = byId('notice-box');
    ui.noticeList = byId('notice-list');
    ui.statPages = byId('stat-pages');
    ui.statPagesNote = byId('stat-pages-note');
    ui.statAssets = byId('stat-assets');
    ui.statAssetsNote = byId('stat-assets-note');
    ui.statBytes = byId('stat-bytes');
    ui.statBytesNote = byId('stat-bytes-note');
    ui.statLinks = byId('stat-links');
    ui.statLinksNote = byId('stat-links-note');
    ui.treeCount = byId('tree-count');
    ui.pageTree = byId('page-tree');
    ui.previewTitle = byId('preview-title');
    ui.previewPath = byId('preview-path');
    ui.copyBtn = byId('copy-md');
    ui.downloadMd = byId('download-md');
    ui.preview = byId('markdown-preview');
    ui.markdownReader = byId('markdown-reader');
    ui.sourceWrap = byId('markdown-source-wrap');
    ui.sourceToggle = byId('reader-source-toggle');
    ui.readerToc = byId('reader-toc');
    ui.readerTocNav = byId('reader-toc-nav');
    ui.viewTabReader = byId('view-tab-reader');
    ui.viewTabGraph = byId('view-tab-graph');
    ui.readerView = byId('reader-view');
    ui.graphView = byId('graph-view');
    ui.viewNote = byId('view-note');
    ui.graphSummary = byId('graph-summary');
    ui.graphScroll = byId('graph-scroll');
    ui.branchGraph = byId('branch-graph');
    ui.graphEmpty = byId('graph-empty');
    ui.graphPageList = byId('graph-page-list');
    ui.graphZoomIn = byId('graph-zoom-in');
    ui.graphZoomOut = byId('graph-zoom-out');
    ui.graphFitButton = byId('graph-fit-button');
    ui.graphZoomValue = byId('graph-zoom-value');

    ui.recentSection = byId('recent-section');
    ui.recentList = byId('recent-list');
    ui.appVersion = byId('app-version');
    ui.toast = byId('toast');
  }

  function isActive(status) { return status === 'queued' || status === 'running'; }

  function pluralRu(n, one, few, many) {
    var n10 = n % 10;
    var n100 = n % 100;
    if (n10 === 1 && n100 !== 11) return one;
    if (n10 >= 2 && n10 <= 4 && (n100 < 12 || n100 > 14)) return few;
    return many;
  }

  function formatBytes(value) {
    var n = Number(value) || 0;
    if (n < 1024) return Math.round(n) + ' Б';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1).replace('.', ',') + ' КБ';
    if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1).replace('.', ',') + ' МБ';
    return (n / 1024 / 1024 / 1024).toFixed(2).replace('.', ',') + ' ГБ';
  }

  function formatNumber(value) {
    var n = Number(value) || 0;
    return numberFormat.format(n);
  }

  function formatTime(iso) {
    var date = new Date(iso);
    if (isNaN(date.getTime())) return '';
    return date.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }

  function formatDate(iso) {
    var date = new Date(iso);
    if (isNaN(date.getTime())) return '';
    return date.toLocaleString('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  }

  function fileUrl(jobId, path, download) {
    return '/api/jobs/' + encodeURIComponent(jobId) + '/file?path=' + encodeURIComponent(path) + (download ? '&download=1' : '');
  }

  function basename(path) {
    var parts = String(path || '').split('/');
    return parts[parts.length - 1] || '';
  }

  function showToast(message) {
    if (!message) return;
    window.clearTimeout(state.toastTimer);
    ui.toast.textContent = message;
    ui.toast.hidden = false;
    window.requestAnimationFrame(function () { ui.toast.classList.add('is-visible'); });
    state.toastTimer = window.setTimeout(function () {
      ui.toast.classList.remove('is-visible');
      window.setTimeout(function () { ui.toast.hidden = true; }, 220);
    }, 2600);
  }

  function setFormBusy(busy) {
    ui.submitBtn.disabled = !!busy;
    ui.submitLabel.textContent = busy ? 'Запускаем…' : 'Разобрать страницу';
  }

  function clearFormError() {
    ui.formError.hidden = true;
    ui.formError.textContent = '';
    ui.urlField.classList.remove('invalid');
    ui.urlInput.removeAttribute('aria-invalid');
  }

  function showFormError(message, focus) {
    ui.formError.textContent = message;
    ui.formError.hidden = false;
    ui.urlField.classList.add('invalid');
    ui.urlInput.setAttribute('aria-invalid', 'true');
    if (focus !== false) ui.urlInput.focus();
  }

  function validateUrlInput(value) {
    var text = String(value || '').trim();
    if (!text) return 'Вставьте ссылку на публичную страницу Buildin.ai.';
    var uuidOnly = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    if (uuidOnly.test(text)) return '';
    var parsed;
    try { parsed = new URL(text); } catch (err) { return 'Кажется, это не ссылка. Вставьте полный адрес страницы Buildin.ai.'; }
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return 'Поддерживаются только HTTP/HTTPS-ссылки.';
    var host = parsed.hostname.toLowerCase();
    if (host !== 'buildin.ai' && !host.endsWith('.buildin.ai')) {
      return 'Это ссылка не на Buildin.ai. Нужен адрес вида https://buildin.ai/…/share/<id>.';
    }
    var location = parsed.pathname + parsed.search + parsed.hash;
    try { location = decodeURIComponent(location); } catch (err) { /* оставляем как есть */ }
    if (!/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i.test(location)) {
      return 'В ссылке не найден идентификатор страницы. Нужна публичная ссылка вида https://buildin.ai/…/share/<id>.';
    }
    return '';
  }

  function readOptions() {
    var maxPages = Number(ui.maxPages.value);
    if (!Number.isInteger(maxPages) || maxPages < 1 || maxPages > 1000) {
      ui.maxPages.focus();
      showFormError('Максимум страниц — целое число от 1 до 1000.', false);
      return null;
    }
    var maxDepth = Number(ui.maxDepth.value);
    if (!Number.isInteger(maxDepth) || maxDepth < 0 || maxDepth > 15) {
      ui.maxDepth.focus();
      showFormError('Глубина обхода — целое число от 0 до 15.', false);
      return null;
    }
    var maxAsset = Number(ui.maxAsset.value);
    if (!isFinite(maxAsset) || maxAsset < 0 || maxAsset > 2000) {
      ui.maxAsset.focus();
      showFormError('Лимит размера файла — число от 0 до 2000 МБ.', false);
      return null;
    }
    return {
      max_pages: maxPages,
      max_depth: maxDepth,
      max_asset_mb: maxAsset,
      follow_links: !!ui.follow.checked
    };
  }

  function updateSettingsSummary() {
    var asset = Number(ui.maxAsset.value);
    var parts = [];
    if (!ui.follow.checked) {
      parts.push('только исходная страница');
    } else {
      parts.push('до ' + (ui.maxPages.value || '?') + ' страниц');
      parts.push('глубина ' + (ui.maxDepth.value === '' ? '?' : ui.maxDepth.value));
    }
    parts.push(asset > 0 ? 'файлы до ' + ui.maxAsset.value + ' МБ' : 'без скачивания файлов');
    ui.settingsSummary.textContent = parts.join(' · ');
  }

  function fetchJson(url, options) {
    var request = Object.assign({ cache: 'no-store' }, options || {});
    return fetch(url, request).then(function (response) {
      return response.json().catch(function () { return null; }).then(function (payload) {
        if (!response.ok) {
          var message = payload && payload.error && payload.error.message;
          if (!message) message = 'Сервер ответил ошибкой ' + response.status + '.';
          var error = new Error(message);
          error.status = response.status;
          error.code = payload && payload.error && payload.error.code;
          throw error;
        }
        return payload;
      });
    });
  }

  function setReaderPlaceholder(message) {
    ui.markdownReader.replaceChildren();
    var note = document.createElement('p');
    note.className = 'reader-empty';
    note.textContent = message;
    ui.markdownReader.appendChild(note);
  }

  function resetJobView() {
    state.job = null;
    state.loadedJobId = null;
    state.selectedPageId = null;
    state.selectedPath = null;
    state.previewCache = new Map();
    state.previewToken += 1;
    state.currentMarkdown = '';
    state.lastLogKey = '';
    state.graphBuiltForJobId = null;
    state.graphData = null;
    state.graphNodes = new Map();
    state.graphEdges = new Map();
    state.graphZoom = 1;
    state.graphFitPending = true;
    state.view = 'reader';
    state.sourceMode = false;
    state.tocCount = 0;
    ui.progressPanel.hidden = true;
    ui.errorPanel.hidden = true;
    ui.resultPanel.hidden = true;
    ui.pageTree.replaceChildren();
    ui.logList.replaceChildren();
    ui.logCount.textContent = '';
    ui.noticeList.replaceChildren();
    ui.noticeBox.hidden = true;
    ui.readerToc.hidden = true;
    ui.readerToc.open = false;
    ui.readerTocNav.replaceChildren();
    ui.sourceWrap.hidden = true;
    ui.markdownReader.hidden = false;
    ui.sourceToggle.setAttribute('aria-pressed', 'false');
    ui.sourceToggle.textContent = 'Исходник';
    setReaderPlaceholder('Выберите страницу в дереве слева — здесь появится её содержимое.');
    ui.preview.classList.remove('preview-error');
    ui.preview.textContent = 'Выберите страницу в дереве слева — здесь появится её Markdown.';
    ui.previewTitle.textContent = 'Выберите страницу';
    ui.previewPath.textContent = '—';
    ui.branchGraph.replaceChildren();
    ui.graphPageList.replaceChildren();
    ui.graphEmpty.hidden = true;
    ui.branchGraph.setAttribute('width', '0');
    ui.branchGraph.setAttribute('height', '0');
    ui.graphSummary.textContent = 'Вершины — страницы, линии — родительские связи.';
    ui.graphZoomValue.textContent = '100%';
    ui.graphZoomIn.disabled = false;
    ui.graphZoomOut.disabled = false;
    applyView();
    setPreviewActions(false);
  }

  function setPreviewActions(enabled) {
    ui.copyBtn.setAttribute('aria-disabled', enabled ? 'false' : 'true');
    ui.downloadMd.setAttribute('aria-disabled', enabled ? 'false' : 'true');
    if (enabled) {
      ui.downloadMd.removeAttribute('tabindex');
      ui.copyBtn.removeAttribute('tabindex');
    } else {
      ui.downloadMd.setAttribute('tabindex', '-1');
      ui.copyBtn.setAttribute('tabindex', '-1');
    }
  }

  function showTaskLoading(message) {
    ui.progressPanel.hidden = false;
    ui.errorPanel.hidden = true;
    ui.resultPanel.hidden = true;
    ui.pkicker.textContent = 'Загрузка задачи';
    ui.ptitle.textContent = message || 'Получаем состояние экспорта…';
    ui.pmessage.textContent = 'Секунду…';
    ui.percentValue.textContent = '0';
    ui.progressBar.value = 0;
    ui.logList.replaceChildren();
    ui.logCount.textContent = '';
    state.lastLogKey = '';
  }

  function setPhase(job) {
    var title = 'Экспортируем страницу';
    if (job.phase === 'fetching') title = 'Изучаем страницу и ветку';
    if (job.phase === 'downloading') title = 'Скачиваем изображения и вложения';
    if (job.phase === 'rendering') title = 'Собираем Markdown-файлы';
    if (job.phase === 'packaging') title = 'Упаковываем ZIP-архив';
    if (job.status === 'queued') title = 'Задача в очереди';
    ui.pkicker.textContent = 'Идёт экспорт';
    ui.ptitle.textContent = title;
    ui.pmessage.textContent = job.message || 'Обрабатываем…';
  }

  function renderLog(job) {
    var log = job.log || [];
    var last = log.length ? log[log.length - 1] : null;
    var key = job.id + '|' + log.length + '|' + (last ? last.at + last.message : '');
    if (key === state.lastLogKey) return;
    state.lastLogKey = key;
    var fragment = document.createDocumentFragment();
    if (!log.length) {
      var empty = document.createElement('li');
      empty.className = 'log-empty';
      empty.textContent = 'Ожидаем первые события…';
      fragment.appendChild(empty);
    }
    log.forEach(function (entry) {
      var line = document.createElement('li');
      line.className = 'log-line ' + (entry.level || 'info');
      var time = document.createElement('span');
      time.className = 'log-time';
      time.textContent = formatTime(entry.at);
      var msg = document.createElement('span');
      msg.className = 'log-msg';
      msg.textContent = entry.message || '';
      line.appendChild(time);
      line.appendChild(msg);
      fragment.appendChild(line);
    });
    ui.logList.replaceChildren(fragment);
    ui.logCount.textContent = String(log.length);
    if (ui.logBox.open) ui.logList.scrollTop = ui.logList.scrollHeight;
  }

  function renderProgress(job) {
    setPhase(job);
    var progress = job.progress || {};
    var percent = Math.max(0, Math.min(100, Number(progress.percent) || 0));
    ui.percentValue.textContent = String(percent);
    ui.progressBar.value = percent;
    ui.progressBar.setAttribute('aria-valuenow', String(percent));
    ui.progressBar.setAttribute('aria-valuetext', percent + '%');
    ui.pstatPages.textContent = (progress.pages_done || 0) + ' / ' + (progress.pages_total || 0);
    ui.pstatAssets.textContent = (progress.assets_done || 0) + ' / ' + (progress.assets_total || 0);
    ui.pstatDownloaded.textContent = formatNumber(progress.assets_downloaded || 0);
    ui.pstatLinks.textContent = formatNumber(progress.assets_failed || 0);
    renderLog(job);
  }

  function renderError(job) {
    ui.errorMessage.textContent = (job.error && job.error.message) || job.message || 'Не удалось выполнить экспорт.';
    ui.retryBtn.disabled = false;
    if (job.log && job.log.length) {
      var lastError = job.log.filter(function (x) { return x.level === 'error'; }).pop();
      if (lastError && lastError.message) ui.errorMessage.textContent = lastError.message;
    }
  }

  function statsInfoFromJob(job) {
    return job.stats || {};
  }

  function renderNotice(job) {
    var notes = [];
    (job.warnings || []).forEach(function (item) { if (item) notes.push(String(item)); });
    var stats = statsInfoFromJob(job);
    if (stats.pages_failed && !notes.some(function (n) { return n.indexOf('Не удалось загрузить') !== -1; })) {
      notes.push('Не удалось загрузить страниц: ' + stats.pages_failed + '.');
    }
    if (!notes.length) {
      ui.noticeBox.hidden = true;
      ui.noticeList.replaceChildren();
      return;
    }
    var fragment = document.createDocumentFragment();
    var limit = 12;
    notes.slice(0, limit).forEach(function (note) {
      var li = document.createElement('li');
      li.textContent = note;
      fragment.appendChild(li);
    });
    if (notes.length > limit) {
      var more = document.createElement('li');
      more.textContent = 'И ещё ' + (notes.length - limit) + ' замечаний.';
      fragment.appendChild(more);
    }
    ui.noticeList.replaceChildren(fragment);
    ui.noticeBox.hidden = false;
  }

  function buildTree(job) {
    var pages = job.pages || [];
    var byIdMap = new Map();
    pages.forEach(function (page) { byIdMap.set(page.id, page); });
    var seen = new Set();
    var root = pages.filter(function (p) { return !p.parent_id; })[0] || pages[0];

    function buildList(ids) {
      var ul = document.createElement('ul');
      ul.className = 'tree-list';
      (ids || []).forEach(function (id) {
        var page = byIdMap.get(id);
        if (!page || seen.has(id)) return;
        seen.add(id);
        var li = document.createElement('li');
        li.className = 'tree-node';
        var row = document.createElement('div');
        row.className = 'tree-row';
        row.dataset.pageId = page.id;
        var bullet = document.createElement('span');
        bullet.className = 'tree-bullet';
        bullet.setAttribute('aria-hidden', 'true');
        var button = document.createElement('button');
        button.type = 'button';
        button.className = 'tree-page';
        button.dataset.pageId = page.id;
        button.textContent = page.title || 'Без названия';
        button.title = page.title || 'Без названия';
        button.addEventListener('click', function () { selectPage(page.id, true); });
        var meta = document.createElement('span');
        meta.className = 'tree-meta';
        if (page.word_count) meta.textContent = formatNumber(page.word_count) + ' сл.';
        var download = document.createElement('a');
        download.className = 'tree-download';
        download.href = fileUrl(job.id, page.path, true);
        download.download = 'buildin-' + String(page.id).slice(0, 8) + '.md';
        download.title = 'Скачать Markdown: ' + (page.title || '');
        download.setAttribute('aria-label', 'Скачать Markdown: ' + (page.title || 'Без названия'));
        download.innerHTML = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" aria-hidden="true"><path d="M12 4v10m0 0-4-4m4 4 4-4M5 19h14" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
        row.appendChild(bullet);
        row.appendChild(button);
        row.appendChild(meta);
        row.appendChild(download);
        li.appendChild(row);
        var children = (page.children || []).filter(function (childId) { return byIdMap.has(childId); });
        if (children.length) li.appendChild(buildList(children));
        ul.appendChild(li);
      });
      return ul;
    }

    if (!root) return;
    var tree = buildList([root.id]);
    var stray = pages.filter(function (p) { return !seen.has(p.id); });
    if (stray.length) {
      stray.forEach(function (page) {
        if (seen.has(page.id)) return;
        seen.add(page.id);
        var wrapper = document.createElement('ul');
        wrapper.className = 'tree-list';
        wrapper.appendChild(buildList([page.id]).firstElementChild || buildList([page.id]));
        tree.appendChild(wrapper);
      });
    }
    ui.pageTree.replaceChildren(tree);
    ui.treeCount.textContent = String(pages.length);
  }

  function selectPage(pageId, userClick) {
    var job = state.job;
    if (!job) return;
    var page = (job.pages || []).filter(function (p) { return p.id === pageId; })[0];
    if (!page) return;
    state.selectedPageId = pageId;
    state.selectedPath = page.path;
    var rows = ui.pageTree.querySelectorAll('.tree-row');
    rows.forEach(function (row) {
      var active = row.dataset.pageId === pageId;
      row.classList.toggle('is-active', active);
      if (active && userClick) row.scrollIntoView({ block: 'nearest' });
    });
    updateGraphSelection();
    loadPreview(page);
    if (userClick) {
      window.setTimeout(function () {
        ui.readerView.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }, 30);
    }
  }

  function applyView() {
    var graph = state.view === 'graph';
    ui.readerView.hidden = graph;
    ui.graphView.hidden = !graph;
    ui.viewTabReader.classList.toggle('is-active', !graph);
    ui.viewTabGraph.classList.toggle('is-active', graph);
    ui.viewTabReader.setAttribute('aria-selected', graph ? 'false' : 'true');
    ui.viewTabGraph.setAttribute('aria-selected', graph ? 'true' : 'false');
    ui.viewTabReader.setAttribute('tabindex', graph ? '-1' : '0');
    ui.viewTabGraph.setAttribute('tabindex', graph ? '0' : '-1');
    ui.viewNote.textContent = graph
      ? 'Нажмите на вершину, чтобы открыть страницу в режиме чтения. Масштаб меняется кнопками справа.'
      : 'Готовый Markdown уже отрендерен. Внутренние ссылки открывают страницы прямо здесь.';
    if (graph && state.graphFitPending) {
      state.graphFitPending = false;
      fitGraphToWidth();
    }
  }

  function setView(view) {
    state.view = view === 'graph' ? 'graph' : 'reader';
    applyView();
  }

  function applySourceMode() {
    var source = !!state.sourceMode;
    ui.sourceWrap.hidden = !source;
    ui.markdownReader.hidden = source;
    ui.readerToc.hidden = source || state.tocCount < 2;
    ui.sourceToggle.setAttribute('aria-pressed', source ? 'true' : 'false');
    ui.sourceToggle.textContent = source ? 'Читабельный вид' : 'Исходник';
  }

  function stripFrontMatter(markdown) {
    var lines = String(markdown || '').split(/\r?\n/);
    if (lines[0] === '---') {
      for (var i = 1; i < lines.length; i++) {
        if (lines[i] === '---') return lines.slice(i + 1).join('\n');
      }
    }
    return String(markdown || '');
  }

  function isExternalHref(href) {
    return /^(?:[a-z][a-z0-9+.-]*:|\/\/)/i.test(href);
  }

  function resolveLocalPath(href, basePath) {
    try {
      var url = new URL(href, 'http://reader.local/' + basePath);
      var path = decodeURIComponent(url.pathname);
      if (path.charAt(0) === '/') path = path.slice(1);
      return path;
    } catch (err) {
      return '';
    }
  }

  function rewriteReaderLinks(page) {
    var job = state.job;
    if (!job) return;
    var pageByPath = new Map();
    (job.pages || []).forEach(function (p) { pageByPath.set(p.path, p); });
    Array.prototype.forEach.call(ui.markdownReader.querySelectorAll('a[href]'), function (a) {
      var href = a.getAttribute('href') || '';
      if (!href) return;
      if (href.charAt(0) === '#') {
        var anchorId = href.slice(1);
        try { anchorId = decodeURIComponent(anchorId); } catch (err) { /* оставляем как есть */ }
        if (anchorId) a.dataset.hashTarget = anchorId;
        return;
      }
      if (isExternalHref(href) || href.indexOf('mailto:') === 0 || href.indexOf('tel:') === 0) {
        a.setAttribute('target', '_blank');
        a.setAttribute('rel', 'noopener noreferrer');
        return;
      }
      var hashPos = href.indexOf('#');
      var hash = hashPos >= 0 ? href.slice(hashPos) : '';
      var rawPath = hashPos >= 0 ? href.slice(0, hashPos) : href;
      try { rawPath = decodeURIComponent(rawPath); } catch (err) { /* ignore */ }
      var resolved = resolveLocalPath(rawPath, page.path);
      if (!resolved) return;
      if (/\.md$/i.test(resolved)) {
        var targetPage = pageByPath.get(resolved);
        if (targetPage) {
          a.classList.add('rt-page-link');
          if (targetPage.id === page.id) a.classList.add('rt-self-link');
          a.dataset.pageId = targetPage.id;
          a.setAttribute('href', '#');
          a.setAttribute('title', 'Открыть страницу: ' + (targetPage.title || 'Без названия'));
          return;
        }
        a.removeAttribute('href');
        return;
      }
      a.setAttribute('href', fileUrl(job.id, resolved, false) + hash);
      a.setAttribute('target', '_blank');
      a.setAttribute('rel', 'noopener noreferrer');
    });
    Array.prototype.forEach.call(ui.markdownReader.querySelectorAll('img[src]'), function (img) {
      var src = img.getAttribute('src') || '';
      if (!src) return;
      img.setAttribute('loading', 'lazy');
      img.setAttribute('decoding', 'async');
      if (isExternalHref(src) || src.indexOf('data:') === 0 || src.indexOf('blob:') === 0) return;
      try { src = decodeURIComponent(src); } catch (err) { /* ignore */ }
      var resolvedImg = resolveLocalPath(src, page.path);
      if (resolvedImg) img.src = fileUrl(job.id, resolvedImg, false);
    });
  }

  function buildReaderToc() {
    var headings = Array.prototype.slice.call(ui.markdownReader.querySelectorAll('h2, h3, h4'));
    state.tocCount = headings.length;
    ui.readerTocNav.replaceChildren();
    if (headings.length < 2) {
      ui.readerToc.hidden = true;
      ui.readerToc.open = false;
      return;
    }
    var fragment = document.createDocumentFragment();
    headings.forEach(function (heading) {
      var button = document.createElement('button');
      button.type = 'button';
      var level = heading.tagName === 'H2' ? 2 : (heading.tagName === 'H3' ? 3 : 4);
      button.className = 'reader-toc-link toc-level-' + level;
      button.textContent = heading.textContent.replace(/\s+/g, ' ').trim();
      button.addEventListener('click', function () {
        heading.scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
      fragment.appendChild(button);
    });
    ui.readerTocNav.replaceChildren(fragment);
    ui.readerToc.hidden = !!state.sourceMode;
    ui.readerToc.open = headings.length <= 12;
  }

  function showReaderArticle(markdown, page) {
    if (!window.marked || !window.DOMPurify || typeof window.marked.parse !== 'function' || typeof window.DOMPurify.sanitize !== 'function') {
      state.sourceMode = true;
      applySourceMode();
      showToast('Модуль чтения не загрузился — показан исходный Markdown.');
      return;
    }
    var body = stripFrontMatter(markdown);
    var html;
    try {
      html = window.marked.parse(body, { gfm: true, breaks: false });
    } catch (err) {
      setReaderPlaceholder('Не удалось отобразить Markdown: ' + (err && err.message ? err.message : 'ошибка парсера'));
      state.tocCount = 0;
      ui.readerToc.hidden = true;
      return;
    }
    var fragment = window.DOMPurify.sanitize(html, {
      USE_PROFILES: { html: true },
      RETURN_DOM_FRAGMENT: true
    });
    ui.markdownReader.replaceChildren(fragment);
    rewriteReaderLinks(page);

    Array.prototype.forEach.call(ui.markdownReader.querySelectorAll('table'), function (table) {
      if (table.parentElement && table.parentElement.classList.contains('table-scroll')) return;
      var wrapper = document.createElement('div');
      wrapper.className = 'table-scroll';
      table.parentNode.insertBefore(wrapper, table);
      wrapper.appendChild(table);
    });

    Array.prototype.forEach.call(ui.markdownReader.querySelectorAll('li > input[type="checkbox"]'), function (box) {
      if (box.parentElement) box.parentElement.classList.add('task-list-item');
    });

    var headingIndex = 0;
    Array.prototype.forEach.call(ui.markdownReader.querySelectorAll('h1, h2, h3, h4, h5, h6'), function (heading) {
      if (!heading.id) heading.id = 'reader-heading-' + headingIndex;
      headingIndex += 1;
    });

    buildReaderToc();
    applySourceMode();
  }

  function loadPreview(page) {
    var job = state.job;
    if (!job) return;
    var token = ++state.previewToken;
    var key = job.id + '|' + page.path;
    ui.previewTitle.textContent = page.title || 'Без названия';
    ui.previewPath.textContent = page.path || '—';
    setPreviewActions(false);
    state.tocCount = 0;
    state.currentMarkdown = '';
    ui.readerToc.hidden = true;
    ui.readerToc.open = false;
    ui.readerTocNav.replaceChildren();
    ui.preview.classList.remove('preview-error');
    ui.preview.textContent = 'Загружаем Markdown…';
    setReaderPlaceholder('Загружаем страницу…');
    var cached = state.previewCache.get(key);
    if (typeof cached === 'string') {
      showPreviewText(cached, token);
      return;
    }
    fetch(fileUrl(job.id, page.path, false), { cache: 'no-store' }).then(function (response) {
      if (!response.ok) throw new Error('Не удалось открыть файл (' + response.status + ').');
      return response.text();
    }).then(function (text) {
      if (token !== state.previewToken) return;
      state.previewCache.set(key, text);
      showPreviewText(text, token);
    }).catch(function (err) {
      if (token !== state.previewToken) return;
      state.currentMarkdown = '';
      setReaderPlaceholder('Не удалось загрузить страницу: ' + (err && err.message ? err.message : 'ошибка'));
      ui.preview.textContent = 'Не удалось загрузить Markdown.';
      ui.preview.classList.add('preview-error');
    });
  }

  function showPreviewText(text, token) {
    if (token !== state.previewToken) return;
    state.currentMarkdown = text;
    var shown = text;
    if (shown.length > 320000) {
      shown = shown.slice(0, 320000) + String.fromCharCode(10, 10) + '… Показаны первые 320 000 символов. Скачайте файл, чтобы увидеть его целиком.';
    }
    ui.preview.classList.remove('preview-error');
    ui.preview.textContent = shown;
    ui.preview.scrollTop = 0;
    var page = null;
    if (state.job) {
      page = (state.job.pages || []).filter(function (p) { return p.id === state.selectedPageId; })[0] || null;
    }
    if (page) showReaderArticle(text, page);
    setPreviewActions(true);
    if (state.job && page) {
      ui.downloadMd.href = fileUrl(state.job.id, page.path, true);
      ui.downloadMd.download = basename(page.path) || 'page.md';
    }
  }

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var GRAPH_COLORS = ['#d9613f', '#3f60d4', '#1c8568', '#a97b25', '#7e54b6', '#bb4d82', '#257a97', '#777d36'];

  function graphBranchColor(index) {
    if (typeof index !== 'number' || index < 0) return '#4e5776';
    return GRAPH_COLORS[index % GRAPH_COLORS.length];
  }

  function svgNode(name, attrs) {
    var node = document.createElementNS(SVG_NS, name);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) { node.setAttribute(key, String(attrs[key])); });
    }
    return node;
  }

  function wrapGraphTitle(title, maxChars) {
    var clean = String(title || 'Без названия').replace(/\s+/g, ' ').trim() || 'Без названия';
    if (clean.length <= maxChars) return [clean];
    var words = clean.split(' ');
    var lines = [];
    var current = '';
    words.forEach(function (word) {
      var candidate = current ? current + ' ' + word : word;
      if (candidate.length <= maxChars) { current = candidate; return; }
      if (current) lines.push(current);
      while (word.length > maxChars) {
        lines.push(word.slice(0, maxChars));
        word = word.slice(maxChars);
      }
      current = word;
    });
    if (current) lines.push(current);
    if (lines.length > 2) {
      lines = lines.slice(0, 2);
      lines[1] = lines[1].slice(0, maxChars - 1) + '…';
    }
    return lines;
  }

  function buildBranchGraph(job) {
    state.graphBuiltForJobId = job.id;
    state.graphData = null;
    state.graphNodes = new Map();
    state.graphEdges = new Map();
    state.graphZoom = 1;
    state.graphFitPending = true;
    ui.branchGraph.replaceChildren();
    ui.graphPageList.replaceChildren();
    var pages = job.pages || [];
    if (!pages.length) {
      ui.graphEmpty.hidden = false;
      ui.graphSummary.textContent = 'В экспорте нет страниц для отображения.';
      return;
    }
    ui.graphEmpty.hidden = true;

    var byId = new Map();
    pages.forEach(function (p) { byId.set(p.id, p); });
    var children = new Map();
    pages.forEach(function (p) { children.set(p.id, []); });
    pages.forEach(function (p) {
      var known = new Set();
      (p.children || []).forEach(function (kid) {
        if (byId.has(kid) && !known.has(kid)) { children.get(p.id).push(kid); known.add(kid); }
      });
    });
    pages.forEach(function (p) {
      if (p.parent_id && byId.has(p.parent_id) && children.get(p.parent_id).indexOf(p.id) === -1) {
        children.get(p.parent_id).push(p.id);
      }
    });
    var roots = pages.filter(function (p) { return !p.parent_id || !byId.has(p.parent_id); });
    if (!roots.length) roots = [pages[0]];

    var NODE_W = 224, NODE_H = 46, COL_STEP = 272, PAD_X = 22, PAD_TOP = 20, PAD_BOTTOM = 18, ROW_STEP = 52;
    var positions = new Map();
    var visited = new Set();
    var cursor = PAD_TOP;

    function layout(id, depth, branchIndex) {
      if (visited.has(id)) return null;
      visited.add(id);
      var childIds = (children.get(id) || []).filter(function (kid) { return !visited.has(kid); });
      var centers = [];
      childIds.forEach(function (kid, index) {
        var childBranch = branchIndex < 0 ? index : branchIndex;
        var center = layout(kid, depth + 1, childBranch);
        if (center !== null && center !== undefined) centers.push(center);
      });
      var center;
      if (centers.length) {
        center = (centers[0] + centers[centers.length - 1]) / 2;
      } else {
        center = cursor + NODE_H / 2;
        cursor += ROW_STEP;
      }
      positions.set(id, {
        x: PAD_X + depth * COL_STEP,
        y: center - NODE_H / 2,
        center: center,
        depth: depth,
        branch: depth === 0 ? -1 : branchIndex
      });
      return center;
    }

    roots.forEach(function (rootPage, index) {
      if (index > 0) cursor += ROW_STEP / 2;
      layout(rootPage.id, 0, -1);
    });
    pages.forEach(function (p) {
      if (!visited.has(p.id)) { cursor += ROW_STEP / 2; layout(p.id, 0, -1); }
    });

    var maxDepth = 0, maxBottom = 0;
    positions.forEach(function (pos) {
      if (pos.depth > maxDepth) maxDepth = pos.depth;
      var bottom = pos.y + NODE_H;
      if (bottom > maxBottom) maxBottom = bottom;
    });
    var width = PAD_X * 2 + maxDepth * COL_STEP + NODE_W;
    var height = maxBottom + PAD_BOTTOM;
    state.graphData = { width: width, height: height, byId: byId, children: children, positions: positions, roots: roots };

    ui.branchGraph.setAttribute('viewBox', '0 0 ' + width + ' ' + height);
    ui.branchGraph.setAttribute('aria-label', 'Граф ответвлений страниц: ' + pages.length + ' вершин');

    var edgesGroup = svgNode('g', { 'aria-hidden': 'true' });
    var nodesGroup = svgNode('g');
    var entries = Array.from(positions.entries()).sort(function (a, b) {
      if (a[1].depth !== b[1].depth) return a[1].depth - b[1].depth;
      return a[1].y - b[1].y;
    });

    entries.forEach(function (entry) {
      var id = entry[0], pos = entry[1], page = byId.get(id);
      var parentPos = positions.get(page.parent_id);
      if (parentPos) {
        var x1 = parentPos.x + NODE_W;
        var y1 = parentPos.y + NODE_H / 2;
        var x2 = pos.x;
        var y2 = pos.y + NODE_H / 2;
        var bend = Math.max(22, (x2 - x1) * 0.55);
        var path = svgNode('path', {
          d: 'M ' + x1 + ' ' + y1 + ' C ' + (x1 + bend) + ' ' + y1 + ', ' + (x2 - bend) + ' ' + y2 + ', ' + x2 + ' ' + y2,
          'class': 'graph-edge',
          stroke: graphBranchColor(pos.branch)
        });
        path.dataset.child = id;
        edgesGroup.appendChild(path);
        state.graphEdges.set(id, path);
      }

      var node = svgNode('g', {
        'class': 'graph-node' + (pos.depth === 0 ? ' is-root' : ''),
        transform: 'translate(' + pos.x + ' ' + pos.y + ')',
        tabindex: '0',
        role: 'button'
      });
      node.dataset.pageId = id;
      node.setAttribute('aria-label', (pos.depth === 0 ? 'Корневая страница: ' : 'Открыть страницу: ') + (page.title || 'Без названия'));
      var titleEl = svgNode('title');
      titleEl.textContent = page.title || 'Без названия';
      node.appendChild(titleEl);
      node.appendChild(svgNode('rect', { 'class': 'graph-card', x: '0', y: '0', width: NODE_W, height: NODE_H, rx: '13' }));
      node.appendChild(svgNode('rect', {
        x: '11', y: '13', width: '26', height: '20', rx: '6',
        fill: pos.depth === 0 ? '#1a2038' : graphBranchColor(pos.branch)
      }));
      var badgeText = svgNode('text', { x: '24', y: '27', 'text-anchor': 'middle', 'class': 'graph-badge-text' });
      badgeText.textContent = 'MD';
      node.appendChild(badgeText);

      var lines = wrapGraphTitle(page.title || 'Без названия', 24);
      var text = svgNode('text', { 'class': 'graph-label', x: '45' });
      lines.forEach(function (line, index) {
        var span = svgNode('tspan', { x: '45', y: lines.length === 1 ? '27' : (index === 0 ? '20' : '35') });
        span.textContent = line;
        text.appendChild(span);
      });
      node.appendChild(text);
      node.addEventListener('click', function () { openGraphNode(id); });
      node.addEventListener('keydown', function (event) {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          openGraphNode(id);
        }
      });
      nodesGroup.appendChild(node);
      state.graphNodes.set(id, node);
    });

    ui.branchGraph.appendChild(edgesGroup);
    ui.branchGraph.appendChild(nodesGroup);
    pages.forEach(function (page) {
      var item = document.createElement('li');
      var button = document.createElement('button');
      button.type = 'button';
      button.textContent = page.title || 'Без названия';
      button.addEventListener('click', function () { openGraphNode(page.id); });
      item.appendChild(button);
      ui.graphPageList.appendChild(item);
    });
    var edgeCount = state.graphEdges.size;
    ui.graphSummary.textContent = pages.length + ' ' + pluralRu(pages.length, 'страница', 'страницы', 'страниц') + ' · ' +
      edgeCount + ' ' + pluralRu(edgeCount, 'связь', 'связи', 'связей') + '. Вершины расположены по уровням вложенности.';
    applyGraphZoom(1);
    updateGraphSelection();
  }

  function applyGraphZoom(factor) {
    if (!state.graphData) return;
    var next = Math.round(Math.max(0.45, Math.min(1.6, factor)) * 100) / 100;
    state.graphZoom = next;
    ui.branchGraph.setAttribute('width', String(Math.round(state.graphData.width * next)));
    ui.branchGraph.setAttribute('height', String(Math.round(state.graphData.height * next)));
    ui.graphZoomValue.textContent = Math.round(next * 100) + '%';
    ui.graphZoomOut.disabled = next <= 0.45;
    ui.graphZoomIn.disabled = next >= 1.6;
  }

  function fitGraphToWidth() {
    if (!state.graphData) return;
    var available = ui.graphScroll.clientWidth - 16;
    if (available <= 0) return;
    var factor = Math.min(1, available / state.graphData.width);
    if (factor < 0.45) factor = 0.45;
    applyGraphZoom(factor);
  }

  function updateGraphSelection() {
    if (!state.graphData) return;
    var byId = state.graphData.byId;
    var active = state.selectedPageId;
    var ancestors = new Set();
    var cursorId = active;
    var guard = 0;
    while (cursorId && byId.has(cursorId) && guard < 500) {
      var page = byId.get(cursorId);
      if (!page.parent_id || !byId.has(page.parent_id)) break;
      ancestors.add(page.parent_id);
      cursorId = page.parent_id;
      guard += 1;
    }
    state.graphNodes.forEach(function (node, id) {
      node.classList.toggle('is-current', id === active);
      node.classList.toggle('is-ancestor', id !== active && ancestors.has(id));
      if (id === active) node.setAttribute('aria-current', 'page');
      else node.removeAttribute('aria-current');
    });
    state.graphEdges.forEach(function (edge, id) {
      edge.classList.toggle('is-route', id === active || ancestors.has(id));
    });
  }

  function openGraphNode(pageId) {
    var page = (state.job && state.job.pages || []).filter(function (p) { return p.id === pageId; })[0];
    if (!page) return;
    state.view = 'reader';
    applyView();
    selectPage(pageId, true);
  }

  function renderResult(job) {
    var result = job.result || {};
    var stats = statsInfoFromJob(job);
    var pages = job.pages || [];
    ui.resultTitle.textContent = job.title || 'Страница собрана';
    ui.resultSpace.textContent = job.space_title ? job.space_title + '  ·  ' : '';
    ui.resultSource.href = job.url || '#';
    ui.resultPagesChip.textContent = pages.length + ' ' + pluralRu(pages.length, 'страница', 'страницы', 'страниц');
    var downloaded = Number(stats.assets_downloaded) || 0;
    var skipped = Number(stats.assets_skipped) || 0;
    var failed = Number(stats.assets_failed) || 0;
    var assetChip = downloaded + ' ' + pluralRu(downloaded, 'вложение', 'вложения', 'вложений');
    if (skipped || failed) assetChip += ' · ' + (skipped + failed) + ' ' + pluralRu(skipped + failed, 'ссылка', 'ссылки', 'ссылок');
    ui.resultAssetsChip.textContent = assetChip;
    var words = Number(stats.words) || 0;
    ui.resultWordsChip.textContent = formatNumber(words) + ' ' + pluralRu(words, 'слово', 'слова', 'слов');

    ui.downloadArchive.href = '/api/jobs/' + encodeURIComponent(job.id) + '/archive';
    ui.downloadArchive.setAttribute('download', result.archive_name || 'buildin-export.zip');
    ui.archiveName.textContent = result.archive_name || 'buildin-export.zip';
    ui.archiveSize.textContent = result.archive_size ? '· ' + formatBytes(result.archive_size) : '';

    ui.statPages.textContent = formatNumber(pages.length);
    var skippedPages = (job.skipped_pages || []).length;
    ui.statPagesNote.textContent = skippedPages ? 'из-за лимитов не обойдено: ' + skippedPages : 'включая корневую';
    ui.statAssets.textContent = formatNumber(downloaded);
    if (skipped || failed) {
      var extra = [];
      if (skipped) extra.push('пропущено: ' + skipped);
      if (failed) extra.push('ошибок: ' + failed);
      ui.statAssetsNote.textContent = extra.join(' · ');
    } else {
      ui.statAssetsNote.textContent = 'фото и вложения';
    }
    ui.statBytes.textContent = formatBytes(stats.bytes_downloaded || 0);
    ui.statBytesNote.textContent = 'локальные файлы в архиве';
    ui.statLinks.textContent = formatNumber(stats.links_found || 0);
    ui.statLinksNote.textContent = 'переписаны на локальные .md';

    renderNotice(job);
    buildTree(job);
    buildBranchGraph(job);

    var rootPage = pages.filter(function (p) { return !p.parent_id; })[0] || pages[0];
    var selected = state.selectedPageId && pages.some(function (p) { return p.id === state.selectedPageId; }) ? state.selectedPageId : (rootPage ? rootPage.id : null);
    if (selected) selectPage(selected, false);
    applyView();
  }

  function applyJob(job) {
    var oldJobId = state.job ? state.job.id : null;
    var oldStatus = oldJobId === job.id ? state.job.status : null;
    var newJob = state.loadedJobId !== job.id;

    if (newJob) {
      state.loadedJobId = job.id;
      state.selectedPageId = null;
      state.selectedPath = null;
      state.previewCache = new Map();
      state.previewToken += 1;
      state.currentMarkdown = '';
      state.lastLogKey = '';
    }
    state.job = job;
    state.jobId = job.id;
    ui.workspace.hidden = false;

    if (isActive(job.status)) {
      ui.resultPanel.hidden = true;
      ui.errorPanel.hidden = true;
      ui.progressPanel.hidden = false;
      renderProgress(job);
    } else if (job.status === 'failed') {
      ui.progressPanel.hidden = true;
      ui.resultPanel.hidden = true;
      ui.errorPanel.hidden = false;
      renderError(job);
    } else if (job.status === 'completed') {
      ui.progressPanel.hidden = true;
      ui.errorPanel.hidden = true;
      ui.resultPanel.hidden = false;
      renderResult(job);
      if (oldStatus && isActive(oldStatus)) {
        window.setTimeout(function () { ui.workspace.scrollIntoView({ behavior: 'smooth', block: 'start' }); }, 80);
      }
    }
  }

  function beginTracking(jobId) {
    state.followToken += 1;
    if (state.timer) { window.clearTimeout(state.timer); state.timer = null; }
    state.jobId = jobId;
    state.pollAttempts = 0;
    try { window.localStorage.setItem(STORAGE_KEY, jobId); } catch (err) { /* приватный режим */ }
    return state.followToken;
  }

  function scheduleFollow(jobId, token, delay) {
    window.clearTimeout(state.timer);
    state.timer = window.setTimeout(function () {
      if (token !== state.followToken) return;
      fetchJson('/api/jobs/' + encodeURIComponent(jobId)).then(function (payload) {
        if (token !== state.followToken) return;
        state.pollAttempts = 0;
        var job = payload.job;
        applyJob(job);
        if (isActive(job.status)) {
          scheduleFollow(jobId, token, 650);
        } else {
          loadRecentJobs();
        }
      }).catch(function (err) {
        if (token !== state.followToken) return;
        state.pollAttempts += 1;
        if (state.pollAttempts <= 4) {
          scheduleFollow(jobId, token, 900 * state.pollAttempts);
        } else {
          showToast('Не удалось получить состояние задачи. Проверьте, запущен ли сервер.');
        }
      });
    }, typeof delay === 'number' ? delay : 500);
  }

  function trackNewJob(job) {
    var token = beginTracking(job.id);
    resetJobView();
    ui.workspace.hidden = false;
    applyJob(job);
    scrollToWorkspace(true);
    if (isActive(job.status)) scheduleFollow(job.id, token, 650);
  }

  async function openJob(jobId, options) {
    var opts = options || {};
    var token = beginTracking(jobId);
    resetJobView();
    ui.workspace.hidden = false;
    showTaskLoading();
    try {
      var payload = await fetchJson('/api/jobs/' + encodeURIComponent(jobId));
      if (token !== state.followToken) return;
      var job = payload.job;
      applyJob(job);
      if (opts.scroll) scrollToWorkspace(false);
      if (isActive(job.status)) scheduleFollow(jobId, token, 650);
    } catch (err) {
      if (token !== state.followToken) return;
      if (err && err.status === 404) {
        try { window.localStorage.removeItem(STORAGE_KEY); } catch (e) { /* ignore */ }
        ui.workspace.hidden = true;
        if (!opts.silent) showToast('Задача не найдена — возможно, данные сервера были очищены.');
        loadRecentJobs();
      } else {
        showToast((err && err.message) || 'Не удалось загрузить задачу.');
      }
    }
  }

  function restoreLastJob() {
    var saved = null;
    try { saved = window.localStorage.getItem(STORAGE_KEY); } catch (err) { return; }
    if (!saved) return;
    if (!/^[a-f0-9]{12}$/.test(saved)) {
      try { window.localStorage.removeItem(STORAGE_KEY); } catch (err) { /* ignore */ }
      return;
    }
    openJob(saved, { scroll: false, silent: true });
  }

  function scrollToWorkspace(smooth) {
    ui.workspace.hidden = false;
    window.setTimeout(function () {
      ui.workspace.scrollIntoView({ behavior: smooth ? 'smooth' : 'auto', block: 'start' });
    }, 30);
  }

  function loadRecentJobs() {
    fetchJson('/api/jobs?limit=6').then(function (payload) {
      var jobs = payload.jobs || [];
      ui.recentList.replaceChildren();
      if (!jobs.length) { ui.recentSection.hidden = true; return; }
      ui.recentSection.hidden = false;
      var fragment = document.createDocumentFragment();
      jobs.forEach(function (job) {
        var card = document.createElement('article');
        card.className = 'recent-card';
        var main = document.createElement('div');
        main.className = 'recent-main';
        var title = document.createElement('div');
        title.className = 'recent-title';
        title.textContent = job.title || ('Экспорт ' + String(job.id).slice(0, 6));
        var meta = document.createElement('div');
        meta.className = 'recent-meta';
        var badge = document.createElement('span');
        badge.className = 'recent-badge ' + job.status;
        badge.textContent = job.status === 'completed' ? '✓ готово' : (job.status === 'failed' ? '! ошибка' : '◌ идёт');
        meta.appendChild(badge);
        var pagesCount = job.stats && Number(job.stats.pages);
        if (pagesCount) {
          var pagesSpan = document.createElement('span');
          pagesSpan.textContent = pagesCount + ' ' + pluralRu(pagesCount, 'страница', 'страницы', 'страниц');
          meta.appendChild(pagesSpan);
        }
        var dateSpan = document.createElement('span');
        dateSpan.textContent = formatDate(job.created_at);
        meta.appendChild(dateSpan);
        main.appendChild(title);
        main.appendChild(meta);
        var open = document.createElement('button');
        open.type = 'button';
        open.className = 'recent-open';
        open.textContent = job.status === 'completed' ? 'Открыть' : (job.status === 'failed' ? 'Подробнее' : 'Показать');
        open.addEventListener('click', function () { openJob(job.id, { scroll: true }); });
        card.appendChild(main);
        card.appendChild(open);
        fragment.appendChild(card);
      });
      ui.recentList.replaceChildren(fragment);
    }).catch(function () { /* история не критична */ });
  }

  function loadHealth() {
    fetchJson('/api/health').then(function (payload) {
      if (payload && payload.version) ui.appVersion.textContent = payload.version;
    }).catch(function () { /* ignore */ });
  }

  function fillFormFromJob(job) {
    ui.urlInput.value = job.url || '';
    var options = job.options || {};
    if (typeof options.max_pages === 'number') ui.maxPages.value = options.max_pages;
    if (typeof options.max_depth === 'number') ui.maxDepth.value = options.max_depth;
    if (typeof options.max_asset_mb === 'number') ui.maxAsset.value = options.max_asset_mb;
    if (typeof options.follow_links === 'boolean') ui.follow.checked = options.follow_links;
    updateSettingsSummary();
    clearFormError();
  }

  function focusExportForm() {
    ui.form.scrollIntoView({ behavior: 'smooth', block: 'center' });
    window.setTimeout(function () { ui.urlInput.focus({ preventScroll: true }); }, 350);
  }

  async function onFormSubmit(event) {
    event.preventDefault();
    clearFormError();
    var url = ui.urlInput.value.trim();
    var message = validateUrlInput(url);
    if (message) { showFormError(message); return; }
    var options = readOptions();
    if (!options) return;
    setFormBusy(true);
    try {
      var payload = await fetchJson('/api/jobs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: url, options: options })
      });
      if (!payload || !payload.job) throw new Error('Сервер не вернул задачу.');
      trackNewJob(payload.job);
      loadRecentJobs();
    } catch (err) {
      showFormError((err && err.message) || 'Не удалось запустить экспорт. Проверьте соединение с сервером.');
    } finally {
      setFormBusy(false);
    }
  }

  function copyCurrentMarkdown() {
    if (!state.currentMarkdown) return;
    var done = function () { showToast('Markdown скопирован в буфер обмена'); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(state.currentMarkdown).then(done).catch(function () { fallbackCopy(done); });
    } else {
      fallbackCopy(done);
    }
  }

  function fallbackCopy(callback) {
    var area = document.createElement('textarea');
    area.value = state.currentMarkdown;
    area.className = 'clipboard-helper';
    area.setAttribute('readonly', '');
    document.body.appendChild(area);
    area.select();
    try { document.execCommand('copy'); callback(); }
    catch (err) { showToast('Не удалось скопировать. Выделите текст в окне предпросмотра.'); }
    area.remove();
  }

  function bindEvents() {
    ui.form.addEventListener('submit', onFormSubmit);
    ui.urlInput.addEventListener('input', function () {
      if (!ui.formError.hidden) clearFormError();
    });
    ui.exampleBtn.addEventListener('click', function () {
      var example = ui.exampleBtn.getAttribute('data-example-url') || '';
      ui.urlInput.value = example;
      clearFormError();
      ui.form.requestSubmit();
    });
    [ui.maxPages, ui.maxDepth, ui.maxAsset, ui.follow].forEach(function (input) {
      input.addEventListener('input', updateSettingsSummary);
      input.addEventListener('change', updateSettingsSummary);
    });
    ui.retryBtn.addEventListener('click', function () {
      if (!state.job) return;
      fillFormFromJob(state.job);
      ui.form.requestSubmit();
    });
    ui.errorNewBtn.addEventListener('click', function () {
      if (state.job) fillFormFromJob(state.job);
      focusExportForm();
    });
    ui.copyBtn.addEventListener('click', copyCurrentMarkdown);

    ui.viewTabReader.addEventListener('click', function () { setView('reader'); });
    ui.viewTabGraph.addEventListener('click', function () { setView('graph'); });
    [ui.viewTabReader, ui.viewTabGraph].forEach(function (tab) {
      tab.addEventListener('keydown', function (event) {
        if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
          event.preventDefault();
          var target = tab === ui.viewTabReader ? ui.viewTabGraph : ui.viewTabReader;
          target.focus();
          target.click();
        }
      });
    });

    ui.sourceToggle.addEventListener('click', function () {
      if (!state.currentMarkdown) return;
      state.sourceMode = !state.sourceMode;
      applySourceMode();
    });

    ui.graphZoomIn.addEventListener('click', function () { applyGraphZoom(state.graphZoom + 0.1); });
    ui.graphZoomOut.addEventListener('click', function () { applyGraphZoom(state.graphZoom - 0.1); });
    ui.graphFitButton.addEventListener('click', function () {
      state.graphFitPending = false;
      fitGraphToWidth();
    });

    ui.markdownReader.addEventListener('click', function (event) {
      if (!event.target || !event.target.closest) return;
      var pageLink = event.target.closest('a[data-page-id]');
      if (pageLink) {
        event.preventDefault();
        selectPage(pageLink.dataset.pageId, true);
        return;
      }
      var hashLink = event.target.closest('a[data-hash-target]');
      if (hashLink) {
        event.preventDefault();
        var destination = document.getElementById(hashLink.dataset.hashTarget);
        if (destination) destination.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    });
  }

  function init() {
    cacheUi();
    bindEvents();
    updateSettingsSummary();
    loadHealth();
    loadRecentJobs();
    restoreLastJob();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();

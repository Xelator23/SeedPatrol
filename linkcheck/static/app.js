(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  };
  const state = { data: null, view: 'all', page: 'movies', query: '', loading: false, refreshAgain: false, pending: false, pendingScan: null, scanGeneration: 0, timer: null, trackerSignature: '', movieSignature: '', wasRunning: false, lastAnnouncement: '', preferenceGeneration: 0, preferenceWrites: 0, preferenceQueue: Promise.resolve(), managerSignature: '', managerDrafts: new Map(), managerTarget: '', managerSources: new Set(), managerMessage: '' };
  const historyView = { items: [], total: 0, offset: 0, limit: 50, kind: '', library: '', loading: false, pending: false, signature: '', requestId: 0, detailTrigger: null, detailItem: null, detailRequestId: 0, detailLoading: false, deleteTarget: null, deleteTrigger: null };
  const importRecoveryView = { historyId: null, journalId: null, movieId: null, pending: false, error: '', message: '' };
  const settingsView = { loaded: false, loading: false, dirty: false, busy: false, generation: 0 };
  let instanceRevision = '', switchingInstance = false;
  const quiView = { context: null, preview: null, loading: false, pending: false, error: '', trigger: null, requestId: 0, signature: '', reviewing: false, dismissId: null, previousJobId: null };
  const quiBatchView = { preview: null, reviewing: false, loading: false, pending: false, error: '', trigger: null, requestId: 0, signature: '', resumeId: null };
  const quiSearchView = { data: null, loaded: false, polling: false, pollId: 0, generation: 0, preview: null, selection: null, selectionLocked: false, setupNeeded: false, uncertainStart: false, movieId: null, reviewing: false, loading: false, pending: false, error: '', pollError: '', trigger: null, requestId: 0, signature: '', filmsOpen: new Set() };
  const quiMappingView = { indexers: [], mappings: {}, drafts: {}, loaded: false, loading: false, pending: false, requestId: 0, error: '', trigger: null };
  const searchAutoView = { jobId: null, options: null, loading: false, pending: false, requestId: 0, error: '', uncertain: false };
  const quiSettings = { instances: [], directories: [], keyConfigured: false, loading: false, requestId: 0, sourceUrl: '' };
  const trackerHostsOpen = new Set();
  const failedTrackerIcons = new Set();
  const linkedStates = new Set(['linked', 'shared']);
  const missingStates = new Set(['missing', 'copy', 'candidate']);
  const labels = { linked: 'Hardlink bestätigt', shared: 'Gemeinsam genutzte Datei', copy: 'SHA-identische Kopie · kein Hardlink', missing: 'Keine Verknüpfung gefunden', candidate: 'Kein Hardlink · Inhaltsprüfung offen', unknown: 'Zuordnung unklar' };
  const coverLabels = { linked: 'Hardlink', shared: 'Gemeinsame Datei', copy: 'SHA-Kopie', missing: 'Link fehlt', candidate: 'SHA-Scan nötig', unknown: 'Unklar' };
  const coverPriority = { missing: 0, candidate: 1, copy: 2, unknown: 3, linked: 4, shared: 4 };
  const icons = { linked: '✓', shared: '✓', copy: '◇', missing: '−', candidate: '◇', unknown: '?' };
  const coverData = new WeakMap();
  const repairView = { context: null, choosing: false, pending: '', error: '', trigger: null, signature: '' };
  const nfoView = { scope: null, pending: null, error: '', signature: '' };
  const importView = { sourceCandidate: null, context: null, choosing: false, pending: '', loading: false, options: null, error: '', validationError: false, trigger: null, signature: '', requestId: 0, preferenceVersion: 0, preferenceNote: '', pathNote: '', pathRequestId: 0, pathLoading: false, pathManual: false };
  let importPreferenceQueue = Promise.resolve();
  let movieTrackersTrigger = null;
  let movieDetailsTrigger = null;
  const coverObserver = typeof ResizeObserver === 'function' ? new ResizeObserver(entries => {
    entries.forEach(entry => updateCoverCapsules(entry.target, entry.contentRect.width));
  }) : null;
  const coverSizes = [
    { label: 'Klein', width: 120 },
    { label: 'Kompakt', width: 170 },
    { label: 'Standard', width: 200 },
    { label: 'Groß', width: 250 },
    { label: 'Sehr groß', width: 320 }
  ];
  const coverSizeStorageKey = 'xelavie-link-check.coverSize';
  function currentLibrary() { return state.page === 'sonarr' ? 'sonarr' : 'radarr'; }
  function libraryName(library) { return library === 'sonarr' ? 'Sonarr' : 'Radarr'; }
  function libraryReady(library) {
    return library === 'sonarr' ? state.data?.config?.sonarr_configured === true : state.data?.config?.configured !== false;
  }
  function scopedBody(body, library) { return library === 'sonarr' ? { ...body, library } : body; }
  const releaseView = createReleaseView({
    $, el, api, errorText, state, formatBytes, formatDate, libraryName, returnFocus, render, refresh,
    isBusy: trackerChangesBlocked, writeBlocked: torrentImportIsBlocked, expired: repairPlanExpired
  });
  const seriesView = createSonarrBrowser({
    $, el, classify, statusFor, labels, coverLabels, coverPriority, trackerName, mediaLabels, posterUrl,
    safeUrl, formatBytes, formatDate, coverSizes, validCoverSize, canSearch: () => quiSearchAvailable('sonarr'),
    isBusy: trackerChangesBlocked, phaseLabel,
    search: (trigger, ids, scope) => openQuiSearch(trigger, null, false, { ids, scope, episodeOnly: !scope }),
    openImport: (file, trigger) => openTorrentImport(file, trigger, null, 'sonarr'),
    canImport: id => torrentImportAvailable(id, 'sonarr'),
    singleScanButton,
    scan: (fileId, scope) => startScan(true, fileId, 'sonarr', scope),
    openNfo, openNfoRepair,
    repair: (file, copies, trigger) => openRepair(file, copies, trigger, 'sonarr'),
    release: (file, trigger) => releaseView.open('sonarr', file, trigger),
    selectionChanged: () => { renderSeries(); renderQuiSearch(); }
  });
  const seedVault = createSeedVault({ $, el, api, errorText, state, settingsView, formatBytes, formatDate, libraryName, returnFocus, refresh, coverSizes, validCoverSize });
  const automation = createAutomationSettings({
    $, el, api, errorText, state, revision: () => instanceRevision, currentLibrary, refreshApp: refresh, formatDate, returnFocus, addDetail,
    isBusy: trackerChangesBlocked, expired: repairPlanExpired
  });
  const instanceTags = createInstanceTagEditors({ $, el, api, errorText, markSettingsChanged, updateSettingsControls });
  const libraryTags = createLibraryTagDialog({ $, el, api, state, currentLibrary, libraryName, errorText, returnFocus, refresh });
  function renderSeries() {
    if (state.page === 'sonarr') seriesView.render(state.data, selectedTrackers(), missingMode());
    // Outside the series view the server sends only the count, not the episode list.
    if (state.page !== 'sonarr' || !state.data?.sonarr_snapshot) {
      const open = state.data?.sonarr_open_count;
      $('nav-series-count').textContent = state.data?.config?.sonarr_configured && Number.isSafeInteger(open)
        ? open.toLocaleString('de-DE') : '';
    }
  }
  function defaultCoverSize() { return window.matchMedia('(max-width: 760px)').matches ? 1 : 2; }
  function validCoverSize(value) {
    if (value === null || value === undefined || String(value).trim() === '') return defaultCoverSize();
    const number = Number(value);
    return Number.isFinite(number) ? Math.max(0, Math.min(coverSizes.length - 1, Math.round(number))) : defaultCoverSize();
  }
  function applyCoverSize(value, persist = false) {
    const index = validCoverSize(value), size = coverSizes[index];
    $('cover-size').value = String(index);
    $('cover-size').setAttribute('aria-valuetext', size.label);
    $('cover-size-label').textContent = size.label;
    $('movie-grid').style.setProperty('--poster-min-width', `${size.width}px`);
    if (!coverObserver) requestAnimationFrame(() => $('movie-grid').querySelectorAll('.poster-frame').forEach(frame => updateCoverCapsules(frame, frame.getBoundingClientRect().width)));
    if (persist) {
      try { window.localStorage.setItem(coverSizeStorageKey, String(index)); } catch { /* The slider also works when browser storage is blocked. */ }
    }
  }
  function restoreCoverSize() {
    let value = null;
    try { value = window.localStorage.getItem(coverSizeStorageKey); } catch { /* Use the responsive default if storage is unavailable. */ }
    applyCoverSize(value);
  }

  function safeUrl(value, allowRelative = false) {
    if (typeof value !== 'string' || !value.trim()) return null;
    try {
      const url = new URL(value, window.location.origin);
      if (!['http:', 'https:'].includes(url.protocol)) return null;
      if (!allowRelative && !/^https?:\/\//i.test(value)) return null;
      return url.href;
    } catch { return null; }
  }
  function errorText(error) { return error instanceof Error ? error.message : String(error || 'Unbekannter Fehler'); }
  function showNotice(message) { $('notice').textContent = message || ''; $('notice').hidden = !message; }
  async function api(path, method = 'GET', body) {
    const options = { method, credentials: 'same-origin', headers: { Accept: 'application/json' } };
    const revision = instanceRevision;
    if (revision) options.headers['X-SeedPatrol-Revision'] = revision;
    if (method !== 'GET') {
      options.headers['X-LinkCheck-Request'] = '1';
      if (body instanceof FormData) options.body = body;
      else { options.headers['Content-Type'] = 'application/json'; options.body = JSON.stringify(body === undefined ? {} : body); }
    }
    const response = await fetch(path, options);
    let data;
    try { data = await response.json(); } catch { data = {}; }
    if (data?.instance_changed && revision === instanceRevision) {
      if (!settingsView.dirty && !seedVault.hasUnsavedChanges?.() && !automation.hasUnsavedChanges() && !switchingInstance) window.location.reload();
      throw new Error(data.error);
    }
    if (data?.instance_revision && response.ok) {
      if (instanceRevision && data.instance_revision !== instanceRevision
          && (method === 'GET' || revision !== instanceRevision)) {
        throw new Error('Die Instanz wurde geändert. Bitte die Seite neu laden.');
      }
      instanceRevision = data.instance_revision;
    }
    if (!response.ok) { const error = new Error(typeof data.error === 'string' ? data.error : typeof data.detail === 'string' ? data.detail : `Anfrage fehlgeschlagen (HTTP ${response.status}).`); error.status = response.status; throw error; }
    return data;
  }
  function posterUrl(path) {
    if (!instanceRevision || instanceRevision === 'default') return path;
    const url = new URL(path, window.location.origin);
    if (url.origin !== window.location.origin) return path;
    url.searchParams.set('instance', instanceRevision);
    return url.href;
  }
  async function switchInstance(library, id) {
    const page = library === 'radarr' ? 'movies' : 'sonarr';
    if (state.data?.active_instances?.[library] === id) {
      window.location.hash = page;
      return;
    }
    if (switchingInstance || state.pending || settingsView.busy || state.data?.scan?.running) return;
    if ((settingsView.dirty || seedVault.hasUnsavedChanges?.() || automation.hasUnsavedChanges())
        && !window.confirm('Ungespeicherte Einstellungen verwerfen und die Instanz wechseln?')) return;
    switchingInstance = true;
    renderInstances();
    try {
      await api('/api/instances/switch', 'POST', { library, id });
      // Re-create every dialog and selection, including those with overlapping Arr IDs.
      window.history.replaceState(null, '', '#' + page);
      window.location.reload();
    } catch (error) {
      switchingInstance = false;
      renderInstances();
      showNotice(errorText(error));
    }
  }
  function renderInstances() {
    for (const [library, page] of [['radarr', 'movies'], ['sonarr', 'sonarr']]) {
      const rows = state.data?.instances?.[library] || [];
      let group = $('nav-' + library + '-instances');
      if (rows.length < 2) {
        group?.remove();
        if (state.page === page) $('page-heading').textContent = pageNames[page];
        continue;
      }
      const active = state.data.active_instances[library];
      if (!group) {
        group = el('div', 'instance-nav');
        group.id = 'nav-' + library + '-instances';
        group.setAttribute('role', 'group');
        group.setAttribute('aria-label', libraryName(library) + '-Instanzen');
        document.querySelector('[data-page-link="' + page + '"]').after(group);
      }
      if (!group.childElementCount || group.dataset.revision !== state.data.instance_revision) {
        group.dataset.revision = state.data.instance_revision;
        group.replaceChildren(...rows.map(row => {
          const button = el('button', '', row.name);
          button.type = 'button';
          button.title = libraryName(library) + ' · ' + row.name;
          button.setAttribute('aria-pressed', String(row.id === active));
          button.addEventListener('click', () => switchInstance(library, row.id));
          return button;
        }));
      }
      for (const button of group.children) {
        button.disabled = switchingInstance || (button.getAttribute('aria-pressed') !== 'true'
          && !!(state.pending || settingsView.busy || state.data.scan?.running));
      }
      if (state.page === page) {
        const title = pageNames[page] + ' · ' + rows.find(row => row.id === active).name;
        $('page-heading').textContent = title;
        document.title = title + ' · SeedPatrol';
      }
    }
  }
  function trackers() { return Array.isArray(state.data?.trackers) ? state.data.trackers : []; }
  function activeTrackers() { return trackers().filter(t => !t.ignored); }
  function selectedIds() {
    const active = activeTrackers();
    const configured = state.data?.preferences?.selected_trackers;
    if (Array.isArray(configured)) return configured.filter(id => active.some(t => t.id === id));
    const preferred = active.find(t => /rocket/i.test(String(t.id))) || active[0];
    return preferred ? [preferred.id] : [];
  }
  function selectedTrackers() { const selected = new Set(selectedIds()); return activeTrackers().filter(t => selected.has(t.id)); }
  function missingMode() { return state.data?.preferences?.missing_mode === 'all' ? 'all' : 'any'; }
  function trackerName(tracker) { return tracker.name || tracker.id || 'Unbenannter Tracker'; }
  function trackerHosts(tracker) {
    const hosts = Array.isArray(tracker.hosts) ? tracker.hosts.filter(host => typeof host === 'string' && host) : [];
    return [...new Set(hosts.length ? hosts : [String(tracker.id || '')])];
  }
  function trackerCountLabel(tracker) {
    const count = state.data?.snapshot?.tracker_counts?.[tracker.id];
    if (Number.isInteger(count)) return `${count.toLocaleString('de-DE')} ${count === 1 ? 'Torrent' : 'Torrents'} im Client`;
    return count === null ? 'Anzahl nach nächstem Scan' : '';
  }
  function trackerChangesBlocked() { return state.pending || Boolean(state.data?.scan?.running) || quiSearchView.data?.running === true; }
  function usingQuiBackend() { return state.data?.config?.torrent_backend === 'qui'; }
  function trackerManagedByQui(tracker) { return usingQuiBackend() || tracker?.managed_by === 'qui'; }
  function editableTrackers() { return activeTrackers().filter(tracker => !trackerManagedByQui(tracker)); }
  function trackerIcon(tracker) {
    const wrapper = el('span', 'tracker-brand-icon'); wrapper.setAttribute('aria-hidden', 'true');
    const fallback = el('span', 'tracker-icon-fallback', Array.from(String(trackerName(tracker)))[0]?.toLocaleUpperCase('de-DE') || '•'); wrapper.append(fallback);
    let url = null;
    try { if (typeof tracker.icon_url === 'string' && tracker.icon_url.startsWith('/api/tracker-icons/')) { const parsed = new URL(tracker.icon_url, window.location.origin); const version = !parsed.search || /^\?v=[a-f0-9]{16}-[a-f0-9]{16}$/.test(parsed.search); if (parsed.origin === window.location.origin && parsed.pathname.startsWith('/api/tracker-icons/') && version && !parsed.hash) url = parsed.href; } } catch { /* Invalid icon metadata uses the local initials fallback. */ }
    if (url && !failedTrackerIcons.has(url)) {
      const image = el('img'); image.alt = ''; image.decoding = 'async';
      image.addEventListener('load', () => { fallback.hidden = true; });
      image.addEventListener('error', () => { failedTrackerIcons.add(url); image.remove(); fallback.hidden = false; });
      image.src = url; wrapper.append(image);
    }
    return wrapper;
  }
  function statusFor(movie, trackerId) {
    const raw = movie.statuses?.[trackerId];
    if (!raw || typeof raw !== 'object') return { status: 'unknown', reason: 'Für diesen Tracker liegt noch kein Prüfergebnis vor.', torrent_names: [] };
    return { ...raw, status: Object.prototype.hasOwnProperty.call(labels, raw.status) ? raw.status : 'unknown' };
  }
  function classify(movie, selected) {
    if (!selected.length) return 'unselected';
    const statuses = selected.map(t => statusFor(movie, t.id).status);
    const present = statuses.some(s => linkedStates.has(s));
    const absent = statuses.some(s => missingStates.has(s));
    const uncertain = statuses.some(s => !linkedStates.has(s) && !missingStates.has(s));
    if (missingMode() === 'all') {
      if (present) return 'linked';
      return uncertain ? 'unknown' : 'open';
    }
    if (absent) return 'open';
    return uncertain ? 'unknown' : 'linked';
  }
  function hasCopy(movie, selected) { return selected.some(t => statusFor(movie, t.id).status === 'copy'); }
  function formatBytes(value) {
    const bytes = Number(value);
    if (!Number.isFinite(bytes) || bytes < 0) return '—';
    const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    let size = bytes, index = 0;
    while (size >= 1024 && index < units.length - 1) { size /= 1024; index += 1; }
    return `${size.toLocaleString('de-DE', { maximumFractionDigits: index ? 1 : 0 })} ${units[index]}`;
  }
  function formatDate(value) {
    if (!value) return null;
    const date = new Date(typeof value === 'number' && value < 1e12 ? value * 1000 : value);
    return Number.isNaN(date.getTime()) ? String(value) : new Intl.DateTimeFormat('de-DE', { dateStyle: 'medium', timeStyle: 'short' }).format(date);
  }
  function qualityLabel(quality) {
    if (typeof quality === 'string') return quality;
    const name = quality?.quality?.name || quality?.name;
    return typeof name === 'string' ? name : '';
  }
  function mediaLabels(movie) {
    const raw = movie.media_info;
    const info = raw && typeof raw === 'object' && !Array.isArray(raw) ? raw : {};
    const text = key => typeof info[key] === 'string' ? info[key].trim() : '';
    const quality = qualityLabel(movie.quality);
    const qualityResolution = quality.match(/\b(2160|1080|720|576|480)[pi]\b/i)?.[0] || '';
    const resolution = text('resolution') || (qualityResolution.toLowerCase() === '2160p' ? '4K' : qualityResolution);
    const rawSources = movie.media_info_sources;
    const sources = rawSources && typeof rawSources === 'object' && !Array.isArray(rawSources) ? rawSources : {};
    const source = key => ['radarr', 'sonarr', 'filename'].includes(sources[key]) ? sources[key] : '';
    return { quality, resolution, video: text('video_codec'), range: text('dynamic_range'),
      audio: [text('audio_codec'), text('audio_channels')].filter(Boolean).join(' · '),
      audioCodec: text('audio_codec'), audioChannels: text('audio_channels'),
      sources: { resolution: text('resolution') ? source('resolution') : qualityResolution ? 'quality' : '', video: source('video_codec'), range: source('dynamic_range'), audioCodec: source('audio_codec'), audioChannels: source('audio_channels') } };
  }
  function movieTrackerResults(movie, selected) {
    const chosen = new Set(selected.map(tracker => tracker.id));
    const results = selected.map(tracker => ({ tracker, result: statusFor(movie, tracker.id), selected: true }));
    results.sort((a, b) => coverPriority[a.result.status] - coverPriority[b.result.status]);
    activeTrackers().filter(tracker => !chosen.has(tracker.id) && linkedStates.has(statusFor(movie, tracker.id).status))
      .forEach(tracker => results.push({ tracker, result: statusFor(movie, tracker.id), selected: false }));
    return results;
  }
  function updateCoverCapsules(frame, width) {
    const data = coverData.get(frame);
    if (!data) return;
    const shown = Math.min(width >= 180 ? 2 : 1, data.results.length);
    data.capsules.forEach((capsule, index) => { capsule.hidden = index >= shown; });
    const remaining = data.results.length - shown;
    data.more.hidden = remaining === 0;
    data.more.textContent = `+${remaining}`;
    data.more.setAttribute('aria-label', `${remaining} weitere Tracker mit Status für ${data.title} anzeigen`);
    data.more.title = `${remaining} weitere Tracker mit Status anzeigen`;
  }
  function openMovieTrackers(movie, results, trigger) {
    movieTrackersTrigger = trigger;
    $('movie-trackers-title').textContent = String(movie.title || 'Film');
    $('movie-trackers-description').textContent = `${results.length} Tracker · Ausgewählte Tracker und weitere bestätigte Verbindungen.`;
    renderMovieTrackers($('movie-trackers-list'), results);
    $('movie-trackers-dialog').showModal();
  }
  function renderMovieTrackers(list, results, compact = false) {
    list.replaceChildren();
    results.forEach(({ tracker, result, selected }) => {
      const item = el('li', `movie-tracker-entry ${result.status}`);
      const heading = el('div', 'movie-tracker-heading');
      heading.append(el('strong', '', trackerName(tracker)));
      if (!compact || !selected) heading.append(el('span', 'movie-tracker-kind', selected ? 'Ausgewählt' : 'Weitere Verbindung'));
      item.append(heading);
      if (compact) {
        const status = el('span', 'movie-tracker-status', coverLabels[result.status]);
        status.title = labels[result.status];
        heading.append(status);
      } else {
        item.append(el('p', 'movie-tracker-status', `${icons[result.status]} ${labels[result.status]}`));
      }
      const reason = String(result.reason || '').trim();
      const repeatsStatus = [labels[result.status], coverLabels[result.status]].includes(reason.replace(/\.$/, ''));
      if (reason && !(compact && repeatsStatus)) item.append(el('p', 'movie-tracker-reason', reason));
      if (Array.isArray(result.torrent_names) && result.torrent_names.length) {
        const torrents = el('ul', 'movie-tracker-torrents');
        result.torrent_names.forEach(name => torrents.append(el('li', '', name)));
        if (compact) {
          const names = el('details', 'movie-check-torrents');
          names.append(el('summary', '', result.torrent_names.length === 1 ? '1 Torrent' : result.torrent_names.length + ' Torrents'), torrents);
          item.append(names);
        } else item.append(torrents);
      }
      list.append(item);
    });
  }
  function appendCoverLabels(frame, poster, movie, results) {
    if (results.length) {
      const top = el('div', 'poster-top');
      const capsules = results.slice(0, 2).map(({ tracker, result }) => {
        const badge = el('div', `cover-tracker ${result.status}`);
        badge.title = `${trackerName(tracker)}: ${labels[result.status]}`;
        badge.setAttribute('aria-label', `${trackerName(tracker)}: ${labels[result.status]}`);
        if (linkedStates.has(result.status)) {
          const symbol = el('span', 'cover-tracker-symbol', result.status === 'linked' ? '✓' : '≡'); symbol.setAttribute('aria-hidden', 'true'); badge.append(symbol);
        }
        badge.append(el('span', 'cover-tracker-name', trackerName(tracker)));
        if (!linkedStates.has(result.status)) badge.append(el('span', 'cover-tracker-status', coverLabels[result.status]));
        top.append(badge); return badge;
      });
      const more = el('button', 'cover-more'); more.type = 'button'; more.setAttribute('aria-haspopup', 'dialog');
      more.addEventListener('click', () => openMovieTrackers(movie, results, more));
      top.append(more); frame.append(top);
      coverData.set(frame, { capsules, more, results, title: String(movie.title || 'Film') });
      updateCoverCapsules(frame, 0);
      if (coverObserver) coverObserver.observe(frame);
    }
    const media = mediaLabels(movie);
    const bottom = el('div', 'poster-bottom');
    const formats = el('div', 'poster-formats');
    if (media.resolution || media.quality && media.quality !== 'Unbekannt') {
      const resolution = el('span', 'quality-chip', media.resolution || media.quality);
      resolution.title = media.quality || media.resolution; formats.append(resolution);
    }
    if (media.range) {
      const range = el('span', 'quality-chip range-chip', media.range.replace(/Dolby Vision/g, 'DV'));
      range.title = media.range; formats.append(range);
    }
    if (media.video) {
      const video = el('span', 'quality-chip video-chip', media.video); video.title = media.video; formats.append(video);
    }
    if (formats.childNodes.length) bottom.append(formats);
    if (media.audio) {
      const audio = el('span', 'quality-chip audio-chip', media.audio); audio.title = media.audio; bottom.append(audio);
    }
    if (bottom.childNodes.length) poster.append(bottom);
    return media;
  }
  function renderConnections() {
    const config = state.data?.config || {};
    $('setup-panel').hidden = ['sonarr', 'seedvault', 'settings'].includes(state.page) || config.configured !== false;
    const missing = Array.isArray(config.missing) ? config.missing : [];
    $('missing-settings').textContent = missing.length ? `Noch nicht hinterlegt: ${missing.join(', ')}` : '';
    const dl = $('connection-details');
    dl.replaceChildren();
    [['Radarr', config.radarr_url], ['Radarr im Browser', config.radarr_public_url], ['Sonarr', config.sonarr_url], ['Sonarr im Browser', config.sonarr_public_url], [usingQuiBackend() ? 'Torrent-Verbindung · Qui' : 'Torrent-Verbindung · qBittorrent', usingQuiBackend() ? config.qui_url : config.qbit_url], ['Filme', config.movie_root], ['Serien', config.sonarr_url && config.series_root], ['Torrents', config.torrent_root]].forEach(([name, value]) => {
      if (!value) return;
      dl.append(el('dt', '', name), el('dd', '', value));
    });
    $('repair-setting').textContent = config.repair_enabled === true ? 'Schreibfunktionen aktiviert. Automatische Reparaturen schaltest du je Zeitplan ein. Automatische Importe kannst du bei einer manuell gestarteten Suche freigeben.' : 'Hardlink-Reparatur deaktiviert. Aktiviere die Schreibfunktionen in Settings und binde /data im Container mit Schreibzugriff (RW) ein.';
  }
  function renderTrackers() {
    const selected = selectedIds();
    const signature = JSON.stringify([trackers(), state.data?.snapshot?.tracker_counts, selected, missingMode(), state.pending, Boolean(state.data?.scan?.running), usingQuiBackend()]);
    if (signature === state.trackerSignature) return;
    state.trackerSignature = signature;
    const active = activeTrackers(), ignored = trackers().filter(t => t.ignored);
    const focusedTracker = document.activeElement?.dataset?.trackerId;
    $('tracker-count').textContent = String(active.length);
    $('ignored-count').textContent = String(ignored.length);
    $('qui-trackers-sync').hidden = !usingQuiBackend(); $('qui-trackers-sync').disabled = trackerChangesBlocked() || !quiConfigured();
    $('tracker-source-note').hidden = !usingQuiBackend();
    $('tracker-list').replaceChildren();
    for (const tracker of active) {
      const row = el('div', 'tracker-row');
      const label = el('label', 'tracker-label');
      const checkbox = el('input');
      checkbox.type = 'checkbox'; checkbox.checked = selected.includes(tracker.id); checkbox.disabled = state.pending; checkbox.dataset.trackerId = tracker.id;
      checkbox.addEventListener('change', () => {
        const values = new Set(selectedIds());
        if (checkbox.checked) values.add(tracker.id); else values.delete(tracker.id);
        savePreferences({ selected_trackers: [...values] });
      });
      const name = el('span', 'tracker-name', trackerName(tracker));
      const hosts = trackerHosts(tracker);

      const countLabel = trackerCountLabel(tracker);
      if (countLabel) name.append(el('span', 'tracker-host', countLabel));
      label.append(checkbox); if (trackerManagedByQui(tracker) || tracker.icon_url) label.append(trackerIcon(tracker)); label.append(name);
      const remove = el('button', 'icon-button', '×');
      remove.type = 'button'; remove.title = `${trackerName(tracker)} dauerhaft ausblenden`;
      remove.setAttribute('aria-label', `${trackerName(tracker)} dauerhaft ausblenden`); remove.disabled = trackerChangesBlocked();
      remove.addEventListener('click', () => setIgnored(tracker.id, true));
      const actions = el('div', 'tracker-row-actions');
      const rename = el('button', 'icon-button tracker-edit-button', '✎'); rename.type = 'button'; rename.title = 'Umbenennen'; rename.setAttribute('aria-label', trackerName(tracker) + ' umbenennen'); rename.disabled = trackerChangesBlocked();
      rename.addEventListener('click', () => openTrackerManager(tracker.id));
      const group = el('button', 'icon-button tracker-group-button', '↔'); group.type = 'button'; group.title = hosts.length > 1 ? 'Adressen trennen' : 'Adressen zuordnen'; group.setAttribute('aria-label', trackerName(tracker) + ': ' + group.title); group.disabled = trackerChangesBlocked();
      group.addEventListener('click', () => hosts.length > 1 ? splitTracker(tracker.id) : openTrackerManager(tracker.id, true));
      if (!trackerManagedByQui(tracker)) actions.append(rename, group);
      actions.append(remove);
      const addressList = el('details', 'tracker-addresses'); addressList.dataset.trackerHosts = tracker.id; addressList.open = trackerHostsOpen.has(tracker.id);
      addressList.append(el('summary', '', hosts.length + (hosts.length === 1 ? ' Adresse' : ' Adressen')));
      const hostList = el('ul'); hosts.forEach(host => hostList.append(el('li', '', host))); addressList.append(hostList);
      addressList.addEventListener('toggle', () => { if (addressList.open) trackerHostsOpen.add(tracker.id); else trackerHostsOpen.delete(tracker.id); });
      row.append(label, actions, addressList); $('tracker-list').append(row);
    }
    if (!active.length) $('tracker-list').append(el('p', 'small muted', ignored.length ? 'Alle Tracker sind ausgeblendet. Du kannst sie unten wiederherstellen.' : usingQuiBackend() ? 'Aktualisiere die Qui-Tracker oder starte einen normalen Scan.' : 'Nach dem ersten Scan erscheinen hier die Tracker aus qBittorrent.'));
    $('selection-hint').textContent = selected.length ? `${selected.length} Tracker ausgewählt` : 'Wähle mindestens einen Tracker aus.';
    document.querySelectorAll('input[name="missing-mode"]').forEach(radio => { radio.checked = radio.value === missingMode(); radio.disabled = state.pending; });
    $('ignored-list').replaceChildren();
    for (const tracker of ignored) {
      const row = el('div', 'ignored-row');
      const restore = el('button', 'restore-button', 'Wiederherstellen'); restore.type = 'button'; restore.disabled = trackerChangesBlocked();
      restore.setAttribute('aria-label', `${trackerName(tracker)} wiederherstellen`);
      restore.addEventListener('click', () => setIgnored(tracker.id, false));
      const name = el('span', 'ignored-tracker-name'); if (trackerManagedByQui(tracker) || tracker.icon_url) name.append(trackerIcon(tracker)); name.append(el('span', '', trackerName(tracker)));
      row.append(name, restore); $('ignored-list').append(row);
    }
    if (!ignored.length) $('ignored-list').append(el('p', 'small muted', 'Keine Tracker ausgeblendet.'));
    if (focusedTracker) {
      const input = Array.from($('tracker-list').querySelectorAll('input')).find(node => node.dataset.trackerId === focusedTracker);
      if (input && !input.disabled) input.focus({ preventScroll: true });
    }
  }
  function openTrackerManager(id = null, merge = false) {
    if (usingQuiBackend()) return;
    if (id) state.managerTarget = id;
    showManagerError(''); $('tracker-manager').showModal(); renderTrackerManager(true);
    if (merge) $('tracker-merge-target').focus();
    else if (id) Array.from($('tracker-manager-list').querySelectorAll('[data-tracker-name]')).find(input => input.dataset.trackerName === id)?.focus();
  }
  function showManagerError(message) { $('tracker-manager-error').textContent = message || ''; $('tracker-manager-error').hidden = !message; }
  function updateManagerControls() {
    const blocked = trackerChangesBlocked() || usingQuiBackend();
    $('tracker-manager').querySelectorAll('[data-tracker-name], [data-save-tracker], [data-split-tracker], [data-merge-source]').forEach(control => { const id = control.dataset.trackerName || control.dataset.saveTracker || control.dataset.splitTracker || control.dataset.mergeSource; control.disabled = blocked || trackerManagedByQui(trackers().find(tracker => tracker.id === id)); });
    $('tracker-merge-target').disabled = blocked || editableTrackers().length < 2;
    $('tracker-merge-submit').disabled = blocked || !state.managerTarget || !state.managerSources.size;
    const messages = [];
    if (usingQuiBackend()) messages.push('Namen und Gruppierungen werden in Qui verwaltet. Auswahl und Ausblenden bleiben lokal im Checker.');
    else if (state.pending) messages.push('Änderung wird gespeichert …');
    else if (state.data?.scan?.running) messages.push('Während eines Scans können Tracker nicht geändert werden. Die Verwaltung ist danach wieder verfügbar.');
    else if (state.managerMessage) messages.push(state.managerMessage);
    if (state.data?.snapshot?.requires_rescan) messages.push('Starte nach den Änderungen einen normalen Scan, um Zuordnungen und Torrent-Anzahlen zu aktualisieren.');
    $('tracker-manager-notice').textContent = messages.join(' ');
    $('tracker-manager-notice').hidden = !messages.length;
  }
  function renderMergeSources() {
    const groups = editableTrackers(), valid = new Set(groups.filter(tracker => tracker.id !== state.managerTarget).map(tracker => tracker.id));
    state.managerSources = new Set([...state.managerSources].filter(id => valid.has(id)));
    $('tracker-merge-sources').replaceChildren();
    for (const tracker of groups.filter(group => group.id !== state.managerTarget)) {
      const label = el('label', 'merge-source');
      const checkbox = el('input'); checkbox.type = 'checkbox'; checkbox.dataset.mergeSource = tracker.id; checkbox.checked = state.managerSources.has(tracker.id);
      checkbox.addEventListener('change', () => { if (checkbox.checked) state.managerSources.add(tracker.id); else state.managerSources.delete(tracker.id); updateManagerControls(); });
      const text = el('span', 'merge-source-text');
      text.append(el('span', 'merge-source-name', `${trackerName(tracker)}${tracker.ignored ? ' (ausgeblendet)' : ''}`));
      trackerHosts(tracker).forEach(host => text.append(el('span', 'tracker-host', host)));
      label.append(checkbox, text); $('tracker-merge-sources').append(label);
    }
    if (!valid.size) $('tracker-merge-sources').append(el('p', 'small muted', 'Zum Zusammenfassen werden mindestens zwei Tracker benötigt.'));
    updateManagerControls();
  }
  function renderTrackerManager(force = false) {
    $('manage-trackers').hidden = usingQuiBackend(); $('manage-trackers').disabled = !state.data || usingQuiBackend();
    if (!$('tracker-manager').open && !force) return;
    const groups = trackers();
    const signature = JSON.stringify([groups, state.data?.snapshot?.tracker_counts, usingQuiBackend()]);
    if (!force && signature === state.managerSignature) { updateManagerControls(); return; }
    state.managerSignature = signature;
    const focusedName = document.activeElement?.dataset?.trackerName;
    const caret = focusedName ? document.activeElement.selectionStart : null;
    const validIds = new Set(groups.map(tracker => tracker.id));
    for (const id of state.managerDrafts.keys()) if (!validIds.has(id)) state.managerDrafts.delete(id);
    const mergeGroups = editableTrackers(), mergeIds = new Set(mergeGroups.map(tracker => tracker.id));
    if (!mergeIds.has(state.managerTarget)) state.managerTarget = selectedIds().find(id => mergeIds.has(id)) || mergeGroups[0]?.id || '';
    $('tracker-manager-list').replaceChildren();
    groups.forEach((tracker, index) => {
      const row = el('article', 'manager-tracker-row'); row.dataset.trackerId = tracker.id;
      const edit = el('div', 'manager-name-edit');
      const field = el('div', 'manager-name-field');
      const label = el('label', '', 'Name'); label.htmlFor = `tracker-name-${index}`;
      const input = el('input'); input.type = 'text'; input.id = `tracker-name-${index}`; input.dataset.trackerName = tracker.id; input.autocomplete = 'off'; input.maxLength = 120; input.value = state.managerDrafts.has(tracker.id) ? state.managerDrafts.get(tracker.id) : trackerName(tracker);
      input.setAttribute('aria-label', `Name für ${trackerHosts(tracker).join(', ')}`);
      input.addEventListener('input', () => { state.managerDrafts.set(tracker.id, input.value); });
      input.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); renameTracker(tracker.id, input.value); } });
      field.append(label, input);
      const save = el('button', 'button secondary compact', 'Speichern'); save.type = 'button'; save.dataset.saveTracker = tracker.id; save.setAttribute('aria-label', `Namen für ${trackerName(tracker)} speichern`);
      save.hidden = trackerManagedByQui(tracker);
      save.addEventListener('click', () => renameTracker(tracker.id, input.value));
      edit.append(field, save); row.append(edit);
      const meta = el('div', 'manager-tracker-meta');
      if (trackerManagedByQui(tracker)) meta.append(el('span', 'count-badge', 'In Qui verwaltet'));
      if (tracker.ignored) meta.append(el('span', 'count-badge', 'Ausgeblendet'));
      const count = trackerCountLabel(tracker); if (count) meta.append(el('span', '', count));
      if (meta.childElementCount) row.append(meta);
      const hosts = trackerHosts(tracker), list = el('ul', 'manager-hosts');
      hosts.forEach(host => list.append(el('li', '', host))); row.append(list);
      if (hosts.length > 1 && !trackerManagedByQui(tracker)) {
        const split = el('button', 'button secondary compact split-tracker', 'Adressen trennen'); split.type = 'button'; split.dataset.splitTracker = tracker.id;
        split.setAttribute('aria-label', `Adressen von ${trackerName(tracker)} trennen`);
        split.addEventListener('click', () => splitTracker(tracker.id)); row.append(split);
      }
      $('tracker-manager-list').append(row);
    });
    if (!groups.length) $('tracker-manager-list').append(el('p', 'small muted', 'Nach dem ersten Scan kannst du hier deine Tracker verwalten.'));
    const target = $('tracker-merge-target'); target.replaceChildren();
    for (const tracker of mergeGroups) {
      const hosts = trackerHosts(tracker);
      const option = el('option', '', `${trackerName(tracker)}${hosts.length > 1 ? ` · ${hosts.length} Adressen` : ''}${tracker.ignored ? ' (ausgeblendet)' : ''}`);
      option.value = tracker.id; target.append(option);
    }
    target.value = state.managerTarget;
    renderMergeSources();
    if (focusedName) {
      const input = Array.from($('tracker-manager-list').querySelectorAll('[data-tracker-name]')).find(node => node.dataset.trackerName === focusedName);
      if (input && !input.disabled) { input.focus({ preventScroll: true }); if (caret !== null) input.setSelectionRange(caret, caret); }
    }
  }
  async function changeTracker(path, method, body, message, onSuccess) {
    if (usingQuiBackend()) { showManagerError('Namen und Gruppierungen werden in Qui verwaltet.'); return; }
    if (trackerChangesBlocked()) { showManagerError('Bitte warte, bis der laufende Vorgang abgeschlossen ist.'); return; }
    state.pending = true; showManagerError(''); state.managerMessage = ''; render();
    try {
      await state.preferenceQueue;
      const result = await api(path, method, body);
      state.preferenceGeneration += 1;
      if (Array.isArray(result.trackers)) state.data.trackers = result.trackers;
      if (result.preferences) state.data.preferences = result.preferences;
      if (onSuccess) onSuccess();
      state.managerMessage = message;
      await refresh();
    } catch (error) { showManagerError(errorText(error)); }
    finally { state.pending = false; state.managerSignature = ''; render(); }
  }
  function renameTracker(id, value) {
    if (trackerManagedByQui(trackers().find(tracker => tracker.id === id))) return;
    const name = value.trim();
    if (!name) { showManagerError('Bitte gib einen Namen für den Tracker ein.'); return; }
    return changeTracker(`/api/trackers/${encodeURIComponent(id)}`, 'PATCH', { name }, 'Name gespeichert.', () => state.managerDrafts.delete(id));
  }
  function mergeTrackers() {
    if (!state.managerTarget || !state.managerSources.size) return;
    const ids = new Set(editableTrackers().map(tracker => tracker.id)); if (!ids.has(state.managerTarget) || [...state.managerSources].some(id => !ids.has(id))) return;
    const target = state.managerTarget;
    return changeTracker('/api/trackers/merge', 'POST', { target_id: target, source_ids: [...state.managerSources] }, 'Adressen zusammengefasst.', () => { state.managerSources.clear(); state.managerDrafts.delete(target); });
  }
  function splitTracker(id) {
    if (trackerManagedByQui(trackers().find(tracker => tracker.id === id))) return;
    return changeTracker(`/api/trackers/${encodeURIComponent(id)}/split`, 'POST', {}, 'Adressen wieder getrennt.', () => { state.managerSources.clear(); state.managerDrafts.delete(id); });
  }
  function addDetail(dl, title, text) { dl.append(el('dt', '', title), el('dd', '', text || 'Keine weiteren Angaben.')); }
  function renderMovieMedia(media) {
    const section = $('movie-details-media');
    section.replaceChildren();
    const fields = el('dl', 'movie-check-format');
    const channels = media.audioChannels;
    const channelLabel = /^\d+$/.test(channels) ? channels + (channels === '1' ? ' Kanal' : ' Kanäle') : channels;
    for (const [label, value] of [
      ['Qualität', media.quality], ['Auflösung', media.resolution],
      ['Video', [media.video, media.range].filter(Boolean).join(' · ')],
      ['Audio', [media.audioCodec, channelLabel].filter(Boolean).join(' · ')]
    ]) {
      if (!value) continue;
      const field = el('div');
      addDetail(field, label, value);
      fields.append(field);
    }
    if (!fields.childElementCount) return;
    section.append(fields);
    const origins = new Map();
    const names = { resolution: 'Auflösung', video: 'Videocodec', range: 'Dynamikumfang', audioCodec: 'Toncodec', audioChannels: 'Tonkanäle' };
    for (const [key, name] of Object.entries(names)) {
      if (!media[key]) continue;
      const source = media.sources[key];
      if (!origins.has(source)) origins.set(source, []);
      origins.get(source).push(name);
    }
    const sources = { radarr: 'Radarr-Metadaten', sonarr: 'Sonarr-Metadaten', quality: 'Radarr-Qualität', filename: 'Dateiname (ungeprüft)' };
    for (const [source, attributes] of origins) {
      const group = origins.size > 1 || source !== 'radarr' ? attributes.join(', ') : 'Quelle';
      section.append(el('p', 'movie-check-source', group + ' · ' + (sources[source] || 'Quelle unbekannt')));
    }
  }
  function updateMovieReview() {
    const note = $('movie-details-review');
    const review = pendingImportForMovie(Number(note.dataset.movieId));
    note.hidden = !review;
    note.textContent = review ? importReviewMessage(review) : '';
  }
  function movieNfoButton(movie, title) {
    const nfo = el('button', 'button secondary compact movie-nfo-button', 'NFO aus Torrent');
    nfo.type = 'button'; nfo.setAttribute('aria-haspopup', 'dialog'); nfo.setAttribute('aria-label', 'NFO aus Torrent · ' + title);
    nfo.addEventListener('click', () => openNfoRepair('radarr', movie));
    return nfo;
  }
  function openMovieDetails(trigger, { movie, title, meta, results, media }) {
    movieDetailsTrigger = trigger;
    $('movie-details-title').textContent = title;
    $('movie-details-meta').textContent = [...meta, ReleaseGroups.name(movie)].filter(Boolean).join(' · ');
    $('movie-details-review').dataset.movieId = String(movie.id);
    updateMovieReview();
    renderMovieTrackers($('movie-details-trackers'), results, true);
    renderMovieMedia(media);
    const file = $('movie-details-file');
    const path = String(movie.path || '');
    file.open = false;
    file.hidden = !path;
    file.querySelector('summary span').textContent = path.split(/[\\/]/).pop();
    file.querySelector('code').textContent = path;
    const actions = $('movie-details-actions');
    actions.replaceChildren();
    if (movie.scanned_at) actions.append(el('span', '', 'Letzter Einzelscan · ' + formatDate(movie.scanned_at)));
    if (movie.sha_scanned_at) actions.append(el('span', '', 'Letzter SHA-Scan · ' + formatDate(movie.sha_scanned_at)));
    if (state.view !== 'linked' && Number.isSafeInteger(movie.id) && movie.id > 0) actions.append(movieNfoButton(movie, title));
    const dialog = $('movie-details-dialog');
    dialog.showModal();
    dialog.scrollTop = 0;
  }
  function singleScanButton(library, id, title) {
    const button = el('button', 'button secondary compact single-scan-button', 'Jetzt scannen');
    button.type = 'button';
    button.dataset.library = library;
    button.dataset.scanId = String(id);
    const target = library === 'sonarr' ? title + ' · alle Staffeln' : title;
    button.title = 'Hardlinks prüfen · ' + target;
    button.setAttribute('aria-label', 'Jetzt scannen · ' + target);
    button.addEventListener('click', () => startScan(false, id, library));
    updateSingleScanButton(button);
    return button;
  }
  function updateSingleScanButton(button) {
    const { library, scanId } = button.dataset;
    const scan = state.pendingScan || state.data?.scan;
    const active = Boolean(scan?.running && scan.kind === 'scan' && scan.deep === false && scan.library === library
      && (library === 'sonarr' ? scan.series_scope?.series_id : scan.movie_id) === Number(scanId));
    button.disabled = trackerChangesBlocked() || !libraryReady(library);
    if (button.getAttribute('aria-busy') !== String(active)) {
      button.textContent = active ? 'Scan läuft …' : 'Jetzt scannen';
      button.setAttribute('aria-busy', String(active));
    }
  }
  function createMovieCard(movie, selected) {
    const article = el('article', 'movie-card');
    const title = String(movie.title || 'Unbenannter Film');
    const url = safeUrl(movie.radarr_url);
    const frame = el('div', 'poster-frame');
    const poster = el(url ? 'a' : 'div', 'poster-link');
    if (url) {
      poster.href = url; poster.target = '_blank'; poster.rel = 'noopener noreferrer';
      poster.setAttribute('aria-label', `${title}${movie.year ? ` (${movie.year})` : ''} in Radarr öffnen`);
    }
    const fallback = el('div', 'poster-placeholder');
    fallback.append(el('span', 'placeholder-symbol', '▧'), el('span', '', title));
    fallback.setAttribute('aria-hidden', 'true'); poster.append(fallback);
    const imageUrl = safeUrl(movie.poster_url, true);
    if (imageUrl) {
      const image = el('img', 'poster-image'); image.src = posterUrl(imageUrl); image.alt = `Filmcover: ${title}`; image.loading = 'lazy'; image.decoding = 'async';
      image.addEventListener('load', () => { fallback.hidden = true; });
      image.addEventListener('error', () => { image.hidden = true; fallback.hidden = false; });
      poster.append(image);
    }
    frame.append(poster);
    const results = movieTrackerResults(movie, selected);
    const media = appendCoverLabels(frame, poster, movie, results);
    const meta = [movie.year || 'Jahr unbekannt'];
    if (movie.size) meta.push(formatBytes(movie.size));
    article.append(frame, el('h3', 'movie-title', title), el('p', 'movie-meta', meta.join(' · ')));
    const linkedView = state.view === 'linked';
    if (Number.isSafeInteger(movie.id) && movie.id > 0) {
      article.append(singleScanButton('radarr', movie.id, title));
      if (linkedView) article.append(movieNfoButton(movie, title));
      if (movie.path && selected.length) {
        const replace = el('button', 'button secondary compact movie-release-button', 'Release ersetzen');
        replace.type = 'button';
        replace.setAttribute('aria-haspopup', 'dialog');
        replace.setAttribute('aria-label', 'Release ersetzen · ' + title);
        replace.addEventListener('click', () => releaseView.open('radarr', movie, replace));
        article.append(replace);
      }
    }
    if (!linkedView && Number.isInteger(movie.id) && movie.id > 0 && selected.some(tracker => statusFor(movie, tracker.id).status === 'candidate')) {
      const scanButton = el('button', 'button movie-sha-button', 'SHA-Scan starten');
      scanButton.type = 'button'; scanButton.dataset.movieId = String(movie.id);
      scanButton.title = 'SHA-Scan nur für diesen Film';
      scanButton.setAttribute('aria-label', `SHA-Scan für diesen Film starten: ${title}`);
      scanButton.addEventListener('click', () => startScan(true, movie.id));
      article.append(scanButton);
    }
    const repairTrackers = selected.filter(tracker => statusFor(movie, tracker.id).status === 'copy');
    if (!linkedView && Number.isInteger(movie.id) && movie.id > 0 && repairTrackers.length) {
      const repairButton = el('button', 'button movie-repair-button', 'Hardlink herstellen');
      repairButton.type = 'button'; repairButton.dataset.movieId = String(movie.id);
      repairButton.setAttribute('aria-haspopup', 'dialog');
      repairButton.setAttribute('aria-label', `Hardlink herstellen: ${title}`);
      repairButton.addEventListener('click', () => openRepair(movie, repairTrackers, repairButton));
      const hint = el('p', 'repair-disabled-hint', 'Hardlink-Reparatur deaktiviert');
      hint.id = `repair-disabled-${movie.id}`; repairButton.setAttribute('aria-describedby', hint.id);
      article.append(repairButton, hint);
    }
    if (!linkedView && Number.isInteger(movie.id) && movie.id > 0 && typeof movie.path === 'string' && movie.path.trim()) {
      const quiButton = el('button', 'button movie-qui-button', 'Cross-seed Prüfung');
      quiButton.type = 'button'; quiButton.dataset.movieId = String(movie.id); quiButton.setAttribute('aria-haspopup', 'dialog'); quiButton.setAttribute('aria-label', `Cross-seed Prüfung: ${title}`);
      quiButton.addEventListener('click', () => openQuiSearch(quiButton, movie.id));
      const quiHint = el('p', 'repair-disabled-hint'); quiHint.id = `qui-disabled-${movie.id}`; quiButton.setAttribute('aria-describedby', quiHint.id); article.append(quiButton, quiHint);
      const importButton = el('button', 'button movie-import-button', '.torrent importieren');
      importButton.type = 'button'; importButton.dataset.movieId = String(movie.id);
      importButton.setAttribute('aria-haspopup', 'dialog'); importButton.setAttribute('aria-label', `.torrent für ${title} importieren`);
      importButton.addEventListener('click', () => openTorrentImport(movie, importButton));
      const hint = el('p', 'repair-disabled-hint', 'Torrent-Import deaktiviert'); hint.id = `import-disabled-${movie.id}`;
      importButton.setAttribute('aria-describedby', hint.id); article.append(importButton, hint);
    }
    const details = el('button', 'movie-details', 'Prüfdetails');
    details.type = 'button';
    details.setAttribute('aria-haspopup', 'dialog');
    details.setAttribute('aria-label', 'Prüfdetails · ' + title);
    details.addEventListener('click', () => openMovieDetails(details, { movie, title, meta, results, media }));
    article.append(details);
    return article;
  }
  function empty(title, description) { $('empty-state').hidden = false; $('empty-title').textContent = title; $('empty-description').textContent = description; }
  function movieList(updateMenu = false) {
    const snapshot = state.data?.snapshot, movies = Array.isArray(snapshot?.movies) ? snapshot.movies : [], selected = selectedTrackers();
    const open = [], unknown = [], eligible = [];
    for (const movie of movies) {
      const result = classify(movie, selected);
      if (result === 'open') open.push(movie);
      if (result === 'unknown') unknown.push(movie);
      if (result === 'open' || result === 'unknown') eligible.push(movie);
    }
    const source = state.view === 'linked' ? movies.filter(movie => selected.some(t => linkedStates.has(statusFor(movie, t.id).status)))
      : state.view === 'all' ? eligible : eligible.filter(movie => selected.some(tracker => statusFor(movie, tracker.id).status === state.view));
    const query = state.query.trim().toLocaleLowerCase('de-DE');
    const matches = query ? source.filter(movie =>
      (String(movie.title || '') + ' ' + (movie.year || '')).toLocaleLowerCase('de-DE').includes(query)) : source;
    const menu = $('movie-release-group');
    const releaseGroup = updateMenu ? ReleaseGroups.populate(menu, matches) : menu.value;
    const filtered = matches.filter(movie => ReleaseGroups.matches(movie, releaseGroup));
    filtered.sort((a, b) => String(a.title || '').localeCompare(String(b.title || ''), 'de', { numeric: true }));
    return { snapshot, movies, selected, open, unknown, eligible, source, query, releaseGroup, filtered, searchable: state.view === 'linked' ? [] : filtered };
  }
  function renderMovies(force = false) {
    const { snapshot, movies, selected, open, unknown, eligible, source, query, releaseGroup, filtered } = movieList(true);
    const signature = JSON.stringify([snapshot, activeTrackers().map(t => [t.id, t.name]), selected.map(t => t.id), missingMode(), state.view, state.query, releaseGroup]);
    if (!force && signature === state.movieSignature) return;
    if ($('movie-details-dialog').open) $('movie-details-dialog').close();
    state.movieSignature = signature;
    $('stat-total').textContent = snapshot ? movies.length.toLocaleString('de-DE') : '—';
    $('stat-open').textContent = snapshot && selected.length ? open.length.toLocaleString('de-DE') : '—';
    $('stat-unknown').textContent = snapshot && selected.length ? unknown.length.toLocaleString('de-DE') : '—';
    $('nav-movie-count').textContent = snapshot && selected.length ? eligible.length.toLocaleString('de-DE') : '';
    $('movie-status').value = state.view;
    const descriptions = { linked: 'Filme mit einer Verbindung zu mindestens einem ausgewählten Tracker. „NFO aus Torrent“ prüft fehlende NFOs im Radarr-Ordner.', missing: 'Für mindestens einen ausgewählten Tracker wurde kein Hardlink gefunden.', candidate: 'Gleiche Dateigröße; ein SHA-Scan kann den Inhalt bestätigen.', copy: 'SHA-256 bestätigt identischen Inhalt in separaten Dateien.', unknown: 'Mindestens eine Zuordnung ist noch nicht sicher prüfbar.' };
    $('result-description').textContent = descriptions[state.view] || 'Fehlende Hardlinks und ungeklärte Zuordnungen.';
    $('result-count').textContent = snapshot && selected.length ? filtered.length + (filtered.length === 1 ? ' Film' : ' Filme') + (query || releaseGroup ? ' von ' + source.length : '') : '';
    if (coverObserver) coverObserver.disconnect();
    const grid = $('movie-grid'); grid.replaceChildren(); $('empty-state').hidden = true;
    if (!snapshot) empty('Bereit für den ersten Scan', 'Starte einen Scan, um deine Radarr-Filme mit qBittorrent abzugleichen.');
    else if (!movies.length && Number(snapshot.excluded_no_file) > 0) empty('Noch keine Filmdateien in Radarr', 'Radarr-Einträge ohne Filmdatei werden beim Abgleich ausgelassen.');
    else if (!selected.length) empty('Tracker auswählen', 'Wähle auf der Tracker-Seite mindestens einen Tracker für den Abgleich aus.');
    else if (!movies.length) empty('Keine Filme im Scan', 'Radarr hat keine Filme für die Auswertung geliefert. Prüfe Verbindung und Scan-Hinweise.');
    else if (!filtered.length && (query || releaseGroup || state.view !== 'all')) empty('Keine passenden Filme', 'Für diese Filter gibt es in deiner Tracker-Auswahl keine Treffer.');
    else if (!filtered.length) empty('Keine offenen Verbindungen', 'Wähle „Verknüpfte Filme“, um fehlende NFOs aus Torrents zu verlinken.');
    else {
      const fragment = document.createDocumentFragment(); filtered.forEach(movie => fragment.append(createMovieCard(movie, selected))); grid.append(fragment);
      if (!coverObserver) grid.querySelectorAll('.poster-frame').forEach(frame => updateCoverCapsules(frame, frame.getBoundingClientRect().width));
    }
    updateMovieScanActions(); renderQuiBatch(); renderQuiSearch();
    const warnings = Array.isArray(snapshot?.warnings) ? snapshot.warnings : [];
    $('warnings').hidden = !warnings.length; $('warnings-heading').textContent = warnings.length + (warnings.length === 1 ? ' Hinweis' : ' Hinweise') + ' zum Scan';
    $('warnings-list').replaceChildren(); warnings.forEach(warning => $('warnings-list').append(el('li', '', typeof warning === 'string' ? warning : warning.message || JSON.stringify(warning))));
  }
  function repairIsRunning() { return Boolean(state.data?.scan?.running && ['repair_plan', 'repair_apply'].includes(state.data.scan.kind)); }
  function repairIsBlocked() { return state.data?.repair?.blocked === true; }
  function repairPlanExpired(plan) {
    if (!plan?.expires_at) return false;
    const value = typeof plan.expires_at === 'number' && plan.expires_at < 1e12 ? plan.expires_at * 1000 : plan.expires_at;
    const time = new Date(value).getTime();
    return Number.isFinite(time) && time <= Date.now();
  }
  function nfoTask(scan) {
    if (nfoView.pending) return nfoView.pending;
    if (!scan.running) return null;
    if (['nfo_plan', 'nfo_apply'].includes(scan.kind)) return { ...state.data.nfo, kind: scan.kind, toLibrary: false };
    if (['nfo_repair_plan', 'nfo_repair_apply'].includes(scan.kind)) return { ...state.data.nfo_repair, kind: scan.kind, toLibrary: true };
    return null;
  }
  function nfoCheck() {
    const { library, toLibrary, series_id, movie_id } = nfoView.scope;
    const scan = state.data?.scan || {}, latest = (toLibrary ? state.data?.nfo_repair : state.data?.nfo) || {};
    const matches = data => !!data && (data.series_id ?? null) === series_id && (data.movie_id ?? null) === movie_id && (!toLibrary || data.library === library);
    const sameScope = matches(latest), task = nfoTask(scan);
    const nfo = sameScope && !task ? latest : {};
    const running = task?.toLibrary === toLibrary && matches(task) ? task.kind : '';
    const result = nfo.result;
    const plan = !result && matches(nfo.plan) ? nfo.plan : null;
    const files = Array.isArray(plan?.files) ? plan.files : [];
    const selection = selectedIds();
    let blocked = '', review = '';
    if (task && !running) {
      if (task.toLibrary) blocked = 'Der Vorgang „NFO aus Torrent“ für ' + (task.title || libraryName(task.library)) + ' läuft noch.';
      else blocked = task.series_id == null ? 'Die NFO-Prüfung für alle Serien läuft noch.' : 'Die NFO-Prüfung für „' + (task.series_title || 'Serie ' + task.series_id) + '“ läuft noch.';
    } else if (!libraryReady(library)) blocked = 'Richte zuerst ' + libraryName(library) + ' in Settings ein.';
    else if (!selection.length) blocked = 'Wähle unter „Tracker“ mindestens einen Tracker aus.';
    else if (trackerChangesBlocked() || quiBatchBusy() || quiJobActive(state.data?.qui?.job)) blocked = 'Warte, bis der laufende Vorgang beendet ist.';
    if (plan) {
      if (!Array.isArray(plan.tracker_ids) || plan.tracker_ids.length !== selection.length || !selection.every(id => plan.tracker_ids.includes(id))) review = 'Die Tracker-Auswahl hat sich geändert. Aktualisiere die Vorschau.';
      else if (repairPlanExpired(plan)) review = 'Die Vorschau ist abgelaufen. Aktualisiere sie vor dem Verlinken.';
      else if (files.length && state.data?.config?.repair_enabled !== true) review = 'Aktiviere zum Verlinken die Schreibfunktionen in Settings.';
      else if (files.length && torrentImportIsBlocked()) review = 'Schreibvorgänge sind gesperrt. Prüfe das Wiederherstellungsjournal.';
    }
    return { scan, sameScope, running, plan, result, files, selection, blocked, review, error: running ? '' : nfoView.error || nfo.error };
  }
  function renderNfo() {
    $('sonarr-nfo-open').hidden = state.page !== 'sonarr';
    if (!$('nfo-dialog').open) return;
    const { scan, sameScope, running, plan, result, files, selection, blocked, review, error } = nfoCheck();
    const { toLibrary, library } = nfoView.scope;
    const count = files.length.toLocaleString('de-DE') + (files.length === 1 ? ' NFO' : ' NFOs');
    const ids = Array.isArray(plan?.tracker_ids) ? plan.tracker_ids : selection;
    const names = ids.map(id => trackerName(trackers().find(t => t.id === id) || { id }));
    $('nfo-trackers').textContent = (plan ? 'Tracker der Vorschau' : 'Ausgewählte Tracker') + ' · ' + (names.join(', ') || 'Keine');
    let status = '', hint = blocked || review;
    if (running) {
      status = [phaseLabel(running), !nfoView.pending && scan.detail, !nfoView.pending && scan.total > 0 && scan.current + ' / ' + scan.total].filter(Boolean).join(' · ');
      hint = 'Du kannst dieses Fenster schließen. Der Vorgang läuft im Hintergrund weiter.';
    } else if (result) {
      status = result.linked + (result.linked === 1 ? ' NFO' : ' NFOs') + ' verlinkt';
      if (!toLibrary) status += ' · ' + result.rechecked + (result.rechecked === 1 ? ' Torrent' : ' Torrents') + ' zur Prüfung übergeben · ' + (result.resumed ?? 0) + ' wieder gestartet';
      status += ' · ' + result.skipped + ' übersprungen';
    } else if (plan) {
      status = files.length ? count + ' zum Verlinken' : 'Keine fehlenden NFOs zum Verlinken gefunden.';
      if (!hint && files.length && plan.expires_at) hint = 'Vorschau gültig bis ' + formatDate(plan.expires_at);
    } else if (sameScope && scan.kind === (toLibrary ? 'nfo_repair_plan' : 'nfo_plan') && scan.phase === 'cancelled') status = 'NFO-Prüfung abgebrochen.';
    else if (!error && !hint) hint = 'Keine gültige Vorschau vorhanden. Bitte erneut prüfen.';
    $('nfo-status').textContent = status; $('nfo-status').hidden = !status;
    const pause = $('nfo-pause');
    pause.hidden = toLibrary || !files.length;
    pause.className = plan?.active ? 'nfo-active' : 'small muted';
    pause.textContent = toLibrary ? '' : plan?.active
      ? 'Mit deiner Bestätigung hält der Checker ' + plan.active + (plan.active === 1 ? ' aktiven Torrent' : ' aktive Torrents') + ' an. Der Neustart erfolgt nur, wenn qBittorrent für den jeweiligen Torrent 100 % bestätigt. Zuvor gestoppte Torrents bleiben gestoppt.'
      : 'Gestoppte Torrents bleiben nach der Prüfung gestoppt.';
    $('nfo-hint').textContent = hint; $('nfo-hint').hidden = !hint;
    $('nfo-error').textContent = error || ''; $('nfo-error').hidden = !error;
    const warnings = result?.warnings || plan?.warnings || [];
    const signature = JSON.stringify([nfoView.scope, plan?.id, files.map(file => file.active), warnings]);
    if (signature !== nfoView.signature) {
      nfoView.signature = signature;
      const notes = $('nfo-warnings');
      notes.hidden = !warnings.length; notes.open = warnings.length === 1;
      notes.querySelector('summary').textContent = warnings.length + (warnings.length === 1 ? ' Hinweis' : ' Hinweise') + ' zur Prüfung';
      notes.querySelector('ul').replaceChildren(...warnings.map(message => el('li', '', message)));
      $('nfo-files').hidden = !files.length;
      $('nfo-files').replaceChildren(...files.map(file => {
        const row = el('li', 'repair-file'), paths = el('dl');
        const heading = el('div', 'repair-file-heading');
        heading.append(el('strong', '', file.title || 'NFO'));
        if (!toLibrary) heading.append(el('span', file.active ? 'nfo-active' : 'small muted', file.active ? 'Wird angehalten' : 'Bleibt gestoppt'));
        addDetail(paths, toLibrary ? 'Quelle · qBittorrent' : 'Quelle · Sonarr', file.source);
        addDetail(paths, toLibrary ? 'Ziel · ' + libraryName(library) : 'Ziel · qBittorrent', file.target);
        row.append(heading, paths);
        return row;
      }));
    }
    $('nfo-refresh').disabled = !!blocked;
    $('nfo-refresh').textContent = plan ? 'Vorschau aktualisieren' : 'NFOs erneut prüfen';
    const confirm = $('nfo-confirm');
    confirm.hidden = !files.length;
    confirm.disabled = !!(blocked || review || error) || !files.length || !plan?.id;
    confirm.textContent = count + (toLibrary ? ' in ' + libraryName(library) + ' verlinken' : ' verlinken & neu prüfen');
    confirm.dataset.planId = plan?.id || '';
  }
  async function requestNfo(apply) {
    const { plan, running, selection, blocked, review, error, files } = nfoCheck();
    if (blocked || running) return;
    if (apply && (review || error || !files.length || !plan?.id || plan.id !== $('nfo-confirm').dataset.planId)) { renderNfo(); return; }
    const scope = nfoView.scope, action = apply ? 'apply' : 'plan';
    const kind = (scope.toLibrary ? 'nfo_repair_' : 'nfo_') + action;
    const body = apply ? { plan_id: plan.id } : { tracker_ids: selection };
    if (!apply) {
      if (scope.toLibrary) body.library = scope.library;
      if (scope.series_id !== null) body.series_id = scope.series_id;
      if (scope.movie_id !== null) body.movie_id = scope.movie_id;
    }
    state.pending = true; nfoView.pending = { ...scope, kind }; nfoView.error = ''; render();
    try {
      await api((scope.toLibrary ? '/api/nfo/' : '/api/sonarr/nfo/') + action, 'POST', body);
      state.scanGeneration += 1;
      state.data.scan = { running: true, kind, library: scope.library, phase: kind, cancellable: false };
      state.data[scope.toLibrary ? 'nfo_repair' : 'nfo'] = scope;
      await refresh();
    } catch (error) { if (scope === nfoView.scope) nfoView.error = errorText(error); }
    finally { state.pending = false; nfoView.pending = null; render(); }
  }
  function openNfo(series = null) {
    if (series && (!Number.isSafeInteger(series.series_id) || series.series_id <= 0)) return;
    const title = series ? series.series_title || 'Serie ' + series.series_id : 'Alle Serien';
    $('nfo-title').textContent = 'NFOs prüfen · ' + title;
    $('nfo-intro').textContent = 'Der Checker vergleicht ' + (series ? 'alle Staffeln dieser Serie' : 'alle Serien in Sonarr') + ' mit vorhandenen Torrents der ausgewählten Tracker. Die Prüfung läuft ohne Statusfilter und ohne Suche auf den Trackern.';
    showNfoDialog({ toLibrary: false, library: 'sonarr', series_id: series?.series_id ?? null, movie_id: null, series_title: title });
  }
  function openNfoRepair(library, item) {
    const series = library === 'sonarr', id = series ? item.series_id : item.id;
    if (!Number.isSafeInteger(id) || id <= 0) return;
    const title = series ? item.series_title || 'Serie ' + id : item.title || 'Film ' + id;
    $('nfo-title').textContent = 'NFO aus Torrent · ' + title;
    $('nfo-intro').textContent = 'Der Checker sucht in den vorhandenen Torrents der ausgewählten Tracker nach fehlenden NFOs für ' + (series ? 'alle Staffeln dieser Serie.' : 'diesen Film.');
    showNfoDialog({ toLibrary: true, library, title, series_id: series ? id : null, movie_id: series ? null : id });
  }
  function showNfoDialog(scope) {
    nfoView.scope = scope;
    $('nfo-direction').textContent = scope.toLibrary ? 'qBittorrent → ' + libraryName(scope.library) : 'Sonarr → qBittorrent';
    $('nfo-to-client').hidden = scope.toLibrary;
    $('nfo-to-library').hidden = !scope.toLibrary;
    $('nfo-confirm').setAttribute('aria-describedby', scope.toLibrary ? 'nfo-to-library' : 'nfo-pause');
    nfoView.error = '';
    $('nfo-dialog').showModal(); renderNfo();
    const { plan, result, error, running } = nfoCheck();
    if (!plan && !result && !error && !running) requestNfo(false);
  }
  function openRepair(movie, repairTrackers, trigger, library = 'radarr') {
    if (trackerChangesBlocked() || repairIsBlocked() || state.data?.config?.repair_enabled !== true || !repairTrackers.length) return;
    repairView.context = { library, movie_id: movie.id, series_scope: movie.series_scope, title: String(movie.title || 'Film'), trackers: repairTrackers, tracker_id: repairTrackers[0].id };
    repairView.choosing = true; repairView.error = ''; repairView.trigger = trigger;
    const select = $('repair-tracker'); select.replaceChildren();
    repairTrackers.forEach(tracker => { const option = el('option', '', trackerName(tracker)); option.value = tracker.id; select.append(option); });
    const saved = state.data.repair?.plan;
    if (movie.series_scope && repairTrackers.length === 1 && saved?.id && !repairPlanExpired(saved) && !repairSelectionChanged(saved)) {
      repairView.choosing = false;
      renderRepair(); $('repair-dialog').showModal(); return;
    }
    renderRepair(); $('repair-dialog').showModal();
    if (repairTrackers.length === 1) startRepairPlan();
  }
  function reviewRepair() {
    repairView.context = null; repairView.choosing = false; repairView.error = ''; repairView.trigger = $('repair-review');
    renderRepair(); $('repair-dialog').showModal();
  }
  function repairSelectionChanged(plan) {
    const selected = repairView.context;
    return !!(selected && plan && (selected.series_scope || plan.series_scope) &&
      (plan.library !== 'sonarr' || selected.library !== 'sonarr' || selected.tracker_id !== plan.tracker_id ||
        !sameSeriesScope(plan.series_scope, selected.series_scope)));
  }
  function renderRepair() {
    const repair = state.data?.repair || {}, scan = state.data?.scan || {};
    const running = repairIsRunning(), repairBlocked = repairIsBlocked(), blocked = trackerChangesBlocked() || repairBlocked, enabled = state.data?.config?.repair_enabled === true;
    const hidePrevious = repairView.choosing || repairView.pending === 'repair_plan';
    const mismatch = !hidePrevious && repairSelectionChanged(repair.plan);
    const plan = hidePrevious || mismatch ? null : repair.plan;
    const result = hidePrevious || repairView.pending === 'repair_apply' ? null : repair.result;
    const recoveryWarnings = repairBlocked && Array.isArray(repair.recovery_warnings) ? repair.recovery_warnings.filter(message => typeof message === 'string' && message.trim()) : [];
    const backendError = mismatch ? 'Der Reparaturplan gehört zu einer anderen Auswahl. Bitte erneut prüfen.'
      : (!hidePrevious || repairBlocked) && typeof repair.error === 'string' ? repair.error : '';
    const error = [...new Set([repairView.error, backendError, ...recoveryWarnings].filter(Boolean))].join(' ');
    const awaitingConfirmation = repair.plan && !repair.result && !repair.error && !repairPlanExpired(repair.plan);
    $('repair-summary').hidden = !running && !repairBlocked && !awaitingConfirmation && !repairView.pending;
    $('repair-summary-text').textContent = repairBlocked ? 'Reparatur gesperrt: Sicherung prüfen.' : running || repairView.pending ? 'Hardlink-Vorgang läuft.' : repair.error ? 'Hardlink-Vorgang konnte nicht abgeschlossen werden.' : repair.result ? 'Ergebnis der Hardlink-Reparatur verfügbar.' : 'Hardlink-Plan bereit – Änderungen prüfen und bestätigen.';
    const targetApp = libraryName(plan?.library || result?.library || repairView.context?.library || scan.library);
    const scope = plan?.series_scope || result?.series_scope || repairView.context?.series_scope || (running && scan.series_scope);
    $('repair-intro').textContent = scope
      ? 'Der Checker prüft die SHA-Kopien für den gewählten Tracker erneut. Erst deine Bestätigung ersetzt die aufgeführten Episodendateien durch Hardlinks.'
      : 'Prüfe die Quelldateien aus qBittorrent, die genauen Ziele in ' + targetApp + ' und alle vorgesehenen Dateiaktionen. Erst deine Bestätigung führt den Plan aus.';
    $('repair-choose-note').textContent = targetApp === 'Sonarr'
      ? 'Wähle den Tracker, dessen Torrent-Dateien als Quelle dienen sollen.'
      : 'Der Plan prüft Filmdatei, Untertitel und NFO-Dateien vor der Änderung.';
    $('repair-plan-note').textContent = targetApp === 'Sonarr'
      ? 'Die Sonarr-Pfade und Dateinamen bleiben erhalten. NFOs und Untertitel bleiben unverändert.'
      : 'Der Pfad der Radarr-Filmdatei bleibt erhalten. NFO-Dateien behalten ihren ursprünglichen Torrent-Dateinamen. Begleitdateien werden gemäß den angezeigten Aktionen geändert.';
    $('repair-title').textContent = String(plan?.title || result?.title || repairView.context?.title || scan.movie_title || 'Hardlink herstellen');
    $('repair-error').hidden = !error; $('repair-error').textContent = error;
    const status = running ? scan.cancel_requested ? 'Vorgang wird abgebrochen …' : `${phaseLabel(scan.phase)}${scan.detail ? ` · ${scan.detail}` : ''}` : repairView.pending ? 'Anfrage wird gestartet …' : repairBlocked ? 'Reparatur gesperrt: Sicherung prüfen.' : !enabled ? 'Hardlink-Reparatur deaktiviert. Aktivierung und Schreibzugriff sind unter „Verbindungen & Pfade“ beschrieben.' : !plan && !result && ['cancelled', 'canceled'].includes(scan.phase) ? 'Vorgang abgebrochen.' : '';
    const count = running && scope && scan.total > 0 ? ' · ' + scan.current + ' / ' + scan.total + ' abgeschlossen' : '';
    $('repair-status').hidden = !status; $('repair-status').textContent = status + count;
    $('repair-choose').hidden = !repairView.context || !!plan || !!result || running || !!repairView.pending;
    $('repair-tracker').disabled = blocked || !enabled;
    $('repair-plan-start').disabled = blocked || !enabled;
    $('repair-plan').hidden = !plan;
    const signature = JSON.stringify([plan, result]);
    if (signature !== repairView.signature) {
      repairView.signature = signature;
      const files = $('repair-files'); files.replaceChildren();
      if (plan) {
        const tracker = trackers().find(item => item.id === plan.tracker_id);
        const total = plan.files?.length || 0;
        const source = scope ? total + (total === 1 ? ' Episodendatei' : ' Episodendateien') : plan.torrent_name;
        $('repair-source').textContent = [tracker ? trackerName(tracker) : plan.tracker_id, source].filter(Boolean).join(' · ');
        const kinds = { video: targetApp === 'Sonarr' ? 'Episodendatei' : 'Filmdatei', subtitle: 'Untertitel', nfo: 'NFO-Datei' };
        const actions = { link: 'Hardlink anlegen', replace: 'Datei durch Hardlink ersetzen', already_linked: 'Bereits verknüpft', remove: 'Alte NFO entfernen' };
        (Array.isArray(plan.files) ? plan.files : []).forEach(file => {
          const removing = file.action === 'remove';
          const item = el('li', removing ? 'repair-file repair-file-remove' : 'repair-file');
          const heading = el('div', 'repair-file-heading');
          heading.append(el('strong', '', kinds[file.kind] || 'Datei'), el('span', 'repair-file-action', actions[file.action] || 'Aktion prüfen'));
          const paths = el('dl');
          if (removing) {
            paths.append(el('dt', '', 'Entfernen · ' + targetApp), el('dd', '', file.target || '—'), el('dt', '', 'Ersatz · ' + targetApp), el('dd', '', file.replacement_target || '—'));
          } else {
            if (file.source) paths.append(el('dt', '', 'Quelle · qBittorrent'), el('dd', '', file.source));
            paths.append(el('dt', '', 'Ziel · ' + targetApp), el('dd', '', file.target || '—'));
          }
          if (scope) {
            const details = el('details', 'repair-episode');
            details.append(el('summary', '', file.target?.split(/[\\/]/).pop() || 'Episodendatei'), heading, paths);
            item.append(details);
          } else item.append(heading, paths);
          files.append(item);
        });
        const warnings = Array.isArray(plan.warnings) ? plan.warnings : [];
        const warningList = $('repair-warnings'); warningList.replaceChildren(); warningList.hidden = !warnings.length;
        warnings.forEach(warning => warningList.append(el('li', '', typeof warning === 'string' ? warning : warning?.message || 'Hinweis im Reparaturplan.')));
      }
      const resultNode = $('repair-result'); resultNode.replaceChildren();
      if (result) {
        const counts = [];
        if (Number.isInteger(result.linked_count)) counts.push(`${result.linked_count} ${result.linked_count === 1 ? 'Hardlink hergestellt' : 'Hardlinks hergestellt'}`);
        if (Number.isInteger(result.already_linked_count) && result.already_linked_count > 0) counts.push(`${result.already_linked_count} bereits verknüpft`);
        if (Number.isInteger(result.removed_count) && result.removed_count > 0) counts.push(`${result.removed_count} ${result.removed_count === 1 ? 'alte NFO-Datei entfernt' : 'alte NFO-Dateien entfernt'}`);
        const heading = result.verified === true ? 'Hardlinks verifiziert' : 'Reparaturergebnis';
        resultNode.append(el('strong', '', scope && counts.length ? counts.join(' · ') : heading));
        if (!scope && counts.length) resultNode.append(el('p', '', counts.join(' · ')));
        if (!scope && result.verified === true) resultNode.append(el('p', '', 'Die Verknüpfungen wurden nach der Änderung geprüft.'));
        if (typeof result.message === 'string' && result.message) resultNode.append(el('p', '', result.message));
      }
    }
    const expired = repairPlanExpired(plan);
    $('repair-expiry').textContent = expired ? 'Dieser Plan ist abgelaufen. Starte die Planung erneut.' : plan?.expires_at ? `Plan gültig bis ${formatDate(plan.expires_at)}.` : '';
    $('repair-result').hidden = !result;
    $('repair-confirm').hidden = !plan || !!result;
    $('repair-confirm').textContent = Array.isArray(plan?.files) && plan.files.some(file => file.action === 'remove') ? 'Hardlinks herstellen & alte NFO entfernen' : 'Hardlinks jetzt herstellen';
    $('repair-confirm').disabled = blocked || !enabled || expired || !plan?.id || !!scope && !plan?.files?.length;
    $('repair-confirm').dataset.planId = plan?.id || '';
    $('repair-cancel').hidden = !running;
    $('repair-cancel').disabled = state.pending || !!scan.cancel_requested || scan.cancellable === false;
    $('repair-cancel').textContent = scan.cancellable === false ? 'Wird abgeschlossen …' : scan.cancel_requested ? 'Wird beendet …' : 'Vorgang abbrechen';
  }
  async function requestRepair(kind, body) {
    if (trackerChangesBlocked() || repairIsBlocked() || state.data?.config?.repair_enabled !== true) return;
    const target = kind === 'repair_plan' ? body : state.data?.repair?.plan;
    state.pending = true; repairView.pending = kind; repairView.choosing = false; repairView.error = ''; render();
    try {
      await api(kind === 'repair_plan' ? '/api/repair/plan' : '/api/repair/apply', 'POST', body);
      state.scanGeneration += 1;
      state.data.scan = { running: true, kind, library: target.library, movie_id: target.movie_id ?? null, series_scope: target.series_scope, movie_title: target.title || repairView.context?.title, phase: kind, current: 0, total: 0, detail: 'Vorgang wird gestartet.', cancel_requested: false, cancellable: true };
      state.data.repair = { plan: null, result: null, error: null };
      await refresh();
    } catch (error) {
      repairView.error = `${kind === 'repair_plan' ? 'Hardlink-Plan konnte nicht erstellt werden' : 'Hardlinks konnten nicht hergestellt werden'}: ${errorText(error)}`;
      if (kind === 'repair_plan') repairView.choosing = true;
    } finally { state.pending = false; repairView.pending = ''; render(); }
  }
  function startRepairPlan() {
    const context = repairView.context;
    if (!context || !context.trackers.some(tracker => tracker.id === context.tracker_id)) return;
    const selection = context.series_scope ? { series_scope: context.series_scope } : { movie_id: context.movie_id };
    return requestRepair('repair_plan', scopedBody({ ...selection, tracker_id: context.tracker_id }, context.library));
  }
  function applyRepair() {
    const plan = state.data?.repair?.plan;
    if (!plan?.id || $('repair-confirm').dataset.planId !== plan.id || repairPlanExpired(plan) || repairSelectionChanged(plan)) {
      repairView.error = 'Der Plan ist nicht mehr gültig. Prüfe einen neuen Plan für die Auswahl.'; renderRepair(); return;
    }
    return requestRepair('repair_apply', { plan_id: plan.id });
  }
  function quiConfigured() { return state.data?.qui?.configured === true || state.data?.config?.qui_configured === true; }
  function quiJobActive(job) { return !!job && (typeof job.active === 'boolean' ? job.active : !['completed', 'failed', 'canceled', 'skipped', 'detached'].includes(job.status)); }
  function quiAvailable() { return !quiBatchBusy() && quiConfigured() && !trackerChangesBlocked() && state.data?.qui?.blocked !== true && state.data?.config?.configured !== false; }
  const quiStatuses = { submitting: 'Wird an Qui übergeben', accepted: 'Auftrag angenommen', queued: 'In Qui vorgemerkt', scanning: 'Dateien werden geprüft', searching: 'Qui sucht passende Torrents', injecting: 'Qui übernimmt Treffer', unreachable: 'Qui derzeit nicht erreichbar', unknown: 'Auftragsstatus unklar', completed: 'Abgeschlossen', failed: 'Fehlgeschlagen', canceled: 'In Qui abgebrochen', skipped: 'Übersprungen', detached: 'Überwachung beendet' };
  function openQui(movie, trigger) {
    const job = state.data?.qui?.job;
    if (job?.movie_id !== movie.id) return;
    quiView.context = { movie_id: movie.id, title: String(movie.title || 'Film') }; quiView.trigger = trigger; quiView.error = ''; quiView.preview = null; quiView.previousJobId = null; quiView.reviewing = job?.movie_id === movie.id;
    $('qui-dialog').showModal(); renderQui();
  }
  function reviewQui() {
    const job = state.data?.qui?.job; if (!job) return;
    openQui({ id: job.movie_id, title: job.title }, $('qui-review'));
  }
  async function loadQuiPreview() {
    if (!quiAvailable() || !quiView.context || quiView.loading) return;
    const requestId = ++quiView.requestId, movieId = quiView.context.movie_id;
    quiView.loading = true; quiView.reviewing = false; quiView.preview = null; quiView.previousJobId = null; quiView.error = ''; renderQui();
    try {
      const data = await api(`/api/qui/preview/${encodeURIComponent(movieId)}`);
      if (requestId !== quiView.requestId || !$('qui-dialog').open) return;
      if (data.movie_id !== movieId || typeof data.preview_id !== 'string' || !data.preview_id) throw new Error('Die Vorschau konnte diesem Film nicht zugeordnet werden. Lade sie erneut.');
      quiView.preview = data; quiView.context.title = String(data.title || quiView.context.title);
    } catch (error) { if (requestId === quiView.requestId) quiView.error = `Qui-Vorschau konnte nicht geladen werden: ${errorText(error)}`; }
    finally { if (requestId === quiView.requestId) { quiView.loading = false; renderQui(); } }
  }
  function appendQuiResults(container, rawResult, { legacy = false, pending = false } = {}) {
    const result = rawResult && typeof rawResult === 'object' && !Array.isArray(rawResult) ? rawResult : null;
    const text = value => typeof value === 'string' ? value.trim() : '';
    const injections = Array.isArray(result?.injections) ? result.injections.filter(item => item && typeof item === 'object' && !Array.isArray(item)) : [];
    if (legacy && !result) {
      container.append(el('p', 'qui-result-note', 'Für diesen älteren Auftrag sind keine Einzelergebnisse gespeichert.'));
      return;
    }
    const statuses = { added: 'Übernommen', failed: 'Fehlgeschlagen' };
    const modes = { hardlink: 'Hardlink', reflink: 'Reflink', regular: 'Direkte Nutzung vorhandener Dateien', unknown: 'Nicht gemeldet' };
    injections.forEach(item => {
      const status = text(item.status), row = el('article', 'qui-injection');
      const heading = el('div', 'qui-injection-heading'); heading.append(el('h3', '', text(item.torrent_name) || 'Torrent ohne übermittelten Namen'));
      const kind = ['added', 'failed'].includes(status) ? status : 'other';
      heading.append(el('span', `qui-takeover-status ${kind}`, statuses[kind] || 'Status nicht gemeldet'));
      const details = el('dl', 'qui-details');
      const tracker = text(item.tracker_display_name) || text(item.tracker_domain) || text(item.indexer_name) || 'Nicht übermittelt';
      addDetail(details, 'Tracker', tracker);
      if (text(item.tracker_domain) && item.tracker_domain !== tracker) addDetail(details, 'Tracker-Adresse', item.tracker_domain);
      addDetail(details, 'Ablagemodus laut Qui', Object.prototype.hasOwnProperty.call(modes, item.link_mode) ? modes[item.link_mode] : 'Nicht gemeldet');
      if (typeof item.category === 'string') addDetail(details, 'Kategorie', item.category || 'Keine');
      if (Array.isArray(item.tags)) addDetail(details, 'Tags', item.tags.filter(tag => typeof tag === 'string' && tag).join(', ') || 'Keine');
      row.append(heading, details);
      if (text(item.message)) row.append(el('p', 'qui-injection-message', item.message));
      container.append(row);
    });
    if (result?.details_available === false) container.append(el('p', 'qui-result-note', 'Die Einzelergebnisse konnten nicht abgerufen werden. Vorhandene Zähler sind kein vollständiger Ergebnisbericht; prüfe die Details in Qui.'));
    else if (!injections.length && result?.details_truncated !== true) container.append(el('p', 'qui-result-note', pending ? 'Einzelergebnisse liegen noch nicht vor. Qui meldet sie im weiteren Verlauf.' : 'Qui hat keine einzelnen Übernahmen oder Fehler für diesen Auftrag gemeldet. Das bedeutet nicht, dass keine Suchtreffer vorhanden waren.'));
    if (result?.details_truncated === true) container.append(el('p', 'qui-result-note', 'Ergebnisliste gekürzt; vollständige Details in Qui. Die Zähler beziehen sich auf den gesamten Auftrag.'));
    container.append(el('p', 'small muted qui-proof-note', 'Qui meldet hier Übernahmen und Fehler, keine vollständige Liste aller Suchkandidaten. Diese Angaben sind noch kein Hardlink- oder Inhaltsnachweis des Checkers. Ein normaler Scan aktualisiert den Hardlink-Abgleich.'));
  }
  function renderQui() {
    const currentJob = state.data?.qui?.job;
    const job = quiView.reviewing && currentJob?.movie_id === quiView.context?.movie_id && currentJob.id !== quiView.previousJobId ? currentJob : null;
    const preview = quiView.preview, active = quiJobActive(job);
    $('qui-summary').hidden = !currentJob || (!quiJobActive(currentJob) && state.data?.qui?.blocked !== true);
    $('qui-summary-text').textContent = currentJob ? `${currentJob.title || 'Film'} · Qui · ${quiStatuses[currentJob.status] || 'Status wird geprüft'}` : '';
    $('qui-title').textContent = String(job?.title || quiView.context?.title || 'Cross-seed Prüfung');
    const error = [quiView.error, job?.error].filter(value => typeof value === 'string' && value).join(' ');
    $('qui-error').textContent = error; $('qui-error').hidden = !error;
    $('qui-status').textContent = quiView.pending ? 'Anfrage an Qui wird übergeben …' : quiView.loading ? 'Filmordner und Qui-Verzeichnis werden geprüft …' : job ? [quiStatuses[job.status] || 'Status wird geprüft', typeof job.message === 'string' ? job.message : ''].filter(Boolean).join(' · ') : preview ? preview.ready === true ? 'Vorschau bereit. Der Start kann Torrents automatisch in qBittorrent hinzufügen.' : 'Die Vorschau ist noch nicht startbereit. Prüfe die Hinweise.' : quiView.reviewing && !quiView.error ? 'Qui-Vorgang wird geladen …' : '';
    $('qui-preview').hidden = !preview || !!job; $('qui-job').hidden = !job;
    const signature = JSON.stringify([preview, job]);
    if (signature !== quiView.signature) {
      quiView.signature = signature;
      const details = $('qui-preview-details'); details.replaceChildren();
      const warnings = $('qui-preview-warnings'); warnings.replaceChildren(); warnings.hidden = true;
      if (preview) {
        addDetail(details, 'Filmordner', preview.path); addDetail(details, 'Qui-Verzeichnis', preview.directory?.path);
        addDetail(details, 'qBittorrent-Instanz', preview.instance?.name || (preview.instance?.id ? `Instanz ${preview.instance.id}` : 'Nicht verfügbar'));
        addDetail(details, 'Zielablage', 'Nach Qui-Konfiguration');
        const settings = preview.settings || {};
        addDetail(details, 'Kategorie', typeof settings.category === 'string' && settings.category ? settings.category : 'Keine Kategorie');
        addDetail(details, 'Tags', Array.isArray(settings.tags) && settings.tags.length ? settings.tags.join(', ') : typeof settings.tags === 'string' && settings.tags ? settings.tags : 'Keine Tags');
        addDetail(details, 'Nach dem Hinzufügen', settings.start_paused === true ? 'Gestoppt / pausiert' : settings.start_paused === false ? 'Qui darf den Torrent starten' : 'Durch Qui bestimmt');
        if (typeof settings.match_mode === 'string') addDetail(details, 'Abgleich in Qui', { strict: 'Strikt', flexible: 'Flexibel' }[settings.match_mode] || settings.match_mode);
        if (typeof settings.allow_partial === 'boolean') addDetail(details, 'Teiltreffer zulassen', settings.allow_partial ? 'Ja' : 'Nein');
        const messages = Array.isArray(preview.warnings) ? preview.warnings.filter(value => typeof value === 'string' && value) : [];
        warnings.hidden = !messages.length; messages.forEach(message => warnings.append(el('li', '', message)));
      }
      const result = $('qui-result'); result.replaceChildren();
      if (job) {
        const counts = el('dl', 'qui-details');
        const progress = job.progress || {};
        for (const [key, title] of [['files_found', 'Dateien gefunden'], ['files_skipped', 'Dateien übersprungen'], ['matches_found', 'Treffer gefunden'], ['torrents_added', 'Torrents hinzugefügt']]) if (typeof progress[key] === 'number' && Number.isFinite(progress[key])) addDetail(counts, title, String(progress[key]));
        if (job.started_at) addDetail(counts, 'Gestartet', formatDate(job.started_at));
        if (job.updated_at) addDetail(counts, 'Letzte Rückmeldung', formatDate(job.updated_at));
        if (job.finished_at) addDetail(counts, 'Beendet', formatDate(job.finished_at));
        if (job.run_id !== undefined && job.run_id !== null) addDetail(counts, 'Qui-Auftrag', String(job.run_id));
        result.append(counts);
        appendQuiResults(result, job.result, { pending: active });
      }
    }
    $('qui-progress').hidden = !active; $('qui-progress').removeAttribute('value');
    $('qui-progress-detail').textContent = active ? 'Qui meldet Arbeitsschritte und Zähler; ein Gesamtprozentsatz ist nicht verfügbar.' : job?.status === 'detached' ? 'Die Überwachung im Checker wurde beendet. Der Auftrag wurde in Qui nicht gestoppt.' : '';
    $('qui-preview-retry').hidden = true;
    $('qui-preview-retry').textContent = job ? 'Erneut prüfen' : quiView.loading ? 'Wird geprüft …' : preview ? 'Vorschau aktualisieren' : 'Vorschau laden';
    $('qui-preview-retry').disabled = !quiAvailable() || quiView.loading;
    $('qui-start').hidden = true;
    $('qui-start').disabled = !quiAvailable() || quiView.loading || quiView.pending || preview?.ready !== true || !preview?.preview_id || repairPlanExpired(preview);
    $('qui-dismiss').hidden = !job || !active || !['unknown', 'unreachable'].includes(job.status);
    $('qui-dismiss').disabled = state.pending || quiView.pending;
    $('qui-dismiss-confirm').disabled = quiView.pending || !quiJobActive(currentJob) || currentJob?.id !== quiView.dismissId;
    $('qui-dismiss-cancel').disabled = quiView.pending;
  }
  async function startQui() {
    const preview = quiView.preview;
    if (!quiAvailable() || quiView.loading || quiView.pending || !preview?.preview_id || preview.ready !== true || repairPlanExpired(preview)) return;
    state.pending = true; quiView.pending = true; quiView.error = ''; quiView.previousJobId = state.data?.qui?.job?.id || null; quiView.reviewing = true; render();
    try {
      const data = await api('/api/qui/scan', 'POST', { movie_id: preview.movie_id, preview_id: preview.preview_id });
      state.scanGeneration += 1;
      state.data.scan = { running: true, kind: 'qui_scan', phase: 'qui_scan', movie_id: preview.movie_id, detail: 'Qui-Vorgang wird geladen.', cancellable: false, cancel_requested: false };
      state.data.qui = { ...(state.data.qui || {}), job: data.job || null };
      quiView.reviewing = true; quiView.preview = null; await refresh();
    } catch (error) { quiView.error = `Qui-Vorgang konnte nicht gestartet werden: ${errorText(error)} Lade die Vorschau erneut, bevor du den Start wiederholst.`; quiView.preview = null; }
    finally { state.pending = false; quiView.pending = false; render(); }
  }
  function confirmDismissQui() {
    const job = state.data?.qui?.job;
    if (!job?.id || !quiJobActive(job) || !['unknown', 'unreachable'].includes(job.status) || state.pending) return;
    quiView.dismissId = job.id; $('qui-dismiss-error').hidden = true; $('qui-dismiss-dialog').showModal();
    renderQui();
  }
  async function dismissQui() {
    if (!quiView.dismissId || quiView.pending || state.pending) return;
    state.pending = true; quiView.pending = true; render();
    try { await api('/api/qui/dismiss', 'POST', { job_id: quiView.dismissId }); state.scanGeneration += 1; await refresh(); $('qui-dismiss-dialog').close(); }
    catch (error) { $('qui-dismiss-error').textContent = errorText(error); $('qui-dismiss-error').hidden = false; }
    finally { state.pending = false; quiView.pending = false; render(); }
  }
  const quiBatchStatuses = { running: 'Warteschlange läuft', stopping: 'Stoppt nach dem aktuellen Film', paused: 'Warteschlange pausiert', blocked: 'Qui-Auftrag zuerst klären', completed: 'Warteschlange abgeschlossen' };
  function quiBatch() { return state.data?.qui?.batch || null; }
  function quiBatchBusy() { return ['running', 'stopping', 'blocked'].includes(quiBatch()?.status); }
  function quiBatchCanPrepare() { return quiConfigured() && !state.pending && !state.data?.scan?.running && !quiJobActive(state.data?.qui?.job) && !quiBatchBusy() && state.data?.qui?.blocked !== true && state.data?.config?.configured !== false; }
  function quiBatchCanResume(batch = quiBatch()) { return batch?.status === 'paused' && (Number(batch.pending) > 0 || batch.history_pending === true) && quiBatchCanPrepare(); }
  function quiBatchPreviewReady(preview) { return !!preview?.preview_id && preview.ready !== false && (batchNumber(preview.eligible) > 0 || (!!preview.batch_id && preview.ready === true)); }
  function batchNumber(value) { return Number.isFinite(value) && value >= 0 ? value : 0; }
  function openQuiBatch(trigger, review = false) {
    const batch = quiBatch();
    const reviewing = !!batch && (review || batch.status !== 'completed');
    if (!reviewing && (!quiBatchCanPrepare() || !movieList().searchable.length)) return;
    quiBatchView.trigger = trigger; quiBatchView.preview = null; quiBatchView.reviewing = reviewing; quiBatchView.error = ''; quiBatchView.resumeId = null;
    $('qui-batch-dialog').showModal(); renderQuiBatch();
    if (!reviewing) loadQuiBatchPreview();
  }
  async function loadQuiBatchPreview(batchId = null) {
    if (!batchId) return; // Only an existing legacy queue can be resumed here.
    if (!quiBatchCanPrepare() || quiBatchView.loading || quiBatchView.pending || (batchId && (!quiBatchCanResume() || quiBatch()?.id !== batchId))) return;
    const movieIds = batchId ? null : movieList().searchable.map(movie => movie.id);
    if (movieIds && !movieIds.length) { quiBatchView.error = 'Die aktuelle Filterauswahl enthält keine Treffer. Passe Suche, Status oder Tracker an.'; renderQuiBatch(); return; }
    const requestId = ++quiBatchView.requestId;
    quiBatchView.loading = true; quiBatchView.preview = null; quiBatchView.reviewing = false; quiBatchView.resumeId = batchId; quiBatchView.error = ''; state.pending = true; render();
    try {
      const preview = await api('/api/qui/batch/preview', 'POST', batchId ? { batch_id: batchId } : { movie_ids: movieIds });
      if (requestId !== quiBatchView.requestId || !$('qui-batch-dialog').open) return;
      if (!preview?.preview_id || (preview.batch_id || null) !== batchId) throw new Error('Die Vorschau passt nicht zur angeforderten Warteschlange.');
      if (!batchId) {
        const returnedIds = new Set(Array.isArray(preview.entries) ? preview.entries.map(entry => entry?.movie_id) : []);
        if (preview.scope !== 'selection' || preview.total !== movieIds.length || preview.entries?.length !== movieIds.length || returnedIds.size !== movieIds.length || movieIds.some(id => !returnedIds.has(id))) throw new Error('Die Vorschau stimmt nicht mit den ausgewählten Filmen überein. Lade die aktuelle Auswahl erneut.');
      }
      if (!preview.expires_at && Number.isFinite(preview.expires_in) && preview.expires_in > 0) preview.expires_at = new Date(Date.now() + preview.expires_in * 1000).toISOString();
      quiBatchView.preview = preview;
    } catch (error) { if (requestId === quiBatchView.requestId) quiBatchView.error = `Vorschau konnte nicht geladen werden: ${errorText(error)}`; }
    finally { state.pending = false; if (requestId === quiBatchView.requestId) quiBatchView.loading = false; render(); }
  }
  function renderQuiBatch() {
    const batch = quiBatch(), view = quiBatchView, preview = view.preview, showingBatch = view.reviewing ? batch : null;
    const pending = state.pending || view.pending || view.loading;
    const completed = batchNumber(batch?.processed), eligible = batchNumber(batch?.eligible);
    const currentTitle = typeof batch?.current?.title === 'string' ? batch.current.title : '';
    const filteredCount = movieList().searchable.length;
    const shownScope = showingBatch || preview;
    const legacy = !!shownScope && shownScope.scope !== 'selection';
    $('qui-batch-eyebrow').textContent = legacy ? 'ALTER DIRECTORY-SCAN · BIBLIOTHEK' : 'ALTER DIRECTORY-SCAN · FILMAUSWAHL';
    $('qui-batch-intro').textContent = legacy ? 'Diese bestehende Warteschlange wurde für die gesamte damalige Bibliothek angelegt. Ihre ursprüngliche Filmliste bleibt beim Fortsetzen erhalten; aktuelle Filter ändern sie nicht.' : showingBatch || preview?.batch_id ? 'Diese Warteschlange enthält die ursprünglich ausgewählten Radarr-Treffer. Fortsetzen prüft nur die verbleibenden Filme dieser festen Auswahl. Spätere Änderungen an Suche, Status oder Trackern ändern sie nicht.' : 'Diese Vorschau umfasst die zum Zeitpunkt ihrer Erstellung gefilterten Treffer aus Radarr. Tracker-Auswahl, Verknüpfungsregel, Status und Suche bestimmen die Filmliste. Die Bestätigung behält diese Auswahl bei.';
    $('qui-batch-summary').hidden = !batch || batch.status === 'completed';
    $('qui-batch-summary-text').textContent = batch ? `${quiBatchStatuses[batch.status] || 'Status wird geprüft'} · ${completed.toLocaleString('de-DE')} / ${eligible.toLocaleString('de-DE')} abgeschlossen${currentTitle ? ` · ${currentTitle}` : ''}` : '';
    $('qui-batch-intro').textContent += ' Dieser ältere Directory-Scan sucht weiterhin nach den globalen Qui-Einstellungen; die Tracker-Auswahl begrenzt hier nur die Filmliste.';
    $('qui-batch-status').textContent = view.pending ? 'Anfrage wird verarbeitet …' : view.loading ? 'Die ausgewählten Filmdateien werden mit Radarr und Qui abgeglichen …' : showingBatch ? [quiBatchStatuses[batch.status] || 'Status wird geprüft', typeof batch.message === 'string' ? batch.message : ''].filter(Boolean).join(' · ') : preview ? repairPlanExpired(preview) ? 'Die Vorschau ist abgelaufen. Lade sie erneut.' : batchNumber(preview.eligible) ? `${batchNumber(preview.eligible).toLocaleString('de-DE')} Filme sind für die Prüfung vorbereitet. Der Start übernimmt Treffer automatisch nach den Qui-Einstellungen.` : preview.batch_id && preview.ready === true ? batch?.history_pending === true && !batchNumber(preview.total) ? 'Die Filmprüfung ist beendet. Die Bestätigung versucht das Ergebnis erneut in History zu speichern und die Warteschlange abzuschließen, ohne weitere Qui-Aufträge.' : 'Alle verbleibenden Filme werden ausgelassen. Du kannst die Warteschlange ohne weitere Qui-Aufträge abschließen.' : 'Keine Filme sind für diese Prüfung verfügbar.' : '';
    $('qui-batch-error').textContent = view.error; $('qui-batch-error').hidden = !view.error;
    $('qui-batch-preview').hidden = !preview || !!showingBatch; $('qui-batch-job').hidden = !showingBatch;
    const signature = JSON.stringify([preview, showingBatch]);
    if (signature !== view.signature) {
      view.signature = signature;
      const details = $('qui-batch-preview-details'); details.replaceChildren();
      const exclusions = $('qui-batch-exclusions-list'); exclusions.replaceChildren();
      const warnings = $('qui-batch-warnings'); warnings.replaceChildren(); warnings.hidden = true;
      if (preview) {
        addDetail(details, 'Umfang', preview.scope === 'selection' ? 'Gefilterte Treffer zum Vorschauzeitpunkt' : 'Bisherige Bibliotheks-Warteschlange');
        addDetail(details, 'Such-Tracker', 'Nach Qui-Konfiguration');
        addDetail(details, preview.batch_id ? 'Verbleibende Filme der Auswahl' : 'Ausgewählte Treffer', batchNumber(preview.total).toLocaleString('de-DE'));
        addDetail(details, 'Für Qui vorbereitet', batchNumber(preview.eligible).toLocaleString('de-DE'));
        addDetail(details, 'Ausgelassen', batchNumber(preview.excluded).toLocaleString('de-DE'));
        if (preview.expires_at) addDetail(details, 'Vorschau gültig bis', formatDate(preview.expires_at));
        const groups = Array.isArray(preview.settings_groups) ? preview.settings_groups : [];
        groups.forEach((group, index) => {
          if (!group || typeof group !== 'object') return;
          addDetail(details, groups.length > 1 ? `Qui-Verzeichnis ${index + 1}` : 'Qui-Verzeichnis', group.directory?.path || 'Nicht gemeldet');
          addDetail(details, 'qBittorrent-Instanz', group.instance?.name || (group.instance?.id ? `Instanz ${group.instance.id}` : 'Nicht gemeldet'));
          const settings = group.settings || {};
          addDetail(details, 'Zielablage', 'Nach Qui-Konfiguration');
          addDetail(details, 'Kategorie', typeof settings.category === 'string' && settings.category ? settings.category : 'Keine Kategorie');
          addDetail(details, 'Tags', Array.isArray(settings.tags) ? settings.tags.filter(tag => typeof tag === 'string').join(', ') || 'Keine Tags' : 'Nicht gemeldet');
          addDetail(details, 'Nach dem Hinzufügen', settings.start_paused === true ? 'Gestoppt / pausiert' : settings.start_paused === false ? 'Qui darf den Torrent starten' : 'Durch Qui bestimmt');
          if (typeof settings.match_mode === 'string') addDetail(details, 'Abgleich in Qui', { strict: 'Strikt', flexible: 'Flexibel' }[settings.match_mode] || settings.match_mode);
          if (typeof settings.allow_partial === 'boolean') addDetail(details, 'Teiltreffer zulassen', settings.allow_partial ? 'Ja' : 'Nein');
        });
        const excluded = Array.isArray(preview.entries) ? preview.entries.filter(entry => entry?.status === 'excluded') : [];
        excluded.forEach(entry => { const item = el('li'); item.append(el('strong', '', typeof entry.title === 'string' ? entry.title : 'Film'), el('span', '', ` · ${typeof entry.reason === 'string' && entry.reason ? entry.reason : 'Nicht für diese Prüfung verfügbar.'}`)); exclusions.append(item); });
        $('qui-batch-exclusions').hidden = !excluded.length;
        $('qui-batch-exclusions-heading').textContent = `Ausgelassene Filme (${batchNumber(preview.excluded).toLocaleString('de-DE')})`;
        const messages = Array.isArray(preview.warnings) ? preview.warnings.filter(value => typeof value === 'string' && value) : [];
        warnings.hidden = !messages.length; messages.forEach(message => warnings.append(el('li', '', message)));
      }
      const batchDetails = $('qui-batch-details'); batchDetails.replaceChildren();
      if (showingBatch) {
        addDetail(batchDetails, 'Umfang', showingBatch.scope === 'selection' ? 'Feste Auswahl aus Radarr' : 'Bisherige Bibliotheks-Warteschlange');
        addDetail(batchDetails, 'Aktueller Film', currentTitle || 'Kein Film wird gerade verarbeitet');
        addDetail(batchDetails, 'Noch vorgemerkt', batchNumber(batch.pending).toLocaleString('de-DE'));
        addDetail(batchDetails, 'Ausgelassen', batchNumber(batch.excluded).toLocaleString('de-DE'));
        if (batch.started_at) addDetail(batchDetails, 'Gestartet', formatDate(batch.started_at));
        if (batch.finished_at) addDetail(batchDetails, 'Beendet', formatDate(batch.finished_at));
      }
    }
    $('qui-batch-progress').max = eligible || 1; $('qui-batch-progress').value = Math.min(completed, eligible);
    $('qui-batch-progress-detail').textContent = `${completed.toLocaleString('de-DE')} / ${eligible.toLocaleString('de-DE')} Filme abgeschlossen`;
    const uncertain = ['unknown', 'unreachable'].includes(state.data?.qui?.job?.status);
    $('qui-batch-running-note').textContent = uncertain || showingBatch?.status === 'blocked' ? 'Der aktuelle Qui-Status ist unklar. Prüfe zuerst den Auftrag in Qui. Weitere Filme werden nicht gestartet und die Warteschlange kann noch nicht fortgesetzt werden.' : showingBatch?.status === 'paused' ? `${quiJobActive(state.data?.qui?.job) ? 'Der aktuelle Qui-Auftrag wird weiter beobachtet. ' : ''}Die weiteren Filme sind pausiert. Fortsetzen lädt eine neue Vorschau für die verbleibenden Filme und benötigt deine Bestätigung.` : showingBatch?.status === 'stopping' ? 'Es werden keine weiteren Filme gestartet. Der aktuelle Auftrag läuft in Qui weiter und wird hier bis zum Abschluss beobachtet.' : showingBatch?.status === 'completed' ? 'Die Warteschlange ist abgeschlossen. Die einzelnen Qui-Ergebnisse stehen in History.' : 'Qui bearbeitet immer nur einen Film. „Warteschlange stoppen“ verhindert weitere Starts; der aktuelle Auftrag läuft in Qui weiter. Schließen dieses Dialogs stoppt die Warteschlange nicht.';
    $('qui-batch-current').hidden = !showingBatch || !state.data?.qui?.job || !showingBatch.current;
    $('qui-batch-stop').hidden = !showingBatch || !['running', 'stopping'].includes(showingBatch.status);
    $('qui-batch-stop').disabled = pending || showingBatch?.stop_requested === true || showingBatch?.status === 'stopping';
    $('qui-batch-stop').textContent = showingBatch?.stop_requested || showingBatch?.status === 'stopping' ? 'Stopp ist vorgemerkt' : 'Warteschlange stoppen';
    $('qui-batch-resume').hidden = !showingBatch || !['paused', 'blocked'].includes(showingBatch.status) || (!batchNumber(showingBatch.pending) && showingBatch.history_pending !== true);
    $('qui-batch-resume').disabled = pending || uncertain || !quiBatchCanResume(showingBatch);
    $('qui-batch-preview-retry').hidden = !view.resumeId;
    $('qui-batch-preview-retry').disabled = pending || !quiBatchCanPrepare() || (!view.resumeId && !filteredCount);
    $('qui-batch-preview-retry').textContent = view.resumeId ? 'Rest-Vorschau aktualisieren' : preview || showingBatch?.status === 'completed' ? 'Aktuelle Treffer neu vorbereiten' : 'Vorschau laden';
    $('qui-batch-start').hidden = !preview || !!showingBatch;
    $('qui-batch-start').disabled = pending || !quiBatchCanPrepare() || !quiBatchPreviewReady(preview) || repairPlanExpired(preview) || (!!preview?.batch_id && !quiBatchCanResume());
    const number = batchNumber(preview?.eligible).toLocaleString('de-DE');
    $('qui-batch-start').textContent = preview?.batch_id ? batchNumber(preview.eligible) ? `${number} ${batchNumber(preview.eligible) === 1 ? 'verbleibenden Film' : 'verbleibende Filme'} mit Qui prüfen` : 'Warteschlange abschließen' : `${number} ${batchNumber(preview?.eligible) === 1 ? 'Film' : 'Filme'} mit Qui prüfen`;
  }
  async function startQuiBatch() {
    const preview = quiBatchView.preview;
    if (!preview?.batch_id || !quiBatchCanPrepare() || quiBatchView.loading || quiBatchView.pending || !quiBatchPreviewReady(preview) || repairPlanExpired(preview)) return;
    if (preview.batch_id && (!quiBatchCanResume() || quiBatch()?.id !== preview.batch_id)) return;
    state.pending = true; quiBatchView.pending = true; quiBatchView.error = ''; render();
    try {
      const data = await api(`/api/qui/batch/${preview.batch_id ? 'resume' : 'start'}`, 'POST', preview.batch_id ? { batch_id: preview.batch_id, preview_id: preview.preview_id } : { preview_id: preview.preview_id });
      state.scanGeneration += 1; state.data.qui = { ...(state.data.qui || {}), ...data };
      state.data.scan = { running: true, kind: 'qui_batch', phase: 'qui_batch', detail: 'Qui-Warteschlange wird gestartet.', cancellable: false };
      quiBatchView.preview = null; quiBatchView.reviewing = true; quiBatchView.resumeId = null; await refresh();
    } catch (error) { quiBatchView.error = `Warteschlange konnte nicht gestartet werden: ${errorText(error)} Lade die Vorschau erneut, bevor du den Start wiederholst.`; quiBatchView.preview = null; await refresh(); }
    finally { state.pending = false; quiBatchView.pending = false; render(); }
  }
  async function stopQuiBatch() {
    const batch = quiBatch();
    if (!batch?.id || batch.status !== 'running' || batch.stop_requested || state.pending || quiBatchView.pending) return;
    state.pending = true; quiBatchView.pending = true; quiBatchView.error = ''; render();
    try { const data = await api('/api/qui/batch/stop', 'POST', { batch_id: batch.id }); state.scanGeneration += 1; state.data.qui = { ...(state.data.qui || {}), ...data }; await refresh(); }
    catch (error) { quiBatchView.error = `Warteschlange konnte nicht gestoppt werden: ${errorText(error)}`; }
    finally { state.pending = false; quiBatchView.pending = false; render(); }
  }
  function quiSearchAvailable(library = 'radarr') { return quiConfigured() && !trackerChangesBlocked() && !quiBatchBusy() && !quiJobActive(state.data?.qui?.job) && libraryReady(library); }
  function sameIds(actual, expected) {
    if (!Array.isArray(actual) || actual.length !== expected.length) return false;
    const ids = new Set(actual);
    return ids.size === expected.length && expected.every(id => ids.delete(id));
  }
  function searchNames(items) { return (Array.isArray(items) ? items : []).map(item => typeof item?.name === 'string' ? item.name : String(item?.id || '')).filter(Boolean).join(', ') || 'Nicht gemeldet'; }
  const quiSearchStatuses = { idle: 'Noch keine Suche', interrupted: 'Suche durch Neustart unterbrochen', preparing: 'Suchumfang wird vorbereitet', pending: 'Suche wird vorbereitet', running: 'Suche läuft', searching: 'Suche läuft', checking: 'Inhalte werden geprüft', stopping: 'Suche wird gestoppt', completed: 'Suche abgeschlossen', complete: 'Suche abgeschlossen', partial: 'Suche teilweise abgeschlossen', failed: 'Suche fehlgeschlagen', error: 'Suche fehlgeschlagen', cancelled: 'Suche gestoppt', canceled: 'Suche gestoppt', stopped: 'Suche gestoppt' };
  async function loadQuiSearchState(force = false) {
    const view = quiSearchView;
    if (view.polling && !force) return;
    const requestId = ++view.pollId, generation = view.generation; view.polling = true;
    try {
      const data = await api('/api/qui/search');
      if (requestId !== view.pollId || generation !== view.generation) return;
      view.data = data && typeof data === 'object' ? data : null; view.loaded = true; view.pollError = ''; renderQuiSearch(); updateMovieScanActions(); refreshOpenSearchHistory();
    } catch (error) { if (requestId === view.pollId) { view.loaded = true; view.pollError = `Suchstatus konnte nicht geladen werden: ${errorText(error)}`; renderQuiSearch(); } }
    finally { if (requestId === view.pollId) { view.polling = false; renderQuiSearch(); renderScan(); } }
  }
  function seriesScopeTitle(scope) {
    if (!scope) return '';
    const show = state.data?.sonarr_snapshot?.movies?.find(file => file.series_id === scope.series_id);
    const level = scope.season === undefined ? 'Ganze Serie' : scope.season === 0 ? 'Specials' : 'Staffel ' + scope.season;
    return (show?.series_title || 'Serie ' + scope.series_id) + ' · ' + level;
  }
  function sameSeriesScope(actual, expected) {
    return actual?.series_id === expected?.series_id && actual?.season === expected?.season;
  }
  function openQuiSearch(trigger, movieId = null, review = false, seriesSelection = null) {
    const view = quiSearchView;
    const library = review ? view.data?.library || 'radarr' : seriesSelection ? 'sonarr' : 'radarr';
    const ids = review ? (view.data?.movies || []).map(movie => movie.movie_id) : seriesSelection?.ids || (movieId ? [movieId] : movieList().searchable.map(movie => movie.id));
    const scope = review ? view.data?.series_scope : seriesSelection?.scope;
    const episodeOnly = review ? view.data?.episode_only === true : seriesSelection?.episodeOnly === true;
    const packsOnly = library === 'sonarr' && !episodeOnly && (review ? view.data?.packs_only === true : $('qui-packs-only').checked);
    if (!review && (!quiSearchAvailable(library) || !selectedIds().length || !ids.length)) return;
    if (view.library !== library) view.filmsOpen.clear();
    view.library = library;
    view.trigger = trigger; view.movieId = movieId; view.reviewing = review; view.preview = null;
    view.selection = { movieIds: ids.slice(), trackerIds: selectedIds().slice(), scope, episodeOnly, packsOnly };
    view.selectionLocked = false; view.setupNeeded = false; view.uncertainStart = false; view.error = ''; view.pollError = '';
    searchAutoView.requestId += 1; searchAutoView.loading = false;
    $('qui-search-dialog').showModal(); renderQuiSearch();
    if (review) loadQuiSearchState(true); else loadQuiSearchPreview();
  }
  function incompleteSearchSelection(job) {
    if (!job?.job_id || job.running !== false || !Array.isArray(job.movies) || !Array.isArray(job.trackers)) return null;
    const movieIds = job.movies.filter(movie => movie?.complete === false).map(movie => movie.movie_id);
    if (!movieIds.length || !job.trackers.length) return null;
    return { movieIds, trackerIds: job.trackers.map(row => row.id), scope: job.series_scope,
      episodeOnly: job.episode_only === true, packsOnly: job.packs_only === true };
  }
  function searchWaitLabel(job) {
    if (!job?.running || !job.rate_limit || job.stop_requested || job.status === 'stopping') return '';
    const limit = job.rate_limit;
    const seconds = Math.ceil((Date.parse(limit.retry_at) - Date.now()) / 1000);
    const resume = seconds > 0 ? 'Weiter in ' + seconds + ' s' : 'Anfrage wird wiederholt';
    return 'Qui-Suchlimit erreicht · ' + resume + ' · Versuch ' + limit.attempt + ' von ' + (limit.maximum || 3);
  }
  async function loadQuiSearchPreview(incompleteOnly = false) {
    const view = quiSearchView;
    if (!quiSearchAvailable(view.library) || view.loading || view.pending || view.uncertainStart || !$('qui-search-dialog').open) return;
    const selection = incompleteOnly ? incompleteSearchSelection(view.data) : view.selection;
    if (!selection || (incompleteOnly && (!view.reviewing || view.data.library !== view.library ||
        !sameIds(selection.trackerIds, selectedIds())))) return;
    const movieIds = selection.movieIds.slice(), trackerIds = selection.trackerIds.slice();
    if (!movieIds.length || !trackerIds.length) { view.error = 'Wähle mindestens einen Tracker und eine passende Datei aus.'; renderQuiSearch(); return; }
    const body = scopedBody({ movie_ids: movieIds, tracker_ids: trackerIds }, view.library);
    if (incompleteOnly) body.retry_job_id = view.data.job_id;
    if (view.library === 'sonarr') {
      if (selection.scope) body.series_scope = selection.scope;
      else if (movieIds.length === 1) body.episode_only = selection.episodeOnly;
      if (selection.packsOnly) body.packs_only = true;
    }
    const requestId = ++view.requestId, previousJobId = view.data?.job_id;
    let startSent = false;
    view.preview = null; view.reviewing = false; view.loading = true; view.setupNeeded = false; view.error = ''; view.pollError = ''; state.pending = true; render();
    try {
      const preview = await api('/api/qui/search/preview', 'POST', body);
      if (requestId !== view.requestId || !$('qui-search-dialog').open) return;
      if (preview.retry_job_id !== body.retry_job_id) throw new Error('Der ursprüngliche Suchauftrag hat sich geändert. Ergebnisse neu laden.');
      const movies = Array.isArray(preview.movies) ? preview.movies : [], trackers = Array.isArray(preview.trackers) ? preview.trackers : [], indexers = Array.isArray(preview.indexers) ? preview.indexers : [];
      if (view.library === 'sonarr' && (!sameSeriesScope(preview.series_scope, selection.scope) ||
          (preview.episode_only === true) !== selection.episodeOnly || (preview.packs_only === true) !== selection.packsOnly)) {
        throw new Error('Der Suchumfang weicht von deiner Sonarr-Auswahl ab. Die Suche wurde nicht gestartet.');
      }
      if ((preview.library || 'radarr') !== view.library || !preview.preview_id || preview.mode !== 'search' || preview.total !== movieIds.length || !sameIds(preview.movie_ids, movieIds) || !sameIds(movies.map(movie => movie?.id), movieIds) || !sameIds(trackers.map(tracker => tracker?.id), trackerIds) || !indexers.length || indexers.some(indexer => !Number.isInteger(indexer?.id) || indexer.id <= 0) || new Set(indexers.map(indexer => indexer.id)).size !== indexers.length) throw new Error('Der Suchumfang stimmt nicht mit den gewählten Dateien und Trackern überein. Die Suche wurde nicht gestartet.');
      if (repairPlanExpired(preview)) throw new Error('Die Vorbereitung ist abgelaufen. Starte die Suche erneut.');
      view.preview = preview; view.loading = false; view.pending = true; render();
      // Closing the dialog during preparation invalidates the request before any search starts.
      if (requestId !== view.requestId || !$('qui-search-dialog').open) return;
      startSent = true;
      const data = await api('/api/qui/search/start', 'POST', { preview_id: preview.preview_id });
      view.selection = selection;
      view.generation += 1; state.scanGeneration += 1;
      state.data.scan = { running: true, library: view.library, kind: 'qui_search', phase: 'qui_search', detail: 'Gezielte Suche wird gestartet.', cancellable: false };
      view.data = data?.job_id ? data : { job_id: null, library: view.library, running: true, status: 'running', total: preview.total, current: 0,
        episode_only: selection.episodeOnly, packs_only: selection.packsOnly, trackers: preview.trackers, indexers: preview.indexers, movies: [] };
      view.preview = null; view.selectionLocked = false; view.reviewing = true; await loadQuiSearchState(true); await refresh();
    } catch (error) {
      if (requestId !== view.requestId && !startSent) return;
      view.preview = null;
      if (startSent) {
        view.uncertainStart = true;
        view.error = `Der Suchstart konnte nicht sicher bestätigt werden: ${errorText(error)} Prüfe den Suchstatus. Es wird kein Auftrag automatisch wiederholt.`;
        await loadQuiSearchState(true); view.reviewing = !!view.data?.job_id && view.data.job_id !== previousJobId;
      } else {
        const message = errorText(error);
        if (incompleteOnly) view.reviewing = true;
        view.setupNeeded = !incompleteOnly && /(?:Indexer.*zu(?:ordnen|geordnet)|zugeordneter Qui-Indexer.*(?:fehlt|deaktiviert))/i.test(message);
        if (view.setupNeeded) view.selectionLocked = true;
        view.error = `Suche konnte nicht vorbereitet werden: ${message}${view.setupNeeded ? ' Die einmalige Zuordnung bleibt für künftige Suchen gespeichert.' : ''}`;
      }
    } finally { state.pending = false; view.pending = false; if (requestId === view.requestId) view.loading = false; render(); }
  }
  async function stopQuiSearch() {
    const view = quiSearchView, job = view.data;
    if (!job?.job_id || !job.running || view.pending || state.pending) return;
    view.pending = true; state.pending = true; view.error = ''; render();
    try { await api('/api/qui/search/stop', 'POST', { job_id: job.job_id }); view.generation += 1; await loadQuiSearchState(true); await refresh(); }
    catch (error) { view.error = `Suche konnte nicht gestoppt werden: ${errorText(error)}`; }
    finally { view.pending = false; state.pending = false; render(); }
  }
  function confirmedShare(bytes, total) {
    const percent = bytes / total * 100;
    if (bytes < total && percent > 99.99) return 'über 99,99 %';
    if (bytes > 0 && percent < 0.01) return 'unter 0,01 %';
    return percent.toLocaleString('de-DE', { maximumFractionDigits: 2 }) + ' %';
  }
  function incompleteSearchNote(incomplete, job) {
    const counts = new Map();
    for (const { message } of incomplete) {
      if (typeof message !== 'string') continue;
      // The same file can report a failed pack and episode lookup. Keep its
      // individual verification counts in the result and History only.
      const causes = new Set();
      const summary = message.split(' Dateiprüfung:', 1)[0].replace(/^Nur Staffelpacks geprüft\. /, '');
      for (const part of summary.split(/(?:Staffelpack|Einzelfolge) · /)) {
        let reason = part.trim().replace(/^Suche unvollständig oder Ergebnisgrenze erreicht\. /, '');
        if (reason.includes('Qui: Suchlimit erreicht.')) {
          causes.add('Qui-Suchlimit erreicht (HTTP 429)');
          reason = reason.replace(/Qui: Suchlimit erreicht\.(?: (?:Später ausdrücklich|Bitte später) erneut suchen\.)?/g, '').trim();
        }
        if (reason) causes.add(reason);
      }
      for (const reason of causes) counts.set(reason, (counts.get(reason) || 0) + 1);
    }
    const note = el('div', 'qui-result-note');
    const scope = job.library !== 'sonarr' && job.total > 1 ? batchNumber(job.total).toLocaleString('de-DE') + ' Filmen' : searchScopeCount(job);
    note.append(el('strong', '', 'Suche unvollständig · ' + incomplete.length.toLocaleString('de-DE') + ' von ' + scope));
    const reasons = [...counts].sort((a, b) => b[1] - a[1]);
    for (const [reason, total] of reasons.slice(0, 3)) {
      note.append(el('p', 'small', searchScopeCount({ library: job.library, total }) + ' · ' + reason));
    }
    note.append(el('p', 'small muted', reasons.length > 3 ? 'Weitere Gründe und Details findest du in der History.' : 'Details findest du in der History.'));
    return note;
  }
  function seriesFileGrid(details, key, videos, hasNfos, truncated) {
    const groups = new Map();
    const section = row => row.kind === 'nfo' ? 'nfo' : sonarrFileLabel(row, true) ? row.season : 'video';
    const bySeason = new Map();
    for (const video of videos) {
      const season = section(video);
      if (!bySeason.has(season)) bySeason.set(season, []);
      bySeason.get(season).push(video);
    }
    const seasons = [...bySeason.keys()].filter(season => season > 0).sort((a, b) => a - b);
    if (bySeason.has(0)) seasons.push(0);
    if (bySeason.has('video')) seasons.push('video');
    if (hasNfos) seasons.push('nfo');
    for (const season of seasons) {
      const kind = season === 'nfo' ? 'nfo' : 'video';
      let label = kind === 'video' ? 'Episodendateien' : 'NFO-Dateien';
      if (kind === 'video' && (bySeason.size > 1 || season === 0)) {
        label = season === 'video' ? 'Ohne Staffelzuordnung' : season === 0 ? 'Specials' : 'Staffel ' + season;
        const files = bySeason.get(season);
        const count = files.filter(row => row.status === 'verified').length;
        const heading = el('div', 'series-file-group');
        heading.append(el('strong', '', label), el('span', 'muted', truncated ? 'Auszug' : count + ' / ' + files.length + ' bestätigt'));
        details.append(heading);
      }
      const grid = el('div', 'series-file-grid');
      grid.dataset.kind = kind;
      if (Number.isInteger(season)) grid.dataset.season = String(season);
      grid.setAttribute('role', 'group');
      grid.setAttribute('aria-label', label);
      const rows = el('ul');
      groups.set(season, { grid, rows });
      details.append(grid, rows);
    }
    // Keep the original file ordinal for expansion state across groups and refreshes.
    let active;
    return (row, item, label, tone, status) => {
      const { grid, rows } = groups.get(section(row));
      const symbol = tone === 'good' ? '✓' : tone === 'bad' ? '✕' : row.status === 'partial' ? '◐' : '?';
      const button = el('button', tone, symbol + ' ' + label);
      button.type = 'button';
      button.title = label + ' · ' + status;
      button.setAttribute('aria-label', button.title);
      const tileKey = key && key + ':' + row.kind + ':' + row.ordinal;
      const show = open => {
        item.hidden = !open;
        button.setAttribute('aria-expanded', String(open));
        if (open) active = show;
        else if (active === show) active = null;
        if (tileKey) {
          if (open) quiSearchView.openChecks.add(tileKey);
          else quiSearchView.openChecks.delete(tileKey);
        }
      };
      show(!!tileKey && quiSearchView.openChecks.has(tileKey));
      button.addEventListener('click', () => {
        if (active && active !== show) active(false);
        show(item.hidden);
      });
      grid.append(button);
      rows.append(item);
    };
  }
  function candidateFileCheck(report, library, verification, key) {
    if (!report || !Array.isArray(report.files) || !report.files.length) return null;
    const { total_bytes: total, checked_bytes: checked, files, truncated } = report;
    if (!Number.isSafeInteger(total) || total <= 0 || !Number.isSafeInteger(checked) || checked < 0 || checked > total) return null;
    const series = library === 'sonarr';
    const kinds = { video: series ? 'Episodendatei' : 'Hauptfilm', nfo: 'NFO', subtitle: 'Untertitel', sample: 'Sample', other: 'Zusatzdatei' };
    const sources = { library: 'Mediathek', renamed: 'Mediathek · anderer Dateiname', torrent: 'qBittorrent', none: '' };
    const states = { verified: 'Bestätigt', partial: 'Teilweise bestätigt', missing: 'Fehlt', ambiguous: 'Nicht eindeutig',
      size_mismatch: 'Größe weicht ab', mismatch: 'Prüfblock weicht ab', unchecked: 'Ungeprüft' };
    const videos = files.filter(row => row?.kind === 'video');
    const pack = series && videos.length > 1;
    const details = el('details', pack ? 'qui-file-check series-file-check' : 'qui-file-check');
    const percent = confirmedShare(checked, total);
    const list = el('ul');
    let addTile;
    if (pack) {
      const verified = files.filter(row => row?.status === 'verified').length;
      const count = truncated ? 'Auszug' : verified + ' von ' + files.length + ' Dateien';
      const heading = el('summary');
      heading.append(el('span', '', 'Dateiprüfung'), el('span', 'muted', count + ' · ' + percent));
      details.append(heading);
      if (verification.reason) details.append(el('p', 'qui-verification-reason', verification.reason));
      addTile = seriesFileGrid(details, key, videos, files.some(row => row?.kind === 'nfo'), truncated);
    } else {
      let summary = 'Dateiprüfung · ' + percent + ' bestätigt';
      if (!truncated && videos.length && files.length > videos.length && videos.every(row => row.status === 'verified')) {
        summary += ' · ' + kinds.video + ' bestätigt';
      }
      details.append(el('summary', '', summary));
    }
    for (const row of files) {
      if (!row || !Object.hasOwn(kinds, row.kind) || !Object.hasOwn(sources, row.source) || !Object.hasOwn(states, row.status)
          || ![row.length, row.verified_bytes, row.candidates].every(n => Number.isSafeInteger(n) && n >= 0)
          || row.verified_bytes > row.length || (row.status === 'verified' && row.verified_bytes !== row.length)) return null;
      const item = el('li');
      const multiple = truncated || files.some(other => other !== row && other?.kind === row.kind);
      const number = multiple && Number.isSafeInteger(row.ordinal) ? ' ' + row.ordinal : '';
      const tile = pack && (row.kind === 'video' || row.kind === 'nfo');
      const mismatch = row.status === 'mismatch' || (tile && row.status === 'size_mismatch');
      const tone = row.status === 'verified' ? 'good' : mismatch ? 'bad' : 'warn';
      const share = row.verified_bytes && row.verified_bytes < row.length ? ' · ' + confirmedShare(row.verified_bytes, row.length) : '';
      const candidates = row.candidates.toLocaleString('de-DE') + (row.candidates === 1 ? ' Kandidat' : ' Kandidaten');
      const size = row.length.toLocaleString('de-DE') + ' Byte';
      const episode = pack && row.kind === 'video' && sonarrFileLabel(row, truncated || row.season === 0);
      item.append(el('strong', '', episode || kinds[row.kind] + number), el('span', tone, states[row.status] + share),
        el('span', 'muted', row.length >= 1024 ? formatBytes(row.length) + ' (' + size + ')' : size),
        el('span', 'muted', [sources[row.source], candidates].filter(Boolean).join(' · ')));
      if (tile) {
        // NFO ordinals describe torrent order, not an episode assignment.
        const label = row.kind === 'nfo' ? kinds.nfo + number : episode || 'Datei' + number;
        addTile(row, item, label, tone, states[row.status] + share);
      } else list.append(item);
    }
    if (list.children.length) details.append(list);
    if (truncated) details.append(el('p', 'muted', 'Auszug mit ' + files.length + ' Dateien. Der Anteil bezieht sich auf den gesamten Torrent.'));
    if (files.filter(row => row.status === 'mismatch').length > 1) {
      details.append(el('p', 'muted', 'Ein Prüfblock kann mehrere Dateien umfassen. Welche davon abweicht, bleibt dann offen.'));
    }
    if (verification.status === 'unverifiable') details.append(el('p', 'muted', 'Bestätigte Teile allein reichen für den Import nicht aus.'));
    return { details, pack };
  }
  function nfoConflict(candidate) {
    const check = candidate?.verification;
    return ['mismatch', 'unverifiable'].includes(check?.status) && ['confirmed', 'probable'].includes(check.nfo_conflict)
      ? check.nfo_conflict : null;
  }
  function nfoLabel(conflict) {
    return conflict === 'confirmed' ? 'NFO-Konflikt bestätigt' : 'NFO-Konflikt wahrscheinlich';
  }
  function seriesSearchLabel(library, queries) {
    if (library !== 'sonarr' || !Array.isArray(queries)) return '';
    return queries.filter(query => typeof query === 'string' && query.trim()).join(' · ');
  }
  function searchResultGroups(groups, filter = 'all') {
    // Keep the search job and its import order untouched. Count matches per
    // candidate like the overview, and NFO conflicts per affected group.
    const confirmed = [], remaining = [], conflicts = [];
    let verifiedCount = 0;
    for (const { movie, candidates } of groups) {
      const matches = candidates.filter(candidate => candidateVerification(candidate).status === 'matched');
      const issues = candidates.filter(nfoConflict);
      if (issues.length) conflicts.push({ movie, candidates: issues });
      if (matches.length) {
        verifiedCount += matches.length;
        confirmed.push({ movie, candidates: filter === 'verified' ? matches : candidates, matches });
      } else {
        remaining.push({ movie, candidates });
      }
    }
    if ((filter === 'verified' && !verifiedCount) || (filter === 'nfo' && !conflicts.length)) filter = 'all';
    const visibleMovies = filter === 'verified' ? confirmed : filter === 'nfo' ? conflicts : confirmed.concat(remaining);
    return { visibleMovies, verifiedCount, conflictCount: conflicts.length, filter };
  }
  function confirmedGroupLabel(movie, candidates, matches) {
    const parts = ['Inhalt bestätigt'];
    if (candidates.length > 1) parts.push(matches.length + ' von ' + candidates.length);
    if (movie.pack_title) {
      const packs = new Set(matches.map(candidate => candidateVerification(candidate).packLabel).filter(Boolean));
      parts.push(...packs);
    }
    return parts.join(' · ');
  }
  async function startNfoReplacement(ref, movieId, release, file) {
    const view = quiSearchView, job = view.data;
    const movie = job?.movies?.find(item => item.movie_id === movieId);
    const candidate = movie?.candidates?.find(item => item.id === ref.candidate_id);
    if (!view.reviewing || view.pending || job?.job_id !== ref.job_id || job.library !== 'radarr' || job.running
        || candidate?.srrdb_available !== true || !nfoConflict(candidate) || !torrentImportAvailable(movieId, 'radarr')) return;
    view.pending = true; state.pending = true; view.error = ''; render();
    try {
      await api('/api/qui/search/srrdb/replace', 'POST', { ...ref, release, filename: file.name, size: file.size, crc: file.crc });
    } catch (error) {
      view.error = 'Der Start der NFO-Prüfung konnte nicht bestätigt werden. ' + errorText(error);
    } finally {
      view.generation += 1; state.scanGeneration += 1;
      await loadQuiSearchState(true); await refresh();
      view.pending = false; state.pending = false; render();
      if (view.error && $('qui-search-dialog').open) $('qui-search-error').scrollIntoView({ block: 'center' });
    }
  }
  function nfoActionText(action, movies) {
    if (!action) return '';
    const movie = movies.find(item => Array.isArray(item.candidates) && item.candidates.some(candidate => candidate?.id === action.candidate_id));
    const parts = [movie?.title || 'NFO-Prüfung', action.message];
    if (action.status === 'running' && action.bytes_total > 0) {
      parts.push(formatBytes(action.bytes_done) + ' / ' + formatBytes(action.bytes_total));
    }
    return parts.filter(Boolean).join(' · ');
  }
  function showNfoListing(output, listing, diagnostics, replace = null) {
    output.replaceChildren();
    if (!listing.files.length) {
      output.append(el('span', '', 'Keine NFO für ' + listing.release + ' bei srrDB gefunden. Du kannst den Release-Namen für eine andere Quelle kopieren.'));
      return;
    }
    const sizes = (diagnostics?.files || []).filter(row => row.kind === 'nfo' && ['mismatch', 'size_mismatch'].includes(row.status))
      .map(row => row.length).filter(size => Number.isSafeInteger(size) && size > 0);
    output.append(el('strong', '', listing.release));
    const replaceable = file => replace && sizes.includes(file.size) && file.size <= 1024 * 1024;
    const canReplace = listing.files.some(replaceable);
    if (canReplace) output.append(el('span', 'qui-nfo-guard',
      'SeedPatrol ersetzt die bisherige NFO automatisch, wenn der gesamte Torrent zu 100 % bestätigt ist und die NFO keine weiteren Hardlinks hat. ' +
      'Im Filmordner erhält die neue NFO den angezeigten srrDB-Dateinamen. Er darf dem bisherigen Namen entsprechen. Andere Dateien bleiben unverändert. ' +
      'Beim späteren Import erhält der Hardlink den Namen aus dem Torrent.'));
    for (const file of listing.files) {
      const link = el('a', '', file.name);
      const expected = 'https://www.srrdb.com/download/file/' + encodeURIComponent(listing.release) + '/' + encodeURIComponent(file.name);
      if (file.url !== expected) throw new Error('Ungültiger NFO-Link von srrDB.');
      link.href = expected; link.target = '_blank'; link.rel = 'noopener noreferrer'; link.referrerPolicy = 'no-referrer';
      const row = el('div', 'qui-nfo-file');
      row.append(link, el('span', '', file.size.toLocaleString('de-DE') + ' Byte · CRC32 ' + file.crc));
      if (sizes.includes(file.size)) row.append(el('span', 'size-match', 'Größe passt'));
      else if (sizes.length && !diagnostics.truncated) row.append(el('span', 'size-diff', 'Größe weicht ab'));
      if (replaceable(file)) {
        const button = el('button', 'button primary compact', 'NFO laden und prüfen');
        button.type = 'button';
        button.addEventListener('click', () => replace(listing.release, file));
        row.append(button);
      }
      output.append(row);
    }
    if (!canReplace) output.append(el('span', '', 'Inhalt ungeprüft. Erst die Torrent-Prüfung bestätigt die Datei.'));
  }
  // Keep edits and responses in this tab across progress updates, without repeating a request.
  const nfoLookups = new Map();
  function rememberNfoFocus(container) {
    const active = document.activeElement;
    if (!container.contains(active) || !active.dataset.nfoKey) return null;
    const { selectionStart, selectionEnd } = active;
    return () => {
      const field = [...container.querySelectorAll('[data-nfo-key]')].find(item => item.dataset.nfoKey === active.dataset.nfoKey);
      if (!field) return;
      field.focus({ preventScroll: true });
      field.setSelectionRange(selectionStart, selectionEnd);
    };
  }
  function nfoTools(candidate, ref, replace) {
    const box = el('div', 'qui-nfo-tools'), actions = el('div', 'qui-nfo-actions');
    const original = candidate.verification.srrdb_release || candidate.title;
    const key = JSON.stringify([ref, original]);
    const field = el('textarea');
    field.value = nfoLookups.get(key)?.name ?? original;
    field.dataset.nfoKey = key;
    field.rows = 2; field.spellcheck = false; field.autocomplete = 'off';
    const label = el('label', 'qui-nfo-name');
    label.append(el('span', '', 'Release-Name für srrDB'), field);
    const output = el('div', 'qui-nfo-output small muted');
    output.setAttribute('role', 'status');
    box.append(label);
    const copy = el('button', 'button secondary compact', 'Release-Namen kopieren');
    copy.type = 'button';
    const feedback = el('span', 'small muted');
    feedback.setAttribute('role', 'status');
    copy.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(field.value.trim());
        feedback.textContent = 'Kopiert';
      } catch {
        field.focus(); field.select();
        feedback.textContent = 'Name markiert. Mit Strg+C oder über das Kontextmenü kopieren.';
      }
    });
    function remember(request = null) {
      nfoLookups.delete(key);
      nfoLookups.set(key, { name: field.value, request });
      if (nfoLookups.size > 40) nfoLookups.delete(nfoLookups.keys().next().value);
    }
    field.addEventListener('input', () => {
      remember();
      feedback.textContent = '';
      output.replaceChildren();
    });
    if (ref) {
      const search = el('button', 'button secondary compact', 'Auf srrDB suchen');
      search.type = 'button';
      async function display(request) {
        search.disabled = true;
        field.readOnly = true;
        output.replaceChildren(el('span', '', 'srrDB wird abgefragt …'));
        try {
          showNfoListing(output, await request, candidate.verification.diagnostics, replace);
        } catch (error) {
          if (nfoLookups.get(key)?.request === request) remember();
          output.replaceChildren(el('span', '', errorText(error)));
        } finally {
          search.disabled = false;
          field.readOnly = false;
        }
      }
      search.addEventListener('click', () => {
        const name = field.value.trim();
        if (!name || name.length > 255) {
          output.replaceChildren(el('span', '', 'Bitte einen Release-Namen mit bis zu 255 Zeichen eintragen.'));
          return;
        }
        const request = api('/api/qui/search/srrdb', 'POST', name === original ? ref : { ...ref, release: name });
        remember(request);
        return display(request);
      });
      const pending = nfoLookups.get(key)?.request;
      if (pending) display(pending);
      actions.append(search);
      box.append(el('span', 'small muted', 'Bei Bedarf den Originalnamen einfügen. Die Suche sendet den Namen an srrDB und ändert keine Dateien.'));
    }
    actions.append(copy, feedback);
    box.append(actions, output);
    return box;
  }
  function candidateBadges(verification, conflict, nested = false) {
    const badges = el('span', 'qui-candidate-badges');
    const status = el('span', 'qui-takeover-status verification-' + (conflict || verification.status), conflict ? nfoLabel(conflict) : verification.label);
    if (nested && (conflict || verification.status === 'unverifiable')) status.prepend($('series-release-icons').content.querySelector('.series-release-warning').cloneNode(true));
    badges.append(status);
    if (verification.packLabel && (!nested || verification.packLabel === 'Serienpack')) badges.append(el('span', 'qui-takeover-status season-pack', verification.packLabel));
    return badges;
  }
  function searchCandidateCard(candidate, movie = null, job = null, historyItem = null, position = -1) {
    const nested = job?.library === 'sonarr' && !historyItem && !!movie?.resultKind;
    const card = el('article', nested ? 'series-release-info' : 'qui-search-candidate');
    const verification = candidateVerification(candidate);
    const conflict = nfoConflict(candidate);
    card.dataset.verificationStatus = verification.status;
    if (nested) {
      const heading = el('div', 'series-release-check');
      const differentSeason = verification.reason === 'Der Torrent enthält eine andere Staffel.';
      heading.append(el('strong', '', differentSeason ? 'Staffelangabe weicht ab' : 'Prüfergebnis'));
      if (verification.checkedAt) heading.append(el('time', 'small muted', formatDate(verification.checkedAt)));
      card.append(heading);
    } else {
      card.append(candidateBadges(verification, conflict),
        el('h4', '', typeof candidate?.title === 'string' ? candidate.title : 'Treffer ohne Titel'));
    }
    if (conflict) card.append(el('p', 'qui-verification-reason', conflict === 'confirmed'
      ? 'Nur NFO-Dateien weichen ab. Alle anderen Dateien sind bestätigt.'
      : 'Video und NFO teilen sich einen ungeklärten Prüfblock. Die Abweichung kann auch im Video liegen.'));
    const details = el('dl', 'qui-details');
    if (!nested) {
      const indexer = typeof candidate?.indexer_name === 'string' ? candidate.indexer_name : 'Nicht gemeldet';
      const seeders = Number.isFinite(candidate?.seeders) && candidate.seeders >= 0 ? candidate.seeders.toLocaleString('de-DE') : null;
      addDetail(details, 'Such-Indexer', indexer);
      addDetail(details, 'Torrent-Größe', formatBytes(candidate?.size));
      addDetail(details, 'Seeder', seeders || 'Nicht gemeldet');
    }
    const key = job?.job_id && candidate.id ? (historyItem ? 'history-' : 'search-') + candidate.id : null;
    const { details: check, pack } = candidateFileCheck(candidate?.verification?.diagnostics, job?.library || historyItem?.library, verification, key) || {};
    if (!check && candidate?.verification?.status === 'unverifiable') {
      const { missing_nfo_count: nfos, missing_subtitle_count: subtitles } = candidate.verification;
      if (Number.isSafeInteger(nfos) && nfos > 0) addDetail(details, 'Fehlende NFOs', nfos.toLocaleString('de-DE'));
      if (Number.isSafeInteger(subtitles) && subtitles > 0) addDetail(details, 'Fehlende Untertitel', subtitles.toLocaleString('de-DE'));
    }
    if (!nested || details.children.length) card.append(details);
    if (verification.reason && !conflict && !pack) card.append(el('p', 'qui-verification-reason', verification.reason));
    if (check) {
      if (key) {
        const open = quiSearchView.openChecks;
        check.open = open.has(key);
        check.addEventListener('toggle', () => {
          if (!check.isConnected) return;
          if (check.open) open.add(key);
          else open.delete(key);
        });
      }
      card.append(check);
    }
    if (!nested && verification.checkedAt) card.append(el('p', 'small muted', `Inhaltsprüfung: ${formatDate(verification.checkedAt)}`));
    if (conflict && typeof candidate.title === 'string' && candidate.title) {
      const ref = job?.job_id && candidate.id ? { job_id: job.job_id, candidate_id: candidate.id }
        : historyItem?.id && position >= 0 ? { history_id: historyItem.id, position } : null;
      const replace = !historyItem && ref?.job_id && job.library === 'radarr' && !job.running && movie
        && candidate.srrdb_available === true && torrentImportAvailable(movie.movie_id, 'radarr')
        ? (release, file) => startNfoReplacement(ref, movie.movie_id, release, file) : null;
      card.append(nfoTools(candidate, ref, replace));
    }
    const takeover = candidate?.auto_import;
    if (takeover && typeof takeover === 'object') {
      card.append(el('p', `qui-auto-result${takeover.status === 'needs_review' ? ' needs-review' : ''}`, `Automatischer Import: ${autoImportCandidateLabels[takeover.status] || 'Status unklar'}`));
      if (typeof takeover.reason === 'string' && takeover.reason) card.append(el('p', 'small muted', takeover.reason));
    }
    if (verification.status === 'matched' && candidate.verification.complete === false) card.append(el('p', 'small muted', 'Die Videodateien sind vollständig bestätigt. Fehlende NFOs oder Untertitel bleiben für den späteren Import gesondert ausgewiesen.'));
    if (movie && job?.job_id) {
      const review = pendingImportForMovie(movie.movie_id, job.library), needsReview = !!review || takeover?.status === 'needs_review';
      const actions = nested ? el('div', 'series-release-actions') : card;
      const button = el('button', 'button secondary compact', needsReview ? 'Import prüfen' : verification.status === 'matched' ? 'Import vorbereiten' : 'Treffer prüfen'); button.type = 'button'; button.dataset.searchCandidate = String(candidate?.id || ''); button.setAttribute('aria-haspopup', 'dialog');
      button.disabled = needsReview || (job.library === 'sonarr' && verification.status !== 'matched') || verification.status === 'mismatch' || ['added', 'already_exists'].includes(takeover?.status) || candidate?.import_available !== true || !torrentImportAvailable(movie.movie_id, job.library) || job.running === true;
      if (nested && button.disabled) button.prepend($('series-release-icons').content.querySelector('.series-release-lock').cloneNode(true));
      button.addEventListener('click', () => {
        if (historyItem) {
          const current = searchHistoryContext(historyItem);
          const fresh = current?.movie.candidates?.find(row => row.id === candidate.id && row.import_available === true);
          if (!fresh || current.job.job_id !== job.job_id || historyView.detailItem?.id !== historyItem.id || !$('history-detail-dialog').open) return;
          openSearchCandidateImport(current.movie, fresh, current.job.job_id, button);
        } else openSearchCandidateImport(movie, candidate, job.job_id, button);
      });
      actions.append(button);
      if (needsReview) actions.append(el('p', 'qui-search-import-hint', importReviewMessage(review, takeover?.reason)));
      else if (job.library === 'sonarr' && verification.status !== 'matched') actions.append(el('p', 'qui-search-import-hint', 'Für Sonarr ist der Import erst nach bestätigter Inhaltsprüfung möglich.'));
      else if (candidate?.import_available !== true) actions.append(el('p', 'qui-search-import-hint', 'Für diesen Treffer ist die Torrent-Datei nicht für den geprüften Import verfügbar. Eine neue Suche kann eine aktuelle Referenz liefern.'));
      else if (!torrentImportAvailable(null, job.library)) actions.append(el('p', 'qui-search-import-hint', state.data?.config?.repair_enabled !== true ? 'Der Import benötigt aktivierte Schreibfunktionen und /data mit Schreibzugriff.' : 'Der Import ist während eines laufenden Vorgangs oder einer Importsperre nicht verfügbar.'));
      if (nested) card.append(actions);
    }
    return card;
  }
  function candidateVerification(candidate) {
    const raw = candidate?.verification;
    const labels = { pending: 'Prüfung ausstehend', checking: 'Inhalt wird geprüft', matched: 'Inhalt bestätigt', mismatch: 'Passt nicht', unverifiable: 'Nicht vollständig prüfbar', cancelled: 'Prüfung abgebrochen', unchecked: 'Ungeprüfter Treffer' };
    let status = raw && Object.prototype.hasOwnProperty.call(labels, raw.status) ? raw.status : 'unchecked';
    if (status === 'matched' && raw.film_complete !== true) status = 'unverifiable';
    const isPack = status === 'matched' && Number.isSafeInteger(raw.video_count) && raw.video_count > 1;
    const packLabel = isPack ? (raw.season_count > 1 ? 'Serienpack' : 'Staffelpack') : '';
    return { status, packLabel, label: labels[status], reason: typeof raw?.reason === 'string' ? raw.reason : '', checkedAt: typeof raw?.checked_at === 'string' ? raw.checked_at : '' };
  }
  function orderedSearchCandidates(candidates) {
    const order = { matched: 0, checking: 1, pending: 2, unverifiable: 3, unchecked: 4, cancelled: 5, mismatch: 6 };
    return candidates.slice().sort((a, b) => order[candidateVerification(a).status] - order[candidateVerification(b).status]);
  }
  function localMovieComparison(movieId, library = 'radarr') {
    const panel = el('section', 'qui-injection qui-local-file');
    panel.append(el('h3', '', 'Deine Datei'));
    const snapshot = library === 'sonarr' ? state.data?.sonarr_snapshot : state.data?.snapshot;
    const matches = Array.isArray(snapshot?.movies) ? snapshot.movies.filter(movie => movie.id === movieId) : [];
    const movie = matches.length === 1 ? matches[0] : null;
    if (!movie || typeof movie.path !== 'string' || !movie.path) {
      panel.append(el('p', 'small muted', 'Keine Dateiangaben geladen. Öffne die passende Bibliothek oder aktualisiere sie mit einem Scan.'));
      return panel;
    }
    const filename = movie.path.split(/[\\/]/).pop() || movie.path, media = mediaLabels(movie);
    panel.append(el('p', 'qui-local-filename', filename));
    const details = el('dl', 'qui-details');
    addDetail(details, 'Dateigröße', Number.isSafeInteger(movie.size) && movie.size > 0 ? `${formatBytes(movie.size)} (${movie.size.toLocaleString('de-DE')} Byte)` : 'Nicht gemeldet');
    const formats = [media.quality && media.quality !== 'Unbekannt' ? media.quality : media.resolution, media.range, media.video, media.audio].filter(Boolean);
    if (formats.length) addDetail(details, 'Format', formats.join(' · '));
    panel.append(details);
    const date = formatDate(movie.scanned_at || snapshot.scanned_at);
    const source = movie.scanned_at ? 'Einzelscan' : 'Bibliotheksscan';
    panel.append(el('p', 'small muted', `Dateiangaben aus dem letzten ${source}${date ? ` · ${date}` : ''}.${Object.values(media.sources).includes('filename') ? ' Einzelne Formatangaben sind aus dem Dateinamen abgeleitet.' : ''}`));
    panel.append(el('p', 'small muted', 'Die Torrent-Größe kann zusätzlich NFOs und Untertitel enthalten. Ein ähnlicher Dateiname oder dieselbe Größe bestätigt noch keine Inhaltsgleichheit.'));
    const url = safeUrl(library === 'sonarr' ? movie.sonarr_url : movie.radarr_url);
    if (url) { const link = el('a', 'qui-local-radarr', 'In ' + libraryName(library) + ' ansehen'); link.href = url; link.target = '_blank'; link.rel = 'noopener noreferrer'; panel.append(link); }
    return panel;
  }
  function searchHistoryContext(item) {
    const job = quiSearchView.data;
    if (item?.kind !== 'qui' || (item.library || 'radarr') !== (job?.library || 'radarr') || !Number.isInteger(item.id) || !job?.job_id || !Array.isArray(job.movies)) return null;
    const matches = job.movies.filter(movie => movie.history_id === item.id && movie.movie_id === item.movie_id);
    return matches.length === 1 && Array.isArray(matches[0].candidates) && (job.auto_import?.enabled || matches[0].candidates.some(candidate => candidate.import_available === true)) ? { movie: matches[0], job } : null;
  }
  function appendSearchHistoryResults(container, result, historyItem) {
    const context = searchHistoryContext(historyItem);
    const rawCandidates = context ? context.movie.candidates : result?.candidates;
    const candidates = Array.isArray(rawCandidates) ? rawCandidates.filter(item => item && typeof item === 'object') : [];
    if (!result?.pack_title && !context?.movie.pack_title && !candidates.some(candidate => candidateVerification(candidate).packLabel)) {
      container.append(localMovieComparison(historyItem?.movie_id, historyItem?.library));
    }
    container.append(el('p', 'qui-result-note', `${quiSearchStatuses[result?.status] || 'Gespeicherte Suche'}${result?.complete === false ? ' · Die Suche war nicht vollständig.' : ''} Gespeicherte Inhaltsprüfungen zeigen den damaligen Stand. Importergebnisse stehen am Kandidaten und als eigene Vorgänge in History.`));
    if (context) {
      const manage = el('button', 'button secondary compact', 'Automatischer Import · gesamte Suche (' + searchScopeCount(context.job) + ')'); manage.type = 'button';
      manage.addEventListener('click', () => {
        const fresh = searchHistoryContext(historyItem);
        if (!fresh || fresh.job.job_id !== context.job.job_id || historyView.detailItem?.id !== historyItem.id) return;
        openQuiSearch(manage, null, true);
      }); container.append(manage);
    }
    if (!candidates.length) container.append(el('p', 'small muted', result?.complete === true ? 'Für diese abgeschlossene Suche wurden keine Kandidaten gespeichert.' : 'Keine Kandidaten gespeichert. Wegen der unvollständigen Suche ist dies kein Nachweis, dass es keine Treffer gibt.'));
    orderedSearchCandidates(candidates).forEach(candidate => container.append(searchCandidateCard(candidate, context?.movie, context?.job, historyItem, rawCandidates.indexOf(candidate))));
    if (Number.isFinite(result?.candidate_count) && result.candidate_count > candidates.length) container.append(el('p', 'small muted', `Gespeicherter Auszug: ${candidates.length} von ${result.candidate_count.toLocaleString('de-DE')} Kandidaten.`));
    else if (!context && result?.details_truncated) container.append(el('p', 'small muted', 'Die gespeicherten Prüfdetails wurden gekürzt.'));
  }
  // Only build the next level when it is opened. A library search can contain
  // thousands of releases, each with its own file checks and import controls.
  function seriesDisclosure(view, key, className, summary, defaultOpen, build) {
    const details = el('details', className);
    details.append(summary);
    let built = false;
    const populate = () => {
      if (!details.open || built) return;
      built = true;
      details.append(build());
    };
    details.open = view.seriesOpen.get(key) ?? defaultOpen;
    populate();
    details.addEventListener('toggle', () => {
      if (!details.isConnected) return;
      view.seriesOpen.set(key, details.open);
      populate();
    });
    return details;
  }
  function seriesReleases(row, view, job, rowKey, singleRow) {
    const list = el('div', 'series-release-list');
    for (const { movie, candidates } of row.entries) {
      const fileKey = rowKey + ':' + movie.movie_id;
      if (movie.complete === false && ['partial', 'error', 'cancelled'].includes(movie.status) && movie.message) {
        list.append(el('p', 'qui-search-film-message', movie.message));
      }
      for (const candidate of orderedSearchCandidates(candidates)) {
        const verification = candidateVerification(candidate);
        const summary = $('series-release-summary').content.firstElementChild.cloneNode(true);
        summary.querySelector('.series-result-name').textContent = sonarrReleaseSummary(movie, candidate);
        summary.querySelector('.series-release-indexer').append(candidate.indexer_name || 'Nicht gemeldet');
        summary.querySelector('.series-release-size').append(formatBytes(candidate.size));
        const seeders = summary.querySelector('.series-release-seeders');
        if (Number.isFinite(candidate.seeders) && candidate.seeders >= 0) seeders.append(candidate.seeders.toLocaleString('de-DE') + ' Seeder');
        else seeders.remove();
        summary.querySelector('.series-release-line').append(candidateBadges(verification, nfoConflict(candidate), true));
        const key = fileKey + ':release:' + (candidate.id || movie.candidates.indexOf(candidate));
        const expand = singleRow && row.confirmed === 1 && verification.status === 'matched';
        list.append(seriesDisclosure(view, key, 'qui-search-candidate series-release', summary, expand, () => {
          const card = searchCandidateCard(candidate, movie, job);
          if (movie.resultKind === 'episode') {
            card.append(seriesDisclosure(view, key + ':file', 'series-local-file', el('summary', '', 'Mit deiner Datei vergleichen'),
              false, () => localMovieComparison(movie.movie_id, 'sonarr')));
          }
          return card;
        }));
      }
    }
    return list;
  }
  function renderSeriesResults(groups, view, job) {
    const root = $('qui-series-results');
    root.hidden = !groups;
    if (!groups) {
      for (const list of root.querySelectorAll('.series-result-list')) list.replaceChildren();
      return;
    }
    const summary = sonarrResultSummary(groups, candidateVerification);
    const filtered = view.resultFilter !== 'all';
    const firstKind = ['pack', 'episode', 'unknown'].find(kind => summary[kind].groups);
    const number = n => n.toLocaleString('de-DE');
    function counts(line, data) {
      const [label, groupCount, candidates, verified] = line.children;
      groupCount.textContent = number(data.groups);
      candidates.textContent = number(data.candidates);
      verified.textContent = (data.confirmed ? '✓ ' : '') + number(data.confirmed);
      verified.classList.toggle('series-result-good', data.confirmed > 0);
      line.setAttribute('aria-label', [label.textContent, groupCount.textContent + (data.groups === 1 ? ' Gruppe' : ' Gruppen'),
        candidates.textContent + (data.candidates === 1 ? ' Kandidat' : ' Kandidaten'), number(data.confirmed) + ' bestätigt'].join(', '));
    }
    const total = root.querySelector('.series-result-total');
    total.firstElementChild.textContent = filtered ? 'Angezeigt' : 'Gesamt';
    counts(total, summary.total);
    for (const button of root.querySelectorAll('button[data-kind]')) {
      const kind = button.dataset.kind, section = summary[kind];
      const list = $(button.getAttribute('aria-controls'));
      button.hidden = !section.groups && (kind === 'unknown' || filtered || (kind === 'episode' && job.packs_only));
      button.disabled = !section.groups;
      counts(button, section);
      // More results arriving during polling must not hide an open release.
      const defaultOpen = ((filtered || kind === firstKind) && section.rows.size <= 6)
        || [...section.rows.keys()].some(id => view.seriesOpen.get(kind + ':' + id));
      const expanded = !!section.groups && (view.seriesOpen.get(kind) ?? defaultOpen);
      button.setAttribute('aria-expanded', String(expanded));
      list.hidden = !expanded;
      list.replaceChildren();
      if (!expanded) continue;
      const rows = [...section.rows].sort((a, b) => b[1].confirmed - a[1].confirmed);
      for (const [id, row] of rows) {
        const rowKey = kind + ':' + id;
        const record = el('summary'), info = el('span', 'series-result-name', row.title);
        const detail = [sonarrResultScope(row), number(row.candidates) + (row.candidates === 1 ? ' Kandidat' : ' Kandidaten')];
        info.append(el('small', '', detail.filter(Boolean).join(' · ')));
        record.append(info, el('span', row.confirmed ? 'series-result-confirmed' : 'series-result-status', sonarrResultLabel(row, kind)));
        list.append(seriesDisclosure(view, rowKey, 'series-result-record', record, rows.length === 1,
          () => seriesReleases(row, view, job, rowKey, rows.length === 1)));
      }
    }
  }
  function renderQuiSearch() {
    const view = quiSearchView, job = view.data, preview = view.preview, shownJob = view.reviewing ? job : null;
    if (!view.openChecks || view.checkJob !== job?.job_id) {
      view.checkJob = job?.job_id;
      view.openChecks = new Set();
      view.seriesOpen = new Map();
      view.resultFilter = 'all';
      view.filmsOpen.clear();
    }
    const series = state.page === 'sonarr';
    const count = series ? seriesView.selection().ids.length : movieList().searchable.length;
    const library = shownJob?.library || preview?.library || view.library || 'radarr';
    const title = library === 'sonarr' ? 'Episodendateien' : 'Filme';
    const scope = shownJob?.series_scope || preview?.series_scope || view.selection?.scope;
    const episodeOnly = shownJob?.episode_only ?? preview?.episode_only ?? view.selection?.episodeOnly;
    const packsOnly = shownJob ? shownJob.packs_only === true : view.selection?.packsOnly;
    const seriesIntro = shownJob?.retry_episodes_only ? 'Qui wiederholt nur die offenen Einzelfolgensuchen.'
      : episodeOnly
      ? 'Qui sucht nur nach der ausgewählten Episodendatei. Staffel- und Serienpacks bleiben außen vor.'
      : packsOnly ? 'Qui sucht nur nach Staffelpacks. Die anschließende Suche nach Einzelfolgen entfällt.'
      : 'Qui prüft zuerst Staffelpacks. Nur für Folgen, die ein bestätigtes Paket auf dem jeweiligen Tracker nicht abdeckt, sucht Qui einzeln.';
    $('qui-search-intro').textContent = library === 'sonarr'
      ? seriesIntro + ' Der Checker prüft die Treffer anhand der Torrent-Prüfsummen.'
      : 'Die Suche verwendet deine ausgewählten Tracker und prüft Kandidaten anhand deiner lokalen Dateien. Optional kannst du bestätigte Treffer nach Abschluss der gesamten Suche automatisch hinzufügen lassen.';
    $('qui-packs-option').hidden = !series;
    $('qui-batch-open').disabled = !quiSearchAvailable(currentLibrary()) || !count || !selectedIds().length;
    $('qui-search-mapping-open').disabled = !quiConfigured() || trackerChangesBlocked();
    const retrySelection = incompleteSearchSelection(job);
    $('qui-search-summary').hidden = !job?.job_id || (!job.running && !retrySelection);
    const movies = Array.isArray(job?.movies) ? job.movies.filter(movie => movie && typeof movie === 'object') : [];
    const rawResults = movies.map(movie => ({ movie, candidates: Array.isArray(movie.candidates) ? movie.candidates.filter(item => item && typeof item === 'object' && !Array.isArray(item)) : [] })).filter(entry => entry.candidates.length > 0);
    const candidateCount = rawResults.reduce((count, entry) => count + entry.candidates.length, 0);
    const nfoAction = shownJob?.srrdb_action, nfoRunning = nfoAction?.status === 'running';
    const nfoResult = $('qui-srrdb-result');
    nfoResult.hidden = !nfoAction;
    nfoResult.dataset.status = nfoAction?.status || '';
    const message = nfoActionText(nfoAction, movies);
    if (nfoResult.textContent !== message) nfoResult.textContent = message;
    const waiting = searchWaitLabel(job);
    const jobSummary = waiting || (job?.srrdb_action?.status === 'running' ? 'NFO-Prüfung läuft'
      : job?.auto_import?.status === 'running' ? 'Automatischer Import läuft' : quiSearchStatuses[job?.status] || (job?.running ? 'Suche läuft' : 'Suchergebnis'));
    const phase = sonarrSearchProgress(job);
    const progressText = job?.job_id ? phase?.text || batchNumber(job.current).toLocaleString('de-DE') + ' / ' + searchScopeCount(job) : '';
    $('qui-search-summary-text').textContent = job?.job_id ? jobSummary + ' · ' + progressText + ' · ' + candidateCount.toLocaleString('de-DE') + (candidateCount === 1 ? ' Kandidat' : ' Kandidaten') : '';
    const seriesResults = shownJob && library === 'sonarr';
    $('qui-search-eyebrow').textContent = seriesResults ? 'SONARR · CROSS-SEED-PRÜFUNG' : 'AUSGEWÄHLTE TRACKER';
    $('qui-search-title').textContent = seriesScopeTitle(scope) || (episodeOnly ? shownJob?.movies?.[0]?.title : '') ||
      (preview?.movies?.length === 1 && preview.movies[0].title) || (seriesResults ? 'Suchergebnis' : library === 'sonarr' ? 'Cross-Seed-Prüfung' : 'Cross-seed Prüfung');
    const errors = [view.error, view.reviewing ? view.pollError : '', typeof shownJob?.error === 'string' ? shownJob.error : ''].filter(Boolean);
    $('qui-search-error').hidden = !errors.length; $('qui-search-error').textContent = [...new Set(errors)].join(' ');
    $('qui-search-status').textContent = view.pending ? 'Anfrage wird verarbeitet …' : view.loading ? 'Die aktuelle Auswahl und gespeicherten Such-Tracker werden geprüft …' : shownJob ? quiSearchStatuses[shownJob.status] || (shownJob.running ? 'Suche läuft' : 'Suchergebnisse') : preview ? 'Suche wird gestartet. Es werden keine Torrents automatisch hinzugefügt.' : view.selectionLocked && !view.setupNeeded && !view.error ? 'Zuordnung gespeichert. „Jetzt suchen“ verwendet deine ursprüngliche Auswahl.' : '';
    if (shownJob?.running && (waiting || shownJob.series_phase) && !shownJob.stop_requested && shownJob.status !== 'stopping') $('qui-search-status').textContent = waiting || shownJob.series_phase;
    if (shownJob?.auto_import?.status === 'running') $('qui-search-status').textContent = 'Suche abgeschlossen · bestätigte Treffer werden importiert';
    if (nfoRunning) $('qui-search-status').textContent = shownJob.stop_requested ? 'NFO-Prüfung wird gestoppt' : 'NFO-Prüfung läuft';
    $('qui-search-preview').hidden = !preview || view.reviewing; $('qui-search-job').hidden = !shownJob;
    const signature = JSON.stringify([preview, shownJob, view.resultFilter, state.pending, torrentImportAvailable(null, library), state.data?.torrent_import?.pending_imports, state.data?.snapshot?.scanned_at, state.data?.sonarr_snapshot?.scanned_at]);
    if (signature !== view.signature) {
      view.signature = signature;
      const details = $('qui-search-preview-details'), list = $('qui-search-movies-list'), warnings = $('qui-search-warnings'); details.replaceChildren(); list.replaceChildren(); warnings.replaceChildren(); warnings.hidden = true;
      if (preview) {
        addDetail(details, title + ' in dieser Auswahl', String(preview.total)); addDetail(details, 'Nur diese Tracker', searchNames(preview.trackers)); addDetail(details, 'Nur diese Qui-Indexer', searchNames(preview.indexers)); addDetail(details, 'Übernahme', 'Keine automatische Übernahme'); if (preview.expires_at) addDetail(details, 'Vorschau gültig bis', formatDate(preview.expires_at));
        $('qui-search-movies-heading').textContent = `Ausgewählte ${title} (${preview.movies.length})`; preview.movies.forEach(movie => list.append(el('li', '', typeof movie.title === 'string' ? movie.title : `Datei ${movie.id}`)));
        const messages = Array.isArray(preview.warnings) ? preview.warnings.filter(value => typeof value === 'string' && value) : []; warnings.hidden = !messages.length; messages.forEach(message => warnings.append(el('li', '', message)));
      }
      const jobDetails = $('qui-search-job-details'), results = $('qui-search-results');
      const restoreNfoFocus = rememberNfoFocus($('qui-search-job'));
      jobDetails.replaceChildren(); results.replaceChildren();
      const resultMovies = seriesResults ? sonarrResultGroups(rawResults, shownJob.episode_only) : rawResults;
      if (!seriesResults) renderSeriesResults(null, view);
      if (shownJob) {
        const { visibleMovies, verifiedCount, conflictCount, filter } = searchResultGroups(resultMovies, view.resultFilter);
        view.resultFilter = filter;
        if (seriesResults) renderSeriesResults(visibleMovies, view, shownJob);
        $('qui-result-filters').hidden = !verifiedCount && !conflictCount;
        $('qui-verified-filter').hidden = !verifiedCount;
        $('qui-verified-only').checked = filter === 'verified';
        $('qui-verified-label').textContent = 'Nur bestätigte Treffer (' + verifiedCount.toLocaleString('de-DE') + ')';
        $('qui-nfo-filter').hidden = !conflictCount;
        $('qui-nfo-only').checked = filter === 'nfo';
        $('qui-nfo-label').textContent = 'Nur NFO-Konflikte (' + conflictCount.toLocaleString('de-DE') + ')';
        addDetail(jobDetails, 'Gesuchte Tracker', searchNames(shownJob.trackers)); addDetail(jobDetails, 'Verwendete Qui-Indexer', searchNames(shownJob.indexers));
        const seriesSearch = seriesSearchLabel(library, shownJob.series_queries);
        if (seriesSearch) addDetail(jobDetails, 'Seriensuche', seriesSearch);
        if (library !== 'sonarr') {
          addDetail(jobDetails, title + ' mit Treffern', `${resultMovies.length.toLocaleString('de-DE')} · ${candidateCount.toLocaleString('de-DE')} ${candidateCount === 1 ? 'Kandidat' : 'Kandidaten'}`);
          addDetail(jobDetails, 'Inhalt bestätigt', `${verifiedCount.toLocaleString('de-DE')} / ${candidateCount.toLocaleString('de-DE')} ${candidateCount === 1 ? 'Kandidat' : 'Kandidaten'}`);
        }
        const incomplete = movies.filter(movie => movie.complete === false && (!shownJob.running || !['pending', 'running', 'searching', 'checking'].includes(movie.status)));
        const note = $('qui-incomplete-summary');
        note.hidden = !incomplete.length;
        note.replaceChildren();
        if (incomplete.length) note.append(incompleteSearchNote(incomplete, shownJob));
        if (!resultMovies.length) results.append(el('p', 'small muted', shownJob.running ? 'Bisher keine Treffer. Die Suche läuft weiter …' : shownJob.status === 'completed' && movies.length && movies.every(movie => movie.complete === true) ? 'Keine Treffer gefunden.' : 'Keine Treffer angezeigt. Die Suche ist unvollständig.'));
        if (!seriesResults) visibleMovies.forEach(({ movie, candidates, matches }) => {
          const film = el('details', 'qui-search-film'), summary = el('summary');
          const label = movie.pack_title || movie.title || 'Datei ' + movie.movie_id;
          summary.append(el('span', '', label));
          if (matches) summary.append(el('span', 'qui-takeover-status group-verified', confirmedGroupLabel(movie, candidates, matches)));
          for (const conflict of new Set(candidates.map(nfoConflict).filter(Boolean))) {
            summary.append(el('span', 'group-pack group-nfo', nfoLabel(conflict)));
          }
          summary.append(el('small', '', `${quiSearchStatuses[movie.status] || (movie.complete ? 'Suche abgeschlossen' : 'Noch nicht vollständig')} · ${candidates.length} ${candidates.length === 1 ? 'Kandidat' : 'Kandidaten'}${movie.complete === false && !['pending', 'running', 'searching'].includes(movie.status) ? ' · Teilergebnis' : ''}`)); film.append(summary);
          const content = el('div'); film.append(content); let built = false;
          const populate = () => {
            if (built) return;
            built = true;
            if (!movie.pack_title) content.append(localMovieComparison(movie.movie_id, library));
            if (typeof movie.message === 'string' && movie.message) content.append(el('p', 'qui-search-film-message', movie.message));
            orderedSearchCandidates(candidates).forEach(candidate => content.append(searchCandidateCard(candidate, movie, shownJob)));
          };
          const groupKey = movie.movie_id;
          film.open = view.filmsOpen.has(groupKey) || visibleMovies.length === 1; if (film.open) populate();
          film.addEventListener('toggle', () => { if (!film.isConnected) return; if (film.open) { view.filmsOpen.add(groupKey); populate(); } else view.filmsOpen.delete(groupKey); }); results.append(film);
        });
      }
      restoreNfoFocus?.();
    }
    const progress = phase || shownJob;
    const total = batchNumber(progress?.total), current = batchNumber(progress?.current);
    $('qui-search-progress').max = total || 1; $('qui-search-progress').value = Math.min(current, total);
    $('qui-search-progress-detail').textContent = shownJob ? progressText + ' bearbeitet' : '';
    if (nfoRunning) {
      $('qui-search-progress').max = nfoAction.bytes_total || 1;
      $('qui-search-progress').value = nfoAction.bytes_done || 0;
      $('qui-search-progress-detail').textContent = nfoAction.message;
    }
    const verifying = shownJob?.verification_progress;
    if (verifying && typeof verifying === 'object') $('qui-search-progress-detail').textContent += ` · Kandidat ${batchNumber(verifying.current)} / ${batchNumber(verifying.total)}: ${verifying.phase === 'content' ? 'Inhalt prüfen' : 'Torrent-Metadaten laden'}${verifying.bytes_total > 0 ? ` · ${formatBytes(verifying.bytes_done)} / ${formatBytes(verifying.bytes_total)}` : ''}`;
    $('qui-search-stop').hidden = !shownJob?.running; $('qui-search-stop').disabled = state.pending || view.pending || !shownJob?.job_id || shownJob?.status === 'stopping' || shownJob?.stop_requested === true;
    $('qui-search-stop').textContent = shownJob?.status === 'stopping' || shownJob?.stop_requested ? 'Stopp ist vorgemerkt' : nfoRunning ? 'NFO-Prüfung stoppen' : shownJob?.auto_import?.status === 'running' ? 'Weitere Imports stoppen' : 'Suche stoppen';
    renderSearchAutoImport(shownJob);
    $('qui-search-refresh').hidden = !view.reviewing && !view.uncertainStart; $('qui-search-refresh').disabled = view.pending || view.polling;
    const hasSelection = !!view.selection?.movieIds.length && !!view.selection?.trackerIds.length && sameIds(view.selection.trackerIds, selectedIds());
    const retry = $('qui-search-incomplete-retry');
    retry.hidden = $('qui-incomplete-actions').hidden = !shownJob || !retrySelection || view.loading || view.pending || view.uncertainStart;
    if (!retry.hidden) {
      const originalTrackers = sameIds(retrySelection.trackerIds, selectedIds());
      retry.disabled = !originalTrackers || !quiSearchAvailable(view.library) || shownJob.library !== view.library;
      $('qui-incomplete-hint').textContent = originalTrackers
        ? 'Die Wiederholung startet eine eigene Suche. Bisherige Treffer bleiben in der History. Den automatischen Import musst du erneut aktivieren.'
        : 'Wähle für die Wiederholung wieder diese Tracker aus — ' + searchNames(shownJob.trackers);
    }
    $('qui-search-preview-retry').hidden = !!shownJob?.running || view.loading || view.pending || view.setupNeeded || view.uncertainStart;
    $('qui-search-preview-retry').disabled = !quiSearchAvailable(view.library) || !hasSelection;
    $('qui-search-preview-retry').textContent = view.selectionLocked ? 'Jetzt suchen' : 'Erneut suchen';
    $('qui-search-preview-retry').classList.toggle('primary', view.selectionLocked);
    $('qui-search-preview-retry').classList.toggle('secondary', !view.selectionLocked);
    $('qui-search-map').hidden = !view.setupNeeded;
    $('qui-search-map').disabled = !quiConfigured() || trackerChangesBlocked() || view.loading || view.pending;
    updateQuiMappingControls();
  }
  function updateQuiMappingControls() {
    const view = quiMappingView, blocked = trackerChangesBlocked() || view.loading || view.pending;
    $('qui-search-mapping-reload').disabled = blocked || !quiConfigured(); $('qui-search-mapping-save').disabled = blocked || !view.loaded;
    $('qui-search-mapping-list').querySelectorAll('input').forEach(input => { input.disabled = blocked; });
  }
  const autoImportCandidateLabels = { pending: 'Vorgemerkt', running: 'Wird importiert', added: 'In den Client übernommen', already_exists: 'Bereits im Client vorhanden', skipped: 'Ausgelassen', failed: 'Fehlgeschlagen', needs_review: 'Import prüfen', cancelled: 'Abgebrochen' };
  const autoImportJobLabels = { armed: 'Aktiviert – wartet auf die vollständige Suche', running: 'Bestätigte Treffer werden importiert', completed: 'Automatischer Import abgeschlossen', completed_with_errors: 'Automatischer Import abgeschlossen · einzelne Imports prüfen', cancelled: 'Automatischer Import gestoppt', blocked: 'Automatischer Import benötigt Prüfung', ineligible: 'Kein automatischer Import: Suche nicht vollständig', interrupted: 'Durch Neustart unterbrochen' };
  function searchScopeCount(job) {
    const count = batchNumber(job.total);
    const unit = job.library === 'sonarr' ? (count === 1 ? 'Episodendatei' : 'Episodendateien') : (count === 1 ? 'Film' : 'Filme');
    return count.toLocaleString('de-DE') + ' ' + unit;
  }
  function searchAutoAllowed(job) {
    const scan = state.data?.scan;
    return !!job?.job_id && libraryReady(job.library) && state.data?.config?.repair_enabled === true && !torrentImportIsBlocked() && manualImportSupported()
      && !job.auto_import?.enabled && job.srrdb_action?.status !== 'running' && !job.stop_requested && ['running', 'completed'].includes(job.status)
      && (!scan?.running || scan.kind === 'qui_search') && (job.running || (job.movies?.every(movie => movie.complete === true)
        && job.movies.some(movie => movie.candidates?.some(candidate => candidate.import_available === true && candidateVerification(candidate).status === 'matched'))));
  }
  function renderSearchAutoImport(job) {
    const view = searchAutoView;
    $('qui-search-auto').hidden = !job?.job_id;
    if (!job?.job_id) return;
    if (view.jobId !== job.job_id) {
      view.jobId = job.job_id; view.options = null; view.loading = false; view.pending = false; view.error = ''; view.uncertain = false; view.requestId += 1;
    }
    const auto = job.auto_import, enabled = auto?.enabled === true, allowed = searchAutoAllowed(job);
    const priority = job.library !== 'sonarr' ? 'Pro Film und Tracker übernimmt der Checker höchstens einen bestätigten Treffer.'
      : job.episode_only ? 'Pro Tracker übernimmt der Checker höchstens einen bestätigten Treffer für die ausgewählte Episodendatei. Serien- und Staffelpacks bleiben ausgeschlossen.'
      : job.packs_only ? 'Der Checker übernimmt nur bestätigte Staffelpacks. Jede Folge wird pro Tracker höchstens einmal übernommen.'
      : 'Je Tracker übernimmt der Checker zuerst bestätigte Staffelpacks, danach bestätigte Einzelfolgen, die noch fehlen. Jede Folge wird pro Tracker höchstens einmal übernommen.';
    $('qui-search-auto-rule').textContent = priority;
    const summary = [];
    if (enabled) {
      summary.push(autoImportJobLabels[auto.status] || 'Status wird geprüft');
      if (auto.category) summary.push(`Kategorie: ${auto.category}`);
      summary.push(`Tags: ${Array.isArray(auto.tags) && auto.tags.length ? auto.tags.join(', ') : 'Keine'}`);
      if (auto.status !== 'armed') {
        summary.push(`${batchNumber(auto.current)} / ${batchNumber(auto.total)} Kandidaten · ${batchNumber(auto.added)} übernommen · ${batchNumber(auto.already_exists)} bereits vorhanden · ${batchNumber(auto.skipped)} ausgelassen · ${batchNumber(auto.failed)} fehlgeschlagen`);
        if (batchNumber(auto.needs_review)) summary.push(`${batchNumber(auto.needs_review)} Import${batchNumber(auto.needs_review) === 1 ? '' : 's'} prüfen`);
      }
      if (auto.status === 'running' && auto.bytes_total > 0) summary.push(`Dateiprüfung: ${formatBytes(auto.bytes_done)} / ${formatBytes(auto.bytes_total)}`);
      if (auto.unresolved_trackers > 0) summary.push(`${batchNumber(auto.unresolved_trackers)} Tracker ohne eindeutigen Zielpfad – deren Treffer werden ausgelassen`);
      if (typeof auto.reason === 'string' && auto.reason) summary.push(auto.reason);
    } else if (view.loading) summary.push('Kategorien und Tags werden geladen …');
    else if (!allowed) {
      if (state.data?.config?.repair_enabled !== true) summary.push('Aktiviere die Schreibfunktionen in Settings und binde den Datenordner schreibbar ein.');
      else if (job.srrdb_action?.status === 'running') summary.push('Warte, bis die NFO-Prüfung abgeschlossen ist.');
      else if (job.stop_requested || !['running', 'completed'].includes(job.status) || job.movies?.some(movie => !job.running && movie.complete !== true)) summary.push('Diese Suche ist unvollständig. Es werden keine Treffer automatisch übernommen.');
      else if (torrentImportIsBlocked()) summary.push('Der Import ist gesperrt. Prüfe das Wiederherstellungsjournal.');
      else if (!manualImportSupported() || !libraryReady(job.library)) summary.push('Prüfe die Bibliothek und die Torrent-Verbindung in Settings.');
      else if (state.data?.scan?.running && state.data.scan.kind !== 'qui_search') summary.push('Warte, bis der laufende Vorgang beendet ist.');
      else summary.push('Für diese Suche liegen keine bestätigten Treffer mit gültiger Importfreigabe vor.');
    } else summary.push('Der Import startet erst nach vollständiger, erfolgreicher Suche und deiner Aktivierung.');
    $('qui-search-auto-state').textContent = summary.join(' · ');
    $('qui-search-auto-options').hidden = enabled || !!view.options;
    $('qui-search-auto-options').disabled = !allowed || view.loading || view.pending || view.uncertain;
    $('qui-search-auto-fields').hidden = enabled || !view.options;
    $('qui-search-auto-fields').disabled = !allowed || view.loading || view.pending || view.uncertain;
    $('qui-search-auto-enable').disabled = !allowed || !view.options || !$('qui-search-auto-category').value || view.pending || view.uncertain;
    $('qui-search-auto-enable').textContent = view.pending ? 'Aktivierung wird bestätigt …' : job.running ? 'Automatischen Import aktivieren' : 'Bestätigte Treffer automatisch hinzufügen';
    $('qui-search-auto-error').hidden = !view.error; $('qui-search-auto-error').textContent = view.error;
  }
  async function loadSearchAutoOptions() {
    const view = searchAutoView, job = quiSearchView.data;
    if (!quiSearchView.reviewing || !searchAutoAllowed(job) || view.pending || view.loading || !$('qui-search-dialog').open) return;
    const jobId = job.job_id, requestId = ++view.requestId;
    view.loading = true; view.error = ''; renderSearchAutoImport(job);
    try {
      const options = await api('/api/torrent-import/options');
      if (requestId !== view.requestId || quiSearchView.data?.job_id !== jobId || !quiSearchView.reviewing || !$('qui-search-dialog').open) return;
      if (!options?.import_preferences?.connection_id || !Array.isArray(options.categories) || !Array.isArray(options.tags)) throw new Error('Importoptionen sind unvollständig.');
      const choices = libraryImportTags(options, job.library);
      view.options = options;
      const category = $('qui-search-auto-category'); category.replaceChildren(new Option('Kategorie auswählen', ''));
      options.categories.filter(row => typeof row?.name === 'string' && row.name).forEach(row => category.append(new Option(row.name, row.name)));
      const saved = options.import_preferences.category; if (typeof saved === 'string' && options.categories.some(row => row?.name === saved)) category.value = saved;
      const tags = $('qui-search-auto-tags'); tags.replaceChildren();
      for (const tag of choices.tags) {
        const option = new Option(tag.name, tag.name, tag.selected, tag.selected);
        option.disabled = tag.locked;
        tags.append(option);
      }
      $('qui-search-auto-tags-hint').textContent = [choices.hint, 'Mehrere Tags mit Strg oder Cmd auswählen.'].filter(Boolean).join(' · ');
    } catch (error) { if (requestId === view.requestId) view.error = `Importoptionen konnten nicht geladen werden: ${errorText(error)}`; }
    finally { if (requestId === view.requestId) { view.loading = false; renderSearchAutoImport(quiSearchView.data); } }
  }
  async function enableSearchAutoImport() {
    const view = searchAutoView, job = quiSearchView.data;
    if (!quiSearchView.reviewing || !searchAutoAllowed(job) || view.pending || view.uncertain || !view.options || view.jobId !== job.job_id || !$('qui-search-dialog').open) return;
    const category = $('qui-search-auto-category').value;
    if (!category || !view.options.categories.some(row => row.name === category)) return;
    const tags = [...$('qui-search-auto-tags').options]
      .filter(option => option.disabled ? option.defaultSelected : option.selected).map(option => option.value);
    const jobId = job.job_id, requestId = ++view.requestId;
    view.pending = true; view.error = ''; renderSearchAutoImport(job);
    try {
      await api('/api/qui/search/auto-import', 'POST', { job_id: jobId, category, tags, connection_id: view.options.import_preferences.connection_id });
      await loadQuiSearchState(true); await refresh();
    } catch (error) {
      if (view.jobId === jobId) {
        view.uncertain = !error.status || error.status >= 500;
        view.error = view.uncertain ? 'Aktivierung konnte nicht sicher bestätigt werden. Status aktualisieren; der Auftrag wird nicht automatisch erneut gesendet.' : `Automatischer Import konnte nicht aktiviert werden: ${errorText(error)}`;
        await loadQuiSearchState(true);
      }
    } finally { if (view.jobId === jobId) { view.pending = false; renderSearchAutoImport(quiSearchView.reviewing ? quiSearchView.data : null); } }
  }
  function openQuiMapping(trigger) {
    if (!quiConfigured() || trackerChangesBlocked()) return;
    quiMappingView.trigger = trigger; quiMappingView.error = ''; $('qui-search-mapping-dialog').showModal(); loadQuiMapping();
  }
  async function loadQuiMapping() {
    const view = quiMappingView; if (view.loading || view.pending || trackerChangesBlocked()) return;
    const requestId = ++view.requestId; view.loading = true; view.error = ''; $('qui-search-mapping-error').hidden = true; $('qui-search-mapping-status').textContent = 'Such-Indexer und gespeicherte Zuordnungen werden geladen …'; updateQuiMappingControls();
    try {
      const data = await api('/api/qui/search/indexers'); if (requestId !== view.requestId || !$('qui-search-mapping-dialog').open) return;
      view.indexers = Array.isArray(data.indexers) ? data.indexers.filter(indexer => Number.isInteger(indexer?.id) && indexer.id > 0 && typeof indexer.name === 'string') : [];
      view.mappings = data.mappings && typeof data.mappings === 'object' && !Array.isArray(data.mappings) ? data.mappings : {}; view.drafts = Object.fromEntries(Object.entries(view.mappings).map(([id, values]) => [id, Array.isArray(values) ? values.filter(Number.isInteger) : []])); view.loaded = true;
      renderQuiMappingRows(); $('qui-search-mapping-status').textContent = 'Die Zuordnung bleibt lokal. Wähle nur Indexer, die tatsächlich zum jeweiligen Tracker gehören.';
    } catch (error) { if (requestId === view.requestId) { view.loaded = false; $('qui-search-mapping-error').textContent = `Indexer konnten nicht geladen werden: ${errorText(error)}`; $('qui-search-mapping-error').hidden = false; $('qui-search-mapping-status').textContent = ''; } }
    finally { if (requestId === view.requestId) { view.loading = false; updateQuiMappingControls(); } }
  }
  function renderQuiMappingRows() {
    const view = quiMappingView, list = $('qui-search-mapping-list'); list.replaceChildren();
    if (!activeTrackers().length) list.append(el('p', 'small muted', 'Nach einem Bibliotheksscan können vorhandene Tracker zugeordnet werden.'));
    activeTrackers().forEach(tracker => {
      const row = el('details', 'qui-search-mapping-row'), summary = el('summary'), note = el('small'); summary.append(document.createTextNode(String(trackerName(tracker))), note); row.append(summary); row.open = selectedIds().includes(tracker.id);
      const options = el('div', 'qui-search-mapping-options'), assigned = new Set(view.drafts[tracker.id] || []);
      const catalog = view.indexers.slice(); assigned.forEach(id => { if (!catalog.some(indexer => indexer.id === id)) catalog.push({ id, name: `Nicht mehr verfügbarer Indexer #${id}`, enabled: false }); });
      const updateNote = () => { note.textContent = `${(view.drafts[tracker.id] || []).length} Such-Indexer zugeordnet`; }; updateNote();
      catalog.forEach(indexer => {
        const label = el('label', indexer.enabled === false ? 'inactive' : ''), input = el('input'); input.type = 'checkbox'; input.checked = assigned.has(indexer.id); input.dataset.mappingTracker = tracker.id; input.dataset.mappingIndexer = String(indexer.id);
        input.addEventListener('change', () => { const values = new Set(view.drafts[tracker.id] || []); if (input.checked) values.add(indexer.id); else values.delete(indexer.id); view.drafts[tracker.id] = [...values]; updateNote(); $('qui-search-mapping-status').textContent = 'Ungespeicherte Zuordnungen.'; }); label.append(input, el('span', '', indexer.name + (indexer.enabled === false ? ' · deaktiviert / nicht verfügbar' : ''))); options.append(label);
      });
      if (!catalog.length) options.append(el('p', 'small muted', 'In Qui sind keine Such-Indexer verfügbar.')); row.append(options); list.append(row);
    });
  }
  async function saveQuiMapping() {
    const view = quiMappingView; if (!view.loaded || view.loading || view.pending || trackerChangesBlocked()) return;
    view.pending = true; state.pending = true; $('qui-search-mapping-error').hidden = true; render();
    try {
      const mappings = Object.fromEntries(Object.entries(view.drafts).filter(([, ids]) => Array.isArray(ids) && ids.length).map(([id, ids]) => [id, [...new Set(ids)]]));
      await api('/api/qui/search/mappings', 'POST', { mappings }); view.drafts = mappings; view.mappings = structuredClone(mappings);
      $('qui-search-mapping-status').textContent = 'Zuordnung gespeichert. Künftige Suchen verwenden sie automatisch.';
      quiSearchView.preview = null;
      if ($('qui-search-dialog').open && quiSearchView.selectionLocked) {
        quiSearchView.setupNeeded = !quiSearchView.selection.trackerIds.every(id => mappings[id]?.length);
        quiSearchView.error = quiSearchView.setupNeeded ? 'Für mindestens einen ursprünglich ausgewählten Tracker fehlt noch die Such-Zuordnung.' : '';
        if (!quiSearchView.setupNeeded) $('qui-search-mapping-dialog').close();
      }
    }
    catch (error) { $('qui-search-mapping-error').textContent = `Zuordnung konnte nicht gespeichert werden: ${errorText(error)}`; $('qui-search-mapping-error').hidden = false; }
    finally { view.pending = false; state.pending = false; render(); }
  }
  function openSearchCandidateImport(movie, candidate, jobId, trigger) {
    if (candidate?.import_available !== true || !torrentImportAvailable(movie.movie_id, quiSearchView.data?.library) || quiSearchView.data?.running || quiSearchView.data?.job_id !== jobId) return;
    const freshMovie = quiSearchView.data.movies?.find(row => row.movie_id === movie.movie_id);
    const fresh = freshMovie?.candidates?.find(row => row.id === candidate.id && row.import_available === true);
    if (!fresh || (quiSearchView.data.library === 'sonarr' && candidateVerification(fresh).status !== 'matched') || candidateVerification(fresh).status === 'mismatch' || ['added', 'already_exists', 'needs_review'].includes(fresh.auto_import?.status)) return;
    const packLabel = candidateVerification(fresh).packLabel;
    const title = packLabel && freshMovie.pack_title || freshMovie.title;
    openTorrentImport({ id: freshMovie.movie_id, title }, trigger, { job_id: jobId,
      candidate_id: fresh.id, packLabel, title: fresh.title, indexer_name: fresh.indexer_name }, quiSearchView.data.library);
  }
  function torrentImportIsRunning() { return Boolean(state.data?.scan?.running && ['import_plan', 'import_apply', 'import_recover'].includes(state.data.scan.kind)); }
  function torrentImportIsBlocked() { return repairIsBlocked() || state.data?.torrent_import?.blocked === true; }
  function pendingImportForMovie(movieId, library = 'radarr') {
    if (!Number.isInteger(movieId) || movieId <= 0) return null;
    const pending = state.data?.torrent_import?.pending_imports;
    return Array.isArray(pending) ? pending.find(item => item && item.movie_id === movieId && (item.library || 'radarr') === library) || null : null;
  }
  function importReviewMessage(pending, fallback) {
    const reason = typeof pending?.reason === 'string' && pending.reason.trim() ? pending.reason : typeof fallback === 'string' && fallback.trim() ? fallback : 'Prüfe den vorhandenen Torrent im Client, bevor du diese Datei erneut importierst.';
    return `Import prüfen: ${reason}`;
  }
  function importRecoveryEligible(pending) {
    return typeof pending?.id === 'string' && /^[a-f0-9]{32}$/.test(pending.id) && ['import_recheck', 'import_verify_final', 'import_start', 'import_cleanup'].includes(pending.phase);
  }
  function importRecoveryAvailable(pending) {
    return importRecoveryEligible(pending) && !trackerChangesBlocked() && !torrentImportIsBlocked() && state.data?.config?.repair_enabled === true && libraryReady(pending.library);
  }
  async function recoverHistoryImport(historyId, journalId) {
    const item = historyView.detailItem, pending = pendingImportForMovie(item?.movie_id, item?.library);
    if (!$('history-detail-dialog').open || item?.kind !== 'import' || item.id !== historyId || pending?.id !== journalId || !importRecoveryAvailable(pending)) return;
    importRecoveryView.historyId = historyId; importRecoveryView.journalId = journalId; importRecoveryView.movieId = item.movie_id;
    importRecoveryView.pending = true; importRecoveryView.error = ''; importRecoveryView.message = '';
    state.pending = true; render();
    try {
      await api('/api/torrent-import/recover', 'POST', { journal_id: journalId });
      state.scanGeneration += 1;
      state.data.scan = { running: true, library: item.library, kind: 'import_recover', movie_id: item.movie_id, phase: 'import_verify_final', current: 0, total: 0, detail: 'Vorhandenen Torrent und alle Dateien erneut prüfen.', cancel_requested: false, cancellable: true };
      state.data.torrent_import = { ...state.data.torrent_import, plan: null, result: null, error: null };
      importRecoveryView.message = 'Die erneute Prüfung wurde gestartet. Das Ergebnis wird als neuer History-Eintrag gespeichert.';
      await refresh();
    } catch (error) {
      importRecoveryView.error = `Erneute Prüfung konnte nicht bestätigt werden: ${errorText(error)} Der Auftrag wird nicht automatisch erneut gesendet.`;
      await refresh();
    } finally { state.pending = false; importRecoveryView.pending = false; render(); }
  }
  function manualImportSupported() { return state.data?.config?.manual_import_supported !== false; }
  function importTargetLabel(source) {
    if (source?.torrent_backend === 'qbit') return 'qBittorrent direkt';
    if (source?.torrent_backend === 'qui') return Number.isInteger(source.qui_instance_id) && source.qui_instance_id > 0 ? `Qui · Instanz ${source.qui_instance_id}` : 'Qui';
    return null;
  }
  function torrentImportAvailable(movieId = null, library = 'radarr') { return manualImportSupported() && !trackerChangesBlocked() && !torrentImportIsBlocked() && !pendingImportForMovie(movieId, library) && state.data?.config?.repair_enabled === true && libraryReady(library); }
  function openTorrentImport(movie, trigger, sourceCandidate = null, library = 'radarr') {
    if (!torrentImportAvailable(movie.id, library)) return;
    importView.sourceCandidate = sourceCandidate;
    importView.context = { library, movie_id: movie.id, series_scope: movie.series_scope, title: String(movie.title || 'Film') };
    importView.choosing = true; importView.error = ''; importView.validationError = false; importView.trigger = trigger; importView.options = null;
    importView.preferenceNote = ''; importView.pathNote = ''; invalidateImportPath(); importView.pathManual = false;
    $('torrent-import-form').reset(); $('torrent-import-file').value = ''; $('torrent-import-save-path').value = '';
    $('torrent-import-category').replaceChildren(new Option('Keine', '')); $('torrent-import-tags').replaceChildren();
    $('torrent-import-tag-rule').hidden = true;
    renderTorrentImport(); $('torrent-import-dialog').showModal(); loadTorrentImportOptions();
  }
  async function loadTorrentImportOptions() {
    const requestId = ++importView.requestId;
    importView.loading = true; importView.error = ''; renderTorrentImport();
    try {
      await importPreferenceQueue;
      if (requestId !== importView.requestId) return;
      const options = await api('/api/torrent-import/options');
      if (requestId !== importView.requestId) return;
      const choices = libraryImportTags(options, importView.context.library);
      importView.options = {
        torrent_backend: options.torrent_backend, qui_instance_id: options.qui_instance_id,
        connection_id: options.import_preferences?.connection_id, torrent_root: options.torrent_root,
        categories: Array.isArray(options.categories) ? options.categories.filter(item => item && typeof item.name === 'string' && item.name) : []
      };
      const select = $('torrent-import-category'); select.replaceChildren(new Option('Keine', ''));
      importView.options.categories.forEach(category => select.append(new Option(category.name, category.name)));
      const saved = typeof options.import_preferences?.category === 'string' ? options.import_preferences.category : '';
      select.value = importView.options.categories.some(category => category.name === saved) ? saved : '';
      importView.preferenceNote = saved && !select.value ? `Die gespeicherte Kategorie „${saved}“ ist nicht mehr verfügbar. Wähle eine andere Kategorie.` : saved ? 'Gespeicherte Kategorie übernommen.' : 'Deine Auswahl wird für diese Torrent-Verbindung gespeichert.';
      resolveImportPath();
      const tags = $('torrent-import-tags'); tags.replaceChildren();
      $('torrent-import-tag-rule').textContent = choices.hint;
      $('torrent-import-tag-rule').hidden = !choices.hint;
      choices.tags.forEach(tag => {
        const label = el('label', 'torrent-import-tag'), checkbox = el('input');
        checkbox.type = 'checkbox';
        checkbox.value = tag.name;
        checkbox.checked = tag.selected;
        if (tag.locked) checkbox.dataset.locked = 'true';
        label.append(checkbox, el('span', '', tag.name)); tags.append(label);
      });
      if (!choices.tags.length) tags.append(el('p', 'small muted', 'Keine Tags in qBittorrent vorhanden.'));
      $('torrent-import-save-path').placeholder = typeof options.torrent_root === 'string' && options.torrent_root ? `${options.torrent_root.replace(/\/$/, '')}/…` : '/data/torrents/…';
    } catch (error) {
      if (requestId === importView.requestId) { importView.options = null; importView.error = `Kategorien und Tags konnten nicht geladen werden: ${errorText(error)}`; }
    } finally { if (requestId === importView.requestId) { importView.loading = false; renderTorrentImport(); } }
  }
  function selectedImportCategory() { return importView.options?.categories.find(category => category.name === $('torrent-import-category').value); }
  function usableImportPath(raw) {
    if (typeof raw !== 'string' || !raw.trim() || /[\u0000-\u001f\u007f]/.test(raw)) return '';
    const normalize = value => String(value || '').trim().replace(/\\/g, '/').replace(/\/+$/, '');
    const path = normalize(raw), root = normalize(importView.options?.torrent_root);
    const absolute = value => value.startsWith('/') || /^[a-z]:\//i.test(value);
    if (!root || !absolute(path) || !absolute(root) || path.split('/').some(part => part === '.' || part === '..')) return '';
    const windows = /^[a-z]:\//i.test(root) || root.startsWith('//');
    if (!windows && raw.includes('\\')) return '';
    const actual = windows ? path.toLowerCase() : path, base = windows ? root.toLowerCase() : root;
    return actual === base || actual.startsWith(`${base}/`) ? raw.trim() : '';
  }
  function importCategoryPath() { return usableImportPath(selectedImportCategory()?.save_path); }
  function validImportTorrentFile() {
    const file = $('torrent-import-file').files?.[0];
    return file && /\.torrent$/i.test(file.name) && file.size > 0 && file.size <= 16 * 1024 * 1024 ? file : null;
  }
  function invalidateImportPath() { importView.pathRequestId += 1; importView.pathLoading = false; }
  async function resolveImportPath() {
    invalidateImportPath(); importView.pathManual = false;
    const pathRequestId = importView.pathRequestId, requestId = importView.requestId;
    const category = selectedImportCategory(), path = importCategoryPath();
    $('torrent-import-save-path').value = path;
    importView.pathNote = path ? 'Aktueller Speicherpfad aus der Kategorie übernommen. Du kannst ihn für diesen Import ändern.' : category ? 'Die Kategorie meldet keinen verwendbaren absoluten Pfad im Torrent-Ordner. Trage den Speicherpfad für diesen Import ein.' : 'Wähle eine Kategorie mit Speicherpfad oder trage den Pfad für diesen Import ein.';
    const candidate = importView.sourceCandidate, file = validImportTorrentFile();
    const connectionId = importView.options?.connection_id;
    if (!category || importView.options?.torrent_backend !== 'qui' || !connectionId || (!candidate && !file)) {
      if (category && !path && importView.options?.torrent_backend === 'qui') importView.pathNote = $('torrent-import-file').files?.length ? 'Wähle eine nicht leere .torrent-Datei mit maximal 16 MiB oder trage den Speicherpfad selbst ein.' : 'Wähle eine Torrent-Datei, um den Tracker-Ordner aus Qui zu übernehmen, oder trage den Pfad selbst ein.';
      renderTorrentImport(); return;
    }
    const categoryName = category.name;
    const current = () => pathRequestId === importView.pathRequestId && requestId === importView.requestId && importView.options?.connection_id === connectionId && $('torrent-import-category').value === categoryName && importView.sourceCandidate === candidate && (candidate || $('torrent-import-file').files?.[0] === file) && $('torrent-import-dialog').open;
    importView.pathLoading = true;
    importView.pathNote = 'Speicherpfad aus Kategorie und Qui-Tracker-Einstellung wird gelesen …'; renderTorrentImport();
    try {
      let body;
      if (candidate) body = { category: categoryName, connection_id: connectionId, job_id: candidate.job_id, candidate_id: candidate.candidate_id };
      else { body = new FormData(); body.append('category', categoryName); body.append('connection_id', connectionId); body.append('torrent', file); }
      const result = await api('/api/torrent-import/path', 'POST', body);
      if (!current()) return;
      if (result.connection_id !== connectionId || result.category !== categoryName || !['category', 'qui_tracker', 'none'].includes(result.source)) throw new Error('Die Pfadantwort passt nicht mehr zu dieser Auswahl.');
      const proposed = usableImportPath(result.save_path);
      if ((result.source === 'none' && result.save_path !== '') || (result.source !== 'none' && !proposed)) throw new Error('Kein verwendbarer Speicherpfad innerhalb des Torrent-Ordners gemeldet.');
      $('torrent-import-save-path').value = result.source === 'none' ? '' : proposed;
      importView.pathNote = typeof result.message === 'string' && result.message ? result.message : result.source === 'none' ? 'Kein eindeutiger Speicherpfad gefunden. Trage den Pfad für diesen Import ein.' : 'Speicherpfad übernommen. Du kannst ihn für diesen Import ändern.';
    } catch (error) {
      if (current()) { $('torrent-import-save-path').value = ''; importView.pathNote = `Speicherpfad konnte nicht übernommen werden: ${errorText(error)} Du kannst ihn manuell eintragen.`; }
    } finally { if (current()) { importView.pathLoading = false; renderTorrentImport(); } }
  }
  function saveImportCategory() {
    if (!torrentImportAvailable(importView.context?.movie_id, importView.context?.library) || importView.loading || !importView.options) return;
    resolveImportPath();
    const category = $('torrent-import-category').value, connectionId = importView.options.connection_id;
    const requestId = importView.requestId, version = ++importView.preferenceVersion;
    if (typeof connectionId !== 'string' || !connectionId) {
      importView.preferenceNote = 'Kategorie konnte nicht gespeichert werden. Kategorien und Tags erneut laden.';
      renderTorrentImport(); return;
    }
    importView.preferenceNote = 'Kategorie wird gespeichert …'; renderTorrentImport();
    importPreferenceQueue = importPreferenceQueue.then(async () => {
      let note;
      try {
        await api('/api/torrent-import/preferences', 'PUT', { category, connection_id: connectionId });
        note = category ? 'Kategorie gespeichert. Der Speicherpfad wird je Import aus Kategorie oder Qui-Tracker-Einstellung gelesen.' : 'Keine Kategorie gespeichert. Der Speicherpfad bleibt beim nächsten Import leer.';
      } catch (error) { note = `Kategorie konnte nicht gespeichert werden: ${errorText(error)}`; }
      if (requestId === importView.requestId && version === importView.preferenceVersion) {
        importView.preferenceNote = note; renderTorrentImport();
      }
    });
  }
  function reviewTorrentImport() {
    invalidateImportPath();
    importView.sourceCandidate = null; importView.requestId += 1; importView.loading = false; importView.context = null; importView.choosing = false; importView.error = ''; importView.trigger = $('torrent-import-review');
    renderTorrentImport(); $('torrent-import-dialog').showModal();
  }
  function importScopeChanged(plan) {
    const scope = importView.context?.series_scope;
    return !!(scope && plan && (plan.library !== 'sonarr' || !sameSeriesScope(plan.series_scope, scope)));
  }
  function renderTorrentImport() {
    const data = state.data?.torrent_import || {}, scan = state.data?.scan || {};
    const running = torrentImportIsRunning(), locked = torrentImportIsBlocked();
    const hidePrevious = importView.choosing || importView.pending === 'import_plan';
    const plan = hidePrevious ? null : data.plan, result = hidePrevious || importView.pending === 'import_apply' ? null : data.result;
    const movieId = plan?.movie_id || result?.movie_id || importView.context?.movie_id;
    const library = plan?.library || result?.library || importView.context?.library || 'radarr';
    const review = pendingImportForMovie(movieId, library), available = torrentImportAvailable(movieId, library);
    const backendError = importScopeChanged(plan) ? 'Der Importplan gehört zu einer anderen Auswahl. Bitte die Torrent-Datei erneut prüfen.'
      : (!hidePrevious || locked) && typeof data.error === 'string' ? data.error : '';
    const repairError = repairIsBlocked() && typeof state.data?.repair?.error === 'string' ? state.data.repair.error : '';
    const recoveryWarnings = [data.blocked === true ? data.recovery_warnings : [], repairIsBlocked() ? state.data.repair.recovery_warnings : []]
      .flatMap(warnings => Array.isArray(warnings) ? warnings.filter(message => typeof message === 'string' && message.trim()) : []);
    const error = [...new Set([importView.error, review ? importReviewMessage(review) : '', backendError, repairError, ...recoveryWarnings].filter(Boolean))].join(' ');
    const awaitingConfirmation = data.plan && !data.result && !data.error && !pendingImportForMovie(data.plan.movie_id, data.plan.library) && !repairPlanExpired(data.plan);
    $('torrent-import-summary').hidden = !running && !locked && !awaitingConfirmation && !importView.pending;
    $('torrent-import-summary-text').textContent = locked ? 'Torrent-Import gesperrt: Sicherung prüfen.' : running || importView.pending ? 'Torrent-Import läuft.' : data.error ? 'Torrent-Import konnte nicht abgeschlossen werden.' : data.result ? 'Ergebnis des Torrent-Imports verfügbar.' : 'Torrent-Importplan bereit – prüfen und bestätigen.';
    const candidate = importView.sourceCandidate;
    $('torrent-import-file-field').hidden = !!candidate; $('torrent-import-file').required = !candidate;
    $('torrent-import-candidate').hidden = !candidate || !!plan || !!result;
    const candidateLabel = candidate?.packLabel || 'Gewählter Treffer';
    $('torrent-import-candidate').textContent = candidate ? `${candidateLabel}: ${candidate.title || 'Torrent'} · Such-Indexer: ${candidate.indexer_name || 'Nicht gemeldet'}` : '';
    const scope = plan?.series_scope || importView.context?.series_scope;
    const sourceText = candidate
      ? 'Die Torrent-Datei des Kandidaten wird über den konfigurierten Prowlarr-/Jackett-Zugang geladen und gegen deine Dateien geprüft. Wähle Kategorie, Tags und Zielpfad.'
      : scope ? 'Wähle eine .torrent-Datei für ' + (scope.season === undefined ? 'die Serie' : 'diese Staffel') + '. Der Checker ordnet die enthaltenen Folgen automatisch zu und prüft jede Videodatei.'
        : 'Wähle die Torrent-Datei und den Speicherpfad in qBittorrent.';
    $('torrent-import-intro').textContent = sourceText + ' Deine Bestätigung legt die geprüften Hardlinks an und übernimmt den Torrent zunächst gestoppt. Nach der qBittorrent-Datenprüfung startet er automatisch ab 99 %, wenn alle Videodateien vollständig sind. Fehlende NFOs und Untertitel darf er nachladen.';
    $('torrent-import-plan-start').textContent = candidate ? 'Treffer laden & Plan prüfen' : 'Datei hochladen & Plan prüfen';
    $('torrent-import-title').textContent = String(plan?.title || result?.title || importView.context?.title || '.torrent importieren');
    $('torrent-import-error').hidden = !error; $('torrent-import-error').textContent = error;
    const status = running ? scan.cancel_requested ? 'Import wird abgebrochen …' : `${phaseLabel(scan.phase)}${scan.detail ? ` · ${scan.detail}` : ''}` : importView.pending ? 'Anfrage wird gestartet …' : !manualImportSupported() ? 'Diese Torrent-Verbindung unterstützt den geprüften .torrent-Import derzeit nicht.' : importView.loading ? usingQuiBackend() ? 'Kategorien und Tags werden über Qui geladen …' : 'Kategorien und Tags aus qBittorrent werden geladen …' : locked ? 'Import gesperrt: Sicherung prüfen.' : state.data?.config?.repair_enabled !== true ? 'Torrent-Import deaktiviert. Er benötigt REPAIR_ENABLED=true und /data mit Schreibzugriff.' : !plan && !result && ['cancelled', 'canceled'].includes(scan.phase) && ['import_plan', 'import_apply'].includes(scan.kind) ? 'Import abgebrochen.' : '';
    $('torrent-import-status').hidden = !status; $('torrent-import-status').textContent = status;
    const targetLabel = importTargetLabel(plan) || (!plan && !result ? importTargetLabel(importView.options) || importTargetLabel(state.data?.config) : null);
    $('torrent-import-connection').textContent = targetLabel ? `Torrent-Verbindung: ${targetLabel}` : '';
    $('torrent-import-connection').hidden = !targetLabel || !!plan || !!result;
    $('torrent-import-form').hidden = !importView.context || !!plan || !!result || running || !!importView.pending;
    const formBlocked = !available || importView.loading;
    $('torrent-import-form').querySelectorAll('input,select').forEach(input => { input.disabled = formBlocked || input.dataset.locked === 'true'; });
    $('torrent-import-plan-start').disabled = formBlocked || !importView.options || importView.pathLoading;
    $('torrent-import-options-retry').hidden = importView.loading || !!importView.options;
    $('torrent-import-options-retry').disabled = !available;
    const category = selectedImportCategory();
    $('torrent-import-category-note').textContent = importView.preferenceNote;
    $('torrent-import-path-note').textContent = importView.pathNote || 'Der Speicherpfad wird aus der Kategorie oder der Qui-Tracker-Einstellung übernommen. Manuelle Änderungen gelten nur für diesen Import.';
    $('torrent-import-use-category-path').disabled = formBlocked || importView.pathLoading || !category || (!importCategoryPath() && !(importView.options?.torrent_backend === 'qui' && (candidate || validImportTorrentFile())));
    $('torrent-import-plan').hidden = !plan;
    const signature = JSON.stringify([plan, result]);
    if (signature !== importView.signature) {
      importView.signature = signature;
      const files = $('torrent-import-files'), metadata = $('torrent-import-plan-options'); files.replaceChildren(); metadata.replaceChildren();
      if (plan) {
        $('torrent-import-source').textContent = String(plan.torrent_name || 'Torrent');
        const target = importTargetLabel(plan); if (target) addDetail(metadata, 'Torrent-Verbindung', target);
        addDetail(metadata, 'Speicherpfad in qBittorrent', plan.save_path);
        addDetail(metadata, 'Kategorie', plan.category || 'Keine');
        addDetail(metadata, 'Tags', Array.isArray(plan.tags) && plan.tags.length ? plan.tags.join(', ') : 'Keine');
        addDetail(metadata, 'Nach der Datenprüfung', 'Automatischer Start ab 99 % bei vollständigen Videodateien. Fehlende NFOs und Untertitel werden nachgeladen.');
        if (Array.isArray(plan.tracker_domains) && plan.tracker_domains.length) addDetail(metadata, 'Tracker', plan.tracker_domains.join(', '));
        const kinds = { video: library === 'sonarr' ? 'Episodendatei' : 'Filmdatei', subtitle: 'Untertitel', nfo: 'NFO-Datei' };
        (Array.isArray(plan.files) ? plan.files : []).forEach(file => {
          const item = el('li', 'repair-file'), heading = el('div', 'repair-file-heading'), paths = el('dl');
          heading.append(el('strong', '', kinds[file.kind] || 'Datei'), el('span', 'repair-file-action', file.action === 'already_linked' ? 'Bereits verknüpft' : 'Hardlink anlegen'));
          paths.append(el('dt', '', 'Quelle · ' + libraryName(library)), el('dd', '', file.source || '—'), el('dt', '', 'Ziel · qBittorrent'), el('dd', '', file.target || '—'));
          item.append(heading, paths); files.append(item);
        });
        (Array.isArray(plan.missing_files) ? plan.missing_files : []).forEach(file => {
          const item = el('li', 'repair-file'), heading = el('div', 'repair-file-heading');
          heading.append(el('strong', '', file.kind === 'subtitle' ? 'Fehlender Untertitel' : 'Fehlende NFO-Datei'), el('span', 'repair-file-action', 'Nach dem Start nachladen'));
          item.append(heading, el('p', '', file.relative_path || 'Begleitdatei')); files.append(item);
        });
        const warnings = Array.isArray(plan.warnings) ? plan.warnings : [], warningList = $('torrent-import-warnings');
        warningList.replaceChildren(); warningList.hidden = !warnings.length;
        warnings.forEach(warning => warningList.append(el('li', '', typeof warning === 'string' ? warning : warning?.message || 'Hinweis im Importplan.')));
      }
      const node = $('torrent-import-result'); node.replaceChildren();
      if (result) {
        const started = result.verified === true && result.started === true && result.stopped === false;
        node.append(el('strong', '', result.verified === true ? result.complete === false ? 'Videodateien vollständig geprüft' : 'Torrent vollständig geprüft' : 'Importergebnis'));
        const counts = [];
        if (Number.isInteger(result.linked_count)) counts.push(`${result.linked_count} ${result.linked_count === 1 ? 'Hardlink angelegt' : 'Hardlinks angelegt'}`);
        if (Number.isInteger(result.already_linked_count) && result.already_linked_count > 0) counts.push(`${result.already_linked_count} bereits verknüpft`);
        if (counts.length) node.append(el('p', '', counts.join(' · ')));
        node.append(el('p', 'torrent-import-stopped', started ? 'Automatisch in qBittorrent gestartet.' : result.stopped === true ? 'In qBittorrent gestoppt. Du kannst den Torrent dort später selbst starten.' : 'Prüfe den Torrent-Status in qBittorrent.'));
        const details = el('dl', 'torrent-import-plan-options');
        if (typeof result.progress === 'number' && Number.isFinite(result.progress) && result.progress >= 0 && result.progress <= 1) addDetail(details, 'Zuletzt bestätigter Fortschritt', `${new Intl.NumberFormat('de-DE', { maximumFractionDigits: 2 }).format(Math.floor(result.progress * 10000) / 100)} %`);
        if (Number.isInteger(result.missing_nfo_count) && result.missing_nfo_count > 0) addDetail(details, 'Noch fehlende NFOs', String(result.missing_nfo_count));
        if (Number.isInteger(result.missing_subtitle_count) && result.missing_subtitle_count > 0) addDetail(details, 'Noch fehlende Untertitel', String(result.missing_subtitle_count));
        const target = importTargetLabel(result); if (target) addDetail(details, 'Torrent-Verbindung', target);
        if (result.save_path) addDetail(details, 'Speicherpfad', result.save_path);
        addDetail(details, 'Kategorie', result.category || 'Keine');
        addDetail(details, 'Tags', Array.isArray(result.tags) && result.tags.length ? result.tags.join(', ') : 'Keine'); node.append(details);
        if (typeof result.message === 'string' && result.message) node.append(el('p', '', result.message));
      }
    }
    const expired = repairPlanExpired(plan);
    $('torrent-import-expiry').textContent = expired ? 'Dieser Importplan ist abgelaufen. Starte die Planung an der Datei erneut.' : plan?.expires_at ? `Plan gültig bis ${formatDate(plan.expires_at)}.` : '';
    $('torrent-import-result').hidden = !result;
    $('torrent-import-confirm').hidden = !plan || !!result;
    $('torrent-import-confirm').disabled = !available || expired || !plan?.id || importScopeChanged(plan);
    $('torrent-import-confirm').dataset.planId = plan?.id || '';
    $('torrent-import-cancel').hidden = !running;
    $('torrent-import-cancel').disabled = state.pending || !!scan.cancel_requested || scan.cancellable === false;
    $('torrent-import-cancel').textContent = scan.cancellable === false ? 'Wird abgeschlossen …' : scan.cancel_requested ? 'Wird beendet …' : 'Vorgang abbrechen';
  }
  async function requestTorrentImport(kind, body, movieId, planPath = '/api/torrent-import/plan') {
    const library = kind === 'import_plan' ? importView.context?.library : state.data?.torrent_import?.plan?.library;
    if (!torrentImportAvailable(movieId, library)) return;
    invalidateImportPath();
    state.pending = true; importView.pending = kind; importView.choosing = false; importView.error = ''; importView.validationError = false; render();
    try {
      await api(kind === 'import_plan' ? planPath : '/api/torrent-import/apply', 'POST', body);
      state.scanGeneration += 1;
      state.data.scan = { running: true, library, kind, movie_id: movieId, phase: kind, current: 0, total: 0, detail: 'Vorgang wird gestartet.', cancel_requested: false, cancellable: true };
      state.data.torrent_import = { ...state.data.torrent_import, plan: null, result: null, error: null };
      await refresh();
    } catch (error) {
      importView.error = `${kind === 'import_plan' ? 'Importplan konnte nicht erstellt werden' : 'Torrent konnte nicht übernommen werden'}: ${errorText(error)}`;
      if (kind === 'import_plan') importView.choosing = true;
    } finally { state.pending = false; importView.pending = ''; render(); }
  }
  function startTorrentImportPlan(event) {
    event.preventDefault();
    if (!torrentImportAvailable(importView.context?.movie_id, importView.context?.library) || !importView.context || !importView.options || importView.loading || importView.pathLoading) return;
    const file = $('torrent-import-file').files?.[0], savePath = $('torrent-import-save-path').value.trim();
    if (!importView.sourceCandidate && (!file || !/\.torrent$/i.test(file.name) || !file.size || file.size > 16 * 1024 * 1024)) {
      importView.error = 'Wähle eine nicht leere .torrent-Datei mit maximal 16 MiB.'; importView.validationError = true; renderTorrentImport(); return;
    }
    if (!savePath) { importView.error = 'Trage den Speicherpfad für diesen Import ausdrücklich ein.'; importView.validationError = true; renderTorrentImport(); $('torrent-import-save-path').focus(); return; }
    if (importView.sourceCandidate) return requestTorrentImport('import_plan', { job_id: importView.sourceCandidate.job_id, candidate_id: importView.sourceCandidate.candidate_id, save_path: savePath, category: $('torrent-import-category').value, tags: [...$('torrent-import-tags').querySelectorAll('input:checked')].map(input => input.value) }, importView.context.movie_id, '/api/qui/search/import');
    const body = new FormData();
    if (importView.context.library === 'sonarr') body.append('library', 'sonarr');
    if (importView.context.series_scope) body.append('series_scope', JSON.stringify(importView.context.series_scope));
    else body.append('movie_id', String(importView.context.movie_id));
    body.append('category', $('torrent-import-category').value);
    body.append('tags', JSON.stringify([...$('torrent-import-tags').querySelectorAll('input:checked')].map(input => input.value)));
    body.append('save_path', savePath); body.append('torrent', file);
    return requestTorrentImport('import_plan', body, importView.context.movie_id);
  }
  function applyTorrentImport() {
    const plan = state.data?.torrent_import?.plan;
    if (!plan?.id || $('torrent-import-confirm').dataset.planId !== plan.id || repairPlanExpired(plan) || importScopeChanged(plan)) {
      importView.error = 'Der Importplan ist nicht mehr gültig. Prüfe einen neuen Plan für die Datei.'; renderTorrentImport(); return;
    }
    return requestTorrentImport('import_apply', { plan_id: plan.id }, plan.movie_id);
  }
  function phaseLabel(phase) {
    if (phase === 'automation_search') return 'Cross-Seed-Suche mit Qui';
    if (phase === 'automation_repair') return 'Hardlink-Reparatur';
    if (phase === 'cross_repair_plan') return 'Cross-Seeds auf fehlende Dateien prüfen';
    if (phase === 'cross_repair_apply') return 'Cross-Seeds reparieren und neu prüfen';
    if (phase === 'tags') return 'qBittorrent-Tags abgleichen';
    if (phase === 'release_sources') return 'Torrent-Dateien prüfen';
    if (phase === 'release_preview') return 'Releases vergleichen';
    if (phase === 'release_apply') return 'Release ersetzen';
    if (phase === 'seedvault') return 'SeedVault';
    if (phase === 'nfo_repair_plan') return 'NFOs aus Torrents prüfen';
    if (phase === 'nfo_repair_apply') return 'NFOs in der Bibliothek verlinken';
    if (phase === 'nfo_plan') return 'Fehlende NFOs prüfen';
    if (phase === 'nfo_apply') return 'NFOs verlinken und Torrents erneut prüfen';
    if (phase === 'sonarr') return 'Sonarr-Bibliothek laden';
    if (phase === 'episodes') return 'Episodendateien prüfen';
    if (phase === 'qui_verify') return 'Cross-Seed-Inhalt prüfen';
    if (phase === 'qui_auto_import') return 'Bestätigte Cross-Seeds importieren';
    if (phase === 'qui_search') return 'Gezielte Cross-Seed-Suche';
    if (phase === 'qui_search_prepare') return 'Suchumfang vorbereiten';
    if (phase === 'qui_scan') return 'Cross-Seed mit Qui';
    if (phase === 'qui_batch') return 'Cross-Seed-Warteschlange';
    if (phase === 'qui_batch_preview') return 'Qui-Warteschlange vorbereiten';
    if (phase === 'qui_preview') return 'Qui-Verbindung und Einstellungen prüfen';
    const importPhases = { import_plan: 'Torrent-Import prüfen', import_apply: 'Torrent übernehmen', import_recover: 'Vorhandenen Torrent erneut prüfen', import_recovery_wait: 'Auf qBittorrent-Prüfung warten', import_recovery_verify: 'Vorhandenen Torrent und alle Dateien erneut prüfen', import_prepare: 'Torrent-Dateien vorbereiten', import_verify: 'Torrent-Inhalte prüfen', import_verify_final: 'Vorhandenen Torrent und alle Dateien prüfen', import_link: 'Torrent-Hardlinks anlegen', import_commit: 'Hardlinks anlegen', import_add: 'Torrent gestoppt übernehmen', import_recheck: 'Torrent in qBittorrent prüfen', import_start: 'Geprüften Torrent starten', import_cleanup: 'Torrent-Import abschließen', import_rollback: 'Import zurücksetzen' };
    if (importPhases[phase]) return importPhases[phase];
    if (phase === 'repair_plan') return 'Hardlink-Plan prüfen';
    if (phase === 'repair_apply') return 'Hardlinks herstellen';
    if (phase === 'repair_prepare') return 'Hardlinks vorbereiten';
    if (phase === 'repair_verify') return 'Dateien und Verknüpfungen prüfen';
    if (phase === 'repair_commit') return 'Hardlinks einsetzen';
    if (phase === 'repair_cleanup') return 'Reparatur abschließen';
    if (phase === 'repair_rollback') return 'Vorherige Dateien wiederherstellen';
    const known = { connect: 'Verbindungen prüfen', connecting: 'Verbindungen prüfen', connection: 'Verbindungen prüfen', radarr: 'Radarr-Bibliothek laden', qbittorrent: 'Torrents laden', qbit: 'Torrents laden', trackers: 'Tracker zuordnen', scanning: 'Dateien abgleichen', scan: 'Dateien abgleichen', files: 'Dateien prüfen', movies: 'Filmdateien prüfen', indexing: 'Dateien erfassen', matching: 'Verbindungen abgleichen', hash: 'SHA-256-Prüfung', hashing: 'SHA-256-Tiefenscan', sha256: 'SHA-256-Tiefenscan', deep: 'SHA-256-Tiefenscan', completed: 'Scan abgeschlossen', complete: 'Scan abgeschlossen', done: 'Scan abgeschlossen', cancelled: 'Scan abgebrochen', canceled: 'Scan abgebrochen', error: 'Scan fehlgeschlagen', idle: 'Bereit' };
    return known[phase] || (phase ? String(phase) : 'Scan läuft');
  }
  function updateMovieScanActions() {
    const scan = state.data?.scan || {};
    const blocked = trackerChangesBlocked() || state.data?.config?.configured === false;
    $('movie-grid').querySelectorAll('.movie-release-button').forEach(button => { button.disabled = blocked; });
    $('movie-grid').querySelectorAll('.movie-qui-button').forEach(button => {
      button.disabled = !quiSearchAvailable() || !selectedIds().length; button.textContent = 'Cross-seed Prüfung';
      const hint = $(button.getAttribute('aria-describedby')); if (hint) { hint.hidden = quiConfigured() && selectedIds().length > 0; hint.textContent = !selectedIds().length ? 'Wähle zuerst die Such-Tracker auf der Tracker-Seite aus.' : 'Qui und Instanz in Settings einrichten.'; }
    });
    $('movie-grid').querySelectorAll('.movie-sha-button').forEach(button => {
      const movieId = Number(button.dataset.movieId);
      const starting = state.pendingScan?.deep && state.pendingScan.library === 'radarr' && state.pendingScan.movie_id === movieId;
      const active = scan.running && scan.kind === 'scan' && scan.deep !== false && scan.library !== 'sonarr' && scan.movie_id === movieId;
      button.disabled = Boolean(blocked);
      button.textContent = active ? 'Wird geprüft …' : starting ? 'Wird gestartet …' : 'SHA-Scan starten';
      button.setAttribute('aria-busy', String(Boolean(active || starting)));
    });
    const repairEnabled = state.data?.config?.repair_enabled === true;
    const repairBlocked = repairIsBlocked();
    $('movie-grid').querySelectorAll('.movie-repair-button').forEach(button => {
      const active = scan.running && scan.library !== 'sonarr' && scan.movie_id === Number(button.dataset.movieId) && ['repair_plan', 'repair_apply'].includes(scan.kind);
      button.disabled = Boolean(blocked || repairBlocked || !repairEnabled);
      button.textContent = active ? scan.kind === 'repair_apply' ? 'Wird verknüpft …' : 'Plan wird geprüft …' : 'Hardlink herstellen';
      button.setAttribute('aria-busy', String(Boolean(active)));
      const hint = $(button.getAttribute('aria-describedby'));
      if (hint) { hint.hidden = repairEnabled && !repairBlocked; hint.textContent = repairBlocked ? 'Reparatur gesperrt: Sicherung prüfen' : 'Hardlink-Reparatur deaktiviert'; }
    });
    $('movie-grid').querySelectorAll('.movie-import-button').forEach(button => {
      const movieId = Number(button.dataset.movieId), review = pendingImportForMovie(movieId);
      const active = torrentImportIsRunning() && scan.library !== 'sonarr' && scan.movie_id === movieId;
      button.disabled = Boolean(blocked || torrentImportIsBlocked() || review || !repairEnabled || !manualImportSupported());
      button.textContent = active ? scan.kind === 'import_apply' ? 'Wird importiert …' : 'Import wird geprüft …' : review ? 'Import prüfen' : '.torrent importieren';
      button.setAttribute('aria-busy', String(Boolean(active)));
      const hint = $(button.getAttribute('aria-describedby'));
      if (hint) { hint.hidden = !review && repairEnabled && !torrentImportIsBlocked() && manualImportSupported(); hint.textContent = review ? importReviewMessage(review) : !manualImportSupported() ? 'Diese Torrent-Verbindung unterstützt den geprüften .torrent-Import derzeit nicht.' : torrentImportIsBlocked() ? 'Import gesperrt: Sicherung prüfen' : 'Torrent-Import deaktiviert'; }
    });
    if ($('movie-details-dialog').open) updateMovieReview();
  }
  function renderScan() {
    renderNfo();
    releaseView.render();
    const scan = state.data?.scan || {};
    const running = Boolean(scan.running);
    const enabled = libraryReady(currentLibrary()) && !state.pending && !running && quiSearchView.data?.running !== true;
    $('scan-fast').disabled = !enabled; $('scan-deep').disabled = !enabled;
    libraryTags.controls(enabled);
    $('cross-repair-open').disabled = !libraryReady(currentLibrary());
    document.querySelectorAll('.single-scan-button').forEach(updateSingleScanButton);
    updateMovieScanActions();
    seriesView.updateActions();
    $('scan-panel').hidden = !running || (scan.kind === 'seedvault' && state.page === 'seedvault');
    let prefix = scan.library === 'sonarr' ? 'Sonarr · ' : '';
    if (scan.scheduled_instance) {
      const rows = state.data.instances?.[scan.library] || [];
      const target = rows.find(row => row.id === scan.scheduled_instance);
      prefix = 'Automatik · ' + libraryName(scan.library) + ' · ' + (rows.length > 1 && target ? target.name + ' · ' : '');
    }
    $('scan-phase').textContent = prefix + (scan.cancel_requested ? 'Scan wird abgebrochen …' : phaseLabel(scan.phase));
    if (running && scan.library === 'sonarr' && scan.series_scope) $('scan-phase').textContent += ' · ' + (scan.movie_title || seriesScopeTitle(scan.series_scope));
    if (running && ['nfo_plan', 'nfo_apply'].includes(scan.kind)) {
      const nfo = state.data.nfo;
      $('scan-phase').textContent += ' · ' + (nfo?.series_id == null ? 'Alle Serien' : nfo.series_title || 'Serie ' + nfo.series_id);
    }
    if (running && ['nfo_repair_plan', 'nfo_repair_apply'].includes(scan.kind) && state.data.nfo_repair?.title) $('scan-phase').textContent += ' · ' + state.data.nfo_repair.title;
    $('scan-cancel').disabled = !!scan.cancel_requested || state.pending || scan.cancellable === false;
    $('scan-cancel').hidden = ['qui_scan', 'qui_preview', 'qui_batch', 'qui_batch_preview', 'qui_search', 'qui_search_prepare'].includes(scan.kind);
    $('scan-cancel').textContent = scan.cancellable === false ? 'Wird abgeschlossen …' : scan.cancel_requested ? 'Wird beendet …' : 'Abbrechen';
    $('scan-detail').textContent = scan.detail || 'Dateien werden geprüft.';
    const searchPhase = sonarrSearchProgress(scan);
    const total = Number((searchPhase || scan).total) || 0, current = Number((searchPhase || scan).current) || 0;
    const bytesTotal = Number(scan.bytes_total) || 0, bytesDone = Number(scan.bytes_done) || 0;
    if (['hash', 'hashing', 'sha256', 'deep', 'import_verify', 'qui_verify', 'qui_auto_import'].includes(scan.phase)) {
      if (bytesTotal > 0) { $('scan-progress').max = bytesTotal; $('scan-progress').value = Math.max(0, Math.min(bytesDone, bytesTotal)); }
      else $('scan-progress').removeAttribute('value');
    }
    else if (total > 0) { $('scan-progress').max = total; $('scan-progress').value = Math.max(0, Math.min(current, total)); }
    else if (bytesTotal > 0) { $('scan-progress').max = bytesTotal; $('scan-progress').value = Math.max(0, Math.min(bytesDone, bytesTotal)); }
    else $('scan-progress').removeAttribute('value');
    const countText = searchPhase?.text || (total > 0 ? `${current.toLocaleString('de-DE')} / ${total.toLocaleString('de-DE')}` : '');
    $('scan-count').textContent = [countText, bytesTotal > 0 ? `${formatBytes(bytesDone)} / ${formatBytes(bytesTotal)}` : ''].filter(Boolean).join(' · ');
    const snapshot = state.page === 'sonarr' ? state.data?.sonarr_snapshot : state.data?.snapshot;
    const time = formatDate(snapshot?.scanned_at);
    let last = time ? `Letzte Auswertung: ${time}` : 'Noch kein Scan vorhanden.';
    if (snapshot && state.page === 'sonarr') {
      const episodes = Array.isArray(snapshot.movies) ? snapshot.movies.reduce((n, file) => n + (file.episodes?.length || 0), 0) : 0;
      const number = value => (Number(value) || 0).toLocaleString('de-DE');
      last += ' · ' + number(snapshot.series_count) + (snapshot.series_count === 1 ? ' Serie' : ' Serien');
      last += ' · ' + number(episodes) + (episodes === 1 ? ' Folge gescannt' : ' Folgen gescannt');
      last += ' · ' + number(snapshot.excluded_no_file) + ' ohne Datei';
    } else if (snapshot) {
      const movieCount = count => `${count.toLocaleString('de-DE')} ${count === 1 ? 'Film' : 'Filme'}`;
      if (Array.isArray(snapshot.movies)) last += ` · ${movieCount(snapshot.movies.length)} gescannt`;
      if (Number.isSafeInteger(snapshot.library_count) && snapshot.library_count >= 0) last += ` · ${movieCount(snapshot.library_count)} in Radarr`;
      if (Number.isSafeInteger(snapshot.excluded_no_file) && snapshot.excluded_no_file >= 0) last += ` · ${movieCount(snapshot.excluded_no_file)} ohne Filmdatei`;
    }
    if (running && snapshot) last += ' · Vorheriges Ergebnis bleibt während des Scans sichtbar.';
    if (!running && ['cancelled', 'canceled'].includes(scan.phase)) last += ' · Letzter Scan abgebrochen.';
    $('last-scan').textContent = last;
    let announcement = '';
    if (running) announcement = $('scan-phase').textContent;
    else if (state.wasRunning) {
      if (['release_preview', 'release_apply'].includes(state.lastRunningKind)) announcement = 'Release-Vorgang beendet.';
      else if (['cross_repair_plan', 'cross_repair_apply'].includes(state.lastRunningKind)) announcement = 'Cross-Seed-Prüfung beendet.';
      else if (['qui_scan', 'qui_batch', 'qui_batch_preview', 'qui_search', 'qui_search_prepare'].includes(state.lastRunningKind)) announcement = 'Qui-Vorgang beendet. Details stehen in History.';
      else if (scan.error) announcement = 'Scan fehlgeschlagen. Die letzte Auswertung bleibt sichtbar.';
      else announcement = ['cancelled', 'canceled'].includes(scan.phase) ? 'Scan abgebrochen.' : 'Scan beendet. Ergebnisse aktualisiert.';
    }
    if (announcement && announcement !== state.lastAnnouncement) { $('scan-announcement').textContent = announcement; state.lastAnnouncement = announcement; }
    state.wasRunning = running;
    if (running) state.lastRunningKind = scan.kind || '';
  }
  const pageNames = { movies: 'Radarr', sonarr: 'Sonarr', seedvault: 'SeedVault', trackers: 'Tracker', history: 'History', settings: 'Settings' };
  const pageDescriptions = { movies: 'Filme mit fehlenden oder ungeprüften Hardlinks.', sonarr: 'Serien mit fehlenden oder ungeprüften Hardlinks.', seedvault: 'Torrents aus deinen Kategorien und Tags mit Radarr und Sonarr abgleichen.', trackers: 'Auswahl, Namen und Adressen an einem Ort.', history: 'Gespeicherte Scans, SHA-Prüfungen, Reparaturen und Importe.', settings: 'Verbindungen und Ordner direkt im Checker verwalten.' };
  function setupBackToTop() {
    const button = $('back-to-top');
    const ring = $('scroll-progress');
    const root = document.documentElement;
    function update() {
      const distance = root.scrollHeight - root.clientHeight;
      const offset = window.scrollY;
      button.hidden = distance <= 0 || offset < Math.min(56, distance / 3);
      if (!button.hidden) {
        ring.setAttribute('stroke-dashoffset', String(100 * (1 - Math.min(1, offset / distance))));
      }
    }
    button.addEventListener('click', () => {
      $('page-heading').focus({ preventScroll: true });
      const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      window.scrollTo({ top: 0, behavior: reduceMotion ? 'instant' : 'smooth' });
    });
    window.addEventListener('scroll', update, { passive: true });
    window.addEventListener('resize', update);
    // Filtering and loading more covers also change the scroll range.
    if ('ResizeObserver' in window) new ResizeObserver(update).observe(document.body);
    update();
  }
  function navigatePage(page, focus = false) {
    const previousLibrary = currentLibrary();
    state.page = Object.prototype.hasOwnProperty.call(pageNames, page) ? page : 'movies';
    document.querySelectorAll('[data-page]').forEach(section => { section.hidden = section.dataset.page !== state.page; });
    document.querySelectorAll('[data-page-link]').forEach(link => { if (link.dataset.pageLink === state.page) link.setAttribute('aria-current', 'page'); else link.removeAttribute('aria-current'); });
    $('page-heading').textContent = pageNames[state.page]; $('page-description').textContent = pageDescriptions[state.page];
    $('page-description').hidden = state.page === 'settings';
    const library = ['movies', 'sonarr'].includes(state.page);
    document.querySelector('.scan-actions').hidden = !library; $('last-scan').hidden = !library;
    $('sv-header-info').hidden = $('sv-actions').hidden = state.page !== 'seedvault';
    $('library-hint').hidden = !library;
    $('library-hint').textContent = state.page === 'sonarr' ? 'Seriencover öffnen die Staffelübersicht.' : 'Filmcover öffnen den Film direkt in Radarr';
    document.title = `${pageNames[state.page]} · SeedPatrol`;
    if (state.data) { renderInstances(); renderConnections(); renderSeries(); renderScan(); renderQuiBatch(); renderQuiSearch(); }
    if (previousLibrary !== currentLibrary() && (state.data || state.loading)) refresh();
    if (focus) $('page-heading').focus({ preventScroll: true });
    if (state.page === 'history') loadHistory();
    if (state.page === 'settings' && !settingsView.loaded && !settingsView.loading) loadSettings();
    seedVault.navigate();
    automation.refresh();
  }
  function returnFocus(trigger) {
    if (trigger?.isConnected && !trigger.disabled && trigger.getClientRects().length) trigger.focus({ preventScroll: true });
    else $(state.page === 'movies' ? 'movie-search' : state.page === 'sonarr' ? 'series-search' : 'page-heading').focus({ preventScroll: true });
  }
  const historyKinds = { scan: 'Scan', sha: 'SHA-Prüfung', repair: 'Hardlink-Reparatur', release: 'Release-Wechsel', import: 'Torrent-Import', qui: 'Qui · Cross-Seed', seedvault: 'SeedVault', tags: 'Tags abgleichen' };
  const historyStatuses = { success: 'Abgeschlossen', error: 'Fehlgeschlagen', cancelled: 'Abgebrochen' };
  async function loadHistory() {
    const requestId = ++historyView.requestId;
    historyView.loading = true; updateHistoryControls();
    try {
      const query = new URLSearchParams({ limit: String(historyView.limit), offset: String(historyView.offset) });
      if (historyView.library) query.set('library', historyView.library);
      if (historyView.kind) query.set('kind', historyView.kind);
      const data = await api(`/api/history?${query}`);
      if (requestId !== historyView.requestId) return;
      historyView.items = Array.isArray(data.items) ? data.items : []; historyView.total = Math.max(0, Number(data.total) || 0);
      $('history-error').hidden = true; renderHistory();
    } catch (error) {
      if (requestId === historyView.requestId) { $('history-error').textContent = `History konnte nicht geladen werden: ${errorText(error)}`; $('history-error').hidden = false; }
    } finally { if (requestId === historyView.requestId) { historyView.loading = false; updateHistoryControls(); } }
  }
  function updateHistoryControls() {
    const blocked = historyView.loading || historyView.pending;
    $('history-clear').disabled = blocked || historyView.total === 0;
    $('history-prev').disabled = blocked || historyView.offset === 0;
    $('history-next').disabled = blocked || historyView.offset + historyView.limit >= historyView.total;
    $('history-kind').disabled = historyView.pending;
    $('history-library').disabled = historyView.pending;
    $('history-delete-confirm').disabled = historyView.pending; $('history-delete-cancel').disabled = historyView.pending;
    $('history-list').querySelectorAll('[data-history-delete]').forEach(button => { button.disabled = historyView.pending; });
  }
  function renderHistory() {
    const signature = JSON.stringify([historyView.items, historyView.total, historyView.offset, historyView.kind, historyView.library]);
    if (signature === historyView.signature) return;
    historyView.signature = signature;
    const list = $('history-list'); list.replaceChildren();
    historyView.items.forEach(item => {
      const row = el('article', 'history-row'); row.dataset.historyId = String(item.id);
      const icon = el('span', `history-icon ${item.status}`, { scan: '↻', sha: '◇', repair: '↔', release: '⇆', import: '⇣', qui: '⇄', seedvault: '▤', tags: '⟐' }[item.kind] || '•'); icon.setAttribute('aria-hidden', 'true');
      const copy = el('div', 'history-copy'); copy.append(el('h3', '', item.movie_title || item.title || 'Vorgang'));
      const meta = el('p', 'history-meta'); meta.append(el('span', '', libraryName(item.library)), el('span', '', historyKinds[item.kind] || 'Vorgang'), el('span', `history-status ${item.status}`, historyStatuses[item.status] || 'Ergebnis'));
      copy.append(meta); if (item.summary) copy.append(el('p', 'history-description', item.summary));
      const actions = el('div', 'history-row-actions'), time = el('time', '', formatDate(item.created_at) || 'Zeitpunkt nicht verfügbar');
      if (typeof item.created_at === 'string') time.dateTime = item.created_at;
      const detailLabel = item.kind === 'qui' ? 'Ergebnisse ansehen' : 'Details';
      const details = el('button', 'button secondary compact', detailLabel); details.type = 'button'; details.setAttribute('aria-label', `${detailLabel}: ${item.movie_title || item.title || 'Vorgang'}`); details.setAttribute('aria-haspopup', 'dialog'); details.addEventListener('click', () => openHistoryDetails(item, details));
      const remove = el('button', 'button quiet compact', 'Löschen'); remove.type = 'button'; remove.dataset.historyDelete = String(item.id); remove.setAttribute('aria-label', `History-Eintrag löschen: ${item.movie_title || item.title || 'Vorgang'}`); remove.addEventListener('click', () => askDeleteHistory(item, remove));
      actions.append(time, details, remove); row.append(icon, copy, actions); list.append(row);
    });
    $('history-empty').hidden = historyView.items.length > 0;
    $('history-empty').textContent = historyView.kind ? 'Keine gespeicherten Vorgänge dieses Typs.' : 'Noch keine gespeicherten Vorgänge.';
    $('history-count').textContent = `${historyView.total.toLocaleString('de-DE')} ${historyView.total === 1 ? 'Vorgang' : 'Vorgänge'}`;
    $('history-page').textContent = historyView.total ? `${historyView.offset + 1}–${Math.min(historyView.offset + historyView.items.length, historyView.total)} von ${historyView.total}` : '';
    updateHistoryControls();
  }
  function openHistoryDetails(item, trigger) {
    historyView.detailTrigger = trigger; historyView.detailItem = item; historyView.detailRequestId += 1; historyView.detailLoading = false;
    historyView.detailResultsSignature = ''; historyView.detailLoadedId = null; historyView.importRecoverySignature = '';
    $('history-detail-status').textContent = ''; $('history-detail-error').hidden = true; $('history-detail-retry').hidden = true;
    $('history-detail-results').replaceChildren(); $('history-detail-results').hidden = item.kind !== 'qui';
    renderHistoryDetails(item); $('history-detail-dialog').showModal();
    if (item.kind === 'qui') loadHistoryDetails();
  }
  function renderHistoryDetails(item) {
    $('history-detail-title').textContent = item.movie_title || item.title || 'Vorgang'; $('history-detail-summary').textContent = item.summary || '';
    const details = $('history-detail-content'); details.replaceChildren();
    addDetail(details, 'Bibliothek', libraryName(item.library));
    addDetail(details, 'Vorgang', historyKinds[item.kind] || item.kind); addDetail(details, 'Status', historyStatuses[item.status] || item.status);
    if (typeof item.details?.error === 'string' && item.details.error) addDetail(details, 'Fehlergrund', item.details.error);
    else if (item.status === 'error' && ['scan', 'sha', 'repair', 'import'].includes(item.kind)) addDetail(details, 'Fehlergrund', 'Für diesen Eintrag wurde kein Fehlergrund gespeichert.');
    if (item.created_at) addDetail(details, 'Zeitpunkt', formatDate(item.created_at));
    if (item.title && item.title !== item.movie_title) addDetail(details, 'Bezeichnung', item.title);
    if (item.kind === 'release' && item.details?.backup_id) addDetail(details, 'Sicherung unter DATA_ROOT', item.details.backup_id);
    const names = { stage: 'Schritt', scope: 'Umfang', deep: 'SHA-Tiefenscan', complete: 'Vollständig', verified: 'Verifiziert', stopped: 'Torrent gestoppt', started: 'Torrent gestartet', recovered: 'Import erneut geprüft', already_started: 'Bereits gestartet', missing_nfo_count: 'Noch fehlende NFOs', missing_subtitle_count: 'Noch fehlende Untertitel', blocked: 'Weitere Schreibvorgänge gesperrt', movie_blocked: 'Nur dieser Film benötigt Importprüfung', movie_count: 'Geprüfte Filme', library_count: 'Filme in der Bibliothek', excluded_no_file: 'Ohne Filmdatei ausgelassen', warning_count: 'Hinweise', file_count: 'Dateien', tracker_count: 'Tracker', linked_count: 'Hardlinks hergestellt', already_linked_count: 'Bereits verknüpft', removed_count: 'Entfernte Dateien', bytes_done: 'Geprüfte Daten', bytes_total: 'Datenumfang', duration_seconds: 'Dauer', run_id: 'Qui-Auftrag', directory_id: 'Qui-Verzeichnis-ID', instance_id: 'Qui-Instanz-ID', matches_found: 'Qui-Treffer', torrents_added: 'In Qui hinzugefügt', files_found: 'Dateien gefunden', files_skipped: 'Dateien übersprungen' };
    const values = { preview: 'Vorschau', apply: 'Ausführung', recovery: item.kind === 'seedvault' ? 'Übernahme fortsetzen' : 'Wiederaufnahme', scan: 'Scan', library: 'Gesamte Bibliothek', movie: 'Ein Film' };
    if (item.library === 'sonarr') {
      Object.assign(names, { movie_blocked: 'Für diese Datei ist eine Importprüfung nötig', movie_count: 'Geprüfte Dateien', library_count: 'Folgen in der Bibliothek', excluded_no_file: 'Ohne Datei ausgelassen', series_count: 'Serien', episode_count: 'Folgen' });
      values.movie = 'Eine Episodendatei';
      values.series = 'Serie oder Staffel';
    }
    if (item.details && typeof item.details === 'object') Object.entries(names).forEach(([key, name]) => {
      const value = item.details[key]; if (value === undefined || value === null || typeof value === 'object') return;
      const text = typeof value === 'boolean' ? value ? 'Ja' : 'Nein' : key.startsWith('bytes_') ? formatBytes(value) : key === 'duration_seconds' && typeof value === 'number' ? `${value.toLocaleString('de-DE', { maximumFractionDigits: 1 })} s` : values[value] || String(value);
      addDetail(details, name, text);
    });
    renderHistoryImportRecovery(item);
    seedVault.historyDetails(item, details);
  }
  function renderHistoryImportRecovery(item) {
    let section = $('history-import-recovery');
    if (!section) { section = el('section', 'history-import-recovery'); section.id = 'history-import-recovery'; $('history-detail-content').after(section); }
    const pending = item.kind === 'import' ? pendingImportForMovie(item.movie_id, item.library) : null;
    const ownRequest = item.kind === 'import' && item.id === importRecoveryView.historyId && item.movie_id === importRecoveryView.movieId && (!pending || pending.id === importRecoveryView.journalId);
    const running = item.kind === 'import' && state.data?.scan?.running && state.data.scan.kind === 'import_recover' && state.data.scan.movie_id === item.movie_id && (state.data.scan.library || 'radarr') === (item.library || 'radarr');
    const restoreButton = section.contains(document.activeElement) && document.activeElement?.id === 'history-import-recover';
    section.replaceChildren(); section.hidden = !pending && !running && !(ownRequest && (importRecoveryView.pending || importRecoveryView.error));
    if (section.hidden) { if (restoreButton) $('history-detail-close').focus({ preventScroll: true }); return; }
    section.append(el('h3', '', item.library === 'sonarr' ? 'Offener Import für diese Datei' : 'Offener Import für diesen Film'));
    if (typeof pending?.reason === 'string' && pending.reason) section.append(el('p', 'small', pending.reason));
    section.append(el('p', 'small muted', 'Der vorhandene Torrent und alle Dateien werden erneut geprüft. Erst bei 100 % vollständigen Daten darf er starten. Es wird kein Torrent erneut hinzugefügt. Der frühere History-Eintrag bleibt erhalten.'));
    if (pending && importRecoveryEligible(pending)) {
      const button = el('button', 'button secondary', ownRequest && importRecoveryView.pending ? 'Prüfung wird gestartet …' : running ? 'Import wird erneut geprüft …' : 'Import erneut prüfen & starten');
      button.id = 'history-import-recover'; button.type = 'button'; button.disabled = !importRecoveryAvailable(pending);
      button.addEventListener('click', () => recoverHistoryImport(item.id, pending.id)); section.append(button);
      if (torrentImportIsBlocked()) section.append(el('p', 'small muted', 'Import gesperrt: Sicherung prüfen.'));
      else if (state.data?.config?.repair_enabled !== true) section.append(el('p', 'small muted', 'Aktiviere zuerst die Schreibfunktionen in Settings.'));
      else if (trackerChangesBlocked() && !running && !importRecoveryView.pending) section.append(el('p', 'small muted', 'Warte, bis der laufende Vorgang abgeschlossen ist.'));
    } else if (pending) section.append(el('p', 'small muted', 'Dieser Import kann hier nicht erneut gestartet werden. Prüfe den vorhandenen Torrent im Client.'));
    const message = running ? 'Die Prüfung läuft auf dem Server weiter, auch wenn du diesen Dialog oder den Checker schließt.' : ownRequest ? importRecoveryView.message : '';
    if (message) { const status = el('p', 'small muted', message); status.setAttribute('role', 'status'); section.append(status); }
    if (ownRequest && importRecoveryView.error) { const error = el('p', 'notice', importRecoveryView.error); error.setAttribute('role', 'alert'); section.append(error); }
    if (restoreButton) ($('history-import-recover') && !$('history-import-recover').disabled ? $('history-import-recover') : $('history-detail-close')).focus({ preventScroll: true });
  }
  function refreshOpenImportHistory() {
    const item = historyView.detailItem;
    if (item?.kind !== 'import' || !$('history-detail-dialog').open) return;
    const scan = state.data?.scan || {};
    const signature = JSON.stringify([item.id, pendingImportForMovie(item.movie_id, item.library), state.pending, scan.running, scan.kind, scan.movie_id, scan.library, torrentImportIsBlocked(), state.data?.config?.repair_enabled, libraryReady(item.library), importRecoveryView]);
    if (historyView.importRecoverySignature === signature) return;
    historyView.importRecoverySignature = signature; renderHistoryDetails(item);
  }
  async function loadHistoryDetails() {
    const item = historyView.detailItem;
    if (!item || item.kind !== 'qui' || historyView.detailLoading || !$('history-detail-dialog').open) return;
    const requestId = ++historyView.detailRequestId;
    historyView.detailLoadedId = null;
    historyView.detailLoading = true; $('history-detail-status').textContent = 'Gespeicherte Qui-Ergebnisse werden geladen …'; $('history-detail-error').hidden = true; $('history-detail-retry').hidden = true;
    const results = $('history-detail-results'); results.replaceChildren(); results.setAttribute('aria-busy', 'true');
    try {
      const data = await api(`/api/history/${encodeURIComponent(item.id)}`);
      if (requestId !== historyView.detailRequestId || !$('history-detail-dialog').open) return;
      if (data.id !== item.id || data.kind !== 'qui') throw new Error('Das Ergebnis konnte diesem History-Eintrag nicht zugeordnet werden.');
      historyView.detailItem = data;
      historyView.detailLoadedId = data.id;
      renderHistoryDetails(data); if (data.details?.qui_search_result) appendSearchHistoryResults(results, data.details.qui_search_result, data); else appendQuiResults(results, data.details?.qui_result, { legacy: true });
      $('history-detail-status').textContent = '';
    } catch (error) {
      if (requestId !== historyView.detailRequestId || !$('history-detail-dialog').open) return;
      $('history-detail-status').textContent = ''; $('history-detail-error').textContent = error.status === 404 ? 'Dieser History-Eintrag ist nicht mehr verfügbar. Er wurde möglicherweise gelöscht.' : `Ergebnisse konnten nicht geladen werden: ${errorText(error)}`;
      $('history-detail-error').hidden = false; $('history-detail-retry').hidden = false;
    } finally { if (requestId === historyView.detailRequestId) { historyView.detailLoading = false; results.setAttribute('aria-busy', 'false'); } }
  }
  function refreshOpenSearchHistory() {
    const item = historyView.detailItem;
    if (historyView.detailLoading || historyView.detailLoadedId !== item?.id || !$('history-detail-dialog').open || !item?.details?.qui_search_result) return;
    const context = searchHistoryContext(item);
    const signature = JSON.stringify([item.id, context, torrentImportAvailable(null, item.library), state.data?.torrent_import?.pending_imports]);
    if (historyView.detailResultsSignature === signature) return;
    historyView.detailResultsSignature = signature;
    const results = $('history-detail-results'), focusedId = results.contains(document.activeElement) ? document.activeElement.dataset.searchCandidate : null;
    const restoreNfoFocus = rememberNfoFocus(results);
    results.replaceChildren(); appendSearchHistoryResults(results, item.details.qui_search_result, item);
    restoreNfoFocus?.();
    if (focusedId) {
      const button = [...results.querySelectorAll('[data-search-candidate]')].find(row => row.dataset.searchCandidate === focusedId);
      if (button && !button.disabled) button.focus(); else $('history-detail-close').focus();
    }
  }
  function askDeleteHistory(item, trigger) {
    historyView.deleteTarget = item ? { id: item.id, title: item.movie_title || item.title || 'Vorgang' } : { all: true };
    historyView.deleteTrigger = trigger; $('history-delete-error').hidden = true;
    $('history-delete-title').textContent = item ? 'Diesen History-Eintrag löschen?' : 'Gesamte History löschen?';
    $('history-delete-description').textContent = `${item ? `„${historyView.deleteTarget.title}“ wird aus der History entfernt.` : 'Alle Einträge aus Radarr und Sonarr werden gelöscht, auch ausgefilterte Vorgänge.'} Dateien und Torrents bleiben erhalten.`;
    $('history-delete-confirm').textContent = item ? 'Eintrag löschen' : 'Gesamte History löschen'; $('history-delete-dialog').showModal();
  }
  async function deleteHistory() {
    if (historyView.pending || !historyView.deleteTarget) return;
    const target = historyView.deleteTarget; historyView.pending = true; updateHistoryControls();
    try {
      await api(target.all ? '/api/history' : `/api/history/${encodeURIComponent(target.id)}`, 'DELETE', {});
      historyView.offset = 0; await loadHistory(); $('history-delete-dialog').close();
      $('history-feedback').textContent = target.all ? 'History geleert.' : 'History-Eintrag gelöscht.';
    } catch (error) { $('history-delete-error').textContent = errorText(error); $('history-delete-error').hidden = false; }
    finally { historyView.pending = false; updateHistoryControls(); }
  }
  const settingFields = ['radarr_url', 'radarr_public_url', 'sonarr_url', 'sonarr_public_url', 'series_root', 'qbit_url', 'qbit_username', 'data_root', 'movie_root', 'torrent_root', 'qui_url'];
  const settingsTabs = [...document.querySelectorAll('#page-settings [role=tab]')];
  function showSettingsTab(tab) {
    for (const button of settingsTabs) {
      button.setAttribute('aria-selected', String(button === tab));
      button.tabIndex = button === tab ? 0 : -1;
      $(button.getAttribute('aria-controls')).hidden = button !== tab;
    }
    // Connections and paths share one draft. SeedVault and automation save separately.
    $('settings-form').hidden = $('settings-connections').hidden && $('settings-paths').hidden;
    document.querySelector('.system-panel').hidden = $('settings-form').hidden;
    $('sv-connection-hint').hidden = !settingsView.dirty;
    if (!$('settings-vault').hidden && state.page === 'settings') seedVault.navigate();
    automation.refresh();
  }
  settingsTabs.forEach((tab, index) => {
    tab.addEventListener('click', () => showSettingsTab(tab));
    tab.addEventListener('keydown', event => {
      const last = settingsTabs.length - 1;
      const next = { ArrowLeft: index ? index - 1 : last, ArrowRight: index === last ? 0 : index + 1, Home: 0, End: last }[event.key];
      if (!Number.isInteger(next)) return;
      event.preventDefault();
      settingsTabs[next].focus();
      showSettingsTab(settingsTabs[next]);
    });
  });
  const instanceRoots = { radarr: 'movie_root', sonarr: 'series_root' };
  function instanceKeyState(input, url, previous, stored, isNew = false) {
    const address = url.value.trim().replace(/\/+$/, '');
    const changed = Boolean(stored && address && address !== previous);
    input.required = isNew || changed;
    input.placeholder = changed ? 'Neue Adresse · Key erneut eingeben' : stored ? 'Gespeicherten Wert behalten' : 'API-Key eingeben';
  }
  function connectionEditor(service, saved, active = false) {
    const root = instanceRoots[service], title = libraryName(service);
    const row = el('div', 'connection-editor' + (active ? ' active-connection' : ''));
    row.setAttribute('role', 'group');
    row.setAttribute('aria-label', title + ' · ' + (saved.name || 'Neue Instanz'));
    if (saved.id) row.dataset.id = saved.id;
    const meta = el('div', 'service-inputs connection-meta');
    row.append(meta);
    const field = (parent, caption, key, type, placeholder, required = true) => {
      const label = el('label', '', caption), input = el('input');
      input.dataset.field = key;
      input.type = type;
      input.placeholder = placeholder;
      input.required = required;
      if (type === 'password') input.autocomplete = 'new-password';
      else input.value = saved[key] || '';
      label.append(input);
      parent.append(label);
      return input;
    };
    const name = field(meta, 'Instanzname', 'name', 'text', 'z. B. 4K oder Anime');
    name.maxLength = 48;
    const folder = field(meta, service === 'radarr' ? 'Filmordner' : 'Serienordner', root, 'text', $('setting-' + root).placeholder, service === 'radarr');
    if (active) {
      meta.append(el('span', 'active-connection-label', 'Aktive Instanz'));
      // The paths tab edits this same value. Keep the existing flat setting as the source for saving.
      const path = $('setting-' + root);
      folder.value = path.value;
      folder.addEventListener('input', () => { path.value = folder.value; });
      const label = () => { $(root + '-label').textContent = title + '-Ordner · ' + (name.value.trim() || 'Aktive Instanz'); };
      name.addEventListener('input', label);
      label();
      instanceTags.attach(row, $(service + '-active-tags'), saved, service);
      return row;
    }

    const fields = el('div', 'service-inputs');
    const url = field(fields, 'API-Adresse', service + '_url', 'url', $('setting-' + service + '_url').placeholder, !saved.id || service === 'radarr' || !!saved[service + '_url']);
    field(fields, service === 'radarr' ? 'Adresse für Film-Links' : 'Adresse für Serien-Links', service + '_public_url', 'url', 'Wie API-Adresse', false);
    const secret = service + '_api_key', stored = saved[secret + '_configured'];
    const password = field(fields, 'API-Key', secret, 'password', '');
    const updateRequirements = () => {
      instanceKeyState(password, url, saved[service + '_url'], stored, !saved.id);
      folder.required = service === 'radarr' || !!url.value.trim();
    };
    url.addEventListener('input', updateRequirements);
    updateRequirements();
    const remove = el('button', 'button secondary', 'Entfernen');
    remove.type = 'button';
    const hint = el('span', 'connection-removed');
    remove.addEventListener('click', () => {
      const add = $('add-' + service + '-instance');
      if (!saved.id) {
        row.remove();
        add.focus();
      } else {
        const removed = row.classList.toggle('pending-removal');
        hint.textContent = saved.name + ' wird beim Speichern entfernt.';
        remove.textContent = removed ? 'Rückgängig' : 'Entfernen';
        updateSettingsControls();
      }
      markSettingsChanged(add);
    });
    meta.append(hint, remove);
    row.append(fields);
    instanceTags.attach(row, row, saved, service);
    return row;
  }
  function fillConnections(data) {
    instanceTags.reset();
    for (const [service, root] of Object.entries(instanceRoots)) {
      const active = $(service + '-active-connection'), extra = $(service + '-extra-connections');
      const add = $('add-' + service + '-instance');
      const rows = data.instances?.[service] || [];
      const current = rows.find(row => row.id === data.active_instances?.[service]);
      active.replaceChildren();
      extra.replaceChildren();
      add.hidden = !current;
      if (!current) {
        $('setting-' + root).oninput = null;
        continue;
      }
      active.append(connectionEditor(service, current, true));
      for (const saved of rows) if (saved !== current) extra.append(connectionEditor(service, saved));
      const purpose = service === 'radarr' ? 'Filme' : 'Serien';
      $(service + '-purpose').textContent = rows.length > 1 ? purpose + ' · ' + rows.length + ' Instanzen' : purpose;
      $('setting-' + root).oninput = event => { active.querySelector('[data-field=' + root + ']').value = event.target.value; };
      add.onclick = () => {
        const row = connectionEditor(service, {});
        extra.append(row);
        markSettingsChanged(add);
        row.querySelector('input').focus();
      };
    }
    instanceTags.load();
  }
  function instanceDraft() {
    const result = {};
    for (const service of Object.keys(instanceRoots)) {
      const current = $(service + '-active-connection').firstElementChild;
      if (!current) return null;
      const name = current.querySelector('[data-field=name]').value.trim();
      result[service] = [{ id: current.dataset.id, name, ...instanceTags.read(current) }];
      for (const row of $(service + '-extra-connections').children) {
        if (row.classList.contains('pending-removal')) continue;
        const entry = Object.fromEntries([...row.querySelectorAll('input[data-field]')].map(input => [input.dataset.field, input.value]));
        Object.assign(entry, instanceTags.read(row));
        if (row.dataset.id) entry.id = row.dataset.id;
        if (service === 'radarr' && !entry.radarr_public_url.trim()) entry.radarr_public_url = entry.radarr_url;
        result[service].push(entry);
      }
    }
    return result;
  }
  function validSettings() {
    for (const service of Object.keys(instanceRoots)) {
      const names = new Set();
      for (const input of $('settings-' + service + '-fields').querySelectorAll('[data-field=name]:enabled')) {
        const name = input.value.trim().toLowerCase();
        input.setCustomValidity(!name ? 'Bitte einen Instanznamen eingeben.' : names.has(name) ? 'Dieser Instanzname ist bereits vergeben.' : '');
        names.add(name);
      }
    }
    const invalid = $('settings-form').querySelector('input:invalid, select:invalid');
    if (!invalid) return true;
    const panel = invalid.closest('[role=tabpanel]');
    showSettingsTab($(panel.getAttribute('aria-labelledby')));
    const service = invalid.closest('details');
    if (service) service.open = true;
    invalid.reportValidity();
    return false;
  }
  function normalizedQuiUrl() { return $('setting-qui_url').value.trim().replace(/\/+$/, ''); }
  function renderQuiInstances(selected = $('setting-qui_instance_id').value) {
    const select = $('setting-qui_instance_id'); select.replaceChildren(new Option('Instanz auswählen', ''));
    quiSettings.instances.forEach(instance => select.append(new Option(instance.name, String(instance.id))));
    if (selected && !quiSettings.instances.some(instance => String(instance.id) === String(selected))) select.append(new Option(`Gespeicherte Instanz #${selected}`, String(selected)));
    select.value = selected === null || selected === undefined ? '' : String(selected); renderQuiDirectories();
  }
  function renderQuiDirectories() {
    const list = $('qui-directories'); list.replaceChildren();
    const instanceId = Number($('setting-qui_instance_id').value);
    quiSettings.directories.filter(directory => !instanceId || directory.instance_id === instanceId).forEach(directory => {
      const item = el('li'); item.append(el('span', '', directory.path), el('small', '', directory.enabled ? 'In Qui aktiviert' : 'In Qui deaktiviert')); list.append(item);
    });
  }
  async function testQuiSettings() {
    if (!settingsView.loaded || settingsView.busy || state.pending || state.data?.scan?.running || !$('setting-qui_url').reportValidity() || !normalizedQuiUrl()) return;
    const requestId = ++quiSettings.requestId, draft = settingsDraft();
    settingsView.busy = true; quiSettings.loading = true; state.pending = true; $('qui-test-error').hidden = true; $('qui-test-status').textContent = 'Qui-Verbindung, Instanzen und Verzeichnisse werden geprüft …'; render();
    try {
      const data = await api('/api/qui/test', 'POST', draft);
      if (requestId !== quiSettings.requestId) return;
      quiSettings.instances = Array.isArray(data.instances) ? data.instances.filter(item => item && Number.isInteger(item.id) && item.id > 0 && typeof item.name === 'string') : [];
      quiSettings.directories = Array.isArray(data.directories) ? data.directories.filter(item => item && typeof item.path === 'string') : [];
      quiSettings.sourceUrl = normalizedQuiUrl(); renderQuiInstances();
      $('qui-test-status').textContent = `${typeof data.message === 'string' ? data.message : data.ok ? 'Qui ist erreichbar.' : 'Qui-Verbindung konnte nicht bestätigt werden.'} Der Entwurf wurde nicht gespeichert.`;
      if (data.ok === false) { $('qui-test-error').textContent = 'Prüfe die Qui-Verbindung und Einstellungen vor dem Speichern.'; $('qui-test-error').hidden = false; }
    } catch (error) { if (requestId === quiSettings.requestId) { $('qui-test-error').textContent = `Qui konnte nicht geprüft werden: ${errorText(error)}`; $('qui-test-error').hidden = false; $('qui-test-status').textContent = ''; } }
    finally { quiSettings.loading = false; settingsView.busy = false; state.pending = false; render(); }
  }
  function fillSettings(data) {
    const values = data.settings || {};
    settingFields.forEach(key => { $(`setting-${key}`).value = typeof values[key] === 'string' ? values[key] : ''; });
    fillConnections(data);
    const quiBackend = values.torrent_backend === 'qui';
    $('setting-torrent_backend').value = quiBackend ? 'qui' : 'qbit';
    $('setting-repair_enabled').checked = values.repair_enabled === true;
    quiSettings.keyConfigured = data.secrets?.qui_api_key_configured === true;
    if (quiSettings.sourceUrl !== normalizedQuiUrl()) { quiSettings.instances = []; quiSettings.directories = []; }
    quiSettings.sourceUrl = normalizedQuiUrl();
    renderQuiInstances(Number.isInteger(values.qui_instance_id) ? values.qui_instance_id : null);
    $('qui-test-error').hidden = true;
    $('qui-test-status').textContent = '';
    for (const service of ['radarr', 'sonarr', 'qbit', 'qui']) {
      const isQbit = service === 'qbit';
      const key = service + (isQbit ? '_password' : '_api_key');
      const stored = Boolean(data.secrets?.[key + '_configured']);
      const clear = $('setting-clear_' + key);
      clear.checked = false;
      clear.closest('label').hidden = !stored;
      const input = $('setting-' + key);
      input.value = '';
      input.placeholder = stored ? 'Gespeicherten Wert behalten' : (isQbit ? 'Passwort eingeben' : 'API-Key eingeben');
      $(service + '-secret-state').textContent = stored ? (isQbit ? 'Passwort hinterlegt' : 'API-Key hinterlegt') : '';

      // Describe saved configuration only. A successful connection needs an explicit test.
      const address = values[service + '_url'];
      if (service in instanceRoots) {
        const url = $('setting-' + service + '_url');
        input.required = false;
        url.oninput = data.instances ? () => instanceKeyState(input, url, address, stored) : null;
      }
      const host = $(service + '-host');
      host.textContent = address && URL.canParse(address) ? new URL(address).host : '';
      const required = service === 'radarr' || service === (quiBackend ? 'qui' : 'qbit');
      const ready = address && (isQbit || stored) && (service !== 'qui' || values.qui_instance_id);
      const status = $(service + '-state');
      status.dataset.state = ready ? 'ready' : required || address ? 'incomplete' : 'optional';
      status.textContent = ready ? 'Eingerichtet' : address ? 'Unvollständig' : required ? 'Einrichten' : 'Optional';
      if (!settingsView.loaded && required && !ready) $('settings-' + service + '-fields').open = true;
    }
    for (const id of ['connections', 'paths']) $('settings-tab-' + id).classList.remove('has-changes');
    settingsView.loaded = true; settingsView.dirty = false;
    $('sv-connection-hint').hidden = true;
  }
  function updateSettingsControls() {
    const blocked = settingsView.loading || settingsView.busy || state.pending || Boolean(state.data?.scan?.running);
    $('settings-form').querySelectorAll('input,select,.connection-editor button,.instance-tags button,.add-connection').forEach(input => {
      input.disabled = blocked || !settingsView.loaded || input.tagName === 'INPUT' && !!input.closest('.pending-removal');
    });
    const quiBackend = $('setting-torrent_backend').value === 'qui';
    $('settings-qbit-fields').hidden = quiBackend; $('settings-torrent-backend-note').hidden = !quiBackend;
    $('qui-purpose').textContent = quiBackend ? 'Torrent-Zugriff & Cross-Seed' : 'Cross-Seed';
    $('settings-qbit-fields').querySelectorAll('input').forEach(input => { input.disabled = blocked || !settingsView.loaded || quiBackend; });
    $('setting-qbit_url').required = !quiBackend;
    $('setting-qui_url').required = quiBackend; $('setting-qui_instance_id').required = quiBackend;
    $('setting-qui_api_key').required = quiBackend && !quiSettings.keyConfigured && !$('setting-clear_qui_api_key').checked;
    $('settings-qui-context').textContent = (quiBackend ? 'Wähle die Instanz für Torrents und Tracker. ' : 'Torrents liest der Checker direkt aus qBittorrent. ') + 'Für die Cross-Seed-Suche braucht Qui „Indexers → Read“. Die Indexer ordnest du unter „Tracker“ zu.';
    $('setting-radarr_api_key').disabled ||= $('setting-clear_radarr_api_key').checked;
    $('setting-sonarr_api_key').disabled ||= $('setting-clear_sonarr_api_key').checked;
    $('setting-series_root').required = !!$('setting-sonarr_url').value.trim();
    $('setting-qbit_password').disabled ||= $('setting-clear_qbit_password').checked;
    $('setting-qui_api_key').disabled ||= $('setting-clear_qui_api_key').checked;
    $('qui-test').disabled = blocked || !settingsView.loaded || !normalizedQuiUrl() || $('setting-clear_qui_api_key').checked || (!quiSettings.keyConfigured && !$('setting-qui_api_key').value.trim());
    $('qui-test').textContent = quiSettings.loading ? 'Qui wird geprüft …' : 'Qui prüfen & Instanzen laden';
    ['settings-save', 'settings-test'].forEach(id => { $(id).disabled = blocked || !settingsView.loaded; });
    $('settings-reload').disabled = blocked;
  }
  async function loadSettings() {
    if (settingsView.loading || settingsView.busy) return;
    const generation = ++settingsView.generation; settingsView.loading = true; updateSettingsControls();
    try { const data = await api('/api/settings'); if (generation === settingsView.generation) { fillSettings(data); $('settings-error').hidden = true; } }
    catch (error) { $('settings-error').textContent = `Settings konnten nicht geladen werden: ${errorText(error)}`; $('settings-error').hidden = false; }
    finally { settingsView.loading = false; updateSettingsControls(); }
  }
  function settingsDraft() {
    const draft = Object.fromEntries(settingFields.map(key => [key, $(`setting-${key}`).value]));
    draft.clear_radarr_api_key = $('setting-clear_radarr_api_key').checked; draft.clear_qbit_password = $('setting-clear_qbit_password').checked;
    draft.radarr_api_key = draft.clear_radarr_api_key ? '' : $('setting-radarr_api_key').value;
    draft.clear_sonarr_api_key = $('setting-clear_sonarr_api_key').checked;
    draft.sonarr_api_key = draft.clear_sonarr_api_key ? '' : $('setting-sonarr_api_key').value;
    draft.qbit_password = draft.clear_qbit_password ? '' : $('setting-qbit_password').value;
    draft.clear_qui_api_key = $('setting-clear_qui_api_key').checked;
    draft.qui_api_key = draft.clear_qui_api_key ? '' : $('setting-qui_api_key').value;
    const instance = Number($('setting-qui_instance_id').value); draft.qui_instance_id = Number.isInteger(instance) && instance > 0 ? instance : null;
    draft.repair_enabled = $('setting-repair_enabled').checked;
    draft.torrent_backend = $('setting-torrent_backend').value === 'qui' ? 'qui' : 'qbit';
    if (draft.torrent_backend === 'qui') ['qbit_url', 'qbit_username', 'qbit_password', 'clear_qbit_password'].forEach(key => { delete draft[key]; });
    return draft;
  }
  async function submitSettings(test = false) {
    if (!settingsView.loaded || settingsView.busy || state.pending || state.data?.scan?.running || !validSettings()) return;
    const draft = settingsDraft(), instances = instanceDraft();
    if (instances) draft.instances = instances;
    settingsView.busy = true; state.pending = true; $('settings-error').hidden = true; $('settings-feedback').textContent = test ? 'Verbindungen werden geprüft …' : 'Settings werden gespeichert …'; render();
    try {
      const data = await api(test ? '/api/settings/test' : '/api/settings', test ? 'POST' : 'PUT', draft);
      if (test) {
        const results = $('settings-test-results'); results.replaceChildren();
        for (const [key, result] of Object.entries(data)) {
          let service = result.service || key;
          if (instances?.[key]?.length > 1) service = libraryName(key) + ' · ' + instances[key][0].name;
          results.append(el('p', `connection-result ${result.ok ? 'good' : 'bad'}`, `${service} · ${result.message || (result.ok ? 'Erreichbar' : 'Keine Verbindung')}`));
        }
        $('settings-feedback').textContent = 'Verbindungstest abgeschlossen. Der Entwurf wurde nicht gespeichert.';
      } else {
        if (data.sonarr_requires_rescan) { state.data.sonarr_snapshot = null; state.data.sonarr_open_count = null; }
        fillSettings(data); seedVault.connectionChanged(); $('settings-test-results').replaceChildren(); $('settings-feedback').textContent = data.requires_rescan || data.sonarr_requires_rescan ? 'Gespeichert. Neuer Scan erforderlich für ' + [data.requires_rescan && 'Radarr', data.sonarr_requires_rescan && 'Sonarr'].filter(Boolean).join(' und ') + '.' : 'Settings gespeichert.'; await refresh();
      }
    } catch (error) { $('settings-error').textContent = errorText(error); $('settings-error').hidden = false; $('settings-feedback').textContent = ''; }
    finally { settingsView.busy = false; state.pending = false; render(); }
  }
  function render() {
    if (!state.data) return;
    renderInstances();
    $('app-version').textContent = state.data.version ? `v${state.data.version}` : '';
    seedVault.updateControls();
    renderConnections(); renderTrackers(); renderSeries(); renderScan(); renderMovies(); renderTrackerManager(); renderRepair(); renderTorrentImport(); renderQui(); renderQuiBatch(); renderQuiSearch(); updateSettingsControls(); refreshOpenImportHistory();
  }
  async function refresh() {
    if (state.loading) { state.refreshAgain = true; return; }
    state.loading = true;
    const generation = state.preferenceGeneration;
    const savingPreferences = state.preferenceWrites > 0;
    const scanGeneration = state.scanGeneration;
    try {
      const library = currentLibrary();
      const data = await api('/api/state?library=' + library);
      if (library !== currentLibrary()) { state.refreshAgain = true; return; }
      // Switching tabs must not replace the other library with the omitted snapshot.
      if (library === 'sonarr') data.snapshot = state.data?.snapshot;
      else if (data.config?.sonarr_configured && data.sonarr_summary) data.sonarr_snapshot = state.data?.sonarr_snapshot;
      // A poll started during a save may finish after the new selection and its count arrive.
      if ((generation !== state.preferenceGeneration || savingPreferences) && state.data) {
        data.preferences = state.data.preferences;
        if (data.sonarr_summary) data.sonarr_open_count = state.data.sonarr_open_count;
      }
      // An older poll must not unlock scan actions after a successful launch.
      if (scanGeneration !== state.scanGeneration && state.data) { data.scan = state.data.scan; data.repair = state.data.repair; data.release = state.data.release; data.nfo = state.data.nfo; data.nfo_repair = state.data.nfo_repair; data.torrent_import = state.data.torrent_import; data.qui = state.data.qui; }
      const firstLoad = !state.data;
      state.data = data;
      if (firstLoad && data.instances) seedVault.navigate();
      automation.refresh();
      $('connection-label').textContent = data.config?.configured === false ? 'Einrichtung erforderlich' : 'Verbunden';
      $('connection-dot').className = 'connection-dot online';
      if ($('notice').dataset.source === 'connection') { showNotice(''); delete $('notice').dataset.source; }
      render();
      if (quiConfigured() && (!quiSearchView.loaded || quiSearchView.data?.job_id || ['qui_search', 'qui_search_prepare'].includes(data.scan?.kind))) await loadQuiSearchState();
      if (state.page === 'history' && !historyView.loading && !historyView.pending) loadHistory();
    } catch (error) {
      $('connection-label').textContent = 'Getrennt'; $('connection-dot').className = 'connection-dot offline';
      showNotice(`Verbindung zum Dashboard fehlgeschlagen: ${errorText(error)}${state.data?.snapshot ? ' Die letzte geladene Auswertung bleibt sichtbar.' : ''}`);
      $('notice').dataset.source = 'connection';
      if (!state.data) empty('Dashboard nicht erreichbar', 'Prüfe, ob der Container läuft. Die Verbindung wird automatisch erneut versucht.');
    } finally {
      state.loading = false; clearTimeout(state.timer);
      const delay = state.refreshAgain ? 0 : state.data?.scan?.running && !['qui_scan', 'qui_batch'].includes(state.data.scan.kind) ? 2000 : 10000;
      state.refreshAgain = false; state.timer = setTimeout(refresh, delay);
    }
  }
  function savePreferences(changes) {
    if (!state.data) return;
    const generation = ++state.preferenceGeneration;
    state.data.preferences = { ...state.data.preferences, selected_trackers: selectedIds(), missing_mode: missingMode(), ...changes };
    const preferences = { selected_trackers: state.data.preferences.selected_trackers, missing_mode: state.data.preferences.missing_mode };
    state.preferenceWrites += 1;
    state.data.sonarr_open_count = null;
    renderTrackers(); renderMovies(); renderSeries();
    state.preferenceQueue = state.preferenceQueue.then(async () => {
      let failed = false;
      try {
        const saved = await api('/api/preferences', 'PUT', preferences);
        if (generation === state.preferenceGeneration) {
          state.data.sonarr_open_count = saved.sonarr_open_count;
          renderSeries();
        }
      }
      catch (error) { showNotice(`Auswahl konnte nicht gespeichert werden: ${errorText(error)}`); failed = true; }
      finally { state.preferenceWrites -= 1; }
      if (failed && state.preferenceWrites === 0) await refresh();
    });
  }
  async function setIgnored(id, ignored) {
    if (trackerChangesBlocked()) return;
    state.pending = true; render(); showNotice('');
    try {
      await state.preferenceQueue;
      const selected = selectedIds();
      await api(`/api/trackers/${encodeURIComponent(id)}`, 'PATCH', { ignored });
      if (ignored && selected.includes(id)) {
        state.preferenceGeneration += 1;
        await api('/api/preferences', 'PUT', { selected_trackers: selected.filter(value => value !== id), missing_mode: missingMode() });
      }
      await refresh();
    } catch (error) { showNotice(`Tracker konnte nicht geändert werden: ${errorText(error)}`); }
    finally { state.pending = false; render(); }
  }
  async function syncQuiTrackers() {
    if (!usingQuiBackend() || trackerChangesBlocked() || !quiConfigured()) return;
    state.pending = true; $('tracker-sync-feedback').textContent = 'Tracker werden aus Qui geladen …'; render();
    try {
      await state.preferenceQueue;
      const result = await api('/api/trackers/qui-sync', 'POST', {});
      state.preferenceGeneration += 1;
      if (Array.isArray(result.trackers)) state.data.trackers = result.trackers;
      if (result.preferences) state.data.preferences = result.preferences;
      await refresh(); $('tracker-sync-feedback').textContent = 'Qui-Tracker aktualisiert. Der nächste normale Scan aktualisiert den Dateiabgleich.';
    } catch (error) { $('tracker-sync-feedback').textContent = `Qui-Tracker konnten nicht aktualisiert werden: ${errorText(error)}`; }
    finally { state.pending = false; render(); }
  }
  async function startScan(deep, id = null, library = currentLibrary(), scope = null) {
    if (trackerChangesBlocked() || !libraryReady(library)) return;
    if (id !== null && (!Number.isSafeInteger(id) || id <= 0)) return;
    if (scope && (library !== 'sonarr' || !deep || id !== null)) return;
    const single = !deep && id !== null;
    const series = single && library === 'sonarr';
    const detail = single ? (series ? 'Alle Staffeln dieser Serie werden geprüft.' : 'Dieser Film wird geprüft.')
      : id === null ? 'Scan wird gestartet.' : library === 'sonarr' ? 'SHA-Scan für diese Datei wird gestartet.' : 'SHA-Scan für diesen Film wird gestartet.';
    state.pendingScan = { running: true, kind: 'scan', deep, library, movie_id: series ? null : id,
      series_scope: series ? { series_id: id } : scope, phase: 'connect', current: 0, total: 0, detail, cancel_requested: false };
    state.pending = true; showNotice(''); render();
    try {
      if (single) await api('/api/scan/single', 'POST', { library, id });
      else {
        const body = scope ? { deep, series_scope: scope } : id === null ? { deep } : { deep, movie_id: id };
        await api('/api/scan', 'POST', scopedBody(body, library));
      }
      state.scanGeneration += 1;
      state.data.scan = state.pendingScan;
      await refresh();
    }
    catch (error) { showNotice(`Scan konnte nicht gestartet werden: ${errorText(error)}`); }
    finally { state.pending = false; state.pendingScan = null; render(); }
  }
  async function cancelScan() {
    if (state.pending || state.data?.scan?.cancellable === false || state.data?.scan?.kind === 'qui_scan') return;
    state.pending = true; render();
    try { await api('/api/scan/cancel', 'POST', {}); await refresh(); }
    catch (error) { const message = `Vorgang konnte nicht abgebrochen werden: ${errorText(error)}`; showNotice(message); if (repairIsRunning()) repairView.error = message; if (torrentImportIsRunning()) importView.error = message; }
    finally { state.pending = false; render(); }
  }
  async function testConnections() {
    $('connection-test').disabled = true; $('setup-test').disabled = true;
    $('connection-results').textContent = 'Verbindungen werden geprüft …';
    document.querySelector('.system-panel').open = true;
    try {
      const result = await api('/api/connections/test', 'POST', {});
      $('connection-results').replaceChildren();
      for (const [key, name] of [['radarr', 'Radarr'], ['sonarr', 'Sonarr'], ['qbit', usingQuiBackend() ? 'Qui' : 'qBittorrent']]) {
        if (key === 'sonarr' && !result[key]) continue;
        const item = result[key] || {};
        const service = key === 'qbit' && typeof item.service === 'string' ? item.service : name;
        $('connection-results').append(el('p', `connection-result ${item.ok ? 'good' : 'bad'}`, `${item.ok ? '✓' : '!'} ${service}: ${item.message || (item.ok ? 'Erreichbar' : 'Keine Verbindung')}`));
      }
    } catch (error) { $('connection-results').replaceChildren(el('p', 'connection-result bad', errorText(error))); }
    finally { $('connection-test').disabled = false; $('setup-test').disabled = false; }
  }
  $('scan-fast').addEventListener('click', () => startScan(false));
  $('scan-deep').addEventListener('click', () => startScan(true));
  $('scan-cancel').addEventListener('click', cancelScan);
  $('sonarr-nfo-open').addEventListener('click', () => openNfo());
  $('nfo-close').addEventListener('click', () => $('nfo-dialog').close());
  $('nfo-refresh').addEventListener('click', () => requestNfo(false));
  $('nfo-confirm').addEventListener('click', () => requestNfo(true));
  $('repair-review').addEventListener('click', reviewRepair);
  $('repair-close').addEventListener('click', () => $('repair-dialog').close());
  $('repair-dialog').addEventListener('close', () => {
    returnFocus(repairView.trigger);
    repairView.trigger = null;
  });
  $('repair-tracker').addEventListener('change', event => { if (repairView.context) repairView.context.tracker_id = event.target.value; });
  $('repair-plan-start').addEventListener('click', startRepairPlan);
  $('repair-confirm').addEventListener('click', applyRepair);
  $('repair-cancel').addEventListener('click', cancelScan);
  $('torrent-import-review').addEventListener('click', reviewTorrentImport);
  $('torrent-import-close').addEventListener('click', () => $('torrent-import-dialog').close());
  $('torrent-import-dialog').addEventListener('close', () => {
    invalidateImportPath();
    importView.requestId += 1; importView.loading = false; importView.preferenceVersion += 1;
    if ($('qui-search-dialog').open && (!importView.trigger?.isConnected || importView.trigger.disabled)) $('qui-search-close').focus(); else returnFocus(importView.trigger);
    importView.trigger = null;
  });
  $('torrent-import-options-retry').addEventListener('click', loadTorrentImportOptions);
  ['torrent-import-file', 'torrent-import-save-path'].forEach(id => $(id).addEventListener('input', () => {
    if (id === 'torrent-import-save-path') {
      invalidateImportPath(); importView.pathManual = true;
      importView.pathNote = 'Manuell angepasst. Beim nächsten Import wird der Speicherpfad wieder aus Kategorie oder Qui gelesen.';
    }
    if (importView.validationError) { importView.validationError = false; importView.error = ''; renderTorrentImport(); }
    else if (id === 'torrent-import-save-path') renderTorrentImport();
  }));
  $('torrent-import-file').addEventListener('change', () => {
    invalidateImportPath();
    if (!importView.pathManual && !importView.loading && importView.options) resolveImportPath();
    else renderTorrentImport();
  });
  $('torrent-import-category').addEventListener('change', saveImportCategory);
  $('torrent-import-use-category-path').addEventListener('click', () => {
    if (!torrentImportAvailable(importView.context?.movie_id, importView.context?.library) || importView.loading || importView.pathLoading || !selectedImportCategory()) return;
    resolveImportPath(); $('torrent-import-save-path').focus();
  });
  $('torrent-import-form').addEventListener('submit', startTorrentImportPlan);
  $('torrent-import-confirm').addEventListener('click', applyTorrentImport);
  $('torrent-import-cancel').addEventListener('click', cancelScan);
  $('qui-search-close').addEventListener('click', () => $('qui-search-dialog').close());
  $('qui-search-dialog').addEventListener('close', () => { quiSearchView.requestId += 1; quiSearchView.loading = false; searchAutoView.requestId += 1; searchAutoView.loading = false; returnFocus(quiSearchView.trigger); quiSearchView.trigger = null; });
  $('qui-search-review').addEventListener('click', () => openQuiSearch($('qui-search-review'), null, true));
  $('qui-search-preview-retry').addEventListener('click', () => loadQuiSearchPreview());
  $('qui-search-incomplete-retry').addEventListener('click', () => loadQuiSearchPreview(true));
  $('qui-search-stop').addEventListener('click', stopQuiSearch);
  $('qui-search-refresh').addEventListener('click', () => loadQuiSearchState(true));
  for (const filter of ['verified', 'nfo']) {
    $('qui-' + filter + '-only').addEventListener('change', event => {
      quiSearchView.resultFilter = event.target.checked ? filter : 'all';
      renderQuiSearch();
    });
  }
  $('qui-search-auto-options').addEventListener('click', loadSearchAutoOptions);
  $('qui-search-auto-enable').addEventListener('click', enableSearchAutoImport);
  $('qui-search-auto-category').addEventListener('change', () => renderSearchAutoImport(quiSearchView.data));
  $('qui-search-mapping-open').addEventListener('click', () => openQuiMapping($('qui-search-mapping-open')));
  $('qui-search-map').addEventListener('click', () => openQuiMapping($('qui-search-map')));
  $('qui-search-mapping-close').addEventListener('click', () => $('qui-search-mapping-dialog').close());
  $('qui-search-mapping-dialog').addEventListener('close', () => { quiMappingView.requestId += 1; quiMappingView.loading = false; if ($('qui-search-dialog').open) (quiSearchView.setupNeeded ? $('qui-search-map') : $('qui-search-preview-retry')).focus(); else returnFocus(quiMappingView.trigger); quiMappingView.trigger = null; });
  $('qui-search-mapping-reload').addEventListener('click', loadQuiMapping);
  $('qui-search-mapping-save').addEventListener('click', saveQuiMapping);
  $('qui-batch-open').addEventListener('click', () => openQuiSearch($('qui-batch-open'), null, false, state.page === 'sonarr' ? seriesView.selection() : null));
  $('qui-series-results').addEventListener('click', event => {
    const button = event.target.closest('button[data-kind]');
    if (!button || button.disabled) return;
    quiSearchView.seriesOpen.set(button.dataset.kind, button.getAttribute('aria-expanded') !== 'true');
    quiSearchView.signature = '';
    renderQuiSearch();
  });
  $('qui-batch-review').addEventListener('click', () => openQuiBatch($('qui-batch-review'), true));
  $('qui-batch-close').addEventListener('click', () => $('qui-batch-dialog').close());
  $('qui-batch-dialog').addEventListener('close', () => { quiBatchView.requestId += 1; quiBatchView.loading = false; returnFocus(quiBatchView.trigger); quiBatchView.trigger = null; });
  $('qui-batch-preview-retry').addEventListener('click', () => loadQuiBatchPreview(quiBatchView.resumeId));
  $('qui-batch-start').addEventListener('click', startQuiBatch);
  $('qui-batch-stop').addEventListener('click', stopQuiBatch);
  $('qui-batch-resume').addEventListener('click', () => loadQuiBatchPreview(quiBatch()?.id || null));
  $('qui-batch-current').addEventListener('click', () => { const job = state.data?.qui?.job; if (job) openQui({ id: job.movie_id, title: job.title }, $('qui-batch-current')); });
  $('qui-batch-history').addEventListener('click', () => { $('qui-batch-dialog').close(); window.location.hash = 'history'; });
  $('qui-close').addEventListener('click', () => $('qui-dialog').close());
  $('qui-dialog').addEventListener('close', () => { quiView.requestId += 1; quiView.loading = false; returnFocus(quiView.trigger); quiView.trigger = null; });
  $('qui-review').addEventListener('click', reviewQui);
  // Existing Directory Scanner jobs remain readable; new actions use scoped search.
  $('qui-dismiss').addEventListener('click', confirmDismissQui);
  $('qui-dismiss-cancel').addEventListener('click', () => $('qui-dismiss-dialog').close());
  $('qui-dismiss-confirm').addEventListener('click', dismissQui);
  $('qui-dismiss-dialog').addEventListener('cancel', event => { if (quiView.pending) event.preventDefault(); });
  $('qui-dismiss-dialog').addEventListener('close', () => { const trigger = $('qui-dismiss'); if (trigger.getClientRects().length && !trigger.disabled) trigger.focus(); else if ($('qui-dialog').open) $('qui-close').focus(); });
  $('connection-test').addEventListener('click', testConnections);
  $('setup-test').addEventListener('click', () => { showSettingsTab($('settings-tab-connections')); window.location.hash = 'settings'; });
  $('sv-configure').addEventListener('click', () => showSettingsTab($('settings-tab-vault')));
  $('movie-search').addEventListener('input', event => { state.query = event.target.value; renderMovies(); });
  $('movie-release-group').addEventListener('change', () => renderMovies());
  $('cover-size').addEventListener('input', event => { applyCoverSize(event.target.value, true); });
  $('manage-trackers').addEventListener('click', () => openTrackerManager());
  $('qui-trackers-sync').addEventListener('click', syncQuiTrackers);
  $('tracker-manager-close').addEventListener('click', () => $('tracker-manager').close());
  $('tracker-manager').addEventListener('close', () => returnFocus($('manage-trackers')));
  $('tracker-merge-target').addEventListener('change', event => { state.managerTarget = event.target.value; renderMergeSources(); });
  $('tracker-merge-submit').addEventListener('click', mergeTrackers);
  $('movie-details-close').addEventListener('click', () => $('movie-details-dialog').close());
  $('movie-details-dialog').addEventListener('close', () => {
    $('movie-details-actions').replaceChildren();
    returnFocus(movieDetailsTrigger);
    movieDetailsTrigger = null;
  });
  $('movie-trackers-close').addEventListener('click', () => $('movie-trackers-dialog').close());
  $('movie-trackers-dialog').addEventListener('close', () => {
    returnFocus(movieTrackersTrigger);
    movieTrackersTrigger = null;
  });
  if (!coverObserver) window.addEventListener('resize', () => $('movie-grid').querySelectorAll('.poster-frame').forEach(frame => updateCoverCapsules(frame, frame.getBoundingClientRect().width)));
  document.querySelectorAll('input[name="missing-mode"]').forEach(input => input.addEventListener('change', () => { if (input.checked) savePreferences({ missing_mode: input.value }); }));
  $('movie-status').addEventListener('change', event => { state.view = event.target.value; renderMovies(); });
  window.addEventListener('hashchange', () => { const page = window.location.hash.slice(1); if (Object.prototype.hasOwnProperty.call(pageNames, page)) navigatePage(page, true); });
  $('history-kind').addEventListener('change', event => { historyView.kind = event.target.value; historyView.offset = 0; loadHistory(); });
  $('history-library').addEventListener('change', event => { historyView.library = event.target.value; historyView.offset = 0; loadHistory(); });
  $('history-prev').addEventListener('click', () => { historyView.offset = Math.max(0, historyView.offset - historyView.limit); loadHistory(); });
  $('history-next').addEventListener('click', () => { historyView.offset += historyView.limit; loadHistory(); });
  $('history-clear').addEventListener('click', () => askDeleteHistory(null, $('history-clear')));
  $('history-detail-close').addEventListener('click', () => $('history-detail-dialog').close());
  $('history-detail-dialog').addEventListener('close', () => { historyView.detailRequestId += 1; historyView.detailLoading = false; historyView.detailItem = null; returnFocus(historyView.detailTrigger); historyView.detailTrigger = null; });
  $('history-detail-retry').addEventListener('click', loadHistoryDetails);
  $('history-delete-cancel').addEventListener('click', () => $('history-delete-dialog').close());
  $('history-delete-confirm').addEventListener('click', deleteHistory);
  $('history-delete-dialog').addEventListener('close', () => { returnFocus(historyView.deleteTrigger); historyView.deleteTrigger = null; });
  $('history-delete-dialog').addEventListener('cancel', event => { if (historyView.pending) event.preventDefault(); });
  $('settings-form').addEventListener('submit', event => { event.preventDefault(); submitSettings(); });
  function markSettingsChanged(target) {
    settingsView.dirty = true;
    $('settings-feedback').textContent = 'Ungespeicherte Änderungen · Verbindungen, Tag-Regeln und Ordner werden gemeinsam gespeichert.';
    $('settings-test-results').replaceChildren();
    const panel = target.closest('[role=tabpanel]');
    $(panel.getAttribute('aria-labelledby')).classList.add('has-changes');
    const service = target.closest('.settings-service');
    if (service) {
      const status = service.querySelector('.service-state');
      status.textContent = 'Geändert';
      status.dataset.state = 'changed';
    }
  }
  $('settings-form').addEventListener('input', event => markSettingsChanged(event.target));
  ['setting-clear_radarr_api_key', 'setting-clear_sonarr_api_key', 'setting-clear_qbit_password', 'setting-clear_qui_api_key'].forEach(id => $(id).addEventListener('change', updateSettingsControls));
  $('setting-sonarr_url').addEventListener('input', updateSettingsControls);
  $('setting-data_root').addEventListener('change', () => {
    const normalize = path => path.trim().replace(/\\/g, '/').replace(/\/+$/, '');
    const value = normalize($('setting-series_root').value), prior = normalize(state.data?.config?.data_root || '/data');
    if (value === prior + '/media/series') {
      $('setting-series_root').value = normalize($('setting-data_root').value) + '/media/series';
      $('setting-series_root').dispatchEvent(new Event('input'));
    }
  });
  ['setting-qui_url', 'setting-qui_api_key'].forEach(id => $(id).addEventListener('input', updateSettingsControls));
  $('setting-qui_url').addEventListener('change', () => { if (normalizedQuiUrl() !== quiSettings.sourceUrl) { quiSettings.instances = []; quiSettings.directories = []; quiSettings.sourceUrl = normalizedQuiUrl(); renderQuiInstances(null); } });
  $('setting-qui_instance_id').addEventListener('change', renderQuiDirectories);
  $('qui-test').addEventListener('click', testQuiSettings);
  $('settings-test').addEventListener('click', () => submitSettings(true));
  $('setting-torrent_backend').addEventListener('change', () => {
    updateSettingsControls();
    const service = $('setting-torrent_backend').value === 'qui' ? 'qui' : 'qbit';
    $('settings-' + service + '-fields').open = true;
  });
  $('settings-reload').addEventListener('click', () => { $('settings-feedback').textContent = ''; $('settings-test-results').replaceChildren(); loadSettings(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  $('scan-fast').disabled = true; $('scan-deep').disabled = true;
  restoreCoverSize();
  setupBackToTop();
  navigatePage(window.location.hash.slice(1));
  refresh();
})();

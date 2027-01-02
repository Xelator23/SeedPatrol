'use strict';
// Cover formats describe all files in the chosen release group, independent of the status filter.
function seriesCoverFormats(files, mediaLabels) {
  const media = files.filter(file => !file.noFile).map(mediaLabels);
  const labels = new Set();
  for (const { resolution, quality } of media) {
    if (resolution) {
      labels.add(/^(?:2160p|4k|uhd)$/i.test(resolution) ? '4K' : resolution.toLowerCase());
    } else if (/^dvd(?:\b|rip)/i.test(quality)) {
      // DVD alone doesn't tell us the frame size or scan type.
      labels.add('DVD');
    } else if (quality && !/^(?:unbekannt|unknown|none|n\/a)$/i.test(quality)) {
      labels.add(quality);
    }
  }
  const height = label => {
    if (label === '4K') return 2160;
    const match = label.match(/^(?:\d+×)?(\d+)[pi]?$/i);
    return match ? Number(match[1]) : 0;
  };
  const resolutions = [...labels].sort((a, b) => height(b) - height(a) || a.localeCompare(b, 'de'));
  const common = key => media[0]?.[key] && media.every(row => row[key] === media[0][key]) ? media[0][key] : '';
  return { resolutions, range: common('range'), video: common('video') };
}

// The menu uses the same series as the grid, before selecting a release group.
function seriesBeforeRelease(series, filter, query, selected, statusFor) {
  const candidates = [], files = [];
  if (!selected.length) return { candidates, files };
  for (const group of series) {
    if (query && !String(group.info.series_title).toLocaleLowerCase('de-DE').includes(query)) continue;
    const matches = filter === 'all' || filter === 'library' ? group.matches :
      group.matches.filter(file => selected.some(t => statusFor(file, t.id).status === filter));
    if (!matches.length && filter !== 'library') continue;
    candidates.push({ ...group, matches });
    for (const file of filter === 'library' ? group.files : matches) {
      if (!file.noFile) files.push(file);
    }
  }
  return { candidates, files };
}

// Keep complete scopes for actions that address an entire series or season.
// Episodes without a file have no release and don't belong to the unknown group.
function seriesForRelease(group, releaseGroup) {
  if (!releaseGroup) return group;
  const matches = file => !file.noFile && ReleaseGroups.matches(file, releaseGroup);
  const files = group.files.filter(matches);
  if (!files.length) return null;
  return { info: files[0], files, matches: group.matches.filter(matches), scopeFiles: group.files };
}

// The job totals describe selected files. Only the search knows which episodes
// still need a query after resolving overlapping packs on each tracker.
function sonarrSearchProgress(job) {
  if (job?.library !== 'sonarr' || !job.series_progress) return null;
  const { kind, current, total } = job.series_progress;
  if (!job.running && !(job.packs_only && kind === 'pack' && ['completed', 'partial'].includes(job.status))) return null;
  if (!['pack', 'episode'].includes(kind) || !Number.isSafeInteger(current) || !Number.isSafeInteger(total)
      || current < 0 || current > total || total <= 0) return null;
  const unit = kind === 'pack' ? (total === 1 ? 'Staffel' : 'Staffeln') : (total === 1 ? 'Einzelfolge' : 'Einzelfolgen');
  return { current, total, text: current.toLocaleString('de-DE') + ' / ' + total.toLocaleString('de-DE') + ' ' + unit };
}

// The first file of a season can own both a pack query and an episode query.
// Split only for display. Keep candidate IDs and their original import references.
function sonarrResultGroups(groups, episodeOnly) {
  const result = [];
  for (const { movie, candidates } of groups) {
    const parts = new Map();
    for (const candidate of candidates) {
      let kind = candidate.search_kind;
      if (kind !== 'pack' && kind !== 'episode') {
        // Older jobs did not store the query type. A pack title alone cannot
        // distinguish the results of two queries attached to the same file.
        const videos = candidate.verification?.video_count;
        if (Number.isSafeInteger(videos) && videos > 1) kind = 'pack';
        else kind = videos === 1 || episodeOnly || !movie.pack_title ? 'episode' : 'unknown';
      }
      if (!parts.has(kind)) parts.set(kind, []);
      parts.get(kind).push(candidate);
    }
    for (const [kind, items] of parts) {
      const row = { ...movie, resultKind: kind, candidates: items };
      if (kind === 'episode') row.pack_title = null;
      if (parts.size > 1 && movie.complete) row.message = '';
      result.push({ movie: row, candidates: items });
    }
  }
  return result;
}

function sonarrResultSummary(groups, verify) {
  const bucket = () => ({ groups: 0, candidates: 0, confirmed: 0, rows: new Map() });
  const summary = { pack: bucket(), episode: bucket(), unknown: bucket(), total: bucket() };
  for (const group of groups) {
    const { movie, candidates } = group;
    const kind = movie.resultKind, section = summary[kind];
    const known = Number.isSafeInteger(movie.series_id) && Number.isInteger(movie.season) && !!movie.series_title;
    const key = known ? movie.series_id + ':' + movie.season : movie.movie_id;
    if (!section.rows.has(key)) section.rows.set(key, {
      title: known ? movie.series_title : movie.pack_title || movie.title || 'Datei ' + movie.movie_id,
      season: known ? movie.season : null, numbers: new Set(), entries: [], candidates: 0, confirmed: 0, pending: 0
    });
    const row = section.rows.get(key);
    row.entries.push(group);
    if (kind === 'episode' && Array.isArray(movie.episode_numbers)) {
      for (const n of movie.episode_numbers) if (Number.isSafeInteger(n) && n >= 0) row.numbers.add(n);
    }
    section.groups++;
    section.candidates += candidates.length;
    row.candidates += candidates.length;
    for (const candidate of candidates) {
      const { status, packLabel } = verify(candidate);
      if (status === 'pending' || status === 'checking') row.pending++;
      if (status !== 'matched') continue;
      section.confirmed++;
      row.confirmed++;
      // Different releases may cover the very same episodes. Show exact
      // coverage only for a single verified pack instead of adding it up.
      if (kind === 'pack' && row.confirmed === 1) {
        row.packLabel = packLabel;
        const count = candidate.episode_count;
        if (Number.isSafeInteger(count) && count > 0) {
          row.coverage = count;
          const report = candidate.verification?.diagnostics;
          const videos = report?.files?.filter(file => file?.kind === 'video');
          if (!report?.truncated && videos?.length && videos.every(file => sonarrFileLabel(file, true))
              && videos.reduce((sum, file) => sum + file.episode_numbers.length, 0) === count) {
            row.specials = videos.reduce((sum, file) => sum + (file.season === 0 ? file.episode_numbers.length : 0), 0);
          }
        }
      }
    }
  }
  for (const section of [summary.pack, summary.episode, summary.unknown]) {
    for (const key of ['groups', 'candidates', 'confirmed']) summary.total[key] += section[key];
  }
  return summary;
}

function sonarrResultScope(row, includeSeason = true) {
  if (row.season === null) return '';
  if (!row.numbers.size) return row.season === 0 ? 'Specials' : 'Staffel ' + row.season;
  const pad = n => String(n).padStart(2, '0');
  const numbers = [...row.numbers].sort((a, b) => a - b);
  const ranges = [];
  for (let i = 0; i < numbers.length; i++) {
    const first = numbers[i];
    while (numbers[i + 1] === numbers[i] + 1) i++;
    ranges.push('E' + pad(first) + (numbers[i] === first ? '' : '–E' + pad(numbers[i])));
  }
  return (includeSeason ? 'S' + pad(row.season) : '') + ranges.join(', ');
}

function sonarrFileLabel(row, includeSeason) {
  const { season, episode_numbers: numbers } = row;
  // An ordinal is a position in the torrent, never proof of an episode number.
  if (!Number.isInteger(season) || season < 0 || season > 9999 || !Array.isArray(numbers)
      || !numbers.length || numbers.length > 256 || !numbers.every((n, i) =>
        Number.isInteger(n) && n >= 0 && n <= 999999 && (!i || numbers[i - 1] < n))) return '';
  return sonarrResultScope({ season, numbers: new Set(numbers) }, includeSeason);
}

function sonarrResultLabel(row, kind) {
  if (!row.confirmed) {
    if (row.pending) return 'Prüfung läuft';
    return kind === 'pack' ? 'Kein Pack bestätigt' : kind === 'episode' ? 'Keine Folge bestätigt' : 'Nicht bestätigt';
  }
  if (kind !== 'pack') return row.confirmed.toLocaleString('de-DE') + ' bestätigt';
  if (row.confirmed > 1) return row.confirmed.toLocaleString('de-DE') + ' Packs bestätigt';
  const regular = row.coverage - (row.specials || 0);
  const coverage = [];
  if (regular > 0) coverage.push(regular.toLocaleString('de-DE') + (regular === 1 ? ' Folge' : ' Folgen'));
  if (row.specials) coverage.push(row.specials.toLocaleString('de-DE') + (row.specials === 1 ? ' Special' : ' Specials'));
  return (row.packLabel === 'Serienpack' ? '1 Serienpack' : '1 Pack') + ' bestätigt' + (coverage.length ? ' · ' + coverage.join(' + ') : '');
}

function sonarrReleaseSummary(movie, candidate) {
  const title = typeof candidate.title === 'string' && candidate.title.trim() ? candidate.title : 'Treffer ohne Titel';
  const episode = movie.resultKind === 'episode' && Number.isInteger(movie.season) && Array.isArray(movie.episode_numbers) && movie.episode_numbers.length
    ? sonarrResultScope({ season: movie.season, numbers: new Set(movie.episode_numbers) }) : '';
  return episode && !title.toUpperCase().includes(episode) ? episode + ' · ' + title : title;
}

function createSonarrBrowser({
  $, el, classify, statusFor, labels, coverLabels, coverPriority, trackerName, mediaLabels, posterUrl = url => url,
  safeUrl, formatBytes, formatDate, coverSizes, validCoverSize, canSearch, isBusy, phaseLabel,
  search, scan, singleScanButton, repair, release, openImport, canImport, openNfo, openNfoRepair, selectionChanged
}) {

  const grid = $('series-grid');
  const releaseFilter = $('series-release-group');
  const defaultOnlyOpen = () => !releaseFilter.value || $('series-status').value !== 'library';
  const storageKey = 'xelavie-link-check.seriesCoverSize';
  const count = (n, singular, plural) => n.toLocaleString('de-DE') + ' ' + (n === 1 ? singular : plural);
  const numberOfEpisodes = files => files.reduce((total, file) => total + file.episodes.length, 0);
  const episodeNumber = n => String(n).padStart(2, '0');
  const seasonName = n => n === 0 ? 'Specials' : 'Staffel ' + n;
  const validFile = f => Number.isSafeInteger(f?.id) && f.id > 0 && Number.isSafeInteger(f.series_id)
    && Number.isInteger(f.season) && Array.isArray(f.episodes) && f.episodes.length > 0;
  let data, trackers = [], signature = '', groups = [], filtered = [], expanded, season, onlyOpen = true;
  let activePanel = null, snapshotSignature = '';
  const canCheck = file => !file.noFile && !!file.path && Number(file.size) > 0;
  let searchIds = [];
  const button = (label, className, handler) => {
    const node = el('button', className, label);
    node.type = 'button';
    node.addEventListener('click', () => handler(node));
    return node;
  };
  function formatEpisode(file) {
    const numbers = file.episodes.map(ep => ep.number).sort((a, b) => a - b);
    const suffix = numbers.slice(1).map((n, i) => (n === numbers[i] + 1 ? '–' : ' + E') + episodeNumber(n)).join('');
    return 'S' + episodeNumber(file.season) + 'E' + episodeNumber(numbers[0]) + suffix;
  }
  function applySize(value, persist = false) {
    const index = validCoverSize(value), size = coverSizes[index];
    $('series-cover-size').value = String(index);
    $('series-cover-size').setAttribute('aria-valuetext', size.label);
    $('series-cover-size-label').textContent = size.label;
    grid.style.setProperty('--poster-min-width', size.width + 'px');
    if (persist) {
      try { window.localStorage.setItem(storageKey, String(index)); } catch { /* Optional preference */ }
    }
    placePanel();
  }
  function empty(title, explanation, target = '') {
    const box = $('series-empty');
    box.replaceChildren(el('h3', '', title), el('p', '', explanation));
    if (target) {
      const link = el('a', 'button secondary compact empty-tracker-link', target === 'settings' ? 'Settings öffnen' : 'Tracker auswählen');
      link.href = '#' + target;
      box.append(link);
    }
    box.hidden = false;
  }
  function statusRows(file) {
    return trackers.map(t => ({ tracker: t, result: statusFor(file, t.id) }))
      .sort((a, b) => coverPriority[a.result.status] - coverPriority[b.result.status]);
  }
  function seriesTile(group) {
    const { info, matches, files, seasons } = group;
    const title = info.series_title || 'Unbenannte Serie';
    const tile = button('', 'series-tile', () => {
      expanded = expanded === info.series_id ? null : info.series_id;
      season = null;
      onlyOpen = defaultOnlyOpen();
      showPanel();
    });
    tile.dataset.seriesId = String(info.series_id);
    tile.setAttribute('aria-expanded', 'false');
    const { resolutions, range, video } = seriesCoverFormats(files, mediaLabels);
    tile.setAttribute('aria-label', [title, count(numberOfEpisodes(matches), 'offene Folge', 'offene Folgen'), ...resolutions].join(' · '));
    const poster = el('span', 'poster-link');
    const fallback = el('span', 'poster-placeholder');
    fallback.append(el('span', 'placeholder-symbol', '▧'), el('span', '', title));
    fallback.setAttribute('aria-hidden', 'true');
    poster.append(fallback);
    // Always use the local proxy so the browser never needs a Sonarr API key.
    const image = el('img', 'poster-image');
    image.loading = 'lazy';
    image.decoding = 'async';
    image.alt = '';
    image.addEventListener('load', () => { fallback.hidden = true; });
    image.addEventListener('error', () => { image.hidden = true; fallback.hidden = false; });
    image.src = posterUrl('/api/sonarr/posters/' + info.series_id);
    poster.append(image);
    const top = el('span', 'poster-top');
    const statuses = new Set(matches.flatMap(f => statusRows(f).map(entry => entry.result.status)).filter(s => !['linked', 'shared'].includes(s)));
    const kind = !matches.length ? 'linked' : statuses.size === 1 ? [...statuses][0] : 'missing';
    const tag = el('span', 'cover-tracker ' + kind);
    const source = trackers.length === 1 ? trackerName(trackers[0]) : trackers.length + ' Tracker';
    tag.append(el('span', 'cover-tracker-name', source), el('span', 'cover-tracker-status', numberOfEpisodes(matches).toLocaleString('de-DE') + ' offen'));
    top.append(tag);
    poster.append(top);
    const formats = el('span', 'poster-formats');
    const visible = resolutions.slice(0, 3);
    if (resolutions.length > visible.length) {
      visible.push('+' + (resolutions.length - visible.length));
      group.allFormats = resolutions.join(' · ');
      tile.title = group.allFormats;
    }
    for (const label of visible) formats.append(el('span', 'quality-chip', label));
    if (range) formats.append(el('span', 'quality-chip range-chip', range.replace(/Dolby Vision/g, 'DV')));
    if (video) formats.append(el('span', 'quality-chip video-chip', video));
    if (formats.childNodes.length) {
      const bottom = el('span', 'poster-bottom');
      bottom.append(formats);
      poster.append(bottom);
    }
    const name = el('span', 'movie-title', title);
    const total = numberOfEpisodes(files);
    tile.append(poster, name, el('span', 'movie-meta', count(seasons.length, 'Staffel', 'Staffeln') + ' · ' + count(total, 'Folge', 'Folgen')));
    const card = el('article', 'series-card');
    card.append(tile);
    if (info.series_id > 0) card.append(singleScanButton('sonarr', info.series_id, title));
    group.tile = tile;
    group.card = card;
    return card;
  }
  function episodeRow(file, selected) {
    const row = el('div', 'episode-row');
    const code = formatEpisode(file);
    const name = file.episodes.map(ep => ep.title || 'Folge ' + ep.number).join(' / ');
    const title = el('div', 'episode-file');
    const text = el('div');
    text.append(el('strong', '', name));
    if (file.episodes.length > 1) text.append(el('small', 'muted', (file.episodes.length === 2 ? 'Doppelfolge' : 'Mehrfachfolge') + ' · eine Datei'));
    title.append(el('span', 'episode-code', code), text);
    row.append(title);
    if (file.noFile) {
      row.append(el('span', 'small muted', 'Ohne Datei'));
      return row;
    }
    const statuses = statusRows(file);
    const details = el('details', 'episode-status');
    const status = statuses[0].result.status;
    const summary = el('summary', 'episode-flag ' + status, coverLabels[status] + (statuses.length > 1 ? ' +' + (statuses.length - 1) : ''));
    summary.setAttribute('aria-label', code + ' · ' + coverLabels[status] + ' · Prüfdetails');
    details.append(summary);
    const info = el('dl', 'episode-info');
    statuses.forEach(({ tracker, result }) => {
      info.append(el('dt', '', trackerName(tracker)), el('dd', '', result.reason || labels[result.status]));
      if (Array.isArray(result.torrent_names)) for (const name of result.torrent_names) info.append(el('dd', 'muted', name));
    });
    const media = mediaLabels(file);
    const quality = media.quality === 'Unbekannt' ? '' : media.quality;
    const resolution = quality.toLowerCase().includes(media.resolution.toLowerCase()) ||
      (media.resolution === '4K' && /2160p/i.test(quality)) ? '' : media.resolution;
    const format = [quality, resolution, media.range, media.video, media.audio, file.size && formatBytes(file.size)].filter(Boolean);
    if (format.length) info.append(el('dt', '', 'Format'), el('dd', '', format.join(' · ')));
    info.append(el('dt', '', 'Release-Gruppe'), el('dd', '', ReleaseGroups.name(file) || 'Unbekannt'));
    if (file.scanned_at) info.append(el('dt', '', 'Einzelscan'), el('dd', '', formatDate(file.scanned_at)));
    if (file.sha_scanned_at) info.append(el('dt', '', 'SHA-Scan'), el('dd', '', formatDate(file.sha_scanned_at)));
    if (file.path) info.append(el('dt', '', 'Sonarr-Datei'), el('dd', '', file.path));
    const actions = el('div', 'episode-actions'), extra = el('div', 'episode-actions');
    function operation(label, type, handler, parent = actions) {
      const action = button(label, 'button secondary compact', handler);
      action.dataset.episodeAction = type;
      action.dataset.fileId = String(file.id);
      action.setAttribute('aria-label', label + ' · ' + code);
      if (type !== 'sha') action.setAttribute('aria-haspopup', 'dialog');
      parent.append(action);
    }
    if (selected && canCheck(file)) {
      if (statuses.some(item => item.result.status === 'candidate')) operation('SHA prüfen', 'sha', () => scan(file.id));
      const copies = statuses.filter(item => item.result.status === 'copy').map(item => item.tracker);
      if (copies.length) operation('Hardlink herstellen', 'repair', trigger => repair(file, copies, trigger));
      operation('Cross-Seed suchen', 'search', trigger => search(trigger, [file.id]), actions.childNodes.length ? extra : actions);
      operation('.torrent importieren', 'import', trigger => openImport(file, trigger), extra);
    }
    if (!actions.childNodes.length) {
      const toggle = button('Details ansehen', 'button secondary compact', () => { details.open = !details.open; });
      details.addEventListener('toggle', () => {
        toggle.textContent = details.open ? 'Details schließen' : 'Details ansehen';
        toggle.setAttribute('aria-expanded', String(details.open));
      });
      actions.append(toggle);
    }
    if (canCheck(file)) {
      operation('Release ersetzen', 'release', trigger =>
        release({ id: file.id, title: file.series_title + ' · ' + code }, trigger), extra);
    }
    const more = el('div', 'episode-extra');
    more.append(info, extra);
    row.append(details, actions, more);
    return row;
  }
  function placePanel() {
    if (!activePanel || !grid.clientWidth) return;
    const index = groups.findIndex(group => group.info.series_id === expanded);
    if (index < 0) return;
    const columns = Math.max(1, getComputedStyle(grid).gridTemplateColumns.split(' ').length);
    const last = groups[Math.min(groups.length, Math.ceil((index + 1) / columns) * columns) - 1].card;
    if (last.nextElementSibling !== activePanel) last.after(activePanel);
  }
  function scopeActions({ info, files, scopeFiles = files }, seasonNumber) {
    const series = seasonNumber === undefined;
    const scope = { series_id: info.series_id };
    if (!series) scope.season = seasonNumber;
    const label = series ? 'Ganze Serie' : seasonName(seasonNumber);
    const title = info.series_title + ' · ' + label;
    const inScope = file => (series || file.season === seasonNumber) && canCheck(file);
    const available = scopeFiles.filter(inScope);
    const searchable = files === scopeFiles ? available : files.filter(inScope);
    const sources = trackers.filter(tracker => available.some(file => statusFor(file, tracker.id).status === 'copy'));
    const actions = el('div', 'series-scope');
    actions.setAttribute('role', 'group');
    actions.setAttribute('aria-label', title);
    actions.dataset.scope = series ? 'series' : 'season';
    const countLabel = available.length ? count(available.length, 'Datei', 'Dateien') : 'Keine prüfbaren Dateien';
    actions.append(el('span', 'scope-count', label + ' · ' + countLabel));
    const buttons = el('div', 'scope-buttons');
    const action = (type, text, callback) => {
      const control = button(text, 'button secondary compact', callback);
      control.dataset.scopeAction = type;
      control.setAttribute('aria-label', text + ' · ' + title);
      if (type !== 'sha') control.setAttribute('aria-haspopup', 'dialog');
      control.disabled = true;
      const candidates = type === 'search' ? searchable : available;
      if (!type.startsWith('nfo') && !candidates.length) control.dataset.empty = 'true';
      if (type === 'repair' && !sources.length) control.dataset.noCopies = 'true';
      buttons.append(control);
    };
    action('sha', 'SHA-Scan', () => scan(null, scope));
    action('repair', 'Hardlinks erstellen', trigger => repair({ title, series_scope: scope }, sources, trigger));
    action('release', 'Release ersetzen', trigger => release({ title, series_scope: scope }, trigger));
    const searchLabel = releaseFilter.value ? 'Cross-Seed suchen (' + searchable.length + ')' : 'Cross-Seed suchen';
    action('search', searchLabel, trigger => search(trigger, searchable.map(file => file.id), scope));
    action('import', '.torrent hinzufügen', trigger => openImport({ title, series_scope: scope }, trigger));
    if (series) {
      action('nfo', 'NFOs prüfen', () => openNfo(info));
      action('nfo-repair', 'NFO aus Torrent', () => openNfoRepair('sonarr', info));
    }
    actions.append(buttons);
    return actions;
  }
  function showPanel(focusSelector = '') {
    if (activePanel) activePanel.remove();
    activePanel = null;
    const group = groups.find(g => g.info.series_id === expanded);
    for (const item of groups) item.tile.setAttribute('aria-expanded', String(item === group));
    if (!group) return;
    const { info, files, matches, seasons } = group;
    if (!seasons.includes(season)) season = (matches[0] || info).season;
    const relevant = matches.filter(file => file.season === season);
    const all = files.filter(file => file.season === season);
    const content = onlyOpen ? relevant : all;
    const panel = el('section', 'series-detail');
    panel.setAttribute('aria-label', info.series_title + ' · ' + seasonName(season));
    const head = el('div', 'series-head');
    const title = el('div', 'series-title');
    title.append(el('h3', '', info.series_title));
    if (group.allFormats) title.append(el('span', 'small muted', group.allFormats));
    const url = safeUrl(info.sonarr_url);
    if (url) {
      const link = el('a', 'series-link', 'In Sonarr öffnen ↗');
      link.href = url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      title.append(link);
    }
    const tabs = el('div', 'series-seasons');
    for (const id of seasons) {
      const tab = button(seasonName(id), 'button compact', () => { season = id; showPanel('[aria-pressed=true]'); });
      tab.setAttribute('aria-pressed', String(id === season));
      tabs.append(tab);
    }
    head.append(title, scopeActions(group));
    const currentSeason = el('div', 'series-scope-row');
    currentSeason.append(tabs, scopeActions(group, season));
    const sub = el('div', 'series-sub');
    const controls = el('div', 'series-title');
    const linked = all.filter(file => !file.noFile && classify(file, trackers) === 'linked');
    const summary = onlyOpen
      ? count(numberOfEpisodes(relevant), 'offene Folge', 'offene Folgen') + ' · ' + count(relevant.length, 'Datei', 'Dateien')
      : numberOfEpisodes(linked) + ' von ' + numberOfEpisodes(all) + ' verknüpft';
    controls.append(el('span', 'small muted', summary));
    controls.append(el('span', 'small muted', group.scopeFiles
      ? 'Die Cross-Seed-Suche nutzt die gewählte Release-Gruppe. Alle anderen Serien- und Staffelaktionen gelten für alle Gruppen.'
      : 'Der SHA-Scan umfasst alle Dateien der Serie oder Staffel. Hardlinks sind für bestätigte SHA-Kopien möglich.'));
    const toggle = el('label', 'episode-toggle');
    const check = el('input');
    check.type = 'checkbox';
    check.checked = onlyOpen;
    check.addEventListener('change', () => { onlyOpen = check.checked; showPanel('input'); });
    toggle.append(check, document.createTextNode('Nur offene Folgen'));
    sub.append(controls, toggle);
    const note = el('p', 'episode-action-note episode-note small muted');
    panel.append(head, currentSeason, sub, note);
    const selected = new Set(relevant);
    for (const file of content) panel.append(episodeRow(file, selected.has(file)));
    if (!content.length) panel.append(el('p', 'episode-empty small muted',
      all.some(f => !f.noFile && classify(f, trackers) !== 'linked') ? 'Keine offenen Folgen mit diesem Status.' :
      all.every(f => f.noFile) ? 'Für diese Staffel sind noch keine Dateien hinterlegt.' : 'Alle vorhandenen Dateien dieser Staffel sind verknüpft.'));
    if (files.some(file => !file.noFile && !canCheck(file))) panel.append(el('p', 'episode-note small muted', 'Die Cross-Seed-Suche überspringt Dateien ohne Pfad oder Größenangabe.'));
    activePanel = panel;
    placePanel();
    updateActions();
    if (focusSelector) panel.querySelector(focusSelector)?.focus({ preventScroll: true });
  }
  function updateActions() {
    if (!activePanel) return;
    const notes = new Set();
    const busy = isBusy(), searchEnabled = canSearch(), importEnabled = canImport(null);
    const job = data?.scan;
    const busyHint = job?.running && job.library === 'sonarr' && job.series_scope
      ? [job.movie_title, job.cancel_requested ? 'Abbruch läuft …' : phaseLabel(job.phase),
         job.total > 0 && (job.current || 0) + ' / ' + job.total].filter(Boolean).join(' · ')
      : 'Ein anderer Vorgang läuft.';
    let searchHint = '', importHint = '';
    if (!busy) {
      if (!searchEnabled) searchHint = data?.config?.qui_configured || data?.qui?.configured
        ? 'Die Cross-Seed-Suche ist gerade belegt.' : 'Für Cross-Seeds Qui und die Instanz in Settings einrichten.';
      if (!importEnabled) importHint = data?.config?.repair_enabled
        ? 'Torrent-Import gesperrt. Bitte Verbindung und offene Importe prüfen.'
        : 'Für .torrent-Importe die Schreibfunktionen in Settings aktivieren.';
    }
    activePanel.querySelectorAll('[data-scope-action]').forEach(node => {
      if (node.dataset.scopeAction.startsWith('nfo')) {
        node.disabled = !data?.config?.sonarr_configured;
        node.title = node.dataset.scopeAction === 'nfo' ? 'Sonarr → qBittorrent' : 'qBittorrent → Sonarr';
        return;
      }
      const type = node.dataset.scopeAction;
      let reason = '';
      if (node.dataset.empty) reason = 'Keine prüfbaren Dateien vorhanden.';
      else if (busy) reason = busyHint;
      else if (type === 'repair') {
        if (node.dataset.noCopies) reason = 'Keine bestätigten SHA-Kopien für die ausgewählten Tracker. Bei ungeprüften Dateien zuerst den SHA-Scan starten.';
        else if (!data.config.repair_enabled) reason = 'Schreibfunktionen in Settings aktivieren, um Hardlinks herzustellen.';
        else if (data.repair?.blocked) reason = 'Reparatur gesperrt. Bitte Sicherung prüfen.';
      } else if (type === 'search') reason = searchHint;
      else if (type === 'import') reason = importHint;
      node.disabled = !!reason;
      node.title = reason;
      if (reason && !node.dataset.empty && !node.dataset.noCopies) notes.add(reason);
    });
    activePanel.querySelectorAll('[data-episode-action]').forEach(node => {
      const type = node.dataset.episodeAction;
      node.disabled = busy || !data?.config?.sonarr_configured || (type === 'search' && !searchEnabled) ||
        (type === 'import' && !canImport(Number(node.dataset.fileId))) ||
        (type === 'repair' && (!data.config.repair_enabled || data.repair?.blocked));
      if (type === 'repair' && !data.config.repair_enabled) notes.add('Schreibfunktionen in Settings aktivieren, um Hardlinks herzustellen.');
      if (type === 'repair' && data.repair?.blocked) notes.add('Reparatur gesperrt. Bitte Sicherung prüfen.');
    });
    const note = activePanel.querySelector('.episode-action-note');
    note.textContent = [...notes].join(' ');
    note.hidden = !notes.size;
  }
  function render(next, selected, mode) {
    // Keep comparisons off the hot path for typing, toggling and in-flight requests.
    const snapshot = next?.config?.sonarr_configured ? next.sonarr_snapshot : null;
    const freshSignature = snapshot && snapshot !== data?.sonarr_snapshot ? JSON.stringify(snapshot) : snapshot ? snapshotSignature : '';
    data = next;
    trackers = selected;

    const filter = $('series-status').value;
    const query = $('series-search').value.trim().toLocaleLowerCase('de-DE');
    const movies = Array.isArray(snapshot?.movies) ? snapshot.movies : [];
    const current = () => JSON.stringify([selected.map(t => [t.id, t.name]), mode, filter, query, releaseFilter.value, data?.config?.sonarr_configured, data?.config?.sonarr_missing]);
    if (signature === current() && freshSignature === snapshotSignature) { updateActions(); placePanel(); return; }
    snapshotSignature = freshSignature;
    grid.replaceChildren();
    $('series-empty').hidden = true;
    const warnings = Array.isArray(snapshot?.warnings) ? snapshot.warnings : [];
    $('series-warnings').hidden = !warnings.length;
    $('series-warnings').querySelector('summary').textContent = count(warnings.length, 'Hinweis', 'Hinweise') + ' zum Scan';
    $('series-warnings').querySelector('ul').replaceChildren(...warnings.map(w => el('li', '', typeof w === 'string' ? w : w.message)));
    const byId = new Map();
    for (const file of movies) {
      if (!validFile(file)) continue;
      if (!byId.has(file.series_id)) byId.set(file.series_id, { info: file, files: [], matches: [] });
      const group = byId.get(file.series_id);
      group.files.push(file);
      if (['open', 'unknown'].includes(classify(file, selected))) group.matches.push(file);
    }
    for (const ep of Array.isArray(snapshot?.no_file_episodes) ? snapshot.no_file_episodes : []) {
      byId.get(ep.series_id)?.files.push({ season: ep.season, episodes: [ep], noFile: true });
    }
    const eligible = [...byId.values()].filter(group => group.matches.length);
    $('nav-series-count').textContent = snapshot && selected.length ? eligible.length.toLocaleString('de-DE') : '';
    groups = [];
    const includeLinked = filter === 'library' && selected.length > 0;
    const { candidates, files } = seriesBeforeRelease(includeLinked ? byId.values() : eligible, filter, query, selected, statusFor);
    const releaseGroup = ReleaseGroups.populate(releaseFilter, files, file => file.series_id);
    signature = current();
    for (const series of candidates) {
      const group = seriesForRelease(series, releaseGroup);
      if (!group || (!group.matches.length && !includeLinked)) continue;
      const order = (a, b) => a.season - b.season || a.episodes[0].number - b.episodes[0].number;
      group.files.sort(order);
      group.matches.sort(order);
      group.seasons = [...new Set(group.files.map(file => file.season))];
      groups.push(group);
    }
    groups.sort((a, b) => String(a.info.series_title).localeCompare(String(b.info.series_title), 'de', { numeric: true }));
    filtered = groups.flatMap(group => group.matches);
    searchIds = filtered.filter(canCheck).map(file => file.id);
    if (expanded !== null && !groups.some(group => group.info.series_id === expanded)) {
      expanded = groups[0]?.info.series_id;
      season = null;
    }
    if (onlyOpen && !groups.find(g => g.info.series_id === expanded)?.matches.some(f => f.season === season)) season = null;
    $('series-count').textContent = groups.length ? count(groups.length, 'Serie', 'Serien') + ' · ' + count(numberOfEpisodes(filtered), 'offene Folge', 'offene Folgen') : '';
    if (!data?.config?.sonarr_configured) empty('Sonarr verbinden', data?.config?.sonarr_missing?.length ? 'Bitte in Settings prüfen: ' + data.config.sonarr_missing.join(', ') : 'Trage die Sonarr-Adresse, den API-Key und den Serienordner in Settings ein.', 'settings');
    else if (!snapshot) empty('Bereit für den ersten Scan', 'Starte einen Scan, um deine Folgen mit den Torrent-Dateien abzugleichen.');
    else if (!selected.length) empty('Tracker auswählen', 'Wähle mindestens einen Tracker für den Abgleich aus.', 'trackers');
    else if (!byId.size) empty('Keine Seriendateien', 'Sonarr hat keine zugeordneten Episodendateien geliefert. Prüfe die Scan-Hinweise.');
    else if (!groups.length && releaseGroup) empty('Keine passenden Serien', 'Prüfe Release-Gruppe, Status und Suchbegriff.');
    else if (!groups.length) empty(query || filter !== 'all' ? 'Keine passenden Serien' : 'Keine offenen Folgen', includeLinked ? 'Prüfe den Suchbegriff.' : 'Wähle „Alle Serien inkl. verlinkter“, um auch bei vollständig verlinkten Serien NFOs zu prüfen.');
    else {
      const fragment = document.createDocumentFragment();
      groups.forEach(group => fragment.append(seriesTile(group)));
      grid.append(fragment);
    }
    if (groups.length && data?.config?.sonarr_configured) showPanel();
    else activePanel = null;
  }
  function onFilter() {
    onlyOpen = defaultOnlyOpen();
    selectionChanged();
  }
  $('series-search').addEventListener('input', onFilter);
  $('series-status').addEventListener('change', onFilter);
  releaseFilter.addEventListener('change', onFilter);
  $('series-cover-size').addEventListener('input', event => applySize(event.target.value, true));
  if (typeof ResizeObserver === 'function') new ResizeObserver(placePanel).observe(grid);
  else window.addEventListener('resize', placePanel);
  let size = null;
  try { size = window.localStorage.getItem(storageKey); } catch { /* Browser storage disabled */ }
  applySize(size);
  return { render, updateActions, selection: () => ({ ids: searchIds }) };
}

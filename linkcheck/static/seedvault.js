'use strict';

// A double episode conflicts with both singles, even across different sources.
function selectSeedVaultSource(selected, item, checked) {
  if (!checked) return selected.delete(item.id);
  for (const previous of selected.values()) {
    if (previous.key !== item.key) continue;
    if (item.library === 'radarr' || (previous.season === item.season && previous.episodes.some(n => item.episodes.includes(n)))) {
      selected.delete(previous.id);
    }
  }
  selected.set(item.id, item);
}

function seedVaultNeedsAlternate(item) {
  return item.status === 'other' || item.status === 'linked';
}

function seedVaultSources({ source_mode = 'categories', categories = [], tags = [] }) {
  if (source_mode === 'categories') return { categories };
  if (source_mode === 'tags') return { tags };
  return { categories, tags };
}

function seedVaultReady(config) {
  return Boolean(config?.enabled && Object.values(seedVaultSources(config)).every(names => names.length));
}

function seedVaultSourcePrompt(config) {
  const missing = Object.entries(seedVaultSources(config)).filter(([, names]) => !names.length)
    .map(([key]) => key === 'tags' ? 'einen Tag' : 'eine Kategorie');
  return 'Wähle zum Abgleichen mindestens ' + missing.join(' und ') + '.';
}

function seedVaultCanTransfer(config, library) {
  return Boolean(config[library + '_category'] || config[library + '_keep_category']);
}

function seedVaultSettings(draft) {
  // Keep hidden choices in the unsaved draft only. They must never broaden a scan or change tags.
  const { categories = [], tags = [] } = seedVaultSources(draft);
  const data = { ...draft, categories, tags };
  for (const library of ['radarr', 'sonarr']) {
    if (data[library + '_keep_category']) data[library + '_category'] = '';
    if (!seedVaultCanTransfer(data, library)) {
      data[library + '_add_tags'] = [];
      data[library + '_remove_tags'] = [];
    }
  }
  return data;
}

function seedVaultResultsPath(category, tag) {
  // The API distinguishes an omitted filter (all) from an empty name (none).
  let path = 'results?covers=1';
  if (category != null) path += '&category=' + encodeURIComponent(category);
  if (tag != null) path += '&tag=' + encodeURIComponent(tag);
  return path;
}

function appendSeedVaultMovieMatch(el, container, item) {
  if (!item.inferred_movie || !Number.isInteger(item.external_id) || item.external_id <= 0) return;
  const label = item.review_movie ? 'Vorschlag prüfen' : 'Automatisch zugeordnet';
  const line = el('p', 'small sv-destination', label + ' · ' + (item.display_title || item.inferred_movie) + ' (' + item.year + ') · ');
  const link = el('a', '', 'TMDB ' + item.external_id + ' ↗');
  link.href = 'https://www.themoviedb.org/movie/' + item.external_id + '?language=de-DE';
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  line.append(link);
  container.append(line);
  if (item.torrent_year) {
    container.append(el('p', 'small muted', 'Radarr bestätigt ' + item.torrent_year +
      ' aus dem Torrent als alternatives Jahr. Für die Bibliothek gilt ' + item.year + '.'));
  }
  if (item.review_movie) {
    container.append(el('p', 'small sv-warning', 'Im Torrent fehlen Jahr und Untertitel. Prüfe den vollständigen Filmtitel vor der Übernahme.'));
  }
}

function seedVaultChanges(entry) {
  const category = entry.category || 'Ohne Kategorie';
  const keep = entry.keep_category || entry.complete === false;
  const lines = ['Kategorie · ' + category + (keep ? ' (unverändert)' : ' → ' + entry.destination)];
  if (entry.complete === false) return lines;
  if (entry.add_tags?.length) lines.push('Tags hinzufügen · ' + entry.add_tags.join(', '));
  if (entry.remove_tags?.length) lines.push('Tags entfernen · ' + entry.remove_tags.join(', '));
  return lines;
}

function seedVaultTargetChoices(items, library, instances, scannedId) {
  const required = items.some(item => item.library === library && seedVaultNeedsAlternate(item));
  const choices = instances.filter(r => !required || r.id !== scannedId)
    .map(r => [r.id, r.name + (r.id === scannedId ? ' · Abgleich' : '')]);
  return { required, choices };
}

function seedVaultRequest(selected, drafts, targets = {}, defaults = {}) {
  return Array.from(selected.values(), item => {
    const choice = drafts.get(item.key);
    // Numeric library IDs are only authoritative for the scanned instance.
    const listed = item.arr_id && targets[item.library] === defaults[item.library];
    if (listed || !choice?.root || !choice.profile_id) return { id: item.id };
    const { profile_id, root, series_type } = choice;
    return { id: item.id, profile_id, root, series_type };
  });
}

function seedVaultVideoFormat(path) {
  return path?.match(/\.(mkv|mp4)$/i)?.[1].toUpperCase() || 'Video';
}

function appendSeedVaultFiles(el, panel, files) {
  const actions = { link: 'Hardlink erstellen', linked: 'Bereits verlinkt', replace: 'Identische Kopie durch Hardlink ersetzen', skip: 'Auslassen' };
  const types = { nfo: 'NFO', subtitle: 'Untertitel' };
  const isNewVideo = file => file.kind === 'video' && file.action === 'link';
  const naming = files.find(file => isNewVideo(file) && file.naming)?.naming;
  if (naming?.enabled) {
    const hint = files.some(file => file.naming?.suggestion?.includes('…')) ? ' „…“ steht für noch unbekannte Angaben.' : '';
    const originalSubs = naming.service === 'Radarr' &&
      files.some(file => file.kind === 'subtitle' && file.action === 'link' && !file.follows_naming);
    const extras = originalSubs ? 'Verlinkte NFOs und Untertitel behalten ihre Originalnamen.' : 'Verlinkte NFOs behalten ihren Originalnamen.';
    panel.append(el('p', 'small', naming.service + ' legt nach dem Scan die endgültigen Dateinamen der Videos fest.' + hint + ' Die Namen im Torrent bleiben erhalten. ' + extras));
  } else if (naming) {
    panel.append(el('p', 'small', 'Die Umbenennung in ' + naming.service + ' ist deaktiviert. Videodateien behalten ihre Namen.'));
  }
  for (const file of files) {
    const row = el('div', 'sv-paths');
    const type = file.kind === 'video' ? seedVaultVideoFormat(file.source || file.target) : types[file.kind];
    row.append(el('strong', '', [type, actions[file.action] || file.action].filter(Boolean).join(' · ')), el('p', 'muted', file.source));
    const rule = isNewVideo(file) && file.naming;
    if (rule?.enabled) {
      const directory = file.target.slice(0, Math.max(file.target.lastIndexOf('/'), file.target.lastIndexOf('\\')) + 1);
      row.append(el('p', '', '→ ' + directory),
        el('p', '', 'Vorläufiger Dateiname · ' + rule.service),
        el('p', 'sv-name', rule.suggestion || 'Wird nach dem Scan ermittelt'));
      const info = el('details');
      info.append(el('summary', 'muted', 'Benennungsregel und erster Hardlink'));
      if (rule.pattern) info.append(el('p', '', rule.pattern));
      info.append(el('p', '', file.target));
      row.append(info);
    } else if (file.action === 'link' && file.kind === 'subtitle' && file.follows_naming) {
      row.append(el('p', '', '→ Vorläufiger Name · ' + file.target), el('p', '', 'Der Untertitel übernimmt anschließend den endgültigen Namen der Videodatei.'));
    } else if (file.target) row.append(el('p', '', '→ ' + file.target));
    if (file.reason) row.append(el('p', '', file.reason));
    panel.append(row);
  }
}

function seedVaultPendingHeading(entries) {
  if (entries.every(entry => entry.tags_pending)) return 'Offene Tag-Änderungen';
  return entries.some(entry => entry.naming_pending || entry.tags_pending || entry.keep_category)
    ? 'Offene Übernahmen' : 'Offene Kategoriewechsel';
}

function seedVaultRetryLabel(entry) {
  if (entry.restore_link) return 'Hardlink wiederherstellen und fortsetzen';
  if (entry.tags_pending) return 'Tags erneut prüfen';
  if (entry.keep_category && !entry.naming_pending) return 'Übernahme erneut prüfen';
  if (entry.confirm_move && !entry.naming_pending) return 'Kategoriewechsel erlauben';
  return entry.naming_pending ? 'Benennung fortsetzen' : 'Kategoriewechsel wiederholen';
}

function seedVaultRetryRequest(entry) {
  const body = { retry_id: entry.retry_id };
  if (entry.restore_link) body.restore_link = true;
  if (entry.confirm_move) body.allow_move = true;
  return body;
}

function seedVaultSeederText(item, detailed = false) {
  const known = value => Number.isSafeInteger(value) && value >= 0;
  const total = known(item.seeders) ? item.seeders.toLocaleString('de-DE') + ' Seeder' : 'Seeder unbekannt';
  if (!detailed) return total;
  const swarm = known(item.seeders) ? total + ' im Schwarm' : total;
  return known(item.connected_seeders) ? swarm + ' · ' + item.connected_seeders.toLocaleString('de-DE') + ' verbunden' : swarm;
}

const seedVaultDiscKinds = { iso: 'ISO', bluray: 'Blu-ray', uhd: 'UHD Blu-ray', dvd: 'DVD', unknown: 'BDMV unklar' };
const seedVaultTorrentLabels = { recognized: 'Erkannt', unknown: 'Unklar', skipped: 'Übersprungen', error: 'Lesefehler' };

function seedVaultResolution(item) {
  const value = item.resolution?.toLowerCase();
  if (value === '4k' || value === 'uhd' || (!value && item.kind === 'uhd')) return '2160p';
  return value || 'unknown';
}

function seedVaultResolutionOptions(items, discs, torrents) {
  const values = new Set([...items, ...discs].map(seedVaultResolution));
  if (torrents.some(row => !row.items.length && !row.torrent.discs.length)) values.add('unknown');
  const height = value => parseInt(value, 10) || 0;
  return [...values].sort((a, b) => height(b) - height(a) || b.localeCompare(a));
}

function seedVaultMatchesMedia(item, resolution, releaseGroup) {
  return (!resolution || seedVaultResolution(item) === resolution) && ReleaseGroups.matches(item, releaseGroup);
}

function seedVaultFilterParts(parts, resolution, releaseGroup) {
  if (!resolution && !releaseGroup) return parts;
  return parts.map(part => ({ ...part, items: part.items.filter(item => seedVaultMatchesMedia(item, resolution, releaseGroup)) }))
    .filter(part => part.items.length);
}

function renderSeedVaultStats($, el, stats) {
  const inventory = stats.torrents;
  $('sv-torrents').textContent = inventory ? inventory.total.toLocaleString('de-DE') : '–';
  const filters = $('sv-torrent-filters');
  filters.replaceChildren();
  if (inventory) {
    for (const [status, label] of Object.entries({ total: 'Alle', ...seedVaultTorrentLabels })) {
      const filter = el('button', 'button compact', label);
      filter.type = 'button';
      filter.dataset.status = status;
      filter.setAttribute('aria-controls', 'sv-list');
      filter.append(el('strong', '', inventory[status].toLocaleString('de-DE')));
      filters.append(filter);
    }
  }
  for (const key of ['movies', 'series', 'seasons', 'episodes']) {
    $('sv-' + key).textContent = stats[key].total.toLocaleString('de-DE');
  }
  $('sv-disc-total').textContent = Object.values(stats.discs).reduce((a, b) => a + b, 0).toLocaleString('de-DE');
  const discs = $('sv-disc-stats');
  discs.replaceChildren();
  for (const [key, name] of Object.entries(seedVaultDiscKinds)) {
    if (key === 'unknown' && !stats.discs.unknown) continue;
    const row = el('button');
    row.type = 'button';
    row.dataset.kind = 'disc-' + key;
    row.setAttribute('aria-controls', 'sv-list');
    row.append(el('span', '', name), el('strong', '', (stats.discs[key] || 0).toLocaleString('de-DE')));
    discs.append(row);
  }
}

// Start with the client inventory. A torrent may have no media rows at all, or many.
function seedVaultTorrentRows(torrents, items, discs = []) {
  const byHash = new Map();
  const byPath = new Map(discs.map(disc => [disc.path, disc]));
  const films = new Map();
  for (const item of items) {
    if (!item.hash) continue;
    if (!byHash.has(item.hash)) byHash.set(item.hash, []);
    byHash.get(item.hash).push(item);
    if (item.library === 'radarr' && item.key) {
      if (!films.has(item.key)) films.set(item.key, new Set());
      films.get(item.key).add(item.hash);
    }
  }
  const collator = new Intl.Collator('de', { numeric: true });
  return torrents.map(torrent => {
    const files = byHash.get(torrent.hash) || [];
    const first = files.find(item => item.key);
    // Two torrents may point at the same disc. In the inventory each keeps its own name.
    const media = [...files, ...torrent.discs.map(disc => ({ ...(byPath.get(disc.path) || disc), torrent: torrent.name }))];
    const resolutions = new Set(media.map(seedVaultResolution));
    if (!media.length) resolutions.add('unknown');
    return { torrent, items: files, first, releases: films.get(first?.key)?.size, resolutions,
      media: media.length ? media : [torrent] };
  }).sort((a, b) => collator.compare(a.torrent.name, b.torrent.name));
}

function seedVaultFilterTorrents(rows, status, search, title, episodeName, resolution = '', releaseGroup = '') {
  const matches = fields => fields.join(' ').toLowerCase().includes(search);
  return rows.filter(({ torrent, items, media }) => {
    if (status !== 'total' && torrent.status !== status) return false;
    if ((resolution || releaseGroup) && !media.some(item => seedVaultMatchesMedia(item, resolution, releaseGroup))) return false;
    return !search || matches([torrent.name, torrent.category, ...(torrent.tags || []), torrent.hash, torrent.reason]) ||
      items.some(item => matches([title(item), item.title, episodeName(item), item.relative_path, item.reason])) ||
      torrent.discs.some(disc => matches([disc.path, seedVaultDiscKinds[disc.kind]]));
  });
}

// Keep each torrent's actions separate when several releases cover the same season.
function seedVaultMediaRows(sources, type) {
  if (!['series', 'season', 'episodes'].includes(type)) return sources;
  const rows = new Map();
  for (const group of sources) {
    const first = group.items[0];
    if (first.library !== 'sonarr' || !first.key || first.season == null) continue;
    const add = (part, number) => {
      const key = JSON.stringify([first.key, type === 'series' ? null : first.season, number]);
      if (!rows.has(key)) rows.set(key, { first, number, parts: [] });
      rows.get(key).parts.push(part);
    };
    if (type !== 'episodes') add(group);
    else for (const item of group.items) {
      // An episode in a pack selects just its own file. A double episode keeps
      // the same file ID in both rows and can only enter the transfer once.
      for (const number of item.episodes) add({ items: [item], source: group.source, number }, number);
    }
  }
  const result = [...rows.values()];
  if (type === 'episodes') {
    const collator = new Intl.Collator('de', { numeric: true });
    result.sort((a, b) => collator.compare(a.first.title, b.first.title) || a.first.year - b.first.year ||
      a.first.season - b.first.season || a.number - b.number);
  }
  return result.map(row => row.number != null && row.parts.length === 1 ? row.parts[0] : row);
}

function seedVaultDiscName(disc) {
  const parts = disc.path.split(/[\\/]/);
  return disc.title || (disc.kind === 'iso' ? parts.at(-1) : parts.at(-2)) || disc.path;
}

function seedVaultDiscInfo(disc) {
  return [disc.season != null && 'Staffel ' + disc.season, disc.disc_number && 'Disc ' + disc.disc_number,
    disc.resolution].filter(Boolean);
}

function seedVaultDiscRows(discs, type, search, displayName = seedVaultDiscName, resolution = '', releaseGroup = '') {
  const collator = new Intl.Collator('de', { numeric: true });
  return discs.filter(disc => (type === 'discs' || type === 'disc-' + disc.kind) &&
    seedVaultMatchesMedia(disc, resolution, releaseGroup) &&
    [displayName(disc), disc.title, disc.year, ...seedVaultDiscInfo(disc), disc.torrent_name, disc.path,
      seedVaultDiscKinds[disc.kind], ...disc.categories, ...(disc.tags || [])].join(' ').toLowerCase().includes(search))
    .sort((a, b) => collator.compare(displayName(a), displayName(b)) || a.year - b.year ||
      a.season - b.season || a.disc_number - b.disc_number || collator.compare(a.path, b.path));
}

function seedVaultCoverRows(sources, type) {
  if (['season', 'episodes'].includes(type)) {
    return seedVaultMediaRows(sources, type).map(part => part.parts ? part :
      { first: part.items[0], parts: [part], number: part.number });
  }
  const rows = new Map();
  for (const part of sources) {
    const first = part.items[0];
    if (type === 'series' && (first.library !== 'sonarr' || !first.key)) continue;
    // Keep unidentified releases distinct. Multiple versions share a cover, never a selection.
    const key = first.key || first.id;
    if (!rows.has(key)) rows.set(key, { first, parts: [] });
    rows.get(key).parts.push(part);
  }
  return [...rows.values()];
}

// Count distinct releases before narrowing the visible and selectable files.
function seedVaultMatchingReleases(rows, matches, resolution, releaseGroup) {
  const result = [];
  for (const { first, parts } of rows) {
    if (!parts.some(part => part.items[0].hash !== first.hash)) continue;
    const visible = seedVaultFilterParts(parts, resolution, releaseGroup);
    if (visible.some(part => part.items.some(matches))) result.push({ first: visible[0].items[0], parts: visible });
  }
  return result;
}

function seedVaultMultiReleaseMovies(sources, matches, resolution, releaseGroup) {
  const movies = sources.filter(({ items: [first] }) => first.library === 'radarr' && first.key && first.hash);
  return seedVaultMatchingReleases(seedVaultCoverRows(movies, 'movie'), matches, resolution, releaseGroup);
}

function seedVaultMultiReleaseSeasons(sources, matches, resolution, releaseGroup) {
  // The scan marks packs per torrent. Check the original files for this season
  // even when a status filter or an existing link hides some of its episodes.
  const packs = sources.filter(({ items: [first], source }) =>
    first.library === 'sonarr' && first.pack && first.hash &&
    new Set(source.flatMap(item => item.episodes)).size > 1);
  return seedVaultMatchingReleases(seedVaultMediaRows(packs, 'season'), matches, resolution, releaseGroup);
}

function seedVaultReleaseRows(movies, seasons, type, covers) {
  if (type === 'series') return seedVaultMediaRows(seasons.flatMap(row => row.parts), 'series');
  const rows = [...movies, ...seasons];
  if (movies.length && seasons.length) {
    const collator = new Intl.Collator('de', { numeric: true });
    rows.sort((a, b) => collator.compare(a.first.title, b.first.title));
  }
  // In list view a film has a row per release, a season expands to its packs.
  return covers ? rows : rows.flatMap(row => row.first.library === 'radarr' ? row.parts : [row]);
}

function seedVaultRowFiles(row) {
  return row.parts ? row.parts.flatMap(part => part.items) : row.items;
}

// Multi-release search keeps all sources of a matching title together. A group
// must have its own match, even when a different release brought the title in.
function seedVaultReleaseMenu(select, rows, matches, listMovies) {
  if (!matches) return ReleaseGroups.populateRows(select, rows, seedVaultRowFiles);
  const movieGroups = new Map();
  for (const movie of listMovies) {
    // In list view each source of the matching group gets its own movie row.
    const hits = seedVaultRowFiles(movie).filter(matches);
    movieGroups.set(movie.first.key, new Set(hits.map(ReleaseGroups.key)));
  }
  return ReleaseGroups.populateRows(select, rows, row => {
    if (row.parts) return seedVaultRowFiles(row).filter(matches);
    const groups = movieGroups.get(row.items[0].key);
    return row.items.filter(item => groups.has(ReleaseGroups.key(item)));
  });
}

function seedVaultSwarm(parts) {
  if (parts.length === 1) return seedVaultSeederText(parts[0].items[0]);
  // Counts refer to individual swarms. Adding them would count a seeder more than once.
  const counts = parts.map(part => part.items[0].seeders);
  if (!counts.every(n => Number.isSafeInteger(n) && n >= 0)) return 'Seeder je Quelle';
  const low = Math.min(...counts), high = Math.max(...counts);
  return low === high ? seedVaultSeederText(parts[0].items[0]) :
    low.toLocaleString('de-DE') + '–' + high.toLocaleString('de-DE') + ' Seeder';
}

function seedVaultPosters(base, el) {
  // Keep decoded images only for the duration of a synchronous grid rebuild.
  // An image may move to another card only after the server confirms the same URL.
  const ready = new Map();
  function rebuild(list, draw) {
    for (const image of list.querySelectorAll('img.poster-image')) {
      if (!image.complete || !image.naturalWidth) continue;
      const url = image.getAttribute('src');
      if (!ready.has(url)) ready.set(url, []);
      ready.get(url).push(image);
    }
    try { draw(); } finally { ready.clear(); }
  }
  function render(container, token, { lazy = false, onLoad, onError } = {}) {
    const url = /^[a-f0-9]{64}$/.test(token) ? base + token : '';
    const current = container.querySelector('img');
    if (url && current?.getAttribute('src') === url) {
      if (current.complete && current.naturalWidth) onLoad();
      return;
    }
    current?.remove();
    if (!url) return;
    const cached = ready.get(url)?.pop();
    if (cached) {
      container.append(cached);
      onLoad();
      return;
    }
    const image = el('img', 'poster-image');
    image.loading = lazy ? 'lazy' : 'eager';
    image.decoding = 'async';
    image.alt = '';
    image.onload = () => {
      image.onload = image.onerror = null;
      if (image.parentNode === container) onLoad();
    };
    image.onerror = () => {
      image.onload = image.onerror = null;
      if (image.parentNode !== container) return;
      image.remove();
      onError?.();
    };
    image.src = url;
    container.append(image);
  }
  return { rebuild, render };
}

function createSeedVault({ $, el, api, errorText, state, settingsView, formatBytes, formatDate, libraryName, returnFocus, refresh, coverSizes, validCoverSize }) {
  const base = '/api/seedvault/';
  const posters = seedVaultPosters(base + 'posters/', el);
  const libraries = ['radarr', 'sonarr'];
  const actionLabels = { scan: 'Bestand abgleichen', preview: 'Vorschau prüfen', apply: 'In die Bibliothek übernehmen', retry: 'Übernahme fortsetzen' };
  const labels = { linked: 'Verlinkt', copy: 'Kopie', unlisted: 'Nicht gelistet', missing: 'Datei fehlt', other: 'Andere Version', unknown: 'Unklar' };
  const kinds = { movie: 'Film', episode: 'Einzelfolge', pack: 'Staffelpack', unknown: 'Unklar' };
  const count = n => Number(n).toLocaleString('de-DE');
  const selected = new Map(), drafts = new Map(), groupButtons = new Map();
  const releaseFilter = $('sv-multiple-releases');
  const packFilter = $('sv-multiple-packs');
  const resolutionFilter = $('sv-resolution');
  const groupFilter = $('sv-release-group');
  const sourceFilters = [$('sv-category'), $('sv-tag')];
  const dialog = $('sv-dialog');
  const detailsDialog = $('sv-details');
  const bindings = new Map(), cards = new Map();
  const preference = (key, value) => {
    try {
      const name = 'xelavie-link-check.seedvault.' + key;
      if (value === undefined) return localStorage.getItem(name);
      localStorage.setItem(name, value);
    } catch { /* The controls still work without browser storage. */ }
  };
  let coverView = preference('view') !== 'list';
  let metadata = {}, metadataTimer, metadataRequest = 0, detailsTrigger;
  function resize(value) {
    const index = validCoverSize(value), size = coverSizes[index];
    $('sv-cover-size').value = String(index);
    $('sv-cover-size').setAttribute('aria-valuetext', size.label);
    $('sv-cover-size-label').textContent = size.label;
    $('sv-list').style.setProperty('--poster-min-width', size.width + 'px');
  }
  resize(preference('size'));
  $('sv-cover-size').addEventListener('input', event => {
    resize(event.target.value);
    preference('size', event.target.value);
  });
  for (const id of ['sv-covers', 'sv-rows']) {
    $(id).addEventListener('click', () => {
      coverView = id === 'sv-covers';
      preference('view', coverView ? 'covers' : 'list');
      filter();
    });
  }
  let config, options, report, job = {}, draft, saving = false, launching = false, loading = false;
  let transferTargets, transferOptions, transferRequest = 0;
  const instanceRows = library => state.data?.instances?.[library] || [];
  const multi = library => Boolean(config?.targets && instanceRows(library).length > 1);
  const instanceName = (library, targets) => {
    const row = instanceRows(library).find(r => r.id === targets?.[library]);
    return libraryName(library) + (row && multi(library) ? ' · ' + row.name : '');
  };
  const optionsPath = targets => base + 'options' + (targets ? '?' + new URLSearchParams(targets) : '');
  let generation = 0, reportRequest = 0, statusRequest = 0, optionsRequest = 0, timer;
  let groups = [], visible = [], mode, reviewToken, statusKey;
  let activeKind = '', torrentStatus = 'total', mediaSearch = '', torrentRows = [];
  const busy = () => launching || job.running || (state.data?.scan?.running && state.data.scan.kind !== 'seedvault');
  const writesEnabled = () => state.data?.config?.repair_enabled === true;
  const button = (text, fn, css = 'secondary') => {
    const node = el('button', 'button compact ' + css, text);
    node.type = 'button';
    node.addEventListener('click', fn);
    return node;
  };
  function notice(id, text) {
    $(id).textContent = text || '';
    $(id).hidden = !text;
  }
  function field(container, caption, control) {
    const label = el('label', 'sv-field', caption);
    label.append(control);
    container.append(label);
    return control;
  }
  function picker(container, caption, choices, value, empty, changed) {
    const select = field(container, caption, el('select'));
    if (empty) select.add(new Option(empty, ''));
    choices.forEach(([key, text]) => select.add(new Option(text, key)));
    if (value && !choices.some(([key]) => key === value)) select.add(new Option(value + ' · nicht verfügbar', value));
    select.value = value || '';
    select.required = Boolean(empty);
    select.addEventListener('change', () => changed(select.value));
    return select;
  }
  function profileFields(container, entry, source = options) {
    const library = source?.[entry.library];
    const fields = el('div', 'sv-grid');
    picker(fields, 'Qualitätsprofil', (library?.profiles || []).map(p => [p.id, p.name]), entry.profile_id,
      'Profil wählen', id => { entry.profile_id = Number(id); });
    if (entry.library === 'sonarr') picker(fields, 'Serientyp',
      [['standard', 'Standard'], ['anime', 'Anime'], ['daily', 'Täglich']], entry.series_type, '', type => { entry.series_type = type; });
    picker(fields, 'Bibliotheksordner', (library?.roots || []).map(path => [path, path]), entry.root,
      'Ordner wählen', path => { entry.root = path; });
    container.append(fields);
  }

  // Keep the draft independent of the saved connection and the active result filters.
  function preferencesChanged(dirty = true) {
    $('settings-tab-vault').classList.toggle('has-changes', dirty);
    $('sv-unsaved-hint').hidden = !dirty;
    $('sv-save-info').textContent = dirty ? 'Ungespeicherte Änderungen' : '';
  }
  function renderInstances() {
    const area = $('sv-instance-fields');
    area.replaceChildren();
    $('sv-instances').hidden = !libraries.some(multi);
    for (const library of libraries.filter(multi)) {
      const choices = instanceRows(library).map(r => [r.id, r.name]);
      const select = picker(area, libraryName(library), choices, draft.targets[library], '', id => {
        loadOptions(library, id);
      });
      select.disabled = !draft.enabled || $('sv-options').disabled;
    }
  }
  function renderPresets() {
    const area = $('sv-presets');
    area.replaceChildren();
    for (const library of libraries) {
      const row = el('div', 'sv-row');
      row.append(el('strong', 'sv-grow', instanceName(library, draft.targets)), button('+ Vorlage', () => {
        draft.presets.push({ name: '', library, profile_id: null, root: '', series_type: 'standard' });
        preferencesChanged();
        renderPresets();
        area.querySelectorAll('input[data-service="' + library + '"]').item(draft.presets.filter(x => x.library === library).length - 1).focus();
      }));
      area.append(row);
      for (const entry of draft.presets.filter(x => x.library === library)) {
        const card = el('div', 'sv-panel');
        const head = el('div', 'sv-row');
        const input = field(head, 'Name der Vorlage', el('input'));
        input.dataset.service = library;
        input.value = entry.name;
        input.required = true;
        input.maxLength = 100;
        input.placeholder = 'z. B. Anime';
        input.addEventListener('input', () => { entry.name = input.value; });
        head.append(button('Entfernen', () => {
          draft.presets.splice(draft.presets.indexOf(entry), 1);
          preferencesChanged();
          renderPresets();
        }, 'quiet'));
        card.append(head);
        profileFields(card, entry);
        area.append(card);
      }
    }
  }
  function sourceChoices(key, caption) {
    const group = el('div', 'sv-source-group');
    group.setAttribute('role', 'group');
    group.setAttribute('aria-label', caption);
    const head = el('div', 'sv-row');
    const total = el('span', 'small muted');
    total.setAttribute('role', 'status');
    const updateTotal = () => { total.textContent = count(draft[key].length) + ' ausgewählt'; };
    updateTotal();
    head.append(el('strong', 'sv-grow', caption), total);
    const grid = el('div', 'sv-source-choices');
    const available = new Set(options?.[key] || []);
    const names = new Set([...draft[key], ...available]);
    if (names.size > 12) {
      const search = el('input');
      search.type = 'search';
      search.placeholder = caption + ' filtern …';
      search.setAttribute('aria-label', caption + ' filtern');
      search.addEventListener('keydown', event => { if (event.key === 'Enter') event.preventDefault(); });
      search.addEventListener('input', event => {
        event.stopPropagation(); // Filtering choices is not a settings edit.
        const query = search.value.trim().toLowerCase();
        for (const label of grid.children) label.hidden = !label.textContent.toLowerCase().includes(query);
      });
      head.append(search);
    }
    for (const name of names) {
      const label = el('label', 'settings-checkbox');
      const box = el('input');
      box.type = 'checkbox';
      box.value = name;
      box.checked = draft[key].includes(name);
      box.addEventListener('change', () => {
        draft[key] = box.checked ? [...draft[key], name] : draft[key].filter(x => x !== name);
        updateTotal();
        if (key === 'categories') renderTargets();
      });
      label.append(box, el('span', '', name + (options && !available.has(name) ? ' · nicht verfügbar' : '')));
      grid.append(label);
    }
    group.append(head, grid);
    if (options && !names.size) group.append(el('p', 'small muted', 'Die Verbindung meldet keine ' + caption + '.'));
    return group;
  }
  function renderSources() {
    const mode = draft.source_mode || 'categories';
    $('sv-source-mode').value = mode;
    $('sv-source-hint').textContent = {
      categories: 'Eine der ausgewählten Kategorien genügt.',
      tags: 'Ein ausgewählter Tag genügt. Zielkategorien sind ausgeschlossen.',
      any: 'Wähle mindestens eine Kategorie und einen Tag. Pro Torrent genügt ein Treffer in einer der beiden Gruppen. Zielkategorien sind ausgeschlossen.',
      both: 'Ein Torrent muss zu einer ausgewählten Kategorie gehören und mindestens einen ausgewählten Tag haben.'
    }[mode];
    const sources = seedVaultSources(draft);
    const area = $('sv-sources');
    area.replaceChildren();
    if (sources.categories) area.append(sourceChoices('categories', 'Kategorien'));
    if (sources.tags) area.append(sourceChoices('tags', 'Tags'));
    renderTargets();
  }
  function renderTagActions(area, library) {
    area.replaceChildren();
    if (!seedVaultCanTransfer(draft, library)) return;
    renderTorrentTagFields({
      area, el, prefix: 'sv-' + library, caption: libraryName(library), names: options?.tags,
      rules: { add_tags: draft[library + '_add_tags'] || [], remove_tags: draft[library + '_remove_tags'] || [] },
      change(key, tags) {
        draft[library + '_' + key] = tags;
        preferencesChanged();
        renderTagActions(area, library);
      }
    });
  }
  function renderTargets() {
    const area = $('sv-targets');
    area.replaceChildren();
    const { categories = [] } = seedVaultSources(draft);
    const available = (options?.categories || []).filter(name => !categories.includes(name));
    for (const library of libraries) {
      const key = library + '_category', keep = library + '_keep_category';
      if (categories.includes(draft[key])) draft[key] = '';
      const column = el('div');
      const actions = el('div', 'sv-grid sv-tag-actions');
      // Separate the action from actual category names, including a category called "keep".
      const choices = [['keep', 'Kategorie beibehalten'], ...available.map(name => ['category:' + name, name])];
      if (draft[key] && !available.includes(draft[key])) choices.push(['category:' + draft[key], draft[key] + ' · nicht verfügbar']);
      const current = draft[keep] ? 'keep' : draft[key] ? 'category:' + draft[key] : '';
      const select = picker(column, libraryName(library), choices, current, 'Nur abgleichen', value => {
        draft[keep] = value === 'keep';
        draft[key] = value.startsWith('category:') ? value.slice('category:'.length) : '';
        renderTagActions(actions, library);
      });
      select.required = false;
      select.id = 'sv-' + library + '-category';
      renderTagActions(actions, library);
      column.append(actions);
      area.append(column);
    }
  }
  function renderPreferences() {
    $('sv-enable').checked = draft.enabled;
    $('sv-preferences').hidden = !draft.enabled;
    renderSources();
    renderPresets();
    $('sv-preferences').querySelectorAll('input,select').forEach(control => { control.disabled = !draft.enabled; });
    renderInstances();
  }
  async function loadOptions(library, id) {
    const request = ++optionsRequest;
    const targets = library ? { ...draft.targets, [library]: id } : draft.targets;
    $('sv-options-info').textContent = 'Kategorien, Tags, Profile und Ordner werden geladen …';
    $('sv-options').disabled = true;
    $('sv-instance-fields').querySelectorAll('select').forEach(node => { node.disabled = true; });
    $('sv-save').disabled = true;
    try {
      const data = await api(optionsPath(targets));
      if (request !== optionsRequest) return;
      if (library) {
        const presets = rows => rows.filter(p => p.library === library);
        const saved = draft.targets[library] === config.targets[library] ? config : options;
        if (JSON.stringify(presets(draft.presets)) !== JSON.stringify(presets(saved?.presets || []))) {
          $('sv-options-info').textContent = 'Speichere zuerst die geänderten Vorlagen für ' + instanceName(library, draft.targets) + '.';
          return;
        }
        draft.targets = targets;
        draft.presets = draft.presets.filter(p => p.library !== library).concat(presets(data.presets || []).map(p => ({ ...p })));
      }
      options = data;
      $('sv-options-info').textContent = (data.warnings || []).join(' ');
      if (draft) renderPreferences();
    } catch (error) {
      if (request !== optionsRequest) return;
      $('sv-options-info').textContent = errorText(error);
    } finally {
      if (request === optionsRequest) {
        $('sv-options').disabled = false;
        renderInstances();
        updateControls();
      }
    }
  }
  function setConfig(data) {
    config = data;
    draft = { categories: [], tags: [], ...JSON.parse(JSON.stringify(config)) };
    preferencesChanged(false);
    $('nav-seedvault').hidden = !config.enabled;
    for (const select of sourceFilters) {
      select.replaceChildren();
      select.hidden = true;
    }
    $('sv-fields').disabled = false;
    renderPreferences();
    updateControls();
  }
  async function connectionChanged() {
    const request = ++generation;
    resetMetadata();
    $('sv-list').replaceChildren();
    reportRequest++; optionsRequest++; statusRequest++; transferRequest++;
    clearTimeout(timer);
    selected.clear(); drafts.clear();
    config = options = report = draft = statusKey = null;
    job = {};
    loading = false;
    $('sv-report').hidden = true;
    $('sv-fields').disabled = true;
    $('sv-options').disabled = false;
    $('sv-options-info').textContent = '';
    $('sv-save-info').textContent = '';
    $('nav-seedvault').hidden = true;
    $('sv-outcome').replaceChildren();
    $('sv-pending').replaceChildren();
    notice('sv-settings-error', '');
    try {
      const data = await api(base + 'settings');
      if (request !== generation) return;
      setConfig(data);
      navigate();
    } catch (error) {
      if (request !== generation) return;
      notice('sv-settings-error', errorText(error));
      notice('sv-error', errorText(error));
    }
  }
  $('sv-enable').addEventListener('change', () => {
    draft.enabled = $('sv-enable').checked;
    renderPreferences();
    if (draft.enabled && !options) loadOptions();
  });
  $('sv-source-mode').addEventListener('change', event => {
    draft.source_mode = event.target.value;
    renderSources();
  });
  $('sv-options').addEventListener('click', () => loadOptions());
  $('sv-settings').addEventListener('input', () => preferencesChanged());
  $('sv-settings').addEventListener('submit', async event => {
    event.preventDefault();
    if (saving || !draft || $('sv-options').disabled) return;
    if (settingsView.dirty || settingsView.busy) return notice('sv-settings-error', 'Speichere zuerst die Änderungen an den Verbindungen.');
    const request = generation;
    saving = true;
    $('sv-fields').disabled = true;
    notice('sv-settings-error', '');
    try {
      const data = await api(base + 'settings', 'POST', draft.enabled ? seedVaultSettings(draft) : { ...config, enabled: false });
      if (request !== generation) return;
      statusRequest++; reportRequest++;
      resetMetadata();
      $('sv-list').replaceChildren();
      job = {}; report = statusKey = null; loading = false;
      selected.clear(); drafts.clear();
      $('sv-report').hidden = true;
      $('sv-pending').replaceChildren(); $('sv-outcome').replaceChildren();
      if (state.data) state.data.seedvault_open_count = null;
      setConfig(data);
      refresh();
      $('sv-save-info').textContent = data.enabled && !seedVaultReady(data) ? 'Gespeichert. ' + seedVaultSourcePrompt(data) : 'SeedVault gespeichert.';
      if (state.page !== 'settings') navigate();
    } catch (error) {
      if (request === generation) notice('sv-settings-error', errorText(error));
    } finally {
      saving = false;
      $('sv-fields').disabled = !config;
    }
  });

  function updateControls() {
    const ready = seedVaultReady(config);
    const targetsReady = ready && libraries.every(library => seedVaultCanTransfer(config, library));
    $('sv-configure').hidden = !config || (targetsReady && writesEnabled());
    $('sv-scan').disabled = !ready || busy() || loading;
    for (const select of sourceFilters) select.disabled = busy();
    $('sv-operation').hidden = !job.running;
    $('sv-busy').hidden = !job.running;
    const open = state.data?.seedvault_open_count;
    const badge = $('nav-seedvault-count');
    badge.hidden = Boolean(job.running) || !Number.isSafeInteger(open);
    badge.textContent = badge.hidden ? '' : count(open);
    $('sv-cancel').hidden = !['scan', 'preview'].includes(job.action);
    $('sv-cancel').disabled = launching;
    $('sv-save').disabled = Boolean(busy() || $('sv-options').disabled);
    $('sv-prepare').disabled = busy() || !selected.size || !writesEnabled();
    $('sv-clear').hidden = !selected.size || $('sv-prepare').hidden;
    $('sv-clear').disabled = busy();
    $('sv-prepare').textContent = selected.size ? 'Übernahme vorbereiten (' + count(selected.size) + ')' : 'Übernahme vorbereiten';
    $('sv-details-prepare').textContent = $('sv-prepare').textContent;
    $('sv-details-prepare').disabled = $('sv-prepare').disabled;
    document.querySelectorAll('.sv-file input, [data-vault-retry]').forEach(node => {
      node.disabled = Boolean(busy()) || !writesEnabled();
    });
    for (const node of groupButtons.keys()) node.disabled = Boolean(busy()) || !writesEnabled();
    if (!config) return;
    let summary;
    if (!config.enabled) summary = 'SeedVault ist deaktiviert.';
    else if (!ready) summary = seedVaultSourcePrompt(config);
    else if (loading) summary = 'Bestand wird geladen …';
    else {
      const { categories, tags } = seedVaultSources(config);
      const sources = [
        categories && (categories.length === 1 ? categories[0] : count(categories.length) + ' Kategorien'),
        tags && (tags.length === 1 ? 'Tag „' + tags[0] + '“' : count(tags.length) + ' Tags')
      ].filter(Boolean).join(config.source_mode === 'both' ? ' und ' : ' oder ');
      summary = sources + ' · ' + (report?.scanned_at ? 'Letzter Abgleich ' + formatDate(report.scanned_at) : 'Noch kein Abgleich für diese Auswahl.');
      if (!writesEnabled()) summary += ' Für die Übernahme sind Schreibfunktionen erforderlich.';
      else if (!targetsReady) summary += ' Für die Übernahme pro Dienst eine Kategorie wählen oder beibehalten.';
    }
    if (libraries.some(multi)) summary = libraries.map(lib => instanceName(lib, config.targets)).join(' / ') + ' · ' + summary;
    $('sv-summary').textContent = summary;
    $('sv-linked-filter').hidden = !libraries.some(multi);
    if ($('sv-linked-filter').hidden && $('sv-status').value === 'linked') $('sv-status').value = '';
  }

  function kind(item) {
    return item.library === 'radarr' ? 'movie' : item.library === 'sonarr' ? (item.pack ? 'pack' : 'episode') : 'unknown';
  }
  function displayName(item) {
    if (item.inferred_movie) return item.display_title || item.inferred_movie;
    return metadata[item.key || item.cover_key]?.title || item.display_title ||
      (item.path ? seedVaultDiscName(item) : item.title || item.torrent);
  }
  function appendTags(container, item) {
    if (!item.tags?.length) return;
    const row = el('div', 'sv-torrent-tags small');
    row.append(el('span', 'muted', 'Tags'));
    for (const tag of item.tags) row.append(el('span', 'sv-tag', tag));
    container.append(row);
  }
  function categoryName(category) {
    return category || 'Ohne Kategorie';
  }
  function title(item) {
    const match = metadata[item.key || item.cover_key];
    const year = match?.year || item.year;
    return displayName(item) + (year ? ' (' + year + ')' : '');
  }
  function episodeName(item) {
    const pad = n => String(n).padStart(2, '0');
    return item.season == null ? '' : 'S' + pad(item.season) + item.episodes.map(n => 'E' + pad(n)).join('');
  }
  function seriesScope(items) {
    const seasons = new Set(items.map(item => item.season)).size;
    const episodes = new Set(items.flatMap(item => item.episodes.map(n => item.season + ':' + n))).size;
    return [seasons === 1 ? 'Staffel ' + items[0].season : count(seasons) + ' Staffeln',
      count(episodes) + (episodes === 1 ? ' Episode' : ' Episoden')];
  }
  function eligible(item) {
    return seedVaultCanTransfer(config, item.library) && (seedVaultNeedsAlternate(item) ? multi(item.library) : item.ready);
  }
  function syncSelection() {
    document.querySelectorAll('.sv-file input').forEach(box => { box.checked = selected.has(box.value); });
    for (const [node, items] of groupButtons) {
      const all = items.every(item => selected.has(item.id));
      node.textContent = all ? 'Abwählen' : 'Auswählen';
      node.setAttribute('aria-pressed', String(all));
    }
    for (const [card, items] of cards) card.classList.toggle('is-selected', items.some(item => selected.has(item.id)));
    updateControls();
  }
  function selectButton(ready) {
    const choose = button('Auswählen', () => {
      const checked = !ready.every(item => selected.has(item.id));
      ready.forEach(item => selectSeedVaultSource(selected, item, checked));
      syncSelection();
    });
    groupButtons.set(choose, ready);
    return choose;
  }

  // Only refresh title and artwork nodes while lookups finish. Rebuilding the list
  // here would close open episodes, lose focus or change the current scroll position.
  function bindMetadata(node, item, render) {
    const key = item.key || item.cover_key;
    bindings.set(node, { key, render });
    render(metadata[key]);
  }
  function resetMetadata() {
    clearTimeout(metadataTimer);
    metadataRequest++;
    metadata = {};
    bindings.clear();
    cards.clear();
    groupButtons.clear();
    if (detailsDialog.open) detailsDialog.close();
    notice('sv-metadata', '');
  }
  function metadataNotice(data) {
    const errors = Object.values(metadata).filter(item => item.status === 'error').length;
    notice('sv-metadata', data?.running ? 'Metadaten für alle Quellen · ' + count(data.current) + ' / ' + count(data.total) + ' Titel bearbeitet' :
      errors ? 'Metadaten für ' + count(errors) + ' Titel vorübergehend nicht verfügbar.' : '');
  }
  async function loadMetadata(action = 'metadata', body) {
    const request = ++metadataRequest;
    clearTimeout(metadataTimer);
    try {
      const data = await api(base + action, body ? 'POST' : 'GET', body);
      if (request !== metadataRequest || !report || report.scanned_at !== data.scanned_at) return;
      const previous = metadata;
      metadata = data.titles;
      for (const [node, { key, render }] of bindings) {
        if (!node.isConnected) bindings.delete(node);
        else if (previous[key]?.status !== metadata[key]?.status ||
                 previous[key]?.external_id !== metadata[key]?.external_id ||
                 previous[key]?.poster !== metadata[key]?.poster) render(metadata[key]);
      }
      if (action === 'match') {
        job.plan = null;
        renderOutcomes();
      }
      metadataNotice(data);
      if (data.running) metadataTimer = setTimeout(() => loadMetadata(), 2000);
      else if ($('sv-search').value.trim() && !detailsDialog.open) filter();
    } catch (error) {
      if (request !== metadataRequest) return;
      if (action === 'match') {
        notice('sv-metadata', errorText(error));
        metadataTimer = setTimeout(() => loadMetadata(), 2000);
        throw error;
      }
      notice('sv-metadata', 'Metadaten konnten nicht geladen werden. Die Torrent-Angaben bleiben sichtbar.');
    }
  }
  function matchControl(item) {
    const panel = el('div', 'sv-match');
    bindMetadata(panel, item, match => {
      panel.replaceChildren();
      if (!match?.candidates?.length) return;
      const db = item.library === 'sonarr' ? 'TVDB' : 'TMDB';
      const choices = match.candidates.map(c => [String(c.external_id),
        c.title + (c.year ? ' (' + c.year + ')' : '') + ' · ' + db + ' ' + c.external_id]);
      const message = el('p', 'small muted');
      const select = picker(panel, 'Titel für Cover und Übernahme', [['', 'Keine Zuordnung'], ...choices],
        String(match.external_id || ''), '', async value => {
          select.disabled = true;
          message.textContent = 'Wird gespeichert …';
          try {
            await loadMetadata('match', { scanned_at: report.scanned_at, key: item.key, external_id: Number(value) || null });
          } catch (error) {
            select.value = String(match.external_id || '');
            message.textContent = errorText(error);
          } finally { select.disabled = false; }
        });
      message.textContent = match.status === 'manual' ? 'Zuordnung gespeichert. Die Vorschau prüft den Titel erneut.' :
        'Mehrere Treffer. Wähle den passenden Titel für diese Quellen.';
      panel.append(message);
    });
    return panel;
  }

  function showDetails(row, trigger) {
    const disc = Boolean(row.path);
    const first = disc ? row : row.first;
    detailsTrigger = trigger;
    $('sv-details-prepare').parentElement.hidden = disc;
    $('sv-details-kind').textContent = disc ? seedVaultDiscKinds[row.kind] + ' · Nur Anzeige' :
      first.library === 'sonarr' ? 'Serie' : first.library === 'radarr' ? 'Film' : 'Quelle';
    const heading = $('sv-details-title');
    const cover = $('sv-details-cover');
    const note = $('sv-details-cover-note');
    bindMetadata(heading, first, match => {
      heading.textContent = disc ? [title(first), ...seedVaultDiscInfo(first)].join(' · ') : title(first);
      cover.hidden = true;
      note.textContent = '';
      if (match?.status === 'missing') note.textContent = 'Kein eindeutiger Cover-Treffer bei ' + libraryName(first.library) + '.';
      else if (match?.status === 'error') note.textContent = 'Metadaten vorübergehend nicht verfügbar.';
      else if (!disc && match?.status === 'artwork' && match.poster) note.textContent = 'Cover gefunden · Nur zur Anzeige';
      else if (match?.title && !match.poster) note.textContent = libraryName(first.library) + ' hat den Titel gefunden, aber kein nutzbares Poster geliefert.';
      posters.render(cover, match?.poster, {
        onLoad: () => { cover.hidden = false; },
        onError: () => { note.textContent = 'Cover konnte nicht geladen werden.'; }
      });
    });
    const area = $('sv-detail-rows');
    if (disc) {
      area.replaceChildren(el('p', '', row.categories.map(categoryName).join(' · ')));
      appendTags(area, row);
      if (row.torrent_name) area.append(el('p', 'small', row.torrent_name));
      area.append(el('p', 'small muted', row.path));
    } else showSources(area, row);
    detailsDialog.showModal();
    detailsDialog.scrollTop = 0;
    syncSelection();
  }
  function showSources(area, { first, parts }) {
    area.replaceChildren(matchControl(first));
    let season;
    for (const part of parts) {
      const current = part.items[0].season;
      if (current != null && current !== season) area.append(el('h3', '', 'Staffel ' + current));
      season = current;
      const entry = groupRow(part);
      area.append(entry);
      if (parts.length === 1) entry.querySelector('details').open = true;
    }
  }
  $('sv-details-close').addEventListener('click', () => detailsDialog.close());
  $('sv-details-prepare').addEventListener('click', () => {
    detailsDialog.close();
    prepare();
  });
  detailsDialog.addEventListener('close', () => {
    for (const node of groupButtons.keys()) if (detailsDialog.contains(node)) groupButtons.delete(node);
    for (const node of bindings.keys()) if (detailsDialog.contains(node)) bindings.delete(node);
    $('sv-details-cover').replaceChildren();
    $('sv-detail-rows').replaceChildren();
    if (!dialog.open) returnFocus(detailsTrigger);
    detailsTrigger = null;
  });

  function initials(name) {
    return name.trim().split(/\s+/).slice(0, 2).map(word => Array.from(word)[0]).join('').toLocaleUpperCase('de');
  }
  function coverTile(row, badges, info, subtitle, onMatch) {
    const first = row.first || row;
    const tile = el('button', 'sv-tile');
    tile.type = 'button';
    tile.setAttribute('aria-haspopup', 'dialog');
    tile.addEventListener('click', () => showDetails(row, tile));
    const poster = el('span', 'poster-link');
    const fallback = el('span', 'poster-placeholder');
    fallback.setAttribute('aria-hidden', 'true');
    const placeholder = el('span', 'sv-initials');
    fallback.append(placeholder);
    poster.append(fallback, ...badges);
    const name = el('span', 'movie-title');
    const meta = el('span', 'movie-meta');
    tile.append(poster, name, meta, el('span', 'movie-meta sv-category', subtitle));
    bindMetadata(tile, first, match => {
      name.textContent = displayName(first);
      placeholder.textContent = initials(name.textContent);
      meta.textContent = [match?.year || first.year, ...info].filter(Boolean).join(' · ');
      meta.hidden = !meta.textContent;
      onMatch?.(match);
      fallback.hidden = false;
      posters.render(poster, match?.poster, { lazy: true, onLoad: () => { fallback.hidden = true; } });
    });
    return tile;
  }
  function coverCard(row) {
    const { first, parts, number } = row;
    const items = parts.flatMap(part => part.items);
    const card = el('article', 'sv-card');
    cards.set(card, items);
    const top = el('span', 'poster-top');
    const statuses = new Set(items.map(item => item.status));
    const label = statuses.size === 1 ? labels[first.status] : 'Gemischt';
    top.append(el('span', 'cover-tracker sv-status ' + (statuses.size === 1 ? first.status : ''), label));
    const multipleReleases = first.library === 'radarr' && parts.length > 1;
    if (multipleReleases) top.append(el('span', 'cover-tracker sv-status', count(parts.length) + ' Releases'));
    const bottom = el('span', 'poster-bottom');
    const formats = el('span', 'poster-formats');
    const { resolutions, range } = seriesCoverFormats(items, item => ({
      resolution: item.resolution, range: item.dynamic_range
    }));
    for (const tag of resolutions.slice(0, 3)) formats.append(el('span', 'quality-chip', tag));
    if (resolutions.length > 3) formats.append(el('span', 'quality-chip', '+' + (resolutions.length - 3)));
    if (range) formats.append(el('span', 'quality-chip range-chip', range.replace(/Dolby Vision/g, 'DV')));
    const swarm = el('span', 'quality-chip sv-swarm', seedVaultSwarm(parts));
    swarm.title = parts.length === 1 ? seedVaultSeederText(first, true) : 'Seeder pro Quelle beim letzten Abgleich';
    bottom.append(formats, swarm);
    const category = [...new Set(items.map(item => categoryName(item.category)))].join(' · ');
    const size = formatBytes(items.reduce((total, item) => total + item.size, 0));
    const info = [];
    if (first.library === 'sonarr') {
      if (number != null) info.push(episodeName({ season: first.season, episodes: [number] }));
      else if (parts.length === 1 && !first.pack) info.push(episodeName(first));
      else info.push(...seriesScope(items));
    }
    if (!multipleReleases) info.push(parts.length === 1 ? size : count(parts.length) + ' Quellen');
    const subtitle = parts.length === 1 && first.library === 'sonarr' && number == null ?
      [kinds[kind(first)], category].join(' · ') : category;
    const ready = items.filter(eligible);
    const action = parts.length === 1 && ready.length && !first.review_movie ? selectButton(ready) :
      button(parts.length > 1 ? 'Quellen ansehen' : 'Details', () => showDetails(row, tile), 'quiet');
    const resolve = button('Zuordnung prüfen', () => showDetails(row, tile), 'sv-resolve');
    resolve.setAttribute('aria-haspopup', 'dialog');
    const tile = coverTile(row, [top, bottom], info, subtitle, match => {
      action.hidden = first.review_movie || match?.status === 'ambiguous';
      resolve.hidden = !action.hidden;
    });
    card.append(tile, action, resolve);
    return card;
  }
  function fileRow(item) {
    const row = el('div', 'sv-file');
    const copy = el('div', 'sv-grow');
    const name = [episodeName(item), seedVaultVideoFormat(item.source), item.resolution, ReleaseGroups.name(item),
      formatBytes(item.size), labels[item.status]].filter(Boolean).join(' · ');
    const heading = el('strong', '', name);
    heading.append(' · ', el('span', 'sv-swarm', seedVaultSeederText(item, true)));
    copy.append(heading, el('p', 'small muted', item.source));
    appendSeedVaultMovieMatch(el, copy, item);
    if (item.target) copy.append(el('p', 'small muted', libraryName(item.library) + ' · ' + item.target));
    if (item.reason) copy.append(el('p', 'small', item.reason));
    if (seedVaultNeedsAlternate(item) && eligible(item)) copy.append(el('p', 'small sv-warning', 'Nur für eine andere Instanz auswählbar.'));
    if ((item.ready || (seedVaultNeedsAlternate(item) && multi(item.library))) && !eligible(item)) {
      copy.append(el('p', 'small muted', 'In Settings eine Zielkategorie wählen oder die Kategorie beibehalten.'));
    }
    if (eligible(item)) {
      const box = el('input');
      box.type = 'checkbox'; box.value = item.id;
      box.setAttribute('aria-label', 'Auswählen · ' + item.source);
      box.addEventListener('change', () => { selectSeedVaultSource(selected, item, box.checked); syncSelection(); });
      row.append(box);
    }
    row.append(copy);
    return row;
  }
  function groupRow({ items, source, number }, collection = '') {
    const first = items[0];
    const row = el('article', 'sv-entry');
    const details = el('details', 'sv-grow');
    const summary = el('summary');
    const body = el('span', 'sv-grow');
    const suffix = number != null ? episodeName({ season: first.season, episodes: [number] }) :
      first.pack && first.season != null ? 'Staffel ' + first.season : episodeName(first);
    const context = collection === 'series' ? '' : collection === 'season' ? 'Staffel ' + first.season : suffix;
    const name = el('strong');
    bindMetadata(name, first, () => { name.textContent = [title(first), context].filter(Boolean).join(' · '); });
    body.append(name);
    const meta = [kinds[kind(first)], categoryName(first.category), first.resolution, first.quality && 'Bibliothek ' + first.quality];
    if (collection === 'series' || (collection === 'season' && !first.pack)) meta.unshift(suffix);
    if (number != null && first.episodes.length > 1) meta.push('Gemeinsame Datei ' + episodeName(first));
    if (first.pack && number == null) {
      const episodes = new Set((resolutionFilter.value || groupFilter.value ? items : source).flatMap(item => item.episodes)).size;
      if (episodes) meta.push(count(episodes) + (episodes === 1 ? ' Episode' : ' Episoden'));
    }
    body.append(el('span', 'small muted', meta.filter(Boolean).join(' · ')));
    const statuses = [...new Set(items.map(item => item.status))];
    const badges = el('span', 'sv-badges');
    const swarm = el('span', 'sv-tag sv-seeders', seedVaultSeederText(first));
    swarm.title = seedVaultSeederText(first, true) + ' · Letzter Abgleich · Gilt für den gesamten Torrent';
    badges.append(swarm);
    if (first.review_movie || (!collection && first.status === 'unlisted')) {
      const hint = el('span', 'sv-tag unlisted', 'Zuordnung prüfen');
      bindMetadata(hint, first, match => { hint.hidden = !first.review_movie && match?.status !== 'ambiguous'; });
      badges.append(hint);
    }
    statuses.forEach(status => badges.append(el('span', 'sv-tag ' + status, labels[status] || 'Unklar')));
    summary.append(body, badges);
    details.append(summary);
    details.addEventListener('toggle', () => {
      if (!details.open || details.children.length > 1) return;
      if (!detailsDialog.contains(details)) details.append(matchControl(first));
      details.append(el('p', 'sv-torrent small', first.torrent));
      appendTags(details, first);
      items.forEach(item => details.append(fileRow(item)));
      syncSelection();
    });
    row.append(details);
    const ready = items.filter(eligible);
    if (ready.length) row.append(selectButton(ready));
    return row;
  }
  function collectionRow({ first, parts, number }) {
    if (parts.length === 1) return groupRow(parts[0], activeKind);
    const row = el('details', 'sv-collection');
    const summary = el('summary');
    const series = activeKind === 'series';
    const suffix = number != null ? episodeName({ season: first.season, episodes: [number] }) :
      series ? '' : 'Staffel ' + first.season;
    const items = parts.flatMap(part => part.items);
    const seasons = new Set(items.map(item => item.season)).size;
    const episodes = new Set(items.flatMap(item => item.episodes.map(n => item.season + ':' + n))).size;
    const meta = [];
    if (series) meta.push(count(seasons) + (seasons === 1 ? ' Staffel' : ' Staffeln'));
    if (number == null) meta.push(count(episodes) + (episodes === 1 ? ' Episode' : ' Episoden'));
    meta.push(count(parts.length) + ' Quellen');
    const name = el('strong');
    bindMetadata(name, first, () => { name.textContent = [title(first), suffix].filter(Boolean).join(' · '); });
    summary.append(name,
      el('span', 'small muted', meta.join(' · ')));
    row.append(summary);
    row.addEventListener('toggle', () => {
      if (!row.open || !row.isConnected || row.children.length > 1) return;
      for (const part of parts) row.append(groupRow(part));
      syncSelection();
    });
    return row;
  }
  function discCard(disc) {
    const card = el('article', 'sv-card');
    const badge = el('span', 'poster-top');
    badge.append(el('span', 'cover-tracker sv-status', seedVaultDiscKinds[disc.kind]));
    card.append(coverTile(disc, [badge], seedVaultDiscInfo(disc), disc.categories.map(categoryName).join(' · ')));
    return card;
  }
  function discRow(disc) {
    const row = el('article', 'sv-disc-row');
    const poster = el('span', 'sv-disc-thumb');
    const fallback = el('span', 'poster-placeholder');
    fallback.setAttribute('aria-hidden', 'true');
    poster.append(fallback);
    const details = el('div', 'sv-grow');
    const name = el('strong');
    bindMetadata(row, disc, match => {
      name.textContent = [title(disc), ...seedVaultDiscInfo(disc)].join(' · ');
      fallback.textContent = initials(displayName(disc));
      fallback.hidden = false;
      posters.render(poster, match?.poster, { lazy: true, onLoad: () => { fallback.hidden = true; } });
    });
    details.append(name,
      el('p', 'small muted', [seedVaultDiscKinds[disc.kind], ReleaseGroups.name(disc), ...disc.categories.map(categoryName)].filter(Boolean).join(' · ')),
      el('p', 'small muted', disc.path));
    appendTags(details, disc);
    row.append(poster, details);
    return row;
  }
  function torrentRow({ torrent, items, first, releases, resolutions }) {
    const row = el('article', 'sv-entry sv-inventory-row');
    const details = el('details', 'sv-grow');
    const summary = el('summary');
    const body = el('span', 'sv-grow');
    body.append(el('strong', '', torrent.name || 'Torrent ohne Namen'));
    const description = el('span', 'small muted');
    if (first) {
      const titles = new Set(items.map(item => item.key).filter(Boolean));
      const info = [...resolutions].filter(value => value !== 'unknown');
      if (titles.size > 1) info.push('+' + count(titles.size - 1) + (titles.size === 2 ? ' weiterer Titel' : ' weitere Titel'));
      else if (releases > 1) info.push(count(releases) + ' Releases im Bestand');
      else if (first.library === 'sonarr') {
        const episodes = items.filter(item => item.key === first.key);
        if (episodes.length === 1) info.push(episodeName(first));
        else info.push(...seriesScope(episodes));
      }
      bindMetadata(description, first, () => {
        description.textContent = [title(first), ...info, categoryName(torrent.category)].filter(Boolean).join(' · ');
      });
    } else {
      const formats = new Set(torrent.discs.map(disc => seedVaultDiscKinds[disc.kind]));
      const sizes = [...resolutions].filter(value => value !== 'unknown');
      description.textContent = [categoryName(torrent.category), ...formats, ...sizes, torrent.reason].filter(Boolean).join(' · ');
    }
    body.append(description);
    const badges = el('span', 'sv-badges');
    badges.append(el('span', 'sv-tag sv-seeders', seedVaultSeederText(torrent)),
      el('span', 'sv-tag ' + torrent.status, seedVaultTorrentLabels[torrent.status]));
    summary.append(body, badges);
    details.append(summary);
    details.addEventListener('toggle', () => {
      if (!details.open || !details.isConnected || details.children.length > 1) return;
      const context = el('div', 'sv-torrent small');
      if (first && torrent.reason) context.append(el('p', 'sv-warning', torrent.reason));
      context.append(el('p', 'muted', [seedVaultSeederText(torrent, true), torrent.hash && 'Hash ' + torrent.hash].filter(Boolean).join(' · ')));
      appendTags(context, torrent);
      details.append(context);
      for (const item of items) {
        const file = el('div', 'sv-paths');
        const name = el('strong');
        bindMetadata(name, item, () => {
          name.textContent = [item.key && title(item), episodeName(item), item.resolution,
            formatBytes(item.size), labels[item.status]].filter(Boolean).join(' · ');
        });
        file.append(name, el('p', 'muted', item.source));
        if (item.target) file.append(el('p', 'muted', libraryName(item.library) + ' · ' + item.target));
        if (item.reason && item.reason !== torrent.reason) file.append(el('p', '', item.reason));
        details.append(file);
      }
      for (const disc of torrent.discs) {
        const file = el('div', 'sv-paths');
        file.append(el('strong', '', seedVaultDiscKinds[disc.kind] + ' · Nur Anzeige'), el('p', 'muted', disc.path));
        details.append(file);
      }
    });
    row.append(details);
    return row;
  }
  function filter() {
    const status = $('sv-status').value, type = activeKind, search = $('sv-search').value.trim().toLowerCase();
    const resolution = resolutionFilter.value;
    const discs = type === 'discs' || type.startsWith('disc-');
    const torrents = type === 'torrents';
    const readOnly = discs || torrents;
    const covers = coverView && !torrents;
    releaseFilter.parentElement.hidden = type !== '' && type !== 'movie';
    packFilter.parentElement.hidden = type !== '' && type !== 'series' && type !== 'season';
    const multiple = !releaseFilter.parentElement.hidden && releaseFilter.checked;
    const multiplePacks = !packFilter.parentElement.hidden && packFilter.checked;
    let matchingMovies = [], matchingSeasons = [];
    $('sv-view').hidden = torrents;
    $('sv-covers').setAttribute('aria-pressed', String(coverView));
    $('sv-rows').setAttribute('aria-pressed', String(!coverView));
    $('sv-size').hidden = !covers;
    $('sv-list').classList.toggle('movie-grid', covers);
    $('sv-inventory').querySelectorAll('button').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.kind === type));
    });
    $('sv-list-heading').textContent = torrents ? 'Torrent-Bestand' : discs ? 'Disc-Bestand' : status === 'linked' ? 'Verlinkte Einträge' : 'Offene Einträge';
    $('sv-status').hidden = $('sv-prepare').hidden = readOnly;
    $('sv-torrent-filters').hidden = !torrents || !report?.torrents;
    $('sv-search').hidden = resolutionFilter.hidden = groupFilter.hidden = torrents && !report?.torrents;
    const searchTarget = torrents ? 'Torrent, Titel, Tag oder Hash' : discs ? 'Titel, Disc, Tag oder Pfad' : 'Titel, Torrent oder Tag';
    $('sv-search').placeholder = searchTarget + ' …';
    $('sv-search').setAttribute('aria-label', searchTarget + ' suchen');
    if (torrents) {
      for (const node of $('sv-torrent-filters').children) {
        node.setAttribute('aria-pressed', String(node.dataset.status === torrentStatus));
      }
      const rows = seedVaultFilterTorrents(torrentRows, torrentStatus, search, title, episodeName, resolution);
      const group = ReleaseGroups.populateRows(groupFilter, rows, row =>
        resolution ? row.media.filter(item => seedVaultResolution(item) === resolution) : row.media);
      visible = group ? rows.filter(row => row.media.some(item => seedVaultMatchesMedia(item, resolution, group))) : rows;
    } else if (discs) {
      const rows = seedVaultDiscRows(report?.discs || [], type, search, displayName, resolution);
      const group = ReleaseGroups.populate(groupFilter, rows);
      visible = group ? rows.filter(disc => ReleaseGroups.matches(disc, group)) : rows;
    } else {
      const sources = [];
      const grouped = ['series', 'season', 'episodes'].includes(type);
      const matches = item => !search || [title(item), item.title, episodeName(item), item.torrent, item.relative_path, item.category, ...(item.tags || [])]
        .join(' ').toLowerCase().includes(search);
      for (const source of groups) {
        const items = source.filter(item => (status ? item.status === status : item.status !== 'linked') &&
          (!type || grouped || type === kind(item)) && (multiple || multiplePacks || matches(item)));
        if (items.length) sources.push({ items, source });
      }
      if (multiple || multiplePacks) {
        const releases = group => {
          if (multiple) matchingMovies = seedVaultMultiReleaseMovies(sources, matches, resolution, group);
          if (multiplePacks) matchingSeasons = seedVaultMultiReleaseSeasons(sources, matches, resolution, group);
          return seedVaultReleaseRows(matchingMovies, matchingSeasons, type, covers);
        };
        const rows = releases('');
        const group = seedVaultReleaseMenu(groupFilter, rows, search ? matches : null, covers ? [] : matchingMovies);
        visible = group ? releases(group) : rows;
      } else {
        const parts = seedVaultFilterParts(sources, resolution);
        const renderRows = covers ? seedVaultCoverRows : seedVaultMediaRows;
        const rows = renderRows(parts, type);
        const group = ReleaseGroups.populateRows(groupFilter, rows, seedVaultRowFiles);
        visible = group ? renderRows(seedVaultFilterParts(parts, '', group), type) : rows;
      }
    }
    const units = { series: ['Serie', 'Serien'], season: ['Staffel', 'Staffeln'], episodes: ['Episode', 'Episoden'] };
    const [one, many] = discs ? ['Disc', 'Discs'] : units[type] || ['Eintrag', 'Einträge'];
    const total = count(visible.length) + ' ' + (visible.length === 1 ? one : many);
    let caption = discs ? total + ' · Nur Anzeige' : visible.length ? total :
      status === 'linked' ? 'Keine verlinkten Einträge in dieser Ansicht.' : 'Keine offenen Einträge in dieser Ansicht.';
    if (torrents) {
      caption = report?.torrents ? count(visible.length) + ' von ' + count(torrentRows.length) +
        (torrentRows.length === 1 ? ' Torrent' : ' Torrents') + ' · Nur Anzeige' :
        'Für den vollständigen Torrent-Bestand bitte einmal „Abgleichen“ wählen.';
    } else if (multiple && multiplePacks) {
      const films = matchingMovies.length, seasons = matchingSeasons.length;
      caption = visible.length ? count(films) + (films === 1 ? ' Film' : ' Filme') + ' · ' +
        count(seasons) + (seasons === 1 ? ' Staffel' : ' Staffeln') + ' mit mehreren Releases' :
        'Keine Filme oder Staffeln mit mehreren offenen Releases in dieser Auswahl.';
    } else if (multiple) {
      const films = matchingMovies.length;
      const releases = matchingMovies.reduce((sum, movie) => sum + movie.parts.length, 0);
      caption = films ? count(films) + (films === 1 ? ' Film' : ' Filme') + ' · ' + count(releases) + (releases === 1 ? ' Release' : ' Releases') :
        'Keine Filme mit mehreren offenen Releases in dieser Auswahl.';
    } else if (multiplePacks) {
      const seasons = matchingSeasons.length;
      const packs = matchingSeasons.reduce((sum, row) => sum + row.parts.length, 0);
      caption = seasons ? [type === 'series' && total, count(seasons) + (seasons === 1 ? ' Staffel' : ' Staffeln'),
        count(packs) + (packs === 1 ? ' Staffelpack' : ' Staffelpacks')].filter(Boolean).join(' · ') :
        'Keine Staffel mit mehreren offenen Staffelpacks in dieser Auswahl.';
    } else if (covers && type === 'movie') {
      const unclear = visible.filter(row => !row.first.key).length;
      if (unclear) caption += ' · Davon ' + count(unclear) + ' ohne eindeutige Filmzuordnung';
    }
    $('sv-count').textContent = caption;
    const list = $('sv-list');
    posters.rebuild(list, () => {
      groupButtons.clear(); bindings.clear(); cards.clear();
      const fragment = document.createDocumentFragment();
      for (const row of visible) {
        if (row.torrent) fragment.append(torrentRow(row));
        else if (discs) fragment.append(covers ? discCard(row) : discRow(row));
        else if (covers) fragment.append(coverCard(row));
        else fragment.append(row.parts ? collectionRow(row) : groupRow(row));
      }
      list.replaceChildren(fragment);
    });
    syncSelection();
  }
  function sourceFilterValue(select) {
    // Both the first option (all) and a real empty category or tag can have value "".
    return select.selectedIndex > 0 ? select.value : null;
  }
  function renderSourceFilter(select, names, all, none) {
    const current = sourceFilterValue(select);
    select.replaceChildren(new Option(all + ' (' + count(names.filter(Boolean).length) + ')', ''));
    for (const name of names) select.add(new Option(name || none, name));
    select.selectedIndex = names.indexOf(current) + 1;
    select.hidden = names.length < 2;
  }
  async function loadResults() {
    const request = ++reportRequest;
    resetMetadata();
    loading = true;
    const [category, tag] = sourceFilters.map(sourceFilterValue);
    updateControls();
    try {
      const data = await api(base + seedVaultResultsPath(category, tag));
      if (request !== reportRequest) return;
      report = data;
      renderSourceFilter($('sv-category'), data.available_categories || config.categories || [], 'Alle Kategorien', 'Ohne Kategorie');
      renderSourceFilter($('sv-tag'), data.available_tags || [], 'Alle Tags', 'Ohne Tags');
      $('sv-report').hidden = !data.scanned_at;
      $('sv-warnings').replaceChildren();
      if (data.warnings?.length) {
        const note = el('details', 'sv-panel');
        note.append(el('summary', '', 'Hinweise zum Abgleich (' + count(data.warnings.length) + ')'));
        data.warnings.forEach(warning => note.append(el('p', 'small', warning)));
        $('sv-warnings').append(note);
      }
      if (!data.scanned_at) {
        $('sv-list').replaceChildren();
        return;
      }
      // Only reuse tokens authorized by this scan, even if a title's key stayed the same.
      metadata = data.cover_titles || {};
      renderSeedVaultStats($, el, data.stats);
      torrentRows = seedVaultTorrentRows(data.torrents || [], data.items, data.discs);
      const priorResolution = resolutionFilter.value;
      const resolutions = seedVaultResolutionOptions(data.items, data.discs || [], torrentRows);
      resolutionFilter.replaceChildren(new Option('Alle Auflösungen', ''));
      for (const value of resolutions) {
        const label = value === '2160p' ? '4K (2160p)' : value === 'unknown' ? 'Unbekannt' : value;
        resolutionFilter.add(new Option(label, value));
      }
      resolutionFilter.value = resolutions.includes(priorResolution) ? priorResolution : '';
      // The optional BDMV filter can disappear when changing source filters.
      if (activeKind === 'disc-unknown' && !data.stats.discs.unknown) activeKind = '';
      const bySource = new Map();
      for (const item of data.items) {
        const key = JSON.stringify([item.key, item.hash, item.season]);
        if (!bySource.has(key)) bySource.set(key, []);
        bySource.get(key).push(item);
      }
      groups = [...bySource.values()].sort((a, b) => title(a[0]).localeCompare(title(b[0]), 'de', { numeric: true }) ||
        a[0].season - b[0].season || (a[0].episodes[0] || 0) - (b[0].episodes[0] || 0));
      filter();
      if (!data.covers_complete && (groups.length || data.discs?.some(disc => disc.cover_key))) {
        loadMetadata('metadata', { scanned_at: data.scanned_at });
      } else metadataNotice();
    } catch (error) {
      if (request === reportRequest) notice('sv-error', errorText(error));
    } finally {
      if (request === reportRequest) { loading = false; updateControls(); }
    }
  }
  for (const select of sourceFilters) select.addEventListener('change', () => {
    selected.clear();
    $('sv-report').hidden = true;
    loadResults();
  });
  $('sv-clear').addEventListener('click', () => { selected.clear(); syncSelection(); });
  $('sv-status').addEventListener('change', filter);
  resolutionFilter.addEventListener('change', filter);
  groupFilter.addEventListener('change', filter);
  releaseFilter.addEventListener('change', filter);
  packFilter.addEventListener('change', filter);
  $('sv-torrent-filters').addEventListener('click', event => {
    const status = event.target.closest('button[data-status]')?.dataset.status;
    if (!status) return;
    torrentStatus = status;
    filter();
  });
  $('sv-inventory').addEventListener('click', event => {
    const kind = event.target.closest('button[data-kind]')?.dataset.kind;
    if (!kind) return;
    const next = activeKind === kind ? '' : kind;
    if (next === 'torrents') {
      mediaSearch = $('sv-search').value;
      $('sv-search').value = '';
      torrentStatus = 'total';
    } else if (activeKind === 'torrents') $('sv-search').value = mediaSearch;
    activeKind = next;
    filter();
  });
  $('sv-search').addEventListener('input', filter);

  function showDialog(step, heading, intro, next) {
    mode = step;
    $('sv-heading').textContent = heading;
    $('sv-intro').textContent = intro;
    $('sv-review').replaceChildren();
    $('sv-next').textContent = next || '';
    $('sv-next').hidden = !next;
    $('sv-next').disabled = Boolean(busy());
    $('sv-back').hidden = step !== 'plan' || !selected.size;
    notice('sv-dialog-error', '');
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
  }
  function transferLibraries() {
    return libraries.filter(lib => multi(lib) && Array.from(selected.values()).some(item => item.library === lib));
  }
  function transferChoices(library) {
    return seedVaultTargetChoices(Array.from(selected.values()), library, instanceRows(library), config.targets[library]);
  }
  function selectTransferTarget(library, id) {
    // A profile number can exist on more than one server. Never reuse a choice
    // across targets, even when both instances have identical root paths.
    for (const [key, entry] of drafts) if (entry.library === library) drafts.delete(key);
    transferTargets[library] = id;
    loadTransferOptions();
  }
  function reviewSources() {
    showDialog('select', 'Übernahme vorbereiten', 'Wähle die Einstellungen für neue Titel. Bereits eingetragene Titel behalten ihr Profil und ihren Ordner. Die Vorschau verändert keine Dateien.', 'Vorschau prüfen');
    const pickers = el('div', 'sv-grid sv-target-pickers');
    let alternateRequired = false;
    for (const library of transferLibraries()) {
      const { required, choices } = transferChoices(library);
      alternateRequired ||= required;
      picker(pickers, libraryName(library) + ' · Zielinstanz', choices, transferTargets[library],
        required ? 'Andere Instanz wählen' : '', id => selectTransferTarget(library, id));
    }
    if (pickers.children.length) {
      $('sv-review').append(pickers, el('p', 'small muted', alternateRequired ?
        'Für bereits verlinkte Dateien und andere Versionen ist ein anderes Ziel erforderlich. Die Bibliothek des Abgleichs bleibt unverändert.' :
        'Die Zielauswahl gilt nur für diese Übernahme. Beim Abgleich bleiben deine gespeicherten Instanzen aktiv.'));
    }
    if (!transferOptions) {
      $('sv-next').disabled = true;
      return;
    }
    for (const warning of transferOptions.warnings || []) $('sv-review').append(el('p', 'small muted', warning));
    const titles = new Map();
    for (const item of selected.values()) {
      if (!titles.has(item.key)) titles.set(item.key, []);
      titles.get(item.key).push(item);
    }
    for (const [key, items] of titles) {
      const first = items[0], library = first.library;
      const panel = el('article', 'sv-panel');
      const alternate = transferTargets?.[library] !== config.targets?.[library];
      const status = alternate ? 'Ziel wird geprüft' : first.arr_id ? 'Gelistet' : 'Neu';
      panel.append(el('p', 'eyebrow', instanceName(library, transferTargets) + ' · ' + status), el('h3', '', title(first)));
      const sources = el('details', 'sv-method small');
      sources.append(el('summary', '', count(items.length) + (items.length === 1 ? ' Videodatei' : ' Videodateien') + ' ausgewählt'));
      items.forEach(item => sources.append(el('p', '', item.source)));
      panel.append(sources);
      if (first.arr_id && !alternate) {
        const profile = transferOptions[library]?.profiles.find(x => x.id === first.profile_id);
        panel.append(el('p', '', profile?.name || (first.profile_id ? 'Profil ' + first.profile_id : 'Bestehendes Profil')), el('p', 'small muted', first.folder));
      } else {
        const presets = (transferOptions.presets || (alternate ? [] : config.presets)).filter(x => x.library === library);
        if (!drafts.has(key)) drafts.set(key, { library, profile_id: null, root: '', series_type: 'standard' });
        const area = el('div');
        const choices = el('div', 'sv-row');
        if (presets.length) choices.append(el('span', 'small muted', 'Vorlage'));
        const render = () => { area.replaceChildren(); profileFields(area, drafts.get(key), transferOptions); };
        presets.forEach(preset => choices.append(button(preset.name, () => {
          drafts.set(key, { ...preset });
          render();
        })));
        render();
        panel.append(choices, area);
        if (!transferOptions[library]?.profiles.length || !transferOptions[library]?.roots.length) {
          panel.append(el('p', 'small muted', 'Keine Profile oder Bibliotheksordner verfügbar. Prüfe die Verbindung in Settings.'));
        }
      }
      $('sv-review').append(panel);
    }
  }
  function resetTransferTargets() {
    const previous = transferTargets;
    transferTargets = config.targets && { ...config.targets };
    for (const library of transferLibraries()) {
      if (transferChoices(library).required) transferTargets[library] = '';
    }
    for (const [key, entry] of drafts) {
      if (previous?.[entry.library] !== transferTargets?.[entry.library]) drafts.delete(key);
    }
  }
  function prepare() {
    if (!selected.size || busy()) return;
    resetTransferTargets();
    loadTransferOptions();
  }
  async function loadTransferOptions() {
    const request = ++transferRequest;
    transferOptions = null;
    if (!selected.size) return showDialog('empty', 'Übernahme vorbereiten', 'Der Bestand hat sich geändert. Bitte erneut auswählen.');
    if (config.targets && (!transferTargets || transferLibraries().some(lib =>
        transferChoices(lib).required && transferTargets[lib] === config.targets[lib]))) {
      resetTransferTargets();
    }
    if (transferLibraries().some(lib => !transferTargets?.[lib])) return reviewSources();
    showDialog('loading', 'Übernahme vorbereiten', 'Profile und Ordner werden geladen …');
    try {
      const data = await api(optionsPath(transferTargets));
      if (request !== transferRequest || !dialog.open || mode !== 'loading') return;
      transferOptions = data;
      reviewSources();
    } catch (error) {
      if (request !== transferRequest || !dialog.open || mode !== 'loading') return;
      reviewSources();
      notice('sv-dialog-error', errorText(error));
      $('sv-review').append(button('Erneut versuchen', loadTransferOptions));
    }
  }
  function preview() {
    if (!transferOptions || !selected.size) return;
    const items = seedVaultRequest(selected, drafts, transferTargets, config.targets);
    if (items.every(item => {
      const source = selected.get(item.id);
      return !item.profile_id && !source.arr_id && config.targets?.[source.library] === transferTargets?.[source.library];
    })) {
      const field = $('sv-review').querySelector(':invalid');
      field?.focus(); field?.reportValidity();
      return notice('sv-dialog-error', 'Wähle ein Qualitätsprofil und einen Bibliotheksordner für mindestens einen Titel.');
    }
    launch('preview', transferTargets ? { items, targets: transferTargets } : { items });
  }
  function showPlan() {
    const { entries, token } = job.plan;
    reviewToken = token;
    const valid = entries.filter(entry => !entry.error);
    showDialog('plan', 'Übernahme bestätigen', 'Der Checker legt fehlende Titel ohne Überwachung und ohne Suche an. Er verlinkt die aufgeführten Dateien. Nur bei vollständiger Übernahme ändert er Kategorie und Tags wie angegeben.',
      valid.length ? count(valid.length) + (valid.length === 1 ? ' Eintrag übernehmen' : ' Einträge übernehmen') : '');
    if (entries.length !== valid.length) {
      $('sv-review').append(el('p', 'small', 'Zurückgestellt wegen Fehlern · ' + count(entries.length - valid.length)));
    }
    const seriesTypes = { anime: 'Anime', standard: 'Standard', daily: 'Täglich' };
    for (const entry of entries) {
      const panel = el('article', 'sv-panel');
      if (job.plan.targets && multi(entry.library)) {
        panel.append(el('p', 'sv-destination', 'Ziel · ' + instanceName(entry.library, job.plan.targets)));
      }
      panel.append(el('h3', '', entry.title));
      if (entry.error) panel.append(el('p', 'notice', entry.error));
      else {
        appendSeedVaultMovieMatch(el, panel, entry);
        if (entry.review_movie) {
          const label = el('label', 'settings-checkbox');
          const check = el('input');
          check.type = 'checkbox';
          check.required = true;
          check.dataset.reviewMovie = entry.id;
          label.append(check, el('span', '', 'Ich bestätige die Zuordnung zu „' + entry.inferred_movie + '“ (' + entry.year + ').'));
          panel.append(label);
        }
        const meta = [entry.profile_name || (entry.profile_id && 'Profil ' + entry.profile_id), entry.library === 'sonarr' && seriesTypes[entry.series_type], entry.root].filter(Boolean);
        if (meta.length) panel.append(el('p', 'small muted', meta.join(' · ')));
        if (entry.folder) panel.append(el('p', 'small', entry.folder));
        for (const line of seedVaultChanges(entry)) panel.append(el('p', 'small', line));
        if (entry.warning) panel.append(el('p', 'sv-warning', entry.warning));
        appendSeedVaultFiles(el, panel, entry.files || []);
      }
      $('sv-review').append(panel);
    }
  }
  $('sv-prepare').addEventListener('click', prepare);
  $('sv-back').addEventListener('click', loadTransferOptions);
  $('sv-next').addEventListener('click', () => {
    if (busy() || !writesEnabled()) return;
    if (mode === 'select') preview();
    if (mode === 'plan' && reviewToken && job.plan?.token === reviewToken) {
      const checks = Array.from($('sv-review').querySelectorAll('input[data-review-movie]'));
      const missing = checks.find(check => !check.checked);
      if (missing) {
        missing.focus();
        missing.reportValidity();
        return;
      }
      const body = { token: reviewToken };
      if (checks.length) body.reviewed_movies = checks.map(check => check.dataset.reviewMovie);
      launch('apply', body);
    }
  });
  $('sv-close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => { transferRequest++; mode = null; returnFocus($('sv-prepare')); });

  function retryControl(entry) {
    const retry = button(seedVaultRetryLabel(entry), () => launch('retry', seedVaultRetryRequest(entry)));
    retry.dataset.vaultRetry = entry.retry_id;
    retry.disabled = Boolean(busy()) || !writesEnabled();
    if (entry.confirm_move) {
      const wrapper = el('div', 'sv-grow');
      wrapper.append(el('p', 'small sv-warning', 'Bei automatischer Verwaltung darf qBittorrent die Torrent-Dateien in den Ordner der Kategorie „' + entry.destination + '“ verschieben. Die Bibliotheksdateien bleiben am bisherigen Ort.'), retry);
      return wrapper;
    }
    return retry;
  }
  function historyDetails(item, details) {
    const id = item.details?.retry_id;
    if (item.kind !== 'seedvault' || !id || !config?.enabled) return;
    const action = el('dd');
    details.append(el('dt', '', 'Übernahme'), action);
    api(base + 'status').then(data => {
      if (!action.isConnected) return;
      const pending = data.pending?.find(entry => entry.retry_id === id);
      if (!pending) action.textContent = 'Keine offene Übernahme mehr.';
      else if (data.running) action.textContent = 'SeedVault ist beschäftigt.';
      else action.append(retryControl({ ...item.details, ...pending }));
    }).catch(error => { action.textContent = errorText(error); });
  }
  function renderOutcomes() {
    const pending = $('sv-pending'), outcome = $('sv-outcome');
    pending.replaceChildren(); outcome.replaceChildren();
    if (job.pending?.length) {
      const panel = el('details', 'sv-panel');
      const heading = seedVaultPendingHeading(job.pending);
      panel.append(el('summary', '', heading + ' (' + count(job.pending.length) + ')'));
      for (const entry of job.pending) {
        const row = el('div', 'sv-row sv-paths');
        const copy = el('div', 'sv-grow');
        if (entry.targets && multi(entry.library)) copy.append(el('p', 'small', 'Ziel · ' + instanceName(entry.library, entry.targets)));
        copy.append(el('strong', '', entry.title), el('p', 'muted', entry.message));
        row.append(copy, retryControl(entry)); panel.append(row);
      }
      pending.append(panel);
    }
    if (job.running) return;
    if (job.plan?.token && !job.error) {
      outcome.append(button('Vorschau ansehen', showPlan));
    }
    if (job.results?.length) {
      const panel = el('details', 'sv-panel');
      const completed = job.results.filter(row => row.status === 'completed').length;
      panel.append(el('summary', '', 'Letzter Vorgang · ' + count(completed) + ' von ' + count(job.results.length) + ' abgeschlossen'));
      for (const result of job.results) {
        const row = el('div', 'sv-paths');
        row.append(el('strong', '', result.title), el('p', '', result.message));
        if (result.names?.length) {
          row.append(el('p', 'muted', result.names.length === 1 ? 'Bestätigter Dateiname' : 'Bestätigte Dateinamen'));
          for (const name of result.names) row.append(el('p', 'sv-name', name));
        }
        panel.append(row);
      }
      outcome.append(panel);
    }
  }

  function schedule() {
    clearTimeout(timer);
    if (job.running || (state.page === 'seedvault' && config?.enabled)) {
      timer = setTimeout(poll, job.running ? 1500 : 12000);
    }
  }
  function acceptStatus(data) {
    const changed = job.revision !== undefined && job.revision !== data.revision;
    const started = !job.running && data.running;
    const finished = job.running && !data.running;
    job = data;
    if (job.enabled === false && config?.enabled) { connectionChanged(); return; }
    if (changed || (finished && ['apply', 'retry', 'scan'].includes(job.action))) {
      // Another tab can finish its scan while this tab is awaiting results or posters.
      reportRequest++; loading = false;
      // The last torrent with a particular tag or category may have left the inventory.
      for (const select of sourceFilters) select.selectedIndex = 0;
      resetMetadata();
      selected.clear(); drafts.clear(); report = null;
      $('sv-report').hidden = true;
    }
    const progress = $('sv-progress');
    const label = actionLabels[job.action] || 'SeedVault';
    $('sv-phase').textContent = label + (job.total ? ' · ' + count(job.current) + ' / ' + count(job.total) : '');
    $('sv-detail').textContent = job.detail || job.phase || '';
    if (job.total) { progress.max = job.total; progress.value = job.current; }
    else progress.removeAttribute('value');
    if (dialog.open && mode === 'waiting') {
      $('sv-intro').textContent = [label, job.detail || job.phase].filter(Boolean).join(' · ');
      if (!job.running) {
        if (job.plan?.token && !job.error) showPlan();
        else {
          $('sv-intro').textContent = job.error || 'Keine Vorschau verfügbar.';
          $('sv-back').hidden = !selected.size;
        }
      }
    } else if (dialog.open && mode === 'plan' && reviewToken !== job.plan?.token) {
      $('sv-next').disabled = true;
      notice('sv-dialog-error', 'Die Vorschau ist nicht mehr aktuell. Bereite die Übernahme erneut vor.');
    }
    if (job.error || finished) notice('sv-error', job.error);
    const signature = JSON.stringify([job.running, job.plan?.token, job.results, job.pending, job.error]);
    if (signature !== statusKey) { statusKey = signature; renderOutcomes(); }
    updateControls();
    if (!job.running && !report && !loading && state.page === 'seedvault' && seedVaultReady(config)) loadResults();
    if (started || finished) refresh();
  }
  async function poll() {
    if (launching || !config?.enabled) return;
    const request = ++statusRequest;
    try {
      const data = await api(base + 'status');
      if (request === statusRequest) acceptStatus(data);
    } catch (error) {
      if (request === statusRequest) notice('sv-error', errorText(error));
    } finally { if (request === statusRequest) schedule(); }
  }
  async function launch(action, body = {}) {
    if (launching || (job.running && action !== 'cancel')) return;
    const request = ++statusRequest;
    launching = true;
    notice('sv-error', '');
    updateControls();
    if (dialog.open) { $('sv-next').disabled = true; $('sv-back').disabled = true; }
    try {
      const data = await api(base + action, 'POST', body);
      if (request !== statusRequest) return;
      if (action === 'preview' && dialog.open) showDialog('waiting', 'Vorschau prüfen', 'Die Prüfung läuft im Hintergrund.');
      if (action === 'apply' && dialog.open) dialog.close();
      if (action === 'retry' && $('history-detail-dialog').open) $('history-detail-dialog').close();
      launching = false;
      if (!data.running && ['scan', 'apply', 'retry'].includes(action)) {
        resetMetadata();
        for (const select of sourceFilters) select.selectedIndex = 0;
        selected.clear(); drafts.clear(); report = null; $('sv-report').hidden = true;
      }
      acceptStatus(data);
    } catch (error) {
      if (request !== statusRequest) return;
      if ($('history-detail-dialog').open) $('history-detail-content').append(el('dd', 'notice', errorText(error)));
      else notice(dialog.open ? 'sv-dialog-error' : 'sv-error', errorText(error));
    } finally {
      launching = false;
      $('sv-back').disabled = false;
      if (dialog.open && !job.running && mode !== 'waiting') $('sv-next').disabled = false;
      updateControls();
      if (request === statusRequest) schedule();
    }
  }
  $('sv-scan').addEventListener('click', () => launch('scan'));
  $('sv-cancel').addEventListener('click', () => launch('cancel'));
  function navigate() {
    if (!config) { connectionChanged(); return; }
    if (state.page === 'settings') renderInstances();
    updateControls();
    if (state.page === 'settings' && !$('settings-vault').hidden && draft.enabled && !options && !$('sv-options').disabled) loadOptions();
    if (state.page === 'seedvault' && config.enabled) poll();
    else schedule();
  }
  return { navigate, updateControls, connectionChanged, historyDetails, hasUnsavedChanges: () => !$('sv-unsaved-hint').hidden || saving };
}

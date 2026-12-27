'use strict';

// Display and filtering only. These names never identify a title or a file for import.
const ReleaseGroups = (() => {
  const unknown = '?';
  const placeholder = /^(?:no[ ._-]?group|unknown|unbekannt|none|null|undefined|n\/a|0)$/i;
  const technical = /^(?:\d+[pi]?|[xh]26[45]|xvid|divx|avc|hevc|av1|vc1|mpeg2|4k|uhd|hdr(?:10)?|hdr10plus|dv|sdr|web|webdl|webrip|bluray|bdrip|hdtv|dvd|dvdrip|hd|ma|dl|de|ger|german|multi|rip|ray|remux|dts|e?ac3|aac|flac|atmos|truehd|repack|proper|internal|s\d+(?:e\d+)?|(?:tmdb|tvdb|imdb)(?:id)?(?:tt)?\d+)$/i;
  const marker = /(?:^|[^a-z0-9])(?:(?:19|20)\d{2}|s\d{1,3}(?:e\d+)?|\d{3,4}[pi]|4k|uhd|[hx][. ]?26[45]|xvid|divx|avc|hevc|av1|web(?:[. -]?(?:dl|rip))?|blu[. -]?ray|hdtv|dvd(?:rip)?|bdrip|bd(?:25|50|66|100)|remux)(?![a-z0-9])/i;
  const collator = new Intl.Collator('de', { numeric: true, sensitivity: 'base' });
  const count = new Intl.NumberFormat('de-DE');
  const menus = new WeakMap();

  function fromLabel(label) {
    if (!label || typeof label !== 'string') return '';
    const stem = label.trim().replace(/\.(?:mkv|mp4|avi|m4v|iso|ts|m2ts|mov|wmv|mpg|mpeg)$/i, '');
    const suffix = stem.match(/-([a-z0-9][a-z0-9_]{1,39})$/i);
    if (suffix && !technical.test(suffix[1]) && !placeholder.test(suffix[1]) &&
        marker.test(stem.slice(0, suffix.index))) return suffix[1];
    const prefix = stem.match(/^\[([a-z0-9][a-z0-9_.-]{1,39})\][ ._]/i);
    if (prefix && !technical.test(prefix[1].replace(/[._-]/g, '')) && !placeholder.test(prefix[1]) &&
        marker.test(stem.slice(prefix[0].length))) return prefix[1];
    return '';
  }

  function name(file) {
    const group = typeof file.release_group === 'string' ? file.release_group.trim() : '';
    if (group && !placeholder.test(group)) return group;
    // SeedVault has the original torrent name, even for abbreviated scene files.
    const torrent = file.torrent || file.torrent_name || file.name;
    const release = fromLabel(torrent);
    if (release) return release;
    const path = file.relative_path || file.path || file.source || '';
    const parts = path.split(/[\\/]/);
    const filename = fromLabel(parts.pop());
    if (filename) return filename;
    // Only inspect release folders inside torrents, never library parent names.
    return file.relative_path || file.kind ? fromLabel(parts.pop()) : '';
  }

  function key(file) {
    return name(file).toLowerCase() || unknown;
  }

  function matches(file, value) {
    return !value || key(file) === value;
  }

  // Count each visible row once per group. A row can include files from several groups.
  function populateRows(select, rows, filesForRow, rowKey = row => row) {
    const groups = new Map(), total = new Set();
    for (const row of rows) {
      const id = rowKey(row);
      total.add(id);
      for (const file of filesForRow(row)) {
        const label = name(file);
        const value = label.toLowerCase() || unknown;
        if (!groups.has(value)) groups.set(value, { label: label || 'Unbekannt', ids: new Set() });
        groups.get(value).ids.add(id);
      }
    }
    const choices = [...groups].sort(([a], [b]) => a === unknown ? 1 : b === unknown ? -1 : collator.compare(a, b))
      .map(([value, group]) => [value, group.label, group.ids.size]);
    choices.unshift(['', 'Alle Release-Gruppen', total.size]);
    const signature = JSON.stringify(choices);
    // Leave an open dropdown alone while the dashboard polls for new results.
    if (menus.get(select) !== signature) {
      const current = select.value;
      select.replaceChildren(...choices.map(([value, label, size]) => new Option(label + ' (' + count.format(size) + ')', value)));
      select.value = groups.has(current) ? current : '';
      select.disabled = !groups.size;
      menus.set(select, signature);
    }
    return select.value;
  }

  function populate(select, files, rowKey) {
    return populateRows(select, files, file => [file], rowKey);
  }

  return { name, key, matches, populate, populateRows };
})();

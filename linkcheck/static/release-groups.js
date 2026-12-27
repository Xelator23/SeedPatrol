'use strict';

// Display and filtering only. These names never identify a title or a file for import.
const ReleaseGroups = (() => {
  const unknown = '?';
  const placeholder = /^(?:no[ ._-]?group|unknown|unbekannt|none|null|undefined|n\/a|0)$/i;
  const technical = /^(?:\d+[pi]?|[xh]26[45]|xvid|divx|avc|hevc|av1|vc1|mpeg2|4k|uhd|hdr(?:10)?|hdr10plus|dv|sdr|web|webdl|webrip|bluray|bdrip|hdtv|dvd|dvdrip|hd|ma|dl|de|ger|german|multi|rip|ray|remux|dts|e?ac3|aac|flac|atmos|truehd|repack|proper|internal|s\d+(?:e\d+)?|(?:tmdb|tvdb|imdb)(?:id)?(?:tt)?\d+)$/i;
  const marker = /(?:^|[^a-z0-9])(?:(?:19|20)\d{2}|s\d{1,3}(?:e\d+)?|\d{3,4}[pi]|4k|uhd|[hx][. ]?26[45]|xvid|divx|avc|hevc|av1|web(?:[. -]?(?:dl|rip))?|blu[. -]?ray|hdtv|dvd(?:rip)?|bdrip|bd(?:25|50|66|100)|remux)(?![a-z0-9])/i;
  const collator = new Intl.Collator('de', { numeric: true, sensitivity: 'base' });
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

  function matches(file, value) {
    return !value || (name(file).toLowerCase() || unknown) === value;
  }

  function options(files) {
    const names = new Map();
    for (const file of files) {
      const label = name(file);
      const key = label.toLowerCase() || unknown;
      if (!names.has(key)) names.set(key, label || 'Unbekannt');
    }
    return [...names].sort(([a], [b]) => a === unknown ? 1 : b === unknown ? -1 : collator.compare(a, b));
  }

  function populate(select, files) {
    const previous = menus.get(select);
    if (previous?.files === files) return select.value;
    const choices = options(files);
    const signature = JSON.stringify(choices);
    // Leave an open dropdown alone while the dashboard polls for new results.
    if (previous?.signature !== signature) {
      const current = select.value;
      select.replaceChildren(new Option('Alle Release-Gruppen', ''), ...choices.map(([value, label]) => new Option(label, value)));
      select.value = choices.some(([value]) => value === current) ? current : '';
      select.disabled = !choices.length;
    }
    menus.set(select, { files, signature });
    return select.value;
  }

  return { name, matches, options, populate };
})();

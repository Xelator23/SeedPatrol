'use strict';

// qBittorrent labels, independent of the native Radarr / Sonarr tags.
function libraryTagRules(row) {
  return { add_tags: [...(row?.add_tags || [])], remove_tags: [...(row?.remove_tags || [])] };
}

function libraryImportTags(options, library) {
  const { add_tags, remove_tags } = libraryTagRules(options.tag_rules?.[library || 'radarr']);
  const names = new Set((options.tags || []).filter(tag => typeof tag === 'string' && tag));
  if (add_tags.some(tag => !names.has(tag))) {
    throw new Error('Ein vorgegebener Tag fehlt in qBittorrent. Bitte die Instanz in Settings prüfen.');
  }
  const hints = [];
  if (add_tags.length) hints.push('Fest vorgegeben · ' + add_tags.join(', '));
  if (remove_tags.length) hints.push('Ausgeschlossen · ' + remove_tags.join(', '));
  return {
    hint: hints.join(' · '),
    tags: [...names].map(name => ({
      name, selected: add_tags.includes(name), locked: add_tags.includes(name) || remove_tags.includes(name)
    }))
  };
}

// Shared with SeedVault. Preserve selected names even if the catalog is unavailable.
function renderTorrentTagFields({ area, el, prefix, caption, names, rules, change }) {
  const used = new Set([...rules.add_tags, ...rules.remove_tags]);
  const available = new Set(names || []);
  const choices = [...available].filter(name => !used.has(name));
  area.replaceChildren();
  for (const [action, label] of [['add', 'Tags hinzufügen'], ['remove', 'Tags entfernen']]) {
    const key = action + '_tags', selected = rules[key];
    const box = el('div'), field = el('label', 'sv-field', label), select = el('select');
    select.id = prefix + '-' + action + '-tags';
    select.setAttribute('aria-label', caption + ' · ' + label);
    const update = tags => {
      change(key, tags);
      area.querySelector('#' + select.id)?.focus();
    };
    select.add(new Option(!names ? 'Tags nicht geladen' : choices.length ? 'Tag wählen' : 'Keine weiteren Tags', ''));
    for (const tag of choices) select.add(new Option(tag, tag));
    select.addEventListener('change', () => { if (select.value) update([...selected, select.value]); });
    field.append(select);
    const chips = el('div', 'sv-tag-choices');
    for (const name of selected) {
      const unavailable = names && !available.has(name);
      const text = name + (unavailable ? ' · nicht verfügbar' : '') + ' ×';
      const chip = el('button', 'button secondary compact', text);
      chip.type = 'button';
      chip.setAttribute('aria-label', caption + ' · ' + label + ' · ' + name + ' abwählen');
      chip.addEventListener('click', () => update(selected.filter(tag => tag !== name)));
      chips.append(chip);
    }
    box.append(field, chips);
    area.append(box);
  }
}

function createInstanceTagEditors({ $, el, api, errorText, markSettingsChanged, updateSettingsControls }) {
  const rules = new WeakMap(), editors = new WeakMap();
  let names, hint = '', version = 0, loading = false, number = 0;
  const services = [$('settings-radarr-fields'), $('settings-sonarr-fields')];

  function draw(panel) {
    const { row, prefix, caption } = editors.get(panel);
    panel.querySelector('[role=status]').textContent = hint;
    renderTorrentTagFields({
      area: panel.querySelector('.sv-tag-actions'), el, prefix, caption, names, rules: rules.get(row),
      change(key, tags) {
        rules.get(row)[key] = tags;
        markSettingsChanged(panel);
        draw(panel);
      }
    });
  }

  async function load() {
    if (loading || !services.some(service => service.open)) return;
    const generation = ++version;
    loading = true;
    const panels = () => document.querySelectorAll('.instance-tags');
    for (const panel of panels()) panel.querySelector('[role=status]').textContent = 'Tags werden geladen …';
    try {
      const data = await api('/api/library-tags/options');
      if (generation !== version) return;
      if (!Array.isArray(data.tags)) throw new Error('Ungültige Tag-Liste.');
      names = data.tags;
      hint = names.length ? '' : 'Keine Tags in qBittorrent vorhanden.';
    } catch (error) {
      if (generation !== version) return;
      names = null;
      hint = 'Tags konnten nicht geladen werden. ' + errorText(error);
    } finally {
      if (generation === version) {
        loading = false;
        panels().forEach(draw);
        updateSettingsControls();
      }
    }
  }

  for (const service of services) service.addEventListener('toggle', () => {
    if (service.open && !names && service.querySelector('.instance-tags')) load();
  });

  function attach(row, container, saved, service) {
    const panel = el('section', 'instance-tags'), head = el('div', 'instance-tags-head');
    const reload = el('button', 'button secondary compact', 'Tags neu laden');
    reload.type = 'button';
    reload.addEventListener('click', load);
    head.append(el('strong', '', 'qBittorrent-Tags · optional'), reload);
    const status = el('p', 'small muted');
    status.setAttribute('role', 'status');
    panel.append(head, el('p', 'small muted', 'Für neue Torrent-Importe, bestätigte Hardlinks und erfolgreiche Release-Wechsel. Bestehende Verknüpfungen kannst du über „Tags abgleichen“ prüfen.'), status, el('div', 'sv-grid sv-tag-actions'));
    const prefix = 'instance-' + service + '-' + (++number);
    editors.set(panel, { row, prefix, caption: saved.name || 'Neue Instanz' });
    rules.set(row, libraryTagRules(saved));
    container.append(panel);
    draw(panel);
  }

  function reset() {
    version++;
    names = null;
    loading = false;
    hint = '';
    for (const service of ['radarr', 'sonarr']) $(service + '-active-tags').replaceChildren();
  }

  return { attach, reset, load, read: row => libraryTagRules(rules.get(row)) };
}

async function runLibraryTags(api, action, body, progress, pause = () => new Promise(resolve => setTimeout(resolve, 900))) {
  const { job } = await api('/api/library-tags/' + action + '?background=1', 'POST', body);
  if (!job) throw new Error('Der Auftrag konnte nicht bestätigt werden.');
  while (true) {
    const data = await api('/api/library-tags/status?job=' + encodeURIComponent(job));
    if (!data.running) return data;
    progress(data);
    await pause();
  }
}

function createLibraryTagDialog({ $, el, api, state, currentLibrary, libraryName, errorText, returnFocus, refresh }) {
  const dialog = $('library-tags-dialog'), heading = $('library-tags-heading'), status = $('library-tags-status');
  const open = $('library-tags-open'), submit = $('library-tags-apply'), error = $('library-tags-error');
  const list = $('library-tags-list');
  let busy = false, unread = false, token = null, library;

  function controls(enabled) {
    open.disabled = !busy && !enabled;
    const show = busy || (unread && currentLibrary() === library);
    open.querySelector('span').textContent = show ? 'Tag-Abgleich ansehen' : 'Tags abgleichen';
    submit.disabled = !token || !enabled || state.data?.config?.repair_enabled !== true || library !== currentLibrary();
  }

  function showPlan(plan) {
    if (plan.library !== library || !Array.isArray(plan.entries)) throw new Error('Vorschau nicht mehr gültig.');
    heading.textContent = [libraryName(library), plan.instance].filter(Boolean).join(' · ');
    const count = plan.entries.length;
    status.textContent = count + ' zu ändern · ' + plan.unchanged + ' unverändert · ' + plan.skipped + ' übersprungen';
    if (!count) return;
    const fragment = document.createDocumentFragment();
    for (const entry of plan.entries) {
      const item = el('li', 'repair-file');
      item.append(el('strong', '', entry.name), el('p', 'small muted', entry.hash));
      if (entry.add_tags.length) item.append(el('p', 'tag-add', 'Hinzufügen · ' + entry.add_tags.join(', ')));
      if (entry.remove_tags.length) item.append(el('p', 'tag-remove', 'Entfernen · ' + entry.remove_tags.join(', ')));
      fragment.append(item);
    }
    list.append(fragment);
    if (state.data?.config?.repair_enabled !== true) {
      status.textContent += ' · Aktiviere die Schreibfunktionen in Settings, um die Änderungen zu übernehmen.';
      return;
    }
    token = plan.token;
    submit.textContent = count === 1 ? 'Tags für 1 Torrent ändern' : 'Tags für ' + count + ' Torrents ändern';
    submit.hidden = false;
  }

  async function run(action, body) {
    busy = true;
    token = null;
    error.hidden = submit.hidden = true;
    list.replaceChildren();
    dialog.scrollTop = 0;
    controls(false);
    const label = action === 'preview' ? 'Verknüpfungen werden geprüft' : 'Tags werden geändert';
    status.textContent = label + ' … Du kannst den Dialog währenddessen schließen.';
    try {
      const result = await runLibraryTags(api, action, body, progress => {
        status.textContent = [label, progress.total && progress.current + ' / ' + progress.total, progress.detail]
          .filter(Boolean).join(' · ');
      });
      if (action === 'preview') showPlan(result);
      else {
        status.textContent = result.applied + ' geändert · ' + result.skipped + ' nicht bestätigt';
        for (const item of result.errors) {
          const row = el('li', 'repair-file');
          row.append(el('strong', '', item.name), el('p', 'tag-remove', item.message));
          list.append(row);
        }
      }
    } catch (reason) {
      status.textContent = action === 'preview' ? 'Vorschau nicht verfügbar.' : 'Änderungen nicht vollständig bestätigt. Vor einem neuen Versuch den Stand prüfen.';
      error.textContent = errorText(reason);
      error.hidden = false;
    } finally {
      busy = false;
      unread = !dialog.open;
      controls(!state.data?.scan?.running && !state.pending);
      await refresh();
    }
  }

  open.addEventListener('click', () => {
    dialog.showModal();
    if (busy || (unread && currentLibrary() === library)) {
      unread = false;
      return;
    }
    library = currentLibrary();
    heading.textContent = libraryName(library);
    run('preview', { library });
  });
  submit.addEventListener('click', () => {
    if (!busy && token && !submit.disabled) run('apply', { token });
  });
  $('library-tags-close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    controls(!state.data?.scan?.running && !state.pending);
    returnFocus(open);
  });
  return { controls };
}

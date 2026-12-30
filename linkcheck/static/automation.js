'use strict';

function automationSchedule(row) {
  const { id, enabled, deep, auto_search = false, auto_repair = false, auto_import = false,
    import_category = '', import_tags = [], mode, time, hours } = row;
  return { id, enabled, deep, auto_search, auto_repair, auto_import: enabled && auto_search && auto_import,
    import_category, import_tags, mode, time, hours };
}

function automationTagChoices(catalog, rules, selected) {
  const { add_tags, remove_tags } = libraryTagRules(rules);
  const names = new Set(catalog || []);
  const locked = new Set([...add_tags, ...remove_tags]);
  const optional = [...names].filter(tag => !locked.has(tag));
  const shown = optional.length > 8 ? selected : [...new Set([...selected, ...optional])];
  return {
    chips: shown.map(name => ({
      name, selected: selected.includes(name), missing: catalog && !names.has(name), excluded: remove_tags.includes(name)
    })),
    more: optional.length > 8 ? optional.filter(tag => !selected.includes(tag)) : [],
    hint: [add_tags.length && 'Fest vorgegeben · ' + add_tags.join(', '),
      remove_tags.length && 'Ausgeschlossen · ' + remove_tags.join(', ')].filter(Boolean).join(' · ')
  };
}

function automationTargetIssue(current, stored, catalog) {
  // An unavailable client must never prevent revoking a previous authorization.
  if (!current.auto_import || stored.auto_import && stored.import_category === current.import_category &&
      JSON.stringify(stored.import_tags) === JSON.stringify(current.import_tags)) return '';
  if (!catalog) return 'Bitte zuerst die Kategorien und Tags aus qBittorrent laden.';
  if (!catalog.categories.includes(current.import_category)) return 'Bitte eine verfügbare qBittorrent-Kategorie wählen.';
  const { add_tags, remove_tags } = libraryTagRules(stored.tag_rules);
  if (add_tags.some(tag => !catalog.tags.includes(tag))) return 'Ein fester Tag der Instanz fehlt in qBittorrent.';
  if (current.import_tags.some(tag => !catalog.tags.includes(tag) || remove_tags.includes(tag))) {
    return 'Bitte fehlende oder ausgeschlossene Tags abwählen.';
  }
  return '';
}

function createAutomationSettings(deps) {
  const { $, el, api, errorText, state, revision } = deps;
  const form = $('automation-form'), fields = $('automation-fields'), zone = $('automation-timezone');
  const list = $('automation-rows'), feedback = $('automation-feedback'), error = $('automation-error');
  const labels = {
    running: 'Läuft', success: 'Abgeschlossen', cancelled: 'Abgebrochen', error: 'Fehlgeschlagen',
    unavailable: 'Nicht verfügbar', interrupted: 'Unterbrochen', partial: 'Teilweise abgeschlossen'
  };
  const localZone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  let saved = null, loading = false, saving = false, dirty = false, conflict = false;
  let generation = 0, editorRevision = '';
  const selectedTags = new WeakMap();
  let catalog = null, catalogLoading = false, catalogError = '', catalogGeneration = 0;
  const crossRepair = createCrossRepair({ ...deps, labels, updateTab, dateFormatter });
  function updateTab() {
    $('settings-tab-automation').classList.toggle('has-changes', dirty || crossRepair.hasUnsavedChanges());
  }
  function markConflict() {
    conflict = true;
    notice('Die gespeicherten Zeitpläne oder Verbindungen haben sich geändert. Bitte die Zeitpläne neu laden.');
    updateControls();
  }

  function settings(data) {
    return {
      timezone: data.timezone || localZone,
      schedules: data.schedules.map(automationSchedule)
    };
  }
  function draft() {
    return {
      timezone: zone.value.trim(),
      schedules: [...list.children].map(row => {
        const { enabled, deep, auto_search, auto_repair, auto_import, import_category, mode, time, hours } = controls(row);
        return automationSchedule({ id: row.dataset.id, enabled: enabled.checked, deep: deep.value === 'true',
          auto_search: !!auto_search?.checked, auto_repair: !!auto_repair?.checked,
          auto_import: !!auto_import?.checked, import_category: import_category?.value, import_tags: selectedTags.get(row),
          mode: mode.value, time: time.value || time.defaultValue,
          hours: Number.isInteger(hours.valueAsNumber) && hours.valueAsNumber >= 1 && hours.valueAsNumber <= 168
            ? hours.valueAsNumber : Number(hours.defaultValue) });
      })
    };
  }
  function controls(row) {
    return Object.fromEntries([...row.querySelectorAll('[data-field]')].map(input => [input.dataset.field, input]));
  }
  function drawOptions(row, item) {
    const { import_category: select } = controls(row);
    if (!select) return;
    const category = select.value;
    const names = catalog?.categories || [];
    select.replaceChildren(new Option('Kategorie wählen', ''));
    if (category && !names.includes(category)) {
      select.add(new Option(category + (catalog ? ' · fehlt' : ''), category));
    }
    for (const name of names) select.add(new Option(name, name));
    select.value = category;
    const tags = row.querySelector('.automation-tags');
    const choices = automationTagChoices(catalog?.tags, item.tag_rules, selectedTags.get(row));
    tags.replaceChildren();
    for (const tag of choices.chips) {
      const chip = el('button', 'automation-tag', tag.name + (tag.excluded ? ' · ausgeschlossen' : tag.missing ? ' · fehlt' : ''));
      chip.type = 'button';
      chip.dataset.tag = tag.name;
      chip.setAttribute('aria-pressed', String(tag.selected));
      tags.append(chip);
    }
    if (choices.more.length) {
      const more = el('select', 'automation-more');
      more.setAttribute('aria-label', 'Weiteren qBittorrent-Tag hinzufügen');
      more.add(new Option('Tag hinzufügen', ''));
      for (const name of choices.more) more.add(new Option(name, name));
      tags.append(more);
    }
    if (!tags.children.length && catalog) tags.textContent = 'Keine weiteren Tags vorhanden.';
    row.querySelector('.automation-rules').textContent = choices.hint;
    row.querySelector('.automation-retry').disabled = catalogLoading;
    row.querySelector('.automation-catalog-status').textContent = catalogLoading ? 'Kategorien und Tags werden geladen …'
      : catalogError || (catalog && !names.length ? 'Keine Kategorien in qBittorrent vorhanden.' : '');
  }
  async function loadOptions(force = false) {
    if (catalogLoading || !force && (catalog || catalogError)) return;
    const request = ++catalogGeneration;
    catalogLoading = true;
    const redraw = () => saved.schedules.forEach((item, index) => drawOptions(list.children[index], item));
    redraw();
    try {
      const data = await api('/api/torrent-import/options');
      if (request !== catalogGeneration) return;
      if (!Array.isArray(data.categories) || !Array.isArray(data.tags)) throw new Error('Unvollständige Importoptionen.');
      catalog = { categories: data.categories.map(c => c.name).filter(Boolean), tags: data.tags };
      catalogError = '';
    } catch (reason) {
      if (request !== catalogGeneration) return;
      catalog = null;
      catalogError = 'Importoptionen konnten nicht geladen werden. ' + errorText(reason);
    } finally {
      if (request === catalogGeneration) {
        catalogLoading = false;
        redraw();
        updateStatus();
      }
    }
  }
  function toggleTag(row, name) {
    if (!name) return;
    const tags = selectedTags.get(row);
    selectedTags.set(row, tags.includes(name) ? tags.filter(tag => tag !== name) : [...tags, name]);
    drawOptions(row, saved.schedules.find(item => item.id === row.dataset.id));
    edited(row);
    const buttons = [...row.querySelectorAll('.automation-tag')];
    (buttons.find(button => button.dataset.tag === name) || row.querySelector('.automation-more') || controls(row).import_category).focus();
  }
  function updateRow(row) {
    const { enabled, deep, mode, time, hours, auto_import, auto_search } = controls(row);
    if (auto_import && (!enabled.checked || !auto_search.checked)) auto_import.checked = false;
    const daily = mode.value === 'daily';
    deep.disabled = !enabled.checked || deep.options.length === 1;
    mode.disabled = !enabled.checked;
    time.closest('label').hidden = !daily;
    time.disabled = !enabled.checked || !daily;
    hours.closest('label').hidden = daily;
    hours.disabled = !enabled.checked || daily;
  }
  function makeRow(item) {
    const row = $('automation-template').content.firstElementChild.cloneNode(true);
    row.dataset.id = item.id;
    const { enabled, deep, auto_search, auto_repair, auto_import, import_category, mode, time, hours } = controls(row);
    const page = item.library === 'radarr' ? 'movies' : item.library;
    const icon = document.querySelector('.app-nav [data-page-link="' + page + '"] svg');
    if (icon) row.querySelector('.automation-name').prepend(icon.cloneNode(true));
    if (item.library === 'seedvault') {
      deep.replaceChildren(new Option('Abgleich', 'false'));
      row.querySelector('.automation-followups').remove();
    } else {
      auto_search.checked = !!item.auto_search;
      auto_repair.checked = !!item.auto_repair;
      auto_import.checked = !!item.auto_import;
      if (item.import_category) import_category.add(new Option(item.import_category, item.import_category, true, true));
      selectedTags.set(row, item.import_tags || []);
      drawOptions(row, item);
    }
    enabled.checked = item.enabled;
    deep.value = String(item.deep);
    mode.value = item.mode;
    time.defaultValue = item.time;
    hours.defaultValue = item.hours;
    updateRow(row);
    return row;
  }
  function updateFollowups(row, item, current) {
    if (item.library === 'seedvault') return;
    const { auto_search, auto_repair, auto_import, import_category } = controls(row);
    for (const [input, hint] of [[auto_search, item.search_hint], [auto_repair, item.repair_hint]]) {
      // A saved action can always be switched off, even if a prerequisite has since changed.
      input.disabled = !input.checked && (!current.enabled || !!hint);
      const recommendDeep = input === auto_repair && current.enabled && input.checked && !current.deep;
      input.closest('label').querySelector('.automation-hint').textContent = hint ||
        (recommendDeep ? 'Der normale Scan nutzt vorhandene SHA-Prüfungen. Für neue Kopien empfehlen wir den SHA-Tiefenscan.' : '');
    }
    const unavailable = !current.enabled || !current.auto_search;
    const hint = item.import_hint || item.search_hint;
    auto_import.disabled = !current.auto_import && (unavailable || !!hint);
    row.querySelector('.automation-options').hidden = !current.auto_import;
    import_category.disabled = !current.auto_import;
    import_category.setCustomValidity(automationTargetIssue(current, item, catalog));
    row.querySelector('.automation-import-hint').textContent = hint ||
      (unavailable ? 'Zuerst Zeitplan und Cross-Seed-Suche aktivieren.' :
        current.auto_import ? 'Nur nach vollständiger Suche und erfolgreicher Dateiprüfung. SeedPatrol legt Hardlinks an und fügt die Torrents in qBittorrent hinzu.' :
        'Die Suche speichert Treffer in der History. Es werden keine Torrents hinzugefügt.');
  }
  function summary(row, current, item) {
    const interval = current.hours === 1 ? 'Stündlich' : 'Alle ' + current.hours + ' Stunden';
    row.querySelector('.automation-timing').textContent = !current.enabled ? 'Aus' :
      current.mode === 'daily' ? 'Täglich ' + current.time : interval;
    const service = (selector, enabled, hint, value) => {
      const node = row.querySelector(selector);
      node.lastElementChild.textContent = item.library === 'seedvault' ? '–' :
        !enabled ? 'Aus' : hint ? 'Nicht verfügbar' : value;
      node.classList.toggle('is-active', enabled && !hint);
      node.classList.toggle('is-warning', enabled && !!hint);
    };
    const blocked = !item.available || item.search_hint;
    service('.automation-search', current.enabled && current.auto_search, blocked, 'Aktiv');
    service('.automation-destination', current.auto_import, blocked || item.import_hint, current.import_category || 'Kategorie wählen');
  }
  function importCount() {
    const instances = saved.schedules.filter(row => row.library !== 'seedvault');
    const count = instances.filter(row => row.auto_import).length;
    return 'Auto-Import bei ' + count + ' von ' + instances.length + (instances.length === 1 ? ' Instanz' : ' Instanzen');
  }
  function updateControls() {
    fields.disabled = !saved || saving;
    $('automation-reload').disabled = saving || loading;
    $('automation-save').disabled = saving || conflict || !dirty;
    updateTab();
    $('automation-interval-note').hidden = !list.querySelector('[data-field="hours"]:enabled');
  }
  function notice(message = '') {
    error.textContent = message;
    error.hidden = !message;
  }
  function dateFormatter() {
    let formatter;
    try { formatter = new Intl.DateTimeFormat('de-DE', { timeZone: saved?.timezone || localZone, dateStyle: 'medium', timeStyle: 'short' }); }
    catch { /* Older browsers may not recognize every zone in the server's timezone database. */ }
    return value => formatter ? formatter.format(new Date(value)) : new Date(value).toISOString().slice(0, 16).replace('T', ' ') + ' UTC';
  }
  function updateStatus() {
    const stored = settings(saved), changes = draft(), date = dateFormatter();
    saved.schedules.forEach((item, index) => {
      const row = list.children[index];
      row.setAttribute('aria-label', item.label);
      row.querySelector('strong').textContent = item.label;
      const hint = row.querySelector('.automation-availability');
      hint.hidden = item.available;
      hint.textContent = item.library === 'seedvault' ? 'SeedVault aktivieren und Quellen wählen.' : 'Verbindung und Pfade prüfen.';
      const next = row.querySelector('.automation-next');
      const current = changes.schedules[index];
      summary(row, current, item);
      updateFollowups(row, item, current);
      if (current.enabled !== item.enabled) next.textContent = current.enabled ? 'Wird beim Speichern aktiviert' : 'Wird beim Speichern deaktiviert';
      else if (!item.enabled) next.textContent = 'Ausgeschaltet';
      else if (changes.timezone !== stored.timezone || JSON.stringify(current) !== JSON.stringify(stored.schedules[index])) next.textContent = 'Zeitplan geändert';
      else next.textContent = item.next_run ? 'Nächster Start · ' + date(item.next_run) : 'Aktiv';
      const last = row.querySelector('.automation-last');
      last.dataset.status = item.last_status || '';
      last.textContent = item.last_run ? (labels[item.last_status] || 'Letzter Start') + ' · ' + date(item.last_run) : '';
      row.querySelector('.automation-report').textContent = item.last_report || '';
    });
  }
  function apply(data) {
    if (!$('automation-zones').children.length) {
      const names = Intl.supportedValuesOf?.('timeZone') || ['Europe/Berlin', 'Europe/Vienna', 'Europe/Zurich'];
      const zones = new Set([localZone, 'UTC', ...names]);
      $('automation-zones').replaceChildren(...Array.from(zones, name => new Option(name, name)));
    }
    const open = saved ? list.querySelector('[open]')?.dataset.id : data.schedules[0]?.id;
    saved = data;
    zone.value = data.timezone || localZone;
    list.replaceChildren(...data.schedules.map(makeRow));
    const selected = [...list.children].find(row => row.dataset.id === open);
    if (selected) selected.open = true;
    dirty = conflict = false;
    notice();
    updateStatus();
    crossRepair.updateStatus();
  }
  async function refresh(reset = false) {
    if (saving || loading || state.page !== 'settings' || $('settings-automation').hidden || document.hidden) return;
    if (reset && dirty && !window.confirm('Ungespeicherte Zeitpläne verwerfen?')) return;
    loading = true;
    const request = ++generation;
    const currentRevision = revision();
    if (!saved || reset) feedback.textContent = 'Zeitpläne werden geladen …';
    updateControls();
    try {
      const data = await api('/api/automation');
      if (request !== generation) return;
      // Regular dashboard polls only update timestamps, never the active editor.
      if (currentRevision && currentRevision !== revision()) return;
      if (reset || !saved || editorRevision !== revision()) {
        if (!reset && dirty) return markConflict();
        editorRevision = revision();
        ++catalogGeneration;
        catalog = null; catalogLoading = false; catalogError = '';
        apply(data);
        feedback.textContent = importCount();
      } else if (JSON.stringify(settings(saved)) !== JSON.stringify(settings(data))) {
        if (dirty) markConflict();
        else {
          apply(data);
          feedback.textContent = importCount();
        }
      } else {
        data.schedules.forEach((item, index) => {
          if (JSON.stringify(item.tag_rules) !== JSON.stringify(saved.schedules[index].tag_rules)) drawOptions(list.children[index], item);
        });
        saved = data;
        updateStatus();
      }
    } catch (reason) {
      if (request !== generation) return;
      feedback.textContent = '';
      notice('Zeitpläne konnten nicht geladen werden. ' + errorText(reason));
    } finally {
      if (request === generation) { loading = false; updateControls(); }
    }
  }
  function edited(row) {
    if (row) updateRow(row);
    updateStatus();
    dirty = JSON.stringify(draft()) !== JSON.stringify(settings(saved)) || !form.matches(':valid');
    if (!conflict) notice();
    feedback.textContent = dirty ? 'Änderungen noch nicht gespeichert.' : importCount();
    updateControls();
  }
  list.addEventListener('toggle', event => {
    if (event.target.open && controls(event.target).auto_import?.checked) loadOptions();
  }, true);
  list.addEventListener('click', event => {
    if (event.target.matches('.automation-retry')) loadOptions(true);
    if (event.target.matches('.automation-tag')) toggleTag(event.target.closest('.automation-row'), event.target.dataset.tag);
  });
  form.addEventListener('input', event => {
    const row = event.target.closest('.automation-row');
    if (event.target.matches('.automation-more')) return toggleTag(row, event.target.value);
    edited(row);
    if (event.target.dataset.field === 'auto_import' && event.target.checked) loadOptions();
  });
  $('automation-reload').addEventListener('click', () => refresh(true));
  form.addEventListener('invalid', event => {
    const row = event.target.closest('.automation-row');
    if (row && event.target === form.querySelector('input:invalid, select:invalid')) row.open = true;
  }, true);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (!dirty || conflict || saving) return;
    if (editorRevision !== revision()) return markConflict();
    const body = draft();
    ++generation;
    loading = false;
    saving = true;
    feedback.textContent = 'Zeitpläne werden gespeichert …';
    notice();
    updateControls();
    try {
      const data = await api('/api/automation', 'PUT', body);
      apply(data);
      feedback.textContent = 'Zeitpläne gespeichert. ' + importCount() + '.';
    } catch (reason) {
      feedback.textContent = '';
      notice(errorText(reason));
    } finally { saving = false; updateControls(); }
  });
  return {
    refresh() { refresh(); crossRepair.refresh(); },
    hasUnsavedChanges: () => dirty || saving || crossRepair.hasUnsavedChanges()
  };
}

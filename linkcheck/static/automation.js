'use strict';

function createAutomationSettings(deps) {
  const { $, api, errorText, state } = deps;
  const form = $('automation-form'), fields = $('automation-fields'), zone = $('automation-timezone');
  const list = $('automation-rows'), feedback = $('automation-feedback'), error = $('automation-error');
  const labels = {
    running: 'Läuft', success: 'Abgeschlossen', cancelled: 'Abgebrochen', error: 'Fehlgeschlagen',
    unavailable: 'Nicht verfügbar', interrupted: 'Unterbrochen', partial: 'Teilweise abgeschlossen'
  };
  const localZone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  let saved = null, loading = false, saving = false, dirty = false, conflict = false;
  let generation = 0;
  const crossRepair = createCrossRepair({ ...deps, labels, updateTab, dateFormatter });
  function updateTab() {
    $('settings-tab-automation').classList.toggle('has-changes', dirty || crossRepair.hasUnsavedChanges());
  }

  function settings(data) {
    return {
      timezone: data.timezone || localZone,
      schedules: data.schedules.map(({ id, enabled, deep, auto_search = false, auto_repair = false, mode, time, hours }) =>
        ({ id, enabled, deep, auto_search, auto_repair, mode, time, hours }))
    };
  }
  function draft() {
    return {
      timezone: zone.value.trim(),
      schedules: [...list.children].map(row => {
        const { enabled, deep, auto_search, auto_repair, mode, time, hours } = controls(row);
        return { id: row.dataset.id, enabled: enabled.checked, deep: deep.value === 'true',
          auto_search: !!auto_search?.checked, auto_repair: !!auto_repair?.checked,
          mode: mode.value, time: time.value || time.defaultValue,
          hours: Number.isInteger(hours.valueAsNumber) && hours.valueAsNumber >= 1 && hours.valueAsNumber <= 168
            ? hours.valueAsNumber : Number(hours.defaultValue) };
      })
    };
  }
  function controls(row) {
    return Object.fromEntries([...row.querySelectorAll('[data-field]')].map(input => [input.dataset.field, input]));
  }
  function updateRow(row) {
    const { enabled, deep, mode, time, hours } = controls(row);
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
    const { enabled, deep, auto_search, auto_repair, mode, time, hours } = controls(row);
    if (item.library === 'seedvault') {
      deep.replaceChildren(new Option('Abgleich', 'false'));
      row.querySelector('.automation-followups').remove();
    } else {
      auto_search.checked = !!item.auto_search;
      auto_repair.checked = !!item.auto_repair;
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
    const { auto_search, auto_repair } = controls(row);
    for (const [input, hint] of [[auto_search, item.search_hint], [auto_repair, item.repair_hint]]) {
      // A saved action can always be switched off, even if a prerequisite has since changed.
      input.disabled = !input.checked && (!current.enabled || !!hint);
      const recommendDeep = input === auto_repair && current.enabled && input.checked && !current.deep;
      input.closest('label').querySelector('.automation-hint').textContent = hint ||
        (recommendDeep ? 'Der normale Scan nutzt vorhandene SHA-Prüfungen. Für neue Kopien empfehlen wir den SHA-Tiefenscan.' : '');
    }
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
    saved = data;
    zone.value = data.timezone || localZone;
    list.replaceChildren(...data.schedules.map(makeRow));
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
    if (!saved || reset) feedback.textContent = 'Zeitpläne werden geladen …';
    updateControls();
    try {
      const data = await api('/api/automation');
      if (request !== generation) return;
      // Regular dashboard polls only update timestamps, never the active editor.
      if (reset || !saved) {
        apply(data);
        feedback.textContent = '';
      } else if (JSON.stringify(settings(saved)) !== JSON.stringify(settings(data))) {
        if (dirty) {
          conflict = true;
          notice('Die gespeicherten Zeitpläne oder Instanzen haben sich geändert. Bitte die Zeitpläne neu laden.');
        } else apply(data);
      } else {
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
  form.addEventListener('input', event => {
    const row = event.target.closest('.automation-row');
    if (row) updateRow(row);
    dirty = JSON.stringify(draft()) !== JSON.stringify(settings(saved)) || !form.matches(':valid');
    if (!conflict) notice();
    feedback.textContent = dirty ? 'Änderungen noch nicht gespeichert.' : '';
    updateStatus();
    updateControls();
  });
  $('automation-reload').addEventListener('click', () => refresh(true));
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (!dirty || conflict || saving) return;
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
      feedback.textContent = 'Zeitpläne gespeichert.';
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

'use strict';

function crossRepairSettings(schedules) {
  return schedules.map(({ id, enabled, hours, min_progress, nfo, subtitles }) =>
    ({ id, enabled, hours, min_progress, nfo, subtitles }));
}

// An open dialog must never confirm a plan from a different instance or browser.
function crossRepairReview(data, target, shownId, expired) {
  const item = data?.schedules.find(entry => entry.id === target);
  const result = data?.result?.target_id === target ? data.result : null;
  const plan = !result && data?.plan?.target_id === target ? data.plan : null;
  const error = data?.target_id === target ? data.error : '';
  const running = !!data?.running;
  const changed = shownId && shownId !== plan?.id;
  const blocked = running || !item?.available || !!item.repair_hint || !!error || changed ||
    !plan?.id || !plan.files.length || expired(plan);
  return { item, running, result, plan, error, changed, canApply: !blocked };
}

function createCrossRepair({ $, el, api, errorText, state, currentLibrary, refreshApp, formatDate,
    returnFocus, addDetail, isBusy, expired, labels, updateTab, dateFormatter }) {
  const path = '/api/cross-repair';
  const form = $('cross-repair-form'), rows = $('cross-repair-rows'), feedback = $('cross-repair-feedback');
  const dialog = $('cross-repair-dialog'), preview = $('cross-preview'), apply = $('cross-apply');
  let data, saved, dirty = false, conflict = false, loading = false, saving = false, generation = 0;
  let target = '', trigger, opening = false, sending = '', shownId = '', signature = '', failure = '';
  const hasUnsavedChanges = () => dirty || saving;
  const visible = () => state.page === 'settings' && !$('settings-automation').hidden;
  function message(node, text) {
    node.textContent = text || '';
    node.hidden = !text;
  }
  function controls(row) {
    return Object.fromEntries([...row.querySelectorAll('[data-field]')].map(input => [input.dataset.field, input]));
  }
  function draft() {
    return [...rows.children].map(row => {
      const { enabled, hours, min_progress, nfo, subtitles } = controls(row);
      return { id: row.dataset.id, enabled: enabled.checked, hours: hours.valueAsNumber,
        min_progress: min_progress.valueAsNumber, nfo: nfo.checked, subtitles: subtitles.checked };
    });
  }
  function makeRow(item) {
    const row = $('cross-repair-template').content.firstElementChild.cloneNode(true);
    row.dataset.id = item.id;
    for (const [key, input] of Object.entries(controls(row))) {
      if (input.type === 'checkbox') input.checked = item[key];
      else input.value = item[key];
    }
    return row;
  }
  function updateStatus() {
    $('cross-repair-fields').disabled = !saved || saving;
    $('cross-repair-save').disabled = saving || conflict || !dirty;
    $('cross-repair-reload').disabled = loading || saving;
    updateTab();
    if (!saved) return;
    const date = dateFormatter();
    saved.forEach((item, index) => {
      const row = rows.children[index], { enabled, hours, nfo, subtitles } = controls(row);
      row.setAttribute('aria-label', item.label);
      row.querySelector('strong').textContent = item.label;
      const hint = item.repair_hint || (!item.available ? 'Verbindung und Pfade prüfen.' : '');
      enabled.disabled = !enabled.checked && !!hint;
      hours.disabled = !enabled.checked && hours.validity.valid;
      nfo.setCustomValidity(!nfo.checked && !subtitles.checked ? 'Wähle NFOs oder Untertitel aus.' : '');
      const button = row.querySelector('button');
      button.disabled = !item.available || dirty || conflict || !!sending || isBusy() || data.running;
      button.setAttribute('aria-label', 'Jetzt prüfen · ' + item.label);
      const next = row.querySelector('.automation-next');
      if (enabled.checked !== item.enabled) next.textContent = enabled.checked ? 'Wird beim Speichern aktiviert' : 'Wird beim Speichern deaktiviert';
      else if (!item.enabled) next.textContent = 'Automatik aus';
      else if (item.hours !== hours.valueAsNumber) next.textContent = 'Intervall geändert';
      else next.textContent = item.next_run ? 'Nächster Start · ' + date(item.next_run) : 'Aktiv';
      const last = row.querySelector('.automation-last');
      last.dataset.status = item.last_status || '';
      message(last, item.last_run && (labels[item.last_status] || 'Letzter Start') + ' · ' + date(item.last_run));
      row.querySelector('.automation-hint').textContent = hint;
      row.querySelector('.automation-report').textContent = item.last_report || '';
    });
  }
  function accept(response, reset = false) {
    opening = false;
    data = response;
    if (!saved || reset || JSON.stringify(crossRepairSettings(data.schedules)) !== JSON.stringify(crossRepairSettings(saved))) {
      if (dirty && !reset) {
        conflict = true;
        message($('cross-repair-error'), 'Einstellungen oder Instanzen haben sich geändert. Bitte neu laden.');
      } else {
        rows.replaceChildren(...data.schedules.map(makeRow));
        dirty = conflict = false;
        feedback.textContent = '';
        message($('cross-repair-error'));
      }
    }
    if (!conflict) saved = data.schedules;
    updateStatus();
    render();
  }
  async function refresh(reset = false) {
    if (loading || saving || sending || document.hidden || (!visible() && !dialog.open)) return;
    if (reset && dirty && !window.confirm('Ungespeicherte Reparatureinstellungen verwerfen?')) return;
    const request = ++generation;
    loading = true;
    updateStatus();
    try {
      const response = await api(path);
      if (request === generation) accept(response, reset);
    } catch (reason) {
      if (request !== generation) return;
      const text = errorText(reason);
      if (dialog.open) { opening = false; failure = text; render(); }
      if (visible()) message($('cross-repair-error'), text);
    } finally {
      if (request === generation) { loading = false; updateStatus(); }
    }
  }
  form.addEventListener('input', () => {
    dirty = JSON.stringify(draft()) !== JSON.stringify(crossRepairSettings(saved));
    if (!conflict) message($('cross-repair-error'));
    feedback.textContent = dirty ? 'Änderungen vor der Prüfung speichern oder neu laden.' : '';
    updateStatus();
  });
  $('cross-repair-reload').addEventListener('click', () => refresh(true));
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (!dirty || conflict || saving) return;
    const schedules = draft();
    ++generation;
    loading = false;
    saving = true;
    updateStatus();
    try {
      accept(await api(path, 'PUT', { schedules }), true);
      feedback.textContent = 'Reparatureinstellungen gespeichert.';
    } catch (reason) {
      message($('cross-repair-error'), errorText(reason));
    } finally { saving = false; updateStatus(); }
  });

  function fileRow(file, label) {
    const row = el('li', 'repair-file'), paths = el('dl'), heading = el('div', 'repair-file-heading');
    const type = file.kind === 'subtitle' ? 'Untertitel' : 'NFO';
    const percent = Number.isFinite(file.progress)
      ? ' · ' + (Math.floor(file.progress * 10000) / 100).toLocaleString('de-DE') + ' %' : '';
    heading.append(el('strong', '', (file.title || file.name) + ' · ' + type + percent),
      el('span', file.active ? 'will-pause' : 'small muted', file.active ? 'Wird angehalten' : 'Bleibt gestoppt'));
    if (file.name) addDetail(paths, 'Torrent', file.name);
    addDetail(paths, 'Quelle · ' + label, file.source);
    addDetail(paths, 'Ziel · qBittorrent', file.target);
    row.append(heading, paths);
    return row;
  }
  function render() {
    if (!dialog.open) return;
    const { item, running, result, plan, error, changed, canApply } = crossRepairReview(opening ? null : data, target, shownId, expired);
    const label = item?.label || (target.startsWith('sonarr:') ? 'Sonarr' : 'Radarr');
    $('cross-direction').textContent = label + ' → qBittorrent';
    const types = [item?.nfo && 'NFOs', item?.subtitles && 'Untertitel'].filter(Boolean).join(' und ');
    message($('cross-scope'), item && types + ' · ab ' + item.min_progress.toLocaleString('de-DE') + ' %');
    const busy = opening || running || sending;
    const files = !busy && !changed ? plan?.files || [] : [];
    const warnings = busy || changed ? [] : result?.warnings || plan?.warnings || [];
    let status = '', hint = '';
    if (opening) status = 'Einstellungen werden geladen …';
    else if (busy) {
      const phase = sending || data.phase;
      status = phase === 'cross_repair_apply' ? 'Dateien werden verlinkt und Torrents neu geprüft …' : 'Cross-Seeds werden geprüft …';
      if (running && data.target_id !== target) status = 'Eine andere Instanz wird gerade geprüft.';
      else if (running && data.total > 0) status += ' · ' + data.current + ' / ' + data.total;
      hint = 'Du kannst dieses Fenster schließen. Der Vorgang läuft im Hintergrund weiter.';
    } else if (changed) status = 'Die Vorschau ist nicht mehr gültig. Bitte erneut prüfen.';
    else if (result) status = result.linked + (result.linked === 1 ? ' Datei' : ' Dateien') + ' verlinkt · ' +
      result.rechecked + (result.rechecked === 1 ? ' Torrent' : ' Torrents') + ' neu geprüft · ' +
      result.resumed + ' wieder gestartet · ' + result.skipped + ' übersprungen';
    else if (plan) {
      status = files.length ? files.length + (files.length === 1 ? ' Datei' : ' Dateien') + ' zum Verlinken' : 'Keine passenden fehlenden Dateien gefunden.';
      if (files.length && plan.expires_at) hint = expired(plan) ? 'Die Vorschau ist abgelaufen. Bitte erneut prüfen.' : 'Vorschau gültig bis ' + formatDate(plan.expires_at);
    }
    if (!busy) {
      if (hasUnsavedChanges()) hint = 'Bitte zuerst die Reparatureinstellungen unter „Automatik“ speichern oder neu laden.';
      else if (isBusy()) hint = 'Warte, bis der laufende Vorgang beendet ist.';
      else if (item?.repair_hint) hint = item.repair_hint;
      else if (!item?.available && !failure) hint = 'Verbindung und Pfade prüfen.';
    }
    message($('cross-status'), status);
    message($('cross-hint'), hint);
    message($('cross-error'), failure || (!busy && error));
    message($('cross-pause'), files.length && (plan.active
      ? 'SeedPatrol hält ' + plan.active + (plan.active === 1 ? ' aktiven Torrent' : ' aktive Torrents') + ' an. Nur zuvor aktive Torrents starten wieder, sobald qBittorrent 100 % bestätigt.'
      : 'Gestoppte Torrents bleiben nach der Prüfung gestoppt.'));
    const next = JSON.stringify([plan?.id, files.length, warnings]);
    if (next !== signature) {
      signature = next;
      const notes = $('cross-warnings');
      notes.hidden = !warnings.length;
      notes.open = warnings.length === 1;
      notes.querySelector('summary').textContent = warnings.length + (warnings.length === 1 ? ' Hinweis' : ' Hinweise');
      notes.querySelector('ul').replaceChildren(...warnings.map(text => el('li', '', text)));
      $('cross-files').hidden = !files.length;
      $('cross-files').replaceChildren(...files.map(file => fileRow(file, label)));
    }
    if (!busy && !changed && plan) shownId = plan.id;
    preview.disabled = !!busy || isBusy() || hasUnsavedChanges() || !item?.available;
    preview.textContent = plan || result || changed ? 'Erneut prüfen' : 'Jetzt prüfen';
    apply.hidden = !files.length;
    apply.disabled = preview.disabled || !!failure || !canApply;
  }
  async function request(confirm) {
    if (opening || sending || isBusy() || hasUnsavedChanges()) return;
    const review = crossRepairReview(data, target, shownId, expired);
    if (review.running || !review.item?.available || (confirm && (failure || !shownId || !review.canApply))) {
      render();
      return;
    }
    ++generation;
    loading = false;
    sending = confirm ? 'cross_repair_apply' : 'cross_repair_plan';
    const body = confirm ? { plan_id: shownId } : { id: target };
    failure = shownId = '';
    render();
    updateStatus();
    try {
      const response = await api(path + (confirm ? '/apply' : '/plan'), 'POST', body);
      state.scanGeneration++;
      accept(response);
    } catch (reason) {
      failure = errorText(reason);
    } finally {
      sending = '';
      render();
      updateStatus();
      refreshApp();
    }
  }
  function open(id, button, start) {
    target = id;
    trigger = button;
    opening = !start && !sending && !saving;
    failure = signature = shownId = '';
    dialog.showModal();
    dialog.scrollTop = 0;
    render();
    if (start) request(false);
    else refresh();
  }
  rows.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (button) open(button.closest('.cross-row').dataset.id, button, true);
  });
  $('cross-repair-open').addEventListener('click', event => {
    const library = currentLibrary();
    open(library + ':' + (state.data?.active_instances?.[library] || 'default'), event.currentTarget, false);
  });
  $('cross-close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => returnFocus(trigger));
  preview.addEventListener('click', () => request(false));
  apply.addEventListener('click', () => request(true));
  return { refresh, hasUnsavedChanges, updateStatus };
}

'use strict';

// Only opaque option IDs from the current preview can be submitted. The browser
// never constructs file paths or identifies a replacement by episode number.
function createReleaseView({
  $, el, api, errorText, state, formatBytes, formatDate, libraryName, returnFocus,
  render, refresh, isBusy, writeBlocked, expired
}) {
  const dialog = $('release-dialog'), body = $('release-body');
  const count = n => n.toLocaleString('de-DE') + (n === 1 ? ' Datei' : ' Dateien');
  const current = () => state.data?.release || {};
  let trigger, pending = false, error = '', planId, reviewing = false, signature = '';
  let rows = [], wasRunning = false, resultUntil = 0;

  function button(label, action) {
    const node = el('button', 'button secondary compact', label);
    node.type = 'button';
    node.addEventListener('click', action);
    return node;
  }

  function compare(library, before, after) {
    const table = el('table', 'release-compare');
    const heading = el('tr');
    for (const name of ['', libraryName(library), 'Torrent']) heading.append(el('th', '', name));
    const head = table.createTHead();
    head.append(heading);
    const fields = [['group', 'Gruppe'], ['quality', 'Qualität'], ['resolution', 'Auflösung'],
      ['video', 'Video'], ['audio', 'Audio'], ['size', 'Größe'], ['score', 'Custom Format Score']];
    const value = (file, field) => {
      const data = file?.[field];
      if (data == null || data === '') return '–';
      if (field === 'size') return formatBytes(data);
      return typeof data === 'number' ? data.toLocaleString('de-DE') : data;
    };
    const lines = table.createTBody();
    for (const [field, label] of fields) {
      const a = value(before, field), b = value(after, field);
      const row = el('tr'), name = el('th', '', label);
      name.scope = 'row';
      row.append(name, el('td', '', a), el('td', b !== '–' && a !== b ? 'release-diff' : '', b));
      lines.append(row);
    }
    return table;
  }

  function paths(fields) {
    const dl = el('dl', 'release-paths');
    for (const [label, path] of fields) {
      if (path) dl.append(el('dt', '', label), el('dd', '', path));
    }
    return dl;
  }

  function disclosure(label, ...nodes) {
    const details = el('details');
    details.append(el('summary', '', label), ...nodes);
    return details;
  }

  function shortFormat(file) {
    return [file.group, file.quality || file.resolution, file.score != null && 'Score ' + file.score]
      .filter(Boolean).join(' · ') || formatBytes(file.size);
  }

  function choice(row, library) {
    const card = el('section', 'release-row');
    const label = el('label'), check = el('input');
    check.type = 'checkbox';
    check.checked = row.selected;
    check.addEventListener('change', () => { row.selected = check.checked; controls(); });
    label.append(check, el('strong', '', row.title));
    card.append(label);
    const option = row.options[row.index], compact = rows.length > 3;
    const source = el('p', 'release-source', option.tracker + ' · ' + option.torrent);
    if (row.options.length > 1) {
      const select = el('select', 'release-source');
      select.setAttribute('aria-label', 'Torrent für ' + row.title);
      row.options.forEach((source, i) => select.add(new Option(source.tracker + ' · ' + source.torrent, String(i))));
      select.selectedIndex = row.index;
      select.addEventListener('change', () => {
        row.index = select.selectedIndex;
        // Changing the proposed source needs a fresh opt-in for this file.
        row.selected = false;
        const next = choice(row, library);
        next.querySelector('details').open = card.querySelector('details').open;
        card.replaceWith(next);
        next.querySelector('select').focus({ preventScroll: true });
        controls();
      });
      card.append(select);
    }
    const files = paths([[libraryName(library), row.current.path], ['Torrent', option.path]]);
    if (compact) {
      const details = disclosure(shortFormat(row.current) + ' → ' + shortFormat(option) + ' · ' + option.tracker);
      details.addEventListener('toggle', () => {
        if (details.open && details.childElementCount === 1) details.append(source, compare(library, row.current, option), files);
      });
      card.append(details);
    } else {
      if (row.options.length === 1) card.append(source);
      card.append(compare(library, row.current, option), disclosure('Dateipfade', files));
    }
    row.control = check;
    return card;
  }

  function preview(plan) {
    const skipped = plan.rows.filter(row => !row.options.length);
    const intro = el('div', 'release-toolbar');
    intro.append(el('strong', '', count(rows.length) + ' mit Alternativen'));
    const unique = rows.filter(row => row.options.length === 1);
    if (rows.length > 1) {
      if (unique.length) intro.append(button('Eindeutige auswählen (' + unique.length + ')', () => {
        for (const row of unique) row.control.checked = row.selected = true;
        controls();
      }));
      intro.append(button('Auswahl leeren', () => {
        for (const row of rows) row.control.checked = row.selected = false;
        controls();
      }));
    }
    body.append(intro);
    if (rows.length) {
      const source = state.data.config?.torrent_backend === 'qui' ? 'Qui' : 'qBittorrent';
      body.append(el('p', 'small muted', 'Die Alternativen stammen aus ' + source + ' und gehören zu deinen ausgewählten Trackern. Markiere nur die Dateien, die du ersetzen möchtest. Ein Strich steht für fehlende Angaben.'));
      if (plan.tag_notice) body.append(el('p', 'small muted', plan.tag_notice));
    }
    if (skipped.length) {
      const details = el('details', 'release-skipped');
      details.open = !rows.length;
      details.append(el('summary', '', count(skipped.length) + ' ohne passende Alternative'));
      for (const row of skipped) details.append(el('p', '', row.title + ' · ' + (row.reason || 'Keine passende Torrent-Datei gefunden.')));
      body.append(details);
    }
    for (const row of rows) body.append(choice(row, plan.library));
    if (plan.expires_at) body.append(el('p', 'small muted', 'Vorschau gültig bis ' + formatDate(plan.expires_at)));
  }

  function confirmation(plan) {
    const target = libraryName(plan.library);
    const scope = plan.library === 'sonarr' ? 'die betroffene Serie oder Staffel' : 'den betroffenen Film';
    body.append(
      el('p', '', target + ' ersetzt die markierten Dateien durch Hardlinks. Die Torrent-Quellen bleiben am bisherigen Ort. Der Checker scannt anschließend nur ' + scope + '.'),
      el('p', 'release-warning', 'Sobald der neue Hardlink und die Zuordnung bestätigt sind, löscht der Checker die Sicherung der alten Fassung samt gesicherten NFOs und Untertiteln. Bei unklaren Ergebnissen bleibt die jeweilige Sicherung erhalten.')
    );
    if (plan.tag_notice) body.append(el('p', 'small muted', plan.tag_notice));
    const selected = rows.filter(r => r.selected);
    for (const row of selected) {
      const option = row.options[row.index], card = el('section', 'release-row');
      const files = paths([['Bisher in ' + target, row.current.path], ['Neue Quelle', option.path]]);
      card.append(el('strong', '', row.title), el('p', 'release-source', option.tracker + ' · ' + option.torrent),
        selected.length > 3 ? disclosure('Dateipfade', files) : files);
      body.append(card);
    }
    const consent = el('label', 'release-consent'), check = el('input');
    check.type = 'checkbox';
    check.id = 'release-consent';
    check.addEventListener('change', controls);
    consent.append(check, el('strong', '', 'Ich bestätige den Austausch. Nach erfolgreicher Prüfung dürfen die Sicherungen gelöscht werden.'));
    body.append(consent);
  }

  function outcome(result) {
    const done = result.filter(row => row.status === 'completed').length;
    body.append(el('strong', '', done + ' von ' + count(result.length) + ' ersetzt'));
    for (const row of result) {
      const card = el('section', 'release-row');
      const completed = row.status === 'completed';
      const status = completed ? (row.backup ? 'Ersetzt · Sicherung prüfen' : 'Ersetzt')
        : row.status === 'uncertain' ? 'Prüfung erforderlich' : 'Fehlgeschlagen';
      card.append(el('strong', '', row.title), el('p', completed && !row.backup ? 'release-ok' : 'release-warning', status),
        el('p', '', row.message), paths([['Ziel', row.target], ['Sicherung', row.backup]]));
      body.append(card);
    }
    if (result.some(row => row.status === 'uncertain')) {
      body.append(el('p', 'release-warning', 'Kontrolliere die betroffenen Dateien und ihre Sicherungen vor einem erneuten Versuch.'));
    }
  }

  function controls() {
    const plan = current().plan;
    if (!plan || plan.plan_id !== planId) return;
    const n = rows.filter(row => row.selected).length;
    const reason = expired(plan) ? 'Die Vorschau ist abgelaufen. Bitte erneut vergleichen.' :
      !state.data.config?.repair_enabled ? 'Aktiviere für den Wechsel die Schreibfunktionen in Settings.' :
      writeBlocked() ? 'Schreibzugriff gesperrt. Bitte offene Sicherungen prüfen.' :
      isBusy() ? 'Ein anderer Vorgang läuft.' : '';
    $('release-hint').hidden = !reason;
    $('release-hint').textContent = reason;
    $('release-count').textContent = count(n) + ' ausgewählt';
    $('release-back').hidden = $('release-apply').hidden = !reviewing;
    $('release-next').hidden = reviewing;
    $('release-next').disabled = !!reason || !n;
    $('release-apply').textContent = count(n) + ' jetzt ersetzen';
    $('release-apply').disabled = !!reason || !n || !reviewing || !$('release-consent')?.checked;
  }

  function update() {
    const job = current(), scan = state.data?.scan || {};
    const running = !!job.running || pending;
    const plan = !running && !error && job.plan;
    if (wasRunning && !running && !plan && !dialog.open) resultUntil = Date.now() + 30000;
    wasRunning = running;
    const onPage = state.page === (job.library === 'sonarr' ? 'sonarr' : 'movies');
    $('release-summary').hidden = dialog.open || !onPage || !(running || (plan && !expired(plan)) || Date.now() < resultUntil);
    $('release-summary-text').textContent = [job.title, running ? 'Vorgang läuft' : plan ? 'Vorschau bereit' : 'Vorgang beendet'].filter(Boolean).join(' · ');
    if (!dialog.open) return;
    const status = $('release-status');
    $('release-title').textContent = plan?.title || job.title || libraryName(job.library);
    $('release-error').hidden = !(error || job.error);
    $('release-error').textContent = error || job.error || '';
    $('release-progress').hidden = !running;
    status.hidden = !running;
    if (running) {
      const progress = $('release-progress');
      if (scan.total > 0) { progress.max = scan.total; progress.value = scan.current || 0; }
      else progress.removeAttribute('value');
      status.textContent = [job.action === 'apply' ? 'Wechsel läuft' : 'Releases werden verglichen',
        scan.total > 0 && (scan.current || 0) + ' / ' + scan.total, scan.detail].filter(Boolean).join(' · ');
    }
    if (plan?.plan_id !== planId) {
      planId = plan?.plan_id;
      reviewing = false;
      rows = plan ? plan.rows.filter(row => row.options.length).map(row => ({ ...row, index: 0, selected: false })) : [];
    }
    $('release-footer').hidden = !plan || !rows.length;
    $('release-heading').textContent = libraryName(job.library) + ' · ' + (reviewing ? 'Wechsel bestätigen' : 'Release ersetzen');
    // Keep active controls, disclosure state and scroll position across polls.
    const next = JSON.stringify([job.revision, planId, reviewing, running, job.error]);
    if (signature !== next) {
      signature = next;
      body.replaceChildren();
      if (running) body.append(el('p', 'small muted', 'Du kannst dieses Fenster schließen. Der Vorgang läuft im Hintergrund weiter.'));
      else if (plan) reviewing ? confirmation(plan) : preview(plan);
      else if (job.results?.length) {
        if (job.tag_result) body.append(el('p', '', job.tag_result));
        outcome(job.results);
      }
      else if (!error && !job.error) body.append(el('p', '', 'Keine Vorschau verfügbar. Bitte den Vergleich erneut starten.'));
      dialog.scrollTop = 0;
    }
    controls();
  }

  async function submit(action, payload, title, library) {
    if (pending || isBusy()) return;
    pending = true;
    state.pending = true;
    state.scanGeneration++;
    error = '';
    resultUntil = 0;
    state.data.release = { running: true, action, title, library };
    render();
    try {
      await state.preferenceQueue;
      await api('/api/releases/' + action, 'POST', payload);
      state.scanGeneration++;
      const kind = 'release_' + action;
      state.data.scan = { running: true, library, kind, phase: kind, cancellable: action === 'preview' };
      state.data.release = { running: true, action, title, library };
      await refresh();
    } catch (e) {
      error = errorText(e);
      state.data.release = { error, action, title, library };
    } finally {
      pending = false;
      state.pending = false;
      render();
    }
  }

  function open(library, item, source) {
    if (isBusy() || pending) return;
    trigger = source;
    dialog.showModal();
    const scope = item.series_scope ? { series_scope: item.series_scope } : { movie_id: item.id };
    submit('preview', { library, ...scope }, item.title, library);
  }
  $('release-review').addEventListener('click', () => {
    trigger = $('release-review');
    dialog.showModal();
    update();
  });
  $('release-close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    reviewing = false;
    resultUntil = 0;
    error = '';
    update();
    returnFocus(trigger);
  });
  $('release-next').addEventListener('click', () => {
    controls();
    if (!planId || $('release-next').disabled || current().plan?.plan_id !== planId) return;
    reviewing = true;
    update();
    $('release-back').focus({ preventScroll: true });
  });
  $('release-back').addEventListener('click', () => {
    reviewing = false;
    update();
    $('release-next').focus({ preventScroll: true });
  });
  $('release-apply').addEventListener('click', () => {
    controls();
    const plan = current().plan;
    if (!plan || plan.plan_id !== planId || $('release-apply').disabled) return;
    const choices = rows.filter(row => row.selected).map(row => row.options[row.index].id);
    submit('apply', { plan_id: planId, choices, confirmed: true, delete_backup: true }, plan.title, plan.library);
  });
  return { open, render: update };
}

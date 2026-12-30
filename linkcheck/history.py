"""Small, allowlisted history records; never persist plans or unredacted credentials."""

import json
import logging
import math
import re

from .clients import ClientError
from .srrdb import release_title
from .torrent_meta import MAX_FILES


logger = logging.getLogger(__name__)
_KINDS = {'scan': 'Bibliotheksscan', 'sha': 'SHA-Prüfung', 'repair': 'Hardlink-Reparatur',
          'import': 'Torrent-Import', 'qui': 'Qui Cross-Seed', 'seedvault': 'SeedVault', 'release': 'Release ersetzen',
          'tags': 'Tags abgleichen'}
_STATUSES = {'success', 'error', 'cancelled'}
_COUNTS = {'movie_count', 'library_count', 'series_count', 'episode_count', 'excluded_no_file', 'warning_count', 'file_count', 'tracker_count',
           'linked_count', 'already_linked_count', 'removed_count', 'missing_nfo_count', 'missing_subtitle_count', 'bytes_done', 'bytes_total',
           'run_id', 'directory_id', 'instance_id', 'matches_found', 'torrents_added', 'files_found', 'files_skipped'}
_FLAGS = {'deep', 'complete', 'verified', 'stopped', 'started', 'blocked', 'movie_blocked', 'recovered', 'already_started'}
_SECRETS = ('radarr_api_key', 'sonarr_api_key', 'qui_api_key', 'qbit_password', 'qbit_username', 'app_password')


def _text(value, maximum, secrets=()):
    if not isinstance(value, str):
        return ''
    for secret in secrets:
        if isinstance(secret, str) and secret:
            value = value.replace(secret, '[verborgen]')
    value = re.sub(r'(?i)\b(?:(?:https?|udp)://|magnet:)\S+', '[URL verborgen]', value)
    value = re.sub(r'(?i)\b(?:api[_-]?key|password|passwort|passkey|token|authorization)\s*[:=]\s*[^\s,;]+',
                   '[Zugangsdaten verborgen]', value)
    return ' '.join(value.split())[:maximum]


def sanitize_qui_result(value, secrets=()):
    """Keep a bounded report of attempts, never upstream credentials or paths."""
    if not isinstance(value, dict):
        return None
    result = dict(status=value.get('status') if value.get('status') in
                  ('completed', 'failed', 'canceled', 'skipped', 'detached') else 'unknown',
                  injections=[], details_available=value.get('details_available') is True,
                  details_truncated=value.get('details_truncated') is True)
    rows = value.get('injections')
    if not isinstance(rows, list):
        result['details_available'] = False
        return result
    if len(rows) > 100:
        result['details_truncated'] = True
    for row in rows[:100]:
        if not isinstance(row, dict) or row.get('status') not in ('added', 'failed'):
            result.update(details_available=False, details_truncated=True)
            continue
        item = dict(status=row['status'])
        for key, maximum in (('torrent_name', 240), ('indexer_name', 240), ('tracker_display_name', 240),
                             ('category', 200), ('message', 600)):
            item[key] = _text(row.get(key), maximum, secrets)
        domain = row.get('tracker_domain')
        item['tracker_domain'] = (_text(domain.lower(), 253, secrets) if isinstance(domain, str)
                                  and re.fullmatch(r'[A-Za-z0-9.-]{1,253}', domain) else '')
        mode = row.get('link_mode')
        item['link_mode'] = mode if mode in ('hardlink', 'reflink', 'regular') else 'unknown'
        tags = row.get('tags')
        item['tags'] = [_text(tag, 128, secrets) for tag in tags[:100] if isinstance(tag, str)] if isinstance(tags, list) else []
        if isinstance(tags, list) and len(tags) > 100:
            result['details_truncated'] = True
        result['injections'].append(item)
        if len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode('utf-8')) > 48 * 1024:
            result['injections'].pop()
            result['details_truncated'] = True
            break
    return result


def sanitize_candidate_diagnostics(value):
    """Keep only display data. Never retain names, paths, hashes or import references."""
    if not isinstance(value, dict):
        return None
    total, checked, rows = value.get('total_bytes'), value.get('checked_bytes'), value.get('files')
    if (type(total) is not int or not 0 < total < 1 << 53
            or type(checked) is not int or not 0 <= checked <= total
            or not isinstance(rows, list) or not 1 <= len(rows) <= MAX_FILES):
        return None
    truncated = value.get('truncated') is True
    files, ordinals = [], {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        kind, status, source = row.get('kind'), row.get('status'), row.get('source')
        length, verified, candidates = row.get('length'), row.get('verified_bytes'), row.get('candidates')
        if (kind not in ('video', 'nfo', 'subtitle', 'sample', 'other')
                or status not in ('verified', 'partial', 'missing', 'ambiguous', 'size_mismatch', 'mismatch', 'unchecked')
                or source not in ('library', 'renamed', 'torrent', 'none')
                or type(length) is not int or not 0 <= length <= total
                or type(verified) is not int or not 0 <= verified <= length
                or status == 'verified' and verified != length
                or type(candidates) is not int or not 0 <= candidates < 1 << 53):
            return None
        previous = ordinals.get(kind, 0)
        ordinal = row.get('ordinal', previous + 1) if truncated else previous + 1
        if type(ordinal) is not int or not previous < ordinal <= MAX_FILES:
            return None
        ordinals[kind] = ordinal
        item = dict(kind=kind, ordinal=ordinal, length=length, verified_bytes=verified,
                    status=status, candidates=candidates, source=source)
        season, numbers = row.get('season'), row.get('episode_numbers')
        if (kind == 'video' and type(season) is int and 0 <= season <= 9999
                and isinstance(numbers, list) and 1 <= len(numbers) <= MAX_FILES
                and all(type(n) is int and 0 <= n <= 999999 for n in numbers)
                and len(set(numbers)) == len(numbers)):
            item.update(season=season, episode_numbers=sorted(numbers))
        files.append(item)
    omitted = total - sum(row['length'] for row in files)
    remaining = checked - sum(row['verified_bytes'] for row in files)
    if not 0 <= remaining <= omitted or (omitted and not truncated):
        return None
    if len(files) > 32:
        # Preserve a video and problem rows even when extras follow a large season pack.
        video = next((row for row in files if row['kind'] == 'video'), None)
        selected = sorted(files, key=lambda row: (row is not video, row['status'] == 'verified'))[:32]
        files = [row for row in files if row in selected]
        truncated = True
    return dict(total_bytes=total, checked_bytes=checked, files=files, truncated=truncated)


def sanitize_candidate_verification(value, secrets=()):
    """Keep a bounded source-only verdict, never metainfo or filesystem paths."""
    if not isinstance(value, dict):
        return None
    status = value.get('status')
    if not isinstance(status, str) or status not in {
            'pending', 'checking', 'matched', 'mismatch', 'unverifiable', 'cancelled'}:
        status = 'unverifiable'
    result = dict(status=status, reason=_text(value.get('reason'), 600, secrets),
                  checked_at=None, film_complete=value.get('film_complete') is True,
                  complete=value.get('complete') is True)
    stamp = value.get('checked_at')
    if (isinstance(stamp, str) and len(stamp) <= 40
            and re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})', stamp)):
        result['checked_at'] = stamp
    for key in ('verified_bytes', 'missing_nfo_count', 'missing_subtitle_count'):
        count = value.get(key)
        result[key] = count if type(count) is int and 0 <= count <= (1 << 63) - 1 else 0
    if status == 'matched' and (not result['film_complete'] or result['verified_bytes'] <= 0
            or result['complete'] and (result['missing_nfo_count'] or result['missing_subtitle_count'])):
        status = result['status'] = 'unverifiable'
    if status != 'matched':
        result.update(film_complete=False, complete=False)
    else:
        videos = value.get('video_count')
        if type(videos) is int and 1 <= videos <= result['verified_bytes']:
            result['video_count'] = videos
            seasons = value.get('season_count')
            if type(seasons) is int and 1 <= seasons <= videos:
                result['season_count'] = seasons
    if status in ('matched', 'mismatch', 'unverifiable'):
        diagnostics = sanitize_candidate_diagnostics(value.get('diagnostics'))
        if diagnostics:
            result['diagnostics'] = diagnostics
        # Keep the verifier's verdict even when the archive omits bulky file
        # details. Never infer a conflict from a missing file or a message.
        conflict = value.get('nfo_conflict')
        if (value.get('status') in ('mismatch', 'unverifiable') and conflict in ('confirmed', 'probable')
                and not result['missing_nfo_count'] and not result['missing_subtitle_count']
                and (value.get('diagnostics') is None or _has_nfo_conflict(diagnostics))):
            result['nfo_conflict'] = conflict
            # Keep only an intact, safe scene name. Never turn a redacted or
            # truncated torrent name into a different external search query.
            raw = value.get('srrdb_release')
            if raw:
                try:
                    release = release_title(raw)
                except ClientError:
                    pass
                else:
                    if _text(raw, 255, secrets) == raw and _text(release, 255, secrets) == release:
                        result['srrdb_release'] = release
    return result


def _has_nfo_conflict(diagnostics):
    if not diagnostics:
        return False
    files = diagnostics['files']
    if any(row['status'] in ('missing', 'ambiguous') for row in files):
        return False
    return diagnostics['truncated'] or any(row['kind'] == 'nfo' and row['status'] in ('mismatch', 'size_mismatch')
                                           for row in files)


def sanitize_qui_search_result(value, secrets=()):
    """Search candidates are not verified matches or successful injections."""
    if not isinstance(value, dict):
        return None
    result = dict(status=value.get('status') if value.get('status') in
                  ('completed', 'partial', 'failed', 'cancelled') else 'unknown',
                  complete=value.get('complete') is True, candidates=[], details_truncated=False)
    count = value.get('candidate_count')
    if value.get('pack_title'):
        result['pack_title'] = _text(value['pack_title'], 240, secrets)
    result['candidate_count'] = count if type(count) is int and 0 <= count <= (1 << 63) - 1 else None
    rows = value.get('candidates')
    if not isinstance(rows, list):
        result['complete'] = False
        return result
    if len(rows) > 100 or value.get('details_truncated') is True:
        result['details_truncated'] = True
    reports = []
    for row in rows[:100]:
        if not isinstance(row, dict):
            result.update(complete=False, details_truncated=True)
            continue
        item = {key: _text(row.get(key), 240, secrets) for key in ('title', 'indexer_name')}
        for key in ('size', 'seeders'):
            number = row.get(key)
            item[key] = number if type(number) is int and 0 <= number <= (1 << 63) - 1 else None
        verification = sanitize_candidate_verification(row.get('verification'), secrets)
        diagnostics = None
        if verification is not None:
            item['verification'] = verification
            diagnostics = verification.pop('diagnostics', None)
        automatic = row.get('auto_import')
        if isinstance(automatic, dict) and isinstance(automatic.get('status'), str) and automatic['status'] in {
                'pending', 'running', 'added', 'already_exists', 'skipped', 'failed', 'cancelled', 'needs_review'}:
            item['auto_import'] = dict(status=automatic['status'], reason=_text(automatic.get('reason'), 600, secrets),
                                      checked_at=_text(automatic.get('checked_at'), 40, secrets))
        result['candidates'].append(item)
        if len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode('utf-8')) > 48 * 1024:
            result['candidates'].pop()
            result['details_truncated'] = True
            break
        if diagnostics:
            reports.append((verification, diagnostics))
    # Keep candidate verdicts first, then use the remaining history budget for file details.
    budget = 48 * 1024 - len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode('utf-8'))
    for verification, diagnostics in sorted(reports, key=lambda pair: pair[0]['status'] == 'matched'):
        size = len(b', "diagnostics": ') + len(json.dumps(diagnostics).encode('utf-8'))
        if size <= budget:
            verification['diagnostics'] = diagnostics
            budget -= size
        else:
            result['details_truncated'] = True
    return result


def update_search_history(store, movie, config):
    """Amend only the original movie's search report; never recreate deleted history."""
    identity = movie.get('history_id')
    if type(identity) is not int or identity <= 0:
        raise ValueError('Missing original search history')
    with store.lock, store.db:
        event = store.get_history(identity)
        if event is None:
            return False
        if (event.get('kind') != 'qui' or event.get('movie_id') != movie['movie_id']
                or not isinstance(event.get('details', {}).get('qui_search_result'), dict)):
            raise ValueError('Search history binding changed')
        report = event['details']['qui_search_result']
        report['candidates'] = movie['candidates']
        if movie.get('message'):
            event['summary'] = movie['message']
        secrets = [getattr(config, key, '') for key in _SECRETS]
        secrets.extend(store.instance_secrets())
        clean = sanitize_event(event, secrets)
        store.db.execute('UPDATE history SET event=? WHERE id=?',
                         (json.dumps(clean, ensure_ascii=False, allow_nan=False), identity))
        return True


def sanitize_event(event, secrets=()):
    if (not isinstance(event, dict) or not isinstance(event.get('kind'), str) or event['kind'] not in _KINDS
            or not isinstance(event.get('status'), str) or event['status'] not in _STATUSES):
        raise ValueError('History requires a supported kind and terminal status')
    movie_id = event.get('movie_id')
    if movie_id is not None and (type(movie_id) is not int or movie_id <= 0):
        raise ValueError('History movie_id must be a positive integer or null')
    details = {}
    supplied = event.get('details')
    if isinstance(supplied, dict):
        if event['kind'] == 'seedvault' and re.fullmatch('[a-f0-9]{32}', str(supplied.get('retry_id'))):
            details['retry_id'] = supplied['retry_id']
        if event['kind'] == 'release' and re.fullmatch(r'\.linkcheck-backups/[a-f0-9]{32}/[1-9][0-9]{0,9}',
                                                      str(supplied.get('backup_id'))):
            details['backup_id'] = supplied['backup_id']
        if event['status'] == 'error' and event['kind'] in {'scan', 'sha', 'import', 'repair', 'seedvault', 'release'}:
            message = _text(supplied.get('error'), 600, secrets)
            if message:
                details['error'] = message
        if event['kind'] == 'qui':
            result = sanitize_qui_result(supplied.get('qui_result'), secrets)
            if result is not None:
                details['qui_result'] = result
            search_result = sanitize_qui_search_result(supplied.get('qui_search_result'), secrets)
            if search_result is not None:
                details['qui_search_result'] = search_result
        for key in _COUNTS:
            value = supplied.get(key)
            if type(value) is int and 0 <= value <= (1 << 63) - 1:
                details[key] = value
        for key in _FLAGS:
            if type(supplied.get(key)) is bool:
                details[key] = supplied[key]
        for key, allowed in (('stage', {'preview', 'apply', 'scan', 'recovery'}), ('scope', {'library', 'movie', 'series'})):
            if isinstance(supplied.get(key), str) and supplied[key] in allowed:
                details[key] = supplied[key]
        duration = supplied.get('duration_seconds')
        if type(duration) in (float, int) and math.isfinite(duration) and duration >= 0:
            details['duration_seconds'] = round(min(duration, 365 * 86400), 3)
    return dict(kind=event['kind'], status=event['status'],
                library='sonarr' if event.get('library') == 'sonarr' else 'radarr',
                title=_text(event.get('title'), 160, secrets) or _KINDS[event['kind']],
                movie_id=movie_id, movie_title=_text(event.get('movie_title'), 240, secrets),
                summary=_text(event.get('summary'), 600, secrets), details=details)


def record_history(store, event, config=None):
    """A history-storage failure must not undo or misreport a completed action."""
    try:
        secrets = [getattr(config, key, '') for key in _SECRETS] if config is not None else ()
        clean = sanitize_event(event, secrets)
        if clean['kind'] in ('seedvault', 'scan', 'sha') and event.get('instance_id'):
            # SeedVault and scheduled scans can target a different instance than the sidebar.
            return store.append_history(clean, instance_id=event['instance_id'])
        return store.append_history(clean)
    except Exception as error:
        logger.warning('History entry could not be saved (%s)', type(error).__name__)
        return None


def worker_event(kind, state, status, duration, plan=None, result=None, error=None):
    """Build context for repair/import workers without copying their private data."""
    stage = ('recovery' if state.get('kind') == 'import_recover' else
             'preview' if state.get('kind', '').endswith('_plan') else 'apply')
    noun = _KINDS[kind]
    title = noun + (' · Vorschau' if stage == 'preview' else ' · Wiederaufnahme' if stage == 'recovery' else '')
    if status == 'success':
        summary = ('Vorschau geprüft. Es wurden noch keine Mediendateien geändert.' if stage == 'preview' else
                   'Hardlinks hergestellt und geprüft.' if kind == 'repair' else
                   ('Videodateien vollständig geprüft. Torrent ab 99 % automatisch gestartet. Fehlende NFOs oder Untertitel werden nachgeladen.'
                    if result.get('complete') is False else 'Torrent vollständig geprüft und automatisch gestartet.') if isinstance(result, dict)
                   and result.get('verified') is True and result.get('started') is True
                   and result.get('stopped') is False else
                   'Torrent vollständig geprüft und gestoppt übernommen.')
    elif status == 'cancelled':
        summary = 'Vorgang abgebrochen.'
    else:
        summary = 'Vorgang fehlgeschlagen. Aktuellen Status und gegebenenfalls das Wiederherstellungsjournal prüfen.'
    if (stage == 'recovery' and status == 'success' and isinstance(result, dict)
            and result.get('recovered') is True):
        summary = ('Vorhandener Torrent erneut vollständig geprüft; er war bereits gestartet. Importsperre aufgehoben.'
                   if result.get('already_started') is True else
                   'Vorhandener Torrent erneut vollständig geprüft und gestartet. Importsperre aufgehoben.')
    details = dict(stage=stage, scope='movie', duration_seconds=duration)
    if kind == 'repair' and state.get('series_scope'):
        details['scope'] = 'series'
        if isinstance(result, dict):
            details['linked_count'] = result['linked_count']
            summary = ('' if status == 'success' else summary + ' ') + result['message']
    if status == 'error' and isinstance(error, str):
        details['error'] = error
    if isinstance(plan, dict) and isinstance(plan.get('files'), list):
        details['file_count'] = len(plan['files'])
    if isinstance(result, dict) and status == 'success':
        for key in ('linked_count', 'already_linked_count', 'removed_count', 'missing_nfo_count', 'missing_subtitle_count', 'verified', 'stopped', 'started', 'complete', 'recovered', 'already_started'):
            if key in result:
                details[key] = result[key]
    return dict(kind=kind, status=status, title=title, movie_id=state.get('movie_id'), library=state.get('library'),
                movie_title=state.get('movie_title'), summary=summary, details=details)

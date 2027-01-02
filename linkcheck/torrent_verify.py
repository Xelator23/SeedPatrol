"""Source-only candidate evidence, sharing the import's mapping and piece reader."""

from pathlib import Path
import re

from .candidate_files import Evidence
from .clients import ClientError
from .history import _text
from .scanner import _Cancelled, _check_cancel, _inspect, _path_key, _radarr_file
from .torrent_import_plan import _ContentMismatch, _MissingProof, _Sources, _match_sources, _verify
from .torrent_meta import parse_torrent


def _unverifiable_reason(error, config, fallback):
    message = str(error)
    # These messages append an untrusted release filename; the diagnosis does
    # not need that name, even when it happens to contain credentials or a URL.
    for prefix in ('Torrent-Datei fehlt im Filmordner oder ist nicht eindeutig:',
                   'Begleitdatei nicht eindeutig einem Film zuzuordnen:',
                   'NFO-Zuordnung bei mehreren Filmdateien unklar:',
                   'Untertitel-Zuordnung bei mehreren Filmdateien unklar:'):
        if message.startswith(prefix):
            message = prefix.rstrip(':') + '.'
            break
    # Known validation messages contain no absolute filesystem paths. Avoid
    # reflecting one if an unexpected ClientError reaches the shared reader.
    if re.search(r'''(?:^|[\s(\["'])(?:[A-Za-z]:[\\/]|/[A-Za-z0-9._-])''', message):
        return fallback
    secrets = [getattr(config, key, '') for key in
               ('radarr_api_key', 'sonarr_api_key', 'qui_api_key', 'qbit_username', 'qbit_password', 'app_password')]
    return _text(message, 600, secrets) or fallback


def verify_candidate(config, torrent_bytes, raw_movie, library, expected_path, progress, cancel, *,
                     series=False, series_scope=None, selected_ids=None, scanned_series=None):
    """Never inspect destinations or require write access; cancellation propagates."""
    result = dict(status='unverifiable', reason='Die Torrentdaten oder lokalen Quellen sind nicht vollständig und sicher prüfbar.',
                  verified_bytes=0, missing_nfo_count=0, missing_subtitle_count=0,
                  film_complete=False, complete=False)
    evidence = None

    def remember_nfo():
        # Only the private download reference retains this stamp. Never expose
        # local paths or file identities in the public verdict or history.
        if not series:
            old = evidence.single_nfo()
            if old is not None and old.path.parent == Path(expected_path).parent:
                result['_nfo_signature'] = old.signature

    def diagnose_nfo(diagnostics):
        if conflict := evidence.nfo_conflict(diagnostics):
            result['nfo_conflict'] = conflict
            remember_nfo()

    try:
        _check_cancel(cancel)
        if (not isinstance(raw_movie, dict) or type(raw_movie.get('id')) is not int or raw_movie['id'] <= 0
                or not isinstance(library, list) or not isinstance(expected_path, str) or not expected_path):
            return result
        matches = [row for row in library if isinstance(row, dict) and row.get('id') == raw_movie['id']]
        if len(matches) != 1 or _path_key(_radarr_file(matches[0])[1]) != _path_key(expected_path):
            return result
        metadata = parse_torrent(torrent_bytes)
        scope = 'sonarr' if series else 'radarr'
        evidence = Evidence(metadata)
        paths = _Sources(config, scope, evidence=evidence)
        if series_scope is not None:
            from .series_match import match_scoped_sources
            from .torrent_import_plan import _matched_episodes
            if not series or not selected_ids or not scanned_series:
                return result
            files, missing = match_scoped_sources(paths, metadata, library, series_scope, cancel)
            matched = _matched_episodes(library, scanned_series, files, series_scope)
            matched_ids = {row['id'] for row in matched}
            if not matched_ids.intersection(selected_ids):
                raise ClientError('Dieses Paket enthält keine der ausgewählten Folgen.')
        else:
            from .series_match import match_series_sources
            match_sources = match_series_sources if series else _match_sources
            files, missing = match_sources(paths, metadata, raw_movie, library, expected_path, cancel)
        if series:
            # Use only the paired Sonarr sources, never torrent numbering or
            # the file that triggered a pack search. Paths stay private.
            episodes = matched if series_scope is not None else (
                row for row in library if row['season'] == raw_movie['season'])
            by_source = {_radarr_file(row)[1]: row for row in episodes}
            for row, source in zip(evidence.rows, evidence.sources):
                if row['kind'] == 'video' and source is not None:
                    episode = by_source.get(str(source.path))
                    if episode is not None:
                        row.update(season=episode['season'],
                                   episode_numbers=sorted(ep['number'] for ep in episode['episodes']))
        result.update(missing_nfo_count=sum(item['kind'] == 'nfo' for item in missing),
                      missing_subtitle_count=sum(item['kind'] == 'subtitle' for item in missing))
        proof = dict(torrent_bytes=torrent_bytes, infohash=metadata['infohash'], torrent_name=metadata['name'],
                     tracker_domains=metadata['tracker_domains'], files=files, missing_files=missing, library=scope)
        if series_scope is not None:
            proof.update(series_scope=series_scope, series_folder=raw_movie['path'])

        def report(update):
            if progress:
                public = {key: value for key, value in update.items() if key != 'detail'}
                progress(dict(public, phase='candidate_verify', detail='Vorhandene Dateien gegen Torrent-Pieces prüfen.'))

        if evidence.problem:
            raise _MissingProof(evidence.problem)
        _verify(config, proof, report, cancel, preparing=True, source_only=True)
        _check_cancel(cancel)
        subject = 'Alle vorhandenen Dateien'
        if series:
            videos = sum(item['kind'] == 'video' for item in files)
            result['video_count'] = videos
            if series_scope is not None:
                regular = {row['season'] for row in matched} - {0}
                result.update(episode_files=sorted(matched_ids), season_count=max(1, len(regular)))
            if videos > 1:
                subject = f'Alle {videos} Videodateien'
                if len(files) > videos:
                    subject += ' und die vorhandenen Begleitdateien'
        reason = f'{subject} stimmen mit den Torrent-Prüfsummen überein.'
        if missing:
            reason += ' Fehlende NFOs oder Untertitel bleiben ungeprüft.'
        remember_nfo()
        return dict(result, status='matched', film_complete=True, complete=not missing,
                    diagnostics=evidence.report(),
                    verified_bytes=sum(item['length'] for item in files), reason=reason)
    except _Cancelled:
        raise
    except _MissingProof as error:
        # This fallback can explain a blocked import but cannot approve one.
        try:
            diagnostics = evidence.partial(report, cancel)
            reason = _unverifiable_reason(error, config, result['reason'])
            diagnose_nfo(diagnostics)
            if any(row['status'] == 'mismatch' for row in diagnostics['files']):
                return dict(result, status='mismatch', diagnostics=diagnostics,
                            reason='Mindestens ein vollständiger Prüfblock weicht ab. ' + reason)
            videos = [row for row in diagnostics['files'] if row['kind'] == 'video']
            if videos and all(row['status'] == 'verified' for row in videos):
                reason = ('Alle Folgen vollständig geprüft. ' if series else 'Hauptfilm vollständig geprüft. ') + reason
            return dict(result, reason=reason, diagnostics=diagnostics)
        except _Cancelled:
            raise
        except Exception:
            _check_cancel(cancel)
            return result
    except _ContentMismatch as error:
        # A concurrent modification must not turn a transient read into a
        # confident mismatch. Only completed pieces count toward diagnostics.
        try:
            _check_cancel(cancel)
            if error.piece_index is not None:
                diagnostics = evidence.failed_piece(error.piece_index, report, cancel)
            elif error.video is not None:
                for item, row in zip(metadata['files'], evidence.rows):
                    if item['relative_path'] == error.video:
                        row.update(status='size_mismatch', candidates=len(error.sources), source='library')
                diagnostics = evidence.report()
            else:
                diagnostics = None
            if any(_inspect(source.path, source.data_root, source.allowed_roots).signature != source.signature
                   for source in error.sources):
                return dict(result, reason='Lokale Quelldateien haben sich während der Prüfung verändert. Erneut prüfen.')
        except _Cancelled:
            raise
        except Exception:
            return result
        if diagnostics:
            result['diagnostics'] = diagnostics
            diagnose_nfo(diagnostics)
        return dict(result, status='mismatch', reason=str(error))
    except ClientError as error:
        _check_cancel(cancel)
        return dict(result, reason=_unverifiable_reason(error, config, result['reason']))
    except Exception:
        _check_cancel(cancel)
        return result

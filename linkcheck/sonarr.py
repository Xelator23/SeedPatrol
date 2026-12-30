"""Read-only Sonarr v3 adapter. One scan record represents one episode file."""

from pathlib import Path
import re
from urllib.parse import quote

from .clients import ClientError, _Client


def _integer(value, minimum=1):
    if type(value) is not int or not minimum <= value <= 2147483647:
        raise ClientError('Sonarr: ungültige Serien-, Episoden- oder Dateikennung.')
    return value


def _text(value, default=''):
    return ' '.join(value.split())[:500] if isinstance(value, str) and value.strip() else default


def _german_title(series):
    translations = series.get('translations')
    if not isinstance(translations, list):
        return ''
    for translation in translations:
        if not isinstance(translation, dict):
            continue
        language = translation.get('language')
        name = language.get('name') if isinstance(language, dict) else language
        if _text(name).casefold() not in ('german', 'deutsch', 'de', 'de-de'):
            continue
        title = _text(translation.get('title'))
        if title and not re.search(r'[/\\\x00-\x1f\x7f]', title):
            return title
    return ''


def _series_url(base, series):
    slug = _text(series.get('titleSlug'))
    if not slug or slug in ('.', '..') or '/' in slug or '\\' in slug:
        return base + '/'
    return base + '/series/' + quote(slug, safe='')


def _path(value):
    if isinstance(value, str) and value.strip() and not any(ord(c) < 32 for c in value):
        path = Path(value)
        if '..' not in path.parts:
            return path
    return None


def _file_path(folder, file):
    # Lexical only: a single-file SHA request must not touch unrelated files.
    # The scanner checks each component and the resolved path before opening it.
    if not folder:
        return ''
    path, relative = _path(file.get('path')), _path(file.get('relativePath'))
    if file.get('relativePath'):
        if not relative or relative.anchor:
            return ''
        if file.get('path') and path != folder / relative:
            return ''
        path = folder / relative
    if not path or path == folder or not path.is_relative_to(folder):
        return ''
    return str(path)


def _file_data(file, file_id, folder):
    """Retain only fields consumed by the scanner and import plan."""
    info = file.get('mediaInfo')
    info = info if isinstance(info, dict) else {}
    media = {k: info[k] for k in ('resolution', 'scanType', 'audioCodec', 'audioChannels',
                                   'videoCodec', 'videoDynamicRange', 'videoDynamicRangeType')
             if type(info.get(k)) in (str, float, int)}
    quality = file.get('quality')
    quality = quality.get('quality') if isinstance(quality, dict) else None
    name = _text(quality.get('name')) if isinstance(quality, dict) else ''
    size = file.get('size')
    return dict(id=file_id, path=_file_path(folder, file), mediaInfo=media, releaseGroup=_text(file.get('releaseGroup')),
                size=size if type(size) is int and size >= 0 else 0,
                quality={'quality': {'name': name}} if name else {})


class SonarrClient(_Client):
    service = 'Sonarr'

    def __init__(self, config, session=None):
        if not config.sonarr_api_key:
            raise ClientError('Sonarr: API-Key fehlt.')
        super().__init__(config.sonarr_url, config.request_timeout, session)
        self.session.headers.update({'X-Api-Key': config.sonarr_api_key})
        self.public_url = (config.sonarr_public_url or self.base_url).rstrip('/')
        self.root = Path(config.series_root)

    def _object(self, route):
        try:
            row = self._request('GET', route).json()
        except ValueError:
            raise ClientError('Sonarr: ungültige API-Antwort.') from None
        if not isinstance(row, dict):
            raise ClientError('Sonarr: unerwartete API-Antwort.')
        return row

    def test(self):
        status = self._object('api/v3/system/status')
        version = status.get('version')
        if (status.get('appName') != 'Sonarr' or not isinstance(version, str)
                or not re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,8}){1,3}', version)):
            raise ClientError('Sonarr: Server und Version konnten nicht bestätigt werden.')
        return version

    def poster(self, series_id):
        response = self._request('GET', f'api/v3/mediacover/{_integer(series_id)}/poster.jpg')
        mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
        if mime not in {'image/jpeg', 'image/png', 'image/webp', 'image/gif'}:
            raise ClientError('Sonarr: kein unterstütztes Seriencover verfügbar.')
        if not 0 < len(response.content) <= 10 * 1024 * 1024:
            raise ClientError('Sonarr: Seriencover ist leer oder zu groß.')
        return response.content, mime

    def _episodes(self, series, *, season=None):
        series_id = _integer(series.get('id'))
        folder = _path(series.get('path'))
        if not folder or not folder.is_absolute() or folder == self.root or not folder.is_relative_to(self.root):
            folder = None
        params = {'seriesId': series_id, 'includeEpisodeFile': 'true'}
        if season is not None:
            params['seasonNumber'] = _integer(season, 0)
        episodes = self._list('api/v3/episode', params=params)
        groups, missing, seen = {}, [], set()
        for row in episodes:
            if season is not None and row.get('seasonNumber') != season:
                continue
            episode_id = _integer(row.get('id'))
            if episode_id in seen or _integer(row.get('seriesId')) != series_id:
                raise ClientError('Sonarr: Episode doppelt oder einer anderen Serie zugeordnet.')
            seen.add(episode_id)
            season_number, number = _integer(row.get('seasonNumber'), 0), _integer(row.get('episodeNumber'), 0)
            member = dict(id=episode_id, number=number, season=season_number, title=_text(row.get('title'), f'Folge {number}'))
            file = row.get('episodeFile')
            if file is None:
                file = {}
            has_file = row.get('hasFile')
            if not isinstance(file, dict) or has_file is not None and type(has_file) is not bool:
                raise ClientError('Sonarr: ungültige Angaben zur Episodendatei.')
            file_id = row.get('episodeFileId', file.get('id'))
            if has_file is False or (has_file is None and type(file_id) is int and file_id == 0 and not file):
                missing.append(dict(member, series_id=series_id))
                continue
            file_id = _integer(file_id)
            if (file and (_integer(file.get('id')) != file_id
                          or _integer(file.get('seriesId', series_id)) != series_id)):
                raise ClientError('Sonarr: Episodendatei gehört nicht zur angeforderten Serie oder Folge.')
            data = _file_data(file, file_id, folder)
            if file_id in groups:
                group = groups[file_id]
                if group['movieFile'] != data or group['season'] != season_number:
                    raise ClientError('Sonarr: widersprüchliche Angaben zu einer gemeinsamen Episodendatei.')
                group['episodes'].append(member)
            else:
                groups[file_id] = dict(id=file_id, movieFile=data, hasFile=True,
                                       season=season_number, episodes=[member])

        title = _text(series.get('title'), f'Serie {series_id}')
        year, tvdb = series.get('year'), series.get('tvdbId')
        for group in groups.values():
            group['episodes'].sort(key=lambda ep: (ep['number'], ep['id']))
            numbers = ''.join(f"E{ep['number']:02d}" for ep in group['episodes'])
            group.update(series_id=series_id, series_title=title, series_type=_text(series.get('seriesType')),
                         title=f"{title} · S{group['season']:02d}{numbers}", path=str(folder) if folder else '',
                         year=year if type(year) is int else None,
                         tvdb_id=tvdb if type(tvdb) is int and tvdb > 0 else None,
                         sonarr_url=_series_url(self.public_url, series))
        files = sorted(groups.values(), key=lambda item: (item['season'], item['episodes'][0]['number'], item['id']))
        return files, missing

    def series_inventory(self, series_id):
        """Read all seasons of one series, including episodes without files."""
        series = self._object(f'api/v3/series/{_integer(series_id)}')
        if _integer(series.get('id')) != series_id:
            raise ClientError('Sonarr: angeforderte Serie konnte nicht bestätigt werden.')
        files, missing = self._episodes(series)
        translated = _german_title(series)
        if translated:
            for row in files:
                row['series_title_de'] = translated
        return files, missing

    def series_files(self, series_id):
        """Refresh one series for targeted inspection and revalidation."""
        return self.series_inventory(series_id)[0]

    def library(self, check_cancel=None, progress=None):
        if check_cancel:
            check_cancel()
        series = self._list('api/v3/series')
        seen_series, seen_files = set(), set()
        files, missing = [], []
        for current, show in enumerate(series, 1):
            if check_cancel:
                check_cancel()
            series_id = _integer(show.get('id'))
            if series_id in seen_series:
                raise ClientError('Sonarr: doppelte Serienkennung.')
            seen_series.add(series_id)
            if progress:
                progress(current, len(series), _text(show.get('title'), f'Serie {series_id}'))
            rows, no_file = self._episodes(show)
            for row in rows:
                if row['id'] in seen_files:
                    raise ClientError('Sonarr: mehrere Serien melden dieselbe Dateikennung.')
                seen_files.add(row['id'])
            files.extend(rows)
            missing.extend(no_file)
        return dict(files=files, series_count=len(series), excluded_no_file=len(missing), no_file_episodes=missing,
                    episode_count=len(missing) + sum(len(row['episodes']) for row in files))

    def movies(self):
        """Compatibility adapter for consumers of normalized media-file records."""
        return self.library()['files']

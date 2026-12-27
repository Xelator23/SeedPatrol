import hashlib
import os
from pathlib import Path
import threading
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck import scanner
from linkcheck.clients import ClientError


class MemoryStore:
    def __init__(self):
        self.trackers = {}
        self.hashes = {}
        self.hash_writes = 0

    def register_trackers(self, domains):
        for domain in domains:
            self.trackers.setdefault(domain, {"id": domain, "name": domain, "ignored": False})

    def list_trackers(self):
        return list(self.trackers.values())

    def hash_get(self, signature):
        return self.hashes.get(signature)

    def hash_put(self, signature, digest):
        self.hash_writes += 1
        self.hashes[signature] = digest


def make_setup(tmp_path):
    data = tmp_path / "data"
    media = data / "media" / "movies"
    downloads = data / "torrents"
    media.mkdir(parents=True)
    downloads.mkdir()
    movie = media / "Renamed film (2024).mkv"
    movie.write_bytes(b"complete video bytes")
    config = SimpleNamespace(
        radarr_url="http://radarr:7878", radarr_public_url="http://localhost:7878/radarr",
        radarr_api_key="secret", qbit_url="http://qbit:8080", qbit_username="", qbit_password="",
        data_root=str(data), movie_root=str(media), torrent_root=str(downloads), request_timeout=5,
    )
    library = [{"id": 7, "title": "Film", "tmdbId": 1234, "year": 2024, "hasFile": True,
                "movieFile": {"path": str(movie), "size": movie.stat().st_size,
                              "quality": {"quality": {"name": "Bluray-1080p"}}}}]

    class Radarr:
        def movies(self):
            return library

    class Qbit:
        tracker_error = False
        file_error = False
        global_error = False
        file_calls = 0
        torrent_list = [{"hash": "hash-a", "name": "Unrelated.Release.Name", "save_path": str(downloads),
                         "progress": 1, "state": "pausedUP", "tracker": "https://rocket.example/secret/announce"}]
        tracker_list = [{"url": "https://rocket.example/SECRET-PASSKEY/announce"}, {"url": "** [DHT] **"}]
        file_list = [{"name": "release-name.mkv", "size": movie.stat().st_size, "progress": 1}]

        def login(self):
            pass

        def torrents(self):
            if self.global_error:
                raise ClientError("qBittorrent: Verbindung fehlgeschlagen.")
            return self.torrent_list

        def trackers(self, torrent_hash):
            if self.tracker_error:
                raise ClientError("qBittorrent: Anfrage fehlgeschlagen.")
            return self.tracker_list

        def files(self, torrent_hash):
            self.file_calls += 1
            if self.file_error:
                raise ClientError("qBittorrent: Anfrage fehlgeschlagen.")
            return self.file_list

    qbit = Qbit()
    return SimpleNamespace(config=config, qbit=qbit, library=library, movie=movie,
                           torrent=downloads / "release-name.mkv", store=MemoryStore(),
                           cancel=threading.Event(), progress=[], radarr=Radarr())


def run(s, deep=False, movie_id=None):
    return scanner.scan(s.config, s.store, s.progress.append, s.cancel, deep=deep, movie_id=movie_id)


def state(result, domain="rocket.example"):
    return result["movies"][0]["statuses"][domain]["status"]


def test_renamed_hardlink_is_confirmed_and_tracker_urls_are_not_exposed(setup):
    s = setup
    os.link(s.movie, s.torrent)
    result = run(s)
    assert state(result) == "linked"
    assert result["complete"] is True
    assert result["movies"][0]["radarr_url"] == "http://localhost:7878/radarr/movie/1234"
    assert result["movies"][0]["poster_url"] == "/api/posters/7"
    assert list(s.store.trackers) == ["rocket.example"]
    assert "SECRET-PASSKEY" not in str(result) + str(s.store.trackers)
    assert s.store.hashes == {}


def test_same_direct_path_is_shared_not_a_hardlink(setup):
    s = setup
    s.qbit.torrent_list[0]["save_path"] = str(s.movie.parent)
    s.qbit.file_list[0]["name"] = s.movie.name
    assert state(run(s)) == "shared"


def test_copy_requires_sha_and_renamed_identical_bytes_are_found(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    assert state(run(s)) == "candidate"
    result = run(s, deep=True)
    assert state(result) == "copy"
    assert s.store.hash_writes == 2
    assert set(s.store.hashes.values()) == {hashlib.sha256(s.movie.read_bytes()).hexdigest()}
    assert state(run(s, deep=True)) == "copy"
    assert s.store.hash_writes == 2  # unchanged files use persistent evidence
    assert state(run(s)) == "copy"  # fast scans reuse SHA evidence too
    assert s.store.hash_writes == 2


def test_equal_size_different_bytes_never_confirm_a_copy(setup):
    s = setup
    s.torrent.write_bytes(b"x" * s.movie.stat().st_size)
    assert state(run(s)) == "candidate"
    result = run(s, deep=True)
    assert state(result) == "missing", result


def test_hash_cache_invalidates_for_modified_same_size_file(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    assert state(run(s, deep=True)) == "copy"
    old_mtime = s.torrent.stat().st_mtime_ns
    s.torrent.write_bytes(b"x" * s.movie.stat().st_size)
    os.utime(s.torrent, ns=(old_mtime + 2_000_000_000, old_mtime + 2_000_000_000))
    result = run(s, deep=True)
    assert state(result) == "missing", result
    assert s.store.hash_writes == 3


def test_cached_copy_is_rechecked_after_comparing_candidates(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    assert state(run(s, deep=True)) == "copy"
    get_cached = s.store.hash_get
    calls = 0
    def hash_get(signature):
        nonlocal calls
        calls += 1
        digest = get_cached(signature)
        if calls == 2:
            old = s.movie.stat().st_mtime_ns
            os.utime(s.movie, ns=(old + 2_000_000_000, old + 2_000_000_000))
        return digest
    s.store.hash_get = hash_get
    assert state(run(s)) == "unknown"


def test_all_announce_domains_are_registered_and_cross_seed_can_match_both(setup):
    s = setup
    os.link(s.movie, s.torrent)
    s.qbit.tracker_list.append({"url": "udp://TRACKER-B.EXAMPLE:1337/announce"})
    result = run(s)
    assert state(result) == state(result, "tracker-b.example") == "linked"
    assert set(s.store.trackers) == {"rocket.example", "tracker-b.example"}


def test_tracker_inventory_deduplicates_same_torrent_per_hostname(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    s.qbit.tracker_list.extend([
        {"url": "https://rocket.example/another-passkey/announce"},
        {"url": "https://ipv6.rocket.example/SECRET/announce"},
    ])
    s.qbit.torrent_list.append(dict(s.qbit.torrent_list[0]))
    result = run(s)
    assert result["tracker_torrents"] == {"rocket.example": ["hash-a"], "ipv6.rocket.example": ["hash-a"]}
    assert result["tracker_counts"] == {"rocket.example": 1, "ipv6.rocket.example": 1}
    assert "SECRET" not in str(result) and "another-passkey" not in str(result)


def test_scanner_keeps_raw_host_statuses_when_store_returns_logical_groups(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    s.qbit.tracker_list.append({"url": "https://ipv6.rocket.example/SECRET/announce"})
    s.store.list_tracker_hosts = lambda: list(s.store.trackers.values())
    s.store.list_trackers = lambda: [{"id": "rocket-group", "name": "Rocket", "ignored": False,
                                     "hosts": ["rocket.example", "ipv6.rocket.example"]}]
    result = run(s)
    assert set(result["movies"][0]["statuses"]) == {"rocket.example", "ipv6.rocket.example"}
    assert set(result["tracker_counts"]) == {"rocket.example", "ipv6.rocket.example"}
    assert "rocket-group" not in result["tracker_torrents"]


def test_ignored_logical_group_aliases_stay_ignored_after_rediscovery(setup):
    s = setup
    s.store.register_trackers(["rocket.example"])
    s.store.list_tracker_hosts = lambda: [dict(row, ignored=True) for row in s.store.trackers.values()]
    s.store.list_trackers = lambda: [{"id": "rocket-group", "name": "Rocket", "ignored": True,
                                     "hosts": ["rocket.example", "ipv6.rocket.example"]}]
    s.qbit.tracker_list.append({"url": "https://ipv6.rocket.example/SECRET/announce"})
    for _ in range(2):
        result = run(s)
        assert result["movies"][0]["statuses"] == {}
        assert result["tracker_torrents"] == {"rocket.example": ["hash-a"], "ipv6.rocket.example": ["hash-a"]}
        assert all(row["ignored"] for row in s.store.list_tracker_hosts())
    assert s.qbit.file_calls == 0


def test_ignored_tracker_is_not_resurrected_or_scanned(setup):
    s = setup
    s.store.register_trackers(["rocket.example"])
    s.store.trackers["rocket.example"]["ignored"] = True
    result = run(s)
    assert result["movies"][0]["statuses"] == {}
    assert s.store.trackers["rocket.example"]["ignored"] is True
    assert s.qbit.file_calls == 0


def test_failed_file_inventory_is_unknown_not_missing(setup):
    s = setup
    s.qbit.file_error = True
    result = run(s)
    assert state(result) == "unknown"
    assert result["complete"] is False


def test_failed_tracker_discovery_taints_negative_results_for_existing_registry(setup):
    s = setup
    s.store.register_trackers(["other.example"])
    s.qbit.tracker_error = True
    s.torrent.write_bytes(b"short")
    s.qbit.file_list[0]["size"] = 5
    result = run(s)
    assert state(result) == state(result, "other.example") == "unknown"


def test_incomplete_discovery_outranks_equal_size_and_copy(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    s.qbit.tracker_error = True
    assert state(run(s)) == "unknown"
    assert state(run(s, deep=True)) == "unknown"


def test_positive_link_still_valid_when_another_tracker_discovery_failed(setup):
    s = setup
    os.link(s.movie, s.torrent)
    s.qbit.tracker_error = True  # known fallback host still supplies positive evidence
    assert state(run(s)) == "linked"


def test_global_qbit_failure_raises_so_caller_preserves_snapshot(setup):
    s = setup
    s.qbit.global_error = True
    with unittest.TestCase().assertRaisesRegex(ClientError, "qBittorrent"):
        run(s)


def test_unreachable_movie_is_unknown(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    s.movie.unlink()
    assert state(run(s, deep=True)) == "unknown"
    assert not s.store.hashes


def test_unreachable_torrent_of_matching_size_is_unknown(setup):
    assert state(run(setup, deep=True)) == "unknown"


def test_incomplete_files_not_hashed_or_reported_missing(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    s.qbit.file_list[0]["progress"] = 0.5
    s.qbit.torrent_list[0]["progress"] = 0.5
    assert state(run(s, deep=True)) == "unknown"
    assert not s.store.hashes


def test_torrent_traversal_is_unknown_and_never_hashed(setup, name):
    s = setup
    s.qbit.file_list[0]["name"] = name
    assert state(run(s, deep=True)) == "unknown"
    assert not s.store.hashes


def test_symlink_is_not_a_hardlink(setup):
    s = setup
    try:
        s.torrent.symlink_to(s.movie)
    except (OSError, NotImplementedError):
        raise unittest.SkipTest("Symlink creation unavailable on this host")
    assert state(run(s, deep=True)) == "unknown"
    assert not s.store.hashes


def test_cancel_before_network_returns_cancelled_result(setup):
    s = setup
    s.cancel.set()
    result = run(s)
    assert result["cancelled"] and not result["complete"]
    assert result["movies"] == []
    assert not s.progress


def test_cancel_during_hash_never_caches_partial_hash(setup):
    s = setup
    s.movie.write_bytes(b"x" * (8 * 1024 * 1024))
    s.torrent.write_bytes(s.movie.read_bytes())
    s.qbit.file_list[0]["size"] = s.movie.stat().st_size
    def progress(update):
        if update["phase"] == "hash":
            s.cancel.set()
    result = scanner.scan(s.config, s.store, progress, s.cancel, deep=True)
    assert result["cancelled"], result
    assert not s.store.hashes


def test_file_mutation_during_hash_discards_evidence(setup):
    s = setup
    s.movie.write_bytes(b"x" * (8 * 1024 * 1024))
    s.torrent.write_bytes(s.movie.read_bytes())
    s.qbit.file_list[0]["size"] = s.movie.stat().st_size
    changed = False
    def progress(update):
        nonlocal changed
        if update["phase"] == "hash" and not changed:
            changed = True
            old = s.movie.stat().st_mtime_ns
            os.utime(s.movie, ns=(old + 2_000_000_000, old + 2_000_000_000))
    result = scanner.scan(s.config, s.store, progress, s.cancel, deep=True)
    assert state(result) == "unknown"
    assert not s.store.hashes


def test_missing_tracker_has_no_claim_about_tracker_website(setup):
    s = setup
    s.store.register_trackers(["absent.example"])
    os.link(s.movie, s.torrent)
    result = run(s)
    status = result["movies"][0]["statuses"]["absent.example"]
    assert status["status"] == "missing"
    assert "qBittorrent" in status["reason"]
    assert result["tracker_counts"] == {"absent.example": 0, "rocket.example": 1}


def test_invalid_config_roots_rejected(setup):
    s = setup
    s.config.movie_root = str(Path(s.config.data_root).parent / "outside")
    with unittest.TestCase().assertRaisesRegex(ClientError, "Datenordner"):
        run(s)


def test_library_without_movie_files_is_excluded_from_scan_and_totals(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    s.library.extend([
        {"id": 8, "title": "Missing download", "hasFile": False, "movieFile": {}},
        {"id": 9, "title": "Unreleased", "status": "announced", "hasFile": False},
        {"id": 10, "title": "No attached file"},
        {"id": 11, "title": "Empty file metadata", "movieFile": {}, "movieFileId": 0},
        {"id": 12, "title": "Stale metadata", "hasFile": False, "movieFileId": 123,
         "movieFile": {"path": str(s.movie)}},
    ])
    result = run(s)
    assert [movie["id"] for movie in result["movies"]] == [7], result
    assert result["library_count"] == 6
    assert result["excluded_no_file"] == 5
    assert result["complete"] is True
    assert result["warnings"] == []
    assert s.progress[-1]["current"] == s.progress[-1]["total"] == 6


def test_all_no_file_library_completes_without_unknown_movies(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    s.library[:] = [
        {"id": 8, "title": "Missing download", "hasFile": False},
        {"id": 9, "title": "Unreleased", "status": "announced", "movieFile": None},
        {"id": 10, "title": "No usable file ID", "movieFileId": -1},
    ]
    result = run(s)
    assert result["movies"] == [], result
    assert result["library_count"] == 3
    assert result["excluded_no_file"] == 3
    assert result["complete"] is True
    assert result["warnings"] == []
    assert not s.store.hashes


def test_has_file_true_but_missing_file_metadata_remains_unknown(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    s.library[:] = [{"id": 7, "title": "Metadata problem", "hasFile": True,
                    "path": str(s.movie.parent), "movieFile": {}}]
    result = run(s)
    assert len(result["movies"]) == 1, result
    assert state(result) == "unknown"
    assert result["library_count"] == 1
    assert result["excluded_no_file"] == 0
    assert result["complete"] is False


def test_positive_movie_file_id_without_path_remains_unknown(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    s.library[:] = [{"id": 7, "title": "Known file, missing path", "movieFileId": 123}]
    result = run(s)
    assert len(result["movies"]) == 1, result
    assert state(result) == "unknown"
    assert result["library_count"] == 1
    assert result["excluded_no_file"] == 0


def test_attached_movie_file_without_has_file_flag_is_retained(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    del s.library[0]["hasFile"]
    result = run(s)
    assert [movie["id"] for movie in result["movies"]] == [7], result
    assert result["excluded_no_file"] == 0
    assert result["complete"] is True


def test_existing_mp4_movie_is_retained_without_extension_filter(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    mp4 = s.movie.with_suffix(".mp4")
    s.movie.rename(mp4)
    s.library[0]["movieFile"]["path"] = str(mp4)
    result = run(s)
    assert [movie["id"] for movie in result["movies"]] == [7], result
    assert result["movies"][0]["path"] == str(mp4)
    assert result["excluded_no_file"] == 0
    assert result["complete"] is True


def test_claimed_but_unreachable_movie_file_stays_unknown_not_excluded(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    s.movie.unlink()
    result = run(s)
    assert len(result["movies"]) == 1, result
    assert state(result) == "unknown"
    assert result["library_count"] == 1
    assert result["excluded_no_file"] == 0
    assert result["complete"] is False


def test_media_info_uses_existing_radarr_response_without_extra_reads(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    s.library[0]["movieFile"]["releaseGroup"] = "ALPHA"
    s.library[0]["movieFile"]["mediaInfo"] = {
        "resolution": "3840x2160", "scanType": "Progressive", "videoCodec": "x265",
        "videoDynamicRange": "HDR", "videoDynamicRangeType": "DV HDR10Plus",
        "audioCodec": "TrueHD Atmos", "audioChannels": 7.1,
    }
    with patch.object(s.radarr, "movies", wraps=s.radarr.movies) as movies:
        result = run(s)
    assert result["movies"][0]["release_group"] == "ALPHA"
    assert result["movies"][0]["media_info"] == {
        "resolution": "4K", "video_codec": "x265",
        "dynamic_range": "Dolby Vision / HDR10+",
        "audio_codec": "TrueHD Atmos", "audio_channels": "7.1",
    }
    assert set(result["movies"][0]["media_info_sources"].values()) == {"radarr"}
    assert movies.call_count == 1
    assert s.qbit.file_calls == 1
    assert not s.store.hashes
    assert state(result) == "candidate"
    assert result["complete"] is True


def test_missing_or_malformed_media_info_stays_empty_without_name_guesses(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    movie_file = s.library[0]["movieFile"]
    movie_file["quality"]["quality"]["name"] = "Remux-2160p"
    s.library[0]["title"] = "Film 4K HDR10 TrueHD Atmos"
    empty = dict.fromkeys(("resolution", "video_codec", "dynamic_range", "audio_codec", "audio_channels"), "")
    for metadata in (None, [], "4K HDR", {}, {
        "resolution": "0x0", "videoCodec": {}, "videoDynamicRangeType": "unknown",
        "videoDynamicRange": None, "audioCodec": "N/A", "audioChannels": True,
    }):
        with unittest.TestCase().subTest(metadata=metadata):
            movie_file["mediaInfo"] = metadata
            result = run(s)
            assert result["movies"][0]["media_info"] == empty, result
            assert result["complete"] is True
    assert not s.store.hashes


def test_media_info_preserves_actual_resolution_and_explicit_audio(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    cases = [
        ("1920x1080", "Progressive", "1080p", 5.1, "5.1"),
        ("1920x1080", "Interlaced", "1080i", "2.000", "2"),
        ("1920x1080", "", "1920×1080", 6, "6"),
        ("3840x1600", "Progressive", "3840×1600", 0, ""),
        ("4096x2160", "Progressive", "4K", "7.10", "7.1"),
        ("1280x720", "Progressive", "720p", "unknown", ""),
    ]
    for resolution, scan_type, expected_resolution, channels, expected_channels in cases:
        with unittest.TestCase().subTest(resolution=resolution, scan_type=scan_type):
            s.library[0]["movieFile"]["mediaInfo"] = {
                "resolution": resolution, "scanType": scan_type,
                "audioCodec": "TrueHD", "audioChannels": channels,
            }
            media = run(s)["movies"][0]["media_info"]
            assert media["resolution"] == expected_resolution, media
            assert media["audio_channels"] == expected_channels, media
            assert media["audio_codec"] == "TrueHD"  # TrueHD does not prove Atmos.
            assert media["dynamic_range"] == ""  # Missing HDR data does not prove SDR.


def test_media_info_prefers_specific_hdr_and_falls_back_to_explicit_generic_range(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    cases = [
        ("DV", "HDR", "Dolby Vision"),
        ("DV HDR10", "HDR", "Dolby Vision / HDR10"),
        ("HDR10Plus", "HDR", "HDR10+"),
        ("HDR10", "HDR", "HDR10"),
        ("HLG", "HDR", "HLG"),
        ("", "HDR", "HDR"),
        (None, "SDR", "SDR"),
        ("unknown", "HDR", "HDR"),
    ]
    for specific, generic, expected in cases:
        with unittest.TestCase().subTest(specific=specific, generic=generic):
            s.library[0]["movieFile"]["mediaInfo"] = {
                "videoDynamicRangeType": specific, "videoDynamicRange": generic,
            }
            assert run(s)["movies"][0]["media_info"]["dynamic_range"] == expected


def test_media_info_survives_unknown_file_status_without_claiming_file_access(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    s.library[0]["movieFile"]["mediaInfo"] = {"videoCodec": "AV1", "audioCodec": "AAC", "audioChannels": 2}
    s.movie.unlink()
    result = run(s)
    assert state(result) == "unknown"
    assert result["complete"] is False
    assert result["movies"][0]["media_info"] == {
        "resolution": "", "video_codec": "AV1", "dynamic_range": "",
        "audio_codec": "AAC", "audio_channels": "2",
    }


def test_filename_media_labels_include_explicit_dv_hdr10_atmos_and_provenance(setup):
    s = setup
    name = "Sixty Minutes (2024) - [German DL NF][WEBDL-1080p][DV HDR10][EAC3 Atmos 5.1][h265]-ZeroTwo.mkv"
    s.torrent.write_bytes(s.movie.read_bytes())
    renamed = s.movie.with_name(name)
    s.movie.rename(renamed)
    s.library[0]["movieFile"]["path"] = str(renamed)
    with patch.object(s.radarr, "movies", wraps=s.radarr.movies) as movies, \
         patch.object(Path, "open", side_effect=AssertionError("Media labels must not read file contents")):
        result = run(s)
    movie = result["movies"][0]
    assert movie["media_info"] == {
        "resolution": "1080p", "video_codec": "HEVC", "dynamic_range": "Dolby Vision / HDR10",
        "audio_codec": "EAC3 Atmos", "audio_channels": "5.1",
    }, movie
    assert set(movie["media_info_sources"].values()) == {"filename"}
    assert movies.call_count == 1 and s.qbit.file_calls == 1
    assert state(result) == "candidate" and result["complete"] is True
    assert not s.store.hashes


def test_filename_media_fallback_uses_relative_path_basename_when_absolute_path_absent(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    name = "Film (2024) [2160p][HDR10+][TrueHD 7.1][x265].mp4"
    renamed = s.movie.with_name(name)
    s.movie.rename(renamed)
    del s.library[0]["movieFile"]["path"]
    s.library[0]["path"] = str(renamed.parent)
    s.library[0]["movieFile"]["relativePath"] = name
    movie = run(s)["movies"][0]
    assert movie["media_info"] == {
        "resolution": "4K", "video_codec": "HEVC", "dynamic_range": "HDR10+",
        "audio_codec": "TrueHD", "audio_channels": "7.1",
    }, movie
    assert set(movie["media_info_sources"].values()) == {"filename"}


def test_filename_metadata_never_overrides_explicit_radarr_fields(setup):
    original = {"resolution": "1080i", "video_codec": "AVC", "dynamic_range": "SDR",
                "audio_codec": "EAC3", "audio_channels": "2"}
    info, sources = scanner.enrich_media_info(original, None, "Film (2024) [4K DV HDR10][TrueHD Atmos 7.1][h265].mkv")
    assert info == original
    assert set(sources.values()) == {"radarr"}
    assert info is not original


def test_filename_parser_does_not_read_parent_paths_titles_or_unrelated_metadata(setup):
    paths = [
        "/data/[4K DV HDR10 EAC3 Atmos 5.1 h265]/Ordinary (2024).mkv",
        r"C:\4K\DV HDR10\EAC3 Atmos 5.1\h265\Ordinary (2024).mkv",
        "/data/Dolby Vision Atmos (2024).mkv",
        "/data/HDR10 (2024).mkv",
        "/data/Ordinary [Atmosphere][DVision][x2650][EAC30].mkv",
        "/data/Ordinary.mkv",
    ]
    for path in paths:
        with unittest.TestCase().subTest(path=path):
            info, sources = scanner.enrich_media_info(None, None, path)
            assert not any(info.values()), info
            assert not any(sources.values()), sources
    info, sources = scanner.enrich_media_info(None, None, "Atmos (2024) [1080p][h265].mkv")
    assert info["resolution"] == "1080p" and info["video_codec"] == "HEVC"
    assert info["audio_codec"] == info["dynamic_range"] == ""


def test_filename_explicit_tags_accept_release_separators_without_implying_atmos(setup):
    cases = [
        ("Film.2024.1080p.WEB-DL.DV.HDR10.DDP5.1.Atmos.H.265.mkv", "Dolby Vision / HDR10", "EAC3 Atmos", "5.1", "HEVC"),
        ("Film (2024) [1080p][TrueHD 7.1][h264].mkv", "", "TrueHD", "7.1", "AVC"),
        ("Film [720p][SDR][DTS-HD MA 5.1][AV1].mkv", "SDR", "DTS-HD MA", "5.1", "AV1"),
        ("Film (2024) [1080p][DTS:X 7.1][HEVC].mkv", "", "DTS:X", "7.1", "HEVC"),
    ]
    for name, dynamic_range, audio, channels, video in cases:
        with unittest.TestCase().subTest(name=name):
            info, _ = scanner.enrich_media_info(None, None, name)
            assert (info["dynamic_range"], info["audio_codec"], info["audio_channels"], info["video_codec"]) == (
                dynamic_range, audio, channels, video), info


def test_conflicting_filename_claims_are_not_selected_arbitrarily(setup):
    info, sources = scanner.enrich_media_info(None, None,
        "Film (2024) [1080p 2160p][h264 h265][SDR HDR10][EAC3 5.1 DTS 7.1].mkv")
    assert not any(info.values()), info
    assert not any(sources.values()), sources
    for tags in ("[SDR HDR]", "[AAC Atmos 5.1]", "[DTS Atmos 7.1]"):
        info, sources = scanner.enrich_media_info(None, None, f"Film (2024) {tags}.mkv")
        assert not any(info.values()), info
        assert not any(sources.values()), sources


def test_audio_fallback_never_combines_conflicting_radarr_and_filename_tracks(setup):
    filename = "Film (2024) [1080p][EAC3 Atmos 5.1][h265].mkv"
    info, sources = scanner.enrich_media_info({"audio_codec": "AAC"}, None, filename)
    assert info["audio_codec"] == "AAC" and sources["audio_codec"] == "radarr"
    assert info["audio_channels"] == sources["audio_channels"] == ""
    info, sources = scanner.enrich_media_info({"audio_channels": "2"}, None, filename)
    assert info["audio_channels"] == "2" and sources["audio_channels"] == "radarr"
    assert info["audio_codec"] == sources["audio_codec"] == ""
    assert info["resolution"] == "1080p" and info["video_codec"] == "HEVC"
    info, sources = scanner.enrich_media_info({"audio_codec": "e-ac-3 Atmos"}, None, filename)
    assert info["audio_codec"] == "e-ac-3 Atmos" and sources["audio_codec"] == "radarr"
    assert info["audio_channels"] == "5.1" and sources["audio_channels"] == "filename"
    info, sources = scanner.enrich_media_info({"audio_channels": "2.0"}, None, "Film (2024) [AAC 2.0].mkv")
    assert info["audio_codec"] == "AAC" and sources["audio_codec"] == "filename"
    assert info["audio_channels"] == "2.0" and sources["audio_channels"] == "radarr"


def test_pure_legacy_enrichment_fills_missing_fields_without_mutation_or_io(setup):
    existing = {"resolution": "1080p", "video_codec": "", "dynamic_range": "", "audio_codec": "AAC", "audio_channels": ""}
    existing_sources = {"resolution": "filename", "audio_codec": "radarr", "video_codec": []}
    with patch.object(Path, "open", side_effect=AssertionError("No file reads")), \
         patch.object(Path, "stat", side_effect=AssertionError("No file stats")), \
         patch.object(scanner, "RadarrClient", side_effect=AssertionError("No API calls")):
        info, sources = scanner.enrich_media_info(existing, existing_sources,
            "Film (2024) [1080p][DV HDR10][AAC 2.0][h265].mkv")
    assert info["resolution"] == "1080p" and info["audio_codec"] == "AAC"
    assert info["audio_channels"] == "2" and sources["audio_channels"] == "filename"
    assert sources["resolution"] == "filename" and sources["audio_codec"] == "radarr"
    assert sources["video_codec"] == sources["dynamic_range"] == "filename"
    assert existing["video_codec"] == existing["audio_channels"] == ""
    assert existing_sources == {"resolution": "filename", "audio_codec": "radarr", "video_codec": []}
    _, malformed_sources = scanner.enrich_media_info(existing, {"resolution": [], "audio_codec": {}}, None)
    assert malformed_sources["resolution"] == malformed_sources["audio_codec"] == "radarr"
    info, _ = scanner.enrich_media_info(None, None, "Film (2024) [HDR10][1920x1080][h265].mkv")
    assert info["dynamic_range"] == "HDR10"  # 1920 pixels are not another release year.


def test_current_radarr_audio_stream_fields_use_first_track_not_richest_track(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    s.library[0]["movieFile"]["mediaInfo"] = {
        "videoCodec": "h265", "videoDynamicRange": "DV HDR10",
        "audioStreams": [{"codec": "AAC", "channels": 2}, {"codec": "EAC3 Atmos", "channels": 5.1}],
    }
    movie = run(s)["movies"][0]
    assert movie["media_info"]["audio_codec"] == "AAC"
    assert movie["media_info"]["audio_channels"] == "2"
    assert movie["media_info"]["dynamic_range"] == "Dolby Vision / HDR10"
    assert movie["media_info_sources"]["audio_codec"] == "radarr"
    s.library[0]["movieFile"]["mediaInfo"].update(audioCodec="TrueHD", audioChannels=7.1)
    movie = run(s)["movies"][0]
    assert movie["media_info"]["audio_codec"] == "TrueHD"
    assert movie["media_info"]["audio_channels"] == "7.1"


def test_single_movie_scan_isolates_files_and_hashes_using_actual_target_size(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    other_movie = s.movie.with_name("Other film (2024).mkv")
    other_movie.write_bytes(b"x" * s.movie.stat().st_size)
    other_torrent = s.torrent.with_name("different-size.mkv")
    other_torrent.write_bytes(b"unrelated shorter film")
    nonmatching = s.torrent.with_name("equal-size-different-content.mkv")
    nonmatching.write_bytes(b"z" * s.movie.stat().st_size)
    s.library[0]["movieFile"]["size"] = 999999  # Radarr metadata must not determine candidate size.
    s.library.extend([
        {"id": 8, "title": "Other film", "hasFile": True,
         "movieFile": {"path": str(other_movie), "size": other_movie.stat().st_size}},
        {"id": 9, "title": "Unrelated stale metadata", "hasFile": True, "movieFile": {"path": []}},
        {"id": 10, "title": "Unreleased", "hasFile": False},
    ])
    s.qbit.file_list[:0] = [
        {"name": other_torrent.name, "size": other_torrent.stat().st_size, "progress": 1},
        {"name": nonmatching.name, "size": nonmatching.stat().st_size, "progress": 1},
    ]
    inspected, hashed = [], []
    inspect_file, hash_file = scanner._inspect, scanner._hash_file
    def inspect(path, *args):
        path = Path(path)
        assert path not in {other_movie, other_torrent}, f"Unrelated file inspected: {path}"
        inspected.append(path)
        return inspect_file(path, *args)
    def hash_spy(file, *args):
        hashed.append(file.path)
        return hash_file(file, *args)
    with patch.object(scanner, "_inspect", inspect), patch.object(scanner, "_hash_file", hash_spy):
        result = run(s, movie_id=7)
    assert result["partial"] is True and result["movie_id"] == 7 and result["deep"] is True
    assert result["complete"] is True and result["cancelled"] is False
    assert [movie["id"] for movie in result["movies"]] == [7]
    assert result["library_count"] == 1 and result["excluded_no_file"] == 0
    assert result["movies"][0]["size"] == s.movie.stat().st_size
    assert state(result) == "copy"
    assert inspected[0] == s.movie
    assert set(inspected) == set(hashed) == {s.movie, s.torrent, nonmatching}
    assert len(hashed) == 3 and s.store.hash_writes == 3
    assert all(update["total"] == 1 for update in s.progress if update["phase"] in {"movies", "hash", "done"})
    assert result["tracker_torrents"] == {"rocket.example": ["hash-a"]}
    assert result["scanned_at"]


def test_single_movie_scan_does_not_inspect_other_radarr_file_used_directly_by_qbit(setup):
    s = setup
    other_movie = s.movie.with_name("Other Radarr film.mkv")
    other_movie.write_bytes(s.movie.read_bytes())
    s.library.append({"id": 8, "title": "Other film", "hasFile": True, "movieFile": {"path": str(other_movie)}})
    s.qbit.torrent_list[0]["save_path"] = str(other_movie.parent)
    s.qbit.file_list[0]["name"] = other_movie.name
    inspect_file = scanner._inspect
    def inspect(path, *args):
        assert Path(path) != other_movie, "The other Radarr movie must stay untouched"
        return inspect_file(path, *args)
    with patch.object(scanner, "_inspect", inspect), patch.object(scanner, "_hash_file", side_effect=AssertionError("No candidate hashes")):
        result = run(s, movie_id=7)
    assert state(result) == "unknown" and result["complete"] is False
    assert [movie["id"] for movie in result["movies"]] == [7]
    assert any("anderen Radarr-Film" in warning for warning in result["warnings"])


def test_single_movie_scan_keeps_hardlink_detection_without_hashing(setup):
    s = setup
    os.link(s.movie, s.torrent)
    with patch.object(scanner, "_hash_file", side_effect=AssertionError("Hardlinks need no content reads")):
        result = run(s, movie_id=7)
    assert state(result) == "linked"
    assert result["complete"] is True and result["deep"] is True
    assert not s.store.hashes


def test_single_movie_scan_rejects_bad_ids_before_api_or_file_access(setup):
    s = setup
    with patch.object(s.radarr, "movies", side_effect=AssertionError("Invalid selection must not query Radarr")), \
         patch.object(scanner, "_inspect", side_effect=AssertionError("Invalid selection must not stat files")):
        for movie_id in (0, -1, True, "7", 7.0):
            with unittest.TestCase().assertRaisesRegex(ClientError, "positive Film-ID"):
                run(s, movie_id=movie_id)


def test_single_movie_scan_rejects_unknown_id_or_no_file_before_torrent_reads(setup):
    s = setup
    with patch.object(scanner, "QbitClient", side_effect=AssertionError("No usable target must not query torrents")):
        with unittest.TestCase().assertRaisesRegex(ClientError, "nicht eindeutig gefunden"):
            run(s, movie_id=12345)
        s.library[0]["hasFile"] = False
        with unittest.TestCase().assertRaisesRegex(ClientError, "keine Filmdatei"):
            run(s, movie_id=7)
        s.library[0]["hasFile"] = True
        s.library[0]["movieFile"] = {}
        with unittest.TestCase().assertRaisesRegex(ClientError, "keinen Dateipfad"):
            run(s, movie_id=7)
        s.library[0]["movieFile"] = {"path": str(s.movie.with_name("unreachable.mkv"))}
        with unittest.TestCase().assertRaisesRegex(ClientError, "nicht möglich"):
            run(s, movie_id=7)


def test_single_movie_scan_rechecks_target_after_size_filtering(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    files = s.qbit.files
    def mutate_during_inventory(torrent_hash):
        s.movie.write_bytes(b"target size changed")
        return files(torrent_hash)
    with patch.object(s.qbit, "files", mutate_during_inventory), \
         patch.object(scanner, "_hash_file", side_effect=AssertionError("Changed target must not be hashed")):
        result = run(s, movie_id=7)
    assert state(result) == "unknown" and result["complete"] is False
    assert "während der Einzelprüfung geändert" in result["movies"][0]["statuses"]["rocket.example"]["reason"]
    assert not s.store.hashes


def test_single_movie_scan_retains_cancel_and_hash_mutation_guards(setup):
    s = setup
    s.torrent.write_bytes(s.movie.read_bytes())
    def cancel_after_bytes(update):
        if update["phase"] == "hash":
            s.cancel.set()
    result = scanner.scan(s.config, s.store, cancel_after_bytes, s.cancel, movie_id=7)
    assert result["partial"] is True and result["movie_id"] == 7
    assert result["cancelled"] is True and result["complete"] is False
    assert not s.store.hashes
    s.cancel.clear()
    changed = False
    def mutate_after_bytes(update):
        nonlocal changed
        if update["phase"] == "hash" and not changed:
            old = s.movie.stat().st_mtime_ns
            os.utime(s.movie, ns=(old + 2_000_000_000, old + 2_000_000_000))
            changed = True
    result = scanner.scan(s.config, s.store, mutate_after_bytes, s.cancel, movie_id=7)
    assert state(result) == "unknown" and result["complete"] is False
    assert not s.store.hashes


def test_single_movie_scan_unknown_torrent_size_stays_unknown_without_stat(setup):
    s = setup
    s.qbit.file_list[0]["size"] = None
    inspect_file = scanner._inspect
    def inspect(path, *args):
        assert Path(path) == s.movie, "Unknown-size torrent is not a safe candidate"
        return inspect_file(path, *args)
    with patch.object(scanner, "_inspect", inspect):
        result = run(s, movie_id=7)
    assert state(result) == "unknown" and result["complete"] is False
    assert not s.store.hashes


def load_tests(loader, tests, pattern):
    """Standard unittest discovery, with a fresh filesystem fixture per case."""
    suite = unittest.TestSuite()
    for name, function in sorted(globals().copy().items()):
        if not name.startswith("test_") or not callable(function):
            continue
        arguments = (["../media/movies/film.mkv", "/etc/passwd", "C:/secret", "folder/../../secret"]
                     if name == "test_torrent_traversal_is_unknown_and_never_hashed" else [None])
        for argument in arguments:
            def invoke(function=function, argument=argument):
                with tempfile.TemporaryDirectory() as directory:
                    fixture = make_setup(Path(directory))
                    with patch.object(scanner, "RadarrClient", lambda config: fixture.radarr), \
                         patch.object(scanner, "QbitClient", lambda config: fixture.qbit):
                        if argument is None:
                            function(fixture)
                        else:
                            function(fixture, argument)
            invoke.__name__ = name + ("_" + str(argument) if argument else "")
            suite.addTest(unittest.FunctionTestCase(invoke, description=invoke.__name__))
    return suite

"""Pure, reversible projection of raw-host evidence onto logical trackers."""

from collections import Counter, defaultdict
from copy import deepcopy


_KNOWN_STATUSES = {"linked", "shared", "copy", "candidate", "missing", "unknown"}


def _hosts(group):
    hosts = group.get("hosts", [group["id"]])
    if not isinstance(hosts, (list, tuple)):
        return []
    return list(dict.fromkeys(host for host in hosts if isinstance(host, str) and host))


def sonarr_link_patterns(snapshot):
    """Keep distinct endpoint coverage per series without episode metadata or file paths."""
    series = defaultdict(set)
    for file in snapshot.get("movies", []):
        # Match validFile in sonarr.js. Episodes without a file never open a series.
        if (not isinstance(file, dict) or type(file.get("id")) is not int or not 0 < file["id"] < 2**53
                or type(file.get("series_id")) is not int or abs(file["series_id"]) >= 2**53
                or type(file.get("season")) is not int
                or not isinstance(file.get("episodes"), list) or not file["episodes"]):
            continue
        statuses = file.get("statuses")
        if not isinstance(statuses, dict):
            statuses = {}
        linked = tuple(sorted(host for host, result in statuses.items()
                              if isinstance(result, dict) and result.get("status") in ("linked", "shared")))
        series[file["series_id"]].add(linked)
    # Many series have the same coverage. Store that pattern only once.
    return list(Counter(tuple(sorted(files)) for files in series.values()).items())


def selected_host_groups(trackers, preferences):
    active = [tracker for tracker in trackers if not tracker.get("ignored")]
    selected = preferences.get("selected_trackers")
    if selected is None and active:
        selected = [next((t["id"] for t in active if "rocket" in t["id"].lower()), active[0]["id"])]
    ids = set(selected or ())
    return tuple(frozenset(_hosts(t)) for t in active if t["id"] in ids)


def count_open_series(patterns, groups, mode):
    # A linked endpoint covers its whole tracker. All other states, including
    # unknown, count toward the badge. Evaluate each file before grouping series.
    missing = all if mode == "all" else any
    return sum(size for files, size in patterns
               if any(missing(group.isdisjoint(linked) for group in groups) for linked in files))


def _names(entries):
    result = set()
    for entry in entries:
        names = entry.get("torrent_names", [])
        if isinstance(names, (list, tuple)):
            result.update(name.strip() for name in names if isinstance(name, str) and name.strip())
    return sorted(result)


def _project_status(raw_statuses, hosts):
    # Keep useful file/API diagnostics for trackers that were not grouped.
    if len(hosts) == 1:
        original = raw_statuses.get(hosts[0])
        if isinstance(original, dict) and original.get("status") in _KNOWN_STATUSES:
            return deepcopy(original), False
    entries = []
    missing_member = not hosts
    for host in hosts:
        entry = raw_statuses.get(host)
        if not isinstance(entry, dict) or entry.get("status") not in _KNOWN_STATUSES:
            missing_member = True
            entry = {"status": "unknown", "torrent_names": []}
        entries.append(entry)
    linked = [entry for entry in entries if entry["status"] == "linked"]
    shared = [entry for entry in entries if entry["status"] == "shared"]
    copies = [entry for entry in entries if entry["status"] == "copy"]
    candidates = [entry for entry in entries if entry["status"] == "candidate"]
    unknown = [entry for entry in entries if entry["status"] == "unknown"]
    if linked:
        status = "linked"
        reason = "Hardlink zu mindestens einem zugehörigen Tracker-Endpunkt bestätigt."
        relevant = linked + shared
    elif shared:
        status = "shared"
        reason = "qBittorrent und Radarr verwenden dieselbe Datei."
        relevant = shared
    elif missing_member or unknown:
        status = "unknown"
        reason = ("Identische Kopie gefunden; weitere Endpunkt-Zuordnungen sind nicht vollständig prüfbar."
                  if copies else "Mindestens eine Endpunkt-Zuordnung fehlt oder ist nicht prüfbar; keine sichere Aussage möglich.")
        relevant = unknown + copies + candidates
        diagnostics = [f"{host}: {entry['reason']}" for host, entry in zip(hosts, entries)
                       if entry["status"] == "unknown" and isinstance(entry.get("reason"), str) and entry["reason"]]
        if diagnostics:
            reason += " " + "; ".join(diagnostics)
    elif copies:
        status = "copy"
        reason = "Identischer Dateiinhalt durch SHA-256 bestätigt; separate Datei, kein Hardlink."
        relevant = copies
    elif candidates:
        status = "candidate"
        reason = "Gleiche Dateigröße; Dateiinhalt noch nicht mit SHA-256 geprüft."
        relevant = candidates
    else:
        status = "missing"
        reason = "Keine zugehörige identische Torrent-Datei in qBittorrent gefunden."
        relevant = entries
    return {"status": status, "reason": reason, "torrent_names": _names(relevant)}, missing_member


def _group_count(hosts, inventories, old_counts):
    if hosts and isinstance(inventories, dict):
        combined = set()
        complete = True
        for host in hosts:
            hashes = inventories.get(host)
            if not isinstance(hashes, (list, tuple, set)) or any(not isinstance(value, str) or not value.strip() for value in hashes):
                complete = False
                break
            combined.update(value.strip().lower() for value in hashes)
        if complete:
            return len(combined)
    # Legacy snapshots can preserve a singleton count, but adding endpoint
    # counts would double-count cross-seeds/IPv4+IPv6 announce aliases.
    if len(hosts) == 1:
        count = old_counts.get(hosts[0])
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            return count
    return None


def project_snapshot(snapshot, groups):
    """Return group-keyed display evidence without mutating saved raw evidence.

    One positive endpoint covers a logical tracker. Incomplete endpoint evidence
    can never produce a definite negative. Raw torrent hashes stay server-side.
    """
    if snapshot is None:
        return None
    result = deepcopy(snapshot)
    inventories = snapshot.get("tracker_torrents")
    old_counts = snapshot.get("tracker_counts") or {}
    if not isinstance(old_counts, dict):
        old_counts = {}
    result.pop("tracker_torrents", None)
    result["tracker_counts"] = {}
    requires_rescan = bool(snapshot.get("requires_rescan", False))
    normalized = [(group, _hosts(group)) for group in groups]
    for group, hosts in normalized:
        count = _group_count(hosts, inventories, old_counts)
        result["tracker_counts"][group["id"]] = count
        if count is None:
            requires_rescan = True
    for movie in result.get("movies", []):
        raw_statuses = movie.get("statuses") or {}
        if not isinstance(raw_statuses, dict):
            raw_statuses = {}
        projected = {}
        for group, hosts in normalized:
            if group.get("ignored"):
                continue
            status, missing_member = _project_status(raw_statuses, hosts)
            projected[group["id"]] = status
            if missing_member:
                requires_rescan = True
        movie["statuses"] = projected
    result["requires_rescan"] = requires_rescan
    return result

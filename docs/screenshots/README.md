# Xelavie Link Check · Galerie

[Projektübersicht](../../README.md) · [Handbuch](../handbuch.md)

Alle 24 Screenshots zeigen **Version 0.19.12**. Für die Aufnahmen lief die Oberfläche mit fiktiven Bibliotheken, selbst gestalteten Covern und simulierten Diensten. Ein Klick auf ein Bild öffnet die volle Größe.

[Radarr und Sonarr](#radarr-und-sonarr) · [SeedVault](#seedvault) · [Hardlinks](#hardlinks) · [NFOs](#nfos) · [Torrent-Import](#torrent-import) · [Tracker und Qui](#tracker-und-qui) · [Cross-Seed-Suche](#cross-seed-suche) · [Darstellung](#darstellung)

## Radarr und Sonarr

Prüfe am Cover, welche Dateien noch offen sind. Bei „Echo im Eis“ lässt sich die zweite Staffel direkt unter der Serienübersicht aufklappen.

| Radarr | Sonarr |
| --- | --- |
| [![Radarr – Sechs offene Filme und die passende Aktion pro Tracker.](dashboard.png)](dashboard.png) | [![Sonarr – Die ausgewählte Staffel zeigt vier offene Folgen und ihren Prüfstatus.](sonarr.png)](sonarr.png) |
| Sechs offene Filme und die passende Aktion pro Tracker. | Die ausgewählte Staffel zeigt vier offene Folgen und ihren Prüfstatus. |

## SeedVault

Vergleiche den Bestand zweier Kategorien. „Dämmerung“ zählt als ein Film mit zwei Releases. Der Wechsel zu 1080p blendet die 4K-Fassung aus. Die Zahl der Torrents bleibt bei 14.

| Alle Auflösungen | Auf 1080p gefiltert |
| --- | --- |
| [![Alle Auflösungen – Sieben offene Titel, darunter zwei Staffelpacks.](seedvault.png)](seedvault.png) | [![Auf 1080p gefiltert – Fünf Titel enthalten eine passende Version.](resolution.png)](resolution.png) |
| Sieben offene Titel, darunter zwei Staffelpacks. | Fünf Titel enthalten eine passende Version. |

| Discs als Cover | Discs als Liste |
| --- | --- |
| [![Discs als Cover – Sechs Discs, verteilt auf ISO, Blu-ray, UHD Blu-ray und DVD.](discs.png)](discs.png) | [![Discs als Liste – Prüfe den Pfad und die Quellkategorie direkt neben dem Vorschaubild.](disc-list.png)](disc-list.png) |
| Sechs Discs, verteilt auf ISO, Blu-ray, UHD Blu-ray und DVD. | Prüfe den Pfad und die Quellkategorie direkt neben dem Vorschaubild. |

## Hardlinks

Lies die Pfade in der Vorschau von der Torrent-Quelle zum Ziel in der Bibliothek. Der Checker prüft die Dateien vor dem Austausch erneut.

| Ein Film | Eine Staffel |
| --- | --- |
| [![Ein Film – „Der letzte Hafen“ mit Videodatei, Original-NFO und Untertitel.](hardlink-repair.png)](hardlink-repair.png) | [![Eine Staffel – Für S02E04 und S02E05 von „Echo im Eis“ ist jeweils die Quelle aufgeklappt.](sonarr-repair.png)](sonarr-repair.png) |
| „Der letzte Hafen“ mit Videodatei, Original-NFO und Untertitel. | Für S02E04 und S02E05 von „Echo im Eis“ ist jeweils die Quelle aufgeklappt. |

## NFOs

Die Richtung steht oben im Dialog. Wenn im Torrent eine NFO fehlt, kann der Checker einen laufenden Torrent anhalten und nach der Prüfung bei bestätigten 100 % wieder starten. Ein zuvor gestoppter Torrent bleibt gestoppt.

| Sonarr → qBittorrent | qBittorrent → Sonarr |
| --- | --- |
| [![Sonarr → qBittorrent – Die Vorschau zeigt, welcher Torrent für die Reparatur pausiert.](sonarr-nfo.png)](sonarr-nfo.png) | [![qBittorrent → Sonarr – Zwei Original-NFOs aus „Nachtflug“ landen in den zugehörigen Staffelordnern.](sonarr-nfo-repair.png)](sonarr-nfo-repair.png) |
| Die Vorschau zeigt, welcher Torrent für die Reparatur pausiert. | Zwei Original-NFOs aus „Nachtflug“ landen in den zugehörigen Staffelordnern. |

## Torrent-Import

Für „Fernlicht“ siehst du die einzelnen Schritte vom gewählten Speicherort bis zur Prüfung der Zielpfade.

| Kategorie und Ziel | Importvorschau |
| --- | --- |
| [![Kategorie und Ziel – Prüfe die gewählte Torrent-Datei, die Kategorie, die Tags und den vorgeschlagenen Pfad.](torrent-import.png)](torrent-import.png) | [![Importvorschau – Video, NFO und Untertitel haben je eine eigene Quelle und ein Ziel.](torrent-preview.png)](torrent-preview.png) |
| Prüfe die gewählte Torrent-Datei, die Kategorie, die Tags und den vorgeschlagenen Pfad. | Video, NFO und Untertitel haben je eine eigene Quelle und ein Ziel. |

| qBittorrent → Radarr | History |
| --- | --- |
| [![qBittorrent → Radarr – Wenn nur die NFO fehlt, kannst du sie unter dem Originalnamen im Filmordner verlinken.](radarr-nfo-repair.png)](radarr-nfo-repair.png) | [![History – Öffne nach dem Import den Verlauf und prüfe das Ergebnis des Vorgangs.](history.png)](history.png) |
| Wenn nur die NFO fehlt, kannst du sie unter dem Originalnamen im Filmordner verlinken. | Öffne nach dem Import den Verlauf und prüfe das Ergebnis des Vorgangs. |

## Tracker und Qui

Bei direkter qBittorrent-Anbindung kannst du zusammengehörige Adressen gruppieren. Für die Suche über Qui wählst du die passenden Indexer aus.

| Tracker verwalten | Such-Indexer zuordnen |
| --- | --- |
| [![Tracker verwalten – IPv4- und IPv6-Adresse eines Trackers zusammenfassen.](tracker-management.png)](tracker-management.png) | [![Such-Indexer zuordnen – Die Zuordnung gilt für die Suche im Checker.](tracker-qui.png)](tracker-qui.png) |
| IPv4- und IPv6-Adresse eines Trackers zusammenfassen. | Die Zuordnung gilt für die Suche im Checker. |

## Cross-Seed-Suche

Die Trefferliste trennt gefundene Releases von inhaltlich bestätigten Treffern. Beim automatischen Import wartet der Checker auf den Abschluss der gesamten Suche.

| Ein Film | Mehrere Filme |
| --- | --- |
| [![Ein Film – Für „Fernlicht“ vergleicht der Checker zwei Kandidaten mit den vorhandenen Dateien.](qui-cross-seed.png)](qui-cross-seed.png) | [![Mehrere Filme – Zwei von sechs Filmen sind bearbeitet. Der automatische Import ist aktiviert.](qui-batch.png)](qui-batch.png) |
| Für „Fernlicht“ vergleicht der Checker zwei Kandidaten mit den vorhandenen Dateien. | Zwei von sechs Filmen sind bearbeitet. Der automatische Import ist aktiviert. |

| Ergebnisse vergleichen | Staffelpack übernehmen |
| --- | --- |
| [![Ergebnisse vergleichen – Ein Treffer wurde übernommen. Beim zweiten weichen die Prüfsummen ab.](qui-results.png)](qui-results.png) | [![Staffelpack übernehmen – Ein bestätigtes Paket mit sechs Episodendateien, der Kategorie Serien und zwei Tags.](sonarr-auto.png)](sonarr-auto.png) |
| Ein Treffer wurde übernommen. Beim zweiten weichen die Prüfsummen ab. | Ein bestätigtes Paket mit sechs Episodendateien, der Kategorie Serien und zwei Tags. |

## Darstellung

Die folgenden Aufnahmen zeigen dieselben Beispieldaten in verschiedenen Farbschemata. Mit dem Regler über den Covern bestimmst du, wie viele Titel nebeneinander Platz finden.

| Verbindungen | Farbschema wählen |
| --- | --- |
| [![Verbindungen – Radarr, Sonarr und die ausgewählte Qui-Instanz mit Beispieladressen.](settings.png)](settings.png) | [![Farbschema wählen – Unter Settings → Darstellung stehen elf Themes zur Auswahl.](themes.png)](themes.png) |
| Radarr, Sonarr und die ausgewählte Qui-Instanz mit Beispieladressen. | Unter Settings → Darstellung stehen elf Themes zur Auswahl. |

| Glas Hell | Ember Glas |
| --- | --- |
| [![Glas Hell – Heller Hintergrund mit blauen Akzenten.](theme-glass-light.png)](theme-glass-light.png) | [![Ember Glas – Dunkle Glasflächen mit roten Akzenten.](theme-glass-ember.png)](theme-glass-ember.png) |
| Heller Hintergrund mit blauen Akzenten. | Dunkle Glasflächen mit roten Akzenten. |

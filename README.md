![SeedPatrol für Radarr, Sonarr, qBittorrent und Qui](docs/banner.png)

# SeedPatrol

Liegt ein Film zweimal auf der Festplatte oder zeigen zwei Dateinamen auf dieselben Daten? **SeedPatrol** vergleicht Filme aus Radarr und Folgen aus Sonarr mit den Dateien in qBittorrent. Du siehst pro Tracker, wo ein Hardlink fehlt, wo sich eine Inhaltsprüfung lohnt und welche Kopien du verlinken kannst.

> **Xelavie Link Check heißt jetzt SeedPatrol.** Bestehende Installationen behalten ihre Einstellungen. Das Docker-Image, die Konfigurationspfade und der Startbefehl verwenden vorerst den bisherigen Namen `xelavie-link-check`.

**[Installation](#installation) · [Erster Scan](#erster-scan) · [Radarr](#radarr) · [Sonarr](#sonarr) · [SeedVault](#seedvault) · [24 Screenshots](docs/screenshots/README.md) · [Handbuch](docs/handbuch.md)**

## Installation

Der Checker braucht Zugriff auf dieselben Dateien unter denselben Pfaden wie deine Mediendienste. Wenn Radarr einen Film unter `/data/media/movies` meldet, muss der Checker ihn dort ebenfalls finden. Für Hardlinks müssen Quelle und Ziel auf demselben Dateisystem liegen.

| Umgebung | So startest du |
| --- | --- |
| [Docker Compose auf Unraid](docs/handbuch.md#auf-unraid-starten) | Konfiguriere die gemeinsamen Ordner und baue das Image `xelavie-link-check:local` aus diesem Repository. |
| [Unraid mit Docker-Vorlage](docs/handbuch.md#unraid-docker-template) | Baue das lokale Image und füge den Container mit der [XML-Vorlage](docs/unraid.xml) hinzu. |
| [Python und uv](docs/handbuch.md#ohne-docker-mit-pythonuv-starten) | Starte den Checker direkt auf dem Rechner, der auf die Medien zugreifen kann. |

Für einen lokalen Test mit [uv](https://docs.astral.sh/uv/getting-started/installation/) genügen diese Befehle.

```bash
git clone https://github.com/Xelator23/SeedPatrol.git
cd SeedPatrol
uv sync --locked
uv run --locked xelavie-link-check --host localhost --port 8090
```

Öffne anschließend [localhost:8090](http://localhost:8090). Unter Unraid verwendest du die Adresse deines Servers.

## Erster Scan

1. Trage unter **Settings → Verbindungen** deine Bibliothek und die Torrent-Verbindung ein. Du kannst qBittorrent direkt oder über eine Qui-Instanz verbinden.
2. Prüfe unter **Ordner & Rechte** die Pfade. Klicke auf **Verbindungen testen** und anschließend auf **Speichern**.
3. Öffne **Radarr** oder **Sonarr** und klicke auf **Scan starten**. Wähle danach unter **Tracker** aus, welche Verbindungen du prüfen möchtest.

Der erste Scan lässt deine Medien unverändert. Auch bei unterschiedlichen Dateinamen erkennt der Checker, ob zwei Pfade auf dieselbe Datei zeigen.

| Status am Cover | Was du als Nächstes tun kannst |
| --- | --- |
| **Link fehlt** | Prüfe die Zuordnung oder suche über Qui nach einem passenden Release. |
| **SHA-Scan nötig** | Eine Torrent-Datei ist gleich groß. Mit **SHA-Scan starten** vergleichst du den Inhalt gezielt für diesen Titel. |
| **SHA-Kopie** | Zwei getrennte Dateien haben denselben Inhalt. Prüfe in der [Reparaturvorschau](docs/screenshots/hardlink-repair.png), welche Kopie ein Hardlink ersetzen würde. |
| **Unklar** | Öffne die Prüfdetails. Dort siehst du zum Beispiel, ob ein Pfad für den Checker unerreichbar ist. |

**Schreibzugriff ist standardmäßig deaktiviert.** [Reparaturen und Importe](docs/handbuch.md#hardlink-reparatur-und-torrent-import-aktivieren) erfordern zusätzlich Schreibrechte im Dateisystem. Prüfe bei manuellen Vorgängen die Vorschau. Die automatische Übernahme bestätigter Treffer aktivierst du für die jeweilige Suche.

## Radarr

Unter **Offene Filme** siehst du auf jedem Cover, für welchen Tracker ein Hardlink fehlt oder noch geprüft werden muss. Ein Klick auf das Cover öffnet den Film in Radarr. Unter **Prüfdetails** findest du die Dateipfade und den Grund für den angezeigten Status.

[![Radarr zeigt sechs offene Filme mit Trackerstatus, Auflösung und den jeweils verfügbaren Aktionen](docs/screenshots/dashboard.png)](docs/screenshots/dashboard.png)

Im Beispiel hat Radarr neun Filme gelistet. Zwei haben noch keine Filmdatei. Von den sieben geprüften Filmen ist einer bereits verlinkt. Die übrigen sechs erscheinen unter **Offene Filme**.

- Bei **„Echo im Eis“** ist eine Torrent-Datei gleich groß. Mit **SHA-Scan starten** prüfst du nur diesen Film auf identischen Inhalt.
- Bei **„Der letzte Hafen“** hat der Scan eine identische Kopie bestätigt. Über **Hardlink herstellen** prüfst du die [Vorschau für Film, NFO und Untertitel](docs/screenshots/hardlink-repair.png). Nach deiner Bestätigung ersetzt der Checker die Filmkopie durch einen Hardlink. Pfad und Dateiname in Radarr bleiben erhalten.
- Bei **„Fernlicht“** fehlt der Link. Du kannst über Qui gezielt nach einem passenden Release suchen oder eine vorhandene `.torrent` importieren. Für mehrere Filme grenzt du die Auswahl über Status und Titelsuche ein und startest die Cross-Seed-Suche oben rechts.

[Hardlink reparieren](docs/handbuch.md#hardlinks-am-einzelnen-film-herstellen) · [Gefilterte Filme prüfen](docs/handbuch.md#gefilterte-treffer-mit-qui-prüfen) · [Bestätigte Treffer automatisch hinzufügen](docs/handbuch.md#bestätigte-treffer-nach-abschluss-automatisch-hinzufügen)

## Sonarr

Öffne eine Serie und wähle eine Staffel. Im Beispiel sind in Staffel 2 von „Echo im Eis“ vier Folgen offen. Für zwei davon hat der SHA-Scan bereits identische Kopien gefunden. Du kannst die [Reparatur für beide Folgen](docs/screenshots/sonarr-repair.png) gemeinsam vorbereiten.

[![Sonarr mit fünf Serien und vier offenen Folgen der zweiten Staffel von Echo im Eis](docs/screenshots/sonarr.png)](docs/screenshots/sonarr.png)

Bei einer Cross-Seed-Suche für eine Serie oder Staffel prüft der Checker pro Tracker zuerst **Staffelpacks**. Für die verbleibenden Folgen sucht er einzeln weiter. Startest du die Suche direkt an einer Folge, bleibt sie auf diese Folge beschränkt.

[Sonarr einrichten](docs/handbuch.md#sonarr-einrichten) · [Automatischen Import einrichten](docs/handbuch.md#sonarr-treffer-automatisch-hinzufügen) · [NFOs ergänzen](docs/screenshots/README.md#nfos)

## SeedVault

Welche Torrents aus deinen Kategorien fehlen noch in Radarr oder Sonarr? Aktiviere **SeedVault** in den Settings, wähle eine oder mehrere Quellkategorien und klicke auf **Abgleichen**. Über die Zahlen am oberen Rand wechselst du zwischen Torrents, Filmen, Serien, Staffeln, Episoden und Discs.

[![SeedVault mit zwei Kategorien, 14 Torrents und zwei Fassungen von Dämmerung](docs/screenshots/seedvault.png)](docs/screenshots/seedvault.png)

**Neu in 0.19.12**

- **Auflösung filtern.** „Dämmerung“ liegt in 4K und 1080p vor. Mit dem [Filter 1080p](docs/screenshots/resolution.png) siehst du die passende Fassung. Der Gesamtbestand bleibt gleich.
- **Discs mit Titel und Cover.** Sieh dir ISO, Blu-ray, UHD Blu-ray und DVD als [Cover](docs/screenshots/discs.png) oder [Liste mit Pfaden](docs/screenshots/disc-list.png) an. Discs bleiben von der Übernahme ausgeschlossen.
- **Mehrsprachige Filmtitel.** Enthält ein Release drei Titelvarianten und ein Erscheinungsjahr, prüft SeedVault die Namen einzeln. Für die Zuordnung über Sprachvarianten müssen mindestens zwei Namen auf dieselbe TMDB-ID im passenden Jahr verweisen.

Bei einer Übernahme wählst du für neue Titel das Qualitätsprofil und den Bibliotheksordner. Die Vorschau zeigt die vorgesehenen Hardlinks und den Kategoriewechsel. Wenn du nur einzelne Folgen aus einem Staffelpack übernimmst, bleibt der Torrent in seiner Quellkategorie.

[SeedVault einrichten](docs/handbuch.md#seedvault) · [Mehrere Releases vergleichen](docs/handbuch.md#cover-und-liste) · [Übernahme prüfen](docs/handbuch.md#aus-seedvault-übernehmen)

## Weitere Aufgaben

| Ich möchte … | Anleitung |
| --- | --- |
| eine vorhandene Datei mit einer `.torrent` verknüpfen | [Torrent importieren](docs/handbuch.md#vorhandenen-film-mit-einer-torrent-in-qbittorrent-aufnehmen) |
| einen Treffer anhand der Torrent-Prüfsummen bestätigen | [Cross-Seeding mit Qui](docs/handbuch.md#cross-seeding-mit-qui) |
| eine andere Fassung in die Bibliothek übernehmen | [Release ersetzen und Nachscan prüfen](docs/handbuch.md#release-in-sonarr-oder-radarr-ersetzen) |
| einen fehlgeschlagenen Vorgang nachvollziehen | [History](docs/handbuch.md#history) · [Fehler eingrenzen](docs/handbuch.md#fehler-eingrenzen) |
| die Oberfläche anpassen | [Farbschemata und Covergrößen](docs/screenshots/README.md#darstellung) |
| den Code testen | [Lokale Tests und Paketbau](docs/handbuch.md#entwicklung-und-tests) |

Alle Aufnahmen zeigen die Oberfläche von Version 0.19.12 mit fiktiven Beispieldaten und eigens gestalteten Covern. [Zur vollständigen Galerie](docs/screenshots/README.md).

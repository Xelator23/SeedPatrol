![SeedPatrol für Radarr, Sonarr, qBittorrent und Qui](docs/banner.png)

# SeedPatrol

Liegt ein Film zweimal auf der Festplatte oder zeigen zwei Dateinamen auf dieselben Daten? **SeedPatrol** vergleicht Filme aus Radarr und Folgen aus Sonarr mit den Dateien in qBittorrent. Du siehst pro Tracker, wo ein Hardlink fehlt, wo sich eine Inhaltsprüfung lohnt und welche Kopien du verlinken kannst.

**Neu in 1.2.4** · Die Seitenleiste zeigt die offenen [SeedVault](docs/handbuch.md#seedvault)-Einträge. Radarr öffnet die Prüfdetails in einem eigenen Fenster. SeedVault berücksichtigt alternative Erscheinungsjahre aus Radarr und lässt dich Filmvorschläge mit fehlendem Titelzusatz vor der Übernahme prüfen. Klicke nach dem Update einmal auf **SeedVault → Abgleichen**, um vorhandene Filme neu zuzuordnen.

Mit [qBittorrent-Tags pro Instanz](docs/handbuch.md#qbittorrent-tags-pro-instanz) kannst du bestehende Hardlinks per Vorschau abgleichen und Regeln für neue Importe festlegen. SeedVault unterstützt Kategorien und Tags als Quellen sowie optionale Tag-Änderungen nach der Übernahme.

Du kannst mehrere Radarr- und Sonarr-Instanzen verbinden und bei jeder SeedVault-Übernahme die Zielbibliothek auswählen. Wenn du mit je einer Instanz arbeitest, bleibt die Navigation wie bisher.

[Installation](#installation) · [Erster Scan](#erster-scan) · [Instanzen](#instanzen) · [Radarr](#radarr) · [Sonarr](#sonarr) · [SeedVault](#seedvault) · [25 Screenshots](docs/screenshots/README.md) · [Handbuch](docs/handbuch.md)

## Installation

Der Checker braucht Zugriff auf dieselben Dateien unter denselben Pfaden wie deine Mediendienste. Wenn Radarr einen Film unter `/data/media/movies` meldet, muss der Checker ihn dort ebenfalls finden. Für Hardlinks müssen Quelle und Ziel auf demselben Dateisystem liegen.

| Umgebung | So startest du |
| --- | --- |
| [Docker Compose](docs/handbuch.md#auf-unraid-starten) | Konfiguriere die gemeinsamen Ordner und baue das Image `seedpatrol:local` aus diesem Repository. |
| [Unraid Template](docs/handbuch.md#unraid-docker-template) | Baue das lokale Image und füge den Container mit der [XML-Vorlage](docs/unraid.xml) hinzu. |
| [Python und uv](docs/handbuch.md#ohne-docker-mit-pythonuv-starten) | Starte den Checker direkt auf dem Rechner, der auf die Medien zugreifen kann. |

Für einen lokalen Test mit [uv](https://docs.astral.sh/uv/getting-started/installation/) genügen diese Befehle.

```bash
git clone https://github.com/Xelator23/SeedPatrol.git
cd SeedPatrol
uv sync --locked
uv run --locked seedpatrol --host localhost --port 8090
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

## Instanzen

Hast du eine eigene Bibliothek für 4K-Filme oder Anime? Öffne **Settings → Verbindungen**, klappe Radarr oder Sonarr auf und ergänze die Instanz mit Namen, API-Adresse, Schlüssel und Medienordner. Nach dem Speichern wählst du die Bibliothek links aus.

[![Radarr 1080p und Radarr 4K mit eigenen Filmordnern](docs/screenshots/instances.png)](docs/screenshots/instances.png)

Jede Instanz behält ihre eigene Auswertung und History. Die Auswahl in der Seitenleiste gilt für alle geöffneten SeedPatrol-Fenster. Für SeedVault legst du die [Bibliotheken für den Abgleich](docs/screenshots/seedvault-settings.png) separat fest.

[Mehrere Instanzen einrichten](docs/handbuch.md#mehrere-radarr--und-sonarr-instanzen)

## Radarr

Unter **Offene Filme** siehst du auf jedem Cover, für welchen Tracker ein Hardlink fehlt oder noch geprüft werden muss. Ein Klick auf das Cover öffnet den Film in Radarr. Unter **Prüfdetails** findest du die Dateipfade und den Grund für den angezeigten Status.

[![Radarr zeigt sechs offene Filme mit Trackerstatus, Auflösung und den jeweils verfügbaren Aktionen](docs/screenshots/dashboard.png)](docs/screenshots/dashboard.png)

Im Beispiel hat Radarr neun Filme gelistet. Zwei haben noch keine Filmdatei. Von den sieben geprüften Filmen ist einer bereits verlinkt. Die übrigen sechs erscheinen unter **Offene Filme**.

- Bei **„Echo im Eis“** ist eine Torrent-Datei gleich groß. Mit **SHA-Scan starten** prüfst du nur diesen Film auf identischen Inhalt.
- Bei **„Der letzte Hafen“** hat der Scan eine identische Kopie bestätigt. Über **Hardlink herstellen** prüfst du die [Vorschau für Film, NFO und Untertitel](docs/screenshots/hardlink-repair.png). Nach deiner Bestätigung ersetzt der Checker die Filmkopie durch einen Hardlink. Pfad und Dateiname in Radarr bleiben erhalten.
- Bei **„Fernlicht“** fehlt der Link. Du kannst über Qui gezielt nach einem passenden Release suchen oder eine vorhandene `.torrent` importieren. Für mehrere Filme grenzt du die Auswahl über Status und Titelsuche ein und startest die Cross-Seed-Suche oben rechts.

[Hardlink reparieren](docs/handbuch.md#hardlinks-am-einzelnen-film-herstellen) · [Gefilterte Filme prüfen](docs/handbuch.md#gefilterte-treffer-mit-qui-prüfen) · [Bestätigte Treffer automatisch hinzufügen](docs/handbuch.md#bestätigte-treffer-nach-abschluss-automatisch-hinzufügen)

## Sonarr

In der Serienübersicht siehst du, welche Folgen noch offen sind. Bei „Nordlicht“ ist Staffel 2 ausgewählt. Starte die SHA-Prüfung für die Serie oder nur für diese Staffel. Bestätigte Kopien kannst du anschließend [gemeinsam verlinken](docs/screenshots/sonarr-repair.png).

[![Sonarr mit vier Serien und geöffneter zweiter Staffel von Nordlicht](docs/screenshots/sonarr.png)](docs/screenshots/sonarr.png)

Bei einer Cross-Seed-Suche für eine Serie oder Staffel prüft der Checker pro Tracker zuerst **Staffelpacks**. Für die verbleibenden Folgen sucht er einzeln weiter. Startest du die Suche direkt an einer Folge, bleibt sie auf diese Folge beschränkt.

[Sonarr einrichten](docs/handbuch.md#sonarr-einrichten) · [Automatischen Import einrichten](docs/handbuch.md#sonarr-treffer-automatisch-hinzufügen) · [NFOs ergänzen](docs/screenshots/README.md#nfos)

## SeedVault

Welche Torrents fehlen noch in Radarr oder Sonarr? Aktiviere **SeedVault** in den Settings, wähle [Kategorien oder Tags](docs/handbuch.md#kategorien-und-tags) aus und klicke auf **Abgleichen**. Über die Zahlen am oberen Rand wechselst du zwischen Torrents, Filmen, Serien, Staffeln, Episoden und Discs.

[![SeedVault mit zwei Kategorien, 14 Torrents und zwei Fassungen von Dämmerung](docs/screenshots/seedvault.png)](docs/screenshots/seedvault.png)

### Fassungen vergleichen

- **Auflösung filtern.** „Dämmerung“ liegt in 4K und 1080p vor. Mit dem [Filter 1080p](docs/screenshots/resolution.png) siehst du die passende Fassung. Der Gesamtbestand bleibt gleich.
- **Discs mit Titel und Cover.** Sieh dir ISO, Blu-ray, UHD Blu-ray und DVD als [Cover](docs/screenshots/discs.png) oder [Liste mit Pfaden](docs/screenshots/disc-list.png) an. Discs bleiben von der Übernahme ausgeschlossen.
- **Mehrsprachige Filmtitel.** Enthält ein Release drei Titelvarianten und ein Erscheinungsjahr, prüft SeedVault die Namen einzeln. Für die Zuordnung über Sprachvarianten müssen mindestens zwei Namen auf dieselbe TMDB-ID im passenden Jahr verweisen.

### 1080p und 4K in getrennten Bibliotheken

1. Wähle unter **Settings → SeedVault** die Instanzen für den Abgleich, zum Beispiel Radarr **1080p** und Sonarr **Serien**.
2. Filtere nach **4K**, markiere den gewünschten Film und öffne **Übernahme vorbereiten**. Wähle als Ziel Radarr **4K**. Das funktioniert auch, wenn der Abgleich bereits eine andere Fassung in der 1080p-Bibliothek gefunden hat.
3. SeedVault prüft die Auswahl im Ziel erneut und lädt dessen Profile und Ordner. Wähle bei neuen Titeln das passende Profil und den Ordner. Kontrolliere die geplanten Hardlinks und die Änderungen an Kategorie und Tags vor der Bestätigung.

[![Übernahme von Neonstadt in Radarr 4K mit Profil und Filmordner](docs/screenshots/seedvault-transfer.png)](docs/screenshots/seedvault-transfer.png)

Pro Vorgang wählst du je eine Zielinstanz für Filme und Serien. Übernimm 1080p und 4K in zwei Durchgängen. Der Auflösungsfilter allein startet keine Übernahme. Bei einer Teilauswahl aus einem Staffelpack bleiben Kategorie und Tags unverändert.

[SeedVault einrichten](docs/handbuch.md#seedvault) · [Mehrere Releases vergleichen](docs/handbuch.md#cover-und-liste) · [Übernahme prüfen](docs/handbuch.md#aus-seedvault-übernehmen)

## Weitere Aufgaben

| Ich möchte … | Anleitung |
| --- | --- |
| eine vorhandene Datei mit einer `.torrent` verknüpfen | [Torrent importieren](docs/handbuch.md#vorhandenen-film-mit-einer-torrent-in-qbittorrent-aufnehmen) |
| einen Treffer anhand der Torrent-Prüfsummen bestätigen | [Cross-Seeding mit Qui](docs/handbuch.md#cross-seeding-mit-qui) |
| eine andere Fassung in die Bibliothek übernehmen | [Release ersetzen und Nachscan prüfen](docs/handbuch.md#release-in-sonarr-oder-radarr-ersetzen) |
| einen fehlgeschlagenen Vorgang nachvollziehen | [History](docs/handbuch.md#history) · [Fehler eingrenzen](docs/handbuch.md#fehler-eingrenzen) |
| die Oberfläche anpassen | [Orbit und Covergröße](docs/screenshots/README.md#bibliotheken) |
| den Code testen | [Lokale Tests und Paketbau](docs/handbuch.md#entwicklung-und-tests) |

Alle Aufnahmen zeigen die Oberfläche von Version 1.1.0 mit fiktiven Beispieldaten und eigens gestalteten Covern. [Zur vollständigen Galerie](docs/screenshots/README.md).

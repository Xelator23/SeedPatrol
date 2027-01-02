![SeedPatrol für Radarr, Sonarr, qBittorrent und Qui](docs/banner.png)

# SeedPatrol

Liegt ein Film zweimal auf der Festplatte oder zeigen zwei Dateinamen auf dieselben Daten? **SeedPatrol** vergleicht Filme aus Radarr und Folgen aus Sonarr mit den Dateien in qBittorrent. Du siehst pro Tracker, wo ein Hardlink fehlt, wo sich eine Inhaltsprüfung lohnt und welche Kopien du verlinken kannst.

**[Neu in 1.2.20](docs/releases/1.2.20.md)** · Die Cross-Seed-Suche in Sonarr erkennt Specials im Staffelpack auch bei getrennten Ordnern. Du siehst den vollständigen Release-Namen auf einen Blick und kannst die [Dateiprüfung](docs/screenshots/sonarr-dateipruefung.png) aufklappen.

[Funktionsübersicht](#funktionsübersicht) · [Installation](#installation) · [Erster Scan](#erster-scan) · [Automatik](#automatik) · [Instanzen](#instanzen) · [Radarr](#radarr) · [Sonarr](#sonarr) · [SeedVault](#seedvault) · [32 Screenshots](docs/screenshots/README.md) · [Handbuch](docs/handbuch.md)

## Funktionsübersicht

Beim ersten Scan bleiben deine Dateien unverändert. Für Reparaturen und Importe musst du die [Schreibfunktionen freischalten](docs/handbuch.md#hardlink-reparatur-und-torrent-import-aktivieren).

| Funktion | Was du damit machen kannst |
| --- | --- |
| **[Dateiabgleich](docs/handbuch.md#scan-und-auswertung)** | Prüfe pro Tracker, ob Bibliothek und Torrent auf dieselbe Datei zeigen. Das funktioniert auch bei unterschiedlichen Dateinamen. |
| **[Einzelscan](docs/handbuch.md#einzelnen-film-oder-eine-serie-scannen)** | Prüfe die Hardlinks eines Films oder einer ganzen Serie direkt von der Karte aus. |
| **[SHA-Prüfung](#erster-scan)** | Vergleiche gleich große Dateien per SHA-256. Prüfe gezielt einen Film, eine [Staffel oder Serie](docs/handbuch.md#sha-scan-und-hardlinks-für-serien-und-staffeln) oder die ganze Bibliothek. |
| **[Radarr](#radarr)** | Erkenne fehlende Hardlinks am Filmcover. Die Prüfdetails zeigen Dateipfade, Qualität, Video- und Audioformat. Ein Klick aufs Cover öffnet den Film in Radarr. |
| **[Sonarr](#sonarr)** | Auf dem Seriencover siehst du die Zahl der offenen Folgen. Suche Cross-Seeds für Folgen, Staffeln oder Serien und [importiere passende Torrents](docs/handbuch.md#serie-oder-staffel-importieren). |
| **[SeedVault](#seedvault)** | Gleiche qBittorrent-Kategorien und Tags mit deinen Bibliotheken ab. Vergleiche Filmfassungen und Staffelpacks und übernimm ausgewählte MKV- oder MP4-Dateien als Hardlinks. |
| **[Disc-Bestand](docs/handbuch.md#discs-erkennen)** | Durchsuche ISO-Dateien, DVDs, Blu-rays und UHD Blu-rays mit Titel und Cover. Discs bleiben von der Übernahme ausgeschlossen. |
| **[Release-Gruppen](docs/handbuch.md#nach-release-gruppe-filtern)** | In Radarr, Sonarr und SeedVault siehst du nur Gruppen mit Treffern. Die Zahl daneben berücksichtigt alle aktiven Filter. |
| **[Hardlink-Reparatur](docs/handbuch.md#hardlinks-am-einzelnen-film-herstellen)** | Ersetze bestätigte Kopien durch Hardlinks. Pfad und Dateiname bleiben erhalten. Bei der manuellen Reparatur in Radarr kannst du auch NFOs und Untertitel einbeziehen. |
| **[Release ersetzen](docs/handbuch.md#release-in-sonarr-oder-radarr-ersetzen)** | Vergleiche Qualität, Größe und Release-Gruppe, bevor du eine andere Fassung übernimmst. Danach prüft SeedPatrol nur den betroffenen Film, die Staffel oder die Serie erneut. |
| **[NFOs ergänzen](docs/handbuch.md#fehlende-nfos-aus-torrents-in-radarr-und-sonarr-verlinken)** | Verlinke fehlende NFOs unter ihrem Originalnamen beim Film oder der Folge. In Sonarr kannst du auch eine [fehlende NFO im Torrent ergänzen](docs/handbuch.md#fehlende-nfos-in-serien-torrents-ergänzen). |
| **[`.torrent`-Import](docs/handbuch.md#vorhandenen-film-mit-einer-torrent-in-qbittorrent-aufnehmen)** | Verlinke geprüfte Dateien unter den Originalnamen. Nach der Prüfung in qBittorrent startet der Torrent ab 99 %, wenn alle verlinkten Dateien vollständig sind und höchstens vorgemerkte NFOs oder Untertitel fehlen. |
| **[Cross-Seed-Suche mit Qui](docs/handbuch.md#cross-seeding-mit-qui)** | Suche auf ausgewählten Trackern nach passenden Releases. Bei Serien und Staffeln prüft SeedPatrol zuerst Staffelpacks und sucht dann gezielt nach den übrigen Folgen. |
| **[Dateiprüfung bei Cross-Seeds](docs/handbuch.md#dateiprüfung-bei-cross-seeds)** | Zeige nur bestätigte Treffer oder NFO-Konflikte an. Prüfe für jede Datei, wie viel ihres Inhalts mit dem Torrent übereinstimmt. |
| **[Film-NFO aus srrDB](docs/handbuch.md#film-nfo-aus-srrdb-ersetzen)** | SeedPatrol legt die NFO unter dem srrDB-Originalnamen neben dem Film ab, sobald der gesamte Torrent bestätigt ist und die bisherige NFO keine weiteren Hardlinks hat. |
| **[Cross-Seed-Reparatur](docs/handbuch.md#cross-seed-reparatur)** | Ergänze fehlende NFOs und externe Untertitel aus Radarr oder Sonarr im Torrent und lasse qBittorrent die betroffenen Torrents erneut prüfen. |
| **[Automatischer Import](docs/handbuch.md#bestätigte-treffer-nach-abschluss-automatisch-hinzufügen)** | Gib den Import bestätigter Treffer einmalig im Suchdialog oder für die [geplanten Suchen einer Instanz](docs/handbuch.md#auto-import-nach-geplanter-suche) frei. |
| **[Automatik](#automatik)** | Plane Scans zu einer festen Uhrzeit oder alle paar Stunden. Aktiviere Hardlink-Reparatur, Cross-Seed-Suche und optional den Auto-Import für jede Instanz einzeln. |
| **[Instanzen](#instanzen)** | Verwalte getrennte Radarr- und Sonarr-Bibliotheken für 1080p, 4K oder Anime. Wähle bei jeder SeedVault-Übernahme die Zielbibliothek. |
| **[qBittorrent-Tags](docs/handbuch.md#qbittorrent-tags-pro-instanz)** | Prüfe Tag-Änderungen für bestehende Hardlinks in der Vorschau. Lege pro Instanz Regeln für neue Importe fest oder ändere Tags nach einer vollständigen SeedVault-Übernahme. |
| **[Tracker](docs/handbuch.md#tracker-benennen-und-zusammenfassen)** | Wähle Tracker aus und blende andere aus. Gruppiere Adressen bei direkter qBittorrent-Verbindung selbst oder übernimm Namen, Symbole und Gruppen aus Qui. |
| **[History](docs/handbuch.md#history)** | Verfolge Scans, Reparaturen, Importe und Qui-Aufträge je Instanz. In den Details siehst du, warum ein Vorgang fehlgeschlagen ist und welche Schritte noch möglich sind. |
| **[Orbit und Covergröße](docs/handbuch.md#orbit-und-covergröße)** | Wähle in allen drei Ansichten zwischen fünf Covergrößen. In SeedVault kannst du zusätzlich zwischen Covern und Liste wechseln. |
| **[Settings](docs/handbuch.md#konfiguration)** | Verbinde Radarr, Sonarr und qBittorrent, richte bei Bedarf Qui ein und lege die Vorgaben für SeedVault fest. |
| **[Python und uv](docs/handbuch.md#ohne-docker-mit-pythonuv-starten)** | Starte SeedPatrol ohne Docker direkt auf einem Rechner mit Zugriff auf deine Medien und Torrents. |

## Installation

Das [Docker-Image für Linux/amd64](https://github.com/Xelator23/SeedPatrol/pkgs/container/seedpatrol) kannst du direkt über die GitHub Container Registry laden. Für Unraid und Docker Compose gilt dieselbe Adresse.

```bash
docker pull ghcr.io/xelator23/seedpatrol:latest
```

Der Tag `:latest` liefert beim nächsten Abruf die aktuelle Freigabe. Mit `:1.2.20` bleibst du bei dieser Version. Für einen bestimmten veröffentlichten Commit verwendest du `:sha-<öffentliche Commit-ID>`.

Die Python- und JavaScript-Tests laufen beim Build auf unserem eigenen Rechner. Für die öffentliche Freigabe übernehmen wir das getestete Image unverändert. Im Handbuch siehst du, wie du [das Image mit einem veröffentlichten Commit vergleichst](docs/handbuch.md#image-prüfen).

SeedPatrol braucht Zugriff auf dieselben Dateien unter denselben Pfaden wie deine Mediendienste. Wenn Radarr einen Film unter `/data/media/movies` meldet, muss SeedPatrol ihn dort ebenfalls finden. Für Hardlinks müssen Quelle und Ziel auf demselben Dateisystem liegen.

| Umgebung | So startest du |
| --- | --- |
| [Docker Compose](docs/handbuch.md#docker-compose) | Lade [compose.yaml](compose.yaml) und [.env.example](.env.example), richte die Ordner ein und starte mit `docker compose up -d`. |
| [Unraid Template](docs/handbuch.md#unraid-docker-template) | Füge den Container mit der [XML-Vorlage](docs/unraid.xml) hinzu. Das Feld **Repository** enthält bereits `ghcr.io/xelator23/seedpatrol:latest`. |
| [Python und uv](docs/handbuch.md#ohne-docker-mit-pythonuv-starten) | Starte den Checker direkt auf dem Rechner, der auf die Medien zugreifen kann. |

**Update** · Behalte die Pfade für `/config` und `/data` bei. In Unraid aktualisierst du den Container über den Docker-Tab. Bei [Docker Compose](docs/handbuch.md#docker-compose-aktualisieren) verwendest du `docker compose pull && docker compose up -d`. Öffne anschließend die Adresse deines Servers auf Port `8090`.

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

**Schreibzugriff ist standardmäßig deaktiviert.** [Reparaturen und Importe](docs/handbuch.md#hardlink-reparatur-und-torrent-import-aktivieren) erfordern zusätzlich Schreibrechte im Dateisystem. Prüfe bei manuellen Vorgängen die Vorschau.

## Automatik

Unter **Settings → Automatik** siehst du pro Instanz den Zeitplan, den Status der Cross-Seed-Suche und die Kategorie für den Auto-Import. Klappe die gewünschte Zeile auf und wähle eine feste Uhrzeit oder ein Intervall von 1 bis 168 Stunden. Die Zeitpläne laufen auch bei geschlossenem Browser.

[![Zeitpläne für Radarr, Sonarr und SeedVault mit den Ergebnissen des letzten Laufs](docs/screenshots/automation.png)](docs/screenshots/automation.png)

- **Radarr · 1080p** prüft täglich um 03:30 Uhr gleich große Dateien per SHA-256. Die freigegebene Reparatur ersetzt eindeutige Videokopien durch Hardlinks. Danach sucht Qui für die noch offenen Dateien nach Cross-Seeds. Vollständig bestätigte Treffer erhalten die Kategorie `cross-seed-link` und die Tags `1080p` und `SeedPatrol`. Die 4K-Bibliothek bleibt auf manuellen Betrieb eingestellt.
- **Sonarr · Serien** prüft alle acht Stunden die Verknüpfungen und sucht nach Cross-Seeds. Die Reparatur ist für diese Instanz aus.
- **SeedVault** gleicht um 06:00 Uhr die gewählten Quellen ab. Du entscheidest weiterhin selbst, welche Titel du übernimmst.

Die **automatische Hardlink-Reparatur** arbeitet nach deiner Freigabe ohne weitere Einzelbestätigung. Sie lässt NFOs und Untertitel unverändert. Die **geplante Cross-Seed-Suche** speichert ihre Treffer in der [History](docs/screenshots/history.png).

**Der [Auto-Import](docs/handbuch.md#auto-import-nach-geplanter-suche) ist zunächst aus.** Aktiviere für die gewünschte Instanz **Cross-Seeds suchen** und **Bestätigte Cross-Seeds automatisch hinzufügen**. Wähle eine vorhandene qBittorrent-Kategorie und bei Bedarf Tags. Klicke auf **Zeitpläne speichern**. SeedPatrol importiert erst nach einer vollständigen Suche und nur dann, wenn auch alle Begleitdateien bestätigt sind. Bei Abbruch oder einem Teilergebnis bleibt der Import für diesen Lauf aus.

Für die **Cross-Seed-Reparatur** gibt es einen [eigenen Zeitplan pro Instanz](docs/screenshots/cross-repair-settings.png). Du bestimmst, ab welchem Fortschritt SeedPatrol fehlende NFOs oder Untertitel ergänzen darf. Die Automatik ist standardmäßig ausgeschaltet.

[Zeitpläne einrichten](docs/handbuch.md#automatische-scans) · [Voraussetzungen und Sicherheitsprüfungen](docs/handbuch.md#optionale-aktionen-nach-dem-scan)

## Instanzen

Hast du eine eigene Bibliothek für 4K-Filme oder Anime? Öffne **Settings → Verbindungen**, klappe Radarr oder Sonarr auf und ergänze die Instanz mit Namen, API-Adresse, Schlüssel und Medienordner. Nach dem Speichern wählst du die Bibliothek links aus.

[![Radarr 1080p und Radarr 4K mit eigenen Filmordnern](docs/screenshots/instances.png)](docs/screenshots/instances.png)

Jede Instanz behält ihre eigene Auswertung und History. Die Auswahl in der Seitenleiste gilt für alle geöffneten SeedPatrol-Fenster. Für SeedVault legst du die [Bibliotheken für den Abgleich](docs/screenshots/seedvault-settings.png) separat fest.

[Mehrere Instanzen einrichten](docs/handbuch.md#mehrere-radarr--und-sonarr-instanzen)

## Radarr

Unter **Offene Filme** siehst du auf jedem Cover, für welchen Tracker ein Hardlink fehlt oder noch geprüft werden muss. Mit **Jetzt scannen** aktualisierst du genau diesen Film. Ein Klick auf das Cover öffnet den Film in Radarr. Unter **Prüfdetails** findest du die Dateipfade und den Grund für den angezeigten Status.

[![Radarr zeigt sechs offene Filme mit Trackerstatus, Auflösung und den jeweils verfügbaren Aktionen](docs/screenshots/dashboard.png)](docs/screenshots/dashboard.png)

Im Beispiel hat Radarr neun Filme gelistet. Zwei haben noch keine Filmdatei. Von den sieben geprüften Filmen ist einer bereits verlinkt. Die übrigen sechs erscheinen unter **Offene Filme**.

- Bei **„Echo im Eis“** ist eine Torrent-Datei gleich groß. Die [Prüfdetails](docs/screenshots/movie-details.png) zeigen, dass der Hardlink bei Tracker 2 schon besteht. Für Tracker 1 kannst du mit **SHA-Scan starten** gezielt den Inhalt prüfen.
- Bei **„Der letzte Hafen“** hat der Scan eine identische Kopie bestätigt. Über **Hardlink herstellen** prüfst du die [Vorschau für Film, NFO und Untertitel](docs/screenshots/hardlink-repair.png). Nach deiner Bestätigung ersetzt der Checker die Filmkopie durch einen Hardlink. Pfad und Dateiname in Radarr bleiben erhalten.
- Bei **„Fernlicht“** fehlt der Link. Du kannst über Qui gezielt nach einem passenden Release suchen oder eine vorhandene `.torrent` importieren. Für mehrere Filme grenzt du die Auswahl über Status, Titelsuche und [Release-Gruppe](docs/screenshots/release-filter.png) ein und klickst oben rechts auf **Cross-Seeds prüfen**.

[Hardlink reparieren](docs/handbuch.md#hardlinks-am-einzelnen-film-herstellen) · [Gefilterte Filme prüfen](docs/handbuch.md#gefilterte-treffer-mit-qui-prüfen) · [Bestätigte Treffer automatisch hinzufügen](docs/handbuch.md#bestätigte-treffer-nach-abschluss-automatisch-hinzufügen)

## Sonarr

Die Seitenleiste zeigt schon beim Laden die Zahl der Serien mit offenen Folgen aus dem letzten Scan. Im Beispiel verteilen sich zwölf offene Folgen auf fünf Serien. Bei „Echo im Eis“ sind vier Folgen der zweiten Staffel offen. **Jetzt scannen** prüft beide Staffeln der Serie. Du kannst diese Staffel oder die ganze Serie per SHA prüfen und bestätigte Kopien anschließend [gemeinsam verlinken](docs/screenshots/sonarr-repair.png).

[![Sonarr mit fünf Serien und geöffneter zweiter Staffel von Echo im Eis](docs/screenshots/sonarr.png)](docs/screenshots/sonarr.png)

Weichen die Seriennamen in Sonarr und auf dem Tracker voneinander ab? SeedPatrol sucht über Qui mit der **TVDB-ID** aus Sonarr, sofern der Indexer das unterstützt. Bei der Titelsuche berücksichtigt es auch den deutschen Namen.

Mit **Cross-Seeds prüfen** startest du die Suche für die gefilterte Auswahl. Aktiviere **Nur Staffelpacks**, wenn du dir die anschließende Suche nach Einzelfolgen sparen möchtest. Bei einem Suchlimit kannst du nach der automatischen Pause [gezielt die offenen Dateien erneut suchen](docs/handbuch.md#unvollständige-cross-seed-suchen).

| 1. Staffelpacks prüfen | 2. Verbleibende Folgen suchen |
| --- | --- |
| [![Zwei von vier Staffeln bearbeitet](docs/screenshots/sonarr-staffelsuche.png)](docs/screenshots/sonarr-staffelsuche.png) | [![Drei von neun Einzelfolgen bearbeitet](docs/screenshots/sonarr-einzelfolgen.png)](docs/screenshots/sonarr-einzelfolgen.png) |
| Pro Staffel sucht SeedPatrol zuerst nach Paketen und prüft die Dateien. | Nur für Folgen, die auf einem Tracker noch fehlen, sucht SeedPatrol dort einzeln weiter. |

Sind alle Folgen abgedeckt, entfällt der zweite Schritt. Startest du die Suche direkt an einer Folge, bleibt sie auf diese Folge beschränkt.

Öffne im Ergebnis **Staffelpacks** oder **Episoden**. Jedes Release zeigt schon eingeklappt den vollständigen Namen und den Prüfstatus. Bei einem bestätigten Pack siehst du zum Beispiel **12 Folgen + 1 Special**. In der [Dateiprüfung](docs/screenshots/sonarr-dateipruefung.png) haben reguläre Folgen, Specials und NFOs eigene Kacheln. Ein Klick zeigt Größe, Quelle und Prüfstatus. Die Nummern der NFOs folgen der Reihenfolge im Torrent.

[Sonarr einrichten](docs/handbuch.md#sonarr-einrichten) · [Automatischen Import einrichten](docs/handbuch.md#sonarr-treffer-automatisch-hinzufügen) · [NFOs ergänzen](docs/screenshots/README.md#nfos)

## SeedVault

Welche Torrents fehlen noch in Radarr oder Sonarr? Aktiviere **SeedVault** in den Settings, wähle [Kategorien oder Tags](docs/handbuch.md#kategorien-und-tags) aus und klicke auf **Abgleichen**. Über die Zahlen am oberen Rand wechselst du zwischen Torrents, Filmen, Serien, Staffeln, Episoden und Discs.

[![SeedVault mit zwei Kategorien, 14 Torrents und zwei Fassungen von Dämmerung](docs/screenshots/seedvault.png)](docs/screenshots/seedvault.png)

**Warum stehen links 7 und oben 14?** Die Seitenleiste zählt fünf offene Filme und zwei Serien. Der Bestand zählt alle 14 Torrents. Dazu gehören die zweite Fassung von „Dämmerung“ und sechs Discs, die du separat über **Disc-Bestand** erreichst.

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

- **[Fehler eingrenzen](docs/handbuch.md#fehler-eingrenzen)** – Prüfe bei fehlgeschlagenen Vorgängen die Verbindungen, Pfade und Zugriffsrechte.
- **[Oberfläche ansehen](docs/screenshots/README.md#bibliotheken)** – Die Galerie zeigt fiktive Bibliotheken und eigens gestaltete Cover.
- **[Lokal testen](docs/handbuch.md#entwicklung-und-tests)** – Hier findest du die Befehle für die Tests und den Paketbau.

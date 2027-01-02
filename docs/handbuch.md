# SeedPatrol 1.2.20 · Handbuch

[Zur Projektübersicht](../README.md) · [Screenshots](screenshots/README.md)

## Wegweiser

| Aufgabe | Anleitung |
| --- | --- |
| Installieren | [Docker Compose](#docker-compose) · [Unraid Template](#unraid-docker-template) · [Python und uv](#ohne-docker-mit-pythonuv-starten) |
| Dienste verbinden | [Settings](#konfiguration) · [Mehrere Instanzen](#mehrere-radarr--und-sonarr-instanzen) · [qBittorrent oder Qui](#torrent-verbindung-wählen) · [Tracker](#tracker-benennen-und-zusammenfassen) |
| Dateien prüfen | [Scan und Auswertung](#scan-und-auswertung) · [Release-Gruppen](#nach-release-gruppe-filtern) · [Filmcover](#medienangaben-auf-den-filmcovern) · [Serien und Staffeln](#sonarr-einrichten) |
| Scans planen | [Zeitpläne und Beispiele](#automatische-scans) · [Hardlink-Reparatur und Cross-Seed-Suche](#optionale-aktionen-nach-dem-scan) · [Auto-Import](#auto-import-nach-geplanter-suche) |
| Kategorien und Tags abgleichen | [SeedVault einrichten](#seedvault) · [Discs](#discs-erkennen) · [Auflösung und Releases](#cover-und-liste) · [Titel übernehmen](#aus-seedvault-übernehmen) |
| Dateien ändern | [Schreibfunktionen](#hardlink-reparatur-und-torrent-import-aktivieren) · [Filme](#hardlinks-am-einzelnen-film-herstellen) · [Serien](#sha-scan-und-hardlinks-für-serien-und-staffeln) · [NFOs](#fehlende-nfos-aus-torrents-in-radarr-und-sonarr-verlinken) · [Release wechseln](#release-in-sonarr-oder-radarr-ersetzen) |
| Torrents hinzufügen | [Manueller Import](#vorhandenen-film-mit-einer-torrent-in-qbittorrent-aufnehmen) · [Qui](#cross-seeding-mit-qui) · [Automatischer Import](#bestätigte-treffer-nach-abschluss-automatisch-hinzufügen) |
| Cross-Seeds prüfen | [Fehlende NFOs und Untertitel ergänzen](#cross-seed-reparatur) · [Treffer und NFO-Konflikte prüfen](#dateiprüfung-bei-cross-seeds) · [Film-NFO aus srrDB ersetzen](#film-nfo-aus-srrdb-ersetzen) |
| Betrieb | [Orbit](#orbit-und-covergröße) · [Verlauf](#history) · [Umgebungsvariablen](#unterstützte-umgebungsvariablen) · [Fehlersuche](#fehler-eingrenzen) · [Tests](#entwicklung-und-tests) |

Beginne mit einem normalen Scan. Er verändert keine Mediendateien. Für eine Reparatur oder einen Import brauchst du zusätzlich Schreibrechte und aktivierte Schreibfunktionen. Prüfe vor der Bestätigung immer die in der Vorschau aufgeführten Dateien und Zielpfade.

## Auf Unraid starten

Wähle für den Container entweder [Docker Compose](#docker-compose) oder die [Unraid-Vorlage](#unraid-docker-template). Beide verwenden das öffentliche Image für `linux/amd64` aus der GitHub Container Registry. Für den Download brauchst du keine Anmeldung.

```text
ghcr.io/xelator23/seedpatrol:latest
```

In der Compose-Datei oder im Feld **Repository** der Unraid-Vorlage wählst du den Tag hinter dem Doppelpunkt. `latest` liefert die aktuelle Freigabe, `1.2.20` eine feste Version und `sha-<vollständige öffentliche Commit-ID>` den [genauen Stand einer Freigabe](#image-prüfen). Die Versionshinweise findest du unter [GitHub-Releases](https://github.com/Xelator23/SeedPatrol/releases), die verfügbaren Tags auf der [Paketseite](https://github.com/Xelator23/SeedPatrol/pkgs/container/seedpatrol).

Der Container läuft als Benutzer `99:100` und braucht Lesezugriff auf die Medien sowie Schreibzugriff auf `/config`. Passe die Beispielpfade und die Hostnamen unter `.example` an deinen Server an.

| Dienst oder Pfad | Wert |
| --- | --- |
| Radarr | `http://radarr.example:7878` |
| Sonarr | `http://sonarr.example:8989` |
| qBittorrent | `http://qbit.example:8080` |
| Gemeinsamer Host-Pfad | `/mnt/user/data` |
| Gemeinsamer Container-Pfad | `/data` |
| Filme | `/data/media/movies` |
| Serien | `/data/media/tv` |
| Torrents | `/data/torrents` |
| Dashboard | `http://unraid.example:8090` |
| App-Daten auf Unraid | `/mnt/user/appdata/seedpatrol` |

### Docker Compose

**Neuinstallation.** Du brauchst die [Compose-Datei](../compose.yaml) und die [Beispielkonfiguration](../.env.example). Führe die Befehle in einem dauerhaft gespeicherten Ordner auf deinem Server aus. Der Block bricht ab, falls der Unterordner `seedpatrol-compose` bereits existiert. Vorhandene Installationen kannst du [direkt aktualisieren](#docker-compose-aktualisieren).

```bash
(
  set -e
  umask 077
  mkdir seedpatrol-compose
  cd seedpatrol-compose
  curl -fsSL https://raw.githubusercontent.com/Xelator23/SeedPatrol/main/compose.yaml -o compose.yaml
  curl -fsSL https://raw.githubusercontent.com/Xelator23/SeedPatrol/main/.env.example -o .env.example
  cp .env.example .env
)
```

Wechsle nach erfolgreichem Download in den neuen Ordner und öffne die Konfiguration.

```bash
cd seedpatrol-compose
nano .env
```

Prüfe in `.env` den Pfad `SEEDPATROL_APPDATA=/mnt/user/appdata/seedpatrol`, den Port und bei Bedarf den App-Login. Setze Werte mit `$` oder `#` in einfache Anführungszeichen und halte die Datei vertraulich. Liegen deine Medien außerhalb von `/mnt/user/data`, passe in `compose.yaml` den Hostpfad für `/data` an.

Lege den App-Datenordner nur bei einer Neuinstallation an. Für den Standardpfad verwendest du folgenden Befehl.

```bash
install -d -o 99 -g 100 -m 0770 /mnt/user/appdata/seedpatrol
```

Lade das Image und starte den Container.

```bash
docker compose pull && docker compose up -d
docker compose ps
```

Öffne das Dashboard, beispielsweise unter `http://unraid.example:8090`. Richte beim ersten Start unter **Settings** die Verbindungen ein, teste sie und speichere sie. Starte dann einen normalen Scan und wähle unter **Tracker** deine Tracker aus.

### Docker Compose aktualisieren

Wechsle in den bisherigen Compose-Ordner. Behalte deine `.env`, die Hostpfade für `/config` und `/data`, die Zugriffsrechte und die Portzuordnung bei. Falls deine bisherige Compose-Datei noch einen lokalen Build verwendet, setze im Dienst `linkcheck` einmalig `image: ghcr.io/xelator23/seedpatrol:latest` und entferne den zugehörigen `build`-Abschnitt sowie `pull_policy: never`. Vergleiche bei Bedarf die [aktuelle Vorlage](../compose.yaml) mit deiner Datei.

Warte das Ende laufender Vorgänge ab und führe im selben Ordner diese Befehle aus.

```bash
docker compose pull && docker compose up -d
docker compose ps
```

Bei einem fehlgeschlagenen Download bleibt der laufende Container erhalten. Wiederhole den Vorgang, sobald das Image verfügbar ist.

### Unraid-Docker-Template

1. Speichere die [XML-Vorlage](https://raw.githubusercontent.com/Xelator23/SeedPatrol/main/docs/unraid.xml) bei einer Neuinstallation als `/boot/config/plugins/dockerMan/templates-user/my-seedpatrol.xml` und wähle sie unter **Docker → Add Container** aus.
2. Prüfe das Feld **Repository**. Für laufende Updates verwendest du `ghcr.io/xelator23/seedpatrol:latest`.
3. Kontrolliere den Port und die Hostpfade für `/data` und `/config`. Der Containerbenutzer `99:100` muss im App-Datenordner schreiben können.
4. Klicke auf **Übernehmen**. Öffne anschließend die Weboberfläche und richte unter **Settings** die Verbindungen ein.

**Update.** Bearbeite bei einem Wechsel vom lokalen Image den vorhandenen Container und ändere nur das Feld **Repository** auf `ghcr.io/xelator23/seedpatrol:latest`. Behalte insbesondere die bisherigen Ordnerzuordnungen und Zugriffsrechte bei. So bleiben Einstellungen, History und SHA-Cache erhalten. Für weitere Updates prüfst du im Tab **Docker** auf Aktualisierungen und startest das Update für SeedPatrol, sobald alle laufenden Vorgänge abgeschlossen sind.

### Hardlink-Reparatur und Torrent-Import aktivieren

Die Schreibfunktionen sind anfangs ausgeschaltet. Aktiviere sie unter **Settings → Ordner & Rechte** und speichere die Änderung. Zusätzlich muss der Container auf den standardmäßig schreibgeschützten Datenordner schreiben dürfen.

- **Unraid** · Bearbeite den Container, stelle den Mount für `/data` auf **Read/Write** und übernimm die Änderung.
- **Compose** · Setze in der lokalen `.env` den Wert `DATA_ACCESS_MODE=rw` und übernimm die Änderung mit `docker compose up -d`.

Manuelle Reparaturen und Importe bestätigst du einzeln. Für die [automatische Hardlink-Reparatur](#optionale-aktionen-nach-dem-scan) gibst du die Änderungen im Zeitplan der jeweiligen Instanz frei. Die [Cross-Seed-Reparatur](#cross-seed-reparatur) hat pro Instanz einen eigenen Zeitplan. Mit **NFO laden und prüfen** erlaubst du den [Austausch der Film-NFO](#film-nfo-aus-srrdb-ersetzen) bei vollständiger Übereinstimmung. Den automatischen Import gibst du [einmalig im Suchdialog](#bestätigte-treffer-nach-abschluss-automatisch-hinzufügen) oder [für geplante Suchen einer Instanz](#auto-import-nach-geplanter-suche) frei.

Um den Schreibzugriff zu entziehen, schalte die Schreibfunktionen in den Settings aus. Docker-Mounts und Linux-Dateirechte verwaltest du separat. Bei Bedarf setzt du den Mount wieder auf **Read Only**. Die Umgebungsvariable `REPAIR_ENABLED` gilt als Ausgangswert, solange noch keine Settings gespeichert wurden.

Die Importvorbereitung erkennt auf Linux einen schreibgeschützten Ziel-Mount vor der aufwendigen Inhaltsprüfung. Vor dem Ausführen wird dies erneut geprüft. Auch bei Ordnerrechten `777` bleibt ein `ro`-Mount schreibgeschützt. Spätere Dateisystemfehler nennen den konkreten Fehlercode, beispielsweise `EROFS` für Schreibschutz oder `EXDEV` für eine Dateisystemgrenze, ohne vertrauliche Fehlertexte auszugeben.

### Icon in Unraid

Die Vorlage und Compose verwenden die [öffentliche Icon-Datei](icon.png). Bei einem bestehenden Container öffnest du **Bearbeiten → Erweiterte Ansicht → Icon URL** und trägst diese Adresse ein.

```text
https://raw.githubusercontent.com/Xelator23/SeedPatrol/main/docs/icon.png
```

Übernimm die Änderung und lade die Docker-Seite neu. Unraid kann das bisherige Icon zwischenspeichern. Das Browser-Icon ist zusätzlich über `/icon.png` auf der laufenden SeedPatrol-Installation erreichbar.

## Ohne Docker mit Python/uv starten

[Installiere uv](https://docs.astral.sh/uv/getting-started/installation/) und starte den Checker aus dem Projektordner.

```bash
git clone https://github.com/Xelator23/SeedPatrol.git
cd SeedPatrol
uv sync --locked
uv run --locked seedpatrol
```

Danach `http://localhost:8090` öffnen und **Settings** ausfüllen. `uv` stellt Python 3.12 und die im `uv.lock` festgehaltenen Abhängigkeiten bereit. Der Start über `uv run --locked python -m linkcheck` ist ebenfalls möglich.

Optional sind Bind-Adresse, Port und Datenverzeichnis für die Anwendung wählbar:

```bash
uv run --locked seedpatrol --host localhost --port 8090 --config-dir ./config
```

Ohne `--config-dir` oder `CONFIG_DIR` verwendet SeedPatrol die bisherigen Speicherorte. Unter Linux sind das `$XDG_CONFIG_HOME/xelavie-link-check` oder `~/.config/xelavie-link-check`, unter Windows `%LOCALAPPDATA%/Xelavie Link Check`. Docker verwendet `/config`. Der bisherige Befehl `xelavie-link-check` bleibt als Alias verfügbar.

Stoppe vor einem Update den laufenden Prozess und sichere den Konfigurationsordner. Aktualisiere den Checkout mit `git pull --ff-only`, führe `uv sync --locked` aus und starte SeedPatrol mit den bisherigen Optionen neu.

SeedPatrol muss unter den Pfaden auf die Dateien zugreifen können, die Radarr, Sonarr und qBittorrent melden. Für Docker-Dienste mit `/data/...`-Pfaden braucht auch der native Prozess einen entsprechend eingebundenen `/data`-Pfad. Der normale Scan liest nur. Bestätigte Reparaturen und Importe benötigen zusätzlich Schreibrechte und ein gemeinsames Dateisystem.

In einer Python-3.12+-Umgebung kannst du das Paket auch mit `python -m pip install .` installieren und danach `seedpatrol` starten. Mit `uv build` erstellst du ein Wheel und ein Quellpaket.

## Konfiguration

Die [Settings](screenshots/settings.png) haben vier Bereiche.

| Bereich | Was du hier einstellst |
| --- | --- |
| **Verbindungen** | Radarr, Sonarr, qBittorrent und Qui. Klappe einen Dienst auf, um seine Verbindungen einzurichten. |
| **Ordner & Rechte** | Gemeinsamer Datenordner, Film- und Serienordner der gerade gewählten Instanzen, Torrentpfad und Schreibfunktionen. |
| **SeedVault** | Quellkategorien, Tags, Instanzen für den Abgleich, Regeln für die Übernahme und Vorlagen. Übernimm Änderungen mit **SeedVault speichern**. |
| **[Automatik](#automatische-scans)** | Zeitzone, Zeitpläne pro Instanz und SeedVault-Abgleich. Für Radarr und Sonarr kannst du zusätzlich Hardlink-Reparatur, Cross-Seed-Suche und Auto-Import einrichten. Die [Cross-Seed-Reparatur](#cross-seed-reparatur) läuft unabhängig vom Scan. |

**Verbindungen testen** prüft die eingetragenen Verbindungen einschließlich der zusätzlichen Instanzen. **Qui prüfen & Instanzen laden** liest die verfügbaren qBittorrent-Instanzen. Beide verwenden den Entwurf. Erst **Speichern** übernimmt Verbindungen und Ordner gemeinsam, ohne Neustart. Ein leeres Schlüsselfeld behält den gespeicherten Wert bei. Bei einer neuen API-Adresse gibst du den Schlüssel erneut ein. SeedPatrol sendet gespeicherte Zugangsdaten nicht an den Browser zurück.

Umgebungsvariablen dienen als Ausgangswerte. Nach dem Speichern haben die Werte aus den Settings Vorrang. Während laufender Scans, Reparaturen und Importe sind Änderungen an Verbindungen und Ordnern gesperrt. Zeitpläne kannst du weiterhin ausschalten. Ändert sich eine Verbindung, ein Schlüssel oder ein Medienpfad, musst du die betroffene Bibliothek erneut scannen. Änderungen an gemeinsam verwendeten Pfaden oder der Torrent-Verbindung können mehrere Instanzen betreffen.

SeedPatrol speichert die Zugangsdaten lokal in SQLite. Schütze den Konfigurationsordner und seine Sicherungen vor unbefugtem Zugriff. Port, App-Login, Konfigurationsordner und Docker-Mounts legst du außerhalb der Settings fest.

## Mehrere Radarr- und Sonarr-Instanzen

Wenn du pro Dienst nur eine Verbindung verwendest, bleibt die Navigation unverändert. Für getrennte Bibliotheken kannst du unter [Settings → Verbindungen](screenshots/instances.png) weitere Instanzen hinterlegen.

1. Klappe **Radarr** oder **Sonarr** auf. Gib der bisherigen Verbindung einen Namen, etwa **1080p** oder **Serien**.
2. Wähle **+ Radarr-Instanz hinzufügen** oder **+ Sonarr-Instanz hinzufügen**. Vergib einen innerhalb des Dienstes eindeutigen Namen. Trage die aus SeedPatrol erreichbare API-Adresse, den API-Key und den Medienordner ein. Eine abweichende Browseradresse kannst du für Film- oder Serienlinks hinterlegen.
3. Klicke auf **Verbindungen testen** und anschließend auf **Speichern**.
4. Wähle die neue Instanz links unter dem jeweiligen Dienst und starte dort den ersten Scan. Der Seitenkopf zeigt den Namen der gewählten Bibliothek.

| Dienst | Instanz | Beispiel für den Medienordner |
| --- | --- | --- |
| Radarr | 1080p | `/data/media/movies` |
| Radarr | 4K | `/data/media/movies-4k` |
| Sonarr | Serien | `/data/media/tv` |
| Sonarr | Anime | `/data/media/anime` |

Die Medienordner müssen innerhalb desselben Datenpfads liegen. Halte die Serienordner von den Filmordnern und vom Torrent-Ordner getrennt. Jede Instanz erhält ihre eigene Auswertung. Bei einem Wechsel bleibt der letzte Scan der bisherigen Instanz erhalten. Die Torrent-Verbindung und die Tracker-Auswahl teilen sich die Bibliotheken.

**Die Auswahl links gilt für alle geöffneten SeedPatrol-Fenster.** Du kannst Radarr und Sonarr unabhängig voneinander wechseln. Warte dafür das Ende laufender Vorgänge ab und kläre offene Importe der betroffenen Instanz. Lade ältere Browserfenster bei einer entsprechenden Meldung neu. Um eine aktive Instanz zu entfernen, wähle zuerst eine andere aus. Klicke anschließend unter **Settings → Verbindungen** bei der bisherigen Instanz auf **Entfernen** und speichere die Änderung.

[SeedVault](#seedvault) verwendet eigene Vorgaben für den Abgleich. Bei der [Übernahme](#aus-seedvault-übernehmen) kannst du ein abweichendes Ziel auswählen.

### History

Die [History](screenshots/history.png) zeigt die Vorgänge der links ausgewählten Radarr- und Sonarr-Instanzen. Bei einer SeedVault-Übernahme gehört der Eintrag zur tatsächlichen Zielinstanz. Wenn du beispielsweise einen Film in **Radarr → 4K** übernommen hast, wähle links **4K**, um seinen Eintrag zu sehen. Bei einem Update bleiben bisherige Einträge den ursprünglichen Instanzen zugeordnet.

Filtere nach Bibliothek und Vorgangstyp. Die Details zeigen den Status, verfügbare Fehlergründe und je nach Vorgang weitere Aktionen. Importfähige Kandidaten der letzten manuell gestarteten Suche kannst du direkt im zugehörigen Eintrag prüfen. Geplante Vorgänge erkennst du am Zusatz **Automatik**. Hier siehst du auch die Ergebnisse der geplanten Suchen und Importe.

Du kannst einzelne Einträge oder den Verlauf der ausgewählten Instanzen nach Bestätigung löschen. Mediendateien, SHA-Cache, Scanergebnisse und Wiederherstellungsjournale bleiben erhalten. SeedPatrol speichert insgesamt bis zu 1.000 Verlaufseinträge.

### Unterstützte Umgebungsvariablen

| Variable | Bedeutung / Standard |
| --- | --- |
| `RADARR_URL` | Aus dem Container erreichbare Radarr-API-Adresse |
| `RADARR_PUBLIC_URL` | Radarr-Adresse für anklickbare Filmcover |
| `RADARR_API_KEY` | Lokaler Radarr-API-Key |
| `SONARR_URL` | Optionale Sonarr-API-Adresse, z. B. `http://sonarr:8989` |
| `SONARR_PUBLIC_URL` | Abweichende Browseradresse für Serienlinks, sonst wird `SONARR_URL` verwendet |
| `SONARR_API_KEY` | Lokaler Sonarr-API-Key |
| `TORRENT_BACKEND` | `qbit` (Standard) für direkte qBittorrent-Verbindung oder `qui` für die native Qui-API; nach dem Speichern hat Settings Vorrang |
| `QBIT_URL` | qBittorrent-WebUI-Adresse; nur bei `TORRENT_BACKEND=qbit` benötigt |
| `QBIT_USERNAME`, `QBIT_PASSWORD` | Direkter qBittorrent-WebUI-Zugang; bei Qui nicht verwendet |
| `QUI_URL`, `QUI_API_KEY` | Zugang zu Qui; für `TORRENT_BACKEND=qui` benötigt, bei direktem qBittorrent optional für Cross-Seed |
| `QUI_INSTANCE_ID` | ID der Zielinstanz in Qui, beispielsweise `1`; für Qui-Torrentzugriff und Qui Cross-Seed benötigt, in Settings auswählbar |
| `DATA_ROOT` | Gemeinsamer Daten-Mount, `/data` |
| `DATA_ACCESS_MODE` | Nur Compose: Zugriffsmodus des Daten-Mounts, standardmäßig `ro`; für Reparaturen und Importe `rw` |
| `REPAIR_ENABLED` | Erlaubt Hardlink-Reparaturen und Torrent-Importe bei beschreibbarem Daten-Mount. Standardwert ist `false`. Automatische Reparaturen und geplante Importe musst du zusätzlich im jeweiligen Zeitplan freigeben. |
| `MOVIE_ROOT` | Filmverzeichnis, `/data/media/movies` |
| `SERIES_ROOT` | Serienverzeichnis, standardmäßig `media/series` unter `DATA_ROOT` |
| `TORRENT_ROOT` | Torrent-Verzeichnis, `/data/torrents` |
| `CONFIG_DIR` | Beschreibbarer App-Datenordner für SQLite, Cache, Reparatur- und Importjournale; Docker: `/config`, nativ: Benutzerverzeichnis |
| `PORT` | HTTP-Port, `8090`; Compose verwendet denselben Host-Port |
| `SEEDPATROL_APPDATA` | Hostpfad für `/config` bei Compose. Für Neuinstallationen gilt `/mnt/user/appdata/seedpatrol`. Bei einem Update verwendest du den bisherigen Ordner weiter. |
| `REQUEST_TIMEOUT` | Zeitlimit für externe API-Anfragen in Sekunden, `30` |
| `APP_USERNAME` | Benutzername für den optionalen App-Login, `linkcheck` |
| `APP_PASSWORD` | Leer: kein App-Login; gesetzt: HTTP Basic Auth |
| `LOG_LEVEL` | Protokollstufe, `INFO` |

Der App-Login sollte gesetzt werden, wenn weitere Personen Zugriff auf das Netzwerk haben. Für Zugriff außerhalb des eigenen Netzes einen authentifizierten HTTPS-Zugang oder VPN verwenden. `/healthz` bleibt als einfacher Erreichbarkeitscheck ohne Anmeldung zugänglich und testet nicht die Verbindung zu Radarr oder qBittorrent.

Die eingebundenen Medien sind standardmäßig nur lesbar (`/mnt/user/data:/data:ro`). Dann sind ausschließlich `/config` und das temporäre `/tmp` beschreibbar. Für ausdrücklich aktivierte Reparaturen und Importe wird zusätzlich `/data` mit Schreibzugriff eingebunden; das Root-Dateisystem des Containers bleibt schreibgeschützt. SQLite speichert Einstellungen, Tracker-Auswahl, ausgeblendete Tracker und Hash-Ergebnisse im Konfigurationsordner. Zum Sichern den Container anhalten und den gesamten App-Konfigurationsordner einschließlich vorhandener Reparatur- und Importjournale sichern.

## Torrent-Verbindung wählen

Unter **Settings → Verbindungen** wählst du bei **Torrents** die Zugriffsart.

| Verbindung | Einrichtung | Verfügbare Funktionen |
| --- | --- | --- |
| **qBittorrent direkt** · Standard | WebUI-Adresse und gegebenenfalls Benutzername/Passwort | Bibliotheks- und SHA-Scan, bestätigte Hardlink-Reparatur und manueller `.torrent`-Import. Qui Cross-Seed kann zusätzlich eingerichtet werden. |
| **Qui** | Qui-URL, API-Key und eine ausdrücklich gewählte qBittorrent-Instanz | Bibliotheks- und SHA-Scan, bestätigte Hardlink-Reparatur, manueller `.torrent`-Import und Qui Cross-Seed. |

Unter **Settings → Verbindungen → Qui** verwendest du denselben Zugang für Torrents und Cross-Seed. **Qui prüfen & Instanzen laden** liest die Instanzen und Verzeichnisse mit dem aktuellen Entwurf. Wähle die passende Instanz, klicke auf **Speichern** und starte einen normalen Scan. Radarr, Qui und Checker müssen die Medien unter denselben Dateipfaden sehen.

Der reine Torrent-Zugriff benötigt einen Qui-API-Key mit **Instances → Read**, **Torrents → Read** und **Settings → Read**. `Settings → Read` umfasst auch die Tracker-Anpassungen; eine weitere Berechtigung für Symbole ist nicht erforderlich. Für die gezielte Cross-Seed-Suche zusätzlich **Indexer → Read** vergeben. Für übernehmbare Suchtreffer muss Qui Downloadreferenzen an diesen Key ausgeben dürfen; in 1.37.0 setzt dies **Torrents → Write** voraus. Die frühere Ordnersuche benötigt weiterhin `Dir Scan → Read/Run`, wenn alte Aufträge überwacht oder fortgesetzt werden. [Qui-Routen und Berechtigungen](https://github.com/autobrr/qui/blob/v1.37.0/internal/api/server.go#L612)

Bei Auswahl von Qui werden die direkten qBittorrent-Zugangsfelder ausgeblendet und nicht mitgespeichert. Bereits gespeicherte Direktzugänge bleiben für einen späteren Rückwechsel erhalten. Der Verbindungstest zeigt ausdrücklich an, ob er **Qui** oder **qBittorrent** geprüft hat. Es gibt keinen automatischen Rückfall auf die jeweils andere Verbindung.

### Tracker aus Qui

Ein normaler Scan synchronisiert die Tracker-Namen, Symbole und zusammengehörigen Adressen aus Qui. **Qui-Tracker aktualisieren** auf der Tracker-Seite lädt diese Angaben gesondert neu; den Dateiabgleich aktualisiert anschließend ein normaler Scan. Im Qui-Modus sind Namen und Gruppen im Checker schreibgeschützt. Änderungen daran erfolgen in Qui. Die Checkboxauswahl sowie **Ausblenden** und **Wiederherstellen** bleiben lokale Checker-Einstellungen und verändern Qui nicht.

Qui-Katalog, Auswahl und ausgeblendete Tracker werden pro **Qui-URL und Instanz-ID** getrennt gespeichert. Der API-Key gehört nicht zu diesem Bereich. Ein Wechsel der Qui-Instanz vermischt ihre Auswahl daher nicht mit einer anderen Instanz. Der direkte qBittorrent-Modus behält den bisherigen lokalen Katalog und seine Auswahl; dort gibt es keine zusätzliche Trennung pro qBittorrent-URL.

Der Browser lädt Symbole ausschließlich über den Icon-Proxy des Checkers. Dieser liest sie aus Qui und speichert sie zwischen; weder Browser noch Checker rufen dafür Tracker-Websites oder beliebige externe Icon-Adressen ab. Fehlt ein Symbol oder kann es nicht geladen werden, erscheint ein lokales Ersatzsymbol.

## Tracker benennen und zusammenfassen

Auf der kompakten Seite **Tracker** lässt sich jeder Tracker umbenennen. Die zugehörigen Adressen sind aufklappbar. Dort können mehrere Adressen, zum Beispiel die IPv4- und IPv6-Adressen desselben Trackers, zu einem gemeinsamen Eintrag zusammengefasst werden: Ziel-Tracker wählen, die weiteren Einträge markieren und **Zusammenfassen** ausführen. Die Zuordnung wird dauerhaft gespeichert und bleibt auch nach neuen Scans erhalten.

Ein Hardlink über eine der zugehörigen Adressen reicht für den gemeinsamen Tracker aus. Die Filter „mindestens einer“ und „alle“ beziehen sich anschließend auf diese gemeinsamen Einträge. Torrent-Zähler zählen denselben Torrent innerhalb einer Gruppe nur einmal. Bei einer älteren gespeicherten Auswertung ohne diese Zähldaten wird die Anzahl erst nach einem normalen Scan angezeigt.

Mit **Adressen trennen** lässt sich eine Gruppe wieder auflösen. Der bisherige Ziel-Eintrag behält seine Auswahl; die anderen Adressen können danach einzeln ausgewählt werden. Ausblenden und Wiederherstellen gelten für die gesamte Gruppe. Während eines Scans sind Änderungen an Tracker-Namen und Gruppen gesperrt.

## Scan und Auswertung

Starte zuerst einen normalen Scan und wähle auf der Seite **Tracker** die relevanten Tracker aus. **Radarr** zeigt Filme ohne bestätigte Verbindung zur Auswahl. Der Statusfilter unterscheidet fehlende Verbindungen, **SHA-Scan nötig**, **SHA-Kopie** und **Unklar**; die Titelsuche gilt zusätzlich. **SHA-Tiefenscan** prüft die gesamte ausgewählte Bibliothek unabhängig vom sichtbaren Filter, der SHA-Button am Film nur diesen Film.

Für die Cover gibt es fünf Größen, nämlich **Klein (120 px)**, **Kompakt (170 px)**, **Standard (200 px)**, **Groß (250 px)** und **Sehr groß (320 px)**. Dies sind die Mindestbreiten im flexiblen Raster. Die Auswahl wird im Browser gespeichert; bestehende Einstellungen bleiben erhalten.

- Torrent- und Tracker-Metadaten werden über die gewählte Verbindung gelesen: direkt aus qBittorrent oder über die native Qui-API. Auch pausierte Torrents gehören zum Abgleich. Ein Tracker-Fehler verändert die Dateiidentität nicht.
- Die Auswahl unterstützt „mindestens einen“ oder „alle ausgewählten Tracker“. Ausgeblendete Tracker und Einstellungen werden gespeichert.
- Der schnelle Scan prüft die Dateisystem-Identität. Unterschiedliche Datei- oder Ordnernamen stören diesen Nachweis nicht.
- Radarr-Einträge ohne hinterlegte Filmdatei werden ausgelassen und erscheinen auch nicht unter „Unklar“. Die Auswertung nennt die Anzahl ausgelassener Einträge. Meldet Radarr dagegen eine Filmdatei, die der Scanner nicht erreichen oder prüfen kann, bleibt der Film unter „Unklar“. Der Abgleich ist nicht auf die Endung `.mkv` beschränkt.
- Der optionale SHA-256-Tiefenscan prüft offene Kandidaten gleicher Größe auf identischen Dateiinhalt. Der Status **SHA-Kopie** bedeutet, dass zwei getrennte Dateien denselben Inhalt haben. Das vollständige Lesen großer Dateien verursacht zusätzliche Laufwerkslast; Ergebnisse werden zwischengespeichert.
- **SHA-Scan nötig** markiert solche noch ungeprüften Kandidaten orange. Über den SHA-Button am Film lässt sich gezielt nur dieser Film prüfen. Der Scanner liest dessen Filmdatei und passende gleich große Torrent-Dateien; andere Filmdateien werden nicht geprüft oder gehasht. Zur Zuordnung werden weiterhin die Torrent- und Tracker-Metadaten über die gewählte Verbindung gelesen.
- Die Einzelprüfung aktualisiert nur den gewählten Film in der gespeicherten Auswertung. Ergebnisse anderer Filme und der Zeitpunkt des letzten vollständigen Scans bleiben erhalten. Es läuft immer nur ein Scan, Reparaturvorgang oder Torrent-Import gleichzeitig; eine Einzelprüfung lässt sich über den vorhandenen Fortschrittsbereich abbrechen. Bei Abbruch oder einem fehlgeschlagenen Scan bleibt das vorherige Ergebnis erhalten.
- Nicht erreichbare Dateien oder fehlgeschlagene API-Abfragen ergeben einen ungeklärten Status. Sie werden nicht als bestätigter fehlender Hardlink ausgegeben.
- Der Scan prüft vorhandene lokale Torrents. Die gesonderte Cross-Seed-Suche fragt über Qui die ausgewählten Indexer ab. Den Import gibst du für einen Treffer, eine manuell gestartete Suche oder einen [Zeitplan](#auto-import-nach-geplanter-suche) frei. SeedPatrol fügt den Torrent gestoppt hinzu. Nach der Prüfung startet er ab 99 %, wenn alle verlinkten Dateien vollständig sind und höchstens vorgemerkte NFOs oder Untertitel fehlen. Bei geplanten Importen müssen auch diese Dateien vollständig vorliegen.

## Einzelnen Film oder eine Serie scannen

Klicke auf der Film- oder Serienkarte auf **Jetzt scannen**. SeedPatrol fragt den ausgewählten Titel in der aktiven Instanz neu ab und prüft seine Hardlinks. Bei Sonarr umfasst der Scan alle Staffeln einschließlich Specials, auch wenn gerade ein Filter aktiv ist. Neu hinzugekommene Episoden werden berücksichtigt.

Der Einzelscan aktualisiert nur diesen Titel. Den Zeitpunkt siehst du in den Prüfdetails. Die übrigen Ergebnisse und das Datum des letzten Bibliotheksscans bleiben erhalten. Frühere SHA-Ergebnisse für den Titel werden durch die aktuelle normale Prüfung ersetzt. Für einen Inhaltsvergleich kannst du den **SHA-Scan** separat starten.

## Automatische Scans

Unter **Settings → Automatik** kannst du für jede Radarr- und Sonarr-Instanz einen eigenen Zeitplan einrichten. Die Übersicht zeigt je Instanz den Zeitplan, den Status der Cross-Seed-Suche und das Ziel für den Auto-Import. Für SeedVault gibt es einen gemeinsamen Abgleich. Alle Zeitpläne und Zusatzaktionen sind zunächst ausgeschaltet. Solange SeedPatrol läuft, darf der Browser geschlossen bleiben.

1. Starte einmal einen [normalen Scan](#scan-und-auswertung) und wähle unter **Tracker** die gewünschten Tracker aus. Die Auswahl gilt für alle Bibliotheken.
2. Öffne **Settings → Automatik**. Prüfe die **Zeitzone für alle Zeitpläne**. SeedPatrol schlägt die Zeitzone deines Browsers vor, etwa `Europe/Berlin`.
3. Klappe die gewünschte Instanz auf und schalte **Zeitplan aktiv** ein. Wähle unter **Prüfung** zwischen **Normaler Scan** und **SHA-Tiefenscan**. Für SeedVault verwendet der Abgleich die dort gespeicherten Quellen und Zielinstanzen.
4. Wähle unter **Rhythmus** entweder **Täglich** mit einer Uhrzeit oder **Intervall** mit 1 bis 168 ganzen Stunden. Ein neues Intervall beginnt beim Speichern.
5. Wähle bei Bedarf die [Aktionen nach dem Scan](#optionale-aktionen-nach-dem-scan) und klicke auf **Zeitpläne speichern**. In der aufgeklappten Zeile siehst du den nächsten Start und das Ergebnis des letzten Laufs.

[![Beispiel mit getrennten Zeitplänen für Radarr, Sonarr und SeedVault](screenshots/automation.png)](screenshots/automation.png)

| Beispiel | Wann läuft die Prüfung? | Was passiert dabei? |
| --- | --- | --- |
| Radarr · 1080p | Täglich um 03:30 Uhr | Nach dem SHA-Tiefenscan repariert SeedPatrol eindeutige Kopien und sucht über Qui nach Cross-Seeds. Vollständig bestätigte Treffer landen in `cross-seed-link` mit den Tags `1080p` und `SeedPatrol`. |
| Radarr · 4K | Ausgeschaltet | Du startest die Prüfung bei Bedarf von Hand. |
| Sonarr | Alle 8 Stunden | Nach dem normalen Scan sucht Qui nach Cross-Seeds. Die automatische Reparatur bleibt aus. |
| SeedVault | Täglich um 06:00 Uhr | SeedPatrol gleicht die gewählten Kategorien und Tags ab. Übernahmen startest du weiterhin selbst. |

Der Zeitplan gilt auch dann für **Radarr · 1080p**, wenn du links gerade **4K** geöffnet hast. Um die Ergebnisse einzusehen, wähle die geprüfte Instanz und öffne die [History](#history).

Gleichzeitig fällige Prüfungen laufen nacheinander. Nach einer Pause holt SeedPatrol pro Zeitplan höchstens einen verpassten Termin nach. Bei einer offenen Übernahmevorschau wartet der SeedVault-Abgleich. Tägliche Termine richten sich nach der gewählten Ortszeit. Bei der Zeitumstellung im Frühjahr rückt eine übersprungene Uhrzeit um die Zeitdifferenz vor. Im Herbst zählt das erste Auftreten der Uhrzeit.

### Optionale Aktionen nach dem Scan

Du kannst **Hardlinks reparieren** und **Cross-Seeds suchen** unabhängig voneinander einschalten. Sie starten nur nach einem vollständigen geplanten Scan der jeweiligen Radarr- oder Sonarr-Instanz. Manuelle Scans, abgebrochene oder unvollständige Prüfungen und SeedVault-Abgleiche lösen keine dieser Aktionen aus.

**Hardlink-Reparatur.** Mit **Hardlinks reparieren** und **Zeitpläne speichern** erlaubst du wiederkehrende Reparaturen ohne Einzelbestätigung. Dafür brauchst du [aktivierte Schreibfunktionen](#hardlink-reparatur-und-torrent-import-aktivieren), Schreibzugriff und ein gemeinsames Dateisystem für Quelle und Ziel. Ein normaler Scan nutzt vorhandene SHA-Nachweise für unveränderte Dateien. Wähle den SHA-Tiefenscan, wenn SeedPatrol neue Kopien erkennen soll.

SeedPatrol prüft Quelle, Ziel und Inhalt vor dem Austausch erneut. Nur wenn die Zuordnung eindeutig ist und der Dateiinhalt übereinstimmt, ersetzt SeedPatrol die Videokopie in der Bibliothek durch einen Hardlink zur Torrent-Datei. Der Pfad in Radarr oder Sonarr bleibt gleich. Bereits verknüpfte Dateien, NFOs und Untertitel bleiben unverändert.

**Cross-Seed-Suche.** Richte zuerst [Qui](#cross-seeding-mit-qui) ein und ordne unter **Tracker** jeder ausgewählten Trackergruppe mindestens einen Such-Indexer zu. Sind beide Aktionen eingeschaltet, prüft die Suche nach der Reparatur die noch offenen Dateien. Sie berücksichtigt die Tracker-Auswahl und die Einstellung für fehlende Links. Die Titelsuche und der Filter für Release-Gruppen in der geöffneten Ansicht haben darauf keinen Einfluss.

Ohne Auto-Import findest du die geprüften Treffer in der **History**. Die Suche fügt dann keine Torrents hinzu und ändert weder Kategorien noch Tags. Für einen einzelnen Import kannst du die Suche am gewünschten Titel von Hand starten und die [Importmöglichkeiten](#kandidaten-prüfen-und-importieren) prüfen.

**Pausieren.** Schalte die Aktion oder den ganzen Zeitplan aus und speichere die Änderung. Ein laufender Scan kann fertig werden. SeedPatrol überspringt die ausgeschalteten Aktionen. Schaltest du die automatische Suche oder den Zeitplan während des Laufs aus, erhält sie ein Abbruchsignal. Bereits abgeschlossene Reparaturen bleiben erhalten.

### Auto-Import nach geplanter Suche

Der Auto-Import ist auch bei bestehenden Zeitplänen nach dem Update ausgeschaltet. Du kannst ihn für jede Radarr- oder Sonarr-Instanz einzeln freigeben. Dann fügt SeedPatrol bestätigte Treffer nach jeder vollständigen Suche ohne weitere Rückfrage in qBittorrent hinzu.

1. Aktiviere die [Schreibfunktionen](#hardlink-reparatur-und-torrent-import-aktivieren). Medienordner und Torrent-Ziel müssen auf demselben schreibbaren Dateisystem liegen. Richte [Qui](#cross-seeding-mit-qui) ein und ordne jedem ausgewählten Tracker einen Such-Indexer zu.
2. Klappe unter **Settings → Automatik** die gewünschte Instanz auf. Schalte **Zeitplan aktiv**, **Cross-Seeds suchen** und **Bestätigte Cross-Seeds automatisch hinzufügen** ein.
3. Wähle eine vorhandene **qBittorrent-Kategorie**. Der Zielpfad kommt aus der Kategorie. Ist ihr Pfad leer, kann SeedPatrol in Qui den Basisordner mit **By Tracker** verwenden. Ohne eindeutigen Zielpfad überspringt SeedPatrol den Treffer.
4. Wähle bei Bedarf vorhandene **qBittorrent-Tags**. Die [Regeln der Instanz](#qbittorrent-tags-pro-instanz) legen fest, welche Tags immer hinzukommen und welche ausgeschlossen sind. Mit **Kategorien und Tags neu laden** aktualisierst du die Auswahl.
5. Klicke auf **Zeitpläne speichern**. In der Übersicht siehst du die gewählte Kategorie unter **Auto-Import**.

**Wann entfällt der Import?** Bei Abbruch, einem Teilergebnis oder einem anhaltenden Qui-Suchlimit überspringt SeedPatrol den Import für den gesamten Lauf. Das gilt auch bei offenen Import- oder Reparaturplänen. Nach einer vollständigen Suche kommen nur Treffer infrage, bei denen alle Begleitdateien bestätigt sind. Fehlt etwa eine NFO, überspringt SeedPatrol diesen Treffer selbst dann, wenn alle Videos passen.

Vor jedem Import prüft SeedPatrol die Dateien, die Torrent-Verbindung, Kategorie, Tags und Zielpfad erneut. Erst dann legt SeedPatrol Hardlinks an und fügt den Torrent in qBittorrent hinzu. In Sonarr haben [bestätigte Staffelpacks Vorrang](#sonarr-treffer-automatisch-hinzufügen). Danach folgen noch fehlende Einzelfolgen pro Tracker. In der **History** der Instanz siehst du die Ergebnisse.

**Wie pausiere ich den Import?** Schalte nur **Bestätigte Cross-Seeds automatisch hinzufügen** aus und speichere. Die Suche läuft weiter. Änderst du Kategorie oder Tags im Zeitplan, gilt die neue Auswahl erst ab dem nächsten geplanten Scan. Nach einem Wechsel der Torrent-Verbindung musst du den Auto-Import für die neue Verbindung erneut freigeben. [Manuell gestartete Suchen](#bestätigte-treffer-nach-abschluss-automatisch-hinzufügen) behalten ihre eigene, einmalige Freigabe.

## Cross-Seed-Reparatur

Fehlt bei einem fast vollständigen Torrent die NFO oder ein externer Untertitel, kann SeedPatrol die passende Datei aus der Mediathek ergänzen. Das funktioniert auch bei umbenannten Dateien und bei Untertiteln im Ordner `Subs`.

1. Wähle die gewünschten Tracker und die Radarr- oder Sonarr-Instanz. Öffne **Cross-Seed-Reparatur** und klicke auf **Jetzt prüfen**. Die Vorschau zeigt dir die Quelldateien, die geplanten Zielpfade und mögliche Hindernisse.
2. Kontrolliere die Treffer. Mit **Verlinken & neu prüfen** erstellst du die Hardlinks unter den im Torrent hinterlegten Namen. Die Vorschau ist 15 Minuten gültig. Für die Reparatur brauchst du aktivierte Schreibfunktionen und Schreibzugriff auf die Zielordner.
3. SeedPatrol hält betroffene laufende Torrents an und lässt qBittorrent die Daten erneut prüfen. Erst nach bestätigten 100 % startet SeedPatrol zuvor laufende Torrents wieder. Pausierte Torrents bleiben pausiert. Prüfe bei einem Fehler die Hinweise und den Status in qBittorrent.

Unter **Settings → Automatik → Cross-Seed-Reparatur** stellst du für jede Instanz den Mindestfortschritt (90 bis 99,9 %), die Dateitypen und das Intervall (1 bis 168 Stunden) ein. Die Vorgaben sind **99,7 %**, **NFOs** und **6 Stunden**. Untertitel und Automatik sind zunächst aus. Unterstützt werden `.srt`, `.ass`, `.ssa`, `.sub`, `.idx`, `.sup` und `.vtt`. Speichere die Einstellungen auch für die manuelle Prüfung. Mit **Automatisch reparieren** erlaubst du Reparaturen ohne Einzelbestätigung. Dieser Zeitplan läuft unabhängig von den Bibliotheksscans. Die Ergebnisse stehen in der **History** der jeweiligen Instanz.

Der Fortschritt grenzt die Suche ein. SeedPatrol prüft unvollständige Torrents der ausgewählten Tracker unabhängig von Kategorie und Tags. Das Video muss bereits per Hardlink mit der Mediathek verbunden sein. Die Zuordnung muss eindeutig sein und die betroffenen Datenblöcke müssen den Prüfsummen aus dem Torrent-Export entsprechen. Vorhandene Dateien und Teildateien bleiben unverändert. Fehlen weitere Daten, ist der Speicherort unklar oder lässt sich der Inhalt nicht bestätigen, überspringt SeedPatrol den Torrent.

## Nach Release-Gruppe filtern

Über **Alle Release-Gruppen** kannst du in Radarr, Sonarr und SeedVault eine Gruppe auswählen. Die Zahl in Klammern gibt an, wie viele Treffer du mit dieser Gruppe und deinen übrigen Filtern sehen würdest. Gruppen ohne Treffer verschwinden. Fällt die gewählte Gruppe weg, springt die Auswahl auf **Alle Release-Gruppen** zurück. **Unbekannt** zeigt Dateien ohne erkennbare Gruppe.

Radarr zählt Filme und Sonarr zählt Serien. SeedVault zählt die sichtbaren Karten oder Listenzeilen der jeweiligen Ansicht. Eine Serie mit Folgen aus zwei Gruppen zählt bei beiden Gruppen jeweils einmal, in der Gesamtzahl ebenfalls nur einmal. Die Bestandszahlen bleiben beim Filtern gleich.

- **Radarr und Sonarr** verwenden die Gruppe aus dem letzten Scan. Fehlt diese Angabe, prüft SeedPatrol den Dateinamen. Ein normaler Scan ergänzt die Angaben der jeweiligen Instanz. Bei gemischten Staffeln zeigt Sonarr nur die passenden Folgen. Die Cross-Seed-Suche berücksichtigt die Gruppe. Andere Aktionen für eine ganze Serie oder Staffel behalten ihren vollständigen Umfang.
- **SeedVault** prüft zuerst den qBittorrent-Namen, danach Datei und Release-Ordner. Der Filter funktioniert auch für Discs und im Torrent-Bestand. Wenn du zusätzlich eine Auflösung wählst, müssen beide Angaben zur selben Datei passen. Bei **mehreren Releases** zählt SeedVault zuerst die unterschiedlichen Quellen und zeigt danach die passenden Versionen an. Bereits markierte Dateien bleiben beim Filtern ausgewählt.

## Medienangaben auf den Filmcovern

Oben auf jedem Cover stehen je nach Covergröße ein oder zwei Tracker. Offene Ergebnisse ausgewählter Tracker erscheinen zuerst. **+N** öffnet die vollständige Statusliste. Ein Klick auf das Cover öffnet den Film in Radarr.

Über **Prüfdetails** öffnest du ein Fenster mit dem Status und der Begründung je Tracker. Darunter stehen Qualität, Auflösung, Video und Audio. Gemeinsame Quellen werden einmal genannt. Aus dem Dateinamen abgeleitete Werte sind als ungeprüft gekennzeichnet. Die Torrentnamen und den vollständigen Pfad der **Radarr-Datei** kannst du aufklappen. Mit **Esc** kommst du zurück zur Filmkarte.

Mit dem Regler **Covergröße** über der Filmliste lässt sich die Darstellung von klein bis sehr groß anpassen. Die Anzahl der Spalten passt sich automatisch an. Die Auswahl wird lokal im jeweiligen Browser gespeichert; ein neuer Scan ist dafür nicht nötig.

Auflösung, Video-Codec, Dynamikumfang und Tonformat stammen aus den bereits von Radarr gelieferten Medieninformationen der Filmdatei. Beispielsweise werden `3840x2160` als **4K**, `HDR10Plus` als **HDR10+** und `DV` als **Dolby Vision** angezeigt; auf dem Cover wird Dolby Vision als **DV** abgekürzt. Bei anderen Bildmaßen bleibt die tatsächliche Pixelauflösung erhalten. Reine Pixelmaße werden nur bei bekanntem Scanverfahren in **1080p** oder **1080i** umgewandelt. Fehlt die Medienauflösung, wird die Auflösungsangabe aus Radarrs Qualitätsbezeichnung verwendet. Die Tonangaben beschreiben die von Radarr ausgewählte primäre Tonspur; **TrueHD** wird ohne ausdrückliche Atmos-Angabe nicht zu **Atmos** umgedeutet. Auf kleinen Covern steht der Video-Codec nur in den Prüfdetails.

Fehlende Medienangaben werden aus eindeutigen technischen Angaben im Filmdateinamen ergänzt, beispielsweise `[DV HDR10][EAC3 Atmos 5.1][h265]`. Vorhandene Radarr-Medienangaben haben Vorrang. Die Prüfdetails kennzeichnen Werte aus dem Dateinamen; diese Angaben sind keine zusätzliche Prüfung des Dateiinhalts. Ordnernamen werden nicht ausgewertet. Ohne passende Angaben bleibt das Feld leer; ein fehlender HDR-Wert ist insbesondere kein Nachweis für SDR.

Diese Ergänzung funktioniert beim Laden auch für ältere gespeicherte Auswertungen. Ein neuer Scan oder SHA-Tiefenscan ist dafür nicht nötig. Es werden weder zusätzliche Radarr-Abfragen noch Dateiinhaltsprüfungen ausgeführt. Ein späterer normaler Scan übernimmt die aktuellen Medienangaben aus Radarr.

## Sonarr einrichten

1. Trage unter **Settings → Verbindungen → Sonarr** die API-Adresse (z. B. `http://sonarr:8989`) und den Sonarr-API-Key ein. Das Feld für Serienlinks kann leer bleiben, wenn dein Browser dieselbe Adresse erreicht. Den Serienordner legst du unter **Ordner & Rechte** fest.
2. Der Ordner muss unter dem gemeinsamen Datenpfad liegen, z. B. `/data/media/series`. Er darf sich weder mit dem Filmordner noch mit dem Torrent-Ordner überschneiden. Sonarr und Checker müssen die Serien unter denselben Pfaden sehen. Bei einem bereits passenden `/data`-Mount genügt die Einstellung im Checker.
3. Verbindung testen, speichern und unter **Sonarr → Scan starten** die Serien einlesen. Die Ergebnisse von Radarr bleiben getrennt. Die Auswahl unter **Tracker** gilt für beide Bibliotheken. Über den Bibliotheksfilter in **History** kannst du ihre Vorgänge getrennt anzeigen.

Die Zahl neben **Sonarr** in der Seitenleiste zeigt die offenen Serien der ausgewählten Instanz. Sobald ein Scan gespeichert und mindestens ein Tracker ausgewählt ist, erscheint sie schon beim Laden von SeedPatrol. Wenn bei „Nordlicht“ sechs Folgen und bei einer zweiten Serie zwei Folgen offen sind, steht dort **2**. Jede Serie zählt einmal. Folgen ohne Datei zählen nicht mit.

Das Seriencover zeigt jede bekannte Auflösung einmal, zum Beispiel **4K**, **1080p** und **720p**. Auch bereits verknüpfte Folgen zählen mit. Bei mehr als drei Formaten zeigt **+N** an, wie viele hinzukommen. Die ganze Liste siehst du beim Aufklappen. Fehlt die Auflösung, verwendet der Checker die Qualitätsangabe von Sonarr. So steht bei einer DVD je nach verfügbaren Daten etwa **576i**, **720×480** oder einfach **DVD**.

Ein Klick aufs Seriencover öffnet die Staffeln. **Nur offene Folgen** blendet bereits verknüpfte Folgen und Einträge ohne Datei aus. Staffel 0 heißt **Specials**. **In Sonarr öffnen** führt zur Serie.

### SHA-Scan und Hardlinks für Serien und Staffeln

[Beispiel einer Reparatur für zwei Episoden](screenshots/sonarr-repair.png)

1. Öffne das Seriencover. Nutze die Zeile **Ganze Serie** oder wähle eine Staffel und verwende die Aktionen neben ihrer Dateizahl.
2. **SHA-Scan** vergleicht die vorhandenen Videodateien der Auswahl mit gleich großen Torrent-Dateien. Der Scan ändert keine Mediendateien. **Nur offene Folgen** beeinflusst nur die Anzeige. Eine Doppelfolge in einer Datei zählt einmal.
3. **Hardlinks erstellen** wird mit aktivierter Reparatur und bestätigten **SHA-Kopien** verfügbar. Kommen mehrere ausgewählte Tracker als Quelle infrage, wählst du einen davon. Klappe in der Vorschau die Dateien auf, um die vollständigen Quell- und Zielpfade zu prüfen.
4. Mit **Hardlinks jetzt herstellen** bestätigst du den Plan. Der Checker prüft ihn erneut und ersetzt jede bestätigte Sonarr-Kopie einzeln durch einen Hardlink zur passenden Torrent-Datei. Sonarr-Ordner, Dateinamen, NFOs und Untertitel bleiben erhalten.

Ändert sich die Zuordnung zwischen Vorschau und Bestätigung, musst du den Plan neu erstellen. Brichst du eine laufende Reparatur ab, bleiben bereits fertiggestellte und geprüfte Hardlinks bestehen. Den Stand findest du in der **History**.

### Fehlende NFOs in Serien-Torrents ergänzen

Wenn nach einem Directory Scan in Qui eine NFO im Torrent bei **0 %** steht, kannst du sie aus dem Sonarr-Ordner ergänzen. Das funktioniert auch bei bereits verknüpften Episoden. Der Torrent bleibt in qBittorrent und wird kein zweites Mal hinzugefügt.

1. Wähle unter **Tracker** die gewünschten Tracker aus. Öffne in **Sonarr** die Serie über ihr Cover und wähle neben **Ganze Serie** die Aktion **NFOs prüfen**. Sie umfasst alle Staffeln dieser Serie. Fehlt das Cover, wähle als Status **Alle Serien inkl. verlinkter**. Für eine Prüfung der gesamten Bibliothek gibt es oben **NFOs aller Serien prüfen**.
2. Kontrolliere die angezeigten Quell- und Zielpfade. Der Checker vergleicht die vollständigen Torrent-Prüfblöcke der NFOs einschließlich angrenzender Videodaten. Bei getrennten MKV-Dateien braucht er außerdem dieselbe Videogröße, dieselbe Staffel und Folge sowie den ursprünglichen NFO-Namen. Groß- und Kleinschreibung dürfen abweichen.
3. Bestätige **Verlinken & neu prüfen**. Der Checker wartet bei laufenden Torrents auf den bestätigten Stopp. Er prüft die Zuordnung erneut, erstellt die Hardlinks jeweils unter dem im Torrent angegebenen Namen und fordert pro Torrent eine Datenprüfung an. Vorhandene Dateien und Teildateien bleiben unangetastet.

**Nur zuvor laufende Torrents starten wieder**, sobald qBittorrent für den Torrent und jede einzelne Datei 100 % bestätigt. War ein Torrent bereits gestoppt, bleibt er gestoppt. Bei einem Fehler läuft die Prüfung der übrigen Torrents weiter. Du kannst den Dialog oder Browser schließen, solange der Checker weiterläuft. Das Ergebnis findest du in der **History**.

Die Prüfung wird manuell gestartet. Der Checker liest die Torrent-Metadaten aus deinem Client, ohne einen Tracker zu befragen. [Qui 1.38.0](https://github.com/autobrr/qui/blob/v1.38.0/internal/api/server.go#L748) verlangt für den Export bereits bei der Vorschau die Berechtigung `torrents.Write`. Unterstützt werden v1-Torrents mit bis zu 256 Dateien und maximal 16 MiB Metadaten. Für das Verlinken müssen die Schreibfunktionen aktiviert und beide Ordner auf demselben schreibbaren Dateisystem eingebunden sein.

### Cross-Seeds in Sonarr suchen

Unter dem aufgeklappten Cover haben **Ganze Serie** und die ausgewählte **Staffel** jeweils eigene Schaltflächen für **Cross-Seed suchen** und **.torrent hinzufügen**. Die Dateizahl daneben zeigt den Umfang an. **Nur offene Folgen** steuert die Anzeige der Zeilen.

| Aktion | Welche Dateien und Anfragen dazugehören |
| --- | --- |
| Ganze Serie | Alle prüfbaren Dateien der Serie über alle Staffeln, einschließlich Specials und bereits verknüpfter Folgen. |
| Staffel | Alle prüfbaren Dateien der ausgewählten Staffel. |
| Cross-Seeds prüfen oben auf der Sonarr-Seite | Alle prüfbaren offenen Folgen der gefilterten Auswahl. Auch bei einer einzelnen verbleibenden Datei sucht SeedPatrol zuerst nach Staffelpacks. |
| Cross-Seed suchen an einer Folge | Nur die ausgewählte Folge. Bei einer Doppelfolge werden die Nummern dieser einen Datei abgefragt. Es gibt keine zusätzliche Paketsuche. |

Bei der Serien-, Staffel- und Sammelsuche fragt der Checker Qui zuerst für jede betroffene Staffel nach Paketen. Er prüft deren Videodateien gegen die Torrent-Prüfsummen. Erst danach sucht er für jede noch offene Datei auf den Trackern weiter, für die kein bestätigtes Paket vorliegt. Ein Treffer auf Tracker A kann daher die Einzelsuche auf Tracker B nicht unterdrücken. Ein ausgelassener Indexer oder eine fehlgeschlagene Paketabfrage bleibt als unvollständig erkennbar.

Über **Nur Staffelpacks** unter **Cross-Seeds prüfen** kannst du die anschließende Einzelsuche überspringen. Das gilt für die gefilterte Auswahl, ganze Serien und einzelne Staffeln. **Erneut suchen** übernimmt die Einstellung der ursprünglichen Suche. Die Suche direkt an einer Folge und geplante Suchen bleiben unverändert.

Der Fortschrittsbalken zählt zuerst **Staffeln**. Mit **Nur Staffelpacks** bleibt der Staffelzähler auch nach Abschluss stehen. Sonst beginnt der Balken für die **Einzelfolgen** neu, die auf mindestens einem ausgewählten Tracker noch fehlen. Eine Doppelfolge zählt dabei als zwei Folgen. Weitere Tracker und alternative Suchbegriffe erhöhen die Zahl nicht. Decken die Pakete alles ab, entfällt die Einzelsuche. Nach Abschluss der Standardsuche zeigt SeedPatrol die Gesamtzahl der bearbeiteten Episodendateien.

Im [Bildbeispiel zur Staffelsuche](screenshots/sonarr-staffelsuche.png) sind zwei von vier Staffeln bearbeitet. In der [zweiten Phase](screenshots/sonarr-einzelfolgen.png) sind drei von neun verbliebenen Folgen geprüft.

Wenn Sonarr eine **TVDB-ID** liefert und der Qui-Indexer die Suche damit unterstützt, bleibt das Titelfeld leer. So findet die Suche auch deutsch benannte Releases einer Serie mit englischem Sonarr-Titel. Die Staffelnummer bleibt gesetzt, bei Einzelfolgen auch die Episodennummer.

Fehlt die ID oder die Unterstützung dafür, sucht SeedPatrol per Titel. Das gilt auch, wenn eine vollständige ID-Suche auf einem Indexer keine Kandidaten des angefragten Typs liefert und dieser Indexer die Titelsuche unterstützt. SeedPatrol versucht zuerst den deutschen Titel aus Sonarr, sofern vorhanden, und bei Bedarf den Serientitel. Bei einer einzelnen Serie zeigt **Seriensuche** im Suchdialog die verwendete ID und die tatsächlich angefragten Titel.

Ein **Staffelpack** enthält mehrere Videodateien einer Staffel und kann zusätzlich Specials derselben Serie enthalten. Ein **Serienpack** umfasst mehrere reguläre Staffeln. Ein Paket kann auch nur einen Teil der Staffel enthalten. Eine Doppelfolge in einer Datei zählt als eine Videodatei. Der gemeinsame Pakettreffer steht einmal in der History.

Liegt etwa `Nordlicht.S00E01.mkv` im Torrent zusammen mit zwölf Folgen im Ordner `Nordlicht.S01`, darf das Special in deiner Mediathek unter `Specials/` liegen. SeedPatrol ordnet es über die Episodennummer in Sonarr zu und prüft alle 13 Videos gegen die Torrent-Prüfsummen. Fehlt das Special im Scan, ist die Zuordnung mehrdeutig oder weicht der Inhalt ab, bleibt der Import gesperrt. Beim Import legt SeedPatrol die Hardlinks in der Ordnerstruktur des Torrents an. Die Dateien in der Mediathek bleiben an ihrem Platz.

Im **Suchergebnis** zeigen die aufklappbaren Zeilen **Staffelpacks** und **Episoden**, wie viele Treffer die jeweilige Suche geliefert hat. Eine Gruppe umfasst die Kandidaten einer Staffelabfrage oder einer Episodendatei. Findet die Suche zum Beispiel sieben Releases für eine Staffel, zählt das als eine Gruppe mit sieben Kandidaten. Unter **Bestätigt** siehst du, wie viele davon die Inhaltsprüfung bestanden haben.

Klappe die Staffel auf. Schon bei geschlossenem Release siehst du den vollständigen Namen und den Prüfstatus. Öffne das Release für die Details. Unter [**Dateiprüfung**](screenshots/sonarr-dateipruefung.png) stehen reguläre Folgen und Specials in getrennten Gruppen. Ein grüner Haken bestätigt die Datei. Klicke auf eine Kachel, um Größe, Quelle und Prüfstatus zu sehen. Eine Doppelfolge wie **E05–E06** belegt eine Kachel. Fehlt die sichere Zuordnung, steht dort zum Beispiel **Datei 2**.

Bei Paketen mit mehreren Videodateien stehen die NFOs als eigene Kacheln unter den Episoden. **NFO 2** ist die zweite NFO in der Reihenfolge des Torrents. Die Nummer sagt nichts über die zugehörige Folge aus. Klicke auf eine NFO, um Größe, Quelle und Prüfstatus zu sehen. Wenn du eine andere Kachel öffnest, schließen sich die bisherigen Details.

Die Filter über der Übersicht grenzen die sichtbaren Treffer und Zähler ein. Die laufende Suche und die Auswahl für den automatischen Import bleiben unverändert.

Bei einem bestätigten Pack zählt SeedPatrol die abgedeckten Folgen einschließlich Doppelfolgen. Bei mehreren bestätigten Packs derselben Staffel können sich die Folgen überschneiden. Dann zeigt SeedPatrol die Zahl der bestätigten Packs. Ältere Suchergebnisse ohne eindeutige Zuordnung erscheinen unter **Unklar**. Eine neue Suche liefert die Aufteilung.

### Sonarr-Treffer automatisch hinzufügen

1. Starte die Cross-Seed-Suche für eine Serie, eine Staffel oder die gefilterten Folgen von Hand. Für geplante Suchen richtest du den [Auto-Import je Instanz](#auto-import-nach-geplanter-suche) ein.
2. Öffne im Suchdialog **Automatisch hinzufügen → Automatischen Import einrichten**. Wähle die Kategorie und bei Bedarf Tags. Der Zielpfad kommt aus der Kategorie oder aus dem [Tracker-Ordner in Qui](#bestätigte-treffer-nach-abschluss-automatisch-hinzufügen).
3. Klicke während der Suche auf **Automatischen Import aktivieren**. Ist die Suche bereits abgeschlossen, heißt die Schaltfläche **Bestätigte Treffer automatisch hinzufügen**. Die Freigabe gilt einmalig für diesen Suchauftrag.

Der Checker wartet auf den vollständigen Suchabschluss. Dann übernimmt er zuerst die bestätigten Pakete, beginnend mit den meisten Videodateien. Er berücksichtigt die tatsächlich enthaltenen Folgen pro Tracker. Überschneidet sich ein weiteres Paket mit einem bereits übernommenen Paket, lässt der Checker es aus. Anschließend kommen die bestätigten Einzelfolgen an die Reihe, die auf dem jeweiligen Tracker noch fehlen.

**Beispiel mit zehn Folgen**

Enthält das Staffelpack die Folgen 2 bis 10, übernimmt der Checker das Paket und anschließend den bestätigten Einzeltreffer für Folge 1. Auf einem zweiten Tracker kann die Abdeckung anders aussehen. Eine Suche direkt an einer einzelnen Folge bleibt auf diese Episodendatei beschränkt.

Bei einer Sammelsuche kann ein vollständiges Staffelpack auch bereits verknüpfte Folgen derselben Staffel enthalten. Der Checker übernimmt Pakete immer vollständig. Er überspringt Treffer, deren Dateien auf diesem Tracker bereits alle verknüpft sind. Hat sich der Torrent seit der Prüfung geändert, wird er nicht importiert. Die Gründe für übersprungene Treffer siehst du beim Kandidaten und in der **History**.

### Serie oder Staffel importieren

Über **.torrent hinzufügen** wählst du eine Datei für die Serie oder Staffel aus. Du musst keine Folge vorab bestimmen. In der Serienansicht kann der Torrent auch mehrere Staffelordner umfassen. In der Staffelansicht akzeptiert SeedPatrol zusätzlich eindeutig nummerierte Specials derselben Serie, wenn mindestens eine Videodatei der gewählten Staffel enthalten ist.

SeedPatrol ordnet jede Episodendatei der passenden Sonarr-Folge zu und prüft ihren Inhalt. Samples zählen separat und erhöhen die Folgenzahl nicht. Fehlende, mehrdeutige oder abweichende Videos verhindern die Übernahme des Pakets. Der Plan zeigt die Quellen und Ziele inklusive Begleitdateien. Erst nach deiner Bestätigung werden die Dateien erneut geprüft und die Hardlinks angelegt. Eine **Reparatur** an einer Episode ersetzt ausschließlich die gewählte Videodatei unter ihrem bisherigen Namen. NFOs und Untertitel im gemeinsamen Staffelordner bleiben dabei unverändert.

Sonarr ist optional. Deine vorhandene Radarr-Konfiguration funktioniert auch ohne Sonarr-Zugang.

## Release in Sonarr oder Radarr ersetzen

Wenn deine Bibliothek eine andere Fassung als der fertige Torrent enthält, öffne **Release ersetzen** beim Film, bei der Serie, der Staffel oder der einzelnen Episodendatei. Für inhaltlich identische Kopien gibt es weiterhin **Hardlinks erstellen**.

Der Checker und die jeweilige Bibliothek müssen die Download- und Medienordner unter denselben Pfaden sehen. Aktiviere in Sonarr bzw. Radarr unter **Media Management** die Option **Use Hardlinks instead of Copy**. Für den Wechsel braucht der Checker aktivierte Schreibfunktionen und Schreibzugriff auf `DATA_ROOT`. Sicherung, Bibliothek und Torrent müssen auf demselben Dateisystem liegen.

1. Die Vorschau berücksichtigt vollständige, stabile Downloads der ausgewählten Tracker über qBittorrent oder Qui. Sonarr oder Radarr muss den Film bzw. die Folgen eindeutig zuordnen. Bei einer Doppelfolge müssen beide Dateien genau dieselben Folgen enthalten. Dateien, die qBittorrent direkt aus der Bibliothek seedet, sind geschützt.
2. Vergleiche Gruppe, Qualität, Auflösung, Video, Audio, Größe und den verfügbaren Custom Format Score. **Eindeutige auswählen** markiert Dateien mit jeweils genau einer Alternative. Der Score ist eine Entscheidungshilfe. Die Auswahl kann auch eine niedrigere Qualität enthalten. Bei mehreren Alternativen wählst du die Quelle selbst.
3. Öffne **Auswahl prüfen** und bestätige den Wechsel und das Löschen der Sicherungen nach erfolgreicher Prüfung. Die Vorschau gilt 15 Minuten. Der Checker prüft die Auswahl erneut, sichert die bisherige Datei und übergibt die neue Quelle an Sonarr oder Radarr. Die Bibliothek verwendet ihre eigenen Einstellungen zur Dateibenennung. Die Torrent-Quelle bleibt am bisherigen Ort.
4. Der Checker prüft nach dem Import die Zuordnung und den tatsächlichen Hardlink. In Sonarr scannt er nur die betroffene Serie oder Staffel erneut, in Radarr nur den betroffenen Film. Dieser Nachscan kommt ohne SHA-Tiefenscan aus. Der Vorgang läuft bei geschlossenem Browser weiter. Die **History** zeigt das Ergebnis für jede bearbeitete Datei.

**Temporäre Sicherung** — Vor dem Wechsel sichert der Checker das bisherige Video sowie NFOs und Untertitel mit gleichem Namensstamm als Hardlinks unter `DATA_ROOT/.linkcheck-backups/<Vorgang>/<Datei-ID>/`. Die Datei `backup.json` nennt den ursprünglichen Pfad und die gesicherten Dateien. Sobald der Nachscan den Wechsel für eine Datei bestätigt, löscht der Checker ihre Sicherung. Frühere Sicherungen, Torrent-Quellen und die Papierkörbe von Sonarr und Radarr bleiben unberührt. Weitere Hardlinks oder Kopien im Papierkorb können weiterhin Speicherplatz belegen.

Bei fehlender Bestätigung behält der Checker die jeweilige Sicherung. Bleibt ein Importauftrag unbestätigt, hält er weitere Wechsel dieser Auswahl an. Prüfe in diesem Fall die Bibliothek und den angezeigten Sicherungspfad. Der Checker wiederholt den Auftrag weder automatisch noch macht er ihn selbstständig rückgängig.

## Fehlende NFOs aus Torrents in Radarr und Sonarr verlinken

Liegt die NFO bereits in einem vollständigen Torrent, kann der Checker sie als Hardlink neben die zugehörige Videodatei legen. Der Dateiname bleibt exakt erhalten, einschließlich Groß- und Kleinschreibung. So kann neben einem umbenannten Video wie `Nordlicht (2025) - S02E01 - Ankunft.mkv` die originale `nordlicht.s02e01-gruppe.nfo` liegen.

1. Wähle die Tracker und scanne die gewünschte Bibliothek. In **Radarr** findest du **NFO aus Torrent** unter **Verknüpfte Filme** oder in den Prüfdetails. In **Sonarr** öffnest du das Seriencover und wählst **NFO aus Torrent** bei **Ganze Serie**.
2. Der Checker ordnet die Videos anhand vorhandener Hardlinks oder durch einen SHA-256-Vergleich zu. Er prüft die NFO und die angrenzenden Daten anhand der Torrent-Prüfsummen. Eine gleich große Datei oder eine passende Folgennummer allein genügt nicht.
3. Vergleiche die Quell- und Zielpfade in der Vorschau und bestätige das Verlinken. Der Checker prüft die Zuordnung erneut. Vorhandene NFOs bleiben erhalten. Bei widersprüchlichen Zuordnungen überspringt er das betroffene Ziel.

Enthält ein Staffelpack eine gemeinsame NFO im Hauptverzeichnis, legt der Checker genau einen Hardlink im Staffelordner an. Dafür müssen alle Folgen des Pakets eindeutig zur selben Staffel und zum selben Zielordner gehören. Bei einzelnen Episoden-NFOs prüft er jede Zuordnung separat.

Die Videodateien und der Laufzustand der Torrents bleiben unverändert. Quelle und Ziel müssen auf demselben Dateisystem liegen. Zum Anlegen der Hardlinks benötigt der Checker Schreibzugriff auf die Mediathek und aktivierte Schreibfunktionen. Für die Prüfsummen gelten dieselben Anforderungen an den Torrent-Export wie bei der NFO-Prüfung in Sonarr.

**Bei einem Cross-Seed-Suchtreffer** kann auch eine kleine fehlende NFO oder Untertiteldatei die Bestätigung verhindern. Wenn der Torrent einen Teil dieser Datei zusammen mit vorhandenen Daten in einem Prüfblock speichert, fehlen Bytes für die gemeinsame Prüfsumme. Öffne [Dateiprüfung](#dateiprüfung-bei-cross-seeds), um zu sehen, welche Teile der MKV bereits bestätigt sind und welche Datei fehlt. Die Aktion **NFO aus Torrent** benötigt eine vollständige Quelle, die bereits in deinem Client liegt.

## qBittorrent-Tags pro Instanz

Öffne **Settings → Radarr** oder **Settings → Sonarr**. Wähle im Abschnitt **qBittorrent-Tags** der gewünschten Instanz bestehende Tags zum Hinzufügen oder Entfernen. Leere Listen lassen alle Tags unverändert. Mit **Tags neu laden** holst du die aktuelle Auswahl von qBittorrent oder Qui. Speichere die Einstellungen, bevor du den Abgleich startest.

| Instanz | Hinzufügen | Entfernen |
| --- | --- | --- |
| Radarr HD | `filme`, `1080p` | `archiv` |
| Radarr 4K | `filme`, `4k` | `archiv` |
| Sonarr Anime | `serien`, `anime` | `archiv` |

- **Neue Torrents** erhalten beim Import die Regeln der jeweiligen Radarr- oder Sonarr-Instanz. Zusätzliche Tags wählst du im Importdialog oder im [Zeitplan](#auto-import-nach-geplanter-suche). Bereits vorhandene Torrents überspringt SeedPatrol.
- **Hardlinks und Release-Wechsel** lösen die Änderung erst nach erfolgreicher Prüfung aus. Bei einem Staffelpack müssen alle regulären Videos mit der gewählten Bibliothek verlinkt sein. Die Regeln gelten für den verwendeten Torrent. Die Kategorie, andere Tags und die Tags in Radarr und Sonarr bleiben unverändert.
- **Bestehende Torrents** prüfst du mit **Tags abgleichen** in Radarr oder Sonarr. Die Vorschau umfasst den letzten Scan der aktiven Instanz unabhängig von den Anzeigefiltern. SeedPatrol prüft die Hardlinks am Dateisystem. Bloße Namens- oder Inhaltstreffer, unvollständige Pakete und gemischte Inhalte wie Videos mit Software werden übersprungen.
- **Bestätigen** kannst du die Vorschau einmal innerhalb von 15 Minuten bei aktivierten Schreibfunktionen. Der Tag-Abgleich ändert keine Dateien. Hat sich ein Torrent geändert, prüfe die Rückmeldung und starte den Abgleich erneut. Bereits bestätigte Änderungen erscheinen nicht erneut in der Vorschau.

Für **SeedVault** legst du die Regeln separat unter **Settings → SeedVault → Nach der Übernahme** fest. So kannst du dort einen eigenen Ablauf mit oder ohne Kategoriewechsel verwenden. Ein gewöhnlicher Bibliotheks- oder SHA-Scan ändert keine Tags.

## SeedVault

1. Öffne [Settings → SeedVault](screenshots/seedvault-settings.png), aktiviere den Bereich und wähle unter **Abgleichen nach** Kategorien, Tags oder eine Kombination. Wenn du mehrere Instanzen nutzt, legst du unter **Instanzen für den Abgleich** die Radarr- und Sonarr-Bibliothek fest. Klicke auf **SeedVault speichern**. Der Eintrag **SeedVault** erscheint links unter **Sonarr**. Diese Vorgaben bleiben beim Wechsel in der Seitenleiste erhalten.
2. Klicke auf **Abgleichen**. Für diesen ersten Test reichen Leserechte. Weder Tracker-Auswahl noch Seederzahl schränken den Bestand ein. Der Checker liest die Dateilisten im Client und die Bibliotheken, ohne eine Indexersuche oder einen Download auszulösen. Gleich große Kopien vergleicht er per SHA-256. Der Vorgang läuft beim Schließen des Tabs weiter, solange der Checker läuft.
3. Filtere den Bestand nach Kategorie und Tag. **Torrents** zählt jeden Torrent einmal, auch wenn mehrere Tags passen. Für die Tag-Filter einmal neu abgleichen, falls der letzte Abgleich noch keine Tags erfasst hat. Die Medienübersicht zählt jeden erkannten Film, jede Serie, jede Staffel und jede Episode einmal. Eine Staffel zählt ab der ersten vorhandenen Folge. Nach dem Wechsel in die Zielkategorie entfällt der Torrent beim nächsten Abgleich.
4. Klicke auf **Filme**, **Serien**, **Staffeln** oder **Episoden**, um die offenen Einträge zu filtern. Ein zweiter Klick hebt den Filter auf. Die Bestandszahlen bleiben dabei gleich. Die Staffelansicht fasst Staffelpacks und Einzelfolgen zusammen. In der Episodenansicht kannst du auch einzelne Dateien aus einem Pack auswählen. Doppelfolgen in einer Datei werden gemeinsam übernommen.
5. **Disc-Bestand** zeigt ISO-Dateien, Blu-rays und UHD Blu-rays mit BDMV sowie DVDs mit VIDEO_TS. Wähle ein Format oder eine Auflösung, um die Treffer einzugrenzen. Ein Klick auf das Cover öffnet die Details. In der Listenansicht stehen Pfad und Quellkategorie direkt neben dem Vorschaubild.

### Kategorien und Tags

Bestehende Einstellungen verwenden weiter **Nur Kategorien**. Bei **Nur Tags** genügt einer der gewählten Tags, auch wenn der Torrent keine Kategorie besitzt. Für **Kategorien ODER Tags** und **Kategorien UND Tags** wählst du mindestens eine Kategorie und einen Tag aus. Bei ODER genügt ein Treffer in einer der beiden Gruppen. Bei UND muss der Torrent eine ausgewählte Kategorie und mindestens einen ausgewählten Tag haben. SeedVault vergleicht ganze Tag-Namen. Eingestellte Zielkategorien sind als Quellen ausgeschlossen.

Unter **Nach der Übernahme** legst du für Radarr und Sonarr getrennt fest, ob die Kategorie wechselt oder erhalten bleibt. Über **Tags hinzufügen** und **Tags entfernen** wählst du vorhandene qBittorrent-Tags aus. Ohne Auswahl bleiben alle Tags erhalten. Die Vorschau zeigt die tatsächlichen Änderungen. Erst nach vollständiger Übernahme, Bestätigung aller Hardlinks und einem eventuellen Kategoriewechsel setzt SeedVault zuerst die neuen Tags und entfernt dann die ausgewählten alten Tags. Bei einer Teilübernahme bleiben Kategorie und Tags unverändert. Bei einer unterbrochenen Änderung kannst du mit **Tags erneut prüfen** fehlende Schritte nachholen.

**Beispiel für eine gemeinsame Kategorie**

Alle Torrents liegen in `seeding`. Wähle **Nur Tags** und den Tag `cryo`. Wähle für Radarr **Kategorie beibehalten**, füge `radarr` hinzu und entferne `cryo`. Ein Film mit `cryo` und `4K` trägt danach `radarr` und `4K`. Er bleibt in `seeding` und fällt beim nächsten Abgleich aus der Auswahl. Mit **Kategorien ODER Tags** und der ebenfalls gewählten Kategorie `seeding` würde er weiter zum Bestand gehören.

### Discs erkennen

SeedVault ermittelt Titel, Jahr, Staffel und Disc-Nummer aus dem Torrentnamen und den Pfaden der enthaltenen Dateien. Für passende Cover nutzt es Radarr oder Sonarr. Wenn die Zuordnung offen bleibt, siehst du einen Platzhalter. Jede Disc zählt einzeln, auch wenn mehrere dasselbe Cover haben.

**Discs dienen nur der Übersicht.** Sie sind von der Übernahme in die Bibliothek ausgeschlossen. Die Dateien und Ordner behalten ihre Namen. Wenn ein älterer Abgleich bei einer Box noch keine Einzeltitel zeigt, klicke einmal auf **Abgleichen**.

[Disc-Cover ansehen](screenshots/discs.png) · [Disc-Liste ansehen](screenshots/disc-list.png)

### Torrent-Bestand

Klicke auf **Torrents**, um alle Torrents der gewählten Quellkategorien zu sehen, einschließlich bereits verlinkter Releases. Wenn die Kachel nach dem Update einen Strich zeigt, klicke einmal auf **Abgleichen**. Ältere Abgleiche enthalten noch keine vollständige Torrent-Liste.

Suche nach Torrentname, Titel oder Hash. Klappe einen Eintrag auf, um die zugehörigen Dateien, Episoden, Disc-Pfade und Hinweise zu prüfen. Die Liste dient nur zur Anzeige. Ein zweiter Klick auf **Torrents** führt zurück zu den offenen Einträgen.

Jeder Torrent gehört zu genau einer Gruppe. Ein Lesefehler hat Vorrang, auch wenn andere Dateien desselben Torrents erkannt wurden.

| Filter | Bedeutung |
|---|---|
| **Erkannt** | SeedVault konnte die MKV- und MP4-Dateien zuordnen oder eine Disc erfassen. Der Titel darf in der Bibliothek noch fehlen. |
| **Unklar** | Mindestens eine Videodatei ist unvollständig, abgewählt oder noch nicht eindeutig zugeordnet. |
| **Übersprungen** | Der Torrent enthält beispielsweise nur Samples oder ein anderes Videoformat ohne unterstützte Disc-Struktur. |
| **Lesefehler** | Torrent-Angaben, Dateiliste, Dateipfad oder Dateigröße konnten nicht zuverlässig geprüft werden. |

Zwei Releases desselben Films ergeben zwei Torrents und einen Film. Ein Staffelpack mit zehn Folgen zählt als ein Torrent und kann gleichzeitig eine Serie, eine Staffel und zehn Episoden zur Übersicht beitragen.

### Cover und Liste

Die Zahl neben **SeedVault** in der Seitenleiste entspricht den offenen Einträgen der ungefilterten Coveransicht beim letzten Abgleich. Sie zählt jeden erkannten Film und jede Serie einmal, auch bei mehreren Releases oder Staffeln. **Unklar** zählt mit. Vollständig verlinkte Titel und reine Disc-Einträge bleiben außen vor. Vor dem ersten Abgleich bleibt die Anzeige leer, bei einem abgeschlossenen Abgleich ohne offene Einträge steht dort **0**.

SeedVault öffnet standardmäßig die **Cover**. Unter **Liste** findest du die Ansicht nach Torrent. Beide Ansichten zeigen alle passenden Einträge ohne weiteren Klick. Beim Umschalten bleiben Filter und markierte Dateien erhalten. Der Browser merkt sich die Ansicht und die Covergröße.

Unter **Alle Auflösungen** kannst du Filme, Serien, Staffeln, Episoden, Discs und Torrents nach Auflösung filtern. Die Angaben stammen aus Datei-, Ordner- und Torrentnamen. **Unbekannt** zeigt Einträge ohne eindeutige Auflösung. Der Filter ändert die Bestandszahlen oben nicht.

Beispiel aus der [Galerie](screenshots/resolution.png) – „Dämmerung“ liegt in 4K und 1080p vor. Mit dem Filter **1080p** siehst du nur die passende Fassung. Der Film erfüllt weiterhin die Bedingung **Nur Filme mit mehreren Releases**, weil SeedVault zuerst die Quellen zählt. Bei gemischten Staffelpacks siehst du die passenden Episoden. In der Ansicht **Torrents** reicht eine passende Datei für die Anzeige des gesamten Torrents.

- Aktiviere **Nur Filme mit mehreren Releases** in der Gesamtansicht oder unter **Filme**. Ein Film erscheint, wenn nach Kategorie- und Statusauswahl mindestens zwei verschiedene offene Torrents zu ihm gehören. Mehrere Videodateien im selben Torrent zählen einmal. Findet die Suche einen der Torrentnamen, bleiben die anderen Releases des Films zum Vergleichen sichtbar.
- **Nur Staffeln mit mehreren Releases** zeigt in der Gesamtansicht sowie unter **Serien** und **Staffeln** nur Staffeln mit mindestens zwei verschiedenen offenen Pack-Torrents derselben Serie. Jedes Pack muss mehrere Folgen dieser Staffel enthalten. Einzelfolgen und andere Staffeln zählen dabei nicht mit. Die Suche nach einem Pack zeigt auch die übrigen Packs der passenden Staffel.
- Aktivierst du in der Gesamtansicht beide Filter, siehst du Filme und Staffeln mit mehreren Releases zusammen.
- Klicke auf ein Cover, um die Quellen und bei Serien die Staffeln und Episoden zu öffnen. Die Staffel- und Episodenfilter zeigen je eine Karte pro Staffel oder Folge. Bei mehreren offenen Releases desselben Films steht die Anzahl auf dem Cover. Verschiedene Versionen lassen sich getrennt auswählen. Die Zahlen auf einem gemeinsamen Cover geben die Spanne der gemeldeten Seeder pro Quelle an.
- Beim Öffnen des Bestands lädt der Checker fehlende Metadaten im Hintergrund. Für vorhandene Titel nutzt er die Cover der eingerichteten Bibliothek. Für fehlende Titel sucht er über Radarr oder Sonarr mit der vorhandenen TMDB- bzw. TVDB-ID oder dem Titel und gegebenenfalls dem Jahr. Dafür sind keine weiteren API-Keys erforderlich. Die Dienste können externe Metadaten abfragen. Der Checker lädt Cover für neue Titel bei Bedarf von den Bildservern von TMDB oder TVDB.
- Bei einem neuen Abgleich verwendet SeedVault bereits geladene Cover weiter. Eine andere Seeder-Zahl löst keine neue Bildanfrage aus. Meldet Radarr oder Sonarr ein anderes Poster, lädt SeedVault das neue Bild. Der Browser darf erfolgreiche Bildantworten eine Stunde privat speichern. Der Server speichert die Bilder bis zu sieben Tage unter `CONFIG_DIR/seedvault-posters` (bis 256 MiB). Das funktioniert automatisch.
- Für Cover berücksichtigt SeedVault auch Umlaute, Akzente, übersetzte Serientitel und Jahreszahlen im Titel. Bei Bedarf fragt es Sonarr auf Deutsch ab. Ein eindeutiger Bildtreffer kann auch bei einem Film ohne Jahr erscheinen. Im Detailfenster kennzeichnet **Nur zur Anzeige** solche Treffer. Der Status und die Prüfung vor einer Übernahme bleiben unverändert.
- Bei Filmen sucht SeedVault bei Bedarf zusätzlich mit dem Erscheinungsjahr. Bei Filmreihen kann ein Zusatz wie `Film 08` im Katalog fehlen, wenn Reihenname, Untertitel und Jahr übereinstimmen. Fehlt das Poster in der Trefferliste, prüft SeedVault auch die Detaildaten derselben Film-ID.
- Enthält der Releasename drei durch freistehende Bindestriche getrennte Filmtitel und ein Jahr, prüft SeedVault die drei Namen einzeln. Für die Anzeige hat der erste Titel Vorrang. Ein einzelner Treffer kann ein Cover liefern. Für eine Zuordnung über Sprachvarianten müssen mindestens zwei Namen zur selben TMDB-ID und zum Erscheinungsjahr passen. Widersprechen sich die Treffer, bleibt die Zuordnung offen.
- Bei einem einzelnen Film kann SeedVault eine vollständige NFO neben der Videodatei auswerten, wenn sie die einzige NFO im Torrent und höchstens 512 KiB groß ist. Für die Coversuche übermittelt der Checker nur die aus den Links gelesene IMDb- oder TMDB-Kennung an Radarr. Er öffnet keine Links aus der NFO. Widersprüchliche Kennungen werden verworfen. Die Kennung aus der NFO gibt keine Übernahme frei.
- Bei langen Serientiteln sucht SeedVault zusätzlich mit einem kürzeren Titel. Wenn Sonarr Staffeldaten liefert, müssen die Staffeln im Bestand zum Treffer passen. Ein um ein Jahr abweichender Serienstart ist für das Cover nur bei übereinstimmendem Titel und bestätigten Staffeln zulässig. Fehlt das Serienposter und umfasst der Bestand nur eine Staffel, kann deren Poster einspringen.
- **Zuordnung prüfen** öffnet die Auswahl bei mehreren passenden Treffern. Du kannst die Zuordnung auch wieder aufheben. Die Übernahmevorschau prüft die gewählte Kennung erneut. Ein Cover allein ändert weder den Bibliotheksstatus noch Dateien oder Kategorien. Ohne Cover bleiben die Titel und Torrent-Angaben verfügbar.

SeedVault nutzt für **MKV und MP4** vorrangig den Torrentnamen aus qBittorrent, auch über Qui. Bei Serien prüft es Staffel und Folge anhand der Dateipfade. Beispielsweise wird `grp.nord.licht.s02e01.mp4` im Staffelpack `Nord.Licht.Am.Hafen.S02.1080p-GRP` als **Nord Licht Am Hafen · S02E01** erkannt. Stimmen die Angaben zum Torrent nicht überein, bleibt ein eindeutiger Dateititel erhalten. Widersprüche bei Staffel, Folge oder Erscheinungsjahr verhindern die Übernahme.

**Filme ohne Erscheinungsjahr** · Bei einem einzelnen Film sucht SeedVault in Radarr nach dem vollständigen Titel aus qBittorrent, wenn der Dateiname dazu passt. Bei Schreibweisen wie „4 Koenige“ prüft SeedVault auch „4 Könige“. Über alle Suchergebnisse hinweg muss genau ein Film mit Jahr und TMDB-ID passen. Vollständige Alternativtitel und Übersetzungen zählen mit. Bei mehreren passenden Filmen bleibt der Eintrag **Unklar**. Ein Cover allein genügt für die Zuordnung nicht.

**Abgekürzte Dateinamen** · Auch bei einem Namen wie `grp-rohbau-web-720p.mkv` kann SeedVault den vollständigen Torrentnamen nutzen. Dafür müssen die Release-Gruppe, die Auflösung und der Zusatz WEB zum Torrent passen. SeedVault erkennt auch Kürzel aus dem ersten Titelwort, den übrigen Anfangsbuchstaben und dem Jahr. Bei diesen Zuordnungen muss Radarr den vollständigen Titel bestätigen. Das Jahr im Torrent muss entweder mit dem Hauptjahr oder mit einem von Radarr ausdrücklich gemeldeten alternativen Jahr übereinstimmen. Bei einem alternativen Jahr siehst du beide Angaben. Für die Bibliothek gilt das Hauptjahr aus Radarr.

**Fehlender Untertitel** · Stimmen Torrent- und Dateiname bei einem einzelnen Film ohne Jahresangabe überein, kann SeedVault einen längeren Katalogtitel vorschlagen. Der vollständige Haupttitel muss vor einem klar abgetrennten Untertitel stehen. Bei einem eindeutigen Vorschlag öffnest du **Zuordnung prüfen** und bestätigst den vollständigen Titel in der Übernahmevorschau per Checkbox. Bei mehreren passenden Filmen bleibt die Übernahme gesperrt.

Widerspricht eine lesbare Filmkennung aus der zugehörigen NFO dem Radarr-Treffer, bleibt die Zuordnung offen. In den Dateidetails und der Übernahmevorschau siehst du die automatische Zuordnung mit Jahr und Link zu TMDB. SeedVault prüft den Treffer in der Zielinstanz bei der Vorschau und nach deiner Bestätigung erneut. Erst dann legt es bei Bedarf den Film an und erstellt den Hardlink.

Bei manchen Releases kürzt die Gruppe auch ihren eigenen Namen ab. So kann SeedVault `mox-hanselgretel1987-1080p.mkv` dem Torrent `Haensel.und.Gretel.1987.German.1080p-MOCKX` zuordnen. Das angehängte Jahr bestätigt hier die Jahresangabe im Torrent. Bei Staffelpacks kann ein einzelner Name vor „und“ genügen, wenn auch das Gruppenkürzel passt. Ein erneuter Abgleich aktualisiert die Zuordnung und lässt die Dateien unverändert.

Bei einem einzelnen Film kann der Torrentname auch einen gekürzten Dateinamen ergänzen. So erkennt SeedVault `grp-hafen-1080p.mkv` im Torrent `Der.Letzte.Hafen.2025.German.1080p-GRP` als **Der letzte Hafen (2025)**. Dazu müssen bei diesem Kürzel Release-Gruppe und Auflösung übereinstimmen. Bei mehreren Filmen prüft SeedVault jede Datei einzeln. Reichen die Angaben nur für ein Cover, bleibt die Übernahme gesperrt.

Die offenen Einträge zeigen die vom Client beim letzten Abgleich gemeldeten **Seeder im Schwarm**. In den Dateidetails steht zusätzlich die Zahl der verbundenen Seeder, sofern der Client sie meldet. Bei Staffelpacks gilt die Angabe für den ganzen Torrent. Fehlt die Gesamtzahl, erscheint „Seeder unbekannt“. **Abgleichen** liest die Werte erneut aus qBittorrent oder Qui. Dazu ist keine zusätzliche Tracker-Abfrage erforderlich.

### Aus SeedVault übernehmen

Wenn die gewöhnliche Titelsuche keinen exakten Treffer liefert, prüft SeedVault auch vollständige Alternativtitel und Übersetzungen mit genau demselben Erscheinungsjahr. Dabei gelten **ae/ä**, **oe/ö** und **ue/ü** als gleichwertig. So kann etwa „Die gruene Kueste“ auch „Die grüne Küste“ finden. Bei mehreren passenden Kennungen wählst du den Titel über **Zuordnung prüfen** aus. SeedVault kontrolliert die Zuordnung vor dem Schreiben erneut. Ein ähnlicher Titel oder ein passendes Cover allein reicht für die Übernahme nicht aus.

Für eine Übernahme aktiviere die Schreibfunktionen, binde den gemeinsamen Datenpfad schreibbar ein und wähle in **Settings → SeedVault** für den jeweiligen Dienst **Kategorie beibehalten** oder eine Zielkategorie außerhalb der Quellkategorien. **Nur abgleichen** deaktiviert die Übernahme für diesen Dienst. Für Kategorie- und Tag-Änderungen über Qui benötigt der API-Key Schreibrechte für Torrents.

**Beispiel für getrennte 1080p- und 4K-Bibliotheken**

1. Filtere den Bestand nach **1080p**, markiere die gewünschten Filme und öffne **Übernahme vorbereiten**. Wähle **Radarr · Zielinstanz → 1080p**.
2. Wähle für neue Titel das Qualitätsprofil und den Bibliotheksordner. Klicke auf **Vorschau prüfen**, kontrolliere das Ziel und bestätige die Übernahme.
3. Wiederhole die Auswahl für **4K**. Im [Beispiel mit „Neonstadt“](screenshots/seedvault-transfer.png) geht die 4K-Fassung an die Instanz **4K** mit dem Profil **UHD Blu-ray + WEB** und dem Zielordner `/data/media/movies-4k`.

Pro Übernahme wählst du höchstens eine Radarr- und eine Sonarr-Instanz aus. Der Auflösungsfilter grenzt die Auswahl ein. Du entscheidest selbst, welche Instanz die Dateien erhält. SeedVault lädt die Profile und Ordner der Zielinstanz. Wählst du ein anderes Ziel als beim Abgleich, prüft SeedVault die gewählten Torrents vor der Bestätigung gegen diese Bibliothek. So kannst du auch eine **Andere Version** in einer zweiten Bibliothek prüfen, ohne die vorhandene Fassung zu ersetzen. Der nächste reguläre Abgleich verwendet wieder die gespeicherten Vorgaben.

Für Serien wählst du zusätzlich den Serientyp. Vorlagen wie **Anime** speicherst du pro Instanz und kannst sie im Dialog je Titel anpassen. Alle Staffeln derselben Serie teilen sich diese Auswahl. Bereits eingetragene Titel behalten ihren Pfad und ihr Profil. Offene Übernahmen bleiben an das bestätigte Ziel gebunden.

**Nach der Vorschau**

- Die Vorschau zeigt Quellen, Ziele, Begleitdateien und den vorgesehenen Kategoriewechsel. Sie gilt 15 Minuten und kann einmal bestätigt werden. Neue Titel werden ohne automatische Suche und zunächst ohne Überwachung angelegt. Eine bereits gelistete, identische Kopie kann der Checker nach erneuter SHA-Prüfung am bisherigen Pfad durch einen Hardlink ersetzen. Andere Versionen bleiben erhalten.
- **Videodateien** erhalten ihren Namen nach den Regeln von Radarr bzw. Sonarr. Die ursprüngliche Dateiendung bleibt auch in gemischten Staffelpacks erhalten. Die Vorschau zeigt das Schema und einen vorläufigen Dateinamen. „…“ steht für Angaben, die erst nach dem Einlesen verfügbar sind. Ist die Umbenennung im jeweiligen Dienst ausgeschaltet, bleibt der Torrent-Dateiname erhalten.
- Nach der Bestätigung legt SeedVault zunächst den Hardlink unter dem Originalnamen an. Nach dem Scan fragt es den endgültigen Dateinamen beim Dienst ab und passt nur den neu angelegten Bibliothekslink im gewählten Ordner an. Unter **Letzter Vorgang** siehst du den bestätigten Dateinamen. Torrent-Dateinamen und bestehende Bibliotheksnamen bleiben unverändert.
- Bei genau einem Film im Torrent übernimmt SeedVault vollständige NFOs und Untertitel als Hardlinks mit ihren Originalnamen, auch wenn sie anders heißen als die Videodatei. Der Checker legt einen vorhandenen Untertitelordner wie `Subs/de/` im Radarr-Filmordner mit derselben Schreibweise an. Bei aktiver Umbenennung verlinkt er die Begleitdateien erst, wenn Radarr den endgültigen Dateinamen bestätigt hat.
- Bei mehreren Filmen oder bei Serien prüft SeedVault weiterhin, zu welchem Video jede Begleitdatei gehört. NFOs behalten ihren Namen. Neue Untertitel folgen dem Namen der Videodatei und behalten Sprach- und Forced-Kennzeichen. In der Vorschau siehst du, welche Dateien der Checker auslässt. Belegte Dateien bleiben erhalten. IDX und SUB übernimmt SeedVault nur als vollständiges Paar.
- Bei einem belegten endgültigen Namen oder fehlender Scanbestätigung bleibt die Kategorie unverändert. Prüfe den Hinweis unter **Offene Übernahmen** und wähle nach der Klärung **Benennung fortsetzen**. SeedVault überschreibt keine fremden Dateien.
- Nach der Übernahme fordert der Checker einen neuen Bibliotheksscan für den Titel an. Erst wenn die Bibliothek alle zugehörigen Videos und der Checker die Hardlinks zur konkreten Torrent-Quelle bestätigen, darf der einzelne Torrent die Kategorie wechseln. Teilweise übernommene Staffelpacks behalten ihre Quellkategorie.
- Bei manueller Verwaltung bleibt der Speicherort gleich. Bei automatischer Verwaltung muss qBittorrent für den Kategoriewechsel auf **Torrent verschieben** eingestellt sein. Die Vorschau zeigt den erwarteten Zielordner. qBittorrent übernimmt die Verschiebung und die automatische Verwaltung bleibt aktiv.
- Der Zielordner muss innerhalb des freigegebenen Torrent-Ordners auf demselben Dateisystem liegen. Bei belegten Dateizielen oder einem von mehreren Torrents derselben Instanz gemeinsam genutzten Dateipfad bleibt der Wechsel offen. Nach dem Wechsel prüft SeedVault die Hardlinks am neuen Ort, einschließlich verlinkter NFOs und Untertitel. Die Bibliotheksdateien bleiben an ihrem Platz.
- Bei unklaren Einstellungen oder ausstehender Bestätigung findest du den Grund unter **SeedVault → Offene Kategoriewechsel**. Dort oder im zugehörigen **History**-Eintrag kannst du den Vorgang fortsetzen. Wähle bei älteren Übernahmen **Kategoriewechsel erlauben**, damit qBittorrent die Dateien bei Bedarf verschieben darf. Ein erneuter Import ist dafür nicht nötig.

### Offene Filmübernahmen prüfen

Ist der Film bereits in Radarr und steht der Torrent in der Zielkategorie? Klicke in **SeedVault** auf **Abgleichen**. SeedVault prüft den aktuellen Speicherort anhand des Torrent-Hashes. Stimmen der endgültige Dateiname in Radarr und alle vorgesehenen Hardlinks, verschwindet die offene Benennung. Die History bleibt erhalten. Du musst den Film dafür weder löschen noch neu importieren.

Zeigt Radarr denselben Pfad zweimal, prüft SeedVault, ob beide Einträge denselben Namen vorschlagen. Bei widersprüchlichen Angaben bleibt der Vorgang offen. Der Kategoriewechsel wartet auf einen eindeutigen Dateieintrag.

Fehlt der vorläufige Film-Hardlink, wähle **Benennung fortsetzen**. Wenn Radarr keine Filmdatei mehr meldet, der Zielpfad frei und die ursprüngliche Torrent-Datei unverändert und vollständig ist, erscheint **Hardlink wiederherstellen und fortsetzen**. Erst mit dieser Bestätigung legt SeedVault den Link erneut an.

## Hardlinks am einzelnen Film herstellen

Die Hardlink-Reparatur funktioniert mit beiden Torrent-Verbindungen. Bei einer **SHA-Kopie** eines ausgewählten Trackers erscheint **Hardlink herstellen** am Film. Die Richtung ist immer **qBittorrent-Quelldatei → Radarr-Zieldatei**. Der vorhandene Radarr-Pfad und Dateiname der Hauptfilmdatei bleiben exakt erhalten, insbesondere der vollständige Name einer MKV. Der Plan ergänzt auch eindeutig zugeordnete Untertitel und NFO-Dateien aus demselben Torrent. NFO-Dateien behalten im Radarr-Filmordner exakt ihren ursprünglichen Torrent-Dateinamen einschließlich Groß-/Kleinschreibung und Dateiendung. Untertitel erhalten zum Radarr-Filmnamen passende Sprach- und gegebenenfalls `forced`-Suffixe.

1. Falls am Film noch **SHA-Scan nötig** steht, zuerst den SHA-Scan dieses Films ausführen.
2. **Hardlink herstellen** wählen. Bei mehreren passenden ausgewählten Trackern die Quelle auswählen und **Plan prüfen** starten.
3. Die Vorschau zeigt für Filmdatei, Untertitel und NFO jeweils den exakten Quell- und Zielpfad sowie die Aktion: neuen Hardlink anlegen, eine separate Datei ersetzen oder eine bereits bestehende Verknüpfung beibehalten.
4. Erst **Hardlinks jetzt herstellen** führt die Änderungen aus. Der Plan gilt 15 Minuten und kann nur einmal angewendet werden. Beim Ausführen werden Zuordnung und Dateiinhalte erneut geprüft; danach meldet das Dashboard das verifizierte Ergebnis und aktualisiert den Film.

Die SHA-Prüfung vor dem Austausch liest die Dateien erneut und kann bei großen Filmen dauern. Die Vorbereitung lässt sich abbrechen. Während des kurzen Dateiaustauschs und des abschließenden Aufräumens ist Abbrechen gesperrt; die Oberfläche zeigt **Wird abgeschlossen …**.

Vorhandene Untertitel oder NFO-Dateien mit abweichendem Inhalt sind ein Konflikt und werden nicht überschrieben. Eine Hauptfilmdatei mit weiteren Hardlinks wird ebenfalls nicht durch eine andere Quelldatei ersetzt. Unvollständige Torrents, geänderte Dateien und nicht eindeutige Zuordnungen verhindern die Reparatur. Es werden keine Dateien aus RAR-, ZIP- oder anderen Archiven entpackt.

Beispielsweise bleibt `hafen-1080p.nfo` auch im Radarr-Filmordner `hafen-1080p.nfo`. Eine unter diesem Namen vorhandene identische Kopie wird als Hardlink eingebunden; ein bereits vorhandener Hardlink bleibt erhalten. Bei abweichendem Inhalt wird ein Konflikt gemeldet. Neue Reparaturpläne enthalten keine NFO-Löschaktionen. Bereits unter einem Filmnamen angelegte NFOs werden beim Update nicht automatisch umbenannt oder entfernt. Offene Reparaturjournale älterer Versionen können weiterhin sicher wiederhergestellt werden.

Die Reparatur erstellt zunächst temporäre Hardlinks auf dem tatsächlichen Dateisystem. Erst wenn die Vorbereitung erfolgreich ist, werden die vorgesehenen Radarr-Ziele ersetzt. Ein gemeinsamer `/data`-Mount allein garantiert unter Unraid noch keine möglichen Hardlinks: Quelle und Ziel müssen tatsächlich auf demselben geeigneten Dateisystem liegen. Die Linux-Rechte für UID/GID `99:100` müssen das Anlegen der Links und den Austausch im Zielordner erlauben.

Ein Journal unter `/config/repairs` und temporäre Sicherungen ermöglichen die Wiederherstellung bei einer Unterbrechung. Beim nächsten Start prüft die Anwendung offene Journale. Bei einem Konflikt bleiben die Sicherungen erhalten und weitere Reparaturen werden blockiert. Journale und Sicherungsdateien in diesem Fall **nicht manuell löschen**; zuerst den angezeigten Konflikt klären. Der normale Scan bleibt von der optionalen Schreibfunktion getrennt.

## Vorhandenen Film mit einer .torrent in qBittorrent aufnehmen

Beim Import merkt sich der Checker deine **zuletzt gewählte Kategorie je Torrent-Verbindung**. Beim nächsten Import wird sie wieder ausgewählt und ihr aktueller Speicherpfad übernommen. Ist ihr Pfad leer, kann der Qui-Modus den Basisordner und die Einstellung **By Tracker** der gewählten Instanz nutzen: beispielsweise `/data/torrents/cross-seed/BeispielTracker`. Zusätzliche Tags wählst du je Import. Ohne eindeutige Pfadzuordnung bleibt das Pfadfeld leer. Normale Bibliotheks- und SHA-Scans verlinken keine Dateien automatisch.

**Mit „qBittorrent direkt“ und „Qui“ verfügbar.** Im Qui-Modus spricht der Checker die native Qui-API für die ausdrücklich gewählte Instanz an. Er verwendet weder den qBittorrent-Proxy von Qui noch einen direkten qBittorrent-Zugang als Rückfall. Vorschau und Ergebnis nennen die verwendete Verbindung und bei Qui die Instanz-ID.

Der Film liegt bereits in Radarr, sein Torrent fehlt aber in qBittorrent: Am Film **.torrent importieren** öffnen und eine bereits vorhandene Original-`.torrent` auswählen. Die Richtung dieses Imports ist **Radarr-Quelldateien → Torrent-Zielordner**; Radarr-Dateinamen und Inhalte bleiben erhalten.

**Beim Auslesen der `.torrent` und beim Erstellen der Vorschau kontaktiert der Checker keine Tracker.** Er liest die Metadaten und lokalen Dateien und fragt Radarr sowie die gewählte Torrent-Verbindung ab – qBittorrent direkt oder Qui für die ausgewählte Instanz. Erst nach deiner Bestätigung wird die `.torrent` an qBittorrent übergeben. Ab dem Hinzufügen ist qBittorrent gemäß seiner eigenen Konfiguration für die weitere Netzwerk- und Trackerkommunikation verantwortlich.

1. Eine **vorhandene qBittorrent-Kategorie** oder **Keine Kategorie** wählen. Die Auswahl wird automatisch im Checker gespeichert, getrennt nach direkter qBittorrent-Verbindung beziehungsweise Qui-Adresse und Instanz. Sie bleibt auch nach Browser- oder Checker-Neustart erhalten. Optional mehrere vorhandene **Tags** markieren. Neue Kategorien und Tags vorher in qBittorrent/Qui anlegen.
2. Der von der gewählten Kategorie gemeldete **Speicherpfad wird automatisch übernommen**, sofern er absolut ist und innerhalb von `TORRENT_ROOT` liegt. Ist der Kategoriepfad leer, liest der Qui-Modus die Hardlink-/Reflink-Einstellung der gewählten Instanz: Bei **By Tracker**, genau einem gültigen Basisordner und eindeutiger Tracker-Zuordnung wird dessen Qui-Anzeigename als Unterordner übernommen. Der Checker verwendet Quis Zeichenbereinigung für Ordnernamen. Suchtreffer verwenden ihre geprüfte Tracker-/Indexer-Zuordnung; bei einer manuell gewählten `.torrent` werden nur die Metadaten an den Checker übertragen und ihre Tracker-Adressen lokal zugeordnet, ohne Tracker-Anfrage. Ungültige Kategoriepfade, mehrere Basisordner, unbekannte Tracker oder mehrdeutige Zuordnungen erfordern einen manuellen Pfad. Mit **Speicherpfad erneut übernehmen** kannst du die aktuelle Regel neu lesen; manuelle Änderungen bleiben sonst für diesen Import erhalten. Es gibt keinen voreingestellten Upload- oder globalen Ersatzpfad.
3. **Datei hochladen & Plan prüfen** überträgt die `.torrent` an deinen Checker, liest alle benötigten lokalen Dateien und vergleicht ihre Inhalte mit den zugehörigen Pieces der `.torrent`. Fehlende NFOs und Untertitel dürfen zusammen höchstens 1 % des Inhalts ausmachen und keine Pieces mit vorhandenen Dateien teilen. Ein mehrteiliger Torrent erhält seinen Original-Hauptordner unter dem gewählten Zielpfad; bei einer einzelnen Datei liegt der Originaldateiname direkt dort. Die Vorschau zeigt jeden vollständigen Quell- und Zielpfad sowie Kategorie und Tags.
4. Erst **Hardlinks anlegen & in qBit übernehmen** erstellt die Links und fügt die `.torrent` gestoppt hinzu. Vor der erneuten qBittorrent-Prüfung bestätigt der Checker den gestoppten Zustand und wartet gegebenenfalls laufende Prüfungen ab. Nach der Datenprüfung müssen alle verknüpften Dateien vollständig sein und mindestens 99 % des gesamten Torrents vorliegen. Nur ausdrücklich im Plan aufgeführte fehlende NFOs und Untertitel sind erlaubt. Dann startet der Checker genau diesen Torrent einmalig mit einem normalen Startbefehl und bestätigt den Zustand erneut. qBittorrents Warteschlangenregeln bleiben aktiv. Ergebnis und History zeigen den bestätigten Start sowie gegebenenfalls noch fehlende NFOs und Untertitel. Unter 99 %, bei unvollständiger Filmdatei oder unklarer Prüfung gibt es keinen automatischen Start. Die Hauptfilmdatei muss unabhängig davon exakt dieselbe Größe wie im Torrent haben. Bei einer Abweichung nennt die Meldung beide Größen und die Differenz in Byte; fehlende oder mehrere Hauptvideos werden gesondert erklärt. Suchtreffer-Größen sind noch kein Nachweis für die Größe der Hauptdatei in der `.torrent`.

Die gespeicherte Kategorie und die Tag-Regeln der Instanz werden wiederverwendet. Zusätzlich ausgewählte Tags und manuelle Pfadänderungen gelten für diesen Import. Eine gelöschte Kategorie wird mit Hinweis angezeigt und weder ausgewählt noch durch eine andere ersetzt. **Keine Kategorie** speichert eine leere Auswahl. Ein Importplan gilt 15 Minuten und lässt sich nur einmal anwenden. Während der Vorbereitung kann abgebrochen werden. Nach Übergabe an qBittorrent wird der Vorgang noch bestätigt; Abbrechen ist dann gesperrt.

Voraussetzungen sind aktivierte Schreibfunktionen unter **Settings**, ein beschreibbarer gemeinsamer `/data`-Mount und **qBittorrent 5 mit WebAPI ab 2.11**. Automatische Torrent-Verwaltung bleibt für den importierten Torrent aus, damit der ausdrücklich gewählte Pfad erhalten bleibt. Das globale Anhängen von `.!qB` an unvollständige Dateien und externe Programme beim Hinzufügen/Abschluss müssen für den Import deaktiviert sein; sonst erscheint vor dem Anlegen der Links eine Erklärung.

Für den **Import über Qui** benötigt der API-Key **Instances → Read** zum Lesen von qBittorrent-Version und Voreinstellungen sowie **Torrents → Write** zum gestoppten Hinzufügen, erneuten Prüfen, anschließenden Starten und gegebenenfalls Stoppen. `Torrents → Write` schließt den Lesezugriff ein; `Settings → Read` wird zusätzlich für die bereits beschriebenen Trackergruppen verwendet. Ein Proxy-Key ist nicht nötig. Qui muss dieselben Zielpfade in der ausgewählten Instanz verwenden können.

Unterstützt werden v1-Torrents mit einer eindeutigen Hauptfilmdatei, bis zu 256 Dateien und maximal 16 MiB Metadaten. Reine v2-, Hybrid- und Padding-Torrents werden abgelehnt. Die Hauptdatei muss aus dem ausgewählten Radarr-Filmordner stammen. Für [Begleitdateien gelten dieselben Prüfungen](#dateiprüfung-bei-cross-seeds) wie bei der Cross-Seed-Suche. Im Ziel erhalten alle Dateien ihre Originalnamen aus dem Torrent. Bestehende Dateien bleiben unverändert.

Nur fehlende NFOs und Untertitel darf qBittorrent nachladen. Sie stehen einzeln in der Vorschau und erhalten keinen Hardlink. Zusammen dürfen sie höchstens 1 % des Inhalts ausmachen und keinen Prüfblock mit einer vorhandenen Datei teilen. Fehlende Samples oder weitere Extras, unklare Zuordnungen, abweichende Inhalte, unsichere Pfade und fremde Dateien am Ziel sperren den Import. SeedPatrol entpackt keine Archive.

Fehler vor der qBittorrent-Übergabe nehmen ausschließlich unveränderte, gerade selbst angelegte Links zurück. Sobald die Anlage qBittorrent erreicht haben könnte, bleiben Links und ein Journal unter `/config/imports` zur Prüfung erhalten; ein unklarer Zustand wird nicht als Erfolg gemeldet. Ein vollständig gespeichertes, eindeutig zugeordnetes Journal sperrt den betroffenen Film, Torrent-Hash und überlappende Dateipfade bzw. Inodes. Unabhängige Filme können weiter importiert werden. Der konkrete Fehlergrund erscheint bei **Import prüfen** und in der History. Den betroffenen Torrent und seine Dateien vor einem erneuten Versuch klären; ein ungeklärter Import wird nicht wiederholt. Alte Journale aus Version 0.10.0 und früher, beschädigte Journale, unbestätigte Schreibvorgänge sowie übergreifende Dateisystem- oder Konfigurationsfehler bleiben zur manuellen Prüfung global gesperrt. Der normale Scan bleibt verfügbar. Ein erfolgreicher Import aktualisiert nur den gewählten Film; andere Ergebnisse und der Zeitpunkt des vollständigen Bibliotheksscans bleiben erhalten.

Wenn qBittorrent bereits **100 %** meldet, der Import aber beim Recheck, bei der abschließenden SHA-Prüfung oder Startbestätigung fehlgeschlagen ist, öffne seinen Eintrag unter **History → Details → Import erneut prüfen & starten**. Der Checker prüft das zugehörige Journal, die gebundene Torrent-Verbindung, den exakten Speicherpfad, alle Dateien und die vollständigen SHA-Nachweise der Hardlinks erneut. Für diese Wiederaufnahme müssen auch NFOs und Untertitel vollständig sein. Erst danach wird der vorhandene Torrent normal gestartet und seine Importsperre aufgehoben. Bereits gestartete Torrents werden erkannt und ebenfalls geprüft. Es werden weder Torrents erneut hinzugefügt noch Dateien neu verlinkt; Kategorie, Tags und Pfade bleiben erhalten. Frühere Fehler bleiben als Verlauf sichtbar, die Wiederaufnahme erhält einen eigenen Eintrag. Während eines anderen Vorgangs ist der Button gesperrt. Die Prüfung läuft nach dem Schließen des Dialogs oder Browsers weiter.

Eine laufende oder eingereihte qBittorrent-Prüfung darf beim Import jetzt bis zu **30 Minuten** dauern. Ohne sichtbaren Prüfzustand bleibt die Frist bei zwei Minuten; eine alleinige 100-%-Anzeige ersetzt im automatischen Import keinen beobachteten Prüfzyklus. Für solche bereits vollständigen Torrents ist die ausdrückliche Wiederaufnahme vorgesehen: Sie prüft die gespeicherten Inhaltsnachweise frisch, ohne eine neue Prüfung in qBit anzustoßen. Falls qBit noch prüft, wartet die Wiederaufnahme lesend und abbrechbar bis zu 30 Minuten. Ein Abbruch beendet nur dieses Warten und verändert den Torrent nicht.

Eine Änderung von Zeitstempeln während der abschließenden SHA-Prüfung wird nicht mehr sofort als endgültiger Fehler behandelt: Nur wenn Identität, Größe und der vollständig gelesene SHA-Inhalt bereits passen, liest der Checker die Datei nach einer kurzen Pause genau einmal komplett neu. Erst ein stabiler zweiter Durchlauf erlaubt den Start. Wiederholte Änderungen, andere Inhalte oder ausgetauschte Dateien lassen den betroffenen Import weiterhin zur Prüfung offen.

## Cross-Seeding mit Qui

Die gezielte Suche verwendet die **Torznab-Such-API von Qui**. Für jede Anfrage erhält Qui eine ausdrückliche, nichtleere Liste von Indexer-IDs. Erst die Inhaltsprüfung kann die Eignung eines Treffers bestätigen.

**Qui 1.38.0** kann ungeeignete Indexer schon vor der Suche aussortieren. Der Checker wertet die von Qui gemeldeten Kategorien und Suchfunktionen für Filme (2000) und Serien (5000) aus. Meldet Qui einen ausgelassenen oder nicht antwortenden Indexer oder kann der Checker ihn anhand dieser Angaben erkennen, erscheint **Suche unvollständig** mit dem Grund. Treffer der übrigen Indexer bleiben sichtbar. Ein unvollständiger Durchlauf startet keinen automatischen Import. Wenn kein Indexer geeignet ist, wird keine Suchanfrage gesendet. Ohne Angaben zu Kategorien und Suchfunktionen kann der Checker nur die Rückmeldung von Qui auswerten.

1. In Qui die Such-Indexer aus Prowlarr oder Jackett hinterlegen und aktivieren.
2. Unter **Settings → Verbindungen → Qui** im Checker URL (zum Beispiel `http://qui.example:7476`), API-Key und Zielinstanz speichern. Der Key benötigt **Indexer → Read**, zusätzlich die oben beschriebenen Rechte für Torrent-Zugriff und Import.
3. Auf **Tracker** die Such-Indexer laden und jeder gewünschten Trackergruppe ihre passenden Qui-Indexer zuordnen. Diese Zuordnung wird lokal gespeichert und verändert Qui nicht. Die API liefert Trackergruppen und Such-Indexer getrennt; ähnliche Namen werden deshalb nicht ungeprüft gleichgesetzt.
4. Die gewünschten Tracker auswählen. Fehlende Zuordnungen oder nicht mehr verfügbare beziehungsweise deaktivierte Indexer verhindern den Start; der Checker weicht niemals auf alle Indexer aus.
5. **Cross-seed Prüfung** am Film oder den Sammelbutton anklicken. Die Suche übernimmt die gewählten Tracker und gespeicherten Zuordnungen direkt. Es gibt keine zweite Trackerwahl oder Startbestätigung. Nur bei fehlender Zuordnung ist einmalig die Einrichtung erforderlich.

### Netzwerkablauf der Cross-Seed-Suche

Bei einer **Prowlarr-/Jackett-Anbindung** läuft die automatische Suche über diese Dienste:

```mermaid
flowchart LR
    C[Checker] -->|Filmdaten und ausgewählte Indexer| Q[Qui]
    Q -->|Torznab-Suche| P[Prowlarr oder Jackett]
    P -->|Suchanfrage| T[Ausgewählte Tracker]
```

Bei Filmen übergibt der Checker den **Radarr-Filmtitel** sowie vorhandene **Jahreszahl, IMDb-ID und TMDb-ID** an Qui. Bei Serien sendet er den **Serientitel**, die vorhandene **TVDb-ID**, die Staffel und bei einer Einzelsuche die Folgennummer. Prowlarr oder Jackett fragt die ausgewählten Tracker mit den dort eingerichteten Zugängen ab. Die Ergebnisse kommen über Qui zurück. Auch Qui-native Indexer können Kandidaten liefern.

Die Suche filtert zunächst nicht nach Auflösung, Codec oder Release-Gruppe. Direkt nach jeder Filmabfrage lädt der Checker die verfügbaren `.torrent`-Metadaten über den konfigurierten Prowlarr-/Jackett-Server. Er vergleicht die exakte Hauptfilmgröße mit der lokalen Datei und prüft bei passender Größe deren vollständigen Inhalt anhand der Torrent-Prüfsummen. Der separat installierte **cross-seed-Dienst** wird in diesem Ablauf nicht aufgerufen.

**Eine selbst hochgeladene `.torrent` auslesen** ist ein anderer Vorgang: Ihre Tracker-Adressen und Prüfsummen werden lokal gelesen, ohne Suchanfrage an einen Tracker. Nach der bestätigten Übernahme in qBittorrent richtet sich dessen Trackerkommunikation nach seiner eigenen Konfiguration.

### Direkte qBittorrent-Verbindung oder Qui

Die Einstellung für die **Torrent-Verbindung** bestimmt, wie der Checker Torrents, Dateien, Kategorien und Tags liest beziehungsweise Importe übergibt. Die **automatische Suchfunktion** benötigt unabhängig davon eine konfigurierte Qui-Anbindung:

| Einrichtung im Checker | Torrent-Verwaltung und Import | Automatische Tracker-Suche |
| --- | --- | --- |
| qBittorrent direkt, ohne Qui | Direkt über die qBittorrent-WebAPI | Nicht verfügbar; eine vorhandene `.torrent` kann manuell bereitgestellt und geprüft werden |
| qBittorrent direkt, Qui zusätzlich konfiguriert | Direkt über die qBittorrent-WebAPI | Über Qui und die zugeordneten Such-Indexer |
| Qui als Torrent-Verbindung | Über die ausgewählte qBittorrent-Instanz in Qui | Über Qui und die zugeordneten Such-Indexer |

**Ohne Qui** funktionieren Bibliotheks-/Hardlink-Abgleich, SHA-Prüfungen, optionale Hardlink-Reparaturen und geprüfte manuelle Torrent-Importe weiterhin. Der Checker liest dabei die Tracker-Adressen vorhandener Torrents aus qBittorrent; daraus entsteht keine Suche auf deren Webseiten. Eine eigenständige Prowlarr-/Jackett-Suche ohne Qui oder die Nutzung von qBittorrents Suchplugins ist derzeit nicht implementiert.

### Gefilterte Treffer mit Qui prüfen

Mit **Cross-Seeds prüfen** oben rechts auf der Radarr-Seite startest du die Suche für alle gefilterten Filme. Die Tracker-Auswahl, die Regel „mindestens einer“ oder „alle“, der Status, die Release-Gruppe und die Titelsuche bestimmen den Umfang. Im [Beispiel mit der Gruppe Atlas](screenshots/release-filter.png) bleiben zwei von sechs offenen Filmen übrig. SeedPatrol prüft beide, auch wenn gerade nur ein Cover sichtbar ist. Ohne Treffer ist die Schaltfläche deaktiviert. Der **SHA-Tiefenscan** umfasst weiterhin die gesamte Bibliothek.

Filmkennungen, Tracker und Indexer werden beim Klick festgehalten und vor der Suche intern geprüft. Spätere Änderungen an Suche, Status oder Tracker-Auswahl erweitern den Auftrag nicht. Die Suche läuft Film für Film; Fortschritt und Ergebnisse stehen im Suchdialog, abgeschlossene Filmergebnisse zusätzlich in **History**. Die Ergebnisliste zeigt ausschließlich Filme mit mindestens einem Kandidaten. Der Fortschrittszähler berücksichtigt weiterhin alle ausgewählten Filme; eine laufende oder unvollständige Suche wird auch bei leerer Trefferliste entsprechend gekennzeichnet. Das Öffnen oder Aktualisieren eines gespeicherten Ergebnisses startet keine neue Suche. **Erneut suchen** ist eine ausdrückliche neue Suchaktion.

**Suche stoppen** beendet weitere Filmabfragen und Dateiprüfungen. Eine bereits laufende Netzwerkanfrage kann bis zur nächsten Antwort beziehungsweise ihrem Timeout dauern; beim Lesen lokaler Dateien wird regelmäßig auf Abbruch geprüft. Bereits fertige Prüfergebnisse bleiben erhalten, offene Prüfungen werden als abgebrochen gekennzeichnet. Das Schließen während der Vorbereitung verhindert den anschließenden Suchstart; eine bereits gestartete Suche läuft beim Schließen weiter. Nach einem Checker-Neustart bleibt ein unterbrochener Auftrag unterbrochen; es werden keine Suchen automatisch erneut gesendet. Bei Teilantworten und Fehlern steht ausdrücklich, dass das Ergebnis unvollständig ist.

### Unvollständige Cross-Seed-Suchen

Bei einem Qui-Suchlimit (HTTP 429) zeigt SeedPatrol die Wartezeit an und wiederholt die abgewiesene Anfrage bis zu dreimal. Gibt Qui keine Wartezeit vor, wartet SeedPatrol 30, 60 und 120 Sekunden. Mit **Suche stoppen** kannst du die Pause abbrechen. Hält das Limit an oder verlangt Qui mehr als 15 Minuten Wartezeit, endet der Durchlauf mit einem Teilergebnis. Der automatische Import bleibt dann gesperrt.

Im Suchdialog siehst du gleiche Fehler einmal mit der Zahl der betroffenen Dateien. Über **Nur unvollständige erneut suchen** startest du für die offenen Dateien einen eigenen Durchlauf mit den ursprünglichen Trackern. Eine vollständig bearbeitete Suche ohne passenden Treffer gilt als abgeschlossen. Waren bei Sonarr nur Einzelfolgen offen, überspringt SeedPatrol die Paketabfragen. **Nur Staffelpacks** bleibt auch bei der Wiederholung aktiv, wenn du diese Option ursprünglich gewählt hast.

Die bisherigen Treffer kannst du in der **History** nachlesen. Wenn du die Suche von Hand wiederholst, gib den automatischen Import bei Bedarf für diesen neuen Auftrag frei. Die Einstellungen im Zeitplan bleiben dabei unverändert.

### Kandidaten prüfen und importieren

Die Treffer zeigen Titel, Such-Indexer, Torrent-Größe und verfügbare Seederzahlen. Über den Kandidaten steht **Deine Datei** mit dem Dateinamen, der exakten Filmdatei-Größe, verfügbaren Formatangaben und einem Radarr-Link aus dem letzten Bibliotheksscan. Der Scanzeitpunkt kennzeichnet den Stand; das gilt auch beim Öffnen älterer History-Einträge und ist kein rückwirkender Dateinachweis. Fehlende Dateiangaben werden ausdrücklich als nicht verfügbar angezeigt. Die Torrent-Gesamtgröße kann zusätzlich Begleitdateien enthalten. Ein ähnlicher Dateiname oder dieselbe Größe bestätigt noch keine Inhaltsgleichheit.

Die automatische Inhaltsprüfung liest ausschließlich vorhandene Dateien und funktioniert auch mit schreibgeschütztem Datenordner und deaktivierten Schreibfunktionen. Sie benötigt weder Kategorie noch Zielpfad und fügt selbst keine Torrents hinzu. Die Kandidaten werden nacheinander geprüft; passende Größen können einen vollständigen Lesevorgang pro Kandidat erfordern. Der Dialog zeigt Kandidaten- und Bytefortschritt. Ein optionaler automatischer Import beginnt erst danach.

| Ergebnis | Bedeutung |
| --- | --- |
| **Inhalt bestätigt** | Die gesamte Hauptfilmdatei und alle zugeordneten vorhandenen Dateien stimmen mit den Torrent-Pieces überein. Bestätigte Treffer stehen zuerst. |
| **Passt nicht** | Die Hauptfilmgröße oder ein geprüftes Torrent-Piece weicht ab. Der Grund steht am Treffer; sein Importbutton ist deaktiviert. |
| **Nicht vollständig prüfbar** | Etwa fehlende Metadaten, ein nicht unterstütztes Torrentformat, unklare Begleitdateien oder während der Prüfung veränderte Dateien. Das ist kein Nachweis für einen anderen Film. |
| **Prüfung abgebrochen** | Die Prüfung wurde gestoppt oder durch einen Neustart unterbrochen. Es gibt keinen vollständigen Inhaltsnachweis. |

### Dateiprüfung bei Cross-Seeds

Öffne **Dateiprüfung** am Suchtreffer oder in der History. Der Prozentwert zeigt, wie viele Bytes des gesamten Torrents durch vollständige, übereinstimmende Prüfblöcke bestätigt sind. Für jedes Video, jede NFO, jeden Untertitel, jedes Sample und weitere Extras siehst du die erwartete Größe, die Anzahl möglicher Quellen und das Prüfergebnis. Bei großen Paketen zeigt SeedPatrol einen Auszug mit bis zu 32 Dateien und bevorzugt ungeklärte Fälle.

- **Umbenannte Dateien** erkennt SeedPatrol auch bei anderer Großschreibung. Bei mehreren gleich großen Kandidaten prüft es die passenden Torrent-Blöcke. Bleibt die Zuordnung mehrdeutig, ist die Übernahme gesperrt.
- **Verknüpfte Torrents** kommen als zusätzliche Quelle infrage, wenn im Medienordner eine Begleitdatei fehlt, ihre Prüfsumme abweicht oder sich die Datei nicht eindeutig zuordnen lässt. SeedPatrol fragt über die gewählte Verbindung bis zu 16 passende vollständige Torrents ab. Das zugehörige Video muss mit dem ausgewählten Film oder der passenden Folge per Hardlink verbunden sein. Die Begleitdatei muss zum gemeldeten Torrent-Inhalt gehören.
- **Fehlende Dateien** verhindern die Prüfung aller Blöcke, die ihre Bytes benötigen. Fehlt etwa ein Sample, kann der Hauptfilm bereits vollständig bestätigt sein. Teilen sich Filmende und Sample einen Block, bleibt dieser Abschnitt des Films offen. In beiden Fällen bleibt der Import gesperrt.

In Radarr und Sonarr stehen Filme, Folgen und Pakete mit bestätigten Treffern oben. Die grüne Markierung **Inhalt bestätigt** steht direkt neben dem Titel. Bei mehreren Kandidaten siehst du dort, wie viele davon passen. Mit **Nur bestätigte Treffer** blendest du alle anderen Releases aus. Die Zahl entspricht der Anzahl bestätigter Kandidaten in der Übersicht.

**Nur NFO-Konflikte** zeigt jede betroffene Gruppe einmal. Du brauchst keinen eigenen NFO-Scan. Die beiden Filter wechseln einander ab und ändern nur die Anzeige. Der automatische Import behält seinen bisherigen Umfang.

- **Bestätigt** bedeutet, dass nur vorhandene NFOs abweichen und alle anderen Dateien vollständig bestätigt sind.
- **Wahrscheinlich** bedeutet, dass Video und NFO einen ungeklärten Prüfblock teilen. Mindestens 99 % jedes betroffenen Videos sind bestätigt. Auch ein Fehler im restlichen Video ist möglich.

Für die srrDB-Suche verwendet SeedPatrol bevorzugt den Release-Namen aus der geprüften Torrent-Datei. Fehlt ein geeigneter Name, etwa bei älteren Ergebnissen, steht im Feld **Release-Name für srrDB** der Titel des Indexers. Du kannst dort den exakten Namen einfügen. Eine erkannte Release-Gruppe muss gleich bleiben. Die Korrektur selbst ändert weder den angezeigten Treffer noch deine Dateien.

Erst ein Klick auf **Auf srrDB suchen** sendet den Namen an srrDB. Bei einem Treffer siehst du Dateiname, Größe, CRC32 und den Downloadlink für den Browser. Fehlt der Eintrag, kannst du mit **Release-Namen kopieren** anderswo suchen.

#### Film-NFO aus srrDB ersetzen

1. Öffne in Radarr nach einer Cross-Seed-Suche den Treffer mit NFO-Konflikt. Wähle **Auf srrDB suchen**.
2. Bei passender Größe kannst du **NFO laden und prüfen** wählen. Dieser Klick gibt auch den automatischen Austausch bei erfolgreicher Prüfung frei. SeedPatrol lädt die NFO vorübergehend in den Filmordner, prüft Größe und CRC32 und vergleicht alle Dateien gemeinsam mit den Torrent-Prüfsummen. Die bisherige NFO bleibt währenddessen an ihrem Platz.
3. Erst bei vollständiger Übereinstimmung ersetzt SeedPatrol die bisherige NFO. Sie muss die einzige NFO direkt neben dem Film sein und darf keine weiteren Hardlinks haben. Bei Abbruch, geänderten Dateien oder fehlender Übereinstimmung bleibt sie erhalten.
4. Im Filmordner trägt die neue NFO den angezeigten **Originalnamen aus srrDB**. Dieser darf mit dem bisherigen Namen übereinstimmen. Andere Dateien überschreibt SeedPatrol nicht. Beim späteren **Torrent-Import** erhält der Hardlink den Dateinamen aus dem Torrent.

Während der Prüfung enthält `.seedpatrol-…tmp` den **neuen Download**. Nach dem Austausch vergleicht SeedPatrol die abgelegte NFO noch einmal mit diesem Download. Bleibt die temporäre Datei liegen, entfernt SeedPatrol sie nur, wenn sie unverändert zum aktuellen Vorgang gehört und keine weiteren Hardlinks hat. Bei unklarer Zuordnung oder einem Fehler beim Aufräumen zeigt SeedPatrol den Dateinamen als Warnung an. Der bestätigte Treffer bleibt erhalten. Dateien früherer Versuche bleiben unangetastet.

Für den Austausch brauchst du aktivierte Schreibfunktionen, einen schreibbaren Filmordner und einen aktuellen Radarr-Treffer mit genau einer Torrent-NFO bis 1 MiB. Nach einem Neustart oder bei abgelaufener Freigabe starte die Cross-Seed-Suche für diesen Film erneut. In der History und für Sonarr bleibt der manuelle Download verfügbar.

### Prüfergebnis für den Import nutzen

Die Teilprüfung dient der Diagnose. Für die Übernahme müssen alle zu verlinkenden Daten vollständig mit den v1-Prüfsummen übereinstimmen. Fehlen ausschließlich NFOs oder Untertitel, greift bei manuell gestarteten Suchen die [1-%-Regel für fehlende Begleitdateien](#vorhandenen-film-mit-einer-torrent-in-qbittorrent-aufnehmen). Beim [Auto-Import nach geplanter Suche](#auto-import-nach-geplanter-suche) müssen auch NFOs und Untertitel vollständig bestätigt sein.

**Import vorbereiten** öffnet bei bestätigten Kandidaten die bestehenden Optionen für Kategorie, Tags und Zielpfad. Bei noch ungeprüften beziehungsweise nicht vollständig prüfbaren Treffern heißt der Button **Treffer prüfen**. Vor dem Anlegen von Hardlinks werden die aktuellen Dateien erneut vollständig geprüft; ein gespeicherter Trefferstatus ersetzt diese Prüfung nicht. Erst deine Bestätigung übernimmt den geprüften Plan. Nach der qBittorrent-Datenprüfung startet der importierte Torrent automatisch ab 99 %, sofern alle verknüpften Dateien vollständig sind. Ausschließlich im Plan aufgeführte fehlende NFOs und Untertitel dürfen nachgeladen werden.

Qui 1.37.0 bietet keinen separaten Download-Proxy für die Metainfo eines Suchtreffers. Der Checker lädt die `.torrent` daher ausschließlich über die von Qui gelieferte Referenz beim konfigurierten **Prowlarr-/Jackett-Server**. Er akzeptiert nur passende Downloadpfade des zugeordneten Indexers, keine Weiterleitungen oder fremden Server und gibt seinen Qui-Key dabei nicht weiter. Fehlende Downloadreferenzen, Magnetlinks, zusätzliche HTTP-Anmeldungen und nicht unterstützte Downloadquellen können eine manuelle `.torrent`-Auswahl nötig machen. Vor dem Import werden auch die Announce-Domains der Datei mit der gewählten Trackergruppe verglichen.

Downloadreferenzen bleiben serverseitig und verfallen spätestens nach 24 Stunden beziehungsweise bei einem Neustart oder einer Änderung der Zuordnung. Vor dem Download werden Quelle und Zuordnung erneut geprüft. Prüfergebnis, Grund und Prüfzeitpunkt bleiben in History sichtbar; sie gelten für den damaligen Dateistand. Für einen späteren Import gegebenenfalls erneut suchen. Alte Ergebnisse ohne Inhaltsprüfung bleiben als ungeprüft gekennzeichnet. Das Öffnen eines gespeicherten Ergebnisses startet weder Suche noch Dateiprüfung. Nicht verfügbare oder gekürzte Einzelergebnisse werden gekennzeichnet.

### Bestätigte Treffer nach Abschluss automatisch hinzufügen

Für wiederkehrende Importe verwendest du den [Zeitplan der Instanz](#auto-import-nach-geplanter-suche). Für eine **manuell gestartete Suche** gilt die Freigabe einmalig.

Im Suchdialog unter **Automatisch hinzufügen → Automatischen Import einrichten** wählst du eine vorhandene **Kategorie** und optional **Tags**. Die gespeicherte Kategorie dieser Torrent-Verbindung wird vorausgewählt. Du kannst die Freigabe während der Suche oder nach ihrem Abschluss erteilen. Der Import beginnt erst nach vollständiger Suche und Inhaltsprüfung. Über den zugehörigen History-Eintrag kannst du den Dialog der gesamten Suche wieder öffnen.

Bei Radarr übernimmt der Checker pro Film und zugeordnetem Tracker höchstens einen bestätigten Treffer. Bei [Sonarr haben Pakete Vorrang](#sonarr-treffer-automatisch-hinzufügen). Bereits im Client vorhandene Torrents werden ausgelassen. Vor jedem Import kontrolliert der Checker die Metadaten, Dateien, Verbindung, Kategorie, Tags und den Zielpfad erneut. Für Hardlinks, Wiederherstellungsjournal und Datenprüfung in qBittorrent nutzt er denselben Ablauf wie beim manuellen Import.

Der Zielpfad stammt aus der gewählten Kategorie oder – im Qui-Modus bei leerem Kategoriepfad – aus dem bestätigten Qui-Basisordner mit **By Tracker**. Beispiel: `/data/torrents/cross-seed/BeispielTracker`. Die bei Aktivierung aufgelösten Regeln werden für diesen Auftrag festgehalten. Ein fehlender oder mehrdeutiger Zielpfad führt zum Auslassen des Kandidaten. Geänderte Freigaben werden nicht still übernommen. Es gibt keinen voreingestellten Uploadordner.

Abgebrochene, unvollständige oder durch einen Serverneustart unterbrochene Suchen lösen keinen automatischen Import aus. **Weitere Imports stoppen** beendet die Warteschlange nach einer eventuell noch laufenden Übergabe an den Client. Ist ein unklarer Import im Journal sicher erfasst, markiert der Checker den Treffer mit **Import prüfen**. Er überspringt weitere Treffer für die betroffenen Filme oder Episodendateien auf allen Trackern und fährt mit unabhängigen Treffern fort. Jeder Torrent-Hash wird höchstens einmal pro Auftrag versucht. Bei übergreifenden Verbindungs- oder Schreibproblemen, einem unlesbaren Journal oder nicht speicherbaren Ergebnissen hält die Warteschlange an. Nach einem Serverneustart werden keine Importe automatisch wiederholt.

**Seitenwechsel und Browser schließen:** Bereits gestartete Scans, Inhaltsprüfungen und Importe laufen auf dem Server weiter. Der Wechsel zwischen Radarr, Sonarr, Tracker, History und Settings sowie das Schließen eines Dialogs, Tabs oder Browserfensters beendet keinen Auftrag. Beim erneuten Öffnen zeigt der Checker den aktuellen Fortschritt bzw. das gespeicherte Ergebnis. Nur die ausdrücklichen Stopp-/Abbruch-Schaltflächen halten weitere Arbeit an. Ein Neustart oder Stopp des Containers bzw. Python-Prozesses unterbricht dagegen den Serverauftrag.

Ergebnis und Gründe stehen am Kandidaten. Einzelne Importvorgänge stehen zusätzlich in **History**. Nach erfolgreicher Übernahme startet der Torrent wie beim manuellen Import erst nach der Client-Datenprüfung ab 99 %, wenn alle Videos und verlinkten Begleitdateien vollständig sind. Nur vorgemerkte fehlende NFOs und Untertitel dürfen nachgeladen werden. Bereits vorhandene Torrents werden weder umsortiert noch gestartet.

### Bereits bestehende Directory-Scan-Aufträge

Vor 0.9.0 gestartete Qui-Ordnerscans werden weiterhin über ihren bekannten Auftrag beobachtet. Ihre ursprüngliche Warteschlange, Bestätigungen und gespeicherten Übernahmeergebnisse bleiben erhalten. Sie verwenden weiterhin **Quis globale Indexer- und Übernahmeeinstellungen**; die neue lokale Tracker-Auswahl ändert bereits beauftragte Suchen nicht. Ein Fortsetzen einer alten Warteschlange wird ausdrücklich als bisheriger Ablauf angezeigt und verlangt eine neue Bestätigung.

Bei unklarem Übergabestatus wird kein Ordnerscan automatisch erneut gestartet. **Überwachung beenden** beendet nur die lokale Anzeige; ein bereits laufender Auftrag muss gegebenenfalls direkt in Qui geklärt werden. Der Checker verändert keine globalen Qui-Einstellungen und schaltet keine Indexer vorübergehend ab.

Alte History-Ergebnisse zeigen die von Qui aufgezeichneten Übernahmeversuche, neue Suchergebnisse zeigen Kandidaten mit ihren verfügbaren Inhaltsprüfungen. Eine leere Ergebnisliste ist kein Beweis, dass ein Film auf dem Tracker nicht existiert.

Nach einer erfolgreichen Übernahme aktualisiert ein normaler Bibliotheksscan die tatsächlichen Hardlink-Labels. Der Checker ersetzt diese Dateisystemprüfung nicht durch Qui-Zähler.

[Qui Such-API](https://github.com/autobrr/qui/blob/v1.37.0/internal/api/handlers/jackett.go) · [Qui Directory Scanner](https://getqui.com/docs/features/cross-seed/dir-scan/) · [Qui API-Berechtigungen](https://getqui.com/docs/api/permissions/)

## Orbit und Covergröße

Die Oberfläche verwendet durchgehend das Design **Orbit**. In [Radarr](screenshots/dashboard.png), [Sonarr](screenshots/sonarr.png) und [SeedVault](screenshots/seedvault.png) findest du den Stand des letzten Scans oder Abgleichs oben im Kopfbereich. Darunter kannst du die Ergebnisse filtern und die Covergröße in fünf Stufen anpassen. Der Browser merkt sich die Auswahl. In SeedVault kannst du außerdem zwischen **Cover** und **Liste** wechseln.

Beim Scrollen zeigt der **Orbit-Ring** unten rechts, wie weit du auf der Seite bist. Ein Klick bringt dich zurück zum Seitenanfang. Du kannst den Ring auch mit der Tabulatortaste auswählen und mit der Eingabetaste aktivieren. Wenn du auf deinem Gerät reduzierte Bewegung eingestellt hast, springt die Seite sofort nach oben.

Unten links öffnet das GitHub-Logo neben der Versionsnummer das [öffentliche SeedPatrol-Repository](https://github.com/Xelator23/SeedPatrol) in einem neuen Tab. **Verbunden** bedeutet, dass dein Browser das SeedPatrol-Dashboard erreicht. Den Verbindungsstatus von Radarr, Sonarr und qBittorrent prüfst du unter **Settings → Verbindungen**.

## Fehler eingrenzen

- **Scan scheitert an der Anmeldung:** Radarr-API-Key und die gewählte Torrent-Verbindung unter **Settings** prüfen, testen und speichern. Im Qui-Modus URL, API-Key, ausgewählte Instanz und deren API-Berechtigungen prüfen.
- **Import über Qui wird abgelehnt:** Qui-Instanz, qBittorrent-Version, Importberechtigungen und die angezeigten Einstellungen prüfen. Ein fehlgeschlagener Vorabcheck wird nicht durch einen direkten qBittorrent-Zugriff umgangen; vor Bestätigung des Plans wird kein Torrent hinzugefügt.
- **Qui-Trackername oder Gruppe ändern:** In Qui bearbeiten und anschließend **Qui-Tracker aktualisieren** wählen. Lokales Ausblenden verändert Qui nicht.
- **Datei nicht erreichbar:** Radarr und qBittorrent müssen Pfade unter dem gemeinsamen `/data`-Mount liefern. Der Scanner benötigt außerdem die Linux-Leserechte auf die Dateien.
- **Konfiguration nicht beschreibbar.** Prüfe, welcher Hostordner nach `/config` eingebunden ist. Bei einer Neuinstallation ist das standardmäßig `/mnt/user/appdata/seedpatrol`. Der Containerbenutzer `99:100` braucht Schreibrechte für diesen Ordner.
- **Hardlink-Reparatur deaktiviert:** Schreibfunktionen in **Settings** aktivieren und den `/data`-Mount auf Read/Write setzen. Bei einer bestehenden Unraid-Installation die gespeicherten Container-Einstellungen bearbeiten; ein neues Image reicht nicht aus.
- **Hardlink lässt sich nicht anlegen:** Schreibrechte und das tatsächliche Dateisystem von Quelle und Ziel prüfen. Auch unter einem gemeinsamen `/mnt/user/data`-Pfad kann eine Dateisystemgrenze die Verbindung verhindern. Die Link-Vorbereitung muss auf der laufenden Linux-/Unraid-Installation erfolgreich sein.
- **Reparaturkonflikt oder offene Sicherung.** Prüfe die Meldung im Reparaturdialog. Abweichende Begleitdateien und Hauptfilmdateien mit anderen Hardlinks bleiben erhalten. Bewahre die Journale unter `/config/repairs` und die zugehörigen Sicherungen bis zur Klärung auf.
- **Keine Daten in einer neuen Instanz.** Öffne links die gewünschte Bibliothek und starte dort einen Scan.
- **Download des Images schlägt fehl.** Prüfe, ob in Compose oder im Unraid-Feld **Repository** genau `ghcr.io/xelator23/seedpatrol:latest` steht. Bei einem festen Tag kontrolliere, ob die [Paketseite](https://github.com/Xelator23/SeedPatrol/pkgs/container/seedpatrol) den Tag bereits auflistet. Das öffentliche Image benötigt keine Anmeldung und ist für `linux/amd64` vorgesehen.

```bash
docker compose logs --tail=100 linkcheck
```

## Image prüfen

Auf unserem eigenen Build-Rechner laufen die Python- und JavaScript-Tests vor der Freigabe. Das öffentliche Repository hat keinen eigenen Workflow und wiederholt diese Tests daher nicht.

Für die Freigabe vergleicht der Build-Rechner Programmcode, Abhängigkeiten und Build-Dateien mit dem öffentlichen Commit. Er prüft außerdem, ob Docker Compose und das Unraid-Template auf `ghcr.io/xelator23/seedpatrol:latest` verweisen. Erst wenn der Commit-Tag und der Versions-Tag denselben Digest wie das getestete Image haben, wechselt `latest` auf dieses Image. Bei Abweichungen bleibt `latest` unverändert.

Mit Docker Buildx kannst du die Tags vergleichen, ohne einen Container zu starten. Ersetze den Platzhalter in der letzten Zeile durch die vollständige öffentliche Commit-ID der Version 1.2.20.

```bash
docker buildx imagetools inspect ghcr.io/xelator23/seedpatrol:latest
docker buildx imagetools inspect ghcr.io/xelator23/seedpatrol:1.2.20
docker buildx imagetools inspect "ghcr.io/xelator23/seedpatrol:sha-<Commit-ID>"
```

Vergleiche die Werte bei **Digest**. Version und zugehöriger Commit müssen auf dasselbe Image zeigen. Sobald eine neuere Version erscheint, kann der Digest von `latest` abweichen.

## Entwicklung und Tests

```bash
uv sync --locked
uv run --locked python -m unittest discover -s tests -v
node --test tests/*.test.cjs
uv build
docker build --target test -t seedpatrol:test .
```

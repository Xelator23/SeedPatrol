# SeedPatrol in Bildern

[Zur Projektübersicht](../../README.md) · [Bibliotheken](#bibliotheken) · [Automatik](#automatik) · [Instanzen](#instanzen) · [SeedVault](#seedvault) · [Reparaturen](#reparaturen) · [NFOs](#nfos) · [Cross-Seeding](#cross-seeding) · [Torrent-Import](#torrent-import) · [Tracker und Verlauf](#tracker-und-verlauf)

Die 27 Aufnahmen zeigen fiktive Bibliotheken, Beispieladressen und eigens gestaltete Cover. Die Übersichten, Einstellungen und der Verlauf zeigen Version 1.2.7. Einzelne Dialoge stammen aus Version 1.1.0. Klicke auf ein Bild, um es in voller Größe zu öffnen.

## Bibliotheken

### Radarr

Sechs offene Filme in der 1080p-Bibliothek. Auf jedem Cover siehst du den Status pro Tracker. Bei „Echo im Eis“ steht die Inhaltsprüfung noch aus, bei „Der letzte Hafen“ ist die Kopie schon bestätigt.

[![Radarr](dashboard.png)](dashboard.png)

### Prüfdetails eines Films

Bei „Echo im Eis“ ist die Verbindung mit Tracker 2 bestätigt. Für Tracker 1 stimmen bisher nur die Dateigrößen überein. Unter **Radarr-Datei** kannst du prüfen, welche Datei SeedPatrol für den Vergleich verwendet.

[![Prüfdetails für Echo im Eis mit zwei Trackern und dem Dateipfad](movie-details.png)](movie-details.png)

### Sonarr

Wähle die Serie und dann die Staffel. Bei „Nordlicht“ ist Staffel 2 geöffnet. Die Aktionszeilen trennen die ganze Serie, die Staffel und die einzelne Folge.

[![Sonarr](sonarr.png)](sonarr.png)

## Automatik

In diesem Beispiel sucht Sonarr alle acht Stunden nach Cross-Seeds. In Radarr darf SeedPatrol nach dem nächtlichen SHA-Tiefenscan zusätzlich eindeutige Videokopien durch Hardlinks ersetzen. Beide Aktionen sind pro Instanz separat wählbar. Im [Handbuch](../handbuch.md#automatische-scans) findest du die Voraussetzungen und die einzelnen Schritte.

[![Automatik mit täglicher Uhrzeit, Stundenintervall und letztem Ergebnis](automation.png)](automation.png)

## Instanzen

### Verbindungen prüfen

Unter Settings siehst du, welche Dienste eingerichtet sind. Prüfe die Verbindung, bevor du den Entwurf speicherst.

[![Verbindungen prüfen](settings.png)](settings.png)

### Zwei Radarr-Bibliotheken

Die Instanzen 1080p und 4K haben eigene Adressen und Filmordner. Die Namen erscheinen links unter Radarr. Für Sonarr kannst du zum Beispiel Serien und Anime trennen.

[![Zwei Radarr-Bibliotheken](instances.png)](instances.png)

### Standard für den Abgleich

SeedVault vergleicht die Kategorien Archiv und Langzeit mit Radarr 1080p und Sonarr Serien. Ein Wechsel links in der Navigation lässt diese Auswahl bestehen.

[![Standard für den Abgleich](seedvault-settings.png)](seedvault-settings.png)

## SeedVault

### Bestand und Releases vergleichen

14 Torrents enthalten Filme, Staffelpacks und Discs. Über die Zähler wechselst du die Ansicht. „Dämmerung“ ist in zwei Fassungen vorhanden.

[![Bestand und Releases vergleichen](seedvault.png)](seedvault.png)

### Auflösung eingrenzen

Der Filter 1080p grenzt die sichtbaren Fassungen ein. Die Zähler oben zeigen weiterhin den gesamten Bestand.

[![Auflösung eingrenzen](resolution.png)](resolution.png)

### Ein anderes Ziel für die Übernahme wählen

Für „Neonstadt“ ist Radarr 4K ausgewählt. Das Qualitätsprofil und der Filmordner stammen aus dieser Instanz. Vor dem Verlinken kannst du die Vorschau prüfen.

[![Ein anderes Ziel für die Übernahme wählen](seedvault-transfer.png)](seedvault-transfer.png)

### Discs mit Covern

SeedVault erkennt ISO-Dateien und Disc-Strukturen. Sie bleiben vom Import in Radarr und Sonarr ausgeschlossen.

[![Discs mit Covern](discs.png)](discs.png)

### Disc-Pfade vergleichen

In der Liste siehst du dieselben sechs Discs mit ihren Pfaden und Formaten.

[![Disc-Pfade vergleichen](disc-list.png)](disc-list.png)

## Reparaturen

### Hardlink für einen Film herstellen

Prüfe bei „Der letzte Hafen“ Quelle und Ziel für Film, NFO und Untertitel, bevor du die Reparatur bestätigst.

[![Hardlink für einen Film herstellen](hardlink-repair.png)](hardlink-repair.png)

### Mehrere Folgen gemeinsam verlinken

Bei „Echo im Eis“ umfasst der Plan zwei bestätigte Kopien aus Staffel 2. Die Vorschau zeigt beide Dateipaare.

[![Mehrere Folgen gemeinsam verlinken](sonarr-repair.png)](sonarr-repair.png)

### Eine andere Fassung übernehmen

Vergleiche bei „Fernlicht“ die vorhandene 1080p-Fassung mit dem 2160p-Release. Prüfe die Formate und die Bewertung vor dem Austausch.

[![Eine andere Fassung übernehmen](release.png)](release.png)

## NFOs

### Vom Torrent zum Film

Eine fehlende NFO lässt sich mit ihrem ursprünglichen Namen im Radarr-Filmordner verlinken.

[![Vom Torrent zum Film](radarr-nfo-repair.png)](radarr-nfo-repair.png)

### Vom Torrent zur Serie

Prüfe, welche NFOs der Checker mit ihren Originalnamen im Serienordner ergänzen kann.

[![Vom Torrent zur Serie](sonarr-nfo-repair.png)](sonarr-nfo-repair.png)

### Von der Serie zum Torrent

In der Gegenrichtung ergänzt SeedPatrol fehlende NFOs aus Sonarr im Torrent. Laufende Torrents hält der Checker dafür an und startet sie erst nach bestätigten 100 % wieder. Bereits gestoppte bleiben gestoppt.

[![Von der Serie zum Torrent](sonarr-nfo.png)](sonarr-nfo.png)

## Cross-Seeding

### Mehrere Filme prüfen

Die Auswahl für die Sammelsuche ergibt sich aus dem aktuellen Filter. Kontrolliere den Umfang vor dem Start.

[![Mehrere Filme prüfen](qui-batch.png)](qui-batch.png)

### Kategorie und Tags festlegen

Wenn du die automatische Übernahme aktivierst, legst du für bestätigte Treffer die Kategorie und die Tags fest.

[![Kategorie und Tags festlegen](qui-cross-seed.png)](qui-cross-seed.png)

### Suchergebnisse prüfen

Die Dateiprüfung zeigt, welche Kandidaten zu den vorhandenen Daten passen und wo die Bestätigung noch fehlt.

[![Suchergebnisse prüfen](qui-results.png)](qui-results.png)

### Staffelpacks zuerst

Bei der Suche für eine Serie oder Staffel haben bestätigte Staffelpacks Vorrang. Die Suche nach Einzelfolgen deckt die verbleibenden Lücken ab.

[![Staffelpacks zuerst](sonarr-auto.png)](sonarr-auto.png)

## Torrent-Import

### Torrent-Datei hinzufügen

Wähle die Torrent-Datei, die Kategorie und bei Bedarf Tags. Prüfe den vorgeschlagenen Speicherort.

[![Torrent-Datei hinzufügen](torrent-import.png)](torrent-import.png)

### Zielpfade kontrollieren

Vergleiche die Bibliotheksdateien mit den vorgesehenen Torrent-Pfaden, bevor du den Import bestätigst.

[![Zielpfade kontrollieren](torrent-preview.png)](torrent-preview.png)

## Tracker und Verlauf

### Tracker gruppieren

Fasse bei direkter qBittorrent-Verbindung zusammengehörige IPv4- und IPv6-Adressen unter einem Namen zusammen.

[![Tracker gruppieren](tracker-management.png)](tracker-management.png)

### Zuordnung über Qui

Prüfe die Zuordnung zwischen Trackern und Such-Indexern für die Cross-Seed-Suche.

[![Zuordnung über Qui](tracker-qui.png)](tracker-qui.png)

### Vorgänge nachvollziehen

Öffne in der History einen Scan, eine Reparatur oder einen Import, um das Ergebnis zu prüfen. Am Zusatz **Automatik** erkennst du hier den geplanten Sonarr-Scan.

[![Vorgänge nachvollziehen](history.png)](history.png)

[Zurück zur Übersicht](#seedpatrol-in-bildern) · [Projekt öffnen](../../README.md)

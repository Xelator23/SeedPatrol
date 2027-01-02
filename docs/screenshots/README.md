# SeedPatrol in Bildern

[Zur Projektübersicht](../../README.md) · [Bibliotheken](#bibliotheken) · [Automatik](#automatik) · [Instanzen](#instanzen) · [SeedVault](#seedvault) · [Reparaturen](#reparaturen) · [NFOs](#nfos) · [Cross-Seeding](#cross-seeding) · [Torrent-Import](#torrent-import) · [Tracker und Verlauf](#tracker-und-verlauf)

Die 32 Aufnahmen zeigen SeedPatrol mit fiktiven Bibliotheken, Beispieladressen und eigens gestalteten Covern. Klicke auf ein Bild, um es in voller Größe zu öffnen.

## Bibliotheken

### Radarr

Mit **Jetzt scannen** prüfst du einen der sechs offenen Filme einzeln. Auf jedem Cover siehst du den Status pro Tracker. Bei „Echo im Eis“ steht die Inhaltsprüfung noch aus, bei „Der letzte Hafen“ ist die Kopie schon bestätigt.

[![Radarr](dashboard.png)](dashboard.png)

### Nach Release-Gruppe filtern

Von sechs offenen Filmen stammen zwei von „Atlas“. Wählst du **Atlas (2)** aus, bleiben „Echo im Eis“ und „Nordpfad“ für die Cross-Seed-Suche übrig.

[![Radarr mit zwei Filmen der Release-Gruppe Atlas](release-filter.png)](release-filter.png)

### Prüfdetails eines Films

Bei „Echo im Eis“ ist die Verbindung mit Tracker 2 bestätigt. Für Tracker 1 stimmen bisher nur die Dateigrößen überein. Unter **Radarr-Datei** kannst du prüfen, welche Datei SeedPatrol für den Vergleich verwendet.

[![Prüfdetails für Echo im Eis mit zwei Trackern und dem Dateipfad](movie-details.png)](movie-details.png)

### Sonarr

Wähle die Serie und dann die Staffel. Bei „Echo im Eis“ ist Staffel 2 geöffnet. Mit **Jetzt scannen** prüfst du die Hardlinks beider Staffeln. Oben rechts kannst du die Cross-Seed-Suche auf **Nur Staffelpacks** beschränken. Die Aktionszeilen trennen die ganze Serie, die Staffel und die einzelne Folge.

[![Sonarr](sonarr.png)](sonarr.png)

## Automatik

In diesem Beispiel sucht Sonarr alle acht Stunden nach Cross-Seeds. Nur Radarr · 1080p darf nach dem nächtlichen SHA-Tiefenscan eindeutige Kopien durch Hardlinks ersetzen und bestätigte Treffer automatisch hinzufügen. Die aufgeklappte Zeile zeigt die Zielkategorie und beide ausgewählten Tags. Das [Handbuch](../handbuch.md#auto-import-nach-geplanter-suche) erklärt die Freigabe je Instanz.

[![Automatik mit täglicher Uhrzeit, Stundenintervall und letztem Ergebnis](automation.png)](automation.png)

### Fehlende NFOs und Untertitel ergänzen

Für Radarr 1080p prüft SeedPatrol alle sechs Stunden, ob sich fehlende Begleitdateien aus der Mediathek ergänzen lassen. Der Mindestfortschritt liegt hier bei 99,7 %.

[![Zeitplan für die Cross-Seed-Reparatur in Radarr 1080p](cross-repair-settings.png)](cross-repair-settings.png)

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

### Zuerst Staffelpacks prüfen

Zwei von vier Staffeln sind bearbeitet. Bei „Nordlicht am Kai“ deckt ein bestätigtes Paket drei Folgen ab. Bei „Post aus Steinwatt“ passt bisher keines der beiden Pakete.

[![Sonarr zeigt den Fortschritt für vier Staffeln und die ersten Pakettreffer](sonarr-staffelsuche.png)](sonarr-staffelsuche.png)

### Verbleibende Einzelfolgen suchen

Nach der Paketsuche bleiben neun Folgen offen. Drei davon sind inzwischen geprüft. Unter **Episoden** siehst du die sechs Kandidaten für diese drei Folgen und erkennst den bestätigten Treffer für S02E01.

[![Sonarr zeigt drei von neun bearbeiteten Einzelfolgen](sonarr-einzelfolgen.png)](sonarr-einzelfolgen.png)

### Vom Staffelpack zur Dateiprüfung

Von 23 Kandidaten sind zwei bestätigt, ein Staffelpack und eine Einzelfolge. Öffne unter **Staffelpacks** die erste Staffel von „Nordlicht am Kai“ und dann das Release von LichtKai. Die Dateiprüfung zeigt zwölf bestätigte Folgen und das separat aufgeführte Special **S00E01**.

[![Aufgeklappte Dateiprüfung mit zwölf bestätigten Folgen und einem Special](sonarr-dateipruefung.png)](sonarr-dateipruefung.png)

### Mehrere Filme prüfen

Radarr zeigt den Fortschritt für die gefilterte Auswahl. Zwei von sechs Filmen sind bereits bearbeitet. Die ersten bestätigten Treffer kannst du schon während der Suche aufklappen.

[![Mehrere Filme prüfen](qui-batch.png)](qui-batch.png)

### Kategorie und Tags festlegen

Wenn du die automatische Übernahme aktivierst, legst du für bestätigte Treffer die Kategorie und die Tags fest.

[![Kategorie und Tags festlegen](qui-cross-seed.png)](qui-cross-seed.png)

### Suchergebnisse prüfen

Bei „Fernlicht“ stimmen Film, NFO und Untertitel mit den Prüfsummen des 4,7-GiB-Releases überein. Das zweite Release mit 5,2 GiB weicht ab.

[![Suchergebnisse prüfen](qui-results.png)](qui-results.png)

### Bestätigte Staffel übernehmen

Bei „Echo im Eis“ deckt ein bestätigtes Staffelpack alle sechs Folgen ab. Vor dem automatischen Import wählst du Kategorie und Tags für qBittorrent.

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

Bei direkter qBittorrent-Verbindung kannst du die IPv4- und IPv6-Adressen von „NordTracker“ unter einem Namen zusammenfassen.

[![Tracker gruppieren](tracker-management.png)](tracker-management.png)

### Zuordnung über Qui

Für „NordTracker“ sind zwei Qui-Indexer ausgewählt, einer für Filme und einer für Serien. Diese Zuordnung gilt nur in SeedPatrol.

[![Zuordnung über Qui](tracker-qui.png)](tracker-qui.png)

### Vorgänge nachvollziehen

Öffne in der History einen Scan, eine Reparatur oder einen Import, um das Ergebnis zu prüfen. Am Zusatz **Automatik** erkennst du hier den geplanten Sonarr-Scan.

[![Vorgänge nachvollziehen](history.png)](history.png)

[Zurück zur Übersicht](#seedpatrol-in-bildern) · [Projekt öffnen](../../README.md)

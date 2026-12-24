![Xelavie Link Check](linkcheck/static/banner.png)

# Xelavie Link Check

Mit Xelavie Link Check findest du **Filme in Radarr und Serienfolgen in Sonarr**, denen ein Hardlink zu einem ausgewählten Tracker fehlt. Der Checker gleicht deine Dateien mit qBittorrent ab, direkt oder über Qui.

**Version 0.19.11** zeigt in [SeedVault](#seedvault) alle gefilterten Einträge auf einmal. Wie bei Radarr und Sonarr kannst du direkt bis zum letzten Treffer scrollen. Der Browser lädt die Cover beim Scrollen nach.

Der Checker arbeitet standardmäßig nur lesend. Für Reparaturen und Importe musst du die Schreibfunktionen aktivieren und den Datenordner schreibbar einbinden. In Radarr und Sonarr entscheidest du bei jeder Suche, ob der Checker die bestätigten Treffer automatisch übernehmen darf.

[Sonarr einrichten](#sonarr-einrichten) · [Screenshots](#screenshots) · [Themes](#themes-und-darstellung) · [Scan und Auswertung](#scan-und-auswertung) · [Installation](#auf-unraid-starten) · [Python/uv](#ohne-docker-mit-pythonuv-starten) · [Settings](#konfiguration)

Starte den Checker mit [Python und uv](#ohne-docker-mit-pythonuv-starten) oder [baue das Docker-Image lokal](#lokal-bauen). Für beide Varianten brauchst du kein GitHub-Konto.

## Funktionsübersicht

| Funktion | Was sie bietet |
| --- | --- |
| **Dateiabgleich** | Hardlinks, gemeinsam genutzte Dateien, separate Kopien und unklare Zuordnungen pro Videodatei und Tracker erkennen – auch bei unterschiedlichen Dateinamen. |
| **SHA-Prüfung** | Gleich große Dateien per SHA-256 vergleichen. Du kannst eine Datei, eine Staffel, eine Serie oder die ganze Bibliothek prüfen. |
| **Tracker-Verwaltung** | Tracker auswählen und lokal ausblenden. Bei direktem qBittorrent Namen und Adressen selbst gruppieren; über Qui dessen Namen, Symbole und Gruppen übernehmen. |
| **Radarr** | Filmcover mit Statusfilter, Suche, fünf Covergrößen, Medienangaben und Direktlinks zu Radarr. |
| **Sonarr** | Offene Folgen auf dem Cover sehen. Cross-Seeds suchen oder eine .torrent-Datei für eine Serie, eine Staffel oder eine einzelne Episode hinzufügen. |
| **[Release ersetzen](#release-in-sonarr-oder-radarr-ersetzen)** | Einen vorhandenen Film oder eine Folge mit einer anderen Version in qBittorrent vergleichen und nach Bestätigung über die Bibliothek austauschen. Auch für ganze Staffeln und Serien. |
| **[SeedVault](#seedvault)** | Mehrere Kategorien direkt über qBittorrent oder über Qui abgleichen. Filmversionen und Staffelpacks vergleichen, MKV- und MP4-Dateien nach Bestätigung verlinken. |
| **Themes** | Zehn Farbthemen aus Xelavie Encoder und die bisherige Checker-Darstellung, mit Glas-Deckkraft, OLED-Abdunklung und optionalen Hintergrundmustern. |
| **History** | Dauerhafte Übersicht über Scans, Reparaturen, Importe und Qui-Aufträge; einzelne Einträge oder den gesamten Verlauf löschen. |
| **Settings** | Zwischen qBittorrent direkt und Qui wählen, Dienstadressen und Datenpfade speichern und Verbindungen mit dem aktuellen Entwurf testen. |
| **Python/uv** | Derselbe Checker auch ohne Docker, mit gesperrtem Abhängigkeitsstand und eigenem Startbefehl. |
| **Hardlink-Reparatur** | Bestätigte Kopien durch Hardlinks am vorhandenen Pfad ersetzen. Bei Radarr werden auch passende Untertitel und NFOs berücksichtigt. |
| **NFO aus Torrent** | Die [fehlende NFO neben dem Film oder der passenden Folge verlinken](#fehlende-nfos-aus-torrents-in-radarr-und-sonarr-verlinken). Der Originalname bleibt erhalten. Auch die [Gegenrichtung für Sonarr](#fehlende-nfos-in-serien-torrents-ergänzen) ist möglich. |
| **`.torrent`-Import** | Geprüfte Videos unter den Originalnamen des Torrents verknüpfen und nach der qBittorrent-Prüfung ab 99 % starten, sofern alle verlinkten Dateien vollständig sind. Nur vorgemerkte NFOs und Untertitel dürfen fehlen. |
| **Qui Cross-Seed** | Auf den ausgewählten Trackern nach Filmen, Folgen und Staffelpacks suchen. Der Checker prüft Kandidaten anhand der Torrent-Prüfsummen und zeigt die Ergebnisse in der History. |
| **Automatisch hinzufügen** | Bestätigte Treffer nach vollständiger Suche in Radarr und Sonarr übernehmen. Für jede Suche kannst du Kategorie und Tags wählen. |

Beim Import merkt sich der Checker deine **zuletzt gewählte Kategorie je Torrent-Verbindung**. Beim nächsten Import wird sie wieder ausgewählt und ihr aktueller Speicherpfad übernommen. Ist ihr Pfad leer, kann der Qui-Modus den Basisordner und die Einstellung **By Tracker** der gewählten Instanz nutzen: beispielsweise `/data/torrents/cross-seed/BeispielTracker`. Tags wählst du je Import. Ohne eindeutige Pfadzuordnung bleibt das Pfadfeld leer. Normale Bibliotheks- und SHA-Scans verlinken keine Dateien automatisch.

## SeedVault

1. Öffne **Settings → SeedVault**, aktiviere den Bereich und wähle eine oder mehrere bestehende Quellkategorien aus. Die Auswahl wird für die jeweilige Torrent-Verbindung gespeichert. Nach dem Speichern erscheint **SeedVault** direkt unter **Sonarr**.
2. Klicke auf **Abgleichen**. Für diesen ersten Test reichen Leserechte. Weder Tracker-Auswahl noch Seederzahl schränken den Bestand ein. Der Checker liest die Dateilisten im Client und die Bibliotheken, ohne eine Indexersuche oder einen Download auszulösen. Gleich große Kopien vergleicht er per SHA-256. Der Vorgang läuft beim Schließen des Tabs weiter, solange der Checker läuft.
3. Vergleiche alle Kategorien gemeinsam oder wähle eine davon aus. **Torrents** zeigt den Bestand beim letzten Abgleich. Die Medienübersicht zählt jeden erkannten Film, jede Serie, jede Staffel und jede Episode einmal. Eine Staffel zählt ab der ersten vorhandenen Folge. Nach dem Wechsel in die Zielkategorie entfällt der Torrent beim nächsten Abgleich.
4. Klicke auf **Filme**, **Serien**, **Staffeln** oder **Episoden**, um die offenen Einträge zu filtern. Ein zweiter Klick hebt den Filter auf. Die Bestandszahlen bleiben dabei gleich. Die Staffelansicht fasst Staffelpacks und Einzelfolgen zusammen. In der Episodenansicht kannst du auch einzelne Dateien aus einem Pack auswählen. Doppelfolgen in einer Datei werden gemeinsam übernommen.
5. **Disc-Bestand** zeigt die Pfade und Quellkategorien aller erkannten Discs. Klicke auf ein Format, um die Liste einzugrenzen. ISO-Dateien, Blu-ray und UHD Blu-ray mit BDMV sowie DVDs mit VIDEO_TS bleiben vom Bibliotheksabgleich und von der Übernahme ausgenommen.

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

SeedVault öffnet standardmäßig die **Cover**. Unter **Liste** findest du die Ansicht nach Torrent. Beide Ansichten zeigen alle passenden Einträge ohne weiteren Klick. Beim Umschalten bleiben Filter und markierte Dateien erhalten. Der Browser merkt sich die Ansicht und die Covergröße. Discs erscheinen immer als Liste.

- Aktiviere **Nur Filme mit mehreren Releases** in der Gesamtansicht oder unter **Filme**. Ein Film erscheint, wenn nach Kategorie- und Statusauswahl mindestens zwei verschiedene offene Torrents zu ihm gehören. Mehrere Videodateien im selben Torrent zählen einmal. Findet die Suche einen der Torrentnamen, bleiben die anderen Releases des Films zum Vergleichen sichtbar.
- **Nur Staffeln mit mehreren Releases** zeigt in der Gesamtansicht sowie unter **Serien** und **Staffeln** nur Staffeln mit mindestens zwei verschiedenen offenen Pack-Torrents derselben Serie. Jedes Pack muss mehrere Folgen dieser Staffel enthalten. Einzelfolgen und andere Staffeln zählen dabei nicht mit. Die Suche nach einem Pack zeigt auch die übrigen Packs der passenden Staffel.
- Aktivierst du in der Gesamtansicht beide Filter, siehst du Filme und Staffeln mit mehreren Releases zusammen.
- Klicke auf ein Cover, um die Quellen und bei Serien die Staffeln und Episoden zu öffnen. Die Staffel- und Episodenfilter zeigen je eine Karte pro Staffel oder Folge. Bei mehreren offenen Releases desselben Films steht die Anzahl auf dem Cover. Verschiedene Versionen lassen sich getrennt auswählen. Die Zahlen auf einem gemeinsamen Cover geben die Spanne der gemeldeten Seeder pro Quelle an.
- Beim Öffnen des Bestands lädt der Checker fehlende Metadaten im Hintergrund. Für vorhandene Titel nutzt er die Cover der eingerichteten Bibliothek. Für fehlende Titel sucht er über Radarr oder Sonarr mit der vorhandenen TMDB- bzw. TVDB-ID oder dem Titel und gegebenenfalls dem Jahr. Dafür sind keine weiteren API-Keys erforderlich. Die Dienste können externe Metadaten abfragen. Der Checker lädt Cover für neue Titel bei Bedarf von den Bildservern von TMDB oder TVDB.
- Bei einem neuen Abgleich verwendet SeedVault bereits geladene Cover weiter. Eine andere Seeder-Zahl löst keine neue Bildanfrage aus. Meldet Radarr oder Sonarr ein anderes Poster, lädt SeedVault das neue Bild. Der Browser darf erfolgreiche Bildantworten eine Stunde privat speichern. Der Server speichert die Bilder bis zu sieben Tage unter `CONFIG_DIR/seedvault-posters` (bis 256 MiB). Das funktioniert automatisch.
- Für Cover berücksichtigt SeedVault auch Umlaute, Akzente, übersetzte Serientitel und Jahreszahlen im Titel. Bei Bedarf fragt es Sonarr auf Deutsch ab. Ein eindeutiger Bildtreffer kann auch bei einem Film ohne Jahr erscheinen. Im Detailfenster kennzeichnet **Nur zur Anzeige** solche Treffer. Der Status und die Prüfung vor einer Übernahme bleiben unverändert.
- Bei Filmen sucht SeedVault bei Bedarf zusätzlich mit dem Erscheinungsjahr. Bei Filmreihen kann ein Zusatz wie `Film 08` im Katalog fehlen, wenn Reihenname, Untertitel und Jahr übereinstimmen. Fehlt das Poster in der Trefferliste, prüft SeedVault auch die Detaildaten derselben Film-ID.
- Bei einem einzelnen Film kann SeedVault eine vollständige NFO neben der Videodatei auswerten, wenn sie die einzige NFO im Torrent und höchstens 512 KiB groß ist. Für die Coversuche übermittelt der Checker nur die aus den Links gelesene IMDb- oder TMDB-Kennung an Radarr. Er öffnet keine Links aus der NFO. Widersprüchliche Kennungen werden verworfen. Die Kennung aus der NFO gibt keine Übernahme frei.
- Bei langen Serientiteln sucht SeedVault zusätzlich mit einem kürzeren Titel. Wenn Sonarr Staffeldaten liefert, müssen die Staffeln im Bestand zum Treffer passen. Ein um ein Jahr abweichender Serienstart ist für das Cover nur bei übereinstimmendem Titel und bestätigten Staffeln zulässig. Fehlt das Serienposter und umfasst der Bestand nur eine Staffel, kann deren Poster einspringen.
- **Zuordnung prüfen** öffnet die Auswahl bei mehreren passenden Treffern. Du kannst die Zuordnung auch wieder aufheben. Die Übernahmevorschau prüft die gewählte Kennung erneut. Ein Cover allein ändert weder den Bibliotheksstatus noch Dateien oder Kategorien. Ohne Cover bleiben die Titel und Torrent-Angaben verfügbar.

SeedVault nutzt für **MKV und MP4** vorrangig den Torrentnamen aus qBittorrent, auch über Qui. Bei Serien prüft es Staffel und Folge anhand der Dateipfade. Beispielsweise wird `grp.nord.licht.s02e01.mp4` im Staffelpack `Nord.Licht.Am.Hafen.S02.1080p-GRP` als **Nord Licht Am Hafen · S02E01** erkannt. Stimmen die Angaben zum Torrent nicht überein, bleibt ein eindeutiger Dateititel erhalten. Widersprüche bei Staffel, Folge oder Erscheinungsjahr verhindern die Übernahme.

Bei einem einzelnen Film kann der Torrentname auch einen gekürzten Dateinamen ergänzen. So erkennt SeedVault `grp-gringo-1080p.mkv` im Torrent `El.Gringo.2012.German.1080p-GRP` als **El Gringo (2012)**. Dazu müssen bei diesem Kürzel Release-Gruppe und Auflösung übereinstimmen. Bei mehreren Filmen prüft SeedVault jede Datei einzeln. Reichen die Angaben nur für ein Cover, bleibt die Übernahme gesperrt.

Die offenen Einträge zeigen die vom Client beim letzten Abgleich gemeldeten **Seeder im Schwarm**. In den Dateidetails steht zusätzlich die Zahl der verbundenen Seeder, sofern der Client sie meldet. Bei Staffelpacks gilt die Angabe für den ganzen Torrent. Fehlt die Gesamtzahl, erscheint „Seeder unbekannt“. **Abgleichen** liest die Werte erneut aus qBittorrent oder Qui. Dazu ist keine zusätzliche Tracker-Abfrage erforderlich.

### Aus SeedVault übernehmen

Wenn die gewöhnliche Titelsuche keinen exakten Treffer liefert, prüft SeedVault auch vollständige Alternativtitel und Übersetzungen mit genau demselben Erscheinungsjahr. Dabei gelten **ae/ä**, **oe/ö** und **ue/ü** als gleichwertig. So kann etwa „Fahrstuhl zur Hoelle“ auch „Fahrstuhl zur Hölle“ finden. Bei mehreren passenden Kennungen wählst du den Titel über **Zuordnung prüfen** aus. SeedVault kontrolliert die Zuordnung vor dem Schreiben erneut. Ein ähnlicher Titel oder ein passendes Cover allein reicht für die Übernahme nicht aus.

Für eine Übernahme aktiviere die Schreibfunktionen, binde den gemeinsamen Datenpfad schreibbar ein und wähle in **Settings → SeedVault** für den jeweiligen Dienst eine Zielkategorie außerhalb der Quellkategorien. Für den Wechsel über Qui benötigt der API-Key Schreibrechte für Torrents.

- Markiere die gewünschte Version und öffne **Übernahme vorbereiten**. Für neue Filme und Serien wählst du Qualitätsprofil und Bibliotheksordner aus der jeweiligen Instanz. Für Sonarr wählst du zusätzlich den Serientyp. Vorlagen wie „Anime“ kannst du in den Settings speichern und im Dialog je Titel anpassen. Alle Staffeln derselben Serie teilen sich diese Auswahl. Bestehende Titel behalten ihren Pfad und ihr Profil.
- Die Vorschau zeigt Quellen, Ziele, Begleitdateien und den vorgesehenen Kategoriewechsel. Sie gilt 15 Minuten und kann einmal bestätigt werden. Neue Titel werden ohne automatische Suche und zunächst ohne Überwachung angelegt. Eine bereits gelistete, identische Kopie kann der Checker nach erneuter SHA-Prüfung am bisherigen Pfad durch einen Hardlink ersetzen. Andere Versionen bleiben erhalten.
- **Videodateien** erhalten ihren Namen nach den Regeln von Radarr bzw. Sonarr. Die ursprüngliche Dateiendung bleibt auch in gemischten Staffelpacks erhalten. Die Vorschau zeigt das Schema und einen vorläufigen Dateinamen. „…“ steht für Angaben, die erst nach dem Einlesen verfügbar sind. Ist die Umbenennung im jeweiligen Dienst ausgeschaltet, bleibt der Torrent-Dateiname erhalten.
- Nach der Bestätigung legt SeedVault zunächst den Hardlink unter dem Originalnamen an. Nach dem Scan fragt es den endgültigen Dateinamen beim Dienst ab und passt nur den neu angelegten Bibliothekslink im gewählten Ordner an. Unter **Letzter Vorgang** siehst du den bestätigten Dateinamen. Torrent-Dateinamen und bestehende Bibliotheksnamen bleiben unverändert.
- Bei genau einem Film im Torrent übernimmt SeedVault vollständige NFOs und Untertitel als Hardlinks mit ihren Originalnamen, auch wenn sie anders heißen als die Videodatei. Der Checker legt einen vorhandenen Untertitelordner wie `Subs/de/` im Radarr-Filmordner mit derselben Schreibweise an. Bei aktiver Umbenennung verlinkt er die Begleitdateien erst, wenn Radarr den endgültigen Dateinamen bestätigt hat.
- Bei mehreren Filmen oder bei Serien prüft SeedVault weiterhin, zu welchem Video jede Begleitdatei gehört. NFOs behalten ihren Namen. Neue Untertitel folgen dem Namen der Videodatei und behalten Sprach- und Forced-Kennzeichen. In der Vorschau siehst du, welche Dateien der Checker auslässt. Belegte Dateien bleiben erhalten. IDX und SUB übernimmt SeedVault nur als vollständiges Paar.
- Bei einem belegten endgültigen Namen oder fehlender Scanbestätigung bleibt die Kategorie unverändert. Prüfe den Hinweis unter **Offene Übernahmen** und wähle nach der Klärung **Benennung fortsetzen**. SeedVault überschreibt keine fremden Dateien.
- Nach der Übernahme fordert der Checker einen neuen Bibliotheksscan für den Titel an. Erst wenn die Bibliothek alle zugehörigen Videos und der Checker die Hardlinks zur konkreten Torrent-Quelle bestätigen, darf der einzelne Torrent die Kategorie wechseln. Teilweise übernommene Staffelpacks behalten ihre Quellkategorie.
- Bei manueller Verwaltung bleibt der Speicherort gleich. Bei automatischer Verwaltung muss qBittorrent für den Kategoriewechsel auf **Torrent verschieben** eingestellt sein. Die Vorschau zeigt den erwarteten Zielordner. Der Checker setzt ausschließlich die Kategorie des einzelnen Torrents. qBittorrent übernimmt die Verschiebung und die automatische Verwaltung bleibt aktiv.
- Der Zielordner muss innerhalb des freigegebenen Torrent-Ordners auf demselben Dateisystem liegen. Bei belegten Dateizielen oder einem von mehreren Torrents derselben Instanz gemeinsam genutzten Dateipfad bleibt der Wechsel offen. Nach dem Wechsel prüft SeedVault die Hardlinks am neuen Ort, einschließlich verlinkter NFOs und Untertitel. Die Bibliotheksdateien bleiben an ihrem Platz.
- Bei unklaren Einstellungen oder ausstehender Bestätigung findest du den Grund unter **SeedVault → Offene Kategoriewechsel**. Dort oder im zugehörigen **History**-Eintrag kannst du den Vorgang fortsetzen. Wähle bei älteren Übernahmen **Kategoriewechsel erlauben**, damit qBittorrent die Dateien bei Bedarf verschieben darf. Ein erneuter Import ist dafür nicht nötig.

## Screenshots

**SeedVault mit Beispielkategorie, Bestandszahlen und Filtern für mehrere Releases**

[![SeedVault mit Filmen und Staffelpacks in der Coveransicht](docs/screenshots/seedvault.png)](docs/screenshots/seedvault.png)

**Automatischer Import für eine Sonarr-Staffel**

[![Bestätigte Sonarr-Treffer mit Kategorie und Tags automatisch hinzufügen](docs/screenshots/sonarr-auto.png)](docs/screenshots/sonarr-auto.png)

**Sonarr mit gemischten Auflösungen, DVD und aufgeklappter Staffel in Version 0.13.1**

[![Sonarr mit Seriencovern und aufgeklappter Staffel](docs/screenshots/sonarr.png)](docs/screenshots/sonarr.png)

**NFO-Prüfung einer einzelnen Serie mit Quellpfaden und Zielpfaden**

[![NFOs vor dem Verlinken prüfen](docs/screenshots/sonarr-nfo.png)](docs/screenshots/sonarr-nfo.png)

| Fehlende Film-NFO aus dem Torrent übernehmen | Fehlende Serien-NFOs aus den Torrents übernehmen |
| --- | --- |
| [![NFO aus Torrent für einen Film](docs/screenshots/radarr-nfo-repair.png)](docs/screenshots/radarr-nfo-repair.png) | [![NFOs aus Torrents für eine Serie](docs/screenshots/sonarr-nfo-repair.png)](docs/screenshots/sonarr-nfo-repair.png) |

Die weiteren Bilder zeigen Version 0.11.0 mit Beispieldaten. Die frühere Seite **No Hardlinks** heißt jetzt **Radarr**. Alle Tracker, Adressen und Zähler sind Beispiele.

**No Hardlinks mit Statusfilter, Covergrößen und Prüfergebnissen**

[![Dashboard mit Filmcovern und Trackerstatus](docs/screenshots/dashboard.png)](docs/screenshots/dashboard.png)

| Lokale Tracker-Verwaltung bei direktem qBittorrent | Torrent-Datei, Kategorie, Tags und Zielpfad wählen |
| --- | --- |
| [![Tracker-Verwaltung mit Namen und Adressgruppen](docs/screenshots/tracker-management.png)](docs/screenshots/tracker-management.png) | [![Torrent-Import mit Kategorie, Tags und vorgeschlagenem Zielpfad](docs/screenshots/torrent-import.png)](docs/screenshots/torrent-import.png) |

| Importplan vor der Übernahme prüfen | Hardlink-Reparatur bestätigen |
| --- | --- |
| [![Vorschau der Torrent-Dateien und vollständigen Zielpfade](docs/screenshots/torrent-preview.png)](docs/screenshots/torrent-preview.png) | [![Hardlink-Reparaturplan mit Quell- und Zielpfaden](docs/screenshots/hardlink-repair.png)](docs/screenshots/hardlink-repair.png) |

| History | Settings |
| --- | --- |
| [![Verlauf mit einzeln löschbaren Einträgen](docs/screenshots/history.png)](docs/screenshots/history.png) | [![Verbindungen und Ordner unter Settings](docs/screenshots/settings.png)](docs/screenshots/settings.png) |

**Trackergruppen den Such-Indexern aus Qui zuordnen**

[![Lokale Zuordnung von Trackergruppen zu den passenden Qui-Indexern](docs/screenshots/tracker-qui.png)](docs/screenshots/tracker-qui.png)

| Einen Film auf ausgewählten Trackern suchen | Gefilterte Treffer direkt gemeinsam suchen |
| --- | --- |
| [![Direkte Suche eines Films mit seinen gespeicherten Such-Trackern](docs/screenshots/qui-cross-seed.png)](docs/screenshots/qui-cross-seed.png) | [![Fortschritt der gefilterten Filmsuche auf den gewählten Trackern](docs/screenshots/qui-batch.png)](docs/screenshots/qui-batch.png) |

[![Automatisch geprüfte Kandidaten mit Inhaltsnachweis oder Ablehnungsgrund](docs/screenshots/qui-results.png)](docs/screenshots/qui-results.png)

## Themes und Darstellung

Unter **Settings → Darstellung** stehen die zehn Themes aus Xelavie Encoder zur Auswahl: **Graphit**, **Black**, **Cinema**, **Signal**, **OLED Ruby**, **OLED Ice**, **OLED Emerald**, **Glas Hell**, **Glas Dunkel** und **Ember Glas**. **Checker** ist die bisherige Darstellung und bleibt die Voreinstellung.

[![Theme-Auswahl unter Settings → Darstellung](docs/screenshots/themes.png)](docs/screenshots/themes.png)

| Glas Hell | Ember Glas |
| --- | --- |
| [![Filmübersicht im Theme Glas Hell mit neutralen Tracker-Labels](docs/screenshots/theme-glass-light.png)](docs/screenshots/theme-glass-light.png) | [![Filmübersicht im Theme Ember Glas mit neutralen Tracker-Labels](docs/screenshots/theme-glass-ember.png)](docs/screenshots/theme-glass-ember.png) |

Die Auswahl wirkt sofort auf alle Seiten und Dialoge. Cinema und Signal bieten ein dezentes Hintergrundmuster, die OLED-Themes eine optionale Textabdunklung. Bei den Glas-Themes lässt sich die **Deckkraft der Glasflächen** zwischen 0 % und 100 % einstellen. Dialoge bleiben für gute Lesbarkeit deckend; Filmcover und die Bedeutung der Statusfarben bleiben erhalten.

Die Darstellung wird wie die Covergröße **in diesem Browser** gespeichert und zwischen geöffneten Checker-Tabs synchronisiert. Sie benötigt weder einen Scan noch das Speichern der Dienstverbindungen. Ein anderer Browser hat seine eigene Auswahl; Einstellungen des Encoders werden nicht verändert.

## Sonarr einrichten

1. Trage unter **Settings → Verbindungen → Sonarr** die API-Adresse (z. B. `http://sonarr:8989`) und den Sonarr-API-Key ein. Das Feld für Serienlinks kann leer bleiben, wenn dein Browser dieselbe Adresse erreicht. Den Serienordner legst du unter **Ordner & Rechte** fest.
2. Der Ordner muss unter dem gemeinsamen Datenpfad liegen, z. B. `/data/media/series`. Er darf sich weder mit dem Filmordner noch mit dem Torrent-Ordner überschneiden. Sonarr und Checker müssen die Serien unter denselben Pfaden sehen. Bei einem bereits passenden `/data`-Mount genügt die Einstellung im Checker.
3. Verbindung testen, speichern und unter **Sonarr → Scan starten** die Serien einlesen. Die Ergebnisse von Radarr bleiben getrennt. Die Auswahl unter **Tracker** gilt für beide Bibliotheken. Über den Bibliotheksfilter in **History** kannst du ihre Vorgänge getrennt anzeigen.

Das Seriencover zeigt jede bekannte Auflösung einmal, zum Beispiel **4K**, **1080p** und **720p**. Auch bereits verknüpfte Folgen zählen mit. Bei mehr als drei Formaten zeigt **+N** an, wie viele hinzukommen. Die ganze Liste siehst du beim Aufklappen. Fehlt die Auflösung, verwendet der Checker die Qualitätsangabe von Sonarr. So steht bei einer DVD je nach verfügbaren Daten etwa **576i**, **720×480** oder einfach **DVD**.

Ein Klick aufs Seriencover öffnet die Staffeln. **Nur offene Folgen** blendet bereits verknüpfte Folgen und Einträge ohne Datei aus. Staffel 0 heißt **Specials**. **In Sonarr öffnen** führt zur Serie.

### SHA-Scan und Hardlinks für Serien und Staffeln

![Sonarr mit Aktionen für die ganze Serie und die ausgewählte Staffel](docs/screenshots/sonarr-repair.png)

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
| Sammelsuche oben auf der Sonarr-Seite | Die aktuell gefilterten offenen Folgen, auch wenn durch den Filter nur eine Datei übrig bleibt. |
| Cross-Seed suchen an einer Folge | Nur die ausgewählte Folge. Bei einer Doppelfolge werden die Nummern dieser einen Datei abgefragt. Es gibt keine zusätzliche Paketsuche. |

Bei der Serien-, Staffel- und Sammelsuche fragt der Checker Qui zuerst für jede betroffene Staffel nach Paketen. Er prüft deren Videodateien gegen die Torrent-Prüfsummen. Erst danach sucht er für jede noch offene Datei auf den Trackern weiter, für die kein bestätigtes Paket vorliegt. Ein Treffer auf Tracker A kann daher die Einzelsuche auf Tracker B nicht unterdrücken. Ein ausgelassener Indexer oder eine fehlgeschlagene Paketabfrage bleibt als unvollständig erkennbar.

**Staffelpack** kennzeichnet einen bestätigten Torrent mit mehreren Videodateien einer Staffel. **Serienpack** steht für mehrere Staffeln. Ein Paket kann auch nur einen Teil der Staffel enthalten. Eine Doppelfolge in einer Datei zählt als eine Videodatei. Der gemeinsame Pakettreffer steht einmal in der History.

### Sonarr-Treffer automatisch hinzufügen

1. Starte die Cross-Seed-Suche für eine Serie, eine Staffel oder die gefilterten Folgen.
2. Öffne im Suchdialog **Automatisch hinzufügen → Automatischen Import einrichten**. Wähle die Kategorie und bei Bedarf Tags. Der Zielpfad kommt aus der Kategorie oder aus dem [Tracker-Ordner in Qui](#bestätigte-treffer-nach-abschluss-automatisch-hinzufügen).
3. Klicke während der Suche auf **Automatischen Import aktivieren**. Ist die Suche bereits abgeschlossen, heißt die Schaltfläche **Bestätigte Treffer automatisch hinzufügen**. Die Freigabe gilt einmalig für diesen Suchauftrag.

Der Checker wartet auf den vollständigen Suchabschluss. Dann übernimmt er zuerst die bestätigten Pakete, beginnend mit den meisten Videodateien. Er berücksichtigt die tatsächlich enthaltenen Folgen pro Tracker. Überschneidet sich ein weiteres Paket mit einem bereits übernommenen Paket, lässt der Checker es aus. Anschließend kommen die bestätigten Einzelfolgen an die Reihe, die auf dem jeweiligen Tracker noch fehlen.

**Beispiel mit zehn Folgen**

Enthält das Staffelpack die Folgen 2 bis 10, übernimmt der Checker das Paket und anschließend den bestätigten Einzeltreffer für Folge 1. Auf einem zweiten Tracker kann die Abdeckung anders aussehen. Eine Suche direkt an einer einzelnen Folge bleibt auf diese Episodendatei beschränkt.

Bei einer Sammelsuche kann ein vollständiges Staffelpack auch bereits verknüpfte Folgen derselben Staffel enthalten. Der Checker übernimmt Pakete immer vollständig. Er überspringt Treffer, deren Dateien auf diesem Tracker bereits alle verknüpft sind. Hat sich der Torrent seit der Prüfung geändert, wird er nicht importiert. Die Gründe für übersprungene Treffer siehst du beim Kandidaten und in der **History**.

### Serie oder Staffel importieren

Über **.torrent hinzufügen** wählst du eine Datei für die Serie oder Staffel aus. Du musst keine Folge vorab bestimmen. In der Serienansicht kann der Torrent auch mehrere Staffelordner umfassen. In der Staffelansicht müssen alle Videos aus dieser Staffel stammen.

Der Checker ordnet jedes enthaltene Video einer vorhandenen Sonarr-Datei zu und prüft den Inhalt. Fehlende, mehrdeutige oder abweichende Videos verhindern die Übernahme des Pakets. Der Plan zeigt die Quellen und Ziele inklusive Begleitdateien. Erst nach deiner Bestätigung werden die Dateien erneut geprüft und die Hardlinks angelegt. Eine **Reparatur** an einer Episode ersetzt ausschließlich die gewählte Videodatei unter ihrem bisherigen Namen. NFOs und Untertitel im gemeinsamen Staffelordner bleiben dabei unverändert.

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

**Bei einem Cross-Seed-Suchtreffer** kann auch eine kleine fehlende NFO oder Untertiteldatei die Bestätigung verhindern. Wenn der Torrent einen Teil dieser Datei zusammen mit vorhandenen Daten in einem Prüfblock speichert, fehlen Bytes für die gemeinsame Prüfsumme. Die Meldung **Nicht vollständig prüfbar** lässt offen, ob die MKV passt. Die Aktion **NFO aus Torrent** benötigt eine vollständige Quelle, die bereits in deinem Client liegt.

## Scan und Auswertung

Starte zuerst einen normalen Scan und wähle auf der Seite **Tracker** die relevanten Tracker aus. **Radarr** zeigt Filme ohne bestätigte Verbindung zur Auswahl. Der Statusfilter unterscheidet fehlende Verbindungen, **SHA-Scan nötig**, **SHA-Kopie** und **Unklar**; die Titelsuche gilt zusätzlich. **SHA-Tiefenscan** prüft die gesamte ausgewählte Bibliothek unabhängig vom sichtbaren Filter, der SHA-Button am Film nur diesen Film.

Der Coverregler entspricht der bisherigen Ansicht: **Klein (120 px)**, **Kompakt (170 px)**, **Standard (200 px)**, **Groß (250 px)** und **Sehr groß (320 px)**. Dies sind die Mindestbreiten im flexiblen Raster. Die Auswahl wird im Browser gespeichert; bestehende Einstellungen bleiben erhalten.

- Torrent- und Tracker-Metadaten werden über die gewählte Verbindung gelesen: direkt aus qBittorrent oder über die native Qui-API. Auch pausierte Torrents gehören zum Abgleich. Ein Tracker-Fehler verändert die Dateiidentität nicht.
- Die Auswahl unterstützt „mindestens einen“ oder „alle ausgewählten Tracker“. Ausgeblendete Tracker und Einstellungen werden gespeichert.
- Der schnelle Scan prüft die Dateisystem-Identität. Unterschiedliche Datei- oder Ordnernamen stören diesen Nachweis nicht.
- Radarr-Einträge ohne hinterlegte Filmdatei werden ausgelassen und erscheinen auch nicht unter „Unklar“. Die Auswertung nennt die Anzahl ausgelassener Einträge. Meldet Radarr dagegen eine Filmdatei, die der Scanner nicht erreichen oder prüfen kann, bleibt der Film unter „Unklar“. Der Abgleich ist nicht auf die Endung `.mkv` beschränkt.
- Der optionale SHA-256-Tiefenscan prüft offene Kandidaten gleicher Größe auf identischen Dateiinhalt. Das Ergebnis ist eine **identische Kopie**, kein Hardlink. Das vollständige Lesen großer Dateien verursacht zusätzliche Laufwerkslast; Ergebnisse werden zwischengespeichert.
- **SHA-Scan nötig** markiert solche noch ungeprüften Kandidaten orange. Über den SHA-Button am Film lässt sich gezielt nur dieser Film prüfen. Der Scanner liest dessen Filmdatei und passende gleich große Torrent-Dateien; andere Filmdateien werden nicht geprüft oder gehasht. Zur Zuordnung werden weiterhin die Torrent- und Tracker-Metadaten über die gewählte Verbindung gelesen.
- Die Einzelprüfung aktualisiert nur den gewählten Film in der gespeicherten Auswertung. Ergebnisse anderer Filme und der Zeitpunkt des letzten vollständigen Scans bleiben erhalten. Es läuft immer nur ein Scan, Reparaturvorgang oder Torrent-Import gleichzeitig; eine Einzelprüfung lässt sich über den vorhandenen Fortschrittsbereich abbrechen. Bei Abbruch oder einem fehlgeschlagenen Scan bleibt das vorherige Ergebnis erhalten.
- Nicht erreichbare Dateien oder fehlgeschlagene API-Abfragen ergeben einen ungeklärten Status. Sie werden nicht als bestätigter fehlender Hardlink ausgegeben.
- Der Scan prüft vorhandene lokale Torrents. Die gesonderte Cross-Seed-Suche fragt über Qui die ausgewählten Indexer ab. Erst mit deiner Freigabe für einen einzelnen Import oder den automatischen Import dieser Suche legt der Checker Hardlinks an. Der Torrent wird gestoppt hinzugefügt. Nach der Prüfung startet er ab 99 %, wenn alle verlinkten Dateien vollständig sind und höchstens vorgemerkte NFOs oder Untertitel fehlen.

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


## Hardlinks am einzelnen Film herstellen

Die Hardlink-Reparatur funktioniert mit beiden Torrent-Verbindungen. Bei einer **SHA-Kopie** eines ausgewählten Trackers erscheint **Hardlink herstellen** am Film. Die Richtung ist immer **qBittorrent-Quelldatei → Radarr-Zieldatei**. Der vorhandene Radarr-Pfad und Dateiname der Hauptfilmdatei bleiben exakt erhalten, insbesondere der vollständige Name einer MKV. Der Plan ergänzt auch eindeutig zugeordnete Untertitel und NFO-Dateien aus demselben Torrent. NFO-Dateien behalten im Radarr-Filmordner exakt ihren ursprünglichen Torrent-Dateinamen einschließlich Groß-/Kleinschreibung und Dateiendung. Untertitel erhalten zum Radarr-Filmnamen passende Sprach- und gegebenenfalls `forced`-Suffixe.

1. Falls am Film noch **SHA-Scan nötig** steht, zuerst den SHA-Scan dieses Films ausführen.
2. **Hardlink herstellen** wählen. Bei mehreren passenden ausgewählten Trackern die Quelle auswählen und **Plan prüfen** starten.
3. Die Vorschau zeigt für Filmdatei, Untertitel und NFO jeweils den exakten Quell- und Zielpfad sowie die Aktion: neuen Hardlink anlegen, eine separate Datei ersetzen oder eine bereits bestehende Verknüpfung beibehalten.
4. Erst **Hardlinks jetzt herstellen** führt die Änderungen aus. Der Plan gilt 15 Minuten und kann nur einmal angewendet werden. Beim Ausführen werden Zuordnung und Dateiinhalte erneut geprüft; danach meldet das Dashboard das verifizierte Ergebnis und aktualisiert den Film.

Die SHA-Prüfung vor dem Austausch liest die Dateien erneut und kann bei großen Filmen dauern. Die Vorbereitung lässt sich abbrechen. Während des kurzen Dateiaustauschs und des abschließenden Aufräumens ist Abbrechen gesperrt; die Oberfläche zeigt **Wird abgeschlossen …**.

Vorhandene Untertitel oder NFO-Dateien mit abweichendem Inhalt sind ein Konflikt und werden nicht überschrieben. Eine Hauptfilmdatei mit weiteren Hardlinks wird ebenfalls nicht durch eine andere Quelldatei ersetzt. Unvollständige Torrents, geänderte Dateien und nicht eindeutige Zuordnungen verhindern die Reparatur. Es werden keine Dateien aus RAR-, ZIP- oder anderen Archiven entpackt.

Beispielsweise bleibt `encounters-baad_1080p.nfo` auch im Radarr-Filmordner `encounters-baad_1080p.nfo`. Eine unter diesem Namen vorhandene identische Kopie wird als Hardlink eingebunden; ein bereits vorhandener Hardlink bleibt erhalten. Bei abweichendem Inhalt wird ein Konflikt gemeldet. Neue Reparaturpläne enthalten keine NFO-Löschaktionen. Bereits unter einem Filmnamen angelegte NFOs werden beim Update nicht automatisch umbenannt oder entfernt. Offene Reparaturjournale älterer Versionen können weiterhin sicher wiederhergestellt werden.

Die Reparatur erstellt zunächst temporäre Hardlinks auf dem tatsächlichen Dateisystem. Erst wenn die Vorbereitung erfolgreich ist, werden die vorgesehenen Radarr-Ziele ersetzt. Ein gemeinsamer `/data`-Mount allein garantiert unter Unraid noch keine möglichen Hardlinks: Quelle und Ziel müssen tatsächlich auf demselben geeigneten Dateisystem liegen. Die Linux-Rechte für UID/GID `99:100` müssen das Anlegen der Links und den Austausch im Zielordner erlauben.

Ein Journal unter `/config/repairs` und temporäre Sicherungen ermöglichen die Wiederherstellung bei einer Unterbrechung. Beim nächsten Start prüft die Anwendung offene Journale. Bei einem Konflikt bleiben die Sicherungen erhalten und weitere Reparaturen werden blockiert. Journale und Sicherungsdateien in diesem Fall **nicht manuell löschen**; zuerst den angezeigten Konflikt klären. Der normale Scan bleibt von der optionalen Schreibfunktion getrennt.

## Vorhandenen Film mit einer .torrent in qBittorrent aufnehmen

**Mit „qBittorrent direkt“ und „Qui“ verfügbar.** Im Qui-Modus spricht der Checker die native Qui-API für die ausdrücklich gewählte Instanz an. Er verwendet weder den qBittorrent-Proxy von Qui noch einen direkten qBittorrent-Zugang als Rückfall. Vorschau und Ergebnis nennen die verwendete Verbindung und bei Qui die Instanz-ID.

Der Film liegt bereits in Radarr, sein Torrent fehlt aber in qBittorrent: Am Film **.torrent importieren** öffnen und eine bereits vorhandene Original-`.torrent` auswählen. Die Richtung dieses Imports ist **Radarr-Quelldateien → Torrent-Zielordner**; Radarr-Dateinamen und Inhalte bleiben erhalten.

**Beim Auslesen der `.torrent` und beim Erstellen der Vorschau kontaktiert der Checker keine Tracker.** Er liest die Metadaten und lokalen Dateien und fragt Radarr sowie die gewählte Torrent-Verbindung ab – qBittorrent direkt oder Qui für die ausgewählte Instanz. Erst nach deiner Bestätigung wird die `.torrent` an qBittorrent übergeben. Ab dem Hinzufügen ist qBittorrent gemäß seiner eigenen Konfiguration für die weitere Netzwerk- und Trackerkommunikation verantwortlich.

1. Eine **vorhandene qBittorrent-Kategorie** oder **Keine Kategorie** wählen. Die Auswahl wird automatisch im Checker gespeichert, getrennt nach direkter qBittorrent-Verbindung beziehungsweise Qui-Adresse und Instanz. Sie bleibt auch nach Browser- oder Checker-Neustart erhalten. Optional mehrere vorhandene **Tags** markieren. Neue Kategorien und Tags vorher in qBittorrent/Qui anlegen.
2. Der von der gewählten Kategorie gemeldete **Speicherpfad wird automatisch übernommen**, sofern er absolut ist und innerhalb von `TORRENT_ROOT` liegt. Ist der Kategoriepfad leer, liest der Qui-Modus die Hardlink-/Reflink-Einstellung der gewählten Instanz: Bei **By Tracker**, genau einem gültigen Basisordner und eindeutiger Tracker-Zuordnung wird dessen Qui-Anzeigename als Unterordner übernommen. Der Checker verwendet Quis Zeichenbereinigung für Ordnernamen. Suchtreffer verwenden ihre geprüfte Tracker-/Indexer-Zuordnung; bei einer manuell gewählten `.torrent` werden nur die Metadaten an den Checker übertragen und ihre Tracker-Adressen lokal zugeordnet, ohne Tracker-Anfrage. Ungültige Kategoriepfade, mehrere Basisordner, unbekannte Tracker oder mehrdeutige Zuordnungen erfordern einen manuellen Pfad. Mit **Speicherpfad erneut übernehmen** kannst du die aktuelle Regel neu lesen; manuelle Änderungen bleiben sonst für diesen Import erhalten. Es gibt keinen voreingestellten Upload- oder globalen Ersatzpfad.
3. **Datei hochladen & Plan prüfen** überträgt die `.torrent` an deinen Checker, liest alle benötigten lokalen Dateien und vergleicht ihre Inhalte mit den zugehörigen Pieces der `.torrent`. Fehlende NFOs und Untertitel dürfen zusammen höchstens 1 % des Inhalts ausmachen und keine Pieces mit vorhandenen Dateien teilen. Ein mehrteiliger Torrent erhält seinen Original-Hauptordner unter dem gewählten Zielpfad; bei einer einzelnen Datei liegt der Originaldateiname direkt dort. Die Vorschau zeigt jeden vollständigen Quell- und Zielpfad sowie Kategorie und Tags.
4. Erst **Hardlinks anlegen & in qBit übernehmen** erstellt die Links und fügt die `.torrent` gestoppt hinzu. Vor der erneuten qBittorrent-Prüfung bestätigt der Checker den gestoppten Zustand und wartet gegebenenfalls laufende Prüfungen ab. Nach der Datenprüfung müssen alle verknüpften Dateien vollständig sein und mindestens 99 % des gesamten Torrents vorliegen. Nur ausdrücklich im Plan aufgeführte fehlende NFOs und Untertitel sind erlaubt. Dann startet der Checker genau diesen Torrent einmalig mit einem normalen Startbefehl und bestätigt den Zustand erneut. qBittorrents Warteschlangenregeln bleiben aktiv. Ergebnis und History zeigen den bestätigten Start sowie gegebenenfalls noch fehlende NFOs und Untertitel. Unter 99 %, bei unvollständiger Filmdatei oder unklarer Prüfung gibt es keinen automatischen Start. Die Hauptfilmdatei muss unabhängig davon exakt dieselbe Größe wie im Torrent haben. Bei einer Abweichung nennt die Meldung beide Größen und die Differenz in Byte; fehlende oder mehrere Hauptvideos werden gesondert erklärt. Suchtreffer-Größen sind noch kein Nachweis für die Größe der Hauptdatei in der `.torrent`.

Nur die Kategorie wird wiederverwendet; Tags und manuelle Pfadänderungen gelten für diesen Import. Eine gelöschte Kategorie wird mit Hinweis angezeigt und weder ausgewählt noch durch eine andere ersetzt. **Keine Kategorie** speichert eine leere Auswahl. Ein Importplan gilt 15 Minuten und lässt sich nur einmal anwenden. Während der Vorbereitung kann abgebrochen werden. Nach Übergabe an qBittorrent wird der Vorgang noch bestätigt; Abbrechen ist dann gesperrt.

Voraussetzungen sind aktivierte Schreibfunktionen unter **Settings**, ein beschreibbarer gemeinsamer `/data`-Mount und **qBittorrent 5 mit WebAPI ab 2.11**. Automatische Torrent-Verwaltung bleibt für den importierten Torrent aus, damit der ausdrücklich gewählte Pfad erhalten bleibt. Das globale Anhängen von `.!qB` an unvollständige Dateien und externe Programme beim Hinzufügen/Abschluss müssen für den Import deaktiviert sein; sonst erscheint vor dem Anlegen der Links eine Erklärung.

Für den **Import über Qui** benötigt der API-Key **Instances → Read** zum Lesen von qBittorrent-Version und Voreinstellungen sowie **Torrents → Write** zum gestoppten Hinzufügen, erneuten Prüfen, anschließenden Starten und gegebenenfalls Stoppen. `Torrents → Write` schließt den Lesezugriff ein; `Settings → Read` wird zusätzlich für die bereits beschriebenen Trackergruppen verwendet. Ein Proxy-Key ist nicht nötig. Qui muss dieselben Zielpfade in der ausgewählten Instanz verwenden können.

Unterstützt werden v1-Torrents mit einer eindeutigen Hauptfilmdatei, bis zu 256 Dateien und maximal 16 MiB Metadaten. Reine v2-, Hybrid- und Padding-Torrents werden ausdrücklich abgelehnt. Filmdatei, Samples und sonstige Beigaben müssen im ausgewählten Radarr-Filmordner vorhanden und eindeutig zuzuordnen sein. Fehlende NFOs und Untertitel sind die einzigen Ausnahmen: zusammen höchstens 1 % des Torrent-Inhalts und nur, wenn sie keine Torrent-Pieces mit vorhandenen Dateien teilen. Andernfalls lässt sich der Film nicht vollständig prüfen; der Import bleibt gesperrt. NFOs behalten im Torrent-Ziel ihren exakten Originalnamen. Eine umbenannte NFO im Radarr-Ordner kann als Quelle dienen, wenn kein passender Originalname vorhanden ist und genau eine NFO die erwartete Dateigröße hat. Anschließend muss die vollständige Torrent-Piece-Prüfung auch ihren Inhalt bestätigen; gleiche Größe allein reicht nicht. Mehrdeutige NFO-Kandidaten werden abgelehnt, die vorhandene Radarr-NFO wird nicht umbenannt. Mehrdeutige Zuordnungen, abweichende Inhalte, unsichere Pfade und bereits belegte fremde Ziele verhindern den Import. Fehlende NFOs und Untertitel werden mit Originalnamen in der Vorschau aufgeführt; für sie wird kein Hardlink angelegt. Nach dem bestätigten Start darf qBittorrent ausschließlich diese fehlenden NFOs und Untertitel nachladen. Andere fehlende Dateien verhindern den Import. Es wird nichts überschrieben oder aus Archiven extrahiert.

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

Oben auf **Radarr** startet **N Treffer auf Cross-Seeds prüfen** die Suche für exakt die aktuell gefilterte Filmliste. Tracker-Auswahl, die Regel „mindestens einer“ / „alle“, Statusfilter und Suche werden gemeinsam berücksichtigt. Zeigt die Ansicht etwa **646 Treffer**, umfasst die neue Auswahl diese 646 Filme, auch wenn die Bibliothek insgesamt 2.569 enthält. Die Auswahl ist nicht auf gerade sichtbare Cover begrenzt. Ohne Treffer ist der Button deaktiviert; der **SHA-Tiefenscan** umfasst weiterhin die gesamte Bibliothek.

Filmkennungen, Tracker und Indexer werden beim Klick festgehalten und vor der Suche intern geprüft. Spätere Änderungen an Suche, Status oder Tracker-Auswahl erweitern den Auftrag nicht. Die Suche läuft Film für Film; Fortschritt und Ergebnisse stehen im Suchdialog, abgeschlossene Filmergebnisse zusätzlich in **History**. Die Ergebnisliste zeigt ausschließlich Filme mit mindestens einem Kandidaten. Der Fortschrittszähler berücksichtigt weiterhin alle ausgewählten Filme; eine laufende oder unvollständige Suche wird auch bei leerer Trefferliste entsprechend gekennzeichnet. Das Öffnen oder Aktualisieren eines gespeicherten Ergebnisses startet keine neue Suche. **Erneut suchen** ist eine ausdrückliche neue Suchaktion.

**Suche stoppen** beendet weitere Filmabfragen und Dateiprüfungen. Eine bereits laufende Netzwerkanfrage kann bis zur nächsten Antwort beziehungsweise ihrem Timeout dauern; beim Lesen lokaler Dateien wird regelmäßig auf Abbruch geprüft. Bereits fertige Prüfergebnisse bleiben erhalten, offene Prüfungen werden als abgebrochen gekennzeichnet. Das Schließen während der Vorbereitung verhindert den anschließenden Suchstart; eine bereits gestartete Suche läuft beim Schließen weiter. Nach einem Checker-Neustart bleibt ein unterbrochener Auftrag unterbrochen; es werden keine Suchen automatisch erneut gesendet. Bei Teilantworten und Fehlern steht ausdrücklich, dass das Ergebnis unvollständig ist.

### Kandidaten prüfen und importieren

Die Treffer zeigen Titel, Such-Indexer, Torrent-Größe und verfügbare Seederzahlen. Über den Kandidaten steht **Deine Datei** mit dem Dateinamen, der exakten Filmdatei-Größe, verfügbaren Formatangaben und einem Radarr-Link aus dem letzten Bibliotheksscan. Der Scanzeitpunkt kennzeichnet den Stand; das gilt auch beim Öffnen älterer History-Einträge und ist kein rückwirkender Dateinachweis. Fehlende Dateiangaben werden ausdrücklich als nicht verfügbar angezeigt. Die Torrent-Gesamtgröße kann zusätzlich Begleitdateien enthalten. Ein ähnlicher Dateiname oder dieselbe Größe bestätigt noch keine Inhaltsgleichheit.

Die automatische Inhaltsprüfung liest ausschließlich vorhandene Dateien und funktioniert auch mit schreibgeschütztem Datenordner und deaktivierten Schreibfunktionen. Sie benötigt weder Kategorie noch Zielpfad und fügt selbst keine Torrents hinzu. Die Kandidaten werden nacheinander geprüft; passende Größen können einen vollständigen Lesevorgang pro Kandidat erfordern. Der Dialog zeigt Kandidaten- und Bytefortschritt. Ein optionaler automatischer Import beginnt erst danach.

| Ergebnis | Bedeutung |
| --- | --- |
| **Inhalt bestätigt** | Die gesamte Hauptfilmdatei und alle zugeordneten vorhandenen Dateien stimmen mit den Torrent-Pieces überein. Bestätigte Treffer stehen zuerst. |
| **Passt nicht** | Die Hauptfilmgröße oder ein geprüftes Torrent-Piece weicht ab. Der Grund steht am Treffer; sein Importbutton ist deaktiviert. |
| **Nicht vollständig prüfbar** | Etwa fehlende Metadaten, ein nicht unterstütztes Torrentformat, unklare Begleitdateien oder während der Prüfung veränderte Dateien. Das ist kein Nachweis für einen anderen Film. |
| **Prüfung abgebrochen** | Die Prüfung wurde gestoppt oder durch einen Neustart unterbrochen. Es gibt keinen vollständigen Inhaltsnachweis. |

Der Prüfkern unterstützt derzeit BitTorrent-v1-Metadaten. Fehlende NFOs und Untertitel dürfen höchstens 1 % des Torrents ausmachen und keine Torrent-Pieces mit vorhandenen Dateien teilen. Nur dann kann die Filmdatei vollständig bestätigt werden; die fehlenden Begleitdateien bleiben ausdrücklich ungeprüft. Andernfalls lautet der Status **Nicht vollständig prüfbar**. Die Hauptfilmgröße muss immer exakt stimmen. Geänderte Quelldateien verhindern einen positiven Nachweis.

**Import vorbereiten** öffnet bei bestätigten Kandidaten die bestehenden Optionen für Kategorie, Tags und Zielpfad. Bei noch ungeprüften beziehungsweise nicht vollständig prüfbaren Treffern heißt der Button **Treffer prüfen**. Vor dem Anlegen von Hardlinks werden die aktuellen Dateien erneut vollständig geprüft; ein gespeicherter Trefferstatus ersetzt diese Prüfung nicht. Erst deine Bestätigung übernimmt den geprüften Plan. Nach der qBittorrent-Datenprüfung startet der importierte Torrent automatisch ab 99 %, sofern alle verknüpften Dateien vollständig sind. Ausschließlich im Plan aufgeführte fehlende NFOs und Untertitel dürfen nachgeladen werden.

Qui 1.37.0 bietet keinen separaten Download-Proxy für die Metainfo eines Suchtreffers. Der Checker lädt die `.torrent` daher ausschließlich über die von Qui gelieferte Referenz beim konfigurierten **Prowlarr-/Jackett-Server**. Er akzeptiert nur passende Downloadpfade des zugeordneten Indexers, keine Weiterleitungen oder fremden Server und gibt seinen Qui-Key dabei nicht weiter. Fehlende Downloadreferenzen, Magnetlinks, zusätzliche HTTP-Anmeldungen und nicht unterstützte Downloadquellen können eine manuelle `.torrent`-Auswahl nötig machen. Vor dem Import werden auch die Announce-Domains der Datei mit der gewählten Trackergruppe verglichen.

Downloadreferenzen bleiben serverseitig und verfallen spätestens nach 24 Stunden beziehungsweise bei einem Neustart oder einer Änderung der Zuordnung. Vor dem Download werden Quelle und Zuordnung erneut geprüft. Prüfergebnis, Grund und Prüfzeitpunkt bleiben in History sichtbar; sie gelten für den damaligen Dateistand. Für einen späteren Import gegebenenfalls erneut suchen. Alte Ergebnisse ohne Inhaltsprüfung bleiben als ungeprüft gekennzeichnet. Das Öffnen eines gespeicherten Ergebnisses startet weder Suche noch Dateiprüfung. Nicht verfügbare oder gekürzte Einzelergebnisse werden gekennzeichnet.

### Bestätigte Treffer nach Abschluss automatisch hinzufügen

Im Suchdialog unter **Automatisch hinzufügen → Automatischen Import einrichten** wählst du eine vorhandene **Kategorie** und optional **Tags**. Die gespeicherte Kategorie dieser Torrent-Verbindung wird vorausgewählt. Die Freigabe gilt nur für den aktuellen Suchauftrag. Du kannst sie während der Suche oder nach ihrem Abschluss erteilen. Der Import beginnt erst nach vollständiger Suche und Inhaltsprüfung. Über den zugehörigen History-Eintrag kannst du den Dialog der gesamten Suche wieder öffnen.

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


## Medienangaben auf den Filmcovern

Oben auf jedem Cover stehen kompakte Tracker-Kapseln. Offene Ergebnisse ausgewählter Tracker erscheinen zuerst; bestätigte Verbindungen zu anderen aktiven Trackern folgen. Je nach Covergröße bleiben eine oder zwei Kapseln sichtbar. **+N** öffnet die vollständige Statusliste. Unter dem Cover entfällt der zusätzliche Text „Verknüpft bei …“. **Prüfdetails** zeigt die Nachweise und vollständigen Medienangaben. Das Cover selbst öffnet weiterhin den Film in Radarr. Die Dateigröße steht neben dem Erscheinungsjahr.

Mit dem Regler **Covergröße** über der Filmliste lässt sich die Darstellung von klein bis sehr groß anpassen. Die Anzahl der Spalten passt sich automatisch an. Die Auswahl wird lokal im jeweiligen Browser gespeichert; ein neuer Scan ist dafür nicht nötig.

Auflösung, Video-Codec, Dynamikumfang und Tonformat stammen aus den bereits von Radarr gelieferten Medieninformationen der Filmdatei. Beispielsweise werden `3840x2160` als **4K**, `HDR10Plus` als **HDR10+** und `DV` als **Dolby Vision** angezeigt; auf dem Cover wird Dolby Vision als **DV** abgekürzt. Bei anderen Bildmaßen bleibt die tatsächliche Pixelauflösung erhalten. Reine Pixelmaße werden nur bei bekanntem Scanverfahren in **1080p** oder **1080i** umgewandelt. Fehlt die Medienauflösung, wird die Auflösungsangabe aus Radarrs Qualitätsbezeichnung verwendet. Die Tonangaben beschreiben die von Radarr ausgewählte primäre Tonspur; **TrueHD** wird ohne ausdrückliche Atmos-Angabe nicht zu **Atmos** umgedeutet. Auf kleinen Covern steht der Video-Codec nur in den Prüfdetails.

Fehlende Medienangaben werden aus eindeutigen technischen Angaben im Filmdateinamen ergänzt, beispielsweise `[DV HDR10][EAC3 Atmos 5.1][h265]`. Vorhandene Radarr-Medienangaben haben Vorrang. Die Prüfdetails kennzeichnen Werte aus dem Dateinamen; diese Angaben sind keine zusätzliche Prüfung des Dateiinhalts. Ordnernamen werden nicht ausgewertet. Ohne passende Angaben bleibt das Feld leer; ein fehlender HDR-Wert ist insbesondere kein Nachweis für SDR.

Diese Ergänzung funktioniert beim Laden auch für ältere gespeicherte Auswertungen. Ein neuer Scan oder SHA-Tiefenscan ist dafür nicht nötig. Es werden weder zusätzliche Radarr-Abfragen noch Dateiinhaltsprüfungen ausgeführt. Ein späterer normaler Scan übernimmt die aktuellen Medienangaben aus Radarr.

## Tracker benennen und zusammenfassen

Auf der kompakten Seite **Tracker** lässt sich jeder Tracker umbenennen. Die zugehörigen Adressen sind aufklappbar. Dort können mehrere Adressen, zum Beispiel die IPv4- und IPv6-Adressen desselben Trackers, zu einem gemeinsamen Eintrag zusammengefasst werden: Ziel-Tracker wählen, die weiteren Einträge markieren und **Zusammenfassen** ausführen. Die Zuordnung wird dauerhaft gespeichert und bleibt auch nach neuen Scans erhalten.

Ein Hardlink über eine der zugehörigen Adressen reicht für den gemeinsamen Tracker aus. Die Filter „mindestens einer“ und „alle“ beziehen sich anschließend auf diese gemeinsamen Einträge. Torrent-Zähler zählen denselben Torrent innerhalb einer Gruppe nur einmal. Bei einer älteren gespeicherten Auswertung ohne diese Zähldaten wird die Anzahl erst nach einem normalen Scan angezeigt.

Mit **Adressen trennen** lässt sich eine Gruppe wieder auflösen. Der bisherige Ziel-Eintrag behält seine Auswahl; die anderen Adressen können danach einzeln ausgewählt werden. Ausblenden und Wiederherstellen gelten für die gesamte Gruppe. Während eines Scans sind Änderungen an Tracker-Namen und Gruppen gesperrt.

## Auf Unraid starten

Voraussetzungen sind Docker mit Compose und Lesezugriff des Container-Benutzers `99:100` auf die Dateien unter `/mnt/user/data`. Die Zugangsdaten werden nur lokal eingetragen.

Beispiel für einen Unraid-Aufbau. Die Hostnamen unter `.example` sind Platzhalter; trage deine erreichbaren Dienstadressen nur in der lokalen Konfiguration ein:

| Dienst oder Pfad | Wert |
| --- | --- |
| Radarr | `http://radarr.example:7878` |
| qBittorrent | `http://qbit.example:8080` |
| Gemeinsamer Host-Pfad | `/mnt/user/data` |
| Gemeinsamer Container-Pfad | `/data` |
| Filme | `/data/media/movies` |
| Serien | `/data/media/tv` |
| Torrents | `/data/torrents` |
| Dashboard | `http://unraid.example:8090` |
| App-Daten auf Unraid | `/mnt/user/appdata/xelavie-link-check` |

### Quellcode holen und Konfiguration anlegen

Klone das Repository oder entpacke das ZIP von **Code → Download ZIP**. Wechsle dann in den Projektordner.

```bash
git clone https://github.com/Xelator23/xelavie-link-check-public.git
cd xelavie-link-check-public
umask 077
cp .env.example .env
nano .env
```

In `.env` nur die Betriebsoptionen wie Port, optionalen App-Login und `UNRAID_HOST` für die Icon-Adresse setzen. **Radarr-, Sonarr- und Torrent-Verbindungen sowie die Ordner werden nach dem Start unter Settings eingetragen.** Die Radarr-Browser-URL wird für die Filmcover verwendet; die API-Adresse muss vom Checker aus erreichbar sein.

Werte mit `$` oder `#` in `.env` mit einfachen Anführungszeichen umschließen. Diese Datei nicht committen. `.gitignore` und `.dockerignore` schließen lokale Zugangsdaten aus.

Für die SQLite-Daten und den Hash-Cache das App-Verzeichnis mit passenden Rechten anlegen:

```bash
install -d -o 99 -g 100 -m 0770 /mnt/user/appdata/xelavie-link-check
```

### Lokal bauen

Docker Compose baut das Image `xelavie-link-check:local` aus diesem Quellcode. Du kannst den Build nach einem Update des Quellcodes wiederholen.

```bash
docker compose build --pull
docker compose up -d --no-build --pull never
docker compose ps
```

Danach die Oberfläche unter deinem Unraid-Host und dem konfigurierten Port öffnen, beispielsweise `http://unraid.example:8090`, und zuerst **Settings** ausfüllen, Verbindungen testen und speichern. Danach einen normalen Scan starten und auf **Tracker** die gewünschten Tracker auswählen; den SHA-Tiefenscan bei Bedarf gesondert starten.

### Unraid-Docker-Template

Baue zuerst im Projektordner auf dem Unraid-Server das lokale Image.

```bash
docker build --target runtime -t xelavie-link-check:local .
```

Kopiere [docs/unraid.xml](docs/unraid.xml) nach `/boot/config/plugins/dockerMan/templates-user/` und wähle die Vorlage unter **Docker → Add Container** aus. Das Template verwendet das lokal gebaute Image. Nach einem Update des Quellcodes musst du das Image erneut bauen und den Container mit dem neuen Image neu erstellen.

Das Template enthält keine Dienstzugangsdaten. Radarr-API-Key und die gewünschte Torrent-Verbindung nach dem Start unter **Settings** eintragen. Das Template startet standardmäßig mit `TORRENT_BACKEND=qbit`; die Auswahl lässt sich anschließend in Settings auf Qui ändern. Das Konfigurationsverzeichnis muss bereits für `99:100` beschreibbar sein. Entweder Compose oder das Unraid-Template für diesen Container verwenden, nicht beides gleichzeitig.

### Hardlink-Reparatur und Torrent-Import aktivieren

Standardmäßig sind die Schreibfunktionen deaktiviert und der Daten-Mount ist **Read Only**. Zum Aktivieren in **Settings** die Hardlink-Schreibfunktionen einschalten und speichern. Zusätzlich muss der Daten-Mount Schreibzugriff erlauben:

- **Unraid:** Den Container bearbeiten und den Mount von `/mnt/user/data` nach `/data` auf **Read/Write** stellen. Die Änderung übernehmen.
- **Compose:** In der lokalen `.env` `DATA_ACCESS_MODE=rw` setzen und den Container mit `docker compose up -d --no-build --pull never` neu erstellen.

Jede Reparatur und jeder Import erfordern weiterhin einen geprüften Plan. Manuelle Vorgänge bestätigst du einzeln; einen automatischen Import aktivierst du ausdrücklich für die betreffende Suche. Settings kann weder Docker-Mounts noch Linux-Dateirechte ändern. Zum Deaktivieren die Schreibfunktionen in Settings ausschalten; bei Bedarf den Mount wieder auf Read Only setzen. Bestehende `REPAIR_ENABLED`-Variablen gelten als Ausgangswert, solange noch keine Settings gespeichert wurden.

Ab **0.9.1** erkennt die Importvorbereitung auf Linux einen schreibgeschützten Ziel-Mount vor der aufwendigen Inhaltsprüfung. Vor dem Ausführen wird dies erneut geprüft. Auch bei Ordnerrechten `777` bleibt ein `ro`-Mount schreibgeschützt. Spätere Dateisystemfehler nennen den konkreten Fehlercode, beispielsweise `EROFS` für Schreibschutz oder `EXDEV` für eine Dateisystemgrenze, ohne vertrauliche Fehlertexte auszugeben.

### Icon in Unraid

Der laufende Container stellt sein Icon unter `/icon.png` bereit, beispielsweise `http://unraid.example:8090/icon.png`. Im Unraid-Template den Beispielhostnamen durch deinen Servernamen ersetzen. Compose bildet die Adresse aus `UNRAID_HOST` und `PORT`; beide Werte in deiner lokalen `.env` eintragen.

Bei einem bereits eingerichteten Unraid-Container nach dem Image-Update **Bearbeiten → Erweiterte Ansicht → Icon URL** öffnen und die Adresse oben eintragen. Ein Image-Update allein ergänzt das gespeicherte Unraid-Template nicht. Danach die Änderung übernehmen und die Docker-Seite neu laden. Unraid speichert das geladene Icon zwischen; für das erste Laden muss der Container laufen und erreichbar sein.

`/icon.png` liefert ausschließlich das mitgelieferte Logo und bleibt auch bei aktiviertem App-Login ohne Anmeldung erreichbar. Dieselbe Datei dient als Browser-Icon. [Icon-Datei](linkcheck/static/icon.png) · [Entwurfsprompt](docs/icon-prompt.txt).

## Ohne Docker mit Python/uv starten

[Installiere uv](https://docs.astral.sh/uv/getting-started/installation/) und starte den Checker aus dem Projektordner.

```bash
git clone https://github.com/Xelator23/xelavie-link-check-public.git
cd xelavie-link-check-public
uv sync --locked
uv run --locked xelavie-link-check
```

Danach `http://localhost:8090` öffnen und **Settings** ausfüllen. `uv` stellt Python 3.12 und die im `uv.lock` festgehaltenen Abhängigkeiten bereit. Der Start über `uv run --locked python -m linkcheck` ist ebenfalls möglich.

Optional sind Bind-Adresse, Port und Datenverzeichnis für die Anwendung wählbar:

```bash
uv run --locked xelavie-link-check --host localhost --port 8090 --config-dir ./config
```

Ohne `--config-dir` oder `CONFIG_DIR` liegt die Konfiguration unter Linux in `$XDG_CONFIG_HOME/xelavie-link-check` beziehungsweise `~/.config/xelavie-link-check`, unter Windows in `%LOCALAPPDATA%/Xelavie Link Check`. Docker verwendet weiterhin `/config`. Für ein Update im Checkout: `git pull --ff-only`, `uv sync --locked`, anschließend den laufenden Checker neu starten.

Der native Prozess braucht Zugriff auf dieselben Dateien **unter den Pfaden, die Radarr und qBittorrent melden**. Ein Start auf einem anderen PC stellt die Medien des Servers nicht automatisch bereit; eine Pfadübersetzung ist nicht enthalten. Für Docker-Dienste mit `/data/...`-Pfaden ist ein gemeinsamer, entsprechend eingebundener `/data`-Pfad auch für den nativen Prozess nötig. Der normale Scan liest nur; bestätigte Reparaturen und Importe benötigen zusätzlich Schreibrechte und ein gemeinsames Dateisystem.

Auch klassisches Python ist möglich: in einer Python-3.12+-Umgebung `python -m pip install .`, danach `xelavie-link-check` starten. Ein Wheel und ein Quellpaket lassen sich mit `uv build` erzeugen. Das Paket wird nicht auf PyPI veröffentlicht.

## Konfiguration

Die **Settings** sind in vier Bereiche aufgeteilt.

| Bereich | Was du hier einstellst |
| --- | --- |
| **Verbindungen** | Radarr, Sonarr, qBittorrent und Qui. Klappe einen Dienst auf, um Adressen und Zugangsdaten zu ändern. „Eingerichtet“ beschreibt die gespeicherten Angaben. Mit **Verbindungen testen** prüfst du die Erreichbarkeit. |
| **Ordner & Rechte** | Gemeinsamer Datenordner, Film-, Serien- und Torrentpfade sowie Schreibzugriff für Hardlinks und Importe. |
| **SeedVault** | Quellkategorien, Zielkategorien und Vorlagen. Übernimm Änderungen mit **SeedVault speichern**. |
| **Darstellung** | Farbschema und Anzeigeoptionen. Änderungen gelten sofort im aktuellen Browser. |

**Speichern** übernimmt Verbindungen und Ordner gemeinsam ohne Neustart. **Verbindungen testen** und **Qui prüfen & Instanzen laden** verwenden den Entwurf, ohne ihn zu speichern. Leere Passwort- und API-Key-Felder behalten gespeicherte Werte. Zum Entfernen gibt es einen eigenen Löschschalter. Gespeicherte Zugangsschlüssel und Passwörter werden nicht an den Browser zurückgegeben.

Bestehende Umgebungsvariablen bleiben beim Upgrade erhalten und dienen als Ausgangswerte. **Nach dem Speichern in Settings haben die gespeicherten Werte Vorrang.** Während eines laufenden Scans, einer Reparatur oder eines Imports sind Änderungen gesperrt. Änderungen an Verbindungen, Zugangsdaten oder Datenpfaden verwerfen die bisherige Auswertung und offene Pläne, damit Nachweise verschiedener Quellen nicht vermischt werden. Danach einen neuen Scan starten. Der Verlauf und Wiederherstellungsjournale bleiben erhalten.

Die Zugangsdaten liegen lokal in der SQLite-Datenbank. Den Konfigurationsordner samt Backups deshalb nur berechtigten Benutzern zugänglich machen. Port, App-Login, Konfigurationsordner und Docker-Mounts bleiben Betriebsoptionen außerhalb der Settings-Seite.

### History

Abgeschlossene Vorgänge und Fehlermeldungen stehen ausschließlich in den normalen History-Einträgen, ohne zusätzliche Ergebnisbanner darüber. Importfähige Kandidaten der letzten Suche lassen sich direkt in den Details des zugehörigen Eintrags prüfen. Die Zuordnung erfolgt über die genaue History-ID; ältere Archive ohne diese Bindung bleiben lesbar. Laufende Vorgänge, unbestätigte gültige Pläne und noch zu klärende Warteschlangen bleiben erreichbar. Bei neuen fehlgeschlagenen Scans, Reparaturen und Importen zeigen die Details den konkreten **Fehlergrund**; Zugangsdaten werden dabei ausgeblendet. Für ältere Einträge ohne gespeicherten Grund wird dies ausdrücklich angezeigt.

Die eigene Seite **History** protokolliert abgeschlossene Scans, SHA-Prüfungen, Reparaturvorbereitungen/-ausführungen und Torrent-Importe mit Erfolg, Fehler oder Abbruch. Bibliotheksfilter, Typfilter und aufklappbare Details erleichtern den Überblick. Einzelne Einträge oder der gesamte Verlauf lassen sich nach Bestätigung löschen. **Das entfernt nur History-Einträge**; Filmdateien, SHA-Cache, letzte Auswertung und Reparatur-/Importjournale bleiben erhalten. Es werden höchstens 1.000 Einträge aufbewahrt. Aktionen vor diesem Update werden nicht nachträglich rekonstruiert.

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
| `REPAIR_ENABLED` | Hardlink-Reparatur und Torrent-Import nach Vorschau und Bestätigung erlauben, standardmäßig `false`; benötigt zusätzlich einen beschreibbaren Daten-Mount |
| `MOVIE_ROOT` | Filmverzeichnis, `/data/media/movies` |
| `SERIES_ROOT` | Serienverzeichnis, standardmäßig `media/series` unter `DATA_ROOT` |
| `TORRENT_ROOT` | Torrent-Verzeichnis, `/data/torrents` |
| `CONFIG_DIR` | Beschreibbarer App-Datenordner für SQLite, Cache, Reparatur- und Importjournale; Docker: `/config`, nativ: Benutzerverzeichnis |
| `PORT` | HTTP-Port, `8090`; Compose verwendet denselben Host-Port |
| `UNRAID_HOST` | Nur Compose: Hostname für die Icon-Adresse; `unraid.example` lokal ersetzen |
| `REQUEST_TIMEOUT` | Zeitlimit für externe API-Anfragen in Sekunden, `30` |
| `APP_USERNAME` | Benutzername für den optionalen App-Login, `linkcheck` |
| `APP_PASSWORD` | Leer: kein App-Login; gesetzt: HTTP Basic Auth |
| `LOG_LEVEL` | Protokollstufe, `INFO` |

Der App-Login sollte gesetzt werden, wenn weitere Personen Zugriff auf das Netzwerk haben. Für Zugriff außerhalb des eigenen Netzes einen authentifizierten HTTPS-Zugang oder VPN verwenden. `/healthz` bleibt als einfacher Erreichbarkeitscheck ohne Anmeldung zugänglich und testet nicht die Verbindung zu Radarr oder qBittorrent.

Die eingebundenen Medien sind standardmäßig nur lesbar (`/mnt/user/data:/data:ro`). Dann sind ausschließlich `/config` und das temporäre `/tmp` beschreibbar. Für ausdrücklich aktivierte Reparaturen und Importe wird zusätzlich `/data` mit Schreibzugriff eingebunden; das Root-Dateisystem des Containers bleibt schreibgeschützt. SQLite speichert Einstellungen, Tracker-Auswahl, ausgeblendete Tracker und Hash-Ergebnisse im Konfigurationsordner. Zum Sichern den Container anhalten und den gesamten App-Konfigurationsordner einschließlich vorhandener Reparatur- und Importjournale sichern.

## Fehler eingrenzen

- **Scan scheitert an der Anmeldung:** Radarr-API-Key und die gewählte Torrent-Verbindung unter **Settings** prüfen, testen und speichern. Im Qui-Modus URL, API-Key, ausgewählte Instanz und deren API-Berechtigungen prüfen.
- **Import über Qui wird abgelehnt:** Qui-Instanz, qBittorrent-Version, Importberechtigungen und die angezeigten Einstellungen prüfen. Ein fehlgeschlagener Vorabcheck wird nicht durch einen direkten qBittorrent-Zugriff umgangen; vor Bestätigung des Plans wird kein Torrent hinzugefügt.
- **Qui-Trackername oder Gruppe ändern:** In Qui bearbeiten und anschließend **Qui-Tracker aktualisieren** wählen. Lokales Ausblenden verändert Qui nicht.
- **Datei nicht erreichbar:** Radarr und qBittorrent müssen Pfade unter dem gemeinsamen `/data`-Mount liefern. Der Scanner benötigt außerdem die Linux-Leserechte auf die Dateien.
- **Konfiguration nicht beschreibbar:** Eigentümer und Berechtigungen von `/mnt/user/appdata/xelavie-link-check` für UID `99`, GID `100` prüfen.
- **Hardlink-Reparatur deaktiviert:** Schreibfunktionen in **Settings** aktivieren und den `/data`-Mount auf Read/Write setzen. Bei einer bestehenden Unraid-Installation die gespeicherten Container-Einstellungen bearbeiten; ein neues Image reicht nicht aus.
- **Hardlink lässt sich nicht anlegen:** Schreibrechte und das tatsächliche Dateisystem von Quelle und Ziel prüfen. Auch unter einem gemeinsamen `/mnt/user/data`-Pfad kann eine Dateisystemgrenze die Verbindung verhindern. Die Link-Vorbereitung muss auf der laufenden Linux-/Unraid-Installation erfolgreich sein.
- **Reparaturkonflikt oder offene Sicherung:** Die genaue Meldung im Reparaturdialog prüfen. Abweichende Sidecars und Hauptfilmdateien mit anderen Hardlinks werden nicht ersetzt. Journale unter `/config/repairs` und zugehörige Sicherungen bis zur Klärung erhalten.
- **Keine Daten nach dem Start:** Einen Scan in der Oberfläche ausführen. Ein gesunder Container bedeutet nur, dass die Web-Anwendung läuft.
- **Lokales Image fehlt.** Baue das Image mit `docker compose build --pull` oder folge der [Anleitung für die Unraid-Vorlage](#unraid-docker-template).

```bash
docker compose logs --tail=100 linkcheck
```

## Entwicklung und Tests

```bash
uv sync --locked
uv run --locked python -m unittest discover -s tests -v
node --test tests/*.test.cjs
uv build
docker build --target test -t xelavie-link-check:test .
```

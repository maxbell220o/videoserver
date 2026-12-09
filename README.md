# Video Server für Home Assistant

Dieses GitHub-Repository enthält ein Home-Assistant-App-Repository mit dem
Add-on **Video Server**. Es lädt Videos über eine URL herunter, speichert sie
als MP4 in iCloud Drive und zeigt sie auf der Startseite in einer Mediathek zum
Ansehen und Herunterladen.

Die Mediathek ist unter Home Assistant Ingress erreichbar. Die Verwaltung unter
**Admin** ist zusätzlich mit einem eigenen Passwort geschützt. Benutzername und
Passwort werden in Home Assistant unter **Einstellungen > Apps > Video Server >
Konfiguration** festgelegt. Das Passwort nicht in GitHub eintragen. Das
Passwortfeld wird in Home Assistant maskiert; die Add-on-Konfiguration selbst
ist jedoch kein verschlüsselter Passwortspeicher.
Im Admin-Bereich lassen sich fertige Videos endgültig löschen. Dabei werden
eine bestätigte iCloud-Kopie und die lokale Kopie entfernt; bei einem
iCloud-Fehler bleibt die lokale Datei erhalten.
Der Downloadstatus unterscheidet den iCloud-Upload von einem vollständig
abgeschlossenen, in iCloud gespeicherten Video.

## Einmalige Installation über GitHub

1. Diesen Projektordner in VS Code öffnen und links **Quellcodeverwaltung**
   auswählen.
2. **Repository initialisieren** auswählen, eine erste Änderung committen und
   **Auf GitHub veröffentlichen** auswählen. Für die einfachste Installation
   das Repository öffentlich machen; Home Assistant kann dann ohne zusätzliche
   GitHub-Zugangsdaten darauf zugreifen.
3. Die angezeigte GitHub-URL kopieren.
4. In Home Assistant **Einstellungen > Apps > App-Store** öffnen.
5. Im Menü oben rechts **Repositories** auswählen und die GitHub-URL hinzufügen.
6. In der Repository-Sektion **Video Server** auswählen, installieren und
   starten.

Home Assistant lädt den Quellcode aus GitHub und baut das Add-on beim
Installieren auf dem Home-Assistant-Gerät. Der erste Build kann daher einige
Minuten dauern. Der Projektordner muss nicht manuell auf Home Assistant kopiert
werden.

## Updates

Änderungen werden in GitHub hochgeladen. Home Assistant kann danach nach
Updates suchen und die neue Version installieren. Bei einer veröffentlichten
Änderung muss `videoserver/config.yaml` eine höhere Versionsnummer enthalten.
Ein öffentliches Repository macht den Quellcode für alle sichtbar; keine
Passwörter oder privaten Zugangsdaten dort eintragen.

Bei einem normalen Add-on-Update bleiben die Videos in `/media/mediaserver`
und die Add-on-Daten in `/data` erhalten. Das Add-on darf dafür nicht
deinstalliert oder seine Daten zurückgesetzt werden.
In `/data` liegen unter anderem die Admin-Einstellungen und die iCloud-
Konfiguration; eine Add-on-Deinstallation kann diese Daten entfernen.

### Build-Fehler bei der Installation

Falls Home Assistant meldet, dass das App-Image nicht gebaut werden konnte:

1. Die aktuelle Version aus GitHub holen bzw. die Änderung committen und
   pushen.
2. Im Home-Assistant-App-Store über **⋮ > Nach Updates suchen** die
   Repository-Information aktualisieren.
3. Die Installation erneut starten.

Das Dockerfile verwendet die veröffentlichte Rclone-Version `1.76.0`; die
frühere Image-Angabe `1.72.1` gab es im Docker Hub nicht.

## iCloud Drive

Beim ersten Öffnen im Add-on die Apple-ID und das Apple-Passwort eingeben und
den Bestätigungscode von Apple bestätigen. Neue MP4s werden im Ordner
`Video Server` in iCloud Drive gespeichert. Für die Wiedergabe bleibt eine
lokale Kopie unter `/media/mediaserver`. Der lokale Videospeicher ist auf 5 GB
begrenzt. Wenn zusätzlicher Platz benötigt wird, entfernt das Add-on zuerst das
Die Mediathek behält alle erfolgreich heruntergeladenen Titel in der Liste,
auch wenn ihre lokale Cache-Kopie entfernt wurde. Beim Abspielen oder
Herunterladen wird eine solche iCloud-Kopie automatisch zurück auf den
Raspberry Pi geladen. Wenn zusätzlicher Platz benötigt wird, entfernt das Add-on zuerst das
am längsten nicht angesehene Video, aber nur, wenn der erfolgreiche iCloud-
Upload bestätigt wurde. Nicht synchronisierte Videos werden nie automatisch
gelöscht. Falls keine sichere iCloud-Kopie genug Platz freigibt, schlägt der
Download mit einer Fehlermeldung fehl. Ein aus dem lokalen Cache entferntes
Video kann durch erneute Eingabe seiner URL wieder heruntergeladen werden.
Unvollständige Downloads werden vor der Prüfung nicht in der Mediathek
angezeigt. yt-dlp wiederholt Segment-Downloads und bricht ab, wenn Segmente
nicht verfügbar sind. Die fertige Datei wird mit `ffprobe` geprüft; stark
verkürzte Videos werden nicht in iCloud hochgeladen. Anschließend wird das MP4
wie im ReiseServer mit FFmpeg (H.264, CRF 28, AAC 96 kbit/s) komprimiert, sofern
die komprimierte Datei kleiner ist. Diese verlustbehaftete Komprimierung kann
die Bildqualität reduzieren. Das Add-on setzt keine zusätzliche Grenze für
iCloud Drive. Der verfügbare Cloud-Speicher richtet sich nach dem Apple-Abo.

Die iCloud-Anmeldung läuft direkt auf Home Assistant. Rclones iCloud-Backend
ist experimentell; möglicherweise wird nach etwa 30 Tagen eine erneute
Zwei-Faktor-Anmeldung benötigt. Die Meldung „Invalid Session Token“ trat in
älteren Rclone-Versionen wegen Apples Änderung des Anmeldeverfahrens auf; das
Add-on verwendet jetzt Rclone `1.76.0`, das den Upstream-Fix enthält.

### Fehler „The downloaded file is empty“

Diese Meldung bedeutet, dass die Videoquelle keine Videodaten geliefert hat.
Das kann bei einer nicht verfügbaren Folge, einer nicht unterstützten Quelle
oder einer Zugangsbeschränkung passieren. Verwende die Seite einer einzelnen,
öffentlich abspielbaren Folge und prüfe, ob sie im offiziellen Player verfügbar
ist. Der Video Server kann keine Inhalte herunterladen, die die Quelle nicht
bereitstellt.

Für die Diagnose protokolliert das Add-on yt-dlp-Debugmeldungen, Warnungen,
Fehler und den Downloadfortschritt im Home-Assistant-App-Protokoll. URL-
Parameter sowie erkannte Authentifizierungs- und Sitzungstoken werden vor dem
Protokollieren geschwärzt. Das Protokoll kann weiterhin Video-URLs und Titel
enthalten; vor dem Teilen bitte persönliche Informationen entfernen.

## Repository-Struktur

```text
repository.yaml
videoserver/
  config.yaml
  Dockerfile
  app.py
  requirements.txt
  static/
  templates/
```

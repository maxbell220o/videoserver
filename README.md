# Video Server für Home Assistant

Dieses GitHub-Repository enthält ein Home-Assistant-App-Repository mit dem
Add-on **Video Server**. Es lädt Videos über eine URL herunter, speichert sie
als MP4 in iCloud Drive und bietet eine Mediathek zum Ansehen und Herunterladen.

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

## iCloud Drive

Beim ersten Öffnen im Add-on die Apple-ID und das Apple-Passwort eingeben und
den Bestätigungscode von Apple bestätigen. Neue MP4s werden im Ordner
`Video Server` in iCloud Drive gespeichert. Für die Wiedergabe bleibt eine
lokale Kopie unter `/media/mediaserver`.

Die iCloud-Anmeldung läuft direkt auf Home Assistant. Rclones iCloud-Backend
ist experimentell; möglicherweise wird nach etwa 30 Tagen eine erneute
Zwei-Faktor-Anmeldung benötigt. Details stehen in
[`videoserver/README.md`](./videoserver/README.md).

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

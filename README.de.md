# file:Heron

![server](https://img.shields.io/github/v/tag/phoen-ix/fileHeron?filter=v*&sort=semver&label=server&color=b45309)
![client](https://img.shields.io/github/v/tag/phoen-ix/fileHeron?filter=client-v*&sort=semver&label=client&color=b45309)
![license](https://img.shields.io/badge/license-MIT-blue)
[![CI](https://github.com/phoen-ix/fileHeron/actions/workflows/ci.yml/badge.svg)](https://github.com/phoen-ix/fileHeron/actions/workflows/ci.yml)
![self-hosted](https://img.shields.io/badge/self--hosted-Docker%20Compose-2496ED)

**Dateiaustausch zwischen einer Firma und ihren Kunden, auf dem eigenen Server.**
Ihre Mitarbeiter senden Dateien an Kunden, Kunden senden Dateien an die Firma
zurück, und nichts verlässt Ihren Server. Gedacht für Firmen, die mit ihren
Auftraggebern laufend Unterlagen austauschen - Steuerberatung, Architektur,
Agenturen, Kanzleien - und das nicht mehr über E-Mail-Anhänge tun wollen.

[English](README.md) · [Schnellstart](#schnellstart) · [Dokumentation](#dokumentation) · [Versionshinweise](RELEASE_NOTES.md)

<p align="center">
  <img src="docs/screenshots/share-page.de.png" alt="Die Seite einer Freigabe: ihre Dateien mit Prüfergebnis, Vorschau und Download, dazu der öffentliche Link" width="880">
</p>

Alle Seiten im Bild (englisch beschriftet): [Bildergalerie](docs/screenshots/README.md).

## Was es kann

- **Beide Richtungen, mit klarer Regel.** Mitarbeiter senden an einen Kunden, an
  eine Gruppe von Kunden oder an eine Adresse ohne Konto. Ein Kunde sendet an die
  Firma als Ganzes und wählt keinen Empfänger; andere Kunden sehen diesen Upload
  nur dort, wo ein Administrator eine Gruppe dafür geöffnet hat.
- **Große Dateien, die ankommen.** Fortsetzbare Uploads und Downloads bis etwa
  30 GB, auch ganze Ordner, und eine Freigabe als ein ZIP-Archiv.
- **Links für Außenstehende.** Ein öffentlicher Link mit optionalem Passwort,
  Download-Limit und lesbarer Adresse, unter dem Namen Ihrer Firma.
- **Geprüft, bevor es jemand erhält.** Jeder Upload wird auf Viren geprüft; auf
  Wunsch genehmigt eine zweite Person eine Freigabe, bevor sie hinausgeht;
  Dateien lassen sich auf der Platte verschlüsseln.
- **Passwörter ohne E-Mail.** Ein Geheimnis (ein Passwort, ein Schlüssel) ist nur
  wenige Male oder bis zu einem Datum lesbar und wird danach vernichtet.
- **Ihr eigener Betrieb.** Ein Server, Docker Compose, Updates aus der Verwaltung
  mit Weg zurück, Sicherungen mit geprüfter Wiederherstellung, ein Audit-Log.
  Deutsch und Englisch; Deutsch wahlweise mit „Sie“ oder „du“.

Ein Desktop-Client für Windows ([`client/`](client/README.md)) erledigt das
tägliche Senden und Empfangen ohne Browser.

## Im Vergleich

Gelesen am 26. Dezember 2026 auf der jeweiligen Projektseite. „-“ heißt: Die Seite
nennt es nicht; vorhanden sein kann es trotzdem.

| | file:Heron | ProjectSend | FileRise | Pingvin Share X | Gokapi | PsiTransfer | Password Pusher |
|---|---|---|---|---|---|---|---|
| Konten für Kunden, nach Auftraggeber gruppiert | ja | ja | Bezahlversion | - | Rollen | keine Konten | - |
| Kunden senden Dateien an die Firma zurück | ja | ja | - | - | - | - | - |
| Fortsetzbare Übertragung sehr großer Dateien | ~30 GB | ja | - | - | - | - | - |
| Links mit Ablaufdatum und Download-Limit | ja | ja | - | - | ja | - | - |
| Virenprüfung bei jedem Upload | ja | - | ja | ja | - | - | - |
| Vier-Augen-Genehmigung vor dem Versand | ja | - | - | - | - | - | - |
| Einmal-Geheimnisse (Passwörter) | ja | - | - | - | - | - | ja, nur das |
| Verschlüsselung gespeicherter Dateien | optional | noch nicht | Ordner | - | Ende-zu-Ende-Uploads | - | - |
| Audit-Log | ja | Aktivitätsprotokoll | Bezahlversion | - | - | - | - |
| Single Sign-on | OIDC | LDAP | ja | ja | - | - | - |
| Zwei-Faktor-Anmeldung | TOTP, Passkeys | ja | - | - | - | - | - |
| Sprachen der Oberfläche | 2 | 16 | u. a. Deutsch | 34 | - | - | 31 |
| Signierte Updates aus der Verwaltung | ja | - | - | - | - | - | - |

Was mehrere dieser Werkzeuge haben und file:Heron nicht: Upload-Links für
Personen ohne Konto, eine Installation, die ihr TLS-Zertifikat selbst holt
(file:Heron läuft hinter Ihrem Reverse-Proxy), LDAP-Anmeldung und mehr Sprachen
([eine weitere hinzuzufügen](docs/adding-a-language.md) ist beschrieben). Wer eine
allgemeine Cloud-Ablage sucht, ist mit Nextcloud besser bedient; file:Heron macht
eine Sache: den Austausch von Dateien zwischen einer Firma und ihren Kunden.

## Schnellstart

**Voraussetzungen:** ein Linux-Server mit x86-64-Prozessor (Intel/AMD) und etwa
2 GB RAM, Docker Engine 24+ mit dem Compose-Plugin 2.24+, `git`, `openssl` und
ein Reverse-Proxy auf dem Server, der HTTPS für Ihre Domain bereitstellt (Caddy,
nginx, Traefik).

**Installation** der neuesten stabilen Version, als Benutzer, der `docker`
ausführen darf:

```bash
curl -fsSLO https://raw.githubusercontent.com/phoen-ix/fileHeron/main/install.sh
bash install.sh --url=https://files.example.com --dir="$HOME/fileHeron"
```

Das Installationsprogramm prüft die Signaturen der Images, lädt das Repository in
dieser Version, schreibt `.env` mit erzeugten Schlüsseln und startet alles auf
`127.0.0.1`. Am Ende nennt es die Adresse des Einrichtungsassistenten. Richten Sie
dann Ihren Reverse-Proxy auf `127.0.0.1:8080`
([drei geprüfte Beispiele](docs/operator-guide.md#behind-a-reverse-proxy)) und
öffnen Sie diese Adresse, um das erste Administrator-Konto anzulegen. Der Assistent
fragt nach dem Firmennamen, der Zeitzone und den gewünschten Funktionen.

> **Sichern Sie `.env` getrennt.** Eine Sicherung enthält sie nicht, und ohne sie
> ist eine Wiederherstellung unlesbar: Alles Verschlüsselte hängt an einem
> Schlüssel aus dieser Datei.

## Dokumentation

Auf Deutsch:

- **[Kurzanleitung für Kunden](docs/client-guide.de.md)** - eine Seite zum
  Weitergeben an Ihre Kunden: empfangen, senden, das eigene Konto.

Auf Englisch:

| Anleitung | Für wen |
|---|---|
| [User guide](docs/user-guide.md) | alle mit einem Konto: senden, empfangen, öffentliche Links, Geheimnisse |
| [Admin guide](docs/admin-guide.md) | Administratoren: jede Seite der Verwaltung, Richtlinien, Audit-Ereignisse |
| [Operator guide](docs/operator-guide.md) | wer den Server betreibt: Installation, Reverse-Proxy, Sicherung, Updates |
| [Settings reference](docs/configuration.md) | jede Einstellung |
| [Developer guide](docs/developer-guide.md) | wer am Code mitarbeiten möchte |

Die Oberfläche, alle E-Mails und der Desktop-Client sind vollständig deutsch.
Fragen und Fehler: [ein Issue eröffnen](https://github.com/phoen-ix/fileHeron/issues/new/choose)
(gern auf Deutsch). Ein Sicherheitsproblem bitte [vertraulich melden](SECURITY.md).

## Lizenz

MIT - siehe [LICENSE](LICENSE).

<div align="center">

<img src="static/app-icon-192.png" width="76" alt="">

# AniPlayer

**Your anime library, on your own server. Pick up where you left off on desktop or Android.**

[简体中文](README.md) · **English** · [日本語](README.ja.md)

[Download installer](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest/download/AniPlayer-Installer.zip) · [Android APK](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/download/v1.30.0/AniPlayer-1.30.0.apk) · [All releases](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases)

<img src="static/login-hero.jpg" width="100%" alt="AniPlayer artwork of a moonlit lake">

</div>

AniPlayer indexes your own video files, groups episodes and specials, and saves progress per account. The desktop Web client and the Android app share a FastAPI server, a background worker and a SQLite database. No hosted server or media is included.

## Quick start

1. Start Docker with a local Linux engine and Compose 2.24 or newer. Install Python 3.10+ for the launcher.
2. Download the ZIP and [SHA256SUMS](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest/download/SHA256SUMS) from the same release. Compare the checksum and extract the entire archive.
3. To use an existing library, copy `deploy/docker/env.example` to `deploy/docker/.env` and set `ANIPLAYER_MEDIA` to its absolute path on the Docker host. The default folder is `deploy/docker/media`. Media is mounted read-only.
4. Run `Install.cmd` on Windows, `Install.command` on macOS or `sh install.sh` in a terminal. The installer selects and verifies a Linux amd64 or arm64 image.
5. Open [127.0.0.1:7894](http://127.0.0.1:7894) on the host. **Create the first administrator privately** before exposing the service. Choose `/media` in the wizard. Skip the downloader and AI steps for a local library.

The app can connect to your own HTTPS origin. Enter it on first launch and use an existing account. You can change the address on the sign-in screen. Android 15+ is the supported range.

## Other installation paths

- **Offline** — Place `AniPlayer-linux-amd64.tar.gz` or `AniPlayer-linux-arm64.tar.gz` from the same release next to `install.sh`. Keep the archive compressed. Run `sh install.sh --offline`.
- **Build from source** — Clone the repository and run `sh install.sh`. Node.js 24 builds the Web client inside Docker.
- **Compose only** — From a fresh source checkout, run the commands below. Both services must share the same image and network namespace.
- **Native** — See [the two-process setup](docs/guide/native.md) for Python 3.12, Node.js, FFmpeg and ffprobe.

```sh
set -e
cd deploy/docker
mkdir -p media
docker compose build web
docker compose up -d --no-build --pull never --wait --wait-timeout 180 web worker
```

## Operating the server

Server 1.30.1 works with the signed Android 1.30.0 app. You can refresh a local library without configuring qBittorrent. If a configured downloader stops responding, the server keeps the last confirmed snapshot. Check the connection before rescanning media that may still be downloading.

Run these from the installation root. Follow the [upgrade guide](docs/guide/maintenance.md) to preserve the project name and media mount across releases.

| Command | Purpose |
| --- | --- |
| `sh install.sh doctor` | Check the Docker engine, configuration and binding |
| `sh install.sh status` | Verify Web, Worker, networking, the account API and Web assets |
| `sh install.sh backup` | Create a private SQLite snapshot with secrets, user covers and fonts |
| `sh install.sh stop` / `start` | Stop or resume both services |
| `sh install.sh upgrade` | Back up the instance and recreate both services |
| `sh install.sh install --restore-from /path/to/backup.zip` | Recover to a new project with fresh volumes |

Back up media, external configuration and download tasks separately. Keep backups private. Use a trusted [HTTPS reverse proxy](docs/guide/network.md) with WebSocket support for remote access and watch rooms. Optional integrations may need your own provider credentials. Only use content you are authorized to access.

[Android](android/README.md) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Third-party notices](NOTICE.md)

## License

AniPlayer's own software code is available under the [PolyForm Noncommercial License 1.0.0](LICENSE). Noncommercial use, modification and redistribution are permitted subject to the license and required notices; commercial use requires separate permission. This is a source-available license, not an OSI-approved open-source license. Third-party components retain their respective licenses; project branding and artwork are outside the software license. See [NOTICE.md](NOTICE.md).

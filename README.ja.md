<div align="center">

<img src="static/app-icon-192.png" width="76" alt="">

# AniPlayer

**自分のサーバーでアニメを整理し、パソコンでもスマートフォンでも続きを楽しめます。**

[简体中文](README.md) · [English](README.en.md) · **日本語**

[インストーラー](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest/download/AniPlayer-Installer.zip) · [Android アプリ](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/download/v1.30.0/AniPlayer-1.30.0.apk) · [リリース一覧](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases)

<img src="static/login-hero.jpg" width="100%" alt="月明かりと湖を描いたログイン画面のイラスト">

</div>

AniPlayer は、自宅のパソコンや NAS にある動画を管理するセルフホスト型のメディアライブラリです。作品やエピソードを整理し、字幕と音声を切り替えたり、家族のアカウントごとに再生位置を保存したりできます。動画や共用の接続先は付属しません。

## インストール

1. Linux コンテナを実行できる Docker、Compose 2.24 以降、Python 3.10 以降を用意します。
2. 同じリリースから `AniPlayer-Installer.zip` と [SHA256SUMS](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest/download/SHA256SUMS) をダウンロードし、ハッシュ値を確認して ZIP を展開します。
3. 既存の動画を使う場合、`deploy/docker/env.example` を同じフォルダーの `.env` にコピーし、`ANIPLAYER_MEDIA` にホスト上の絶対パスを設定します。初期設定では `deploy/docker/media` が読み取り専用で共有されます。
4. Windows では `Install.cmd`、macOS では `Install.command` を開きます。ターミナルからは `sh install.sh` を実行します。
5. サーバー上で [127.0.0.1:7894](http://127.0.0.1:7894) を開き、**外部に公開する前に管理者を作成**します。ウィザードで `/media` を選択します。ダウンローダーや AI の設定は後回しにできます。

サーバー 1.30.1 では、qBittorrent を設定せずにローカルライブラリを更新できます。設定済みのダウンローダーに接続できない場合は、最後に確認した状態を保持します。

Android アプリは引き続き 1.30.0 を利用できます。初回起動時に自分の HTTPS サーバーのアドレスを入力します。Web と同じアカウントでログインしてください。サポート対象は Android 15 以降です。

## オフライン・ソースからのインストール

同じリリースの `AniPlayer-linux-amd64.tar.gz` または `AniPlayer-linux-arm64.tar.gz` を、圧縮したまま `install.sh` と同じ場所に置き、`sh install.sh --offline` を実行します。Docker エンジンのアーキテクチャーは `docker version --format '{{.Server.Arch}}'` で確認できます。

ソースからビルドする場合は次の手順を使います。

```sh
git clone --depth 1 --branch v1.30.1 https://github.com/khanomajmeri44-ctrl/Aniplayer.git
cd Aniplayer
sh install.sh doctor
sh install.sh
```

## 日常の管理

`sh install.sh status` で Web と Worker の状態を確認できます。停止と起動には `stop` と `start`、バックアップには `backup` を使います。更新時はプロジェクト名とメディアの絶対パスを維持し、バックアップを確認してから `upgrade` を実行します。

バックアップには認証情報が含まれる可能性があります。動画とホスト側の設定は別に保管してください。外部から接続する場合は HTTPS と WebSocket に対応したリバースプロキシを使用してください。

[インストール詳細](docs/guide/install.md) · [バックアップと復元](docs/guide/maintenance.md) · [HTTPS](docs/guide/network.md) · [セキュリティ](SECURITY.md) · [第三者ライセンス](NOTICE.md)

## ライセンス

AniPlayer 独自のソフトウェアコードには [PolyForm Noncommercial License 1.0.0](LICENSE) が適用されます。ライセンスの条件に従い、必要な表示を保持すれば、非商用目的での利用・改変・再配布が可能です。商用利用には別途許諾が必要です。これはソース公開型のライセンスであり、OSI が定義するオープンソースライセンスではありません。第三者コンポーネントにはそれぞれのライセンスが適用され、プロジェクトのロゴやアートワークはソフトウェアライセンスの対象外です。詳しくは [NOTICE.md](NOTICE.md) を参照してください。

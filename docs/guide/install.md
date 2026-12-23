[首页](../../README.md) / 安装　·　[原生部署](native.md)　·　[升级与恢复](maintenance.md)

# 安装 AniPlayer

预编译镜像适用于 Linux amd64 和 arm64。Windows 与 macOS 使用 Docker Desktop 的 Linux 容器。请在 Docker 引擎所在的机器上运行命令，远程 NAS 可先用 SSH 登录。安装器会检查本机目录、端口及服务页面。

## 选择安装方式

| 条件 | 入口 |
| --- | --- |
| 已装 Docker，想用图形文件管理器启动 | [解压即用](#launcher) |
| 在终端里部署发行版 | [下载命令](#terminal) |
| 网络慢或目标机器不能下载 | [离线镜像](#offline) |
| 只安装了 Docker 和 Compose | [直接使用 Compose](#compose) |
| 想改源码或加入可选的 OCR | [源码构建](#source) |
| 不使用容器 | [Python 和 Node.js](native.md) |

<a id="launcher"></a>
## 解压即用

1. 准备 Docker、Compose **2.24 或以上**和 **Python 3.10 或以上**。确保 `docker version` 有 Server 一栏，`docker compose version` 可运行。Windows 需要 `py -3` 或 `python`，其他系统使用 `python3`。
2. 下载 [AniPlayer-Installer.zip](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest/download/AniPlayer-Installer.zip) 和 [SHA256SUMS](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest/download/SHA256SUMS)，核对文件后解压到**长期保留**的目录。
3. 如果已经有收藏，先按[目录设置](#media)指定路径。想先体验空库可使用默认值。
4. 在解压出的 `AniPlayer` 中双击 `Install.cmd` 或 `Install.command`。也可以执行 `sh install.sh --open`。若 macOS 阻止双击，请核对来源与校验值，在终端使用 `sh install.sh`。
5. 看到 Web、账户服务和 Worker 均已就绪，再打开 [本机页面](http://127.0.0.1:7894)。第一个账户会成为管理员。初始向导中媒体目录填 `/media`，其余步骤可以先跳过。

默认绑定回环地址，便于安全初始化。通过 SSH 安装时不需要 `--open`。关闭终端不会停止已启动的容器。

<a id="terminal"></a>
## 终端安装

在新的空目录运行以下命令。示例固定在 v1.30.1，更新时请按[维护指南](maintenance.md)操作。

```sh
set -e
base=https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/download/v1.30.1
curl -fL --retry 3 "$base/AniPlayer-Installer.zip" -o AniPlayer-Installer.zip
curl -fL --retry 3 "$base/SHA256SUMS" -o SHA256SUMS
python3 -I -c 'import hashlib,pathlib,sys; p=pathlib.Path("AniPlayer-Installer.zip"); line=hashlib.sha256(p.read_bytes()).hexdigest()+"  "+p.name; sys.exit(0 if line in pathlib.Path("SHA256SUMS").read_text().splitlines() else "SHA-256 mismatch")'
unzip -q AniPlayer-Installer.zip
cd AniPlayer
sh install.sh
```

<a id="media"></a>
## 目录与端口

将 `deploy/docker/env.example` 复制为 `deploy/docker/.env`。不要覆盖已有配置。以下是挂载一块现有媒体盘的示例。

```dotenv
COMPOSE_PROJECT_NAME=aniplayer
ANIPLAYER_BIND=127.0.0.1
ANIPLAYER_PORT=7894
ANIPLAYER_MEDIA="/srv/Anime Library"
ANIPLAYER_MEDIA_READ_ONLY=true
ANIPLAYER_HTTPS=0
ANIPLAYER_TZ=Asia/Shanghai
```

- 宿主机路径应先存在，且 Docker 有权读取。Windows 可用 `D:/Media/Anime`，macOS 在 Docker Desktop 中允许访问对应目录。
- `./media` 相对 `deploy/docker/` 解析。只有安装器会自动创建默认目录。自定义路径请用绝对路径，确认 NAS 共享已挂载。不要选磁盘根目录、主目录或含密钥的目录。
- 应用内部使用 `/media`。下载器若看到同一目录为 `/downloads`，请在媒体根的下载器路径中设置 `/downloads`。可在宿主机先挂载 SMB / NFS 再绑定到容器。
- 只读适合浏览、播放和已有收藏。上传、改名、整理或写回媒体目录前，请备份并明确将 `ANIPLAYER_MEDIA_READ_ONLY` 改为 `false`，再执行 `upgrade` 使挂载生效。
- `COMPOSE_PROJECT_NAME` 决定数据卷名称。变更它会选用另一套状态。多个实例还需不同的端口和媒体目录。
- `ANIPLAYER_HTTPS=1` 用于 [HTTPS 反向代理](network.md)，不会自动签发证书。直接访问本机 HTTP 时保留 `0`。

<a id="offline"></a>
## 离线镜像

在部署机器确认 Docker 引擎架构。

```sh
docker version --format '{{.Server.Os}}/{{.Server.Arch}}'
```

从**同一版本**的 [Releases](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases) 下载安装器、SHA256SUMS 和匹配的镜像，将文件传到目标机器。`linux/amd64` 选择 `AniPlayer-linux-amd64.tar.gz`，`linux/arm64` 选择 `AniPlayer-linux-arm64.tar.gz`。

只解压安装器。将 `.tar.gz` 原样放到 `install.sh` 旁边，运行 `sh install.sh --offline` 或 `Install.cmd --offline`。安装器核对 SHA-256、执行 `docker image load` 并检查镜像 ID。网络中断时可重新运行在线命令续传。镜像损坏时先移走损坏的文件再下载。

离线模式限制镜像获取。元数据检索、订阅、在线弹幕等功能仍需访问对应的网络服务。

<a id="compose"></a>
## 直接使用 Compose

仅需 Docker 和 Compose 插件。以下两条路线选一条，均从对应目录根部开始。

**使用已下载的镜像**。按上节解压安装器并手动[核验](#verify)镜像。把命令中的 `amd64` 换成实际架构。

```sh
set -e
docker image load -i AniPlayer-linux-amd64.tar.gz
cd deploy/docker
mkdir -p media
docker compose config --quiet
docker compose up -d --no-build --pull never --wait --wait-timeout 180 web worker
docker compose ps
```

**使用源代码**。在源码根目录执行以下命令。

```sh
set -e
cd deploy/docker
mkdir -p media
docker compose config --quiet
docker compose build web
docker compose up -d --no-build --pull never --wait --wait-timeout 180 web worker
docker compose ps
```

两个服务使用同一镜像。Worker 共享 Web 网络空间，**替换 Web 时务必同时重建 Worker**。直接使用 Compose 需要自行备份，升级前请阅读[恢复步骤](maintenance.md)。

<a id="source"></a>
## 源码构建

```sh
git clone --depth 1 --branch v1.30.1 https://github.com/khanomajmeri44-ctrl/Aniplayer.git
cd Aniplayer
sh install.sh doctor
sh install.sh
```

首次构建需要能访问 Docker Hub、Debian、npm 和 PyPI。Node.js 24 在构建阶段编译网页，运行阶段使用 Python 3.12、FFmpeg、ffprobe 和 CJK 字体。默认构建 `proxy` 依赖。需要 CPU 画面文字识别时，在 `deploy/docker/.env` 中设置 `ANIPLAYER_EXTRAS=proxy,ocr` 再从源码构建。发行镜像没有预装 OCR 模型或 GPU 运行环境。

<a id="remote"></a>
## 在远程 NAS 完成首次设置

保留默认监听地址，在自己的电脑上打开隧道。将主机名和用户名替换为自己的值。

```sh
ssh -N -L 17894:127.0.0.1:7894 user@nas.example
```

浏览器打开 [127.0.0.1:17894](http://127.0.0.1:17894)，创建管理员，检查媒体目录。隧道仅在 SSH 运行时有效。后续跨设备访问建议通过 [HTTPS](network.md)。

<a id="verify"></a>
## 核对下载

将需要的文件和同版 `SHA256SUMS` 放在同一个目录，核对文件名和整串散列。以下以安装器为例，镜像、APK 的方法相同。

```sh
# Linux
sha256sum AniPlayer-Installer.zip
# macOS
shasum -a 256 AniPlayer-Installer.zip
```

```powershell
Get-FileHash .\AniPlayer-Installer.zip -Algorithm SHA256
```

校验值不一致时请停止安装。APK 还可以[检查签名证书](../../android/README.md#verify)。

## 本地片库与下载器

只看本地视频时，选择容器内的 `/media`，跳过下载器和 AI 设置即可。安装向导中的建议地址不代表已连接下载器。第一次使用可以先放入一部文件名和集数清晰的自有视频。查看[样例目录](../../README.zh-CN.md)或[Ubuntu Server 24.04 分步命令](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest)。

如果以后要自动追番，再配置 qBittorrent 的实际地址、凭据和路径映射。请先确认下载器和 AniPlayer 指向同一批文件。如果服务端连接失败，先恢复连接，再刷新片库。

## 检查是否可用

```sh
sh install.sh status
curl -fsS http://127.0.0.1:7894/health/ready
docker compose -f deploy/docker/docker-compose.yml logs --tail 60 web worker
```

预期两个服务都显示 `healthy`，就绪接口返回 `{"ok":true}`。最后用自己的短视频测试扫描、进入详情、播放和刷新后的进度。遇到超时、端口冲突或旧数据卷提示时，参考[故障排查](maintenance.md#faq)。提交日志前请移除所有账户、地址、文件名和令牌。

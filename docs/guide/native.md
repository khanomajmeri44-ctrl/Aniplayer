[首页](../../README.md) / 原生部署　·　[容器安装](install.md)

# 在 Linux 或 macOS 直接运行

适合调试、二次开发和自行管理进程的主机。准备 Python 3.12、Node.js 24、npm、支持 libx264 和 AAC 的 FFmpeg、ffprobe、CJK 字体和 Git。示例使用 POSIX 终端，不需要管理员权限。

## 1. 安装依赖并构建网页

```sh
git clone --depth 1 --branch v1.30.1 https://github.com/khanomajmeri44-ctrl/Aniplayer.git
cd Aniplayer
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[proxy]'
(cd frontend && npm ci && npm run build)
.venv/bin/python deploy/docker/check_media.py
```

最后一条命令生成一秒的临时音视频，实际检查编码器、探测程序和时长。若系统有多套工具，可用 `AB_MONITOR_FFMPEG`、`AB_MONITOR_FFPROBE` 指定完整路径。普通播放与可选的 XPSNR 质量分析有不同要求，后者的环境可以用 `tools/check_quality_ffmpeg.py` 单独检查。

## 2. 分离程序和数据

从源码根目录执行。先确认 `$HOME/Media/Anime` 是准备作为媒体库的目录，也可替换成已有目录。此方式直接使用当前用户的系统权限，建议为服务设置独立用户和只读媒体访问。

```sh
umask 077
mkdir -p "$HOME/.local/share/aniplayer" "$HOME/Media/Anime"
cp -R static "$HOME/.local/share/aniplayer/"
```

新建个人配置文件 `$HOME/.local/share/aniplayer/runtime.sh`，仅写入以下内容，并把 `ANIPLAYER_SOURCE` 改为真实的源码绝对路径。

```sh
export ANIPLAYER_SOURCE="$HOME/Aniplayer"
export AB_MONITOR_ROOT="$HOME/.local/share/aniplayer"
export AB_MONITOR_STATE_DB="$AB_MONITOR_ROOT/state.db"
export AB_MONITOR_LEGACY_MODULE="$ANIPLAYER_SOURCE/ab_bangumi_monitor.py"
export AB_MONITOR_STATIC="$AB_MONITOR_ROOT/static"
export AB_MONITOR_FRONTEND="$ANIPLAYER_SOURCE/frontend-dist"
export AB_MONITOR_DOWNLOADS_HOST="$HOME/Media/Anime"
export AB_MONITOR_REQUIRE_WORKER=1
export AB_MONITOR_PUBLIC_HTTPS=0
export AB_MONITOR_HOST=127.0.0.1
export AB_MONITOR_PORT=7894
export PYTHONPATH="$ANIPLAYER_SOURCE/backend:$ANIPLAYER_SOURCE"
```

仅加载自己编写的配置。请确保两个进程看到完全一致的路径和配置。数据目录里会保存账户、SQLite 写前日志、访问令牌、缓存与上传文件。

## 3. 启动两个进程

在第一个终端启动 Web。

```sh
. "$HOME/.local/share/aniplayer/runtime.sh"
cd "$ANIPLAYER_SOURCE"
.venv/bin/python -m uvicorn ab_monitor.main:app --host "$AB_MONITOR_HOST" --port "$AB_MONITOR_PORT" --no-access-log
```

在第二个终端启动 Worker。

```sh
. "$HOME/.local/share/aniplayer/runtime.sh"
cd "$ANIPLAYER_SOURCE"
.venv/bin/python -m ab_monitor.worker
```

等待 `curl -fsS http://127.0.0.1:7894/health/ready` 返回 `{"ok":true}`，打开 [Web](http://127.0.0.1:7894) 并创建管理员。媒体目录使用**本机实际路径**。长期运行时，用自己的进程管理器分别托管 Web 与 Worker，保持工作目录、账户和环境一致。

## 4. 备份与更新

在已加载配置的终端执行以下命令，通过 SQLite 的在线备份接口保存配置。

```sh
set -e
umask 077
dest="$HOME/aniplayer-$(date -u +%Y%m%dT%H%M%SZ).zip"
.venv/bin/python deploy/docker/backup.py > "$dest"
.venv/bin/python -m zipfile -t "$dest"
```

另行保存媒体、上传、更新包和配置文件。更新时请先停掉两个进程，在新目录检出目标版本，重复依赖、前端构建和探测检查。同步新版内置静态资源时保留用户字体和封面。两个进程从同一个版本启动后重新验证登录、扫描和播放。

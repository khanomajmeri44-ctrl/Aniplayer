[首页](../../README.md) / 维护　·　[安装](install.md)　·　[HTTPS](network.md)

# 维护、备份和恢复

以下命令从安装器或源码根目录运行。Windows 可把 `sh install.sh` 换为 `.\Install.cmd`。除 `doctor`、`status` 外，维护命令可能改变容器状态，请核对输出中的项目名和媒体目录。

| 命令 | 行为 |
| --- | --- |
| `sh install.sh doctor` | 检查 Docker、Compose、配置和新实例的端口 |
| `sh install.sh status` | 核对两个容器、镜像 ID、共享网络、Web 资源、就绪与账户接口 |
| `sh install.sh stop` | 停止 Worker 和 Web，保留数据卷 |
| `sh install.sh start` | 启动已创建的容器并等待健康检查 |
| `sh install.sh backup` | 在线备份应用配置，默认输出到 `deploy/docker/backups/` |
| `sh install.sh upgrade` | 准备新镜像，校验备份，同时替换 Web 和 Worker |

## 哪些文件需要备份

**原始媒体单独备份**。保护安装目录中的 `.env`、可选 `integrations.env`、业务配置备份、原发行包、证书与反向代理配置。把副本保存在另一存储设备上，并限制读取权限。

```sh
sh install.sh status
sh install.sh backup --backup-dir "$HOME/AniPlayer-backups"
```

在线备份通过 SQLite Backup API 创建一致的 `state.db`，执行 `quick_check`，连同 `secrets/`、手动上传的封面、界面字体打包，再校验 ZIP。备份中可能含有账户、会话和第三方凭据。请勿提交到 Git、发送到工单或放在公开下载目录。建议在上传、转码和配置修改空闲时执行。

| 位置 | 内容 |
| --- | --- |
| `app-data` → `/app/data` | 数据库、密钥、上传工作目录、应用更新文件和运行状态 |
| `user-covers`、`ui-fonts` | 自定义封面和字体 |
| `covers`、`image-cache`、`thumbnails` | 可重新生成的缓存和缩略图 |
| 宿主机的 `ANIPLAYER_MEDIA` | 原始视频、字幕、媒体旁的文件 |

ZIP 不包含原始媒体、下载器数据、未完成上传、转码缓存、更新 APK、宿主机配置和证书。需要保留这些内容时另行备份。每个项目的卷名前缀来自 `COMPOSE_PROJECT_NAME`。

## 更新发行版

1. 确认现有实例健康，先执行一次手动备份。保留现有的安装器、镜像归档和配置。
2. 把新版 ZIP 解压到新的目录，复制自己的 `deploy/docker/.env` 和可选 `integrations.env`。**保持项目名不变**，将 `ANIPLAYER_MEDIA` 写成原媒体库的绝对路径。旧版若用默认目录，应指向旧目录中的 `deploy/docker/media`。不要直接用空目录替换原库。
3. 在新目录运行以下命令。离线用户先放好新版镜像，再给 `upgrade` 追加 `--offline`。

```sh
sh install.sh status
sh install.sh upgrade --backup-dir "$HOME/AniPlayer-backups"
sh install.sh status
```

4. 用原账户登录，确认片库数量、随机一集的播放和观看进度，再保留一份新备份。确认更新完成前不要清理旧目录或镜像。

更新时会为原镜像增加本地 `aniplayer-local-backup` 标签。准备或备份失败时不会执行容器替换。若故障出现在替换之后，请检查两个服务和新旧版本的数据格式。**不会自动把较旧的程序指向已升级的数据库**。需要回退时用旧发行包和升级前备份在新项目中恢复。

源码版可以在另一个目录检出目标标签后按同样步骤执行 `upgrade`。使用默认媒体路径并主动更换目录时才传 `--accept-media-change`。

## 从备份恢复

只将可信来源的备份恢复到全新项目。请先确认备份散列并准备匹配的发行包。原实例若还在运行，先停止它，防止两个 Worker 同时处理同一批下载和外部账号。先使用只读媒体挂载。

在新安装目录复制 `env.example` 为同目录的 `.env`，设置新的项目名、不同的端口和正确的媒体路径。下面是一份示例配置。

```dotenv
COMPOSE_PROJECT_NAME=aniplayer-recovered
ANIPLAYER_BIND=127.0.0.1
ANIPLAYER_PORT=17895
ANIPLAYER_MEDIA=/srv/Anime
ANIPLAYER_MEDIA_READ_ONLY=true
```

```sh
sh install.sh install --restore-from "$HOME/AniPlayer-backups/your-backup.zip"
sh install.sh status
```

浏览器访问 [127.0.0.1:17895](http://127.0.0.1:17895) 并用原账户登录。恢复程序拒绝已有实例、同名数据卷、非法归档路径和损坏的数据库。恢复中断后请保留原始备份，检查错误，并另选未使用的项目名重试。不要在可能含数据的项目上执行 `docker compose down -v`。

## 从旧版 Compose 迁移

旧项目可能使用 `docker_app-data`。安装器在默认项目下检测到它会暂停。以下流程只适用于你确认使用了同一套数据布局的旧 Web 容器。

1. 记录旧版 `docker compose ps -a`、镜像 ID、媒体挂载和配置。停用外部下载与整理任务。保留原容器及全部数据卷。
2. 在旧 Compose 目录中确认旧容器的目录。若数据库、密钥或静态文件位置不一致，先用旧应用提供的备份能力，核对内容后再迁移。以下示例使用旧容器中明确存在的 `/app/data/state.db` 和 `/app/static`。在 POSIX 终端把 `NEW` 改为解压后的新版目录。

```sh
set -e
umask 077
NEW=/path/to/AniPlayer
docker compose exec -T web test -f /app/data/state.db
docker compose exec -T -e AB_MONITOR_ROOT=/app/data \
  -e AB_MONITOR_STATE_DB=/app/data/state.db -e AB_MONITOR_STATIC=/app/static \
  web python - < "$NEW/deploy/docker/backup.py" > migration.zip
python3 -m zipfile -t migration.zip
```

3. 确认 ZIP 完整，在维护窗口停止旧双服务。按上节在不同项目名和新端口恢复。原始媒体、下载器任务和宿主配置需另行核对。

<a id="faq"></a>
## 常见问题

| 现象 | 先检查什么 |
| --- | --- |
| 容器启动但页面无法打开 | 确认访问的是部署机，检查 `status` 和 `docker compose -f deploy/docker/docker-compose.yml logs --tail 80 web worker`。端口占用时修改 `ANIPLAYER_PORT` |
| 显示 Worker 未就绪 | 检查数据库卷权限和网络。两个服务要用同一镜像。保留备份后同时重建两个服务 |
| 旧容器只剩一个，或升级中断 | 先检查 `docker compose ps -a` 和镜像。确认备份有效、原挂载和项目名无误后，在 `deploy/docker` 运行 `docker compose up -d --no-build --pull never --force-recreate --wait web worker` |
| 新版镜像已下载但版本不变 | 重复安装会保留现有实例。要更换镜像请运行 `upgrade` |
| NAS 上看不到视频 | 先确认共享盘在线，再在两个容器内分别检查 `/media`。安装器不会替你创建自定义挂载点 |
| 扫描完成但播放按钮不可用 | 在 Web 容器运行 `python /usr/local/bin/aniplayer-check-media.py`。检查文件是否完整、能否读取，再进行完整扫描 |
| 本地片库可播放，但后台刷新提示缺少 qB 凭据 | 使用自托管 1.30.0 且从未设置下载器时，请备份后升级到 1.30.1 或更高版本。只用本地文件无需填写下载器账号 |
| 清除下载器设置后仍提示有未确认的文件 | 恢复原下载器的连接，核对路径和任务状态，等文件写完后刷新。不要手动修改数据库或强行把下载中的文件标为完整 |
| 无法获取元数据 | 本地播放与在线匹配可分别排查。检查网络连接、第三方配置和人工确认列表 |
| 登录后回到首页又要求登录 | 检查 HTTPS、域名、代理头和 `ANIPLAYER_HTTPS` 是否一致 |
| 断网或校验未通过 | 使用同一发行版的安装器和离线镜像。不要修改校验清单来跳过验证 |

[安全反馈](../../SECURITY.md) · [提交问题](https://github.com/khanomajmeri44-ctrl/Aniplayer/issues/new/choose)

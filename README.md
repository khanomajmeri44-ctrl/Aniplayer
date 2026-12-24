<div align="center">

<img src="static/app-icon-192.png" alt="" width="84">

# AniPlayer

**把收藏的番剧放在自己的服务器上，在电脑和手机之间接着看。**

[简体中文](README.md)　·　[English](README.en.md)　·　[日本語](README.ja.md)

[![Checks](https://github.com/khanomajmeri44-ctrl/Aniplayer/actions/workflows/checks.yml/badge.svg?branch=main)](https://github.com/khanomajmeri44-ctrl/Aniplayer/actions/workflows/checks.yml)
[![Release](https://img.shields.io/github/v/release/khanomajmeri44-ctrl/Aniplayer?label=Release&color=367fb9)](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest)
[![Docker](https://img.shields.io/badge/Docker-amd64%20%C2%B7%20arm64-287faa?logo=docker&logoColor=white)](docs/guide/install.md)
[![Android](https://img.shields.io/badge/Android-15%2B-30795c?logo=android&logoColor=white)](android/README.md)
[![License](https://img.shields.io/badge/license-PolyForm%20Noncommercial%201.0.0-367fb9)](LICENSE)

[**下载服务端安装器**](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest/download/AniPlayer-Installer.zip)　·　[**下载 Android APK**](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/download/v1.30.0/AniPlayer-1.30.0.apk)　·　[**安装指南**](docs/guide/install.md)　·　[**Ubuntu 24.04 教程**](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest)　·　[**更新记录**](CHANGELOG.md)

<img src="static/login-hero.jpg" width="100%" alt="AniPlayer 登录页插画，月光下的小镇与湖面">

</div>

AniPlayer 是一套自托管的番剧媒体库。指定一个已有视频的目录，就可以从网页整理剧集、选字幕、记录进度。家人可以用各自的账户观看，也可以创建房间一起看。媒体文件由你保管，项目不提供片源或公共服务器。

## 从哪里开始

| 我想做的事 | 下载或入口 | 准备好 |
| --- | --- | --- |
| 在电脑上第一次安装 | [一键安装器 ZIP](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest/download/AniPlayer-Installer.zip) | Docker、Compose 2.24+、Python 3.10+ |
| 在 NAS 或 Linux 上部署 | [Docker Compose 指南](docs/guide/install.md#compose) | Docker、媒体目录、终端 |
| 目标机器不能下载镜像 | [离线安装](docs/guide/install.md#offline) | 同一发行版的安装器和匹配架构的镜像 |
| 直接运行源码 | [原生部署](docs/guide/native.md) | Python 3.12、Node.js 24、FFmpeg 和 ffprobe |
| 连接已有服务器 | [Android 指南](android/README.md) | APK、自己的 HTTPS 地址和账户 |

### 一键安装

先启动 Docker，让它使用本机的 Linux 容器引擎。**完整解压**安装器，在 `AniPlayer` 文件夹中选择系统对应的入口。

| Windows | macOS | Linux / SSH |
| :---: | :---: | :---: |
| 双击 `Install.cmd` | 双击 `Install.command` | 运行 `sh install.sh` |

安装器会识别 CPU 架构，下载并核验镜像，启动 Web 与 Worker，检查网页资源、账户接口和后台心跳。首次下载可能需要几分钟。重复运行会保留现有实例。

1. 在部署机器打开 [127.0.0.1:7894](http://127.0.0.1:7894)，**先创建管理员**。在 NAS 上可通过 [SSH 转发](docs/guide/install.md#remote) 完成这一步。
2. 将视频放到 `deploy/docker/media/`，或在安装前把 [配置示例](deploy/docker/env.example) 复制为同目录的 `.env`，将 `ANIPLAYER_MEDIA` 改为已有媒体目录的绝对路径。向导内选 `/media`。
3. 跳过暂时用不到的下载器和 AI，进入片库。要用手机访问，再为服务配置 [HTTPS](docs/guide/network.md)。

<details>
<summary><strong>习惯终端？从源码安装指定版本</strong></summary>

```sh
git clone --depth 1 --branch v1.30.1 https://github.com/khanomajmeri44-ctrl/Aniplayer.git
cd Aniplayer
sh install.sh doctor
sh install.sh
```

源码入口会在本机构建镜像。无需在宿主机安装 Node.js。安装后的命令见[维护与恢复](docs/guide/maintenance.md)。

</details>

## 从一集开始

<table>
<tr>
<td width="73%" valign="top">

**先在网页上整理片库**

<img src="docs/images/setup.jpg" width="100%" alt="创建管理员后的真实 Web 初始化向导">

本地盘、已挂载的 NAS 目录都能作为来源。扫描后可手动核对匹配结果，修正分季、特别篇和封面。电脑端支持音轨、字幕、弹幕和同步观看。

</td>
<td width="27%" valign="top">

**再用手机接着看**

<img src="docs/images/android.png" width="100%" alt="Android 首次启动，服务器地址为空">

</td>
</tr>
</table>

| 能力 | 使用方式 |
| --- | --- |
| 追番与订阅 | 浏览新番、筛选发布组和字幕，按需连接 qBittorrent，查看下载任务与缺集 |
| 媒体播放 | 根据设备和文件选择原片或转码，切换内封或外置字幕，记录各账户的观看进度 |
| 一起看 | 创建房间、邀请成员，共享播放位置。反向代理需支持 WebSocket |
| 小寻 | 配置兼容的模型后，用自然语言找番、查询任务或协助核对刮削结果 |
| 家庭共享 | 用邀请码、权限和流量限制管理成员。Web 支持简中、繁中、日语、英语 |

默认仅监听本机，媒体挂载为只读。先确认目录映射与权限，再启用写入、自动整理或外部服务。详见[第一次使用](README.zh-CN.md)。

## 下载与核验

本次服务端为 **1.30.1**，Android 沿用已签名的 **1.30.0**。已安装该客户端的用户无需重新安装。

在[发行页](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest)选择同一版本的文件。安装器在线安装时会自行下载对应镜像。

| 文件 | 用途 |
| --- | --- |
| [AniPlayer-Installer.zip](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest/download/AniPlayer-Installer.zip) | 跨平台启动器、Compose 配置和镜像校验信息 |
| [AniPlayer-linux-amd64.tar.gz](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest/download/AniPlayer-linux-amd64.tar.gz) | Intel / AMD 64 位 Docker 引擎 |
| [AniPlayer-linux-arm64.tar.gz](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest/download/AniPlayer-linux-arm64.tar.gz) | ARM64 NAS、Apple 芯片等设备上的 Linux 容器 |
| [AniPlayer-1.30.0.apk](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/download/v1.30.0/AniPlayer-1.30.0.apk) | 已签名的 Android 客户端，首次使用需要填写服务器地址 |
| [SHA256SUMS](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest/download/SHA256SUMS) | 核对下载文件的 SHA-256，[查看方法](docs/guide/install.md#verify) |

## 项目导航

[安装与排错](docs/guide/install.md) · [反向代理](docs/guide/network.md) · [备份与升级](docs/guide/maintenance.md) · [Android 客户端](android/README.md) · [参与开发](CONTRIBUTING.md) · [安全报告](SECURITY.md) · [第三方声明](NOTICE.md)

`backend/ab_monitor` 提供 FastAPI 服务和常驻 Worker，使用 SQLite 保存状态。`frontend` 是 React 和 TypeScript 网页，`android` 是 Kotlin 客户端。安装和打包脚本位于 `deploy/docker`。

## 许可证

AniPlayer 自有软件代码采用 [PolyForm Noncommercial 1.0.0](LICENSE) 许可证：允许非商业目的的使用、修改及分发，须遵守许可原文并保留相关声明；商业使用需另行取得授权。该许可证限制商业用途，因此属于源码公开（source-available）许可，而非 OSI 定义的开源许可证。第三方组件继续适用各自的许可，项目标识和美术资源不在软件许可授权范围内，详见 [NOTICE.md](NOTICE.md)。

请只使用你有权访问和分享的媒体。

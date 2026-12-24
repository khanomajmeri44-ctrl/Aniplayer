[首页](README.md)　·　[安装](docs/guide/install.md)　·　[English](README.en.md)　·　[日本語](README.ja.md)

# 第一次使用 AniPlayer

刚装好时，先用一部自己的短片确认扫描和播放。等这两步顺畅了，再接入下载器、元数据或 AI 服务，遇到问题也更容易定位。

## 1　创建管理员

首次访问会显示「创建管理员账户」。首个账户可以管理服务和成员，请设置独立强密码。在你完成这一步之前，只允许可信设备访问站点。若新部署直接出现已有账户登录页，请检查 Compose 项目名和数据卷是否复用了旧实例。

<img src="docs/images/setup.jpg" alt="首次使用时的三步向导" width="760">

## 2　指向媒体目录

以 Docker 部署为例，假设你的文件位于宿主机的 `/srv/Anime`。在 `deploy/docker/.env` 中填写 `ANIPLAYER_MEDIA=/srv/Anime`，安装或更新后，向导内看到的是 `/media`。

```text
/srv/Anime/
├── 月光列车 (2026)/
│   ├── 月光列车 - 01.mp4
│   ├── 月光列车 - 01.zh-Hans.srt
│   └── 月光列车 - 02.mkv
└── 海风来信/
    ├── 海风来信 - 01.mkv
    └── 海风来信 - SP01.mkv
```

以上是虚构的示例文件名。一个目录存放一部作品，集号清晰、字幕与视频主名一致，通常更容易识别。原生部署则直接填写宿主机路径。首次扫描速度取决于文件数量、硬盘和元数据服务的响应。

- **片库** 显示本地条目。打开详情可核对文件、分集、音轨、字幕和封面。
- **待确认** 表示匹配结果需要你核对。片名或年份相似时，可手动查找并绑定正确条目。
- **任务** 用来检查扫描、下载和后台处理进度。刚复制的文件请等待写入完成。
- **我的** 管理账户、观看偏好和服务连接。管理员可以回到「服务连接」再次运行向导。

## 3　观看与同步

从剧集详情点「开始播放」。尝试拖动进度，关闭页面后重新进入，确认当前账户能接着看。安卓端连接同一站点和账户即可共用进度。邀请家人时，创建单独账户并按需分配权限。一起看房间需要反向代理完整转发 WebSocket。

## 4　按需打开更多能力

| 需求 | 操作与注意事项 |
| --- | --- |
| 自动收集新集 | 在服务连接中测试 qBittorrent。两个容器的回环地址指向 AniPlayer 所在网络空间，请填入容器实际可访问的 WebUI 地址 |
| 连接下载目录 | 确认下载器内的目录和应用内 `/media` 对应同一批文件。上传、整理等写入操作需要单独授权 |
| 补充元数据 | 先核对作品，再配置需要的提供方。外部网络不通不会阻止已识别的本地文件直接播放 |
| 使用小寻 | 配置可用的模型、服务地址和密钥，再为成员开放所需权限。发送给模型的上下文可能包含作品名、任务和你输入的内容 |
| 使用网盘 | 发行版不附带第三方登录凭据或专有应用密钥。相关连接需使用你获准使用的应用配置。启用前请阅读 [PikPak 任务与保留规则](docs/PIKPAK.md) |

### 可选服务配置

仅管理员在确有合法接入配置时才需要此项。下载器、模型等常规设置通过界面完成。需要外部应用参数的集成可将授权参数写入本机的 `deploy/docker/integrations.env`，限制文件权限后运行 `sh install.sh upgrade`。

| 组件 | 可选环境变量 |
| --- | --- |
| PikPak | `ANIPLAYER_PIKPAK_CLIENT_ID`、`ANIPLAYER_PIKPAK_CLIENT_SECRET`、`ANIPLAYER_PIKPAK_CAPTCHA_SALTS` |
| 夸克 | `ANIPLAYER_QUARK_AGENT_CLIENT_ID`、`ANIPLAYER_QUARK_SIGN_KEY`、`ANIPLAYER_QUARK_TV_CLIENT_ID`、`ANIPLAYER_QUARK_TV_SIGN_KEY` |

缺少对应授权参数时，部分网盘登录能力不可用。不要共享该文件、完整的 Compose 配置输出、Cookie 或带账号的截图。

## 常用链接

[手机接入](android/README.md) · [配置 HTTPS](docs/guide/network.md) · [备份与恢复](docs/guide/maintenance.md) · [故障排查](docs/guide/maintenance.md#faq) · [隐私与安全](SECURITY.md)

## 许可证

AniPlayer 自有软件代码采用 [PolyForm Noncommercial 1.0.0](LICENSE) 许可证：允许非商业目的的使用、修改及分发，须遵守许可原文并保留相关声明；商业使用需另行取得授权。该许可证限制商业用途，因此属于源码公开（source-available）许可，而非 OSI 定义的开源许可证。第三方组件继续适用各自的许可，项目标识和美术资源不在软件许可授权范围内，详见 [NOTICE.md](NOTICE.md)。

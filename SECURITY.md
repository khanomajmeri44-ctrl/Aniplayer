[首页](README.md) / 安全

# 安全与隐私

请优先在[最新发行版](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/latest)上复现问题。不要在公共 Issue、讨论区或 Pull Request 中披露未修复的漏洞、可复用的凭据或真实用户数据。

## 私下提交报告

优先使用 [GitHub 私密漏洞报告](https://github.com/khanomajmeri44-ctrl/Aniplayer/security/advisories/new)。如果此入口暂时不可用，请仅提交一条请求建立私下联系的普通 Issue，避免公开技术细节。

报告中请提供受影响版本、安装方式、触发条件、影响范围和基于虚构数据的最小复现。请移除域名、IP、用户标识、Cookie、密钥、文件路径和媒体名称。只在自己有权测试的隔离环境中进行验证。

## 部署时

- 第一个账户拥有管理员权限。保持默认回环监听，在本机或 SSH 隧道中完成初始化。
- 使用可信证书和 HTTPS 接入。仅在正确配置了反向代理后启用 `ANIPLAYER_HTTPS`。
- 为家人分配独立账户和最小权限。授予上传、整理、清理、AI 工具和下载管理权限前，请确认实际影响。
- 默认以只读方式挂载媒体。不向浏览器或公网暴露 Docker API、下载器后台、数据库、配置目录或备份。
- 保管好 `.env`、`integrations.env`、本机密钥和配置备份。不要分享完整的 `docker inspect`、`docker compose config` 或网络抓包。
- 外部元数据、字幕、弹幕与模型服务会收到完成请求所需的部分信息。启用前请确认对应服务的数据处理方式。
- 安装前核对 SHA256SUMS。Android 用户还可对照[签名证书](android/README.md#verify)。

如果怀疑账号或密钥泄露，请先限制外部访问、吊销受影响的会话与令牌、更新密码，保留脱敏后的时间线和日志并私下报告。

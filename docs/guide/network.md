[首页](../../README.md) / 网络　·　[安装](install.md)　·　[Android](../../android/README.md)

# 让手机通过 HTTPS 访问

先在部署机或通过 [SSH 隧道](install.md#remote)创建管理员，确认本机网页可用。Android 发行版不会提供公共服务器，需要填写你自己的 HTTPS 站点。以下示例使用保留域名 `media.example.com`，部署前请替换为你控制的实际域名。

## 同机反向代理

让域名解析到代理，使用设备信任的证书。以下示例假设反向代理进程与 Docker 在同一台主机上，AniPlayer 仍只绑定 `127.0.0.1:7894`。推荐独立域名的根路径。网页会直接请求 `/api/`、`/assets/`、`/static/` 和 `/watch`。

<details open>
<summary><strong>Caddy</strong></summary>

```caddyfile
media.example.com {
    reverse_proxy 127.0.0.1:7894
}
```

在应用代理配置前检查域名和证书签发条件。若代理本身运行在容器内，其 `127.0.0.1` 指向代理容器。可将代理加入 AniPlayer 项目网络，以 `web:7894` 为上游，保留数据库和媒体目录的隔离。

</details>

<details>
<summary><strong>Nginx</strong></summary>

将 `map` 放在 `http` 块中。替换域名、证书和私钥路径，按上传需求设置请求体上限。

```nginx
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}

server {
    listen 443 ssl;
    server_name media.example.com;
    ssl_certificate     /etc/nginx/tls/fullchain.pem;
    ssl_certificate_key /etc/nginx/tls/privkey.pem;
    client_max_body_size 2g;

    location / {
        proxy_pass http://127.0.0.1:7894;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Host $http_host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_read_timeout 3600s;
    }
}
```

先用 `nginx -t` 校验，再按本机服务管理方式重载。不要缓存登录、账户、接口或带鉴权信息的媒体请求。请避免在代理访问日志中保留敏感查询参数。

</details>

## 切换并验证

1. 确认证书与域名有效，在 `deploy/docker/.env` 中设置 `ANIPLAYER_HTTPS=1`，保持本地端口不变。它会影响会话 Cookie，之后使用 HTTPS 访问。
2. 在安装目录执行 `sh install.sh upgrade` 让新配置同时进入两个服务。离线用户追加 `--offline`。
3. 打开 `https://media.example.com/health/ready` 查看就绪状态，再用隐私窗口登录，刷新后应仍保持登录。
4. 播放有权访问的本地视频，测试拖动进度、切换字幕。使用一起看时检查浏览器开发工具中的 WebSocket 连接能否保持。
5. Android 首屏填入 `https://media.example.com/` 并用同一账户登录。手机的 `127.0.0.1` 只指向手机本身。

若只供家庭使用，优先在可信的局域网或私人 VPN 上提供服务。不要把下载器管理端口、Docker API、数据库或备份目录暴露到互联网。

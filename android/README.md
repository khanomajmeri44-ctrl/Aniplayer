[AniPlayer](../README.md) / Android　·　[连接指南](../docs/guide/network.md)　·　[发行记录](../CHANGELOG.md)

# Android 客户端

<img align="right" src="../docs/images/android.png" alt="首次启动时填写自己的服务器地址" width="220">

[**下载 AniPlayer 1.30.0 APK**](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/download/v1.30.0/AniPlayer-1.30.0.apk) · [版本说明](androidApp/release-notes/AniPlayer-1.30.0.md)

支持 Android 15 及以上。当前 APK 包含 arm64-v8a、armeabi-v7a、x86 和 x86_64 原生库。最低安装 API 仍为 26，较早的系统不在功能保证范围内。

1. 先在网页端完成服务器初始化，创建账户并配置[可信的 HTTPS 入口](../docs/guide/network.md)。
2. 下载同一发行版的 APK 和 SHA256SUMS，核验后安装。
3. 第一次启动时输入站点根地址，例如 `https://media.example.com/`。不要粘贴带有用户名、密码、播放参数或临时令牌的链接。
4. 使用该站点的账户登录。之后可在登录页修改服务器地址。

应用初始没有预置服务地址。未选择站点时，后台更新提醒不会向预设主机发请求。手机本机的 `127.0.0.1` 无法指向电脑。出现证书错误时，请检查证书链、主机名和手机系统时间。

公开发行版的包名为 `app.aniplayer`，使用独立签名。不同包名的应用可以共存，账户和本地设置不会自动迁移。覆盖安装更新需来自相同包名和签名的发行渠道。

<br clear="right">

<a id="verify"></a>
## 验证 APK

```sh
apksigner verify --verbose --print-certs AniPlayer-1.30.0.apk
```

本发行渠道证书的 SHA-256 指纹为

```text
47bcde96b8346669ea1aa77f3d8b75468b19e3be06be72cda29eaeaefc4c3d77
```

证书指纹用于确认签名身份，下载文件本身的散列请对照 [SHA256SUMS](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases/download/v1.30.0/SHA256SUMS)。如果自行签名，请保管好自己的密钥，之后的更新也要使用它。

## 本地构建

准备 JDK 17、Android SDK Platform 37 和 Android SDK Build Tools，设置 `ANDROID_HOME` 或使用 Android Studio 生成本地 `local.properties`。在当前目录运行以下命令。Windows 使用 `gradlew.bat`。

```sh
./gradlew :shared:jvmTest :androidApp:testDebugUnitTest :androidApp:lintDebug
./gradlew :androidApp:assembleDebug
./gradlew :androidApp:assembleRelease
```

构建产物位于 `androidApp/build/outputs/apk/`。`androidApp` 提供 Compose 界面和播放器，`shared` 提供模型、网络层和跨模块业务逻辑。调试包可用 `local.properties.example` 配置模拟器调试入口。发行包构建时请保持 `aniplayer.releaseApiBaseUrl` 为空，从首屏连接服务器。

未设置签名时，Gradle 生成未签名的 Release APK。可用 Android SDK 提供的 `zipalign` 和 `apksigner` 在本机离线签名，也可通过本地属性设置 `aniplayer.release.storeFile`、`aniplayer.release.storePassword`、`aniplayer.release.keyAlias` 和 `aniplayer.release.keyPassword`。签名文件应放在仓库外，勿上传到 Issue、Git 或构建日志。

## 为自建站点提供客户端更新

站点管理员可从同一发行版取回已核验的 `AniPlayer-1.30.0.apk` 和 `AniPlayer-1.30.0.md`，放在服务端 `AB_MONITOR_APP_RELEASES` 指向的目录。Docker 中默认为 `/app/data/app-releases`。请确保两个文件归属正确且 Web 进程可读。使用已登录账户检查 `/api/v1/app/latest` 返回的版本、下载地址和更新说明。更换站点时应当继续使用同一个签名渠道。

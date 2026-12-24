[首页](README.md) / 项目与第三方声明

# 项目与第三方声明

AniPlayer 项目自有软件代码采用 [PolyForm Noncommercial License 1.0.0](LICENSE)。在许可条款范围内，非商业目的的使用、修改和分发均获授权；商用需另行取得授权。该许可不改变第三方代码、字体、工具、模型或商标的既有许可和权利。项目自有标识、Logo 和美术资源不属于该软件许可证的授权范围（另有明确许可的除外）。

本仓库的非商用许可仅适用于项目权利人有权授权的自有代码；对第三方组件的使用、修改和分发仍遵循其自身许可证，不附加本项目的非商用限制。第三方许可证要求提供源代码、版权声明或其他材料的义务仍然适用。

## 随附资源

| 组件 | 位置与许可资料 |
| --- | --- |
| 思源黑体、Child Fun Sans、Xiaolai、Yozai 及预览 | [字体目录](static/fonts) · [著作权与 SIL Open Font License 1.1](static/fonts/OFL.txt) |
| hls.js | [项目](https://github.com/video-dev/hls.js) · [随附许可](static/HLS-LICENSE.txt) |
| Gradle Wrapper | [Gradle](https://github.com/gradle/gradle) · [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0) |

某些界面选项会引用设备已安装的字体。发行包不附带 Microsoft 等线、微软雅黑字体文件或它们的预览子集。

## 运行和构建依赖

- Python 运行库与可选依赖见 [pyproject.toml](pyproject.toml)。镜像基于 Python 与 Debian，保留系统软件包的 `/usr/share/doc/*/copyright` 信息。FFmpeg 的上游源码与构建信息见 [FFmpeg](https://ffmpeg.org/download.html) 和 [Debian 源码包](https://sources.debian.org/src/ffmpeg/)。
- Web 依赖及版本见 [package-lock.json](frontend/package-lock.json)。包含 React、Vite、hls.js、[Mediabunny](https://github.com/Vanilagy/mediabunny) 及其相关模块。部分媒体模块使用 [MPL 2.0](https://www.mozilla.org/MPL/2.0/)。
- 浏览器软件转码使用 [ffmpeg.wasm](https://github.com/ffmpegwasm/ffmpeg.wasm) 的 `@ffmpeg/core 0.12.10`。该核心包声明 GPL-2.0-or-later。参见[上游构建脚本](https://github.com/ffmpegwasm/ffmpeg.wasm/tree/main/build)和 [GPL 2.0](https://www.gnu.org/licenses/old-licenses/gpl-2.0.html)。
- Android 组件见 [Gradle 版本目录](android/gradle/libs.versions.toml) 和 [应用依赖](android/androidApp/build.gradle.kts)，包括 AndroidX、Compose、Ktor、Media3 以及 [FFmpegKit Maintained](https://github.com/ffmpegkit-maintained/ffmpeg/releases)。具体构建变体和许可见对应版本的上游资料。

## 外部服务与内容

本项目不附带番剧、下载任务、第三方账号或公共播放服务。提到的第三方服务名称仅用于说明可选集成。请遵守服务条款，并仅处理你有权访问、保存和分享的内容。

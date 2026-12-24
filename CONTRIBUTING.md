[首页](README.md) / 参与开发　·　[安全问题](SECURITY.md)

# 参与开发

复现问题、改进说明和提交修复都很有帮助。涉及账户、访问控制或隐私时，请先看[安全报告流程](SECURITY.md)。

本项目的自有软件代码以 [PolyForm Noncommercial 1.0.0](LICENSE) 许可公开。提交代码前请确保拥有相应授权并同意贡献按该许可发布；第三方内容须保留原许可及声明，详见 [NOTICE.md](NOTICE.md)。

## 提交问题

- 说明版本、安装方式、操作系统、CPU 架构和可以重复的最短步骤。
- 描述你预期看到什么、实际看到了什么。播放问题请加上容器格式、编解码器、客户端以及原片或转码模式。
- 用虚构的片名、域名和目录替代个人信息。不要附上数据库、私有链接、完整配置、登录凭据或未经脱敏的日志。

## 找到修改入口

| 目录 | 职责 |
| --- | --- |
| `backend/ab_monitor/` | FastAPI、领域服务、SQLite 持久层、后台任务 |
| `ab_bangumi_monitor.py` | 既有兼容入口。新增逻辑优先放入对应领域模块 |
| `frontend/src/` | React、TypeScript、播放器和国际化 |
| `android/androidApp/`、`android/shared/` | Android 界面、播放器、网络和共享模型 |
| `deploy/docker/` | 容器、安装器、备份与恢复、打包工具 |
| `tests/` | 后端回归、契约和运行时测试 |

先在独立分支和空白数据目录复现问题。针对根因修改，覆盖边界及失败场景，避免按影片名、单个 ID 或特定文件做例外处理。不要在真实账号、媒体或下载任务上跑破坏性测试。

## 本地检查

使用 Python 3.12、Node.js 24、JDK 17 和已验证的 FFmpeg 工具。先按[原生部署](docs/guide/native.md)创建虚拟环境。以下命令在源码根目录执行。

```sh
. .venv/bin/activate
python -m pip install -e '.[dev,proxy,ocr]'
ruff check backend tests deploy/docker
PYTHONPATH=backend mypy backend
python tools/check_job_domain_boundaries.py
python tools/check_legacy_boundaries.py
python tools/check_i18n.py --all
python -m unittest test_ab_bangumi_monitor.py
PYTHONPATH=backend:. python tools/run_pytest_shards.py --pattern test_optional_downloader.py
python -m unittest discover -s deploy/docker/tests -v
```

最后两条分别运行一个隔离的测试模块和安装器测试。将文件名替换为本次变动对应的测试。完整的后端隔离测试可在 GitHub Actions 的 **Checks → Run workflow** 中勾选运行。

```sh
cd frontend
npm ci
npm run typecheck
npm run lint
npm test
npm run build
```

Android 的测试和签名说明见[客户端文档](android/README.md)。安装相关修改请在干净的 Linux 或 macOS 副本运行 `python deploy/docker/smoke.py`。它会构建本地镜像，创建随机命名的临时项目，完成初始化、重启、升级、备份和恢复，最后移除本次创建的临时容器和数据卷。

## 提交变更

一个 Pull Request 解决一个问题。说明复现步骤、实现思路、运行过的检查、仍未验证的环境，以及对现有数据和回退的影响。界面改动请使用演示数据附截图。若变更了交互、配置项或安装命令，请同步修改文档。

不提交 `.env`、`local.properties`、密钥库、个人测试数据、媒体、数据库、日志或编译产物。可下载的 APK 和容器归档通过 [Releases](https://github.com/khanomajmeri44-ctrl/Aniplayer/releases) 发布。

## 发布流程

1. 对齐客户端、前端、包版本和文档。核对工作副本中的文件，选择已通过 Checks 的提交。
2. 对该提交创建以 `v` 开头的草稿 Release。`target_commitish` 使用完整提交 SHA。手动运行 **Build release images**，输入不带 `v` 的版本号。
3. 两个原生 Linux 构建作业分别从归档执行离线安装测试。通过后，打包作业验证镜像记录并生成跨架构 ZIP。工作流只更新目标草稿。
4. 使用隔离的本地签名环境生成 APK，检查包名、版本、证书、无默认地址和 Android 16 全新安装。上传 APK 与同名说明，核对所有附件的 SHA-256。
5. 对照标签复验安装说明与附件后再发布。不要将签名材料放到工作流中。

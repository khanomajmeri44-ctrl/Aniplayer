"""Install or maintain an isolated AniPlayer Compose project using only the Python standard library."""
from __future__ import annotations

import argparse
import ipaddress
import json
import socket
import subprocess
import sys
import tempfile
import time
import webbrowser
import zipfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

if sys.version_info < (3, 10):  # noqa: UP036 - standalone installer targets 3.10
    raise SystemExit("AniPlayer requires Python 3.10 or later.")

HOME = Path(__file__).resolve().parent
sys.path.insert(0, str(HOME))
from download import TransferError, digest, receive  # noqa: E402
from image_identity import same_image  # noqa: E402

COMPOSE = ["docker", "compose", "-f", str(HOME / "docker-compose.yml")]


class InstallError(Exception):
    pass


class EntryScript(HTMLParser):
    src = ""

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        src = attributes.get("src") or ""
        if tag == "script" and attributes.get("type") == "module" and src.startswith("/assets/"):
            self.src = src


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def probe(url: str) -> bool:
    local = build_opener(ProxyHandler({}), NoRedirect())

    def fetch(path, accepted, limit=131072):
        with local.open(url + path, timeout=4) as r:
            if r.status != 200 or r.headers.get_content_type() not in accepted:
                raise ValueError(f"Unexpected response at {path}")
            return r.read(limit)

    if json.loads(fetch("/health/ready", {"application/json"})).get("ok") is not True:
        raise ValueError("Web 或 Worker 尚未就绪")
    auth = json.loads(fetch("/api/v1/auth/state", {"application/json"}))
    if not isinstance(auth.get("initialized"), bool):
        raise ValueError("账号服务尚未就绪")
    html = EntryScript()
    html.feed(fetch("/", {"text/html"}).decode())
    if not html.src or not fetch(html.src, {"application/javascript", "text/javascript"}, 16):
        raise ValueError("缺少 Web 页面或 JavaScript 资源")
    return auth["initialized"]


def wait_ready(url: str, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        try:
            return probe(url)
        except (OSError, URLError, HTTPException, ValueError, AttributeError) as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise InstallError(f"{url} 验证失败 ({exc})。请运行 status 并查看 Web 和 Worker 日志。") from exc
            time.sleep(min(2, remaining))


def check_bind(host: str, port: int) -> None:
    if not 1 <= port <= 65535:
        raise InstallError("ANIPLAYER_PORT 应为 1 至 65535 之间的整数。")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, port))
    except OSError as exc:
        raise InstallError(f"无法绑定 {host}:{port}。请检查地址或设置其他 ANIPLAYER_PORT。") from exc


def ensure_media(path: Path, default: Path) -> None:
    if path == default and not path.is_symlink():
        path.mkdir(exist_ok=True)
    if not path.is_dir() or path.resolve() == Path(path.anchor) or (path == default and path.is_symlink()):
        raise InstallError(f"请先确认媒体目录已挂载并可读，不能是文件系统根目录。路径 {path}")


def obtain_image(path: Path, sha: str, url: str | None) -> Path:
    if path.is_symlink():
        raise InstallError("镜像文件不能是符号链接。")
    if path.exists():
        if digest(path) != sha:
            raise InstallError(f"{path.name} SHA-256 不匹配。未导入，请重新下载。")
        return path
    if not url or not url.startswith("https://"):
        raise InstallError(f"请先把 {path.name} 放到安装包根目录。")
    print(f"下载 {path.name}，也可从同一 Release 手动下载后重试。", flush=True)
    try:
        receive(path, sha, url)
    except TransferError as exc:
        raise InstallError(str(exc)) from exc
    return path


def command(args, *, capture=False, **options):
    result = subprocess.run(args, cwd=HOME, stdout=subprocess.PIPE if capture else None, check=True, **options)
    return result.stdout.decode("utf-8").strip() if capture else ""


def compose(*args, **options):
    return command([*COMPOSE, *args], **options)


def backup(folder: Path, project: str) -> Path:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink():
        raise InstallError("备份目录不能是符号链接。")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")  # noqa: UP017 - Python 3.10
    dest = folder / f"{project}-{stamp}.zip"
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        stage = Path(tmp) / "config.zip"
        with stage.open("xb") as stream:
            stage.chmod(0o600)
            subprocess.run([*COMPOSE, "exec", "-T", "web", "python", "-"], cwd=HOME,
                           input=(HOME / "backup.py").read_bytes(), stdout=stream, check=True)
        with zipfile.ZipFile(stage) as archive:
            if archive.testzip() or not archive.getinfo("state.db").file_size:
                raise InstallError("配置备份校验失败。")
        if dest.exists():
            raise InstallError("备份目标已存在。")
        stage.rename(dest)
    print(f"配置备份已校验，请妥善保管 {dest}\nSHA-256  {digest(dest)}", flush=True)
    return dest


def require_fresh_install(project: str, config: dict, source: Path) -> None:
    if source.is_symlink() or not source.is_file() or not zipfile.is_zipfile(source):
        raise InstallError("请指定有效的本地 ZIP 备份。")
    existing = command(["docker", "volume", "ls", "--quiet"], capture=True).splitlines()
    if any(v.get("name", f"{project}_{name}") in existing for name, v in config["volumes"].items()):
        raise InstallError("恢复只能使用全新的空卷。请选择其他 COMPOSE_PROJECT_NAME 和端口。")


def restore_project(source: Path) -> None:
    with source.open("rb") as stream:
        compose("run", "--rm", "-T", "--no-deps", "--pull", "never",
                "--entrypoint", "python", "web", "-c", (HOME / "restore.py").read_text(encoding="utf-8"),
                stdin=stream)


def wait_services(timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while True:
        services = installed()
        try:
            check_services(services)
        except InstallError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)
        else:
            return


def engine() -> str:
    command(["docker", "compose", "version"], capture=True)
    info = command(["docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"], capture=True)
    if not info.startswith("linux/"):
        raise InstallError("请选择运行 Linux 容器的本机 Docker 引擎。")
    return info.split("/", 1)[1]


def prepare(arch: str, image: str, offline: bool) -> None:
    bundle = HOME / "bundle.json"
    if bundle.is_file():
        manifest = json.loads(bundle.read_text(encoding="utf-8"))
        if arch not in manifest["images"] or image != manifest["image"]:
            raise InstallError(f"发行包不支持该镜像或平台 ({arch})。请使用源码构建。")
        entry = manifest["images"][arch]
        name = f"AniPlayer-linux-{arch}.tar.gz"
        file = obtain_image(HOME.parents[1] / name, entry["sha256"], None if offline else entry["url"])
        command(["docker", "image", "load", "--input", str(file)])
        actual = command(["docker", "image", "inspect", image, "--format", "{{.Id}}"], capture=True)
        if not same_image(file, arch, entry["id"], actual):
            raise InstallError("导入的镜像 ID 与发行清单不符。")
    else:
        if offline or not (HOME / "Dockerfile").is_file():
            raise InstallError("离线安装需要 Installer 压缩包和匹配的镜像文件。")
        compose("build", "web")


def installed() -> dict:
    ids = compose("ps", "--all", "--quiet", capture=True).split()
    if not ids:
        return {}
    state = {}
    for container in json.loads(command(["docker", "inspect", *ids], capture=True)):
        labels = container["Config"]["Labels"]
        name = labels.get("com.docker.compose.service")
        if labels.get("io.aniplayer.distribution") != "selfhost-v1" or name not in {"web", "worker"} or name in state:
            raise InstallError("项目名已被其他容器使用。请检查 COMPOSE_PROJECT_NAME，未接管旧容器。")
        state[name] = container
    return state


def check_services(state: dict) -> None:
    for name in ("web", "worker"):
        info = state.get(name, {}).get("State", {})
        if not info.get("Running") or info.get("Health", {}).get("Status") != "healthy":
            raise InstallError(f"{name} 未运行或健康检查未通过。请查看 docker compose logs --tail 80 {name}")
    if state["web"]["Image"] != state["worker"]["Image"]:
        raise InstallError("Web 与 Worker 版本不一致，请检查两个服务。")
    if state["worker"]["HostConfig"]["NetworkMode"] != "container:" + state["web"]["Id"]:
        raise InstallError("Worker 未共享当前 Web 网络。请一起重建两个服务。")


def run(args) -> None:
    arch = engine()
    config = json.loads(compose("config", "--format", "json", capture=True))
    project = config["name"]
    web = config["services"]["web"]
    port_spec = web["ports"][0]
    host = str(ipaddress.IPv4Address(port_spec["host_ip"]))
    port = int(port_spec["published"])
    url = f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}"
    media = next(v for v in web["volumes"] if v["target"] == "/media")
    path = Path(media["source"])
    action = args.action
    print(f"AniPlayer  ·  {project}  ·  linux/{arch}\n{url}   /media ← {path}", flush=True)
    current = installed()
    if args.restore_from:
        if current or action != "install":
            raise InstallError("--restore-from 只可在新实例上使用。")
        require_fresh_install(project, config, args.restore_from)
    if action == "doctor":
        if not current:
            check_bind(host, port)
        if path != HOME / "media":
            ensure_media(path, HOME / "media")
        print("Docker、Compose 配置和安装前检查已通过。")
        return
    if action == "stop":
        if current:
            compose("stop", "worker", "web")
        return
    if action == "status":
        compose("ps", "--all")
        check_services(current)
    elif action in {"backup", "upgrade"}:
        if not current.get("web", {}).get("State", {}).get("Running"):
            raise InstallError("请先启动现有实例，再执行备份或更新。")
        if action == "backup":
            backup(args.backup_dir, project)
            return
    elif not current and action == "start":
        raise InstallError("没有已安装的实例，请先运行 install。")
    if action in {"install", "upgrade", "start"}:
        ensure_media(path, HOME / "media")
        if not current:
            check_bind(host, port)
            previous = command(["docker", "volume", "ls", "--quiet", "--filter", "label=com.docker.compose.volume=app-data"],
                               capture=True).splitlines()
            if project == "aniplayer" and "docker_app-data" in previous and "aniplayer_app-data" not in previous:
                raise InstallError("检测到旧版 docker_app-data。请按迁移指南操作，或为全新实例指定其他项目名。")
        if current and action != "upgrade":
            if set(current) != {"web", "worker"}:
                raise InstallError("上次安装未完成。请检查 compose ps -a 和日志，保留数据卷后重新创建双服务。")
            if any(not v["State"]["Running"] for v in current.values()):
                compose("start", "web", "worker")
                wait_services(args.timeout)
            else:
                print("检测到现有实例，保留当前版本。更新请使用 upgrade。")
        else:
            if not ipaddress.ip_address(host).is_loopback:
                print("注意：已选择对外监听。首次创建管理员前请限制网络访问。", flush=True)
            if action == "upgrade":
                check_services(current)
                old_mount = next(m for m in current["web"]["Mounts"] if m["Destination"] == "/media")
                previous_dir = current["web"]["Config"]["Labels"].get("com.docker.compose.project.working_dir")
                if (path == HOME / "media" and previous_dir and Path(previous_dir) != HOME
                        and old_mount["Source"] != str(path) and not args.accept_media_change):
                    raise InstallError("安装目录已变化。请设置原媒体库的绝对路径，或显式添加 --accept-media-change。")
                old = current["web"]["Image"]
                rollback = f"aniplayer-local-backup:{project}-{old[7:19]}"
                command(["docker", "image", "tag", old, rollback])
                print(f"旧镜像已保留为 {rollback}", flush=True)
            prepare(arch, web["image"], args.offline)
            if args.restore_from:
                require_fresh_install(project, config, args.restore_from)
                restore_project(args.restore_from)
            if action == "upgrade":
                backup(args.backup_dir, project)
            compose("up", "-d", "--no-build", "--pull", "never", "--force-recreate", "--wait",
                    "--wait-timeout", str(args.timeout), "web", "worker")
        check_services(installed())
    initialized = wait_ready(url, min(args.timeout, 20))
    print(f"Web 页面、账号服务和 Worker 均已就绪。\n{url}", flush=True)
    if not initialized:
        print("请先创建管理员。安装向导中的媒体目录请填写 /media，下载器和 AI 可稍后连接。")
    if args.open:
        webbrowser.open(url)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "doctor", "status", "stop", "start", "backup", "upgrade"],
                        nargs="?", default="install")
    parser.add_argument("--timeout", type=int, default=180, help="service readiness timeout in seconds")
    parser.add_argument("--offline", action="store_true", help="require a verified local release image")
    parser.add_argument("--open", action="store_true", help="open the browser after verification")
    parser.add_argument("--restore-from", type=Path, help="restore a verified backup to a NEW project")
    parser.add_argument("--accept-media-change", action="store_true", help="accept a new default media folder on upgrade")
    parser.add_argument("--backup-dir", type=Path, default=HOME / "backups")
    args = parser.parse_args()
    if not 1 <= args.timeout <= 3600:
        parser.error("--timeout must be in 1..3600")
    try:
        run(args)
    except FileNotFoundError as exc:
        print(f"找不到 {exc.filename}。请安装 Docker 和 Compose 插件，并确认安装包已解压完整。", file=sys.stderr)
    except subprocess.CalledProcessError as exc:
        print(f"Docker 操作失败 (退出码 {exc.returncode})。请检查引擎、Compose 版本和上方日志。", file=sys.stderr)
    except (InstallError, OSError, ValueError, KeyError, HTTPException, zipfile.BadZipFile) as exc:
        print(f"检查未通过：{exc}", file=sys.stderr)
    except KeyboardInterrupt:
        print("已中断。请通过 status 检查服务和数据卷。", file=sys.stderr)
    else:
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

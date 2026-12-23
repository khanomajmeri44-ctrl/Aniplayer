"""Build a portable installer from verified Docker archive metadata. Requires PyYAML."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import zipfile
from pathlib import Path

import yaml
from download import digest

ROOT = Path(__file__).resolve().parents[2]
DOCKER = ROOT / "deploy" / "docker"
ARCHES = ("amd64", "arm64")
FILES = ("Install.cmd", "Install.command", "install.sh", "deploy/docker/env.example",
         "deploy/docker/manage.py", "deploy/docker/backup.py", "deploy/docker/download.py",
         "deploy/docker/image_identity.py",
         "deploy/docker/quick-start.sh", "deploy/docker/restore.py", "deploy/docker/INSTALL.txt")


def image_tag(version: str) -> str:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Expected a numeric release version")
    return f"aniplayer-selfhost:{version}"


def record(folder: Path, version: str, arch: str) -> None:
    image = image_tag(version)
    [details] = json.loads(subprocess.check_output(["docker", "image", "inspect", image]))
    if details["Architecture"] != arch or details["Os"] != "linux":
        raise ValueError("Unexpected image architecture")
    path = folder / f"AniPlayer-linux-{arch}.tar.gz"
    if not path.is_file() or not 0 < path.stat().st_size < 2 * 1024 ** 3:
        raise ValueError("Empty or oversized image")
    item = {"image": image, "arch": arch, "id": details["Id"], "sha256": digest(path)}
    (folder / f"image-{arch}.json").write_text(json.dumps(item, indent=2) + "\n", encoding="utf-8")


def _put(archive: zipfile.ZipFile, name: str, data: bytes) -> None:
    item = zipfile.ZipInfo("AniPlayer/" + name)
    item.create_system = 3
    item.external_attr = (0o100755 if name.endswith((".sh", ".command")) else 0o100644) << 16
    data = data.replace(b"\r\n", b"\n")
    if name.endswith((".cmd", ".txt")):
        data = data.replace(b"\n", b"\r\n")
    archive.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED)


def package(folder: Path, version: str, repository: str, records: list[dict]) -> Path:
    image = image_tag(version)
    if not re.fullmatch(r"[\w-]+/[\w.-]+", repository):
        raise ValueError("Invalid repository")
    images = {}
    for item in records:
        arch = item["arch"]
        if arch not in ARCHES or arch in images or item["image"] != image:
            raise ValueError("Unexpected image tag or architecture")
        if not re.fullmatch("[0-9a-f]{64}", item["sha256"]) or not re.fullmatch("sha256:[0-9a-f]{64}", item["id"]):
            raise ValueError("Image record must include an ID and a SHA-256 digest")
        url = f"https://github.com/{repository}/releases/download/v{version}/AniPlayer-linux-{arch}.tar.gz"
        images[arch] = {"url": url, "sha256": item["sha256"], "id": item["id"]}
    if not images:
        raise ValueError("Missing image records")
    manifest = json.dumps({"image": image, "images": images}, sort_keys=True, indent=2) + "\n"

    spec = yaml.safe_load((DOCKER / "docker-compose.yml").read_text(encoding="utf-8"))
    spec.pop("x-runtime")
    for service in spec["services"].values():
        service.pop("build", None)
        service["image"] = image
    config = yaml.safe_dump(spec, sort_keys=False, allow_unicode=True)
    path = folder / "AniPlayer-Installer.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name in FILES:
            src = ROOT / name
            if src.is_symlink() or not src.resolve().is_relative_to(ROOT):
                raise ValueError(f"Invalid installer source: {name}")
            dest = "README.txt" if name == "deploy/docker/INSTALL.txt" else name
            _put(archive, dest, src.read_bytes())
        _put(archive, "deploy/docker/docker-compose.yml", config.encode())
        _put(archive, "deploy/docker/bundle.json", manifest.encode())
    print(f"{digest(path)}  {path.name}")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("record", "package"))
    parser.add_argument("--version", required=True)
    parser.add_argument("--repository")
    parser.add_argument("--arch", choices=ARCHES, help="Build/test one architecture, omit for the final installer")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "record":
        if not args.arch:
            parser.error("record requires --arch")
        record(args.out, args.version, args.arch)
    else:
        if not args.repository:
            parser.error("package requires --repository")
        records = []
        for arch in ([args.arch] if args.arch else ARCHES):
            data = json.loads((args.out / f"image-{arch}.json").read_text(encoding="utf-8"))
            if data["arch"] != arch:
                raise ValueError("Mislabeled architecture metadata")
            records.append(data)
        package(args.out, args.version, args.repository, records)


if __name__ == "__main__":
    main()

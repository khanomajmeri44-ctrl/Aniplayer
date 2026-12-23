"""Compare the content IDs of one already SHA-256-verified Docker save archive."""
from __future__ import annotations

import hashlib
import json
import tarfile
from pathlib import Path


def same_image(path: Path, arch: str, declared: str, actual: str) -> bool:
    """Classic engines report the config hash, containerd may report the OCI manifest hash.

    Accept a different ID only if the exact pair is linked by the sole descriptor
    in this release archive. Never trust an arbitrary other blob or extract files.
    """
    if declared == actual:
        return True
    if not all(isinstance(v, str) and len(v) == 71 and v.startswith("sha256:") for v in (declared, actual)):
        return False
    wanted = {"blobs/sha256/" + value[7:]: value for value in (actual, declared)}
    wanted["index.json"] = "index"
    docs = {}
    try:
        with tarfile.open(path, "r|gz", bufsize=1024 * 1024) as archive:
            for member in archive:
                key = wanted.get(member.name.removeprefix("./"))
                if not key:
                    continue
                if key in docs or not member.isfile() or not 0 < member.size <= 2 * 1024 * 1024:
                    return False
                stream = archive.extractfile(member)
                if stream is None:
                    return False
                with stream:
                    data = stream.read()
                if key != "index" and key != "sha256:" + hashlib.sha256(data).hexdigest():
                    return False
                docs[key] = json.loads(data)
        [descriptor] = docs["index"]["manifests"]
        manifest = descriptor["digest"]
        config = docs[manifest]["config"]["digest"]
        return ({manifest, config} == {declared, actual}
                and docs[manifest]["schemaVersion"] == 2
                and docs[config]["architecture"] == arch
                and docs[config]["os"] == "linux")
    except (ValueError, OSError, EOFError, TypeError, KeyError, tarfile.TarError, RecursionError):
        return False

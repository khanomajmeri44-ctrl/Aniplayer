from __future__ import annotations

import json
import shutil

from ab_monitor.config import AppConfig
from ab_monitor.integrations.legacy import build_runtime


def main() -> None:
    runtime = build_runtime(AppConfig.from_env(), compatibility=False, recover_jobs=False)
    try:
        torrents = runtime.seeded_media.qb.torrents()
        candidates = [
            {
                "hash": str(torrent.get("hash") or "")[:8],
                "name": str(torrent.get("name") or "")[:100],
                "ratio": torrent.get("ratio"),
                "state": torrent.get("state"),
                "progress": torrent.get("progress"),
                "upspeed": torrent.get("upspeed"),
                "content_path": torrent.get("content_path"),
            }
            for torrent in torrents
            if float(torrent.get("progress") or 0) >= 0.999999
            and float(torrent.get("ratio") or 0) >= 1.2
        ]
        optimization_candidates = []
        for candidate in candidates:
            content_path = str(candidate.get("content_path") or "")
            path = runtime.seeded_media.paths.host_path(content_path)
            if path is None or path.suffix.lower() != ".mkv" or not path.is_file():
                continue
            metadata = runtime.media_catalog.video_metadata(path)
            if str(metadata.get("codec_name") or "").lower() in {"h264", "avc1"} and str(
                metadata.get("pix_fmt") or ""
            ).lower() not in {"yuv420p10le", "yuv422p", "yuv422p10le", "yuv444p", "yuv444p10le"}:
                continue
            optimization_candidates.append(
                {
                    "hash": candidate["hash"],
                    "name": candidate["name"],
                    "ratio": candidate["ratio"],
                    "codec": metadata.get("codec_name"),
                    "pix_fmt": metadata.get("pix_fmt"),
                    "size_mib": round(path.stat().st_size / 1024**2, 1),
                    "path": str(path),
                }
            )
        optimization_candidates.sort(key=lambda row: float(row["size_mib"]))
        print(
            json.dumps(
                {
                    "total": len(torrents),
                    "candidates": len(candidates),
                    "sample": candidates[:20],
                    "optimization_candidates": len(optimization_candidates),
                    "smallest_optimization_candidates": optimization_candidates[:10],
                    "disk_free_gib": round(
                        shutil.disk_usage(runtime.seeded_media.paths.downloads_host).free / 1024**3,
                        1,
                    ),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        runtime.close()


if __name__ == "__main__":
    main()

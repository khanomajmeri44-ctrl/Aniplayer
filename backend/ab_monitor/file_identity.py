"""Comparable physical file versions shared by readers and publishers."""
from __future__ import annotations

import os

FileVersion = tuple[int, int, int, int, int]


def media_file_version(info: os.stat_result) -> FileVersion:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

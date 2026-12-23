"""Pass one verified media file to FFmpeg, including libass's second open."""
from __future__ import annotations

import errno
import os
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISREG

from .files import media_file_version
from .subtitle_rules import ffmpeg_filter_path
from .transcode_input import TranscodeFileBinding, TranscodeInputChanged, TranscodeInputUnavailable

_DESCRIPTOR_ROOTS = {"linux": "/proc/self/fd", "darwin": "/dev/fd"}


@dataclass(frozen=True)
class TranscodeInputBinding(TranscodeFileBinding):
    embedded_text_subtitles: bool = False


def supports_transcode_input_binding() -> bool:
    return sys.platform in _DESCRIPTOR_ROOTS


def open_verified_transcode_file(
    binding: TranscodeFileBinding, resources: ExitStack, checkpoint: Callable[[], None], *, subtitle: bool = False,
) -> int:
    checkpoint()
    try:
        fd = os.open(binding.path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
        resources.callback(os.close, fd)
        checkpoint()
        observed = os.fstat(fd)
    except InterruptedError:
        raise
    except OSError as error:
        if error.errno in {errno.ENOENT, errno.ENOTDIR, errno.ELOOP}:
            raise TranscodeInputChanged(subtitle=subtitle) from None
        raise TranscodeInputUnavailable from None
    if not S_ISREG(observed.st_mode) or media_file_version(observed) != binding.version:
        raise TranscodeInputChanged(subtitle=subtitle)
    return fd


def _bind_subtitle_filter(
    args: list[str], option: str, path: Path, descriptor_path: str, *, start: int = 0,
) -> None:
    index = args.index(option, start) + 1
    source_options = [f"{name}='{ffmpeg_filter_path(path)}'" for name in ("ass", "subtitles")]
    matches = [source for source in source_options if source in args[index]]
    if len(matches) != 1 or args[index].count(matches[0]) != 1:
        raise ValueError("bound FFmpeg subtitles do not match the command")
    name = matches[0].split("=", 1)[0]
    args[index] = args[index].replace(matches[0], f"{name}='{descriptor_path}'", 1)


@contextmanager
def bind_transcode_input(
    command: Sequence[str], binding: TranscodeInputBinding | None, *, checkpoint: Callable[[], None],
    subtitle_binding: TranscodeFileBinding | None = None,
) -> Iterator[tuple[Sequence[str], tuple[int, ...]]]:
    root = _DESCRIPTOR_ROOTS.get(sys.platform)
    if root is None or (binding is None and subtitle_binding is None):
        yield command, ()
        return
    args = list(command)
    descriptors: list[int] = []
    with ExitStack() as resources:
        if binding is not None:
            if args.count("-i") != 1:
                raise ValueError("invalid bound FFmpeg input layout")
            primary = args.index("-i") + 1
            if primary >= len(args) or args[primary] != str(binding.path):
                raise ValueError("bound FFmpeg input does not match the command")
            video = open_verified_transcode_file(binding, resources, checkpoint)
            args[primary] = f"{root}/{video}"
            descriptors.append(video)
            if binding.embedded_text_subtitles:
                # Darwin duplicates an open file description via /dev/fd. A
                # second open keeps libass and video seek offsets independent.
                subtitles = open_verified_transcode_file(binding, resources, checkpoint)
                _bind_subtitle_filter(args, "-filter_complex", binding.path, f"{root}/{subtitles}", start=primary + 1)
                descriptors.append(subtitles)
        if subtitle_binding is not None:
            subtitles = open_verified_transcode_file(subtitle_binding, resources, checkpoint, subtitle=True)
            _bind_subtitle_filter(args, "-vf", subtitle_binding.path, f"{root}/{subtitles}")
            descriptors.append(subtitles)
        yield args, tuple(descriptors)

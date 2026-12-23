"""Named bonus tracks are not main episodes. Preserve explicitly numbered specials."""

from .folder_identity import is_extra_release


def video_extra(name: str) -> bool:
    return is_extra_release(name, allow_numbered_specials=True)

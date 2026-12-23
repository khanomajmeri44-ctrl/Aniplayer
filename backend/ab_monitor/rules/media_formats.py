"""Video containers admitted by the playback library and upload entry points."""

from pathlib import PurePath

VIDEO_EXTENSIONS = {
    ".mp4", ".m4v", ".mov", ".qt", ".3gp", ".3g2",
    ".mkv", ".webm", ".avi", ".divx",
    ".ts", ".mts", ".m2ts", ".mpg", ".mpeg", ".m2p", ".vob",
    ".flv", ".f4v", ".wmv", ".asf", ".ogv", ".rm", ".rmvb", ".mxf",
}



def video_extension(path: PurePath) -> str:
    """Classify the suffix while leaving the on-disk path intact."""
    return path.suffix.rstrip(" ").lower()

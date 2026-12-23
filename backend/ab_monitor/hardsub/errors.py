"""hardsub 域错误: 用户可读文案 + 机器分类。"""

from __future__ import annotations


class HardsubError(RuntimeError):
    """kind: probe/ocr/encode/translate/storage/no_text。"""

    def __init__(self, message: str, *, kind: str = "encode") -> None:
        super().__init__(message)
        self.kind = kind

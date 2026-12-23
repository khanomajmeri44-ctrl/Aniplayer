"""numpy 惰性载入代理(hardsub 域专用)。

OCR extras([ocr]/[ocr-gpu])是可选依赖: 包导入必须在不装 extras 的环境成功
(tests/test_hardsub_tracking.py::test_hardsub_starts_without_optional_ocr_dependencies),
因此 import 链上的模块(config/service/ass_merge/tracking/ocr)不得在模块顶层
import numpy。需要 numpy 的模块从这里拿代理:

    from ._lazy_numpy import lazy_numpy
    np = lazy_numpy()

首次属性访问才真正 import numpy; 之后每次访问经 getattr 委派(相对 numpy
自身计算成本可忽略)。注解里的 np.ndarray 搭配 from __future__ import
annotations 只是字符串, 不会触发真实导入。
"""
from __future__ import annotations

import importlib
from typing import Any


class _LazyNumpy:
    def __getattr__(self, name: str) -> Any:
        module = importlib.import_module("numpy")
        return getattr(module, name)


def lazy_numpy() -> Any:
    """返回延迟导入 numpy 的代理对象。"""
    return _LazyNumpy()

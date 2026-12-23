"""四语目录装配:域模块合并 + 参数表白名单(jobs 公共投影用)。

tests/test_i18n_catalog.py 断言四语键位对齐、占位符一致与协议契约。
"""

from . import en, ja, zh_hans, zh_hant
from .en import api as _en_api
from .en import identity as _en_identity
from .en import jobs as _en_jobs
from .ja import api as _ja_api
from .ja import identity as _ja_identity
from .ja import jobs as _ja_jobs
from .zh_hans import api as _zh_api
from .zh_hans import identity as _zh_identity
from .zh_hans import jobs as _zh_jobs
from .zh_hant import api as _zh_hant_api
from .zh_hant import identity as _zh_hant_identity
from .zh_hant import jobs as _zh_hant_jobs

MESSAGES: dict[str, dict[str, str]] = {
    "zh-Hans": {**_zh_api.MESSAGES, **_zh_identity.MESSAGES, **_zh_jobs.MESSAGES},
    "zh-Hant": {**_zh_hant_api.MESSAGES, **_zh_hant_identity.MESSAGES, **_zh_hant_jobs.MESSAGES},
    "ja": {**_ja_api.MESSAGES, **_ja_identity.MESSAGES, **_ja_jobs.MESSAGES},
    "en": {**_en_api.MESSAGES, **_en_identity.MESSAGES, **_en_jobs.MESSAGES},
}

# 每键允许的参数名(源目录声明为准);公共投影按此过滤未知参数。
PARAM_SPECS: dict[str, set[str]] = {
    **_zh_jobs.PARAMS,
}

__all__ = ["MESSAGES", "PARAM_SPECS", "en", "ja", "zh_hans", "zh_hant"]

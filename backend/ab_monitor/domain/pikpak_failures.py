"""Project PikPak failures to bounded, locale-neutral, non-sensitive reasons.

Never echo an upstream description, download link, local filename or exception.
The same projection applies to valid legacy rows, without mutating their cache.
"""
from __future__ import annotations

import errno
import re
import unicodedata
import urllib.error
from collections import Counter
from collections.abc import Mapping
from typing import Any

from ..i18n import DEFAULT_LOCALE, t
from ..i18n.catalog import MESSAGES

_PREFIX = "pikpak.reason."
REASONS = {
    key.removeprefix(_PREFIX): message
    for key, message in MESSAGES[DEFAULT_LOCALE].items() if key.startswith(_PREFIX)
}
_BY_TEXT = {message: code for code, message in REASONS.items()}
_FIELDS = ("error_code", "error", "error_description", "description", "reason", "status", "message", "code", "detail")
_STAGES = {"submit", "cloud", "poll", "retrieve", "cleanup"}
_SPACE = r"(?:storage|space|disk quota|capacity|存储|儲存|空[间間]|容量|云盘|雲端硬碟)"
_EXHAUSTED = (
    r"(?:insufficient|not enough|out of|no (?:more |free )?(?=(?:storage|space|capacity)\b)|exceed\w*|full\b|exhaust\w*|"
    r"limit reached|lack of|不足|不[够夠]|已?[满滿]|超[过過出]|用[尽盡完])"
)
_STORAGE_FULL = re.compile(rf"{_SPACE}.{{0,30}}?{_EXHAUSTED}|{_EXHAUSTED}.{{0,22}}?{_SPACE}")


def _description(value: object, depth: int = 0) -> str:
    if isinstance(value, Mapping):
        if depth >= 2:
            return ""
        return " ".join(_description(value[k], depth + 1) for k in _FIELDS if k in value)
    if not isinstance(value, (str, int, BaseException)):
        return ""
    return str(value)[:768]


def reason_code(value: object, *, stage: str = "", status: int = 0) -> str:
    """Classify by error type and semantic evidence. Code 8 alone is ambiguous."""
    if isinstance(value, urllib.error.URLError) and isinstance(value.reason, TimeoutError):
        return "timeout"
    if isinstance(value, urllib.error.HTTPError):
        status = value.code
    elif isinstance(value, TimeoutError):
        return "timeout"
    elif isinstance(value, OSError):
        if value.errno in {errno.ENOSPC, getattr(errno, "EDQUOT", -1)}:
            return "local_full"
        if isinstance(value, PermissionError) or value.errno == errno.EROFS:
            return "local_access"
    original = _description(value).strip()
    if original in _BY_TEXT:
        return _BY_TEXT[original]
    raw = unicodedata.normalize("NFKC", original)
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", raw).casefold()
    text = re.sub(r"[\W_]+", " ", text).strip()
    if not status and (match := re.search(r"\bhttp (\d{3})\b", text)):
        status = int(match[1])
    if re.search(r"今日.*流量|今天.*流量|剩余额度不足|每日流量|daily (?:traffic|transfer)", text):
        return "daily_limit"
    if re.search(r"(traffic|bandwidth|transfer|流量).{0,18}(quota|limit|不足|用完|耗[尽盡])", text):
        return "traffic_limit"
    if "no space left on device" in text or "本地存储空间不足" in text or "errno 28" in text:
        return "local_full"
    if re.search(r"qb (?:不可用|unavailable)|qb 暂时", text):
        return "qb_unavailable"
    if status == 507 or _STORAGE_FULL.search(text):
        return "storage_full"
    if re.search(r"captcha|人[机機]验证|verification (?:code|required)|\b(?:4126|4002)\b", text):
        return "captcha"
    if re.search(r"refresh token|token (?:is )?(?:expired|invalid)|登录已过期|令牌.*过期", text):
        return "auth"
    if re.search(r"password|username|invalid grant|账号或密码|请填写.*账号", text):
        return "credentials"
    if status == 401:
        return "auth"
    if "未绑定" in text:
        return "unbound"
    if re.search(r"需要走代理|启用应用代理|proxy required|proxy disabled", text):
        return "proxy"
    if status == 429 or re.search(r"too many requests|rate limit|过于频繁", text):
        return "rate_limit"
    if status in {408, 504} or re.search(r"time ?out|timed out|超时|逾時", text):
        return "timeout"
    if re.search(r"no permission|access (?:not allowed|denied)|permission denied|没有权限|無權存取", text):
        return "cloud_access"
    if status in {404, 410} or re.search(
        r"no such (?:file|task)|(?:resource|file|task) (?:was )?not found|file (?:removed|deleted)|"
        r"文件不存在|缺少文件目录|没有可取回|未返回可用的文件|云端文件已删除", text
    ):
        return "missing_source"
    if status >= 500 or "temporarily unavailable" in text:
        return "unavailable"
    if re.search(r"urlopen|响应读取|响应解析|网络|connection|network|dns failure|remote disconnected", text):
        return "network"
    if isinstance(value, (urllib.error.URLError, ConnectionError)) and not status:
        return "network"
    if re.search(r"校验失败|预期大小|不完整|续传范围|无效文件长度|incomplete read|size mismatch|checksum", text):
        return "integrity"
    if re.search(r"重名|无法确认|文件.*已.*(?:变化|改变)|可验证的完成记录|归属|入库时已改变", text):
        return "conflict"
    if "已有取回任务" in text:
        return "busy"
    if status >= 400 or "拒绝了该请求" in text:
        return "rejected"
    if stage == "cloud":
        return "cloud_failed"
    return "unknown"


def failure_info(code: str, stage: str, retry: str) -> dict[str, str]:
    safe_code = code if code in REASONS else "unknown"
    return {
        "code": safe_code, "message": REASONS[safe_code],
        "stage": stage if stage in _STAGES else "submit",
        "retry": retry if retry in {"cycle", "conditional", "manual", "tomorrow", "paused", "recovery"} else "check",
    }


def item_failure(item: Mapping[str, Any], today: str, *, enabled: bool = True) -> dict[str, str] | None:
    phase = item.get("phase")
    retry = "cycle"
    if phase == "retrieved":
        if item.get("cleanup") not in {"blocked", "failed", "uncertain"}:
            return None
        return failure_info(str(item.get("cleanup_reason")), "cleanup", "check")
    if phase == "complete":
        if item.get("retrieve") in {"queued", "running"}:
            return None
        if today and item.get("retrieve_deferred") == today:
            return failure_info("daily_limit", "retrieve", "tomorrow" if enabled else "paused")
        if not item.get("retrieve_failed") and not item.get("retrieve_error"):
            return None
        stage = "retrieve"
        if item.get("retrieve_failed"):
            retry = "manual"
    elif phase in {"failed", "error"} or (phase in {"running", "submitted"} and item.get("poll_errors")):
        stage = str(item.get("failure_stage") or "")
        if stage not in {"submit", "cloud", "poll"}:
            stage = "poll" if item.get("poll_errors") else ("cloud" if item.get("task_id") else "submit")
        if phase == "failed":
            retry = "conditional"
    else:
        return None
    key = "retrieve_error" if stage == "retrieve" else "error"
    code = str(item.get(key + "_code") or "")
    if code not in REASONS:
        code = reason_code(item.get(key), stage=stage)
    if not enabled and retry != "manual" and not (stage == "poll" and retry == "cycle"):
        retry = "paused"
    return failure_info(code, stage, retry)


def failure_counts(items: Mapping[str, Any], today: str) -> dict[str, int]:
    return dict(Counter(
        info["code"] for row in items.values()
        if isinstance(row, dict) and (info := item_failure(row, today))
    ))


def safe_summary(summary: Any, state: Any, today: str) -> dict[str, Any]:
    """The last scheduler tick can be healthy while individual tasks are still blocked."""
    result = dict(summary) if isinstance(summary, dict) else {}
    items = state.get("items") if isinstance(state, dict) else None
    counts = failure_counts(items, today) if isinstance(items, dict) else {}
    if result or counts:
        result["failure_counts"] = counts
    if result.get("last_error"):
        result["last_error"] = REASONS[reason_code(result["last_error"])]
    return result


def project_pikpak_job(public: dict[str, Any]) -> None:
    """Apply the same reason to historical jobs in REST and SSE without a data migration."""
    if public.get("type") not in {"pikpak_retrieve", "pikpak_cleanup"}:
        return
    # The raw result of earlier versions repeated the absolute download path.
    public.update(ai_error_summary=None, result_message=None, result_steps=None)
    if public.get("status") != "failed":
        if public.get("type") == "pikpak_retrieve" and public.get("status") == "succeeded" and not public.get("message_key"):
            key = "pikpak.jobs.transfer_legacy"
            public.update(message=t(key, DEFAULT_LOCALE), message_key=key, message_params={})
        return
    error_key = str(public.get("error_key") or "")
    code = error_key.removeprefix(_PREFIX)
    if code not in REASONS:
        code = reason_code(public.get("error") or public.get("message"), stage="retrieve")
    if public.get("type") == "pikpak_cleanup":
        status = "confirm" if code == "unconfirmed" else "kept"
        key = "pikpak.jobs.cleanup_" + status
        public.update(error=REASONS[code], error_key=_PREFIX + code, error_params={},
                      message=t(key, DEFAULT_LOCALE), message_key=key, message_params={})
        return
    retry = str(public.get("message_key") or "").removeprefix("pikpak.retry.")
    if retry not in {"manual", "cycle", "tomorrow", "recovery"}:
        message = str(public.get("message") or "")
        retry = ("tomorrow" if code == "daily_limit" else "manual" if "重试上限" in message
                 else "cycle" if "下一轮" in message else "check")
    key = "pikpak.retry." + retry
    public.update(error=REASONS[code], error_key=_PREFIX + code, error_params={},
                  message=t(key, DEFAULT_LOCALE), message_key=key, message_params={})

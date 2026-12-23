from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol


class ConfigurationRead(Protocol):
    def private_payload(self) -> dict[str, Any]: ...


class ConfigurationWrite(ConfigurationRead, Protocol):
    def patch_services(self, values: dict[str, Any]) -> object: ...


class ConfiguredRuntime(Protocol):
    @property
    def configuration(self) -> ConfigurationWrite: ...


@dataclass(frozen=True, slots=True)
class AIAdministrationCapabilities:
    probe: Callable[[], dict[str, Any]]
    validate_and_apply: Callable[[dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class AgentSettingsCapabilities:
    """设置读写端口, 供小寻设置工具复用管理端同一条读写链。

    ``app_settings`` 返回与设置页 GET /api/settings 相同的脱敏视图
    (密钥只回 ``*_set`` 布尔); ``update_app_settings`` 是与设置页 POST
    /api/settings 相同的校验写入(字段级白名单 + 线程锁与存储事务 +
    运行时客户端重建), 权限对齐由工具的 ``settings.manage`` 声明兜底。
    """

    app_settings: Callable[[], dict[str, Any]]
    update_app_settings: Callable[[dict[str, Any]], dict[str, Any]]

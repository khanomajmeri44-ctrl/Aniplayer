"""声优关系图契约: 缓存命名空间、容量上限与运行时端口。

数据来源纪律: 关系图是「纯读缓存」的投影——只消费 `bangumi_characters`
等既有 365 天缓存, 自己不发起任何 Bangumi 网络请求; 预热仍由
credits 领域的 worker 慢速轮转负责 (PRODUCT_REQUIREMENTS「People and
metadata」)。计算结果整体缓存在 `voice_graph` 命名空间, 过期后纯本地重算。
"""
from __future__ import annotations

from typing import Any, Protocol, TypedDict

# 快照缓存: 整包节点/边/作品元数据, TTL 短是因为片库与角色缓存在持续预热,
# 两小时足可以让「常访问」命中缓存, 又不至于让新入库作品的声优迟迟不出现。
NAMESPACE_SNAPSHOT = "voice_graph"
SNAPSHOT_KEY = "snapshot"
SNAPSHOT_TTL_SECONDS = 2 * 60 * 60

# 单次响应的节点上限(按加权度排序截断)。图渲染与载荷体积都由此封顶;
# 前端默认只展示其中头部子集, 余量留给「显示更多」。
DEFAULT_NODE_LIMIT = 240
MAX_NODE_LIMIT = 400

# 边只保留可见节点之间的共演关系, 按权重截断, 防止密集卡司把载荷撑爆。
MAX_EDGES = 1500
# 单条边记录的共同作品 id 上限(弹层展示用; 完整数量看 weight)。
MAX_EDGE_SUBJECT_REFS = 12
# 节点 tooltip 的代表作数量。
NODE_TOP_WORKS = 3

# 有缓存卡司的片库条目少于此数时视为「预热中」, 前端展示引导态。
MIN_READY_SUBJECTS = 3

MAIN_ROLE_RELATIONS = {"主角", "主役", "main", "Main"}


class VoiceGraphNode(TypedDict):
    id: int
    name: str
    name_original: str
    avatar: str
    works: int
    lead_roles: int
    top_works: list[int]


class VoiceGraphEdge(TypedDict):
    a: int
    b: int
    weight: int
    subjects: list[int]


class VoiceGraphSubject(TypedDict):
    id: int
    title: str
    cover: str


class VoiceGraphSnapshot(TypedDict):
    state: str
    generated_at: str
    subject_count: int
    library_subjects: int
    nodes: list[VoiceGraphNode]
    edges: list[VoiceGraphEdge]
    subjects: dict[str, VoiceGraphSubject]


class VoiceGraphImages(Protocol):
    """头像落点: 本地已缓存则用 /static 地址, 否则投影为认证代理路由。"""

    def cached_cover_url(self, url: str | None, fetch_missing: bool = False) -> str | None: ...
    def bgm_proxied_url(self, url: str | None) -> str | None: ...


class VoiceGraphRepository(Protocol):
    def load_status(self) -> tuple[dict[str, Any] | None, float]: ...
    def get_cache_entry(self, namespace: str, key: str) -> dict[str, Any] | None: ...
    def cache_entries(self, namespace: str, keys: list[str]) -> dict[str, dict[str, Any]]: ...
    def set_cache(self, namespace: str, key: str, value: Any, expires_at: float | None = None, ts: float | None = None) -> None: ...


class VoiceGraphRuntime(Protocol):
    @property
    def repository(self) -> VoiceGraphRepository: ...
    @property
    def images(self) -> VoiceGraphImages: ...

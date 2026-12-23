"""OpenSubtitles configuration, search selection and download domain ownership."""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..configuration.defaults import OPENSUBTITLES_API_BASE
from ..jobs.execution import ExecutionCanceled, ExecutionLost
from .files import GuardedMediaFiles
from .ports import MediaFiles
from .subtitle_providers import OpenSubtitlesConfiguration
from .subtitle_rules import extract_subtitle_archive
from .subtitle_source import SubtitleVideoBinding

_T = TypeVar('_T')


class OpenSubtitlesRequests(Protocol):
    def api_request(self, configuration: OpenSubtitlesConfiguration, path: str, *,
                    data: dict[str, Any] | None = None, query: dict[str, Any] | None = None) -> Any: ...
    def download_bytes(self, configuration: OpenSubtitlesConfiguration, url: str) -> bytes: ...


class SaveExternalSubtitle(Protocol):
    def __call__(self, bangumi_id: int, episode: int | float, file_index: int, filename: str,
                 data: bytes, source: str, episode_kind: str, *,
                 expected_video: SubtitleVideoBinding) -> dict[str, Any]: ...


class OpenSubtitlesService:
    def __init__(self, *, configuration: Callable[[], dict[str, Any]], timeout: Callable[[], int],
                 validate_base_url: Callable[[str], str], provider: OpenSubtitlesRequests,
                 video: Callable[[int, int | float, int, str], dict[str, Any]], save_subtitle: SaveExternalSubtitle,
                 execution: ExecutionControl | None = None, clock: Callable[[], float] = time.perf_counter,
                 files: MediaFiles | None = None) -> None:
        self.configuration, self.timeout, self.validate_base_url = configuration, timeout, validate_base_url
        self.provider, self.video, self.save_subtitle = provider, video, save_subtitle
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.clock = clock
        self.files = files if files is not None else GuardedMediaFiles()

    def _observe(self, callback: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            result = callback()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return result

    def opensubtitles_settings(self) -> dict[str, Any]:
        data = self._observe(self.configuration)
        if not data.get('opensubtitles_enabled'):
            raise ValueError('OpenSubtitles 尚未在系统设置中启用')
        api_key = str(data.get('opensubtitles_api_key') or '').strip()
        if not api_key:
            raise ValueError('OpenSubtitles API Key 尚未配置')
        return {'api_key': api_key,
                'base_url': str(data.get('opensubtitles_base_url') or OPENSUBTITLES_API_BASE).rstrip('/')}

    def _configuration(self) -> OpenSubtitlesConfiguration:
        value = self.opensubtitles_settings()
        return OpenSubtitlesConfiguration(value['api_key'], value['base_url'], self._observe(self.timeout))

    def opensubtitles_request(self, path: str, *, data: dict[str, Any] | None = None,
                             query: dict[str, Any] | None = None) -> Any:
        configuration = self._configuration()
        return self._observe(lambda: self.provider.api_request(configuration, path, data=data, query=query))

    def opensubtitles_download_bytes(self, url: str) -> bytes:
        # This compatibility method historically only needed transport timeout;
        # it did not require the API-key/enabled precondition again.
        configuration = OpenSubtitlesConfiguration('', '', self._observe(self.timeout))
        return self._observe(lambda: self.provider.download_bytes(configuration, url))

    def search_opensubtitles_payload(
        self, bangumi_id: int, episode: int | float, file_index: int, episode_kind: str = "tv"
    ) -> dict[str, Any]:
        payload = self._observe(lambda: self.video(bangumi_id, episode, file_index, episode_kind))
        return self._search_for_video(payload, episode)

    def _search_for_video(self, payload: dict[str, Any], episode: int | float) -> dict[str, Any]:
        item, file_name = payload['item'], payload['file']['name']
        title = item.get('raw_title') or item.get('title') or Path(file_name).stem
        query = re.sub(r'\[[^\]]+\]|\([^)]*\)', ' ', f'{title} {file_name}')
        query = re.sub(r'\s+', ' ', query).strip()[:180]
        params = {'query': query, 'languages': 'zh-cn,zh-tw,zh,zho,chi', 'episode_number': int(episode)}
        last_error: Exception | None = None
        value: Any = {}
        for language in ('zh-cn,zh-tw,zh,zho,chi', 'chi', ''):
            self.execution.checkpoint()
            try:
                attempt = dict(params)
                if language:
                    attempt['languages'] = language
                else:
                    attempt.pop('languages', None)
                value = self.opensubtitles_request('/subtitles', query=attempt)
                last_error = None
                break
            except (ExecutionCanceled, ExecutionLost):
                raise
            except Exception as error:
                self.execution.checkpoint()
                last_error = error
        if last_error:
            raise last_error
        rows = value.get('data') if isinstance(value, dict) else []
        if not isinstance(rows, list):
            rows = []
        results: list[dict[str, Any]] = []
        for row in rows[:20]:
            self.execution.checkpoint()
            attrs = row.get('attributes') if isinstance(row, dict) else {}
            if not isinstance(attrs, dict):
                continue
            files = attrs.get('files') if isinstance(attrs.get('files'), list) else []
            if not files:
                continue
            info = files[0] if isinstance(files[0], dict) else {}
            file_id = info.get('file_id')
            if not file_id:
                continue
            raw_feature = attrs.get('feature_details')
            feature = raw_feature if isinstance(raw_feature, dict) else {}
            results.append({'file_id': file_id,
                'name': info.get('file_name') or attrs.get('release') or feature.get('title') or 'OpenSubtitles',
                'language': attrs.get('language') or attrs.get('language_name') or 'zh',
                'downloads': attrs.get('download_count') or 0, 'ratings': attrs.get('ratings') or '',
                'source': 'opensubtitles'})
        # download_count 偶发为非数字字符串(API 脏数据): 直接 int() 会让
        # 排序 key 抛 ValueError, 整个搜索失败——按 0 处理。
        def download_count(row: dict[str, Any]) -> int:
            try:
                return int(row.get('downloads') or 0)
            except (TypeError, ValueError):
                return 0

        results.sort(key=lambda item: (
            0 if re.search(r'zh|chi|zho|chinese|中文', str(item.get('language') or ''), re.I) else 1,
            -download_count(item)))
        self.execution.checkpoint()
        return {'ok': True, 'results': results, 'query': query}

    def download_opensubtitles_payload(
        self, bangumi_id: int, episode: int | float, file_index: int, episode_kind: str = "tv"
    ) -> dict[str, Any]:
        payload = self._observe(lambda: self.video(bangumi_id, episode, file_index, episode_kind))
        binding = self._observe(lambda: SubtitleVideoBinding.capture(Path(payload['file']['path']), self.files))
        search = self._search_for_video(payload, episode)
        results = search.get('results') or []
        if not results:
            raise FileNotFoundError('OpenSubtitles 没有找到这一集的中文字幕')
        selected = results[0]
        ticket = self.opensubtitles_request('/download', data={'file_id': selected['file_id']})
        if not isinstance(ticket, dict):
            raise ValueError('OpenSubtitles 返回了无效的下载响应')
        link = str(ticket.get('link') or '').strip()
        if not link:
            raise ValueError('OpenSubtitles 没有返回字幕下载链接')
        data = self.opensubtitles_download_bytes(link)
        fallback = str(ticket.get('file_name') or selected.get('name') or 'opensubtitles.srt')
        filename, content = self._observe(lambda: extract_subtitle_archive(data, fallback))
        result = self._observe(lambda: self.save_subtitle(
            bangumi_id, episode, file_index, f'OpenSubtitles.{filename}', content, 'opensubtitles',
            episode_kind, expected_video=binding))
        return {**result, 'selected': selected, 'query': search.get('query')}

    def test_opensubtitles_settings_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        current = self._observe(self.configuration)
        raw_incoming = payload.get('subtitles')
        incoming = raw_incoming if isinstance(raw_incoming, dict) else {}
        base = self._observe(lambda: self.validate_base_url(str(incoming.get('opensubtitles_base_url')
            or current.get('opensubtitles_base_url') or OPENSUBTITLES_API_BASE))).rstrip('/')
        if bool(incoming.get('clear_opensubtitles_api_key')):
            raise ValueError('OpenSubtitles API Key has been marked for clearing')
        key = str(incoming.get('opensubtitles_api_key') or current.get('opensubtitles_api_key') or '').strip()
        if not key:
            raise ValueError('OpenSubtitles API Key is empty')
        if len(key) > 4096:
            raise ValueError('OpenSubtitles API key is too long')
        started = self._observe(self.clock)
        configuration = OpenSubtitlesConfiguration(key, base, self._observe(self.timeout))
        value = self._observe(lambda: self.provider.api_request(configuration, '/subtitles', query={'query': 'test'}))
        elapsed_ms = int((self._observe(self.clock) - started) * 1000)
        entries = value.get('data') if isinstance(value, dict) else None
        total = value.get('total') if isinstance(value, dict) else None
        result_count = len(entries) if isinstance(entries, list) else None
        if result_count is None and total is None:
            raise ValueError('OpenSubtitles 返回了无法识别的响应')
        return {'ok': True, 'message': '字幕 API 可用，搜索接口正常' + (
            f'，测试查询返回 {total} 条。' if isinstance(total, int) else '。'),
            'elapsed_ms': elapsed_ms, 'base_url': base, 'language_count': None, 'test_query_results': total}

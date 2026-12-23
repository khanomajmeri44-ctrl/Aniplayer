"""Validated, source-bound measurement recipes; no analysis on the read path."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

from ..capabilities.cache import MetadataCache
from ..capabilities.external import ExecutionControl
from .hardware_policy import DecodePlan
from .quality_envelope import MeasuredRendition, measured_frontier


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _hex(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value) is not None


def _int(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


@dataclass(frozen=True, slots=True)
class SourceIdentity:
    fingerprint: str
    width: int
    height: int
    duration: float
    fps: str
    bit_depth: int
    has_audio: bool

    def __post_init__(self) -> None:
        if not _hex(self.fingerprint) or not _int(self.width, 1, 16_384) or not _int(self.height, 1, 16_384):
            raise ValueError('invalid source identity or dimensions')
        if (isinstance(self.duration, bool) or not isinstance(self.duration, (int, float))
                or not math.isfinite(self.duration) or self.duration <= 0):
            raise ValueError('invalid source duration')
        if not isinstance(self.fps, str) or len(self.fps) > 32:
            raise ValueError('invalid source frame rate')
        try:
            rate = Fraction(self.fps)
        except (ValueError, ZeroDivisionError) as error:
            raise ValueError('invalid source frame rate') from error
        if not Fraction(1, 10) <= rate <= 240:
            raise ValueError('invalid source frame rate')
        if type(self.bit_depth) is not int or self.bit_depth not in {8, 9, 10, 12, 14, 16} or type(self.has_audio) is not bool:
            raise ValueError('missing source format properties')

    @classmethod
    def capture(cls, path: Path, *, width: int, height: int, duration: float,
                fps: str, bit_depth: int, has_audio: bool,
                stat_file: Callable[[Path], os.stat_result] | None = None) -> SourceIdentity:
        if not path.is_absolute():
            raise ValueError('source must be an authorized absolute media path')
        # The runtime supplies its already authorized/guarded path and metadata.
        # This samples metadata only; it never reads/warms media contents.
        identity = path.stat() if stat_file is None else stat_file(path)
        if not stat.S_ISREG(identity.st_mode) or identity.st_size <= 0:
            raise ValueError('source must be a nonempty media file')
        properties = dict(width=width, height=height, duration=duration, fps=fps,
                          bit_depth=bit_depth, has_audio=has_audio)
        key = _hash([str(path), identity.st_dev, identity.st_ino, identity.st_size,
                     identity.st_mtime_ns, identity.st_ctime_ns, properties])
        return cls(fingerprint=key, width=width, height=height, duration=duration,
                   fps=fps, bit_depth=bit_depth, has_audio=has_audio)


@dataclass(frozen=True, slots=True)
class EncoderSettings:
    preset: str = 'superfast'
    audio_kbps: int = 96
    segment_seconds: float = 2.0
    threads: int = 2
    runtime_build: str = 'unverified'
    decode: DecodePlan = field(default_factory=DecodePlan)

    def __post_init__(self) -> None:
        if not isinstance(self.decode, DecodePlan):
            raise ValueError('unvalidated measured decode plan')
        if not isinstance(self.preset, str) or self.preset not in {'ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium'}:
            raise ValueError('unsupported measured encoder preset')
        if not _int(self.audio_kbps, 32, 192) or not _int(self.threads, 1, 4):
            raise ValueError('invalid measured encoder limits')
        if self.runtime_build != 'unverified' and not _hex(self.runtime_build):
            raise ValueError('invalid measured encoder build')
        if (isinstance(self.segment_seconds, bool) or not isinstance(self.segment_seconds, (int, float))
                or not math.isfinite(self.segment_seconds) or not 1 <= self.segment_seconds <= 6):
            raise ValueError('invalid segment duration')

    def to_record(self) -> dict[str, Any]:
        value = asdict(self)
        if self.decode.backend == 'software':
            value.pop('decode')
        return value

    @classmethod
    def from_record(cls, value: dict[str, Any]) -> EncoderSettings:
        fields = dict(value)
        if isinstance(fields.get('decode'), dict):
            fields['decode'] = DecodePlan(**fields['decode'])
        return cls(**fields)

    @property
    def fingerprint(self) -> str:
        return _hash({'schema': 'x264-main-auto-level-cfr-aac-hls-v2', **self.to_record()})


@dataclass(frozen=True, slots=True)
class RenditionEncoding:
    id: str
    height: int
    video_kbps: int

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not re.fullmatch('[A-Za-z0-9_-]{1,80}', self.id):
            raise ValueError('invalid rendition identity')
        if not _int(self.height, 1, 1080) or not _int(self.video_kbps, 100, 50_000):
            raise ValueError('invalid rendition encoding')


@dataclass(frozen=True, slots=True)
class QualityRecipe:
    source: SourceIdentity
    settings: EncoderSettings
    reference: str
    candidates: tuple[MeasuredRendition, ...]
    encodings: tuple[RenditionEncoding, ...]
    evidence_hashes: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.source, SourceIdentity) or not isinstance(self.settings, EncoderSettings):
            raise ValueError('unvalidated source or encoder')
        if (not isinstance(self.reference, str) or not self.reference.startswith(self.source.fingerprint + ':')
                or not _hex(self.reference[65:])):
            raise ValueError('reference is not bound to source')
        if not isinstance(self.candidates, tuple) or not 1 <= len(self.candidates) <= 12:
            raise ValueError('missing or unbounded measured candidates')
        if not isinstance(self.encodings, tuple) or len(self.encodings) != len(self.candidates):
            raise ValueError('missing actual encoding specifications')
        if any(not isinstance(row, MeasuredRendition) for row in self.candidates):
            raise ValueError('unvalidated candidate')
        if any(not isinstance(row, RenditionEncoding) for row in self.encodings):
            raise ValueError('unvalidated encoding specification')
        specs = {row.id: row for row in self.encodings}
        floor, ceiling = 1, min(self.source.height, 1080)
        if len(specs) != len(self.encodings) or set(specs) != {row.id for row in self.candidates}:
            raise ValueError('ambiguous encoding specifications')
        for row in self.candidates:
            if (row.reference != self.reference or row.encoding != self.settings.fingerprint
                    or not floor <= row.height <= ceiling or row.height != specs[row.id].height
                    or any(start + duration > self.source.duration for start, duration in row.coverage)):
                raise ValueError('measurement and source/encoding properties disagree')
        if not measured_frontier(self.candidates, source_height=self.source.height):
            raise ValueError('no eligible measured rendition')
        if (not isinstance(self.evidence_hashes, tuple) or not 1 <= len(self.evidence_hashes) <= 128
                or any(not _hex(value) for value in self.evidence_hashes)):
            raise ValueError('missing measurement evidence hashes')

    @property
    def schema(self) -> int:
        return 1

    @property
    def frontier(self) -> tuple[MeasuredRendition, ...]:
        return measured_frontier(self.candidates, source_height=self.source.height)

    def to_record(self) -> dict[str, Any]:
        # v1 identity is frozen: no ladder/schema additions may change the
        # serialized bytes or the downstream cache-prefix hash.
        return cast(dict[str, Any], json.loads(json.dumps(
            {'schema': 1, 'complete': True, **asdict(self), 'settings': self.settings.to_record()}, allow_nan=False)))

    @classmethod
    def from_record(cls, data: Any) -> QualityRecipe:
        schema = data.get('schema') if isinstance(data, dict) else None
        if (not isinstance(data, dict) or type(schema) is not int
                or schema not in {1, 2} or data.get('complete') is not True):
            raise ValueError('partial or unsupported recipe')
        if (not isinstance(data.get('candidates'), list) or not 1 <= len(data['candidates']) <= 12
                or not isinstance(data.get('encodings'), list) or len(data['encodings']) != len(data['candidates'])
                or not isinstance(data.get('evidence_hashes'), list) or not 1 <= len(data['evidence_hashes']) <= 128):
            raise ValueError('missing or unbounded measurement records')
        rows = tuple(MeasuredRendition(**{**row, 'coverage': tuple(tuple(interval) for interval in row['coverage'])})
                     for row in data['candidates'])
        values = dict(source=SourceIdentity(**data['source']), settings=EncoderSettings.from_record(data['settings']),
                      reference=data['reference'], candidates=rows,
                      encodings=tuple(RenditionEncoding(**row) for row in data['encodings']),
                      evidence_hashes=tuple(data['evidence_hashes']))
        if schema == 2:
            return V2QualityRecipe(**values, ladder=tuple(data.get('ladder') or ()))
        return cls(**values)


@dataclass(frozen=True, slots=True)
class V2QualityRecipe(QualityRecipe):
    ladder: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        QualityRecipe.__post_init__(self)
        if not isinstance(self.ladder, tuple) or any(not isinstance(value, str) or not value for value in self.ladder):
            raise ValueError('invalid final ladder')
        if not self.ladder:
            object.__setattr__(self, 'ladder', tuple(row.id for row in self.candidates))
        if (len(set(self.ladder)) != len(self.ladder)
                or not set(self.ladder) <= {row.id for row in self.candidates}):
            raise ValueError('final ladder references unknown renditions')

    @property
    def schema(self) -> int:
        return 2

    @property
    def frontier(self) -> tuple[MeasuredRendition, ...]:
        selected = [row for row in self.candidates if row.id in self.ladder]
        return measured_frontier(selected, source_height=self.source.height)

    def to_record(self) -> dict[str, Any]:
        frontier = self.frontier
        return cast(dict[str, Any], json.loads(json.dumps(
            {'schema': 2, 'complete': True, **asdict(self), 'settings': self.settings.to_record(),
             'ladder_version': 2, 'min_height': min(row.height for row in frontier)}, allow_nan=False)))


class QualityRecipeStore:
    namespace = 'playback_measured_quality_v2'

    def __init__(self, cache: MetadataCache, *, current_source: Callable[[], SourceIdentity],
                 current_encoding: Callable[[], str], current_reference: Callable[[SourceIdentity], str]) -> None:
        self.cache = cache
        self.current_source = current_source
        self.current_encoding = current_encoding
        self.current_reference = current_reference

    @staticmethod
    def _key(source: SourceIdentity, encoding: str, reference: str) -> str:
        if (not isinstance(source, SourceIdentity) or not _hex(encoding)
                or not isinstance(reference, str) or not reference.startswith(source.fingerprint + ':')
                or not _hex(reference[65:])):
            raise ValueError('invalid recipe lookup identity')
        return _hash([source.fingerprint, encoding, reference])

    def key(self, source: SourceIdentity, encoding: str) -> str:
        return self._key(source, encoding, self.current_reference(source))

    def read(self, source: SourceIdentity, encoding: str) -> QualityRecipe | None:
        if self.current_source() != source or self.current_encoding() != encoding:
            return None
        reference = self.current_reference(source)
        value = self.cache.get_any(self.namespace, self._key(source, encoding, reference))
        try:
            recipe = QualityRecipe.from_record(value)
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
        if (recipe.source != source or recipe.settings.fingerprint != encoding or recipe.reference != reference
                or self.current_source() != source or self.current_encoding() != encoding
                or self.current_reference(source) != reference):
            return None
        return recipe

    def publish(self, recipe: QualityRecipe, execution: ExecutionControl) -> None:
        execution.checkpoint()
        def validate() -> None:
            execution.checkpoint()
            if self.current_source() != recipe.source:
                raise InterruptedError('quality analysis source changed')
            if self.current_encoding() != recipe.settings.fingerprint:
                raise InterruptedError('quality analysis encoding changed')
            if self.current_reference(recipe.source) != recipe.reference:
                raise InterruptedError('quality measurement policy changed')
        validate()
        value = recipe.to_record()
        key = self._key(recipe.source, recipe.settings.fingerprint, recipe.reference)
        def write() -> None:
            validate()
            execution.checkpoint()
            self.cache.set(self.namespace, key, value)
        execution.commit(write)


class LegacyQualityRecipeStore(QualityRecipeStore):
    """Read-only path for schema-1 recipes. The v1 reference and encoder
    generation functions are unchanged, so the same key/fingerprints apply;
    only the namespace and schema parser differ."""
    namespace = 'playback_measured_quality_v1'

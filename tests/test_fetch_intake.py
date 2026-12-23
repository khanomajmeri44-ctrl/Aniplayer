"""取回入库预处理(目录名清洗+合集拆分)与刮削别名阶梯的回归测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ab_monitor.services.fetch_intake import normalize_fetch_title, split_franchise_folder


def _receipts(*paths: Path) -> dict[str, list[int]]:
    from ab_monitor.services.fetch_relocations import fetch_identity

    return {str(path): fetch_identity(path.lstat()) for path in paths}


def _touch(base: Path, name: str) -> None:
    (base / name).write_bytes(b"x")


def test_normalize_fetch_title_strips_group_tags(tmp_path: Path) -> None:
    assert normalize_fetch_title("[VCB-Studio] Sora no Otoshimono") == "Sora no Otoshimono"
    assert normalize_fetch_title("[VCB-Studio] Nisekoi II [Ma10p_1080p]") == "Nisekoi II"
    assert normalize_fetch_title("约会大作战") == "约会大作战"
    assert normalize_fetch_title("[搬运] 平凡职业造就世界最强 05.5 [1080p][繁体中文字幕].mp4") == "平凡职业造就世界最强 05.5"


def test_split_franchise_folder_vcb_collection(tmp_path: Path) -> None:
    """VCB 整 franchise 合集金样(2026-10-14 生产案例): 拆成 4 个独立作品
    目录并提升到媒体根, 原目录删空——否则合集被扫描器建成单条目。"""
    root = tmp_path / "media"
    folder = root / "Sora no Otoshimono"
    folder.mkdir(parents=True)
    names = [
        "[VCB-Studio] Sora no Otoshimono [01][Hi10p_1080p][x264_flac].mkv",
        "[VCB-Studio] Sora no Otoshimono [13][Hi10p_1080p][x264_flac].mkv",
        "[VCB-Studio] Sora no Otoshimono [NCOP01][Hi10p_1080p].mkv",
        "[VCB-Studio] Sora no Otoshimono II [01][Hi10p_1080p][x264_2flac].mkv",
        "[VCB-Studio] Sora no Otoshimono II [12][Hi10p_1080p][x264_2flac].mkv",
        "[VCB-Studio]Gekijouban Sora no Otoshimono - Tokei Jikake no Angeloid[Hi10p_1080p].mkv",
        "[VCB-S&philosophy-raws]Heaven's Lost Property Final：Eternal My Master[Hi10p_1080p].mkv",
    ]
    for name in names:
        _touch(folder, name)

    result = split_franchise_folder(str(root), str(folder))
    assert result["split"] is True, result
    grouped = {group["name"] for group in result["groups"]}
    assert len(grouped) == 4, grouped
    assert "Sora no Otoshimono" in grouped and "Sora no Otoshimono II" in grouped
    # 一期组与原目录同名, 原地保留(目录名即作品名); 其他 3 组移出。
    assert folder.exists() and len(list(folder.iterdir())) == 3
    total = sum(len(list((root / name).iterdir())) for name in grouped)
    assert total == len(names)


def test_split_single_work_folder_untouched(tmp_path: Path) -> None:
    """单作品目录(含特典)不拆。"""
    root = tmp_path / "media"
    folder = root / "Nisekoi"
    folder.mkdir(parents=True)
    for index in range(1, 4):
        _touch(folder, f"[Group] Nisekoi [{index:02d}][1080p].mkv")
    _touch(folder, "[Group] Nisekoi [NCOP01][1080p].mkv")

    result = split_franchise_folder(str(root), str(folder))
    assert result["split"] is False and "单一作品" in result["reason"]
    assert folder.exists() and len(list(folder.iterdir())) == 4


def test_split_aborts_on_unrecognizable_file(tmp_path: Path) -> None:
    """存在清洗不出词干的文件时保守不拆(交人工兜底)。"""
    root = tmp_path / "media"
    folder = root / "mix"
    folder.mkdir(parents=True)
    _touch(folder, "[VCB-Studio] Work A [01].mkv")
    _touch(folder, "[VCB-Studio] Work B [01].mkv")
    _touch(folder, "[SP01].mkv")

    result = split_franchise_folder(str(root), str(folder))
    assert result["split"] is False
    assert folder.exists() and len(list(folder.iterdir())) == 3


def test_split_rolls_back_when_target_conflicts(tmp_path: Path) -> None:
    """目标目录冲突时不能留下半拆状态: 已移动的组必须回滚到原目录。"""
    root = tmp_path / "media"
    folder = root / "mix"
    folder.mkdir(parents=True)
    _touch(folder, "[G] Work A [01].mkv")
    _touch(folder, "[G] Work B [01].mkv")
    conflict = root / "Work B"
    conflict.mkdir()

    result = split_franchise_folder(str(root), str(folder))

    assert result["split"] is False
    assert result.get("rolled_back") is True, result
    assert "回滚" in result["reason"]
    assert folder.exists()
    assert sorted(path.name for path in folder.iterdir()) == [
        "[G] Work A [01].mkv", "[G] Work B [01].mkv"]
    assert not (root / "Work A").exists()
    # 冲突目标是调用方原有目录, 回滚不得删除或改动它。
    assert conflict.exists() and list(conflict.iterdir()) == []


def test_alias_ladder_recovers_first_season(tmp_path: Path, monkeypatch) -> None:
    """别名阶梯: 罗马音搜索只回续作/剧场版时, 用候选官方名剥续作标记重搜,
    把正作(一期)带回来并保底进 review 候选(2026-10-14 生产实锤复现)。"""
    from ab_monitor.services.media_library import MediaLibraryService

    service = MediaLibraryService.__new__(MediaLibraryService)

    search_results = {
        "Sora no Otoshimono": [
            {"id": 12576, "name_cn": "天降之物 计时的悲伤女神", "name": "劇場版 そらのおとしもの 時計じかけの哀女神", "date": "2011-06-25"},
            {"id": 7150, "name_cn": "天降之物f", "name": "そらのおとしものf", "date": "2010-10-01"},
        ],
        "そらのおとしもの": [
            {"id": 2617, "name_cn": "天降之物", "name": "そらのおとしもの", "date": "2009-10-04"},
            {"id": 7150, "name_cn": "天降之物f", "name": "そらのおとしものf", "date": "2010-10-01"},
        ],
    }
    calls: list[str] = []

    class FakeBangumi:
        @staticmethod
        def search_subject(query: str, force_refresh: bool = False) -> dict:
            calls.append(query)
            return {"data": search_results.get(query, [])}

    class FakeCache:
        @staticmethod
        def get(*_args: Any) -> None:
            return None

        @staticmethod
        def get_any(*_args: Any) -> None:
            return None

        @staticmethod
        def set(*_args: Any) -> None:
            return None

    from types import SimpleNamespace

    caps_holder: dict[str, Any] = {}

    caps_holder["value"] = SimpleNamespace(bangumi=FakeBangumi, cache=FakeCache)
    monkeypatch.setattr(type(service), "capabilities", property(lambda self: caps_holder["value"]))
    service._scan_external = lambda fn, *args, **kwargs: fn(*args, **kwargs) if callable(fn) else None
    service._scan_commit = lambda fn, *args, **kwargs: fn(*args, **kwargs)

    item = {"title": "[VCB-Studio] Sora no Otoshimono", "season": 1, "installment_kind": "tv", "year": None}
    candidates = service._bangumi_candidates(item)
    ids = {str(row["provider_id"]) for row in candidates}
    assert "2617" in ids, f"别名阶梯必须带回一期: {ids}"
    assert "そらのおとしもの" in calls, f"必须以剥出的基名重搜: {calls}"


def test_split_does_not_move_files_outside_the_configured_root(tmp_path: Path) -> None:
    root = tmp_path / "media"
    root.mkdir()
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    for name in ("[G] Work A [01].mkv", "[G] Work B [01].mkv"):
        _touch(foreign, name)

    result = split_franchise_folder(str(root), str(foreign))

    assert result["split"] is False
    assert len(list(foreign.iterdir())) == 2
    assert not list(root.iterdir())


def test_split_never_overwrites_a_concurrent_file_creation(tmp_path: Path) -> None:
    root = tmp_path / "media"
    folder = root / "mix"
    folder.mkdir(parents=True)
    first = "[G] Work A [01].mkv"
    _touch(folder, first)
    _touch(folder, "[G] Work B [01].mkv")
    collision = root / "Work A" / first

    def create_collision() -> None:
        if collision.parent.is_dir() and not collision.exists():
            collision.write_bytes(b"concurrent file")

    result = split_franchise_folder(str(root), str(folder), checkpoint=create_collision)

    assert result["split"] is False
    assert (folder / first).read_bytes() == b"x"
    assert (root / "Work A" / first).read_bytes() == b"concurrent file"


def test_split_rollback_preserves_a_concurrently_replaced_destination(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.services import fetch_intake

    folder = tmp_path / "Collection"
    folder.mkdir()
    (folder / "Alpha - 01.mkv").write_bytes(b"alpha")
    (folder / "Bravo - 01.mkv").write_bytes(b"bravo")
    rename = fetch_intake.rename_exclusive
    published = []

    def concurrent(source: Path, destination: Path, **options) -> None:
        if source.name == "Bravo - 01.mkv":
            previous = published[0]
            previous.rename(previous.with_suffix(".away"))
            previous.write_bytes(b"other process")
            raise OSError("failed next move")
        rename(source, destination, **options)
        published.append(destination)

    monkeypatch.setattr(fetch_intake, "rename_exclusive", concurrent)
    result = fetch_intake.split_franchise_folder(str(tmp_path), str(folder))
    assert result["split"] is False and result["rolled_back"] is False
    assert published[0].read_bytes() == b"other process"
    assert published[0].with_suffix(".away").read_bytes() == b"alpha"
    assert (folder / "Bravo - 01.mkv").read_bytes() == b"bravo"


def test_netdisk_publication_does_not_replace_a_concurrent_destination(tmp_path: Path) -> None:
    import pytest
    from ab_monitor.services.netdisk_files import NetdiskFile

    target = tmp_path / "Show" / "E01.mkv"
    transfer = NetdiskFile(target, "origin-1", 4)
    with transfer.open_part(0, {}) as part:
        part.write(b"1234")
    target.write_bytes(b"ABCD")
    with pytest.raises(FileExistsError):
        transfer.publish(4)
    with pytest.raises(ValueError, match="无法确认"):
        transfer.completed_size()
    assert target.read_bytes() == b"ABCD"
    assert transfer.part.read_bytes() == b"1234"


def test_netdisk_receipt_follows_file_when_split_worker_is_interrupted(tmp_path, monkeypatch):
    import pytest
    from ab_monitor.services import fetch_intake
    from ab_monitor.services.netdisk_files import NetdiskFile

    collection = tmp_path / "Collection"
    first = NetdiskFile(collection / "Example Saga - 01.mkv", "source-1", 4)
    second = NetdiskFile(collection / "Example Saga II - 01.mkv", "source-2", 4)
    for transfer in (first, second):
        with transfer.open_part(0, {}) as stage:
            stage.write(b"data")
        transfer.publish(4)

    class WorkerExited(BaseException):
        pass

    original = fetch_intake.rename_exclusive
    published = {}

    def interrupt(source, target, **options):
        original(source, target, **options)
        published[source] = target
        raise WorkerExited

    monkeypatch.setattr(fetch_intake, "rename_exclusive", interrupt)
    with pytest.raises(WorkerExited):
        split_franchise_folder(str(tmp_path), str(collection))
    (source, destination), = published.items()
    original_transfer = first if first.target == source else second
    assert original_transfer.completed_size() == 4
    assert destination.read_bytes() == b"data"
    assert not source.exists()


def test_fetch_intake_does_not_move_film_outside_current_batch(tmp_path):
    from ab_monitor.services.fetch_intake import finish_fetch_intake

    folder = tmp_path / "Collection"
    folder.mkdir()
    own = folder / "Example Saga - 01.mkv"
    foreign = folder / "Example Saga II - 01.mkv"
    own.write_bytes(b"owned")
    foreign.write_bytes(b"other job")
    result, paths, _ = finish_fetch_intake(str(tmp_path), str(folder), [str(own)], lambda: None, receipts=_receipts(own))
    assert not result["split"]
    assert paths == [str(own)]
    assert foreign.read_bytes() == b"other job"


def test_revoked_split_worker_leaves_recorded_moves_for_its_successor(tmp_path, monkeypatch):
    import pytest
    from ab_monitor.services import fetch_intake
    from ab_monitor.services.fetch_relocations import find_fetch_move

    collection = tmp_path / "Collection"
    collection.mkdir()
    first = collection / "Example Saga - 01.mkv"
    second = collection / "Example Saga II - 01.mkv"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    receipts = _receipts(first, second)
    moves = []
    rename = fetch_intake.rename_exclusive

    def observed_rename(source, target, **options):
        rename(source, target, **options)
        moves.append((source, target))

    def checkpoint():
        if moves:
            raise InterruptedError("worker lease revoked")

    monkeypatch.setattr(fetch_intake, "rename_exclusive", observed_rename)
    with pytest.raises(InterruptedError, match="revoked"):
        split_franchise_folder(str(tmp_path), str(collection), checkpoint=checkpoint)
    (source, destination), = moves
    assert find_fetch_move(source) == destination
    assert not source.exists()
    assert (second if source == first else first).is_file()

    # After the first group is complete, the remaining source names look like one work.
    result, paths, _ = fetch_intake.finish_fetch_intake(
        str(tmp_path), str(collection), list(receipts), lambda: None, receipts=receipts,
    )
    assert result["split"] is True
    assert {Path(path).parent.name for path in paths} == {"Example Saga", "Example Saga II"}


def test_split_preserves_file_replaced_after_listing(tmp_path: Path) -> None:
    folder = tmp_path / "Collection"
    folder.mkdir()
    first = folder / "Alpha - 01.mkv"
    first.write_bytes(b"original")
    (folder / "Bravo - 01.mkv").write_bytes(b"bravo")
    other = tmp_path / "other"
    other.write_bytes(b"replaced")

    def checkpoint() -> None:
        if other.exists():
            other.replace(first)

    result = split_franchise_folder(str(tmp_path), str(folder), checkpoint=checkpoint)

    assert result["split"] is False
    assert first.read_bytes() == b"replaced"
    assert not (tmp_path / "Alpha").exists()


def test_split_rollback_keeps_media_out_of_substituted_source_folder(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.services import fetch_intake

    root = tmp_path / "media"
    folder = root / "Collection"
    folder.mkdir(parents=True)
    first = folder / "Alpha - 01.mkv"
    first.write_bytes(b"alpha")
    (folder / "Bravo - 01.mkv").write_bytes(b"bravo")
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    displaced = root / "displaced"
    rename = fetch_intake.rename_exclusive

    def replace_source_folder(source: Path, destination: Path, **options) -> None:
        if source.name == "Bravo - 01.mkv":
            folder.rename(displaced)
            folder.symlink_to(foreign, target_is_directory=True)
            raise OSError("failed second move")
        rename(source, destination, **options)

    monkeypatch.setattr(fetch_intake, "rename_exclusive", replace_source_folder)
    result = split_franchise_folder(str(root), str(folder))

    assert result["split"] is False
    assert result["rolled_back"] is False
    assert not list(foreign.iterdir())
    assert (root / "Alpha" / first.name).read_bytes() == b"alpha"
    assert (displaced / "Bravo - 01.mkv").read_bytes() == b"bravo"


def test_split_preserves_destination_directory_replaced_at_checkpoint(tmp_path: Path) -> None:
    root = tmp_path / "media"
    folder = root / "Collection"
    folder.mkdir(parents=True)
    first = folder / "Alpha - 01.mkv"
    first.write_bytes(b"alpha")
    (folder / "Bravo - 01.mkv").write_bytes(b"bravo")
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    target = root / "Alpha"

    def checkpoint() -> None:
        if target.is_dir() and not target.is_symlink():
            target.rename(root / "displaced")
            target.symlink_to(foreign, target_is_directory=True)

    result = split_franchise_folder(str(root), str(folder), checkpoint=checkpoint)

    assert result["split"] is False
    assert not list(foreign.iterdir())
    assert first.read_bytes() == b"alpha"


def test_finish_reports_verified_move_instead_of_same_name_replacement(tmp_path: Path) -> None:
    from ab_monitor.services.fetch_intake import finish_fetch_intake

    folder = tmp_path / "Collection"
    folder.mkdir()
    first = folder / "Alpha - 01.mkv"
    first.write_bytes(b"alpha")
    second = folder / "Bravo - 01.mkv"
    second.write_bytes(b"bravo")
    moved_first = tmp_path / "Alpha" / first.name
    moved_second = tmp_path / "Bravo" / second.name

    def checkpoint() -> None:
        if moved_second.is_file() and not first.exists():
            folder.mkdir(exist_ok=True)
            first.write_bytes(b"other")

    result, paths, _ = finish_fetch_intake(
        str(tmp_path), str(folder), [str(first), str(second)], checkpoint, receipts=_receipts(first, second),
    )

    assert result["split"]
    assert paths == [str(moved_first), str(moved_second)]
    assert first.read_bytes() == b"other"


def test_finish_does_not_report_missing_file_as_success(tmp_path: Path) -> None:
    import pytest
    from ab_monitor.services.fetch_intake import finish_fetch_intake

    folder = tmp_path / "Collection"
    folder.mkdir()
    missing = folder / "Alpha - 01.mkv"

    missing.write_bytes(b"alpha")
    receipts = _receipts(missing)
    missing.unlink()
    with pytest.raises(ValueError, match="已改变"):
        finish_fetch_intake(str(tmp_path), str(folder), [str(missing)], lambda: None, receipts=receipts)


def test_split_uses_original_destination_when_name_changes_at_rename(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.services import fetch_intake

    folder = tmp_path / "Collection"
    folder.mkdir()
    first = folder / "Alpha - 01.mkv"
    first.write_bytes(b"alpha")
    (folder / "Bravo - 01.mkv").write_bytes(b"bravo")
    destination = tmp_path / "Alpha"
    displaced = tmp_path / "original-destination"
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    rename = fetch_intake.rename_exclusive

    def replace_at_move(source, target, **options):
        if target.parent == destination:
            destination.rename(displaced)
            destination.symlink_to(foreign, target_is_directory=True)
        rename(source, target, **options)

    monkeypatch.setattr(fetch_intake, "rename_exclusive", replace_at_move)
    result = split_franchise_folder(str(tmp_path), str(folder))

    assert result["split"] is False
    assert not list(foreign.iterdir())
    assert result["rolled_back"] is False
    assert (displaced / first.name).read_bytes() == b"alpha"


def test_split_uses_original_source_when_name_changes_at_rename(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.services import fetch_intake

    folder = tmp_path / "Collection"
    folder.mkdir()
    first = folder / "Alpha - 01.mkv"
    first.write_bytes(b"alpha")
    (folder / "Bravo - 01.mkv").write_bytes(b"bravo")
    displaced = tmp_path / "original-collection"
    rename = fetch_intake.rename_exclusive

    def replace_at_move(source, target, **options):
        if source == first:
            folder.rename(displaced)
            folder.mkdir()
            first.write_bytes(b"other")
        rename(source, target, **options)

    monkeypatch.setattr(fetch_intake, "rename_exclusive", replace_at_move)
    result = split_franchise_folder(str(tmp_path), str(folder))

    assert result["split"] is False
    assert first.read_bytes() == b"other"
    assert (tmp_path / "Alpha" / first.name).read_bytes() == b"alpha"


def test_rollback_uses_original_collection_when_name_changes_at_rename(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.services import fetch_intake

    folder = tmp_path / "Collection"
    folder.mkdir()
    first = folder / "Alpha - 01.mkv"
    first.write_bytes(b"alpha")
    (folder / "Bravo - 01.mkv").write_bytes(b"bravo")
    displaced = tmp_path / "original-collection"
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    rename = fetch_intake.rename_exclusive

    def replace_at_move(source, target, **options):
        if source.name == "Bravo - 01.mkv":
            raise OSError("second move failed")
        if target == first:
            folder.rename(displaced)
            folder.symlink_to(foreign, target_is_directory=True)
        rename(source, target, **options)

    monkeypatch.setattr(fetch_intake, "rename_exclusive", replace_at_move)
    result = split_franchise_folder(str(tmp_path), str(folder))

    assert result["split"] is False
    assert result["rolled_back"] is False
    assert not list(foreign.iterdir())
    assert (displaced / first.name).read_bytes() == b"alpha"


def _interrupted_collection(tmp_path: Path, *, after_move: bool):
    import pytest
    from ab_monitor.services.fetch_intake import finish_fetch_intake
    from ab_monitor.services.netdisk_files import NetdiskFile

    folder = tmp_path / "Collection"
    names = ("Alpha - 01.mkv", "Alpha - 02.mkv", "Bravo - 01.mkv")
    sources = [(folder / name, name) for name in names]
    receipts: dict[str, list[int]] = {}
    for path, key in sources:
        transfer = NetdiskFile(path, key, 4)
        with transfer.open_part(0, {}) as stage:
            stage.write(b"data")
        transfer.publish(4)
        transfer.collect_completion(receipts)

    def checkpoint() -> None:
        alpha = tmp_path / "Alpha"
        if alpha.is_dir() and (not after_move or (alpha / names[0]).is_file()):
            raise InterruptedError("worker lease revoked")

    with pytest.raises(InterruptedError, match="revoked"):
        finish_fetch_intake(str(tmp_path), str(folder), list(receipts), checkpoint, receipts=receipts)
    # A successor rebuilds the batch using durable download receipts, without downloading again.
    receipts = {}
    for path, key in sources:
        NetdiskFile(path, key, 4).collect_completion(receipts)
    return folder, names, receipts


def test_intake_resumes_when_revoked_after_creating_target_directory(tmp_path: Path) -> None:
    from ab_monitor.services.fetch_intake import finish_fetch_intake

    folder, names, receipts = _interrupted_collection(tmp_path, after_move=False)
    assert not list((tmp_path / "Alpha").iterdir())

    result, paths, _ = finish_fetch_intake(str(tmp_path), str(folder), list(receipts), lambda: None, receipts=receipts)

    assert result["split"] is True
    assert set(paths) == {str(tmp_path / name.split(" - ")[0] / name) for name in names}


def test_intake_resumes_remaining_files_in_previously_started_group(tmp_path: Path) -> None:
    from ab_monitor.services.fetch_intake import finish_fetch_intake

    folder, names, receipts = _interrupted_collection(tmp_path, after_move=True)
    first = tmp_path / "Alpha" / names[0]
    original_inode = first.stat().st_ino

    result, paths, _ = finish_fetch_intake(str(tmp_path), str(folder), list(receipts), lambda: None, receipts=receipts)

    assert result["split"] is True
    assert set(paths) == {str(tmp_path / name.split(" - ")[0] / name) for name in names}
    assert first.stat().st_ino == original_inode


def test_intake_resume_preserves_new_files_in_interrupted_target(tmp_path: Path) -> None:
    from ab_monitor.services.fetch_intake import finish_fetch_intake

    folder, names, receipts = _interrupted_collection(tmp_path, after_move=True)
    foreign = tmp_path / "Alpha" / "unrelated.mkv"
    foreign.write_bytes(b"other")

    result, paths, _ = finish_fetch_intake(str(tmp_path), str(folder), list(receipts), lambda: None, receipts=receipts)

    assert result["split"] is False
    assert foreign.read_bytes() == b"other"
    assert str(folder / names[1]) in paths
    assert not (tmp_path / "Bravo").exists()


def test_intake_resume_preserves_substituted_empty_target(tmp_path: Path) -> None:
    from ab_monitor.services.fetch_intake import finish_fetch_intake

    folder, names, receipts = _interrupted_collection(tmp_path, after_move=False)
    target = tmp_path / "Alpha"
    target.rename(tmp_path / "old-alpha")
    target.mkdir()

    result, paths, _ = finish_fetch_intake(str(tmp_path), str(folder), list(receipts), lambda: None, receipts=receipts)

    assert result["split"] is False
    assert paths == [str(folder / name) for name in names]
    assert not list(target.iterdir())


def test_intake_can_verify_prior_moves_without_new_directory_receipt(tmp_path: Path) -> None:
    from ab_monitor.services.fetch_intake import finish_fetch_intake
    from ab_monitor.services.fetch_relocations import STATE_DIR

    folder, names, receipts = _interrupted_collection(tmp_path, after_move=True)
    for record in (tmp_path / STATE_DIR).glob("split-*.json"):
        record.unlink()

    result, paths, _ = finish_fetch_intake(str(tmp_path), str(folder), list(receipts), lambda: None, receipts=receipts)

    assert result["split"] is True
    assert set(paths) == {str(tmp_path / name.split(" - ")[0] / name) for name in names}


def test_intake_recovers_worker_exit_before_directory_record(tmp_path: Path) -> None:
    import json
    import os
    import subprocess
    import sys

    from ab_monitor.services.fetch_intake import finish_fetch_intake

    folder = tmp_path / "Collection"
    folder.mkdir()
    first = folder / "Alpha - 01.mkv"
    second = folder / "Bravo - 01.mkv"
    first.write_bytes(b"alpha")
    second.write_bytes(b"bravo")
    receipts = _receipts(first, second)
    script = """
import json
import os
import sys
from ab_monitor.services import fetch_relocations
from ab_monitor.services.fetch_intake import finish_fetch_intake

write_record = fetch_relocations._write_record
def exit_before_record(record, value, directory):
    if record.name.startswith("split-"):
        os._exit(87)
    write_record(record, value, directory)

fetch_relocations._write_record = exit_before_record
root, folder, raw_receipts = sys.argv[1:]
receipts = json.loads(raw_receipts)
finish_fetch_intake(root, folder, list(receipts), lambda: None, receipts=receipts)
"""
    backend = Path(__file__).resolve().parents[1] / "backend"
    child = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), str(folder), json.dumps(receipts)],
        env={**os.environ, "PYTHONPATH": str(backend)}, check=False, capture_output=True, text=True, timeout=10,
    )
    assert child.returncode == 87, child.stderr
    assert not (tmp_path / "Alpha").exists()

    result, paths, _ = finish_fetch_intake(str(tmp_path), str(folder), list(receipts), lambda: None, receipts=receipts)

    assert result["split"] is True
    assert {Path(path).parent.name for path in paths} == {"Alpha", "Bravo"}


def test_intake_reuses_recorded_stage_after_worker_exit(tmp_path: Path, monkeypatch) -> None:
    import json

    import pytest
    from ab_monitor.services import fetch_relocations
    from ab_monitor.services.fetch_intake import finish_fetch_intake

    folder = tmp_path / "Collection"
    folder.mkdir()
    first = folder / "Alpha - 01.mkv"
    second = folder / "Bravo - 01.mkv"
    first.write_bytes(b"alpha")
    second.write_bytes(b"bravo")
    receipts = _receipts(first, second)
    write_record = fetch_relocations._write_record

    class WorkerExited(BaseException):
        pass

    def exit_after_record(record, value, directory):
        write_record(record, value, directory)
        if record.name.startswith("split-"):
            raise WorkerExited

    with monkeypatch.context() as hooks:
        hooks.setattr(fetch_relocations, "_write_record", exit_after_record)
        with pytest.raises(WorkerExited):
            finish_fetch_intake(str(tmp_path), str(folder), list(receipts), lambda: None, receipts=receipts)
    state = tmp_path / fetch_relocations.STATE_DIR
    (receipt,) = state.glob("split-*.json")
    stage = state / json.loads(receipt.read_text())["stage"]
    original_inode = stage.stat().st_ino
    assert not (tmp_path / "Alpha").exists()

    result, _, _ = finish_fetch_intake(str(tmp_path), str(folder), list(receipts), lambda: None, receipts=receipts)

    assert result["split"] is True
    assert (tmp_path / "Alpha").stat().st_ino == original_inode
    assert not stage.exists()


def test_intake_preserves_target_created_before_directory_publish(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.services import fetch_relocations
    from ab_monitor.services.fetch_intake import finish_fetch_intake

    folder = tmp_path / "Collection"
    folder.mkdir()
    first = folder / "Alpha - 01.mkv"
    second = folder / "Bravo - 01.mkv"
    first.write_bytes(b"alpha")
    second.write_bytes(b"bravo")
    receipts = _receipts(first, second)
    target = tmp_path / "Alpha"
    foreign = target / "other.mkv"
    rename = fetch_relocations.rename_exclusive

    def create_collision(source, destination, **options):
        if destination == target:
            target.mkdir()
            foreign.write_bytes(b"other")
        rename(source, destination, **options)

    monkeypatch.setattr(fetch_relocations, "rename_exclusive", create_collision)
    result, paths, _ = finish_fetch_intake(str(tmp_path), str(folder), list(receipts), lambda: None, receipts=receipts)

    assert result["split"] is False
    assert paths == list(receipts)
    assert foreign.read_bytes() == b"other"


def test_split_recognizes_video_extensions_with_trailing_spaces(tmp_path: Path) -> None:
    folder = tmp_path / "Collection"
    folder.mkdir()
    for name in ("Alpha - 01.mkv ", "Bravo - 01.MP4 "):
        (folder / name).write_bytes(b"media")

    result = split_franchise_folder(str(tmp_path), str(folder))

    assert result["split"] is True
    assert (tmp_path / "Alpha" / "Alpha - 01.mkv ").read_bytes() == b"media"
    assert (tmp_path / "Bravo" / "Bravo - 01.MP4 ").read_bytes() == b"media"

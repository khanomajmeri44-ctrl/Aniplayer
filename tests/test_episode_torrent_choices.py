from types import SimpleNamespace

import pytest
from ab_monitor.rules.torrent_metadata import inspect_torrent_metadata
from download_execution_parity_scenarios import SAVE, Inputs
from test_download_execution_domain import make


def torrent(episode, names=None):
    def string(value):
        data = value.encode()
        return str(len(data)).encode() + b":" + data

    files = names or [f"Show EP{episode:02d} TV.mkv", f"Show EP{episode:02d} Uncut.mkv", "readme.txt"]
    entries = b"".join(b"d6:lengthi10e4:pathl" + b"".join(string(part) for part in name.split("/")) + b"ee"
                       for name in files)
    data = b"d4:infod5:filesl" + entries + b"e4:name" + string(f"Release EP{episode:02d}") + b"ee"
    return inspect_torrent_metadata(data).qb_id, data


def owner_for(*episodes, refuse_priority=False, shifted=False):
    sources, contents = {}, {}
    for episode in episodes:
        digest, data = torrent(episode)
        url = f"https://mikan.invalid/{digest}.torrent"
        sources[episode] = {"episode": episode, "name": f"Show EP{episode}", "hash": digest, "url": url}
        contents[url] = data
    owner = make(Inputs())
    owner.replacement_context = lambda _: ({"id": 1, "save_path": SAVE}, 2, 1, {"groups": [{"id": 2}]})
    owner.replacement_sources = lambda *_, **__: (sources, {})
    owner.start_background_refresh = lambda **_: None
    owner._rss = lambda: SimpleNamespace(fetch_bytes=lambda url, **_: contents[url], registered_purpose=lambda _: "mikan")
    tasks, files, operations = {}, {}, []

    def add(data, _name, save_path, *, stopped=False):
        assert stopped
        metadata = inspect_torrent_metadata(data)
        digest = metadata.qb_id
        operations.append(("add-stopped", digest))
        tasks[digest] = {"hash": digest, "save_path": save_path, "state": "stoppedDL"}
        files[digest] = [{"name": row["path"], "size": row["size"] + int(shifted), "priority": 1, "index": index}
                         for index, row in enumerate(metadata.entries)]
        return "Ok."

    def priority(digest, index, value):
        operations.append(("priority", digest, index, value))
        if not refuse_priority:
            files[digest][index]["priority"] = value

    owner._qb = lambda: SimpleNamespace(
        add_torrent_bytes=add, set_file_priority=priority,
        torrents=lambda: list(tasks.values()), torrent_files=lambda digest: files[digest],
        resume=lambda digest: operations.append(("resume", digest)),
    )
    return owner, sources, files, operations


def test_batch_file_choices_are_verified_before_qb_starts_downloading():
    from ab_monitor.downloads.history import ReplacementHistoryService

    owner, sources, files, operations = owner_for(9, 10)
    history = {}

    def update(key, operation):
        history[key] = operation(history.get(key))

    replacements = ReplacementHistoryService(SimpleNamespace(read=history.get, update=update))
    owner.record_history = replacements.record_replacement_history
    body = {"bangumi_id": 1, "subgroup_id": 2, "episodes": [9, 10], "append": True}
    response = owner.replacement_download_payload({**body, "dry_run": True, "inspect_files": True})
    manifests = response["torrent_files"]
    assert not operations
    choices = []
    for manifest in manifests:
        assert len(manifest["files"]) == 2
        version = next(file for file in manifest["files"] if file["path"].endswith("Uncut.mkv"))
        choices.append({"episode": manifest["episode"], "token": manifest["token"], "path": version["path"]})
    result = owner.replacement_download_payload({**body, "torrent_choices": choices})
    assert [row["selected_video_path"] for row in result["submitted"]] == [choice["path"] for choice in choices]
    history_sources = replacements.replacement_history_sources({"id": 1})
    assert [row["qb_selected_video_path"] for row in history_sources] == [choice["path"] for choice in choices]
    assert all(len(row["qb_excluded_video_paths"]) == 1 and row["qb_excluded_video_paths"][0].endswith("TV.mkv")
               for row in history_sources)
    replacements.record_replacement_history({"id": 1}, {"id": 2}, [{"episode": 9, "hash": "c" * 40}])
    earlier = next(row for row in replacements.replacement_history_sources({"id": 1}) if row["hash"] == sources[9]["hash"])
    assert earlier["qb_selected_video_path"] == choices[0]["path"]
    for source in sources.values():
        digest = source["hash"]
        assert operations.index(("add-stopped", digest)) < operations.index(("priority", digest, 0, 0))
        assert operations.index(("priority", digest, 0, 0)) < operations.index(("resume", digest))
        assert [row["priority"] for row in files[digest]] == [0, 1, 1]


@pytest.mark.parametrize("mistake", ["wrong-path", "changed-hash", "no-choice"])
def test_bad_batch_choice_has_no_qb_side_effects(mistake):
    owner, _, _, operations = owner_for(9)
    body = {"bangumi_id": 1, "subgroup_id": 2, "episode": 9, "append": True}
    [manifest] = owner.replacement_download_payload({**body, "dry_run": True, "inspect_files": True})["torrent_files"]
    choice = {"episode": 9, "token": manifest["token"]}
    if mistake == "wrong-path":
        choice["path"] = "../unlisted.mp4"
    if mistake == "changed-hash":
        choice.update(token="old", path=manifest["files"][0]["path"])
    with pytest.raises(ValueError, match="请"):
        owner.replacement_download_payload({**body, "torrent_choices": [choice]})
    assert operations == []


@pytest.mark.parametrize("failure", ["priority", "different-files"])
def test_cannot_start_torrent_when_file_priorities_are_unverified(failure):
    owner, _, _, operations = owner_for(9, refuse_priority=failure == "priority", shifted=failure == "different-files")
    body = {"bangumi_id": 1, "subgroup_id": 2, "episode": 9, "append": True}
    [manifest] = owner.replacement_download_payload({**body, "dry_run": True, "inspect_files": True})["torrent_files"]
    with pytest.raises(ValueError, match="已停止提交"):
        owner.replacement_download_payload({**body, "torrent_choices": [{
            "episode": 9, "token": manifest["token"], "path": manifest["files"][1]["path"],
        }]})
    assert all(operation[0] != "resume" for operation in operations)


def test_inspection_does_not_treat_a_season_pack_as_versions():
    from ab_monitor.downloads.torrent_choices import inspect_episode_torrent

    digest, data = torrent(9, ["Show EP09.mkv", "Show EP10.mkv"])
    preview = inspect_episode_torrent({"episode": 9, "hash": digest, "url": "https://mikan.invalid/release.torrent"},
                                      lambda _url: data)
    assert preview.files == {}
    assert not preview.unavailable


@pytest.mark.parametrize(
    ("kind", "names", "expected"),
    [
        ("tv", ["EP09/TV.mkv", "EP10/Uncut.mkv"], []),
        ("tv", ["EP09/TV.mkv", "EP09/Uncut.mkv"], ["EP09/TV.mkv", "EP09/Uncut.mkv"]),
        ("tv", ["EP09/TV.mkv ", "EP09/Uncut.mkv"], ["EP09/TV.mkv ", "EP09/Uncut.mkv"]),
        ("sp", ["SP09 TV.mkv", "SP09 Uncut.mkv", "SP09 NCED01.mkv", "EP09 TV.mkv"],
         ["SP09 TV.mkv", "SP09 Uncut.mkv"]),
        ("sp", ["SP09/TV.mkv", "SP10/Uncut.mkv"], []),
    ],
)
def test_torrent_choice_distinguishes_episode_directories_and_numbered_specials(kind, names, expected):
    from ab_monitor.downloads.torrent_choices import inspect_episode_torrent

    digest, data = torrent(9, names)
    preview = inspect_episode_torrent(
        {"episode": 9, "episode_kind": kind, "hash": digest, "url": "https://mikan.invalid/release.torrent"},
        lambda _url: data,
    )
    assert list(preview.files) == [f"Release EP09/{name}" for name in expected]
    assert not preview.unavailable


def test_special_file_submission_changes_only_unselected_special_version():
    owner, sources, files, operations = owner_for(9)
    source = sources[9]
    digest, data = torrent(9, ["SP09 TV.mkv", "SP09 Uncut.mkv", "SP09 NCED01.mkv", "EP09 TV.mkv"])
    url = f"https://mikan.invalid/{digest}.torrent"
    source.update(hash=digest, url=url, episode_kind="sp")
    owner._rss = lambda: SimpleNamespace(fetch_bytes=lambda *_a, **_kw: data, registered_purpose=lambda _: "mikan")

    request = {**EPISODE_CHOICE, "episode_kind": "sp"}
    [manifest] = owner.replacement_download_payload({
        **request, "dry_run": True, "inspect_files": True,
    })["torrent_files"]
    assert operations == []
    selection = manifest["files"][1]["path"]
    [submitted] = owner.replacement_download_payload({
        **request, "torrent_choices": [{"episode": 9, "token": manifest["token"], "path": selection}],
    })["submitted"]

    assert submitted["selected_video_path"] == selection
    assert operations == [("add-stopped", digest), ("priority", digest, 0, 0), ("resume", digest)]
    assert [row["priority"] for row in files[digest]] == [0, 1, 1, 1]


def test_qb_client_can_add_stopped_and_start_with_current_api(tmp_path):
    from urllib.error import HTTPError

    from ab_monitor.integrations.qb import QbClient, QbCredentialsFile
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from qb_parity_scenarios import Transport, configuration

    digest, data = torrent(9)
    config = configuration(tmp_path)
    transport = Transport([b"Ok.", b"Ok.", HTTPError("http://qb.invalid", 404, "missing", None, None), b""])
    qb = QbClient(configuration=config, credentials=QbCredentialsFile(config), save_paths=QbPathAliases(config),
                  transport=transport)
    qb.add_torrent_bytes(data, "episode.torrent", "/downloads/Show", stopped=True)
    multipart = bytes.fromhex(transport.calls[1]["body"])
    assert b'name="paused"\r\n\r\ntrue' in multipart and b'name="stopped"\r\n\r\ntrue' in multipart
    qb.resume(digest)
    assert transport.calls[-1]["url"].endswith("/torrents/start")


@pytest.mark.parametrize("state", ["downloading", "uploading", "moving"])
def test_file_selection_preserves_an_existing_task_with_different_priorities(state):
    owner, sources, files, operations = owner_for(9)
    source = sources[9]
    qb = owner._qb()
    digest = source["hash"]
    body = {"bangumi_id": 1, "subgroup_id": 2, "episode": 9, "append": True}
    [manifest] = owner.replacement_download_payload({**body, "dry_run": True, "inspect_files": True})["torrent_files"]
    tasks = [{
        "hash": digest, "save_path": SAVE, "state": state,
    }]
    files[digest] = [{**video, "name": video["path"], "index": index, "priority": 1}
                     for index, video in enumerate(manifest["files"])]
    qb.torrents = lambda: [dict(task) for task in tasks]
    owner._qb = lambda: qb

    with pytest.raises(ValueError, match="现有"):
        owner.replacement_download_payload({**body, "torrent_choices": [{
            "episode": 9, "token": digest, "path": manifest["files"][1]["path"],
        }]})

    assert operations == []
    assert [row["priority"] for row in files[digest]] == [1, 1]


@pytest.mark.parametrize("state", ["uploading", "pausedUP"])
def test_existing_matching_completed_selection_is_idempotent(state):
    owner, sources, files, operations = owner_for(9)
    digest = sources[9]["hash"]
    body = {"bangumi_id": 1, "subgroup_id": 2, "episode": 9, "append": True}
    [manifest] = owner.replacement_download_payload({**body, "dry_run": True, "inspect_files": True})["torrent_files"]
    qb = owner._qb()
    qb.torrents = lambda: [{"hash": digest, "save_path": SAVE, "state": state}]
    owner._qb = lambda: qb
    files[digest] = [{**video, "name": video["path"], "index": index, "priority": index}
                     for index, video in enumerate(manifest["files"])]

    result = owner.replacement_download_payload({**body, "torrent_choices": [{
        "episode": 9, "token": digest, "path": manifest["files"][1]["path"],
    }]})

    assert result["submitted"][0]["already_in_qb"] is True
    assert operations == []


def test_completed_multiversion_episode_does_not_block_the_next_episode_in_batch():
    owner, sources, files, operations = owner_for(9, 10)
    body = {"bangumi_id": 1, "subgroup_id": 2, "episodes": [9, 10], "append": True}
    manifests = owner.replacement_download_payload({**body, "dry_run": True, "inspect_files": True})["torrent_files"]
    first_hash, next_hash = (sources[episode]["hash"] for episode in (9, 10))
    qb = owner._qb()
    existing = qb.torrents
    qb.torrents = lambda: [{"hash": first_hash, "save_path": SAVE, "state": "pausedUP"}, *existing()]
    owner._qb = lambda: qb
    files[first_hash] = [{**video, "name": video["path"], "index": index, "priority": 1, "progress": 1}
                         for index, video in enumerate(manifests[0]["files"])]
    choices = [{"episode": row["episode"], "token": row["token"], "path": row["files"][1]["path"]} for row in manifests]

    first, next_episode = owner.replacement_download_payload({**body, "torrent_choices": choices})["submitted"]

    assert first["already_in_qb"] is True
    assert first["qb_excluded_video_paths"] == []
    assert all(operation[1] != first_hash for operation in operations)
    assert next_episode["already_in_qb"] is False
    assert [row["priority"] for row in files[next_hash]] == [0, 1, 1]
    assert operations[-1] == ("resume", next_hash)


@pytest.mark.parametrize("link", ["magnet", "magnet-without-url", "unavailable-torrent"])
def test_choice_uses_existing_qb_file_list_when_torrent_bytes_are_unavailable(link):
    owner, _, files, operations = existing_torrent_without_downloadable_metadata(link)

    [manifest] = torrent_file_preview(owner)

    assert manifest["unavailable"] is False
    assert [file["path"] for file in manifest["files"]] == [row["name"] for row in files[:2]]
    assert operations == []
    result = owner.replacement_download_payload({
        **EPISODE_CHOICE, "torrent_choices": [{
            "episode": 9, "token": manifest["token"], "path": files[1]["name"],
        }],
    })
    assert result["submitted"][0]["qb_selected_video_path"] == files[1]["name"]
    assert result["submitted"][0]["already_in_qb"] is True
    assert [row["priority"] for row in files] == [1, 1, 1]
    assert operations == []


@pytest.mark.parametrize("change", ["moved", "removed", "renamed", "readded"])
def test_existing_qb_manifest_cannot_be_used_after_task_changes(change):
    owner, tasks, files, operations = existing_torrent_without_downloadable_metadata("magnet")
    [manifest] = torrent_file_preview(owner)
    assert not manifest["unavailable"]
    path = files[1]["name"]
    if change == "moved":
        tasks[0]["save_path"] += "/elsewhere"
    elif change == "removed":
        tasks.clear()
    elif change == "renamed":
        files[0]["name"] = files[0]["name"].replace("TV", "Broadcast")
    elif change == "readded":
        tasks[0]["added_on"] += 1

    with pytest.raises(ValueError, match="重新确认"):
        owner.replacement_download_payload({
            **EPISODE_CHOICE, "torrent_choices": [{
                "episode": 9, "token": manifest["token"], "path": path,
            }],
        })
    assert operations == []


@pytest.mark.parametrize("failure", ["bad-path", "no-metadata", "foreign-task"])
def test_missing_or_unowned_magnet_file_list_is_not_offered(failure):
    owner, tasks, files, operations = existing_torrent_without_downloadable_metadata("magnet")
    if failure == "bad-path":
        files[2]["name"] = "../not-in-this-torrent.txt"
    elif failure == "no-metadata":
        files.clear()
    else:
        tasks[0]["save_path"] += "-other"

    [manifest] = torrent_file_preview(owner)

    assert manifest["unavailable"] is True
    assert manifest["files"] == []
    assert operations == []


def test_existing_qb_files_are_rechecked_immediately_before_using_the_selection():
    owner, _, files, operations = existing_torrent_without_downloadable_metadata("magnet")
    [manifest] = torrent_file_preview(owner)
    qb = owner._qb()
    read_files = qb.torrent_files
    reads = 0

    def rename_after_confirmation(digest):
        nonlocal reads
        reads += 1
        if reads == 2:
            files[0]["name"] = files[0]["name"].replace("TV", "Broadcast")
        return read_files(digest)

    qb.torrent_files = rename_after_confirmation
    with pytest.raises(ValueError, match="文件列表已变化"):
        owner.replacement_download_payload({
            **EPISODE_CHOICE, "torrent_choices": [{
                "episode": 9, "token": manifest["token"], "path": files[1]["name"],
            }],
        })
    assert reads == 2
    assert operations == []


EPISODE_CHOICE = {"bangumi_id": 1, "subgroup_id": 2, "episode": 9, "append": True}


def torrent_file_preview(owner):
    return owner.replacement_download_payload({
        **EPISODE_CHOICE, "dry_run": True, "inspect_files": True,
    })["torrent_files"]


def existing_torrent_without_downloadable_metadata(link):
    owner, sources, _, operations = owner_for(9)
    source = sources[9]
    data = owner._rss().fetch_bytes(source["url"])
    digest = source["hash"]
    source["magnet"] = f"magnet:?xt=urn:btih:{digest}"
    if link == "magnet":
        source["url"] = source["magnet"]
    elif link == "magnet-without-url":
        source.pop("url")

    def unavailable(*_, **__):
        raise OSError("torrent metadata temporarily unavailable")

    owner._rss = lambda: SimpleNamespace(fetch_bytes=unavailable, registered_purpose=lambda _: "mikan")
    qb = owner._qb()
    metadata = inspect_torrent_metadata(data)
    tasks = [{
        "hash": digest, "name": "Release EP09", "save_path": SAVE, "content_path": SAVE + "/Release EP09",
        "added_on": 1796600000, "state": "pausedUP",
    }]
    files = [{"name": row["path"], "size": row["size"], "index": index, "priority": 1, "progress": 1}
             for index, row in enumerate(metadata.entries)]
    qb.torrents = lambda: [dict(task) for task in tasks]
    qb.torrent_files = lambda _: [dict(file) for file in files]
    owner._qb = lambda: qb
    return owner, tasks, files, operations

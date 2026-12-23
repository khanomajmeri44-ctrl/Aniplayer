from __future__ import annotations

import numpy as np
from ab_monitor.hardsub.ocr import TextBox
from ab_monitor.hardsub.tracking import Observation, TrackBuilder


def row(text: str, *, y: int = 462, x: int = 200, width: int = 280,
        score: float = 0.95) -> Observation:
    points = np.array([[x, y], [x + width, y], [x + width, y + 24], [x, y + 24]], float)
    return Observation(TextBox(points, score), text, score)


def test_geometry_matches_text_when_ocr_switches_between_whole_and_partial_read() -> None:
    builder = TrackBuilder(image_width=960, image_height=540, fps=24)
    for index in range(0, 28, 4):
        if index in {4, 12, 20}:
            observation = row("ログイン", x=246, width=112, score=0.74)
        else:
            observation = row("ログインして続けます", x=240, width=200)
        builder.push(index, [observation])
    result = builder.finish()
    assert [(track.text, min(track.boxes), max(track.boxes)) for track in result] == [
        ("ログインして続けます", 0, 24),
    ]


def test_paired_bilingual_dialogue_is_left_alone_without_hiding_other_text() -> None:
    from ab_monitor.hardsub.tracking import mark_protected_subtitles

    observations = [
        row("按钮让人直接进入游戏", y=468, x=342),
        row("ボタンを押すとゲームに入れる", y=497, x=341),
        row("ログイン", y=256, x=640, width=90),
    ]
    assert [value.text for value in mark_protected_subtitles(
        observations, image_height=540, language="japan",
    ) if not value.protected] == ["ログイン"]


def test_han_only_japanese_sign_is_preserved_as_translation_candidate() -> None:
    from ab_monitor.hardsub.tracking import mark_protected_subtitles

    observations = [row("入場無料", y=135, x=100, width=100)]
    assert mark_protected_subtitles(observations, image_height=540, language="japan") == observations


def test_mildly_different_subtitle_at_same_place_does_not_borrow_previous_text() -> None:
    builder = TrackBuilder(image_width=960, image_height=540)
    for index, text in enumerate(["もう帰ろうよ", "もう帰ろうよ", "もう帰らない", "もう帰らない"]):
        builder.push(index, [row(text)])
    assert [entry.text for entry in builder.finish()] == ["もう帰ろうよ", "もう帰らない"]


def test_dense_panel_discards_single_frame_noisy_boxes_but_keeps_stable_rows() -> None:
    builder = TrackBuilder(image_width=960, image_height=540)
    for index in range(0, 32, 4):
        many = [row(f"noise-{index}-{i}", y=92 + i * 28) for i in range(8)]
        builder.push(index, [*many, row("画像投稿はこちら", y=402)])
    assert [entry.text for entry in builder.finish()] == ["画像投稿はこちら"]


def test_one_frame_without_partner_never_rewrites_part_of_a_protected_subtitle() -> None:
    from ab_monitor.hardsub.tracking import mark_protected_subtitles

    builder = TrackBuilder(image_width=960, image_height=540)
    chinese = row("按钮让人直接进入游戏", y=468, x=342)
    japanese = row("ボタンを押すとゲームに入れる", y=497, x=341)
    for idx in range(12):
        visible = [chinese, japanese] if idx not in {0, 5, 7, 11} else [japanese]
        builder.push(idx, mark_protected_subtitles(visible, image_height=540, language="japan"))
    assert not builder.finish()


def test_static_patch_uses_fixed_mask_on_tiny_per_frame_palette_changes() -> None:
    import cv2
    from ab_monitor.hardsub.inpaint import TextAppearance, prepare_erase_mask

    box = row("日本語", x=110, y=75, width=205).box
    light = np.full((180, 440, 3), 75, np.uint8)
    cv2.putText(light, "SIGN", (120, 95), cv2.FONT_HERSHEY_SIMPLEX, 0.80, (245, 245, 245), 2)
    faded = light.copy()
    faded[light[:, :, 0] == 245] = 202
    style = TextAppearance((245, 245, 245))
    first = prepare_erase_mask(light, box, style)
    assert first is not None
    assert prepare_erase_mask(faded, box, style) is None
    assert first.supported_by(faded, style)
    assert not first.supported_by(np.full_like(light, 75), style)


def test_confirmed_bilingual_lane_is_protected_when_the_chinese_line_is_missed() -> None:
    from ab_monitor.hardsub.tracking import mark_protected_subtitles

    builder = TrackBuilder(image_width=960, image_height=540)
    for idx, source_text in enumerate(("最初の日本語", "次の日の会話", "別の短い日本語", "画面の内容です")):
        observations = [row(source_text, y=497, x=341)]
        if idx != 3:
            observations.append(row("已经有中文字幕", y=468, x=342))
        builder.push(idx * 9, mark_protected_subtitles(observations, image_height=540, language="japan"), cut=True)
    assert not builder.finish()


def test_stationary_line_does_not_restart_after_its_mask_loses_lock(monkeypatch) -> None:
    from types import SimpleNamespace

    from ab_monitor.hardsub.config import resolve_config
    from ab_monitor.hardsub.frame_packets import FrameStamp
    from ab_monitor.hardsub.pipeline import HardsubPipeline

    builder = TrackBuilder()
    for i in range(7):
        builder.push(i, [row("静かな字幕です", x=20, y=120, width=260)])
    track, = builder.finish()
    pipe = HardsubPipeline(resolve_config(None), None, None, None, checkpoint=lambda: None)
    pipe.stats.total_frames = 7
    revisions: list[bool] = []

    class Reader:
        current_stamp = None

        def frames(self):
            for index in range(7):
                self.current_stamp = FrameStamp(index, 1)
                yield np.full((180, 320, 3), index, dtype=np.uint8)

    mask = SimpleNamespace(supported_by=lambda frame, _: frame[0, 0, 0] != 5)
    monkeypatch.setattr("ab_monitor.hardsub.pipeline.inspect_region", lambda *_: object())
    monkeypatch.setattr("ab_monitor.hardsub.pipeline.prepare_erase_mask", lambda *_: mask)

    def apply(frame, *_args, stable_mask, **_kwargs):
        if not stable_mask.supported_by(frame, None):
            return False
        frame[0, 0, 0] = 255
        return True

    pipe._renderer = SimpleNamespace(prepare=lambda *_a, **_kw: object(), replace=apply)
    writer = SimpleNamespace(write=lambda frame, stamp: revisions.append(frame[0, 0, 0] == 255))
    pipe.render_pass(Reader(), writer, [track], {track.translation_key: "安静"},
                     shorten=lambda *_: "", on_progress=lambda _: None)
    assert revisions == [True, True, True, True, True, False, False]


def test_conservative_mask_covers_antialias_fringe_on_a_flat_panel() -> None:
    import cv2
    from ab_monitor.hardsub.inpaint import TextAppearance, prepare_erase_mask

    box = row("日本語", x=100, y=75, width=205).box
    clean = np.full((180, 440, 3), (225, 235, 240), np.uint8)
    weight = np.zeros(clean.shape[:2], np.uint8)
    cv2.putText(weight, "PANEL", (111, 94), cv2.FONT_HERSHEY_SIMPLEX, 0.70, 255, 2, cv2.LINE_AA)
    # Simulate compressed, gray edge pixels from the antialiased original.
    weight = cv2.GaussianBlur(weight, (5, 5), 0.85)
    image = (clean.astype(np.float32) * (1 - weight[:, :, None] / 255.0)).astype(np.uint8)
    style = TextAppearance((15, 15, 15))
    mask = prepare_erase_mask(image, box, style)
    assert mask is not None
    mask.apply(image, style, clean_reference=None)
    visible_glyph = weight >= 25
    assert np.abs(clean[visible_glyph].astype(float) - image[visible_glyph]).mean() < 2.5
    assert np.array_equal(image[weight == 0], clean[weight == 0])


def test_bilingual_pair_leak_drops_both_tracks_at_track_level() -> None:
    """生产截图实证: 逐帧配对漏配时日文对白行整轨被替换; 且 japan OCR 会把
    假名读丢(「ん?掲示板?」→「聰?掲示板?」), mate 不能依赖假名检测。轨级
    兜底以纯汉字对白轨为锚, 时间并存的任何对白轨成对移除, 源画面保留。"""
    builder = TrackBuilder(image_width=960, image_height=540, fps=24)
    for index in range(0, 20):
        builder.push(index, [
            row("嗯? 揭示板?", y=502),
            row("聰?掲示板?", y=470),
        ])
    result = builder.finish()
    assert [track.kind for track in result if track.kind == "dialogue"] == []


def test_dialogue_band_rows_are_protected_wholesale() -> None:
    """对白带=字幕的家: 无论单语/双语/读法如何抖动, 带内行状文本一律保护
    (生肉对白交给 AI 字幕软字幕, 画面替换不再碰对白带)。"""
    from ab_monitor.hardsub.tracking import mark_protected_subtitles

    observations = [row("ん？掲示板か？", y=502), row("嗯? 揭示板?", y=470)]
    kept = mark_protected_subtitles(observations, image_height=540, language="japan")
    assert all(entry.protected for entry in kept)
    # 顶部横带(caption)不在底部对白带保护范围, 仍按原配对规则
    top = row("掲示板?", y=40)
    kept_top = mark_protected_subtitles([top], image_height=540, language="japan")
    assert not kept_top[0].protected


def test_short_kana_row_is_kept_via_protected_lane() -> None:
    """短日文行(宽高比不过形状测试)与受保护的中文行同屏时, 应经双语车道
    保留源画面——生产帧 300 实证「うん?」整行被擦绘。"""
    builder = TrackBuilder(image_width=1920, image_height=1080, fps=24)
    for index in range(293, 318):
        cn = Observation(TextBox(np.array([[660, 970], [1260, 970], [1260, 1030], [660, 1030]], float), 0.9),
                         "嗯? 揭示板?", 0.9)
        jp = Observation(TextBox(np.array([[880, 1035], [1040, 1035], [1040, 1075], [880, 1075]], float), 0.8),
                         "うん?", 0.8)
        from ab_monitor.hardsub.tracking import mark_protected_subtitles
        marked = mark_protected_subtitles([cn, jp], image_height=1080, language="japan")
        builder.push(index, marked)
    result = builder.finish()
    assert [t.text for t in result if t.reference_box.center[1] / 1080 >= 0.9] == []

"""Small page images must download bounded derivatives, retaining original/auth."""

from __future__ import annotations

import io

from image_parity_scenarios import API_URL, ApiKit
from PIL import Image


def picture(size=(1200, 1800), mode="RGB", color="navy", format="PNG", **options):
    with Image.new(mode, size, color) as image:
        body = io.BytesIO()
        image.save(body, format, **options)
        return body.getvalue()


def test_real_image_route_resizes_cached_portrait_and_keeps_original(tmp_path):
    kit = ApiKit(tmp_path)
    original = picture()
    kit.seed_cache("bangumi", API_URL, original, "image/png")
    try:
        with kit.owner_client() as owner:
            thumbnail = owner.get("/api/v1/media/image", params={"purpose": "bangumi", "url": API_URL, "size": 192})
            assert thumbnail.status_code == 200
            with Image.open(io.BytesIO(thumbnail.content)) as image:
                assert image.size == (128, 192), "42px avatar must not download the original 1200x1800 file"
                assert image.format == "WEBP"
            assert len(thumbnail.content) < len(original)
            assert thumbnail.headers["cache-control"] == "private, max-age=86400"
            assert thumbnail.headers["x-content-type-options"] == "nosniff"
            full = owner.get("/api/v1/media/image", params={"purpose": "bangumi", "url": API_URL})
            assert full.content == original
            assert full.headers["content-type"] == "image/png"
            owner.cookies.clear()
            denied = owner.get("/api/v1/media/image", params={"purpose": "bangumi", "url": API_URL, "size": 192})
            assert denied.status_code == 401
        assert kit.fetch_calls == [], "derivative must reuse cached source, never refetch it"
    finally:
        kit.restore()


def test_invalid_derivative_size_is_rejected_after_auth_without_fetch(tmp_path):
    kit = ApiKit(tmp_path)
    try:
        with kit.owner_client() as owner:
            response = owner.get("/api/v1/media/image", params={"purpose": "bangumi", "url": API_URL, "size": 0})
            assert response.status_code == 422
            owner.cookies.clear()
            denied = owner.get("/api/v1/media/image", params={"purpose": "evil", "url": API_URL, "size": 0})
            assert denied.status_code == 401
        assert not kit.fetch_calls
    finally:
        kit.restore()


def test_direct_service_rejects_non_integer_size_without_fetch(tmp_path):
    import pytest
    from ab_monitor.images import ImageParamError
    from test_images_domain import FEATURE_URL, ServiceKit

    kit = ServiceKit(tmp_path)
    for size in [True, 192.0, "192", -1, 400]:
        with pytest.raises(ImageParamError):
            kit.service.feature_image(FEATURE_URL, "bangumi", size=size)
    assert not kit.fetch_calls


def test_derivative_cache_survives_new_service_and_source_replacement(tmp_path, monkeypatch):
    from ab_monitor.images import service as module
    from test_images_domain import FEATURE_URL, ServiceKit

    first = ServiceKit(tmp_path)
    original = picture(color="navy")
    first.fetch_script = [(FEATURE_URL, "image/png", original)]
    small = first.service.feature_image(FEATURE_URL, "bangumi", size=192)
    data, _ = first.service.feature_cache_paths("bangumi", FEATURE_URL)
    assert data.read_bytes() == original
    again = ServiceKit(tmp_path)
    convert = module.web_thumbnail

    def forbidden(*args):
        raise AssertionError("a persisted derivative must not decode again")

    monkeypatch.setattr(module, "web_thumbnail", forbidden)
    assert again.service.feature_image(FEATURE_URL, "bangumi", size=192).content == small.content
    assert not again.fetch_calls
    monkeypatch.setattr(module, "web_thumbnail", convert)
    replacement = picture(color="red")
    data.write_bytes(replacement)
    newer = again.service.feature_image(FEATURE_URL, "bangumi", size=192)
    assert newer.content != small.content
    with Image.open(io.BytesIO(newer.content)) as image:
        red, green, blue = image.convert("RGB").getpixel((64, 96))
        assert red > 200 and green < 30 and blue < 30
    assert data.read_bytes() == replacement


def test_transparency_and_exif_orientation_remain_visible():
    from ab_monitor.images.variants import web_thumbnail

    source = picture(mode="RGBA", color=(250, 0, 0, 80))
    value = web_thumbnail(source, 192, lambda: None)
    assert value is not None
    with Image.open(io.BytesIO(value)) as image:
        assert image.size == (128, 192)
        assert image.convert("RGBA").getpixel((64, 96))[3] == 80
    exif = Image.Exif()
    exif[274] = 6
    source = picture(format="JPEG", exif=exif)
    value = web_thumbnail(source, 192, lambda: None)
    assert value is not None
    with Image.open(io.BytesIO(value)) as image:
        assert image.size == (192, 128), "portrait stored sideways must be rotated upright before publishing"


def test_animated_small_and_unrecognized_inputs_are_never_flattened_or_enlarged():
    from ab_monitor.images.variants import web_thumbnail

    first = Image.new("RGB", (300, 450), "red")
    last = Image.new("RGB", (300, 450), "blue")
    body = io.BytesIO()
    first.save(body, "GIF", save_all=True, append_images=[last], duration=100, loop=0)
    first.close()
    last.close()
    original = body.getvalue()
    assert web_thumbnail(original, 192, lambda: None) is None
    assert web_thumbnail(picture(size=(48, 72)), 192, lambda: None) is None
    assert web_thumbnail(b"not an image", 192, lambda: None) is None
    with Image.open(io.BytesIO(original)) as image:
        assert image.n_frames == 2


def test_header_pixel_bound_precedes_loading_pixels(monkeypatch):
    import struct
    import zlib

    from ab_monitor.images.variants import web_thumbnail

    value = bytearray(picture(size=(32, 32)))
    value[16:24] = struct.pack(">II", 16000, 3000)
    value[29:33] = struct.pack(">I", zlib.crc32(value[12:29]))

    def forbidden(*args):
        raise AssertionError("oversized header must be rejected before decoding pixels")

    monkeypatch.setattr(Image.Image, "load", forbidden)
    assert web_thumbnail(bytes(value), 192, lambda: None) is None


def test_write_failure_still_serves_thumbnail_and_does_not_modify_source(tmp_path):
    from test_images_domain import FEATURE_URL, ServiceKit

    kit = ServiceKit(tmp_path)
    original = picture()
    kit.fetch_script = [(FEATURE_URL, "image/png", original)]
    kit.service.feature_image(FEATURE_URL, "bangumi")
    data, _ = kit.service.feature_cache_paths("bangumi", FEATURE_URL)
    (data.parent / "variants-v1").write_text("blocked by existing path")
    small = kit.service.feature_image(FEATURE_URL, "bangumi", size=192)
    with Image.open(io.BytesIO(small.content)) as image:
        assert image.size == (128, 192)
    assert data.read_bytes() == original


def test_decode_slots_bound_concurrency_and_waiter_cancellation(monkeypatch):
    import threading

    from ab_monitor.images.variants import web_thumbnail

    source = picture()
    original_open = Image.open
    lock = threading.Lock()
    arrived, release, waiting, cancelled = (threading.Event() for _ in range(4))
    active = peak = 0
    results, failures = [], []

    class Opened:
        def __init__(self, *args, **kwargs):
            self.image = original_open(*args, **kwargs)

        def __enter__(self):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
                if active == 2:
                    arrived.set()
            assert release.wait(5)
            return self.image

        def __exit__(self, *args):
            nonlocal active
            self.image.close()
            with lock:
                active -= 1

    def owner():
        try:
            results.append(web_thumbnail(source, 192, lambda: None))
        except BaseException as error:
            failures.append(error)

    def check():
        waiting.set()
        if cancelled.is_set():
            raise InterruptedError("cancelled waiter")

    def waiter():
        try:
            web_thumbnail(source, 192, check)
        except BaseException as error:
            failures.append(error)

    monkeypatch.setattr(Image, "open", Opened)
    owners = [threading.Thread(target=owner) for _ in range(2)]
    third = threading.Thread(target=waiter)
    try:
        for thread in owners:
            thread.start()
        assert arrived.wait(3)
        third.start()
        assert waiting.wait(2)
        cancelled.set()
        third.join(2)
        assert not third.is_alive()
        assert peak == active == 2
        assert len(failures) == 1 and isinstance(failures[0], InterruptedError)
    finally:
        release.set()
        for thread in owners:
            thread.join(5)
        if third.ident is not None:
            third.join(5)
    assert len(results) == 2 and all(results) and active == 0
    assert len(failures) == 1
    monkeypatch.setattr(Image, "open", original_open)
    for result in results:
        with Image.open(io.BytesIO(result)) as image:
            assert image.size == (128, 192)


def test_cancelled_variant_owner_does_not_fail_independent_waiter(tmp_path, monkeypatch):
    import threading

    from ab_monitor.images import FeatureImage
    from ab_monitor.images import service as module
    from test_images_domain import FEATURE_URL, ServiceKit

    kit = ServiceKit(tmp_path)
    original = picture()
    kit.fetch_script = [(FEATURE_URL, 'image/png', original)]
    kit.service.feature_image(FEATURE_URL, 'bangumi')
    entered, release, waiter_waiting = (threading.Event() for _ in range(3))
    errors, values = [], []
    def interrupted(*args):
        entered.set()
        assert release.wait(5)
        raise InterruptedError('cancelled owner')
    monkeypatch.setattr(module, 'web_thumbnail', interrupted)
    def owner():
        try:
            kit.service.feature_image(FEATURE_URL, 'bangumi', size=192)
        except BaseException as error:
            errors.append(error)
    def waiter():
        values.append(kit.service.feature_image(FEATURE_URL, 'bangumi', size=192))
    first = threading.Thread(target=owner)
    second = threading.Thread(target=waiter)
    try:
        first.start()
        assert entered.wait(3)
        flight = next(iter(kit.service._flights.values()))
        original_wait = flight.event.wait
        def notified_wait(timeout=None):
            waiter_waiting.set()
            return original_wait(timeout)
        monkeypatch.setattr(flight.event, 'wait', notified_wait)
        second.start()
        assert waiter_waiting.wait(3)
    finally:
        release.set()
        first.join(5)
        if second.ident is not None:
            second.join(5)
    assert len(errors) == 1 and isinstance(errors[0], InterruptedError)
    assert len(values) == 1 and isinstance(values[0], FeatureImage)
    assert values[0].content == original

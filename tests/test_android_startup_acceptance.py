"""Synthetic inputs exercise rejection rules; they are never playback evidence."""

import copy
import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "android_startup_acceptance", Path(__file__).parents[1] / "tools/android_startup_acceptance.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class StartupEvidenceTest(unittest.TestCase):
    def fixture(self):
        base = {"session": 1, "prepare_id": 1, "bangumi_id": 123, "episode": 1.0, "file": 0}

        def event(stage, ms, **details):
            return dict(base, stage=stage, elapsed_ms=ms, **details)

        events = [
            event("click", 0),
            event(
                "prepare",
                500,
                source_start=600.0,
                resume_seconds=605.0,
                origin="http://production.test:7894",
                subtitle_expected=True,
                hls=True,
            ),
            event("first_frame", 2000),
            event("subtitle_loaded", 2200),
            event("subtitle_cues", 2250),
            event("danmaku_draw_ready", 2100, comment_count=123),
            event("danmaku_text_draw", 2150),
        ]
        events += [
            event(
                "position",
                ms,
                local_seconds=5.0 + (ms - 2000) / 1000,
                playing=True,
                buffering=False,
                rate=1.0,
                rendered_frames=(ms - 2000) // 40 + 1,
                rendered_audio_buffers=(ms - 2000) // 20 + 1,
                dropped_frames=0,
            )
            for ms in range(2000, 33001, 250)
        ]
        cold = {
            "origin": "http://production.test:7894",
            "bangumi_id": 123,
            "episode": 1.0,
            "file": 0,
            "derived_caches": {key: "cold" for key in module.CACHE_KINDS},
        }
        return events, cold

    def test_all_metrics_with_cold_manifest_can_pass_gate_but_never_auto_accept(self):
        events, cold = self.fixture()
        result = module.evaluate(events, cold, expected_resume=605.0)
        self.assertTrue(result["metrics_passed"], result)
        self.assertEqual("requires_production_evidence_review", result["acceptance"])

    def test_reject_missing_cache_kind_unknown_or_warm(self):
        for change in ("unknown", "warm", None):
            events, cold = self.fixture()
            if change is None:
                del cold["derived_caches"]["subtitle_vtt"]
            else:
                cold["derived_caches"]["subtitle_vtt"] = change
            self.assertFalse(module.evaluate(events, cold, 605.0)["metrics_passed"])

    def test_reject_unobserved_or_warm_raw_inspection_handoff(self):
        # A missing SQLite metadata row does not prove the process-local raw
        # probe result is cold; both consumers can reuse that 30-second result.
        for state in (None, "unknown", "warm", "not_applicable"):
            events, cold = self.fixture()
            if state is None:
                cold["derived_caches"].pop("playback_inspection", None)
            else:
                cold["derived_caches"]["playback_inspection"] = state
            result = module.evaluate(events, cold, 605.0)
            self.assertFalse(result["metrics_passed"], state)
            self.assertTrue(any("cache playback_inspection" in failure for failure in result["failures"]), result)

    def test_reject_slow_complete_start_missing_subtitle_or_danmaku(self):
        for stage in ("subtitle_loaded", "subtitle_cues", "danmaku_draw_ready", "danmaku_text_draw", "first_frame"):
            for missing in (True, False):
                events, cold = self.fixture()
                if missing:
                    events = [e for e in events if e["stage"] != stage]
                else:
                    next(e for e in events if e["stage"] == stage)["elapsed_ms"] = 3501
                self.assertFalse(module.evaluate(events, cold, 605.0)["metrics_passed"])

    def test_reject_wrong_resume_origin_or_episode(self):
        for field, value in (("origin", "http://localhost:7894"), ("resume_seconds", 0.0), ("bangumi_id", 999)):
            events, cold = self.fixture()
            next(e for e in events if e["stage"] == "prepare")[field] = value
            self.assertFalse(module.evaluate(events, cold, 605.0)["metrics_passed"])

    def test_reject_static_frame_stall_render_counter_freeze_or_short_observation(self):
        for failure in ("time", "render", "audio", "buffer", "short", "gaps"):
            events, cold = self.fixture()
            for e in events:
                if e["stage"] != "position":
                    continue
                if failure == "time":
                    e["local_seconds"] = 5.0
                if failure == "render":
                    e["rendered_frames"] = 1
                if failure == "audio":
                    e["rendered_audio_buffers"] = 1
                if failure == "buffer" and e["elapsed_ms"] > 5000:
                    e["buffering"] = True
            if failure == "short":
                events = [e for e in events if e["elapsed_ms"] < 30000]
            if failure == "gaps":
                events = [e for e in events if not 10000 <= e["elapsed_ms"] <= 12000]
            self.assertFalse(module.evaluate(events, cold, 605.0)["metrics_passed"], failure)

    def test_reject_reprepare_and_no_subtitle_source(self):
        events, cold = self.fixture()
        events.append(dict(events[1], elapsed_ms=10000, prepare_id=2))
        self.assertFalse(module.evaluate(events, cold, 605.0)["metrics_passed"])
        events, cold = self.fixture()
        events[1]["subtitle_expected"] = False
        self.assertFalse(module.evaluate(events, cold, 605.0)["metrics_passed"])

    def test_reject_nonfinite_or_delayed_actual_playback(self):
        for field in ("local_seconds", "rate", "rendered_frames", "rendered_audio_buffers"):
            events, cold = self.fixture()
            next(e for e in events if e["stage"] == "position")[field] = float("nan")
            self.assertFalse(module.evaluate(events, cold, 605.0)["metrics_passed"], field)
        events, cold = self.fixture()
        events = [e for e in events if e["stage"] != "position" or e["elapsed_ms"] > 3500]
        self.assertFalse(module.evaluate(events, cold, 605.0)["metrics_passed"])

    def test_reject_missing_ids_nonfinite_resume_and_impossible_load_order(self):
        for mutation in ("ids", "resume", "subtitle_order", "danmaku_order", "booleans"):
            events, cold = self.fixture()
            if mutation == "ids":
                for event in events:
                    event.pop("session", None)
                    event.pop("prepare_id", None)
            elif mutation == "resume":
                events[1]["resume_seconds"] = float("nan")
            elif mutation == "subtitle_order":
                next(e for e in events if e["stage"] == "subtitle_loaded")["elapsed_ms"] = 1
            elif mutation == "danmaku_order":
                next(e for e in events if e["stage"] == "danmaku_draw_ready")["elapsed_ms"] = 1
            else:
                next(e for e in events if e["stage"] == "position")["playing"] = "false"
            self.assertFalse(module.evaluate(events, cold, 605.0)["metrics_passed"], mutation)

    def test_reject_duplicate_click_malformed_or_out_of_order(self):
        events, cold = self.fixture()
        events.append(copy.copy(events[0]))
        self.assertFalse(module.evaluate(events, cold, 605.0)["metrics_passed"])

    def test_initial_buffer_counts_in_budget_but_not_continuous_observation(self):
        events, cold = self.fixture()
        last = events[-1]
        events.extend(dict(last, elapsed_ms=last["elapsed_ms"] + 250 * i,
                           rendered_frames=last["rendered_frames"] + 6 * i,
                           rendered_audio_buffers=last["rendered_audio_buffers"] + 12 * i)
                      for i in range(1, 9))
        for event in events:
            if event["stage"] == "position":
                event["local_seconds"] = 5 + max(0, event["elapsed_ms"] - 3250) / 1000
                if event["elapsed_ms"] < 3250:
                    event.update(playing=False, buffering=True)
        result = module.evaluate(events, cold, 605.0)
        self.assertTrue(result["metrics_passed"], result)
        self.assertEqual(3250, result["complete_start_ms"])

    def test_reject_aggregate_clock_drift_and_touch_delay(self):
        events, cold = self.fixture()
        for event in events:
            if event["stage"] == "position":
                event["local_seconds"] = 5 + (event["elapsed_ms"] - 2000) / 1000 * 0.75
        self.assertFalse(module.evaluate(events, cold, 605.0)["metrics_passed"])
        events, cold = self.fixture()
        self.assertFalse(module.evaluate(events, cold, 605.0, touch_delay_ms=1600)["metrics_passed"])
        events, cold = self.fixture()
        events[3]["elapsed_ms"] = -1
        self.assertFalse(module.evaluate(events, cold, 605.0)["metrics_passed"])


if __name__ == "__main__":
    unittest.main()

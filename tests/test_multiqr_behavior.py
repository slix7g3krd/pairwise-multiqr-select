"""六项修复的行为级用例（不依赖外部自检脚本，可单独运行）。

运行：
    python3 -m pytest tests/test_multiqr_behavior.py -q
"""

import json

import pytest

import mobile.multiqr as mqr


def test_fix_slugs_order_matches_prompt():
    assert mqr.FIX_SLUGS == [
        "mqr_multi_return",
        "mqr_position_map",
        "mqr_selected_jump",
        "mqr_result_replace",
        "mqr_corner_box",
        "mqr_session_isolate",
    ]
    assert mqr.ENTRY_POINTS == mqr.FIX_SLUGS + [
        "load_multiqr", "build_multiqr", "render_multiqr", "validate_multiqr",
        "metrics_multiqr", "audit_multiqr", "fallback_multiqr",
        "determinism_multiqr", "replay_multiqr",
    ]


def test_source_has_no_stubs():
    source = open("mobile/multiqr.py", encoding="utf-8").read()
    assert "NotImplementedError" not in source
    assert "TODO" not in source


@pytest.mark.parametrize("name", mqr.ENTRY_POINTS)
def test_entry_returns_safe_json(name):
    result = getattr(mqr, name)(1)
    assert isinstance(result, dict) and result.get("ok") is True
    json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize("name", mqr.ENTRY_POINTS)
@pytest.mark.parametrize("payload", [None, object(), "weird", [1, 2],
                                     {"x": [None, object()]}, True, 3.5])
def test_entry_tolerates_garbage(name, payload):
    result = getattr(mqr, name)(payload)
    assert isinstance(result, dict) and result.get("ok") is True
    json.dumps(result, ensure_ascii=False)


def test_multi_return_returns_all_codes():
    report = mqr.mqr_multi_return(1)
    assert report["fix_verified"] is True
    assert report["detected_count"] == 3
    assert report["ids"] == ["qr-left", "qr-center", "qr-right"]
    assert report["legacy_count"] == 1 and report["legacy_ids"] == ["qr-center"]
    assert all(row["corner_count"] == 4 for row in report["decode_rows"])


def test_position_map_hits_tapped_code():
    report = mqr.mqr_position_map(1)
    assert report["fix_verified"] is True
    assert report["position_order_ids"] == ["qr-left", "qr-center", "qr-right"]
    assert report["confidence_order_ids"] != report["position_order_ids"]
    assert all(b["match"] for b in report["fixed_bindings"])
    assert report["legacy_mismatch_count"] == 3
    complaint = report["reproduced_complaint"]["tap_left_position"]
    assert complaint["fixed_id"] == "qr-left"
    assert complaint["legacy_index_bound_id"] == "qr-center"


def test_position_map_uses_polygon_not_axis_box():
    codes = mqr.MultiQrDetector().detect(mqr.FRAME_1)
    pmap = mqr.PositionMap(codes)
    assert pmap.map_point(960, 450)["id"] == "qr-right"
    right = next(c for c in codes if c.id == "qr-right")
    assert mqr.point_in_polygon(800, 300, right.corners) is False


def test_selected_jump_uses_selection():
    report = mqr.mqr_selected_jump(1)
    assert report["fix_verified"] is True
    assert report["all_selections_own_content"] is True
    headline = report["headline"]
    assert headline["fixed"]["content"] == "LEFT-1001"
    assert headline["legacy"]["content"] == "CENTER-2002"
    assert all(j["legacy_navigated_id"] == "qr-center"
               for j in report["legacy_jumps"])


def test_result_replace_discards_stale_frame():
    report = mqr.mqr_result_replace(1)
    assert report["fix_verified"] is True
    assert report["after_first"]["ids"] == ["qr-left", "qr-center", "qr-right"]
    assert report["after_second"]["ids"] == ["qr-next-a", "qr-next-b"]
    assert report["stale_callback"]["accepted"] is False
    assert report["stale_callback"]["reason"] == "stale-frame"
    assert report["ids_after_stale"] == ["qr-next-a", "qr-next-b"]
    assert report["legacy"]["count"] == 5
    assert report["legacy"]["mixed_old_new"] is True


def test_corner_box_follows_rotation():
    report = mqr.mqr_corner_box(1)
    assert report["fix_verified"] is True
    assert report["tilt_degrees"] == 30.0
    overlay = report["fixed_overlay"]
    assert overlay["kind"] == "quadrilateral"
    assert overlay["corner_count"] == 4
    assert overlay["points"] == report["corners"]
    assert report["legacy_overlay"]["kind"] == "axis-rect"
    assert report["legacy_overlay"]["angle_deg"] == 0.0
    assert abs(report["legacy_extra_area_ratio"] - 0.8660254038) < 1e-6
    assert all(s["area_preserved"] for s in report["sweep"])


def test_session_isolate_keeps_other_sessions():
    report = mqr.mqr_session_isolate(1)
    assert report["fix_verified"] is True
    assert report["isolation_violations"] == []
    assert report["a_after_reset"]["count"] == 0
    assert report["b_after_a_reset"]["ids"] == ["qr-next-a", "qr-next-b"]
    legacy = report["legacy_shared"]
    assert legacy["count"] == 6
    assert legacy["cross_session_leaks_for_sess_a"] == ["qr-next-a", "qr-next-b"]


def test_lifecycle_summaries():
    build = mqr.build_multiqr(1)
    assert build["all_requirements_met"] is True
    assert build["summary"]["requirements_met"] == 6
    assert build["summary"]["canonical_events"] == 18

    render = mqr.render_multiqr(1)
    assert render["frame_count"] == 12
    assert render["axis_rect_overlays"] == 0
    assert render["svg"].count("<polygon") == 3

    validate = mqr.validate_multiqr(1)
    assert validate["checks_passed"] == validate["checks_total"] == 9
    assert validate["bad_config_rejected"] is True
    assert all(p["rejected"] for p in validate["bad_probes"])

    audit = mqr.audit_multiqr(1)
    assert audit["ok"] is True and audit["stage_count"] == 8
    assert audit["violations"] == []

    replay = mqr.replay_multiqr(1)
    assert replay["canonical"] is True and replay["events"] == 18
    assert replay["all_requirements_met"] is True
    assert replay["counters"]["stale_rejected"] == 1


def test_metrics_counters():
    metrics = mqr.metrics_multiqr(1)
    counters = metrics["counters"]
    assert metrics["requirements_met"] == 6
    assert counters["multi_return_detected"] == 3
    assert counters["jumps_navigating_own_content"] == 4
    assert counters["tilt_demo_degrees"] == 30.0
    assert counters["session_isolation_violations"] == 0


def test_fallback_is_structured_and_safe():
    fallback = mqr.fallback_multiqr(1)
    assert fallback["all_safe"] is True and fallback["raised_probes"] == []
    error = mqr.fallback_multiqr({"error": "配置损坏"})
    assert error["structured_error"]["recoverable"] is True
    assert error["fallback_state"]["reset_button"]["action"] == "reset-multiqr"


def test_determinism_is_byte_stable():
    report = mqr.determinism_multiqr(1)
    assert report["deterministic"] is True
    assert report["hashes"][0] == report["hashes"][1]
    assert len(report["hash"]) == 64

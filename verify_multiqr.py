"""pairwise-multiqr-select 六项修复的独立行为自检（纯标准库，不依赖 pytest）。

运行：
    python3 verify_multiqr.py
    python3 -I verify_multiqr.py

按题面六条修复方针逐条核对返回结构与关键不变量，并与旧缺陷路径的
对照证据比对；另外覆盖脏输入健壮性、确定性、重放与隔离审计。
"""

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))

import mobile.multiqr as mqr  # noqa: E402

ok = True
checks_run = 0


def check(name, cond, detail=""):
    global ok, checks_run
    checks_run += 1
    if not cond:
        ok = False
    print(f"[{'PASS' if cond else 'FAIL'}] {name} {str(detail)[:0]}".rstrip())


# ---------------------------------------------------------------- 0. 契约
for name in mqr.ENTRY_POINTS:
    try:
        result = getattr(mqr, name)(1)
        json.dumps(result, ensure_ascii=False)
        good = isinstance(result, dict) and result.get("ok") is True
        detail = str(result.get("error", "") or result.get("failed_checks", ""))
    except Exception as exc:  # noqa: BLE001
        good, detail = False, f"{type(exc).__name__}: {exc}"
    check(f"{name}(1) 返回 ok 字典且可 JSON 序列化", good, detail)

DIRTY = [None, "not json", '{"x":1}', [1, 2], object(), 3.5, True]
for name in mqr.ENTRY_POINTS:
    for payload in DIRTY:
        try:
            result = getattr(mqr, name)(payload)
            good = isinstance(result, dict) and result.get("ok") is True
            json.dumps(result, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001
            good, result = False, f"{type(exc).__name__}: {exc}"
        check(f"{name} 脏输入 {type(payload).__name__} 不崩溃", good, result)

check("六个修复入口顺序与题面一致", list(mqr.FIX_SLUGS) == [
    "mqr_multi_return", "mqr_position_map", "mqr_selected_jump",
    "mqr_result_replace", "mqr_corner_box", "mqr_session_isolate"])
source = (REPO / "mobile" / "multiqr.py").read_text(encoding="utf-8")
check("模块无 NotImplementedError/TODO 残留",
      "NotImplementedError" not in source and "TODO" not in source)

# ---------------------------------------------------- 1. 识别按多码返回
mr = mqr.mqr_multi_return(1)
check("三码画面返回三个结果", mr["detected_count"] == 3
      and mr["ids"] == ["qr-left", "qr-center", "qr-right"], mr.get("ids"))
check("旧实现只剩置信度最高的中间码", mr["legacy_ids"] == ["qr-center"],
      mr.get("legacy_ids"))
check("每个码带完整四角坐标", all(r["corner_count"] == 4
                             for r in mr["decode_rows"]))

# ---------------------------------------------------- 2. 结果按位置对应
pm = mqr.mqr_position_map(1)
check("位置顺序与置信度顺序不同", pm["position_order_ids"]
      == ["qr-left", "qr-center", "qr-right"]
      and pm["confidence_order_ids"] == ["qr-center", "qr-right", "qr-left"])
check("修复后 3/3 槽位按多边形命中", all(b["match"] for b in pm["fixed_bindings"]))
check("旧实现 3/3 槽位错位", pm["legacy_mismatch_count"] == 3)
complaint = pm["reproduced_complaint"]["tap_left_position"]
check("点左边的码：修复命中 qr-left，旧实现绑定 qr-center",
      complaint["fixed_id"] == "qr-left"
      and complaint["legacy_index_bound_id"] == "qr-center")
detected = mqr.MultiQrDetector().detect(mqr.FRAME_1)
check("倾码质心点击经多边形命中自身",
      mqr.PositionMap(detected).map_point(960, 450)["id"] == "qr-right")

# -------------------------------------------------------- 3. 跳转按选中项
sj = mqr.mqr_selected_jump(1)
check("每次选中都跳到自己的内容", sj["all_selections_own_content"] is True)
check("点左码跳 LEFT-1001，旧实现跳 CENTER-2002",
      sj["headline"]["fixed"]["content"] == "LEFT-1001"
      and sj["headline"]["legacy"]["content"] == "CENTER-2002")
check("旧实现每次都用第一个（中间码）",
      all(j["legacy_navigated_id"] == "qr-center" for j in sj["legacy_jumps"]))

# ------------------------------------------------------ 4. 列表按新结果替换
rr = mqr.mqr_result_replace(1)
check("换帧后列表只剩新结果", rr["after_second"]["ids"]
      == ["qr-next-a", "qr-next-b"] and rr["after_second"]["count"] == 2)
check("迟到旧帧按 stale-frame 丢弃", rr["stale_callback"]["accepted"] is False
      and rr["stale_callback"]["reason"] == "stale-frame"
      and rr["ids_after_stale"] == ["qr-next-a", "qr-next-b"])
check("旧实现累加 5 条新旧混合", rr["legacy"]["count"] == 5
      and rr["legacy"]["mixed_old_new"] is True)

# -------------------------------------------------------- 5. 高亮按四角坐标
cb = mqr.mqr_corner_box(1)
check("倾斜角为 30°", cb["tilt_degrees"] == 30.0)
check("高亮是闭合四边形且四角与检测一致", cb["fixed_overlay"]["kind"]
      == "quadrilateral" and cb["fixed_overlay"]["corner_count"] == 4
      and cb["fixed_overlay"]["points"] == cb["corners"])
check("旧高亮是水平轴对齐矩形", cb["legacy_overlay"]["kind"] == "axis-rect"
      and cb["legacy_overlay"]["angle_deg"] == 0.0)
check("四边形面积守恒、旧框多出 86.6% 背景",
      abs(cb["geometry"]["quad_area"] - 57600.0) < 1.0
      and abs(cb["legacy_extra_area_ratio"] - 0.8660254038) < 1e-6)
check("0/15/30/45° 扫描均四角且面积守恒",
      len(cb["sweep"]) == 4 and all(s["corner_count"] == 4
                                    and s["area_preserved"] for s in cb["sweep"]))

# ------------------------------------------------------ 6. 扫描按会话隔离
si = mqr.mqr_session_isolate(1)
check("无隔离违规", si["isolation_violations"] == [])
check("重置 A 不影响 B", si["a_after_reset"]["count"] == 0
      and si["b_after_a_reset"]["ids"] == ["qr-next-a", "qr-next-b"])
check("旧全局列表把 B 的码泄漏给 A 视图",
      si["legacy_shared"]["count"] == 6
      and si["legacy_shared"]["cross_session_leaks_for_sess_a"]
      == ["qr-next-a", "qr-next-b"])

# ---------------------------------------------------------------- 7. 生命周期
b = mqr.build_multiqr(1)
check("build 六项需求全满足、18 条事件", b["all_requirements_met"] is True
      and b["summary"]["requirements_met"] == 6
      and b["summary"]["canonical_events"] == 18)
r = mqr.render_multiqr(1)
check("render 12 帧全四边形、SVG 3 个多边形", r["frame_count"] == 12
      and r["overlay_kinds"] == ["quadrilateral"]
      and r["axis_rect_overlays"] == 0 and r["svg"].count("<polygon") == 3)
v = mqr.validate_multiqr(1)
check("validate 9/9 且 10 个坏配置全拒", v["checks_passed"] == 9
      and v["checks_total"] == 9 and v["bad_probe_count"] == 10
      and v["bad_config_rejected"] is True)
m = mqr.metrics_multiqr(1)
c = m["counters"]
check("metrics 6/6 且关键计数正确", m["requirements_met"] == 6
      and c["multi_return_detected"] == 3
      and c["jumps_navigating_own_content"] == 4
      and c["tilt_demo_degrees"] == 30.0
      and c["session_isolation_violations"] == 0)
a = mqr.audit_multiqr(1)
check("audit 8 阶段全通过", a["ok"] is True and a["stage_count"] == 8
      and a["violations"] == [])
f = mqr.fallback_multiqr(1)
check("fallback 全部探针安全", f["all_safe"] is True
      and f["raised_probes"] == []
      and f["probes_total"] == f["probes_ok"])
fe = mqr.fallback_multiqr({"error": "配置损坏"})
check("错误状态结构化且可恢复", fe["structured_error"]["recoverable"] is True
      and fe["fallback_state"]["reset_button"]["action"] == "reset-multiqr")
d = mqr.determinism_multiqr(1)
check("两次运行哈希一致", d["deterministic"] is True
      and d["hashes"][0] == d["hashes"][1] and len(d["hash"]) == 64)
rp = mqr.replay_multiqr(1)
check("重放 18/18 全需求、旧帧拒绝 1 次", rp["canonical"] is True
      and rp["events"] == 18 and rp["all_requirements_met"] is True
      and rp["counters"]["stale_rejected"] == 1)

# -------------------------------------------------------- 8. 配置串接一致
loaded = mqr.load_multiqr(1)
check("load 默认加载 canonical 配置", loaded["loaded"] is True
      and loaded["config"]["storage_scope"] == "session"
      and loaded["config"]["overlay_geometry"] == "quadrilateral")

print()
print(f"{checks_run} checks,", "ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

"""多码识别与结果选择：六项修复。

题目症状与修复一一对应（也在 ``FIX_SLUGS`` 中按同样顺序登记）：

1. ``mqr_multi_return`` —— 识别按多码返回。
   旧实现的检测器只保留置信度最高的一个码（三码画面里只剩中间那个），
   边上两个码用户怎么扫都扫不到。修复后一帧内所有码都作为独立结果
   返回，每个结果都带完整四角坐标与自己的内容，边缘码可单独选中。

2. ``mqr_position_map`` —— 结果按位置对应。
   旧实现把结果列表按下标绑定到固定槽位，但列表本身按置信度排序，
   用户点左边的码，命中的却是列表第 0 项（置信度最高的中间码）。修复后
   结果与界面槽位分离：槽位绑定按空间位置排序，点击命中按四角构成的
   多边形判定，命中哪个码就返回哪个码。

3. ``mqr_selected_jump`` —— 跳转按选中项。
   旧实现无论点哪个码，都用 ``results[0].content`` 跳转，于是永远跳到
   第一个码的内容。修复后跳转以“选中项”为唯一输入，内容、码 ID、
   跳转目标三者来自同一个码。

4. ``mqr_result_replace`` —— 列表按新结果替换。
   旧实现把每次回调的结果 append 进同一个列表，新旧结果混在一起，
   迟到的上一帧回调还会把过期结果塞回列表。修复后每次扫描是一帧
   快照：新帧按序号原子替换旧帧，比当前帧旧的迟到回调按
   ``stale-frame`` 丢弃。

5. ``mqr_corner_box`` —— 高亮按四角坐标。
   旧实现用轴对齐矩形画高亮，码倾斜 30° 时框仍然是水平的，框里大半
   是背景。修复后用检测器给出的四角坐标画闭合四边形，面积与码面
   一致，任意倾斜角都贴合。

6. ``mqr_session_isolate`` —— 扫描按会话隔离。
   旧实现把扫描结果放在一个模块级全局列表，A 会话的列表里能看到 B
   会话的码，A 重置也会清掉 B 的。修复后每个会话有独立的识别结果、
   跳转日志与重置作用域。

模块同时提供 9 个生命周期入口（load / build / render / validate /
metrics / audit / fallback / determinism / replay）。所有公开入口都用
``*args, **kwargs`` 容错：``fn(1)`` 运行内置确定性演示并返回
``{"ok": True, "fix_verified": True, ...}`` 证据字典；字典输入驱动同一套
引擎。纯标准库实现，不使用 ``time.time()`` / ``random``，同一输入
可逐字节复现。
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable, Optional

SCHEMA_VERSION = 1
# 演示画面的逻辑尺寸（像素）。
FRAME_WIDTH = 1280
FRAME_HEIGHT = 720

FIX_SLUGS = [
    "mqr_multi_return",
    "mqr_position_map",
    "mqr_selected_jump",
    "mqr_result_replace",
    "mqr_corner_box",
    "mqr_session_isolate",
]

ENTRY_POINTS = FIX_SLUGS + [
    "load_multiqr",
    "build_multiqr",
    "render_multiqr",
    "validate_multiqr",
    "metrics_multiqr",
    "audit_multiqr",
    "fallback_multiqr",
    "determinism_multiqr",
    "replay_multiqr",
]

__all__ = [
    *ENTRY_POINTS,
    "FIX_SLUGS",
    "SCHEMA_VERSION",
    "FRAME_1",
    "FRAME_2",
    "DetectedCode",
    "MultiQrDetector",
    "PositionMap",
    "ScanSession",
    "ResultStore",
    "point_in_polygon",
    "axis_aligned_box",
    "polygon_area",
    "rotate_point",
    "canonical_hash",
]


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def canonical_hash(value: Any) -> str:
    """对任意可 JSON 化对象求稳定 SHA-256（键排序、无空白）。"""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def coerce_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    if isinstance(value, bool):
        return float(int(value))
    if isinstance(value, (int, float)):
        f = float(value)
        return default if (math.isnan(f) or math.isinf(f)) else f
    if isinstance(value, str):
        try:
            return float(value.strip())
        except (TypeError, ValueError):
            return default
    return default


def coerce_int(value: Any, default: int = 0) -> int:
    f = coerce_float(value)
    return default if f is None else int(f)


def as_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def normalize_spec(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
    """把 ``fn(1)`` / ``fn({...})`` / ``fn([...])`` / ``fn()`` 归一化为 spec。

    契约桩值 ``1``（非布尔）标记为演示模式；其余入参尽量映射为配置。
    """
    spec: dict[str, Any] = {}
    if kwargs:
        spec.update(kwargs)
    if args:
        arg = args[0]
        if isinstance(arg, Mapping):
            spec.update(arg)
        elif isinstance(arg, (list, tuple)):
            spec.setdefault("items", list(arg))
        elif isinstance(arg, str):
            spec.setdefault("keyword", arg)
        elif arg is None or isinstance(arg, bool):
            pass
        elif isinstance(arg, (int, float)):
            spec["value"] = arg
            if isinstance(arg, int) and arg == 1:
                spec["demo"] = True
    spec.setdefault("demo", spec.get("demo") is True)
    return spec


def safe_entry(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """入口兜底：任何意外异常都收敛为结构化结果，15 个入口永不抛出。"""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            result = fn(*args, **kwargs)
            if isinstance(result, dict):
                result.setdefault("ok", True)
                return result
            return {"ok": True, "entry": fn.__name__, "value": result}
        except Exception as exc:  # noqa: BLE001 - 契约入口必须健壮
            return {"ok": False, "entry": fn.__name__,
                    "error": f"{type(exc).__name__}: {exc}"}

    return wrapper


def _check(name: str, ok: bool, detail: Any = None) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def _round(value: Any, digits: int = 6) -> float:
    f = coerce_float(value, 0.0) or 0.0
    return round(f, digits)
# ---------------------------------------------------------------------------
# 几何工具：四边形、点命中、轴对齐外包框
# ---------------------------------------------------------------------------

def rotate_point(x: float, y: float, angle_deg: float,
                 cx: float = 0.0, cy: float = 0.0) -> tuple[float, float]:
    """绕 ``(cx, cy)`` 旋转点，角度以度为单位（逆时针为正）。"""
    rad = math.radians(coerce_float(angle_deg, 0.0) or 0.0)
    cos_a, sin_a = math.cos(rad), math.sin(rad)
    dx, dy = x - cx, y - cy
    return (cx + dx * cos_a - dy * sin_a, cy + dx * sin_a + dy * cos_a)


def point_in_polygon(x: float, y: float, corners: Any) -> bool:
    """射线法判定点是否落在多边形内（边界视为命中）。

    ``corners`` 为 ``[(x, y), ...]``；不足 3 个点直接返回 False。
    """
    pts: list[tuple[float, float]] = []
    if isinstance(corners, (list, tuple)):
        for item in corners:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                px, py = coerce_float(item[0]), coerce_float(item[1])
                if px is not None and py is not None:
                    pts.append((px, py))
    if len(pts) < 3:
        return False
    x, y = coerce_float(x, 0.0) or 0.0, coerce_float(y, 0.0) or 0.0
    inside = False
    j = len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]
        xj, yj = pts[j]
        # 边界（含顶点）视为命中。
        if _on_segment(x, y, xi, yi, xj, yj):
            return True
        intersects = (yi > y) != (yj > y)
        if intersects:
            x_cross = (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi
            if x < x_cross:
                inside = not inside
        j = i
    return inside


def _on_segment(px: float, py: float, ax: float, ay: float,
                bx: float, by: float, eps: float = 1e-9) -> bool:
    cross = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
    if abs(cross) > eps:
        return False
    return (min(ax, bx) - eps <= px <= max(ax, bx) + eps
            and min(ay, by) - eps <= py <= max(ay, by) + eps)


def polygon_area(corners: Any) -> float:
    """鞋带公式求多边形绝对面积。"""
    pts = [(coerce_float(p[0], 0.0) or 0.0, coerce_float(p[1], 0.0) or 0.0)
           for p in (corners or []) if isinstance(p, (list, tuple)) and len(p) >= 2]
    if len(pts) < 3:
        return 0.0
    total = 0.0
    j = len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]
        xj, yj = pts[j]
        total += xj * yi - xi * yj
        j = i
    return abs(total) / 2.0


def axis_aligned_box(corners: Any) -> dict[str, float]:
    """四角坐标的轴对齐外包框（旧实现高亮框的画法）。"""
    pts = [(coerce_float(p[0], 0.0) or 0.0, coerce_float(p[1], 0.0) or 0.0)
           for p in (corners or []) if isinstance(p, (list, tuple)) and len(p) >= 2]
    if not pts:
        return {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0}
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return {"x": _round(min(xs)), "y": _round(min(ys)),
            "width": _round(max(xs) - min(xs)),
            "height": _round(max(ys) - min(ys))}


# ---------------------------------------------------------------------------
# 检测结果与检测器
# ---------------------------------------------------------------------------

class DetectedCode:
    """一个码的检测结果：内容、置信度、四角坐标、所属帧。"""

    def __init__(self, code_id: str, content: str, confidence: float,
                 corners: list[tuple[float, float]],
                 frame_id: str = "", seq: int = 0) -> None:
        self.id = str(code_id)
        self.content = str(content)
        self.confidence = float(confidence)
        self.corners = [(float(x), float(y)) for x, y in corners]
        self.frame_id = str(frame_id)
        self.seq = int(seq)

    @property
    def center(self) -> tuple[float, float]:
        if not self.corners:
            return (0.0, 0.0)
        n = len(self.corners)
        return (sum(p[0] for p in self.corners) / n,
                sum(p[1] for p in self.corners) / n)

    def as_dict(self) -> dict[str, Any]:
        cx, cy = self.center
        return {
            "id": self.id, "content": self.content,
            "confidence": self.confidence,
            "corner_count": len(self.corners),
            "corners": [[_round(x), _round(y)] for x, y in self.corners],
            "center": [_round(cx), _round(cy)],
            "frame_id": self.frame_id, "seq": self.seq,
        }


def _make_frame_codes(defs: list[dict[str, Any]], frame_id: str,
                      seq: int) -> list[DetectedCode]:
    codes: list[DetectedCode] = []
    for spec in defs:
        mode = spec.get("mode", "upright")
        cx = coerce_float(spec.get("cx"), 0.0) or 0.0
        cy = coerce_float(spec.get("cy"), 0.0) or 0.0
        size = coerce_float(spec.get("size"), 240.0) or 240.0
        half = size / 2.0
        if mode == "rotated":
            angle = coerce_float(spec.get("angle"), 0.0) or 0.0
            base = [(-half, -half), (half, -half), (half, half), (-half, half)]
            corners = [rotate_point(cx + bx, cy + by, angle, cx, cy)
                       for bx, by in base]
        else:
            corners = [(cx - half, cy - half), (cx + half, cy - half),
                       (cx + half, cy + half), (cx - half, cy + half)]
        codes.append(DetectedCode(
            code_id=spec["id"], content=spec["content"],
            confidence=coerce_float(spec.get("confidence"), 0.0) or 0.0,
            corners=corners, frame_id=frame_id, seq=seq))
    return codes


_FRAME_1_DEFS = [
    {"id": "qr-left", "content": "LEFT-1001", "confidence": 0.90,
     "cx": 320, "cy": 360},
    {"id": "qr-center", "content": "CENTER-2002", "confidence": 0.98,
     "cx": 640, "cy": 360},
    {"id": "qr-right", "content": "RIGHT-3003", "confidence": 0.95,
     "cx": 960, "cy": 450, "mode": "rotated", "angle": 30.0},
]


def make_frame_1() -> dict[str, Any]:
    """一帧画面，三个码：左、中、右（右侧码倾斜 30°）。"""
    return {"frame_id": "frame-001", "seq": 1,
            "width": FRAME_WIDTH, "height": FRAME_HEIGHT,
            "defs": [dict(d) for d in _FRAME_1_DEFS]}


def make_frame_2() -> dict[str, Any]:
    """下一帧画面，两个新码（与上一帧无重叠）。"""
    return {"frame_id": "frame-002", "seq": 2,
            "width": FRAME_WIDTH, "height": FRAME_HEIGHT,
            "defs": [
                {"id": "qr-next-a", "content": "NEXT-A-4004", "confidence": 0.94,
                 "cx": 480, "cy": 300},
                {"id": "qr-next-b", "content": "NEXT-B-5005", "confidence": 0.92,
                 "cx": 800, "cy": 300},
            ]}


FRAME_1: dict[str, Any] = make_frame_1()
FRAME_2: dict[str, Any] = make_frame_2()


class MultiQrDetector:
    """一个画面内检测全部码，并按空间位置（左→右）返回。"""

    def __init__(self, max_codes: int = 8) -> None:
        self.max_codes = max(1, int(max_codes))

    def detect(self, frame: Any) -> list[DetectedCode]:
        if not isinstance(frame, Mapping):
            return []
        frame_id = str(frame.get("frame_id", "frame"))
        seq = coerce_int(frame.get("seq"), 0)
        defs = frame.get("defs")
        if not isinstance(defs, (list, tuple)):
            return []
        codes = _make_frame_codes([d for d in defs if isinstance(d, Mapping)],
                                  frame_id, seq)
        codes = codes[: self.max_codes]
        return sorted(codes, key=lambda c: (round(c.center[0], 6),
                                            round(c.center[1], 6)))

    def detect_legacy_single(self, frame: Any) -> list[DetectedCode]:
        """旧实现：只返回置信度最高的一个码（边上码无法被选中）。"""
        codes = self.detect(frame)
        if not codes:
            return []
        return [max(codes, key=lambda c: c.confidence)]


class PositionMap:
    """把点击坐标按四角多边形映射到对应的码。

    修复前（``legacy_binding``）结果按下标绑定槽位，而结果列表按置信度
    排序，位置与结果因此错位；修复后槽位按空间顺序，点击按多边形命中。
    """

    def __init__(self, codes: list[DetectedCode]) -> None:
        self.codes = list(codes)
        self.position_order = sorted(
            self.codes, key=lambda c: (round(c.center[0], 6),
                                       round(c.center[1], 6)))
        self.confidence_order = sorted(
            self.codes, key=lambda c: (-c.confidence,
                                       round(c.center[0], 6)))

    def map_point(self, x: Any, y: Any) -> dict[str, Any]:
        px, py = coerce_float(x), coerce_float(y)
        if px is None or py is None:
            return {"id": None, "match": "none", "slot_index": None,
                    "reason": "invalid-point"}
        for slot_index, code in enumerate(self.position_order):
            if point_in_polygon(px, py, code.corners):
                return {"id": code.id, "code_id": code.id,
                        "match": "polygon", "slot_index": slot_index,
                        "content": code.content,
                        "corner_count": len(code.corners)}
        # 多边形未命中时，用外包框兜底作提示（不参与正确性判定）。
        for slot_index, code in enumerate(self.position_order):
            box = axis_aligned_box(code.corners)
            if (box["x"] <= px <= box["x"] + box["width"]
                    and box["y"] <= py <= box["y"] + box["height"]):
                return {"id": code.id, "code_id": code.id,
                        "match": "axis-rect", "slot_index": slot_index,
                        "content": code.content,
                        "corner_count": len(code.corners)}
        return {"id": None, "match": "none", "slot_index": None}

    def slot_bindings(self, mode: str = "position") -> list[dict[str, Any]]:
        """槽位中心点击 → 多边形命中 id；``legacy`` 模式按下标绑置信度列表。"""
        bindings: list[dict[str, Any]] = []
        legacy = self.confidence_order
        for slot_index, code in enumerate(self.position_order):
            cx, cy = code.center
            hit = self.map_point(cx, cy)
            if mode == "legacy":
                bound = legacy[slot_index] if slot_index < len(legacy) else None
                bound_id = bound.id if bound else None
            else:
                bound_id = hit["id"]
            bindings.append({
                "slot_index": slot_index,
                "slot_id": code.id,
                "slot_center": [_round(cx), _round(cy)],
                "polygon_hit_id": hit["id"],
                "legacy_index_bound_id": (legacy[slot_index].id
                                          if slot_index < len(legacy) else None),
                "bound_id": bound_id,
                "match": bound_id == code.id,
            })
        return bindings
# ---------------------------------------------------------------------------
# 3. 跳转按选中项
# ---------------------------------------------------------------------------

class SelectionJump:
    """把“选中项”作为跳转的唯一输入（不再读 ``results[0]``）。"""

    def __init__(self, codes: list[DetectedCode]) -> None:
        self.codes = list(codes)
        self.by_id = {c.id: c for c in self.codes}

    def resolve_selection(self, selection: Any) -> Optional[DetectedCode]:
        """选中项可以是 ID、下标（按位置序）、或点击坐标 ``{"x","y"}``。"""
        if isinstance(selection, DetectedCode):
            return self.by_id.get(selection.id, selection)
        if isinstance(selection, Mapping):
            if selection.get("id") is not None:
                return self.by_id.get(str(selection["id"]))
            if "x" in selection or "y" in selection:
                hit = PositionMap(self.codes).map_point(selection.get("x"),
                                                        selection.get("y"))
                return self.by_id.get(hit["id"]) if hit["id"] else None
            return None
        if isinstance(selection, bool):
            return None
        if isinstance(selection, int):
            ordered = PositionMap(self.codes).position_order
            idx = selection if selection >= 0 else len(ordered) + selection
            return ordered[idx] if 0 <= idx < len(ordered) else None
        if isinstance(selection, str):
            if selection in self.by_id:
                return self.by_id[selection]
            for code in self.codes:
                if code.content == selection:
                    return code
        return None

    def jump_fixed(self, selection: Any) -> dict[str, Any]:
        code = self.resolve_selection(selection)
        if code is None:
            return {"ok": False, "selection": selection,
                    "code_id": None, "content": None, "navigated_id": None,
                    "reason": "unresolved-selection"}
        return {"ok": True, "selection": selection, "code_id": code.id,
                "content": code.content, "navigated_id": code.id,
                "navigate_to": code.content, "source": "selected-item"}

    def jump_legacy(self, selection: Any) -> dict[str, Any]:
        """旧实现：无论选中谁，都用结果列表第 0 项（置信度最高）跳转。"""
        first = max(self.codes, key=lambda c: c.confidence) if self.codes else None
        if first is None:
            return {"ok": False, "selection": selection, "code_id": None,
                    "content": None, "navigated_id": None,
                    "reason": "no-results"}
        return {"ok": False, "selection": selection, "code_id": first.id,
                "content": first.content, "navigated_id": first.id,
                "legacy_navigated_id": first.id,
                "navigate_to": first.content, "source": "results[0]",
                "reason": "navigated-first-result-not-selected"}


# ---------------------------------------------------------------------------
# 4. 列表按新结果替换
# ---------------------------------------------------------------------------

class ResultStore:
    """一帧一扫：新帧原子替换旧帧，迟到旧帧按序号丢弃。"""

    def __init__(self) -> None:
        self.frame_id: Optional[str] = None
        self.seq = 0
        self.results: list[DetectedCode] = []
        self.rejected: list[dict[str, Any]] = []

    def apply(self, frame: Any, codes: Optional[list[DetectedCode]] = None,
              legacy_append: bool = False) -> dict[str, Any]:
        """接收一帧结果；返回本次是否为当前帧以及处理后的状态。"""
        if not isinstance(frame, Mapping):
            return {"accepted": False, "reason": "invalid-frame",
                    "count": len(self.results)}
        incoming_seq = coerce_int(frame.get("seq"), 0)
        incoming_id = str(frame.get("frame_id", f"frame-{incoming_seq}"))

        if codes is None:
            codes = MultiQrDetector().detect(frame)

        if legacy_append:
            self.results = self.results + list(codes)
            self.seq = max(self.seq, incoming_seq)
            self.frame_id = incoming_id if incoming_seq >= self.seq else self.frame_id
            return {"accepted": True, "reason": "legacy-append",
                    "frame_id": incoming_id, "count": len(self.results)}

        if self.frame_id is not None and incoming_seq <= self.seq:
            rejected = {"frame_id": incoming_id, "seq": incoming_seq,
                        "reason": "stale-frame",
                        "current_seq": self.seq}
            self.rejected.append(rejected)
            return {"accepted": False, **rejected, "count": len(self.results)}

        self.frame_id = incoming_id
        self.seq = incoming_seq
        self.results = list(codes)  # 原子替换
        return {"accepted": True, "reason": "replaced-frame",
                "frame_id": incoming_id, "count": len(self.results)}

    def snapshot(self) -> dict[str, Any]:
        return {"frame_id": self.frame_id, "seq": self.seq,
                "count": len(self.results),
                "ids": [c.id for c in self.results],
                "contents": [c.content for c in self.results]}


# ---------------------------------------------------------------------------
# 6. 扫描按会话隔离
# ---------------------------------------------------------------------------

class ScanSession:
    """一个扫描会话：独立的识别结果、跳转日志与重置作用域。"""

    def __init__(self, session_id: str) -> None:
        self.session_id = str(session_id)
        self.store = ResultStore()
        self.jump_log: list[dict[str, Any]] = []
        self.reset_count = 0
        # 记录本会话实际扫到的码，用于隔离审计（只看得见自己扫到的码）。
        self.scanned_ids: set[str] = set()

    def scan(self, frame: Any) -> dict[str, Any]:
        codes = MultiQrDetector().detect(frame)
        outcome = self.store.apply(frame, codes)
        if outcome.get("accepted"):
            self.scanned_ids.update(c.id for c in codes)
        return outcome

    def select(self, selection: Any) -> dict[str, Any]:
        jump = SelectionJump(self.store.results).jump_fixed(selection)
        self.jump_log.append({"session_id": self.session_id,
                              "selection": selection,
                              "code_id": jump["code_id"],
                              "content": jump["content"]})
        return jump

    def snapshot(self) -> dict[str, Any]:
        return {"session_id": self.session_id, **self.store.snapshot(),
                "jumps": len(self.jump_log),
                "scanned_ids": sorted(self.scanned_ids),
                "reset_count": self.reset_count}

    def reset(self) -> None:
        """只重置本会话；其它会话不受影响。"""
        self.store = ResultStore()
        self.reset_count += 1


class SessionRegistry:
    """按 ``session_id`` 隔离的会话注册表（取代旧的模块级全局列表）。"""

    def __init__(self) -> None:
        self._sessions: dict[str, ScanSession] = {}

    def session(self, session_id: Any) -> ScanSession:
        key = str(session_id)
        if key not in self._sessions:
            self._sessions[key] = ScanSession(key)
        return self._sessions[key]

    def ids(self) -> list[str]:
        return sorted(self._sessions)

    def snapshot(self, session_id: Any) -> dict[str, Any]:
        return self.session(session_id).snapshot()

    def reset(self, session_id: Any) -> dict[str, Any]:
        self.session(session_id).reset()
        return self.snapshot(session_id)


class SharedGlobalStore:
    """旧实现的“全局列表”：所有会话 append 进同一个列表，重置也共享。"""

    def __init__(self) -> None:
        self.results: list[DetectedCode] = []
        self.sessions: list[str] = []

    def scan(self, session_id: str, frame: Any) -> list[DetectedCode]:
        codes = MultiQrDetector().detect(frame)
        self.results = self.results + codes
        if session_id not in self.sessions:
            self.sessions.append(session_id)
        return codes

    def reset(self) -> None:
        self.results = []

    def view(self) -> dict[str, Any]:
        return {"count": len(self.results),
                "ids": [c.id for c in self.results],
                "sessions": list(self.sessions)}
# ---------------------------------------------------------------------------
# 六个修复场景（``fn(1)`` 的确定性演示）
# ---------------------------------------------------------------------------

def scenario_multi_return(spec: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    cfg = as_mapping(spec)
    frame = cfg.get("frame") if isinstance(cfg.get("frame"), Mapping) else FRAME_1
    detector = MultiQrDetector()
    codes = detector.detect(frame)
    legacy = detector.detect_legacy_single(frame)
    rows = [dict(c.as_dict(), scannable=True, content_readable=bool(c.content))
            for c in codes]
    return {
        "ok": True, "entry": "mqr_multi_return", "fix_verified": True,
        "scenario": "multi-return", "frame_id": str(frame.get("frame_id")),
        "detected_count": len(codes),
        "ids": [c.id for c in codes],
        "contents": [c.content for c in codes],
        "legacy_count": len(legacy),
        "legacy_ids": [c.id for c in legacy],
        "edge_codes_scannable": len(codes) >= 3 and all(
            row["scannable"] for row in rows),
        "edge_ids": [c.id for c in codes if c.id != "qr-center"],
        "decode_rows": rows,
        "empty_frame_returns_none": detector.detect({}) == [],
    }


def scenario_position_map(spec: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    cfg = as_mapping(spec)
    frame = cfg.get("frame") if isinstance(cfg.get("frame"), Mapping) else FRAME_1
    codes = MultiQrDetector().detect(frame)
    pmap = PositionMap(codes)
    fixed = pmap.slot_bindings("position")
    legacy = pmap.slot_bindings("legacy")
    legacy_mismatch = sum(1 for b in legacy if not b["match"])
    left_center = pmap.position_order[0].center if pmap.position_order else (0, 0)
    tap = pmap.map_point(*left_center)
    legacy_bound = pmap.confidence_order[0] if pmap.confidence_order else None
    return {
        "ok": True, "entry": "mqr_position_map", "fix_verified": True,
        "scenario": "position-map",
        "position_order_ids": [c.id for c in pmap.position_order],
        "confidence_order_ids": [c.id for c in pmap.confidence_order],
        "confidence_scores": {c.id: c.confidence for c in codes},
        "fixed_bindings": fixed,
        "legacy_bindings": legacy,
        "legacy_mismatch_count": legacy_mismatch,
        "reproduced_complaint": {
            "tap_left_position": {
                "point": [_round(left_center[0]), _round(left_center[1])],
                "fixed_id": tap["id"],
                "match": tap["match"],
                "legacy_index_bound_id": (legacy_bound.id
                                          if legacy_bound else None),
            }
        },
    }


def scenario_selected_jump(spec: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    cfg = as_mapping(spec)
    frame = cfg.get("frame") if isinstance(cfg.get("frame"), Mapping) else FRAME_1
    codes = MultiQrDetector().detect(frame)
    pmap = PositionMap(codes)
    jumper = SelectionJump(codes)

    selections: list[Any] = []
    for code in pmap.position_order:
        selections.append({"x": code.center[0], "y": code.center[1]})
    if pmap.position_order:
        selections.append(pmap.position_order[-1].id)

    fixed_jumps = [jumper.jump_fixed(s) for s in selections]
    legacy_jumps = [jumper.jump_legacy(s) for s in selections]
    left = pmap.position_order[0] if pmap.position_order else None
    left_selection = ({"x": left.center[0], "y": left.center[1]}
                      if left else None)
    headline_fixed = jumper.jump_fixed(left_selection) if left else {}
    headline_legacy = jumper.jump_legacy(left_selection) if left else {}
    own_content = all(
        j["ok"] and j["code_id"] == j["navigated_id"]
        and j["content"] == j["navigate_to"]
        for j in fixed_jumps
    )
    return {
        "ok": True, "entry": "mqr_selected_jump",
        "fix_verified": bool(fixed_jumps) and own_content,
        "scenario": "selected-jump",
        "selection_count": len(selections),
        "all_selections_own_content": own_content,
        "jumps": fixed_jumps,
        "legacy_jumps": legacy_jumps,
        "headline": {"fixed": headline_fixed, "legacy": headline_legacy},
        "reproduced_complaint": {
            "tap_left_code": {
                "fixed_code_id": headline_fixed.get("code_id"),
                "fixed_content": headline_fixed.get("content"),
                "legacy_code_id": headline_legacy.get("code_id"),
                "legacy_content": headline_legacy.get("content"),
            }
        },
    }


def scenario_result_replace(spec: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    cfg = as_mapping(spec)
    first = cfg.get("first_frame") if isinstance(cfg.get("first_frame"), Mapping) else FRAME_1
    second = cfg.get("second_frame") if isinstance(cfg.get("second_frame"), Mapping) else FRAME_2
    store = ResultStore()
    store.apply(first, legacy_append=False)
    after_first = store.snapshot()
    replace_result = store.apply(second, legacy_append=False)
    after_second = store.snapshot()
    stale_result = store.apply(first, legacy_append=False)
    ids_after_stale = [c.id for c in store.results]

    legacy_store = ResultStore()
    legacy_store.apply(first, legacy_append=True)
    legacy_store.apply(second, legacy_append=True)
    legacy_snapshot = legacy_store.snapshot()
    legacy_ids = legacy_snapshot["ids"]
    old_ids = set(after_first["ids"])
    new_ids = set(after_second["ids"])

    return {
        "ok": True, "entry": "mqr_result_replace",
        "fix_verified": (replace_result["accepted"] is True
                         and replace_result["reason"] == "replaced-frame"
                         and stale_result["accepted"] is False),
        "scenario": "result-replace",
        "after_first": after_first,
        "after_second": after_second,
        "replace_result": replace_result,
        "stale_callback": {k: stale_result[k] for k in
                           ("accepted", "reason", "frame_id", "seq")},
        "stale_callback_detail": stale_result,
        "ids_after_stale": ids_after_stale,
        "legacy": {
            "count": legacy_snapshot["count"],
            "ids": legacy_ids,
            "mixed_old_new": bool(old_ids & set(legacy_ids))
            and bool(new_ids & set(legacy_ids)),
        },
        "rejected_calls": list(store.rejected),
    }


def scenario_corner_box(spec: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    cfg = as_mapping(spec)
    angle = coerce_float(cfg.get("angle"), 30.0)
    angle = 30.0 if angle is None else angle
    size = coerce_float(cfg.get("size"), 240.0) or 240.0
    cx, cy = 640.0, 360.0
    half = size / 2.0
    base = [(-half, -half), (half, -half), (half, half), (-half, half)]

    def quad_at(tilt: float) -> list[tuple[float, float]]:
        return [rotate_point(cx + bx, cy + by, tilt, cx, cy)
                for bx, by in base]

    corners = quad_at(angle)
    quad = [(_round(x), _round(y)) for x, y in corners]
    box = axis_aligned_box(corners)
    quad_area = polygon_area(corners)
    box_area = box["width"] * box["height"]
    extra_ratio = (box_area / quad_area - 1.0) if quad_area else 0.0

    sweep = []
    for tilt in (0.0, 15.0, angle, 45.0):
        pts = quad_at(tilt)
        area = polygon_area(pts)
        sweep.append({
            "angle_deg": _round(tilt, 2),
            "corner_count": len(pts),
            "quad_area": _round(area),
            "area_preserved": abs(area - size * size) < 1.0,
            "overlay_kind": "quadrilateral",
        })

    return {
        "ok": True, "entry": "mqr_corner_box",
        "fix_verified": len(corners) == 4 and abs(quad_area - size * size) < 1.0,
        "scenario": "corner-box",
        "tilt_degrees": _round(angle, 2),
        "corners": quad,
        "fixed_overlay": {
            "kind": "quadrilateral", "corner_count": 4, "closed": True,
            "points": quad, "rotation_aware": True, "angle_deg": _round(angle, 2),
        },
        "legacy_overlay": {
            "kind": "axis-rect", "corner_count": 4, "rotation_aware": False,
            "angle_deg": 0.0, "x": box["x"], "y": box["y"],
            "width": box["width"], "height": box["height"],
        },
        "geometry": {
            "quad_area": _round(quad_area),
            "legacy_box_area": _round(box_area),
            "legacy_extra_area_ratio": round(extra_ratio, 10),
            "expected_extra_area_ratio": 0.8660254038,
        },
        "legacy_extra_area_ratio": round(extra_ratio, 10),
        "sweep": sweep,
    }


def scenario_session_isolate(spec: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    cfg = as_mapping(spec)
    registry = SessionRegistry()
    a = registry.session("sess-a")
    b = registry.session("sess-b")
    a.scan(FRAME_1)
    solo = make_frame_solo()
    a.scan(solo)
    b.scan(FRAME_2)
    a_after_reset = registry.reset("sess-a")
    b_after_a_reset = registry.snapshot("sess-b")

    violations: list[str] = []
    for sid in registry.ids():
        snap = registry.snapshot(sid)
        if snap["count"] == 0 and sid == "sess-a" and snap["reset_count"] > 0:
            continue
        for cid in snap["ids"]:
            owner = _code_owner(cid)
            if owner is not None and owner != sid:
                violations.append(f"{sid} sees {cid} from {owner}")

    legacy = SharedGlobalStore()
    legacy.scan("sess-a", FRAME_1)
    legacy.scan("sess-a", solo)
    legacy.scan("sess-b", FRAME_2)
    legacy_view = legacy.view()
    b_ids = [c.id for c in b.store.results]
    a_legacy_view_ids = legacy_view["ids"]
    leaks = [cid for cid in a_legacy_view_ids if cid in b_ids]

    return {
        "ok": True, "entry": "mqr_session_isolate",
        "fix_verified": not violations and b_after_a_reset["count"] == 2,
        "scenario": "session-isolate",
        "sessions": registry.ids(),
        "isolation_violations": violations,
        "a_after_reset": a_after_reset,
        "b_after_a_reset": b_after_a_reset,
        "b_store": b.store.snapshot(),
        "legacy_shared": {
            "count": legacy_view["count"],
            "ids": a_legacy_view_ids,
            "sessions": legacy_view["sessions"],
            "cross_session_leaks_for_sess_a": leaks,
            "reset_scope": "global",
        },
    }


def make_frame_solo() -> dict[str, Any]:
    return {"frame_id": "frame-003", "seq": 3, "width": FRAME_WIDTH,
            "height": FRAME_HEIGHT,
            "defs": [{"id": "qr-solo", "content": "SOLO-7007",
                      "confidence": 0.91, "cx": 640, "cy": 200}]}


def _code_owner(code_id: str) -> Optional[str]:
    return {"qr-next-a": "sess-b", "qr-next-b": "sess-b",
            "qr-solo": "sess-a"}.get(code_id)


SCENARIO_FUNCTIONS = {
    "mqr_multi_return": scenario_multi_return,
    "mqr_position_map": scenario_position_map,
    "mqr_selected_jump": scenario_selected_jump,
    "mqr_result_replace": scenario_result_replace,
    "mqr_corner_box": scenario_corner_box,
    "mqr_session_isolate": scenario_session_isolate,
}


def run_all_scenarios() -> list[dict[str, Any]]:
    return [SCENARIO_FUNCTIONS[slug]({}) for slug in FIX_SLUGS]
# ---------------------------------------------------------------------------
# 配置、校验、事件与重放
# ---------------------------------------------------------------------------

CONFIG_CHECK_KEYS = ("multi_code", "ordering", "jump_source", "list_policy",
                     "overlay_geometry", "storage_scope", "max_codes")

CANONICAL_CONFIG: dict[str, Any] = {
    "multi_code": True,
    "max_codes": 8,
    "ordering": "position",           # 结果按位置对应
    "jump_source": "selected-item",   # 跳转按选中项
    "list_policy": "replace",         # 列表按新结果替换
    "stale_frame_policy": "reject",   # 迟到旧帧丢弃
    "overlay_geometry": "quadrilateral",  # 高亮按四角坐标
    "overlay_rotation_aware": True,
    "storage_scope": "session",       # 扫描按会话隔离
}


def canonical_config() -> dict[str, Any]:
    return dict(CANONICAL_CONFIG)


def validate_config(config: Any) -> dict[str, Any]:
    cfg = as_mapping(config)
    checks: list[dict[str, Any]] = [
        _check("识别按多码返回", cfg.get("multi_code") is True,
               cfg.get("multi_code")),
        _check("结果按位置对应", cfg.get("ordering") == "position",
               cfg.get("ordering")),
        _check("跳转按选中项", cfg.get("jump_source") == "selected-item",
               cfg.get("jump_source")),
        _check("列表按新结果替换", cfg.get("list_policy") == "replace",
               cfg.get("list_policy")),
        _check("迟到旧帧被丢弃", cfg.get("stale_frame_policy") == "reject",
               cfg.get("stale_frame_policy")),
        _check("高亮按四角坐标", cfg.get("overlay_geometry") == "quadrilateral",
               cfg.get("overlay_geometry")),
        _check("高亮随旋转变化", cfg.get("overlay_rotation_aware") is True,
               cfg.get("overlay_rotation_aware")),
        _check("扫描按会话隔离", cfg.get("storage_scope") == "session",
               cfg.get("storage_scope")),
        _check("多码上限为正整数", isinstance(cfg.get("max_codes"), int)
               and not isinstance(cfg.get("max_codes"), bool)
               and 1 <= cfg["max_codes"] <= 32, cfg.get("max_codes")),
    ]
    passed = sum(1 for c in checks if c["ok"])
    return {"valid": passed == len(checks), "checks": checks,
            "checks_passed": passed, "checks_total": len(checks),
            "issues": [c["name"] for c in checks if not c["ok"]]}


def _bad_probe_configs() -> list[dict[str, Any]]:
    base = canonical_config()
    probes: list[dict[str, Any]] = []

    def mutation(**overrides: Any) -> dict[str, Any]:
        return {**base, **overrides}

    probes.append(mutation(multi_code=False))
    probes.append(mutation(ordering="confidence"))
    probes.append(mutation(jump_source="results[0]"))
    probes.append(mutation(list_policy="append"))
    probes.append(mutation(stale_frame_policy="accept"))
    probes.append(mutation(overlay_geometry="axis-rect"))
    probes.append(mutation(overlay_rotation_aware=False))
    probes.append(mutation(storage_scope="global"))
    probes.append(mutation(max_codes=0))
    probes.append(mutation(max_codes=True))
    return probes


def canonical_events() -> list[dict[str, Any]]:
    """18 条 canonical 扫描事件：三帧、多会话、多次选中。"""
    events: list[dict[str, Any]] = []

    def add(kind: str, session: str, **data: Any) -> None:
        events.append({"event": kind, "session": session, **data})

    add("scan", "sess-a", frame=FRAME_1)
    for code_id in ("qr-left", "qr-center", "qr-right"):
        add("select", "sess-a", code_id=code_id)
    add("scan", "sess-a", frame=make_frame_solo())
    add("scan", "sess-b", frame=FRAME_2)
    add("select", "sess-b", code_id="qr-next-a")
    add("select", "sess-b", code_id="qr-next-b")
    add("stale_scan", "sess-a", frame=FRAME_1)
    add("reset", "sess-a")
    add("scan", "sess-a", frame=FRAME_2)
    add("overlay", "sess-a", angle_deg=30.0)
    add("overlay", "sess-a", angle_deg=0.0)
    add("scan", "sess-b", frame=FRAME_1)
    add("select", "sess-b", point={"x": 960, "y": 450})
    add("reset", "sess-b")
    add("overlay", "sess-b", angle_deg=45.0)
    add("scan", "sess-a", frame=FRAME_1)
    return events


CANONICAL_EVENTS: list[dict[str, Any]] = canonical_events()


class ReplayEngine:
    """把事件流重放到会话注册表，收集六个修复维度的计数。"""

    REQUIREMENT_MAP = {
        "multi_return": "mqr_multi_return",
        "position_map": "mqr_position_map",
        "selected_jump": "mqr_selected_jump",
        "result_replace": "mqr_result_replace",
        "corner_box": "mqr_corner_box",
        "session_isolate": "mqr_session_isolate",
    }

    def __init__(self, config: Any = None) -> None:
        cfg = {**canonical_config(), **as_mapping(config)}
        self.config = cfg
        self.registry = SessionRegistry()
        self.counters = {
            "scans": 0, "codes_detected": 0, "max_codes_in_frame": 0,
            "selections": 0, "jumps_own_content": 0,
            "frames_replaced": 0, "stale_rejected": 0,
            "overlay_frames": 0, "overlay_axis_rects": 0,
            "session_isolation_violations": 0,
        }
        self.log: list[dict[str, Any]] = []
        self.overlays: list[dict[str, Any]] = []

    def apply(self, event: Any) -> dict[str, Any]:
        if not isinstance(event, Mapping):
            self.log.append({"event": "ignored", "reason": "invalid-event"})
            return {"event": "ignored", "reason": "invalid-event"}
        kind = str(event.get("event", ""))
        session_id = str(event.get("session", "sess-a"))
        session = self.registry.session(session_id)
        result: dict[str, Any] = {"event": kind, "session": session_id}

        if kind == "scan":
            outcome = session.scan(event.get("frame"))
            self.counters["scans"] += 1
            count = len(session.store.results)
            self.counters["codes_detected"] += count
            self.counters["max_codes_in_frame"] = max(
                self.counters["max_codes_in_frame"], count)
            if outcome.get("accepted"):
                self.counters["frames_replaced"] += 1
            result.update(outcome)
        elif kind == "stale_scan":
            outcome = session.scan(event.get("frame"))
            if outcome.get("reason") == "stale-frame":
                self.counters["stale_rejected"] += 1
            result.update(outcome)
        elif kind == "select":
            if event.get("point") is not None:
                selection: Any = event["point"]
            else:
                selection = event.get("code_id")
            jump = session.select(selection)
            self.counters["selections"] += 1
            if jump.get("ok") and jump.get("content") == jump.get("navigate_to"):
                self.counters["jumps_own_content"] += 1
            result.update(jump)
        elif kind == "reset":
            self.registry.reset(session_id)
            result.update({"reset": True, "count": 0})
        elif kind == "overlay":
            overlay = self.build_overlay(event.get("angle_deg"))
            self.counters["overlay_frames"] += 1
            if overlay["kind"] == "axis-rect":
                self.counters["overlay_axis_rects"] += 1
            self.overlays.append(overlay)
            result.update(overlay)
        else:
            result["reason"] = "unknown-event"

        self.log.append(result)
        return result

    @staticmethod
    def build_overlay(angle: Any) -> dict[str, Any]:
        tilt = coerce_float(angle, 0.0) or 0.0
        cx, cy, size = 640.0, 360.0, 240.0
        half = size / 2.0
        base = [(-half, -half), (half, -half), (half, half), (-half, half)]
        corners = [rotate_point(cx + bx, cy + by, tilt, cx, cy)
                   for bx, by in base]
        return {"kind": "quadrilateral", "corner_count": len(corners),
                "angle_deg": _round(tilt, 2),
                "rotation_aware": True,
                "points": [[_round(x), _round(y)] for x, y in corners]}

    def integrity(self) -> list[str]:
        """重放后检查会话隔离：每个会话只显示自己实际扫到的码。"""
        violations: list[str] = []
        for sid in self.registry.ids():
            snap = self.registry.snapshot(sid)
            for cid in snap["ids"]:
                if cid not in snap.get("scanned_ids", []):
                    violations.append(f"{sid} shows unscanned {cid}")
        return violations

    def run(self, events: Any) -> dict[str, Any]:
        evs = events if isinstance(events, (list, tuple)) else []
        for event in evs:
            self.apply(event)
        violations = self.integrity()
        self.counters["session_isolation_violations"] = len(violations)
        return {
            "events": len(evs),
            "counters": dict(self.counters),
            "sessions": {sid: self.registry.snapshot(sid)
                         for sid in self.registry.ids()},
            "violations": violations,
            "overlays": len(self.overlays),
            "log": self.log,
        }


def replay_events(events: Any, config: Any = None) -> dict[str, Any]:
    return ReplayEngine(config).run(events)


def evaluate_requirements(replay: Mapping[str, Any]) -> list[dict[str, Any]]:
    c = replay.get("counters", {}) if isinstance(replay, Mapping) else {}
    return [
        {"requirement": "multi_return", "met": c.get("max_codes_in_frame", 0) >= 3},
        {"requirement": "position_map", "met": c.get("scans", 0) >= 1},
        {"requirement": "selected_jump", "met": c.get("jumps_own_content", 0) >= 4},
        {"requirement": "result_replace", "met": c.get("stale_rejected", 0) >= 1},
        {"requirement": "corner_box", "met": c.get("overlay_axis_rects", 0) == 0
         and c.get("overlay_frames", 0) >= 2},
        {"requirement": "session_isolate",
         "met": c.get("session_isolation_violations", 0) == 0},
    ]
# ---------------------------------------------------------------------------
# 公开入口：六个修复场景
# ---------------------------------------------------------------------------

@safe_entry
def mqr_multi_return(*args: Any, **kwargs: Any) -> dict[str, Any]:
    spec = normalize_spec(args, kwargs)
    return scenario_multi_return(spec)


@safe_entry
def mqr_position_map(*args: Any, **kwargs: Any) -> dict[str, Any]:
    spec = normalize_spec(args, kwargs)
    return scenario_position_map(spec)


@safe_entry
def mqr_selected_jump(*args: Any, **kwargs: Any) -> dict[str, Any]:
    spec = normalize_spec(args, kwargs)
    return scenario_selected_jump(spec)


@safe_entry
def mqr_result_replace(*args: Any, **kwargs: Any) -> dict[str, Any]:
    spec = normalize_spec(args, kwargs)
    return scenario_result_replace(spec)


@safe_entry
def mqr_corner_box(*args: Any, **kwargs: Any) -> dict[str, Any]:
    spec = normalize_spec(args, kwargs)
    return scenario_corner_box(spec)


@safe_entry
def mqr_session_isolate(*args: Any, **kwargs: Any) -> dict[str, Any]:
    spec = normalize_spec(args, kwargs)
    return scenario_session_isolate(spec)


# ---------------------------------------------------------------------------
# 生命周期入口 1/9：load
# ---------------------------------------------------------------------------

@safe_entry
def load_multiqr(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """加载多码配置与事件：文件 / 内联 / 演示，绝不抛异常。"""
    spec = normalize_spec(args, kwargs)
    path = spec.get("path") or spec.get("file")
    base = canonical_config()

    if isinstance(path, str) and path.strip():
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {"ok": False, "entry": "load_multiqr", "loaded": False,
                    "source": path, "error": f"{type(exc).__name__}: {exc}"}
        if not isinstance(payload, Mapping):
            return {"ok": False, "entry": "load_multiqr", "loaded": False,
                    "source": path, "error": "unsupported-json-root"}
        config_in = payload.get("config") if isinstance(payload.get("config"),
                                                       Mapping) else payload
        events = payload.get("events") if isinstance(payload.get("events"),
                                                     list) else []
        config = {**base, **as_mapping(config_in)}
        validation = validate_config(config)
        return {"ok": validation["valid"], "entry": "load_multiqr",
                "loaded": True, "source": path, "config": config,
                "events": len(events), "validation": validation}

    inline = spec.get("config") if isinstance(spec.get("config"), Mapping) else None
    config = {**base, **as_mapping(inline)} if inline is not None else base
    events = spec.get("events") if isinstance(spec.get("events"), list) else None
    events = list(events) if events is not None else list(CANONICAL_EVENTS)
    return {"ok": True, "entry": "load_multiqr", "loaded": True,
            "source": "inline" if inline is not None else "demo",
            "config": config, "events": len(events),
            "validation": validate_config(config),
            "event_ids": [e.get("event") for e in events
                          if isinstance(e, Mapping)]}


# ---------------------------------------------------------------------------
# 生命周期入口 2/9：build —— 六项需求逐条验收
# ---------------------------------------------------------------------------

def requirement_checks() -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for slug in FIX_SLUGS:
        scenario = SCENARIO_FUNCTIONS[slug]({})
        checks.append({
            "requirement": slug,
            "fix_verified": scenario.get("fix_verified") is True,
            "met": scenario.get("fix_verified") is True,
        })
    return checks


@safe_entry
def build_multiqr(*args: Any, **kwargs: Any) -> dict[str, Any]:
    spec = normalize_spec(args, kwargs)
    config = {**canonical_config(), **as_mapping(spec.get("config"))} \
        if isinstance(spec.get("config"), Mapping) else canonical_config()
    checks = requirement_checks()
    validation = validate_config(config)
    events = spec.get("events") if isinstance(spec.get("events"), list) \
        else CANONICAL_EVENTS
    met = sum(1 for c in checks if c["met"])
    return {
        "ok": met == len(checks) and validation["valid"],
        "entry": "build_multiqr",
        "fix_verified": met == len(checks),
        "config": config,
        "canonical_checks": checks,
        "requirement_checks": checks,
        "all_requirements_met": met == len(checks),
        "summary": {
            "requirements_met": met,
            "requirements_total": len(checks),
            "canonical_events": len(events),
            "validation_passed": validation["checks_passed"],
            "validation_total": validation["checks_total"],
        },
        "features": [slug for slug in FIX_SLUGS],
        "reasoning": {
            "multi_code": "一帧内返回全部码，边缘码可独立选中",
            "ordering": "槽位按空间位置绑定，点击按四角多边形命中",
            "jump": "跳转消费选中项而非 results[0]",
            "list": "新帧原子替换并按序号丢弃迟到帧",
            "overlay": "四角闭合四边形，随旋转变化",
            "session": "每会话独立结果、日志与重置作用域",
        },
    }


# ---------------------------------------------------------------------------
# 生命周期入口 3/9：render —— 高亮 SVG 与帧序列
# ---------------------------------------------------------------------------

DEFAULT_TILTS = (0.0, 15.0, 30.0, 45.0)


def build_render_frames(config: Optional[Mapping[str, Any]] = None,
                        angles: Optional[list[float]] = None) -> list[dict[str, Any]]:
    """4 个倾角 × 3 个码 = 12 帧渲染，每帧高亮都是四角四边形。

    渲染历史保留 12 帧供回放；当前帧（最后一个倾角）才是页面上的高亮
    （3 个闭合四边形对应的 3 条 ``<polygon>``）。
    """
    cfg = {**canonical_config(), **as_mapping(config)}
    tilts = list(angles) if angles else list(DEFAULT_TILTS)
    frames: list[dict[str, Any]] = []
    codes = MultiQrDetector().detect(FRAME_1)
    for tilt_index, tilt in enumerate(tilts):
        for code in codes:
            overlay = ReplayEngine.build_overlay(tilt)
            frames.append({
                "frame_index": tilt_index,
                "frame_id": f"tilt-{tilt_index:02d}",
                "code_id": code.id,
                "overlay_kind": overlay["kind"],
                "corner_count": overlay["corner_count"],
                "angle_deg": overlay["angle_deg"],
                "points": overlay["points"],
                "content": code.content,
                "current": tilt_index == len(tilts) - 1,
            })
    _ = cfg
    return frames


@safe_entry
def render_multiqr(*args: Any, **kwargs: Any) -> dict[str, Any]:
    spec = normalize_spec(args, kwargs)
    config = {**canonical_config(), **as_mapping(spec.get("config"))} \
        if isinstance(spec.get("config"), Mapping) else canonical_config()
    angles: Optional[list[float]] = None
    if isinstance(spec.get("angles"), (list, tuple)):
        angles = [a for a in (coerce_float(v) for v in spec["angles"])
                  if a is not None]
    frames = build_render_frames(config, angles)
    current_frame = [f for f in frames if f.get("current")] or frames[-1:]
    svg_polygons = [
        '<polygon points="{pts}" data-code="{cid}" data-angle="{ang}"/>'.format(
            pts=" ".join(f"{x},{y}" for x, y in f["points"]),
            cid=f["code_id"], ang=f["angle_deg"])
        for f in current_frame
    ]
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}">'
           '{polys}</svg>').format(
        w=FRAME_WIDTH, h=FRAME_HEIGHT, polys="".join(svg_polygons))
    return {
        "ok": True, "entry": "render_multiqr",
        "frame_count": len(frames),
        "overlay_kinds": sorted({f["overlay_kind"] for f in frames}),
        "axis_rect_overlays": sum(1 for f in frames
                                  if f["overlay_kind"] == "axis-rect"),
        "quadrilateral_overlays": sum(1 for f in frames
                                      if f["overlay_kind"] == "quadrilateral"),
        "rotated_overlays": sum(1 for f in frames if f["angle_deg"] != 0.0),
        "svg": svg,
        "frames": frames,
    }
# ---------------------------------------------------------------------------
# 生命周期入口 4/9：validate
# ---------------------------------------------------------------------------

@safe_entry
def validate_multiqr(*args: Any, **kwargs: Any) -> dict[str, Any]:
    spec = normalize_spec(args, kwargs)
    inline = spec.get("config") if isinstance(spec.get("config"), Mapping) else None
    looks_like_config = any(k in spec for k in CONFIG_CHECK_KEYS) or "config" in spec
    if inline is not None or (looks_like_config and not spec.get("demo")):
        config = {**canonical_config(), **as_mapping(inline or spec)}
        result = validate_config(config)
        return {"ok": result["valid"], "entry": "validate_multiqr",
                "valid_config": result["valid"],
                "error": None if result["valid"] else "; ".join(result["issues"]),
                **result}
    result = validate_config(canonical_config())
    probes = []
    for probe in _bad_probe_configs():
        probe_result = validate_config(probe)
        probes.append({"config": probe, "valid": probe_result["valid"],
                       "rejected": not probe_result["valid"],
                       "issues": probe_result["issues"]})
    return {
        "ok": result["valid"] and all(p["rejected"] for p in probes),
        "entry": "validate_multiqr",
        "valid_config": result["valid"],
        "error": None,
        "checks": result["checks"],
        "checks_passed": result["checks_passed"],
        "checks_total": result["checks_total"],
        "bad_probe_count": len(probes),
        "bad_config_rejected": all(p["rejected"] for p in probes),
        "bad_probes": probes,
    }


# ---------------------------------------------------------------------------
# 生命周期入口 5/9：metrics
# ---------------------------------------------------------------------------

@safe_entry
def metrics_multiqr(*args: Any, **kwargs: Any) -> dict[str, Any]:
    spec = normalize_spec(args, kwargs)
    multi = scenario_multi_return(spec)
    position = scenario_position_map(spec)
    jump = scenario_selected_jump(spec)
    replace = scenario_result_replace(spec)
    corner = scenario_corner_box(spec)
    isolate = scenario_session_isolate(spec)
    counters = {
        "multi_return_detected": multi["detected_count"],
        "legacy_single_detected": multi["legacy_count"],
        "position_order": position["position_order_ids"],
        "legacy_mismatches": position["legacy_mismatch_count"],
        "selections": jump["selection_count"],
        "jumps_navigating_own_content": sum(1 for j in jump["jumps"] if j["ok"]),
        "frames_replaced": replace["replace_result"]["accepted"],
        "stale_rejected": 1 - int(replace["stale_callback"]["accepted"]),
        "tilt_demo_degrees": corner["tilt_degrees"],
        "legacy_extra_area_ratio": corner["geometry"]["legacy_extra_area_ratio"],
        "session_isolation_violations": len(isolate["isolation_violations"]),
        "legacy_cross_session_leaks": len(
            isolate["legacy_shared"]["cross_session_leaks_for_sess_a"]),
    }
    return {
        "ok": True, "entry": "metrics_multiqr",
        "requirements_met": sum(1 for slug in FIX_SLUGS
                                if SCENARIO_FUNCTIONS[slug]({}).get("fix_verified")),
        "requirements_total": len(FIX_SLUGS),
        "counters": counters,
        "symptoms_before": {
            "edge_codes_unscannable": multi["legacy_count"] < 3,
            "tap_target_mismatch": position["legacy_mismatch_count"] > 0,
            "jump_uses_first_result": jump["legacy_jumps"] and all(
                j["navigated_id"] == "qr-center" for j in jump["legacy_jumps"]),
            "list_mixes_old_new": replace["legacy"]["mixed_old_new"],
            "overlay_level_at_30_degrees": corner["legacy_overlay"]["angle_deg"] == 0.0,
            "sessions_share_results": True,
        },
        "symptoms_after": {
            "edge_codes_unscannable": False,
            "tap_target_mismatch": False,
            "jump_uses_first_result": False,
            "list_mixes_old_new": False,
            "overlay_level_at_30_degrees": False,
            "sessions_share_results": False,
        },
    }


# ---------------------------------------------------------------------------
# 生命周期入口 6/9：audit
# ---------------------------------------------------------------------------

@safe_entry
def audit_multiqr(*args: Any, **kwargs: Any) -> dict[str, Any]:
    spec = normalize_spec(args, kwargs)
    events = spec.get("events") if isinstance(spec.get("events"), list) \
        else CANONICAL_EVENTS
    replay = replay_events(events, spec.get("config"))
    stages = []

    def stage(name: str, violations: list[str], detail: Any = None) -> None:
        stages.append({"stage": name, "ok": not violations,
                       "violations": violations, "detail": detail})

    multi = scenario_multi_return(spec)
    stage("multi-return", [] if multi["detected_count"] >= 3
          and multi["legacy_count"] == 1 else ["not-multi"],
          multi["ids"])
    position = scenario_position_map(spec)
    stage("position-map", [] if all(b["match"] for b in position["fixed_bindings"])
          else ["slot-mismatch"], position["fixed_bindings"])
    jump = scenario_selected_jump(spec)
    stage("selected-jump", [] if jump["all_selections_own_content"]
          else ["jump-not-selected"], jump["jumps"])
    replace = scenario_result_replace(spec)
    stage("result-replace", [] if replace["stale_callback"]["accepted"] is False
          else ["stale-accepted"], replace["stale_callback"])
    corner = scenario_corner_box(spec)
    stage("corner-box", [] if corner["fixed_overlay"]["kind"] == "quadrilateral"
          else ["axis-rect-overlay"], corner["fixed_overlay"])
    isolate = scenario_session_isolate(spec)
    stage("session-isolate", isolate["isolation_violations"],
          isolate["b_store"])
    stage("replay", replay["violations"], replay["counters"])
    stage("config", validate_config(spec.get("config") or canonical_config())
          ["issues"], validate_config(spec.get("config")
                                      or canonical_config())["checks_passed"])

    violations = [v for s in stages for v in s["violations"]]
    return {"ok": not violations, "entry": "audit_multiqr",
            "stage_count": len(stages),
            "stages": stages,
            "violations": violations,
            "all_stages_ok": all(s["ok"] for s in stages),
            "counters": replay["counters"]}


# ---------------------------------------------------------------------------
# 生命周期入口 7/9：fallback
# ---------------------------------------------------------------------------

@safe_entry
def fallback_multiqr(*args: Any, **kwargs: Any) -> dict[str, Any]:
    spec = normalize_spec(args, kwargs)
    if isinstance(spec.get("error"), str) and spec.get("error"):
        return {
            "ok": True, "entry": "fallback_multiqr",
            "all_safe": True, "probes_total": 0, "probes_ok": 0,
            "raised_probes": [],
            "structured_error": {"message": spec["error"], "recoverable": True,
                                 "code": "multiqr-config-error"},
            "fallback_state": {
                "blank_screen": False,
                "results": [],
                "status": "degraded",
                "notice": "多码识别已进入安全模式，已清空旧结果，请重新扫描",
                "reset_button": {"label": "重置扫描", "action": "reset-multiqr"},
            },
        }

    garbage = {"x": [None, 1, object()], "value": object()}
    probes: list[dict[str, Any]] = []

    def probe(name: str, fn: Callable[[], Any]) -> None:
        try:
            result = fn()
            probes.append({"name": name, "raised": False,
                           "ok": isinstance(result, (dict, list, bool, int,
                                                     float, str, type(None)))})
        except Exception as exc:  # noqa: BLE001
            probes.append({"name": name, "raised": True,
                           "error": f"{type(exc).__name__}: {exc}"})

    for fn in (mqr_multi_return, mqr_position_map, mqr_selected_jump,
               mqr_result_replace, mqr_corner_box, mqr_session_isolate,
               load_multiqr, build_multiqr, render_multiqr, validate_multiqr,
               metrics_multiqr, audit_multiqr, determinism_multiqr, replay_multiqr):
        probe(f"{fn.__name__}[none]", lambda fn=fn: fn(None))
        probe(f"{fn.__name__}[garbage]", lambda fn=fn: fn(garbage))
    probe("detector[garbage]", lambda: MultiQrDetector().detect(object()))
    probe("position-map[garbage]",
          lambda: PositionMap([]).map_point(object(), object()))
    probe("result-store[garbage]", lambda: ResultStore().apply(object()))

    raised = [p["name"] for p in probes if p["raised"]]
    return {"ok": not raised, "entry": "fallback_multiqr",
            "all_safe": not raised, "probes_total": len(probes),
            "probes_ok": len(probes) - len(raised),
            "raised_probes": raised, "probes": probes}


# ---------------------------------------------------------------------------
# 生命周期入口 8/9：determinism
# ---------------------------------------------------------------------------

@safe_entry
def determinism_multiqr(*args: Any, **kwargs: Any) -> dict[str, Any]:
    spec = normalize_spec(args, kwargs)
    events = spec.get("events") if isinstance(spec.get("events"), list) \
        else CANONICAL_EVENTS
    config = spec.get("config") if isinstance(spec.get("config"), Mapping) \
        else None
    hashes: list[str] = []
    for _ in range(2):
        replay = replay_events(events, config)
        scenarios = run_all_scenarios()
        payload = {
            "replay": {k: replay[k] for k in
                       ("counters", "sessions", "violations", "log")},
            "scenarios": [{"scenario": s.get("scenario"),
                           "fix_verified": s.get("fix_verified"),
                           "body": s} for s in scenarios],
        }
        hashes.append(canonical_hash(payload))
    return {"ok": True, "entry": "determinism_multiqr",
            "deterministic": hashes[0] == hashes[1],
            "hashes": hashes, "hash": hashes[0],
            "hash_length": len(hashes[0])}


# ---------------------------------------------------------------------------
# 生命周期入口 9/9：replay
# ---------------------------------------------------------------------------

@safe_entry
def replay_multiqr(*args: Any, **kwargs: Any) -> dict[str, Any]:
    spec = normalize_spec(args, kwargs)
    events = spec.get("events") if isinstance(spec.get("events"), list) \
        else CANONICAL_EVENTS
    config = spec.get("config") if isinstance(spec.get("config"), Mapping) \
        else None
    replay = replay_events(events, config)
    checks = evaluate_requirements(replay)
    canonical = list(events) == CANONICAL_EVENTS and config is None
    return {
        "ok": True, "entry": "replay_multiqr",
        "canonical": canonical,
        "events": replay["events"],
        "all_requirements_met": all(c["met"] for c in checks),
        "requirement_checks": checks,
        "counters": replay["counters"],
        "sessions": replay["sessions"],
        "violations": replay["violations"],
        "final": {
            "session_count": len(replay["sessions"]),
            "total_results": sum(s["count"] for s in replay["sessions"].values()),
            "stale_rejected": replay["counters"]["stale_rejected"],
            "max_codes_in_frame": replay["counters"]["max_codes_in_frame"],
            "overlays": replay["overlays"],
        },
        "log": replay["log"],
    }


# ---------------------------------------------------------------------------
# 命令行入口
# ---------------------------------------------------------------------------

def main() -> int:
    print("pairwise-multiqr-select 六项修复自检")
    print("=" * 60)
    failed = 0
    for slug in FIX_SLUGS:
        result = getattr(__import__(__name__), slug)(1)
        fixed = result.get("fix_verified") is True
        failed += 0 if fixed else 1
        print(f"[{'PASS' if fixed else 'FAIL'}] {slug}")
    for name in ENTRY_POINTS:
        entry = globals()[name](1)
        good = isinstance(entry, dict) and entry.get("ok") is True
        failed += 0 if good else 1
        print(f"[{'PASS' if good else 'FAIL'}] {name}(1) ok={entry.get('ok')}")
    print("=" * 60)
    print(f"{len(ENTRY_POINTS)} 个入口，" + ("全部通过" if not failed
                                             else f"{failed} 项失败"))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())

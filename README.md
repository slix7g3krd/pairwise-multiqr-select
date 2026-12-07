# pairwise-multiqr-select

## 领域

应用开发

## 主题

多码识别与结果选择

## 说明

一张画面里有三个二维码时，旧实现只能选中中间那个；结果列表按置信度
排序、槽位却按下标绑定，点击位置与结果对不上；跳转永远用
`results[0]`；连续扫描把新旧结果 append 在同一个列表里；码倾斜 30° 时
高亮仍是水平矩形；扫描结果存在模块级全局列表，会话之间串号。

六项修复：

| # | 入口 | 修复 |
|---|------|------|
| 1 | `mqr_multi_return` | 一帧返回全部码（左/中/右），每码带四角坐标 |
| 2 | `mqr_position_map` | 槽位按空间顺序绑定，点击按四角多边形命中 |
| 3 | `mqr_selected_jump` | 跳转消费选中项，内容/ID/目标同源 |
| 4 | `mqr_result_replace` | 新帧原子替换，迟到旧帧按 `stale-frame` 丢弃 |
| 5 | `mqr_corner_box` | 高亮用闭合四边形，随倾斜角变化、面积守恒 |
| 6 | `mqr_session_isolate` | 每会话独立结果、跳转日志与重置作用域 |

## 目录

- `mobile/multiqr.py`：15 个入口（6 个修复场景 + 9 个生命周期入口）
  及可复用引擎（`MultiQrDetector`、`PositionMap`、`SelectionJump`、
  `ResultStore`、`ScanSession`、`SessionRegistry`、`ReplayEngine`）
- `tests/test_multiqr.py`：15 个入口契约用例
- `tests/test_multiqr_behavior.py`：六项修复的行为用例与脏输入韧性
- `verify_multiqr.py`：不依赖 pytest 的独立自检脚本
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
python3 mobile/multiqr.py
python3 -I verify_multiqr.py
```

当前状态：全部通过。所有入口 `fn(1)` 运行内置确定性演示并返回
`{"ok": true, "fix_verified": true, ...}` 证据字典；纯标准库实现，不使用
`time.time()` / `random`，同一输入可逐字节复现。

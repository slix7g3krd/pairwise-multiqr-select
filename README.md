# pairwise-multiqr-select

## 领域

应用开发

## 主题

多码识别与结果选择

## 说明

识别按多码返回、结果按位置对应、跳转按选中项。

## 目录

- `mobile/__init__.py`
- `mobile/multiqr.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_multiqr.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。

# pairwise-chart-tooltip-zoom

## 领域

应用开发

## 主题

图表提示框与缩放联动

## 说明

命中按最近点、范围按视窗、联动按广播。

## 目录

- `web/__init__.py`
- `web/charttip.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_charttip.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。

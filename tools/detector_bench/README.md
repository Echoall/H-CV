# 检测器回归基准

主线检测器是 `detectors/hybrid.py`。本基准把 2026-12-08 已入库的真实画面（支架一轮、寝室一轮）回放给检测器，指标固定。**以后改动检测器，都必须先跑这里，而且不能比当前结果差。**

运行：`python tools/detector_bench/bench.py hybrid old_profile [--ref startup] [--out 结果.json]`

- 数据：支架（bracket）用于调参；寝室（dorm）是留出集，不许针对它调参。
- 接口：`detectors/<名字>.py` 提供 `make(ctx)`，返回的对象要有 `set_reference(frames)` 和 `detect(roi 48×640 uint8) -> (found, x)`；模块里用字符串 `K230_OPS` 说明板上要用哪些运算。
- `--ref startup`：所有片段都用开机时正常灯下的空槽作参考，模拟"开机以后灯光变了"。
- 指标的含义和选型过程见 `reports/M2-检测器选型.md`。`light_invariance` 里的 fixed+100 组中途机位变过，不可信。

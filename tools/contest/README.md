# 检测器擂台（Claude × Codex）

把真实采集的画面回放给每个检测器，按**同一套指标**打分。没有新的实采，数据全部来自 2026-12-08 已入库的录像。

运行：`python tools/contest/bench.py [检测器名 ...] [--ref startup] [--out 结果.json]`

## 规则
- **DEV = 支架这一轮（bracket）**：只能在这一组上调参。**TEST = 寝室这一轮（dorm）**：作为留出集，不许针对它调参；提交时要说明参数是按什么依据定的。
- 接口：`tools/contest/detectors/<名字>.py` 提供 `make(ctx)`，返回的对象要有：
  - `set_reference(frames)`：参数是同机位的空槽帧，可以不用；
  - `detect(roi) -> (found, x)`：输入 48×640 uint8，与板上 ROI 一致；
  - 模块级字符串 `K230_OPS`：写明每帧在板上要用哪些运算，以及哪些是 C 级的。
- 每段录像重新创建一个对象，所以段内可以保留状态。
- `--ref startup`：所有片段都用开机时正常灯下的空槽作参考，模拟"开机以后灯光变了"。

## 指标
| 键 | 含义 |
|---|---|
| detect_nonside_mean/min | 有球片段的检出率，侧光除外；−12 cm 那段球被裁掉，不计 |
| detect_side_mean | 侧光片段的检出率（侧向硬光属于灯光规格问题，单独列出） |
| false_pos | 空槽留出帧的误检数 |
| jitter_sd_px | 静止片段内 x 的标准差 |
| light_invariance | 支架 fixed 组：球不动、只换灯，扣除尺子漂移后中心的跨度（只比 normal/off/diffuse）。**fixed+100 组中途机位变过，不可信** |
| enter_exit | 寝室进出片段的首/末检出帧，与目视 25–122（从 0 起算）对比 |
| motion | 运动片段的检出率，以及相邻帧跳变 > 80 px 的次数 |

`drift.json` 是用尺刻度互相关算出的各段横向漂移，在 `light_invariance` 里扣除。

# M2 hybrid 上板验收

本轮板端实现对应提交 8a0e81b。以 Claude 更新了列池化基准的 `b7020fa` 为起点。实际板是幻尔 K230，固件 `v1.8-0-gc2d1f5c`，MicroPython 1.21.0。[固件镜像与 SHA-256](M3-单卡固件切换记录.md)

## 实现和回放

在 M1 正常入口接入 `hybrid`，新配置默认选用它，已部署的显式 `profile` 配置仍走原检测器。当前默认球径 26.8 px，ROI 内从第 0 行起取 40 行，均可由配置指定。配置选择继续进入现有标定指纹，切换检测器后需要用对应标定。

梯度用预分配图像上的偏移绘制、差分和列均值。板端列均值保留 v1.8 的向下取整。候选用整数滑窗、直方图中位数和 MAD，并保留双侧匹配。定心从每行两端 6 px 的像素和生成线性背景，取整到灰度图后使用 C 差分，再从列均值求半高外沿。滚动和固定点录像统一使用同一实现。试验文件已部署到独立的 `/sdcard/hcv/hybrid_trial`，板端读回的生效试验参数是 `(26.8, 0, 40)`。

| 回放数据 | 有无球判定 | 双方都检出 | 球心差 p95 | 绝对球心差超过 0.1 px |
|---|---|---:|---:|---:|
| 支架 | 3,123/3,123 一致 | 2,846 | 0.0300 px | 12 帧 |
| 寝室 | 2,754/2,754 一致 | 2,130 | 0.0173 px | 8 帧 |

两组都达到 99.5% 判定一致率和 0.1 px 的中心差 p95。PC 参考和板端的滑窗及双球沿评分均保留整数得分，并列时取首个最高分。双球沿采用相同的定点采样网格，再按同一规则从亚像素候选取整到定心窗口。双方共同检出的 4,976 帧，定心窗口的候选整数坐标全部一致。中心差超过 0.1 px 的帧数由 59／44 降至 12／8，最大差由 16.45／2.89 px 降至 1.53／2.68 px。剩余超过 1 px 的 5 帧在相同窗口内定心，板端灰度背景取整和 PC 浮点背景保留了各自实现。以下帧号从 0 开始，中心差衡量与 PC 参考的算法一致性。实际位置精度待独立标定。[逐帧异常及回放汇总](data/M2/hybrid-firmware-gate/implementation-replay.json)

| 回放片段 | 帧号 | 中心绝对差 (px) |
|---|---:|---:|
| 支架 independent-plus10-diffuse | 28 | 1.208 |
| 支架 independent-plus10-diffuse | 116 | 1.255 |
| 支架 independent-plus10-diffuse | 126 | 1.530 |
| 寝室 roll-rl | 8 | 2.681 |
| 寝室 roll-rl | 30 | 2.107 |

## K230 隔离 A/B

两种方法处理同一张 640×48 合成灰度 ROI，hybrid 在其中使用配置的 40 行条带。空槽、有球各测 60 轮。每轮仅关闭自动 GC，用 `gc.mem_free()` 测完整检测入口的堆消耗。p95 使用最近秩，覆盖检测入口。这组基线采于并列候选修正前，板端仅收紧了搜索区间右端的开闭规则。修正后的整条相机和跟踪路径另由长跑验证。

| 方法 | 空槽 p95 | 空槽分配 | 有球 p95 | 有球分配 |
|---|---:|---:|---:|---:|
| profile | 3.105 ms | 704 B | 4.758 ms | 1,120–1,152 B |
| hybrid | 2.016 ms | 64 B | 4.737 ms | 928 B |

[实板 A/B 日志](data/M2/hybrid-firmware-gate/detector-ab.log) · [部署预检](data/M2/hybrid-firmware-gate/longrun-preflight.log) · [1080p60 试验配置](data/M2/hybrid-firmware-gate/longrun-config.json)

## 1080p60 实板长跑

板卡重新上电后通过 USB 启动隔离试验目录。GC2093 以 1920×1080@60 运行，检测流为 640×360 灰度，采集跨度 610.012 秒。板端正常退出，USB 版本可读，部署源文件 SHA-256 与上传前记录一致。提交与部署文件仅有 Git 换行格式和末尾空行差异。

| 验收项 | hybrid | 同模式 profile 历史对照 | 判定 |
|---|---:|---:|---|
| 连续采集至少 610 秒 | 610.012 s | 610.009 s | PASS |
| 全流程处理 p95 ≤ 6 ms | 3.918 ms | 5.662 ms | PASS |
| GC 次数及累计停顿不超过 profile | 20 次，489.484 ms | 20 次，988.163 ms | PASS |
| 独立检测入口分配不超过 profile | 空槽 64 B，有球 928 B | 空槽 704 B，有球 1,120–1,152 B | PASS |
| 逐帧有无球一致率 ≥ 99.5%，中心差 p95 ≤ 0.1 px | 100%，0.0300／0.0173 px | PC hybrid 参考 | PASS |
| 自动测试 | 463 项通过 | — | PASS |

处理 p95 取各采样窗口的最大 p95，涵盖检测、映射、跟踪和组帧，采集及 UART 写入单列。两轮各处理 34,789 帧，hybrid 的 GC 最长单次停顿为 26.604 ms，profile 为 50.087 ms。长跑未保存画面，hybrid 记录到的检测和 VALID 都为 0，状态为未标定。有球路径的用时和分配来自同一合成条带的 A/B 探针。真实上车场景、有球长期跟踪及毫米误差须由后续正式标定验证。

[hybrid 串口原始日志](data/M2/hybrid-firmware-gate/hybrid-longrun.log) · [两轮重算指标](data/M2/hybrid-firmware-gate/hybrid-longrun-metrics.json) · [profile 历史原始日志](data/M1/1080p60-dorm/longrun.log) · [结束后的 USB 读回](data/M2/hybrid-firmware-gate/hybrid-longrun-after-info.log) · [部署源文件的板端 SHA-256](data/M2/hybrid-firmware-gate/hybrid-longrun-board-sha256.log)

旧验收口径的单独验证保留在[固件接口检查](M2-hybrid固件接口检查.md)。本轮采用 [Issue #6 更新后的验收标准](https://github.com/Echoall/H-CV/issues/6#issuecomment-7518649189)。

## 重算和验收命令

在 hybrid 工作树运行回放、测试及长跑复算。GC 次数为各日志中 gc_us 大于 0 的回合数，累计停顿对应 inter_round_gc_us。

```powershell
python tools/detector_bench/compare_board_hybrid.py
python -m pytest -q
python -m tools.analysis.m1_board reports/data/M2/hybrid-firmware-gate/hybrid-longrun.log
python -m tools.analysis.m1_board reports/data/M1/1080p60-dorm/longrun.log
```

现场工作树用 USB 运行。本轮已有备份且试验目录已部署。每次正式 1080p60 长跑先完成新一轮完全断电重接，保持相机、轨道、球和灯原位。

```powershell
python tools/board/board.py run ../H-CV-hybrid/tools/board/m2_hybrid_ab_probe.py --timeout 18 --stream
python tools/board/board.py run ../H-CV-hybrid/tools/board/m2_hybrid_longrun.py --timeout 660 --stream --log hybrid-longrun.log
python tools/board/board.py info
```

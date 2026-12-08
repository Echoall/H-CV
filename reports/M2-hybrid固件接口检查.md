# M2 hybrid 上板的固件接口检查

2026-12-08，以 `origin/main` 的 `5a711ae` 为基线。幻尔 K230 运行 CanMV `v1.8-0-gc2d1f5c`、MicroPython 1.21.0，镜像及校验见[固件切换记录](M3-单卡固件切换记录.md)。探针使用 640×40 合成条带和固定参数，以 USB 执行。未启动相机、串口或读取项目配置。

| 操作 | 单次 MicroPython 堆消耗 | `heap_lock` 下重试 |
|---|---:|---|
| `crop(..., alloc=ALLOC_REF, data=预分配缓冲)` | 64 B | MemoryError |
| `difference` | 0 B | 通过 |
| `mean_pooled(..., alloc=ALLOC_REF, data=预分配缓冲)` | 64 B | MemoryError |
| 在预分配图像上执行 `draw_image` 水平移一像素 | 0 B | 通过 |

像素缓冲已预分配，仍会为 `crop` 和 `mean_pooled` 的返回对象消耗堆空间。[CanMV 图像 API 手册](https://www.kendryte.com/k230_canmv/en/main/api/openmv/image.html)

实板池化输入的三列是 (0,1)、(1,2)、(254,255)，输出 [0, 1, 254]。PC 参考保留列均值的小数。只在 PC 参考的梯度列均值处加入向下取整，其他逻辑完全相同，复跑基准中所有 5,877 帧。空槽按基准用第 60 帧之后的帧。

| 数据 | 总帧 | 判定不同 | 双方均检出 | 其中中心差超过 0.1 px |
|---|---:|---:|---:|---:|
| 支架 | 3,123 | 114 | 2,732 | 110 |
| 寝室 | 2,754 | 71 | 2,062 | 173 |

有无球一致率为 5,692／5,877（96.85%），门槛为 99.5%。双方都检出时仍有 283 帧中心差超过 0.1 px。替换为四舍五入也未通过，仅作诊断对照。上述结果属于使用实拍录像的离线误差复现。当前指定固件调用序列两项门槛均未通过，故还未进入生产入口集成、1080p60 长跑或推送阶段。

[实板原始日志](data/M2/hybrid-firmware-gate/heap-probe.log) · [板端 USB 复查](data/M2/hybrid-firmware-gate/after-info.log) · [回放结果](data/M2/hybrid-firmware-gate/pool-precision-replay.log)

在已登记备份的现场工作树执行探针后复查 USB。

```powershell
python tools/board/board.py run ../H-CV-hybrid/tools/board/m2_hybrid_firmware_probe.py --timeout 12 --stream
python tools/board/board.py info
```

在 hybrid 工作树执行回放。

```powershell
python reports/data/M2/hybrid-firmware-gate/pool-precision-replay.py
```

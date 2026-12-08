# M2 USB 同步录像与 BALL · 2026-12-08

放球与拿球的现场向导复用 M1 的 `observe_ball`。它在同一次循环取得当前图像和刚写向 UART 的原始 19 字节 BALL。每条记录包含一份报文和同一帧的灰度轨道 ROI。短时数据存入预分配缓冲；释放相机后写入板卡，再通过 USB 取回。无需给 UART 接线。主机检查包头长度、CRC 和 SEQ，并导出同编号的 ROI 视频与逐帧 CSV。CSV 用低 16 位采集时钟求相邻间隔，绕回时仍能计算相对时间。

转场测试默认四声低音提示，板端抓取约 1 秒前置帧后发开始标记。电脑播放高音，用户开始放球或拿球。一次捕获约 9 秒，结束标记再播放高音。操作者查看视频实际动作帧，验收从该帧数起。主机音讯和 USB 调度延迟不进入帧数计算。

| 验项 | 实测 |
|---|---|
| 1080p60、640×360 检测的板上同步输送 | PASS。约 2 秒，115 帧同序配对，115 个 BALL CRC 和序号均正确，ROI 160×12，帧跨度 1,997 ms，最大间隔 19 ms。开始标记第 59 帧，结束第 114 帧（从 0 起计） |
| 清理 | PASS。USB 取回后再次读取固件为 v1.8-0-gc2d1f5c |
| 向导演练 | 合成数据验证四低两高、帧号递增回绕和边界，进球含起始帧第 3 帧，出球第 9 帧 |
| 真实响应 | 待测。静态烟测没有操作钢球，板上缺正式标定，所以 115 帧的 `CALIB_OK` 与 `VALID` 都为 0 |

[原始配对包](data/M2/dorm-1080p60-usb-pair/capture.bin) SHA-256 为 `ae7b0ba0c9f669b18b8fbcdFdd4e785045971f6a394352645c89e2b683e196b7`（不区分大小写）。另附 [复制报文的板端日志](data/M2/dorm-1080p60-usb-pair/board.log)、[逐帧 CSV](data/M2/dorm-1080p60-usb-pair/ball.csv) 和 [ROI 首帧](data/M2/dorm-1080p60-usb-pair/roi-first.png)。

```powershell
python tools/analysis/m1_ball_evidence.py reports/data/M2/dorm-1080p60-usb-pair/capture.bin path/to/decoded
python -m pytest -q tests/test_m2_wizard.py
```

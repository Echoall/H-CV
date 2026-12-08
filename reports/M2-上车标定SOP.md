# M2 上车标定 SOP 草稿

适用配置为幻尔 K230 v1.8、GC2093 1080p60 全幅、640×360 灰度检测。寝室的静态和滚球数据用于方法预演。最终标定在装车后的实际位置和灯况下采集。

1. 固定相机、球槽、纸尺和灯。清空球槽，在取景中确认实体 0 是摆杆中心，正向为控制机构端。画面在 ±120 mm 两端都应容得下整颗球，并留出余量。手机水平仪原地掉头 180° 读两次，按同一物理方向记录符号后取平均，要求绝对值 ≤0.2°。
2. 用空槽拍参考图和背景剖面。框住真正的尺条长刻度，核对刻度 0 和两端，确认编号后才开始验零。把球心放在实体 0，至少 100 帧有效，平均位置绝对值 <3 mm 才保存标定。
3. 新放置三次，依次核对 0、−100、+100 mm。每点 ≥100 个 `VALID`，平均误差的绝对值 ≤2 mm，另记标准差。记录传感器配置、ROI、光照、角度、每点照片、板上 `calib_id` 和 `CALIB_OK`。任一点失败先复核机位和尺条，再重新标定。
4. 结构、相机位置、ROI 或镜像状态发生变化时，重复前述步骤。开跑前确认 `CALIB_OK=1`，并核对当前 ID 对应本车的位置标定。

## 寝室方法对照

同一机位保留实体尺和球槽，先完成尺标方案，再完成摆球方案。摆球方案用球心实际位置建立锚点，随后重新摆放七点采独立验证数据。用 `--compare-with` 把两套 LUT 应用于同一批验证像素，比较两端与中心的有符号误差以及两套 LUT 的位置差。尺面和球心高度差可能造成沿位置变化的透视误差，最终以采样分布为准。

记录从开始空槽准备到独立验零成功的总耗时，同时保留每项的日志时间和重试次数。只有同一机位和配置的实采对照可以填入耗时和误差结论。

上板使用同一份 1080p60 预设。在 Windows PowerShell 把 `$angle` 设为两次实测的平均角度，并按板卡的实际串口填写 `--port`。两次采集之间保持机位、灯位、纸尺、ROI 和配置不动。

```powershell
$config = '/sdcard/hcv/m1_v18_1080p60'
python tools/calib/m2_field.py station/logs/m2-method-ruler --port COM3 --level-deg $angle --config-directory $config --method-only
python tools/calib/m2_field.py station/logs/m2-method-ball --port COM3 --level-deg $angle --config-directory $config --method-only --calib-mode ball --compare-with station/logs/m2-method-ruler/calib.json
```

`--method-only` 在本地保存过了验零的 LUT。比较数据在 `lut-comparison.json`，标定耗时在 `calibration-timing.json`。板上验零读临时文件，正式的 `/sdcard/hcv/calib.json` 由正式标定流程更新。

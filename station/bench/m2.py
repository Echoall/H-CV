"""Operator-led M2 calibration and field acceptance with a saved partial report."""

import argparse
from contextlib import nullcontext
from datetime import datetime
import json
from pathlib import Path
import subprocess

from tools.calib import m2_field as field
from station.bench import bench, m1_v18
from tools.board.board import image_matches


def wizard(output, simulate=False, port="auto", *, replay_bracket=False, ruler_geometry=False):
    output.mkdir(parents=True, exist_ok=False)
    measurements = output / "measurements"
    simulate = simulate or replay_bracket
    summary = dict(simulation=simulate, complete=False, passed=False, step="电脑与板子自检")
    try:
        if simulate:
            from tools.analysis.m2_field_replay import rehearsal
            if replay_bracket:
                from tools.analysis.m2_field_replay import bracket_rehearsal
                session = bracket_rehearsal(output)
            else:
                session = rehearsal(output)
        else:
            session = nullcontext()
        with session:
            print("本轮按提示固定相机、摆球和切灯。每次准备好再按回车。结果保存在", output)
            try:
                info = subprocess.run(field.board_command(port, "info"), check=True, timeout=20,
                                      capture_output=True, text=True, encoding="utf-8", errors="replace")
            except subprocess.SubprocessError as exc:
                raise RuntimeError("20 秒内未确认板子响应，采集还没开始。请保留本轮报告。") from exc
            summary["step"] = "输入水平仪角度"
            angle = float(input("请输入尺面实测角度（度，允许 −0.2 至 +0.2） > "))
            if not abs(angle) <= 0.2:
                raise ValueError("请先把尺面调平至 ±0.2° 内")
            summary["level_deg"] = angle
            options = {}
            if replay_bracket:
                options.update(config_directory=field.HYBRID_CONFIG_DIR, calib_mode="ball", hybrid_setup=True)
            elif not simulate:
                if not image_matches(info.stdout, "v1.8"):
                    raise RuntimeError("正式标定需要幻尔 K230 v1.8")
                summary["step"] = "部署幻尔 v1.8 标定依赖"
                run = bench.Run(output / "deployment", {"id": "m2-v18", "title": "v1.8 标定依赖"}, False)
                geometry_options = {"ruler_geometry": True} if ruler_geometry else {}
                directory = m1_v18.prepare(run, board_command=field.board_command(port), mode="1080p60",
                                           config_directory="m2_ruler" if ruler_geometry else "m2_hybrid",
                                           **geometry_options)
                options.update(config_directory=directory, calib_mode="ball", hybrid_setup=True,
                               **geometry_options)
                field.write_json(output / "board-info.json", {"info": info.stdout})
                summary["verified_image"] = "v1.8"
            summary.update(options)
            summary["step"] = "搭台、摆球标定、七点、光照、进出球、有球长跑"
            passed = field.field_run(port, measurements, None, angle, **options)
            summary.update(complete=True, passed=passed, step="全部采集完毕")
    except (EOFError, KeyboardInterrupt, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        summary["error"] = str(exc) or type(exc).__name__
    finally:
        path = measurements / "results.json"
        results = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        summary["cases"] = {name: row["passed"] for name, row in results.items()}
        field.write_json(output / "summary.json", summary)
        status = "全部通过" if summary["passed"] else ("有项目未达标" if summary["complete"] else "未完成")
        text = [f"# M2 {'电脑模拟' if simulate else '现场'}", "", f"{status}，已记录 {len(results)} 项。",
                summary.get("error", ""), "", "详见 measurements/results.csv。" if results else "本轮尚无测量数据。"]
        insertion = results.get("insertion", {})
        frames = insertion.get("frames_including_change")
        if insertion:
            number = f"{frames} 帧（含球首次入画）" if frames is not None else "未确认有效帧变化"
            verdict = "通过" if insertion["passed"] else "未达到验收条件"
            text.extend(["", f"M1 真球进入后 VALID=1（上限 3 帧）记录为 {number}，{verdict}。"])
        (output / "summary.md").write_text("\n".join(text) + "\n", encoding="utf-8")
        print(status, summary.get("error", ""), output)
    return 0 if summary["passed"] else 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--simulate", action="store_true", help="尺标合成演练")
    modes.add_argument("--replay-bracket", action="store_true", help="用支架实拍素材演练 hybrid 向导")
    modes.add_argument("--ruler-geometry", action="store_true", help="现场动态尺标标定")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--port", default="auto")
    args = parser.parse_args()
    path = args.output or Path(__file__).resolve().parent / "runs" / (
        datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-m2")
    raise SystemExit(wizard(path, args.simulate, args.port, replay_bracket=args.replay_bracket,
                           ruler_geometry=args.ruler_geometry))

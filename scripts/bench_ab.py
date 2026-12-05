#!/usr/bin/python3 -B
"""Paired A/B wall-time benchmark with load labels and an optional quality gate.

A case file (JSON) names two argv lists, "before" and "after", that make the same deliverable, and optional
"quality": {"reference": path or null, "before_output": path, "after_output": path, "kind": "video"|"image",
"scale": "WxH"}. Runs are interleaved (ABAB...) so drifting machine load hits both sides alike; each run records
the 1-minute load average and memory-pressure free percent before it starts. The report gives medians, the
per-pair ratio after/before with a bootstrap 95% interval, and, for quality, VMAF, PSNR-Y and SSIM of each side
against the reference plus the handoff's limits (dVMAF >= -0.10, dPSNR-Y >= -0.05 dB, dSSIM >= -0.00001,
size <= 1.02x). A gain is "proved" only when the whole interval is below 1 and every quality limit holds.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

FFMPEG = os.environ.get("BENCH_FFMPEG", "/opt/homebrew/bin/ffmpeg")
LIMITS = {"vmaf": -0.10, "psnr_y": -0.05, "ssim": -0.00001, "size_ratio": 1.02}


def load_label():
    one = os.getloadavg()[0]
    free = None
    try:
        out = subprocess.run(["/usr/bin/memory_pressure"], capture_output=True, text=True, timeout=20).stdout
        match = re.search(r"free percentage:\s*(\d+)%", out)
        free = int(match.group(1)) if match else None
    except (OSError, subprocess.TimeoutExpired):
        pass
    return {"load1": round(one, 2), "memory_free_percent": free}


def run_once(argv, outputs):
    for path in outputs:
        if path and Path(path).exists():
            Path(path).unlink()
    started = time.perf_counter()
    result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    wall = time.perf_counter() - started
    if result.returncode:
        raise RuntimeError("command failed: " + " ".join(argv)[:500] + "\n" + result.stderr[-2000:])
    return wall


def bootstrap(ratios, rounds=4000, seed=20261205):
    rng = random.Random(seed)
    medians = sorted(statistics.median(rng.choice(ratios) for _ in ratios) for _ in range(rounds))
    return medians[int(0.025 * rounds)], medians[int(0.975 * rounds) - 1]


def metrics(distorted, reference, kind, scale):
    """VMAF (video only), PSNR-Y and SSIM of distorted against reference, both scaled to the same size."""
    w, h = scale.split("x")
    prep = f"scale={w}:{h}:flags=bicubic,format=yuv420p,setsar=1"
    graph = (f"[0:v]{prep},setpts=PTS-STARTPTS[d];[1:v]{prep},setpts=PTS-STARTPTS[r];"
             "[d]split=3[d1][d2][d3];[r]split=3[r1][r2][r3];"
             "[d1][r1]psnr=stats_file=-[p];[d2][r2]ssim[s];")
    if kind == "video":
        graph += "[d3][r3]libvmaf=n_threads=4:log_fmt=json:log_path=/dev/stdout[v];[p][s][v]concat=n=3:v=1[o]"
    else:
        graph = graph.replace("split=3", "split=2").replace("[d1][d2][d3]", "[d1][d2]").replace("[r1][r2][r3]", "[r1][r2]")
        graph += "[p][s]concat=n=2:v=1[o]"
    argv = [FFMPEG, "-nostdin", "-hide_banner", "-i", str(distorted), "-i", str(reference),
            "-filter_complex", graph, "-map", "[o]", "-f", "null", "-"]
    result = subprocess.run(argv, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError("metrics failed: " + result.stderr[-2000:])
    text = result.stderr + result.stdout
    psnr = re.findall(r"PSNR y:([0-9.]+|inf)", text)
    ssim = re.findall(r"SSIM Y:([0-9.]+)", text)
    vmaf = re.findall(r"VMAF score: ([0-9.]+)", text)
    value = {"psnr_y": float(psnr[-1]) if psnr and psnr[-1] != "inf" else (99.0 if psnr else None),
             "ssim": float(ssim[-1]) if ssim else None}
    if kind == "video":
        value["vmaf"] = float(vmaf[-1]) if vmaf else None
    return value


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("case", type=Path)
    parser.add_argument("--pairs", type=int, default=7)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    case = json.loads(args.case.read_text())
    sides = {"before": case["before"], "after": case["after"]}
    outs = {"before": case.get("before_outputs", []), "after": case.get("after_outputs", [])}
    report = {"schema_version": 1, "case": str(args.case), "name": case.get("name"), "argv": sides,
              "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "pairs": [], "warmup": args.warmup,
              "host": {"cpu": subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True).stdout.strip(),
                       "ffmpeg": FFMPEG}}
    for _ in range(args.warmup):
        for side in ("before", "after"):
            run_once(sides[side], outs[side])
    for index in range(args.pairs):
        order = ("before", "after") if index % 2 == 0 else ("after", "before")
        row = {"order": list(order)}
        for side in order:
            row[side + "_label"] = load_label()
            row[side] = round(run_once(sides[side], outs[side]), 4)
        row["ratio"] = round(row["after"] / row["before"], 5)
        report["pairs"].append(row)
        args.output.write_text(json.dumps(report, indent=1))
    ratios = [p["ratio"] for p in report["pairs"]]
    low, high = bootstrap(ratios)
    loads = [p[s + "_label"]["load1"] for p in report["pairs"] for s in ("before", "after")]
    report["summary"] = {"before_median_s": round(statistics.median(p["before"] for p in report["pairs"]), 4),
                         "after_median_s": round(statistics.median(p["after"] for p in report["pairs"]), 4),
                         "ratio_median": round(statistics.median(ratios), 5), "ratio_ci95": [round(low, 5), round(high, 5)],
                         "time_saved_percent": round((1 - statistics.median(ratios)) * 100, 2),
                         "load1_min_max": [min(loads), max(loads)], "speed_proved": high < 1}
    quality = case.get("quality")
    if quality:
        ref = quality.get("reference")
        before_out, after_out = Path(quality["before_output"]), Path(quality["after_output"])
        q = {"before": metrics(before_out, ref or before_out, quality.get("kind", "video"), quality["scale"]),
             "after": metrics(after_out, ref or before_out, quality.get("kind", "video"), quality["scale"]),
             "reference": ref or "before output", "size_before": before_out.stat().st_size, "size_after": after_out.stat().st_size}
        q["size_ratio"] = round(q["size_after"] / q["size_before"], 5)
        deltas = {k: round(q["after"][k] - q["before"][k], 6) for k in ("vmaf", "psnr_y", "ssim") if q["after"].get(k) is not None}
        q["deltas"] = deltas
        q["limits"] = LIMITS
        q["quality_passed"] = all(deltas[k] >= LIMITS[k] for k in deltas) and q["size_ratio"] <= LIMITS["size_ratio"]
        report["quality"] = q
        report["summary"]["proved"] = report["summary"]["speed_proved"] and q["quality_passed"]
    else:
        report["summary"]["proved"] = report["summary"]["speed_proved"]
    report["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    args.output.write_text(json.dumps(report, indent=1))
    print(json.dumps(report["summary"] | ({"quality": report["quality"]["deltas"], "size_ratio": report["quality"]["size_ratio"],
                                           "quality_passed": report["quality"]["quality_passed"]} if quality else {})))


if __name__ == "__main__":
    sys.exit(main())

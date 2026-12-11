#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wavecage_run 的测试桩：无 C++ 工具链时模拟原生二进制的 kv 输出协议。

数值按 cpp/src/casebook.cpp 的门限手工标定：
- cfl_hot / cfl_bypass：稳定比超门（烫手稳定比红）；旁路工况门被跳过。
- oob_drill：净化编译下触发 AddressSanitizer 并以非零码退出（越界安检红）。
- 其余工况：四门同过、安检净。
桩件与被测后端分目录存放，仅经 WAVECAGE_BIN 环境变量注入路径。
"""
import sys

# (id, 标题, cfl, cfl_ok, drift, drift_ok, err, err_ok, oob, bypass)
CASES = {
    "pluck_safe": ("轻拨安全弦", 0.32, True, 0.004, True, 0.0021, True, False, False),
    "sine_safe": ("正弦安全弦", 0.32, True, 0.006, True, 0.0018, True, False, False),
    "sine_mode2": ("二阶正弦弦", 0.29, True, 0.008, True, 0.0027, True, False, False),
    "long_slow": ("长弦慢波", 0.24, True, 0.011, True, 0.0090, True, False, False),
    "free_right": ("右端松弛弦", 0.32, True, 0.009, True, 0.0150, True, False, False),
    "cfl_hot": ("稳定比烫手", 1.60, False, 0.012, True, 0.0060, True, False, False),
    "cfl_bypass": ("稳定比旁路演练", 1.60, True, 0.012, True, 0.0060, True, False, True),
    "oob_drill": ("越界写演练", 0.32, True, 0.010, True, 0.0400, True, True, False),
    "fine_mesh": ("细网格弦", 0.32, True, 0.005, True, 0.0012, True, False, False),
    "short_burst": ("短促拨弦", 0.36, True, 0.008, True, 0.0070, True, False, False),
}


def main() -> int:
    case_id = "pluck_safe"
    asan_build = "--sanitize" in sys.argv or "--asan-build" in sys.argv
    for i, a in enumerate(sys.argv):
        if a == "--case" and i + 1 < len(sys.argv):
            case_id = sys.argv[i + 1]
    if case_id not in CASES:
        print(f"未知工况: {case_id}", file=sys.stderr)
        return 2

    title, cfl, cfl_ok, drift, drift_ok, err, err_ok, oob, bypass = CASES[case_id]
    if bypass:
        cfl_ok = True  # 旁路坏路径：门被跳过，但真实稳定比依旧超标
    time_ok = True
    overall = cfl_ok and drift_ok and err_ok and time_ok and not oob

    if asan_build and oob:
        print("=================================================================")
        print("ERROR: AddressSanitizer: heap-buffer-overflow on address 0x6020")
        print(f"    #{0} 0x000000 in wavecage::Grid::poison_oob_write() grid.cpp")
        print("SUMMARY: AddressSanitizer: heap-buffer-overflow")
        sys.stderr.write("AddressSanitizer: aborting\n")
        return 66

    rows = [
        ("工况编号", case_id),
        ("工况标题", title),
        ("总通过", "是" if overall else "否"),
        ("空间步", 0.015625),
        ("时间步", 0.004),
        ("稳定比", cfl),
        ("稳定比通过", "是" if cfl_ok else "否"),
        ("初能量", 0.125),
        ("末能量", 0.125 * (1.0 + drift)),
        ("能量漂移", drift),
        ("能量通过", "是" if drift_ok else "否"),
        ("最大对照误差", err),
        ("二范对照误差", err * 0.4),
        ("对照通过", "是" if err_ok else "否"),
        ("耗时毫秒", 12.5),
        ("耗时通过", "是" if time_ok else "否"),
        ("净化编译", "是" if asan_build else "否"),
        ("越界写", "是" if oob else "否"),
        ("格点数", 40),
        ("摘要", ("工况「%s」四门同过" % title) if overall else
         ("工况「%s」未齐；稳定比红" % title) if not cfl_ok else
         ("工况「%s」未齐；触发越界写" % title)),
        ("位移表", ",".join(f"{0.01 * (i % 7):.5f}" for i in range(24))),
    ]
    for k, v in rows:
        print(f"{k}={v}")
    return 0 if overall else 1


if __name__ == "__main__":
    raise SystemExit(main())

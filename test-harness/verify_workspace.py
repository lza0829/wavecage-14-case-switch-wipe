# -*- coding: utf-8 -*-
"""工作区级直测（仅标准库）：不经过 HTTP，直接驱动 WaveWorkspace。

与 acceptance_switch.py 同源场景，用于在缺少 FastAPI 时先行验证：
按工况分存、红证不抹、新轮独立成行、时间戳不重叠、演练不篡改历史、落盘重建。
运行：python3 -I verify_workspace.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[0] / "backend"))

from app.workspace import WaveWorkspace  # noqa: E402

FAILURES: list[str] = []


def check(cond: bool, label: str) -> None:
    print(f"  [{'过' if cond else '红'}] {label}")
    if not cond:
        FAILURES.append(label)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="wavecage-ws-"))
    stub = HERE / "fake_wavecage_run.py"
    stub.chmod(0o755)
    os.environ["WAVECAGE_BIN"] = str(stub)

    ws = WaveWorkspace(tmp)
    ws.ensure_builds()

    print("剧本甲（工作区级）：红 → 邻绿 → 折返红证在 → 新轮独立")
    hot, neigh = "cfl_hot", "sine_safe"
    r = ws.solve(hot, 15000)
    check(r["稳定比通过"] is False, "甲1 烫手工况稳定比红")
    st_hot = ws.case_state(hot)
    red = st_hot.历史[-1]
    red_stamp, red_seq = red.时间戳, red.序号
    check(red.有红证 and "稳定比红" in red.轮次行, "甲2 红证行带稳定比红")

    ws.archive_snapshot(hot, "离开烫手工况")
    rn = ws.solve(neigh, 15000)
    check(rn["总通过"] is True, "甲3 邻工况求解为绿")
    check(ws.latest_solve(hot)["稳定比通过"] is False, "甲4 原工况最近轮未被邻绿覆盖")
    check(ws.latest_solve(neigh)["稳定比通过"] is True, "甲5 邻工况持自己的绿轮")
    check(len(ws.case_state(hot).历史) == 1, "甲6 邻工况动作未给原工况加轮")

    ws.archive_snapshot(neigh, "离开邻工况")
    back = ws.case_state(hot)
    same = next(x for x in back.历史 if x.序号 == red_seq)
    check(same.时间戳 == red_stamp and "稳定比红" in same.轮次行, "甲7 折返后红证时间戳与原文仍在")

    time.sleep(0.012)
    ws.solve(hot, 15000)
    again = ws.case_state(hot)
    check(len(again.历史) == 2, "甲8 重跑仅追加一轮")
    stamps = [x.时间戳 for x in again.历史]
    check(len(set(stamps)) == 2 and stamps[0] == red_stamp, "甲9 新旧时间戳互不重叠")
    check(again.历史[0].有红证 and again.历史[1].有红证, "甲10 两轮各自独立成行（未揉合）")
    check(again.历史[0].轮次行 != again.历史[1].轮次行, "甲11 两行摘要文本各自独立")

    print("剧本乙（工作区级）：绿 → 邻工况红演练 → 折返绿在 → 演练不篡改历史")
    green, oob = "fine_mesh", "oob_drill"
    g = ws.solve(green, 15000)
    check(g["总通过"] is True, "乙1 细网格弦为绿")
    gstamp, gseq = ws.case_state(green).历史[-1].时间戳, ws.case_state(green).历史[-1].序号
    ws.archive_snapshot(green, "离开绿工况")

    d_oob = {
        "编号": "drill_oob_red", "标题": "越界安检红", "工况": oob,
        "要安检": True, "期望总通过": False, "期望安检净": False,
    }
    out_oob = ws.drill(d_oob, 15000, 30000)
    check(out_oob["演练通过"] is True, "乙2 越界安检红演练判过")
    check(out_oob["安检"]["安检净"] is False, "乙3 净化安检非净（红）")
    check(any("安检红" in x.轮次行 for x in ws.case_state(oob).历史), "乙4 安检红证留痕")

    d_hot = {
        "编号": "drill_hot_cfl", "标题": "烫手稳定比", "工况": hot,
        "要安检": False, "期望总通过": False, "期望稳定比红": True,
    }
    check(ws.drill(d_hot, 15000, 30000)["演练通过"] is True, "乙5 烫手稳定比演练判过")

    red_snapshot = [
        (x.序号, x.时间戳, x.轮次行)
        for cid in (hot, oob)
        for x in ws.case_state(cid).历史
        if x.有红证
    ]
    d_cmp = {
        "编号": "drill_compare", "标题": "对照合取", "工况": "sine_safe",
        "要安检": False, "期望总通过": True,
    }
    ws.drill(d_cmp, 15000, 30000)
    red_after_cmp = [
        (x.序号, x.时间戳, x.轮次行)
        for cid in (hot, oob)
        for x in ws.case_state(cid).历史
        if x.有红证
    ]
    check(red_snapshot == red_after_cmp, "乙6 对照合取演练未篡改任何历史红态行")

    d_eng = {
        "编号": "drill_energy", "标题": "能量漂移门", "工况": "fine_mesh",
        "要安检": False, "期望总通过": True,
    }
    ws.drill(d_eng, 15000, 30000)
    red_stamps_now = {
        x.时间戳 for cid in (hot, oob) for x in ws.case_state(cid).历史 if x.有红证
    }
    check({s for _, s, _ in red_after_cmp} <= red_stamps_now, "乙7 能量漂移门演练未抹去红态时间戳")

    d_clean = {
        "编号": "drill_asan_clean", "标题": "安检净跑", "工况": "sine_safe",
        "要安检": True, "期望总通过": True, "期望安检净": True,
    }
    out_clean = ws.drill(d_clean, 15000, 30000)
    check(out_clean["演练通过"] is True and out_clean["安检"]["安检净"] is True, "乙8 安检净跑为净绿")

    ws.archive_snapshot(oob, "离开越界工况")
    gback = ws.case_state(green)
    old = next(x for x in gback.历史 if x.序号 == gseq)
    check(old.时间戳 == gstamp and not old.有红证, "乙9 折返后原绿态轮次原样犹存")
    check(ws.latest_solve(green)["总通过"] is True, "乙10 闸列数据源仍读本工况绿轮")

    time.sleep(0.012)
    ws.solve(green, 15000)
    gagain = ws.case_state(green)
    g_stamps = [x.时间戳 for x in gagain.历史]
    check(len(set(g_stamps)) == len(g_stamps), "乙11 绿工况各轮时间戳互不重叠")
    check(all(not x.有红证 for x in gagain.历史), "乙12 绿工况历史不掺红行")

    print("班次与落盘")
    check(ws.stats.solve_count >= 6, f"丙1 求解班次增长（{ws.stats.solve_count}）")
    check(ws.stats.asan_count >= 2, f"丙2 安检班次增长（{ws.stats.asan_count}）")
    check(ws.stats.drill_count >= 5, f"丙3 演练班次增长（{ws.stats.drill_count}）")
    check(len(ws.drill_log) == 5, "丙4 演练档案五条齐全")
    check((tmp / "data-run" / "rounds.jsonl").exists(), "丙5 轮次落盘")
    check(len(ws.archive_tail()) >= 4, "丙6 每次切册均有归档")

    # 导出文本与历史行一致
    ex = ws.case_export(hot)
    check(all(r.轮次行 in ex["文本"] for r in ws.case_state(hot).历史), "丙7 导出文本覆盖全部历史行")
    check(ex["红证数"] == len(ws.case_state(hot).历史), "丙8 红证计数准确")

    print("重启重建")
    ws2 = WaveWorkspace(tmp)
    check(len(ws2.case_state(hot).历史) == len(ws.case_state(hot).历史), "重1 红工况历史重建")
    check(len(ws2.drill_log) == 5, "重2 演练档案重建")
    check(ws2.stats.drill_count == ws.stats.drill_count, "重3 班次计数重建")
    h2 = ws2.case_state(hot)
    check(all(a.时间戳 == b.时间戳 for a, b in zip(h2.历史, ws.case_state(hot).历史)),
          "重4 时间戳重建后不变")
    check(ws2.latest_solve(hot)["稳定比通过"] is False, "重5 最近轮指针重建正确")

    print("\n" + ("工作区级全部判定通过 ✅" if not FAILURES else f"失败 {len(FAILURES)} 项 ❌"))
    for f in FAILURES:
        print("  -", f)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())

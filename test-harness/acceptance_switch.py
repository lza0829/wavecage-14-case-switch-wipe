# -*- coding: utf-8 -*-
"""弦册切换红证留痕验收：剧本甲 + 剧本乙（通过 HTTP 跑真实 FastAPI 路由）。

判定口径（题面）：
- 红态现场：切回原工况后既有红态证据被抹除。
- 绿态现场：往返切册后既有证据依旧可查，且新跑轮次独立成行、时间戳互不重叠。
运行：WAVECAGE_BIN=<桩二进制> python3 -I acceptance_switch.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
# -I 隔离模式不读 PYTHONPATH，依赖目录在此显式入栈（仅本地验收用，生产走容器 requirements）。
_PYLIBS = Path(__file__).resolve().parents[1] / ".pylibs"
if _PYLIBS.exists():
    sys.path.insert(0, str(_PYLIBS))

# 用独立临时根，保证每次验收从空账册开始。
_TMP = tempfile.mkdtemp(prefix="wavecage-accept-")
os.environ["弦笼目录"] = _TMP
_STUB = Path(__file__).with_name("fake_wavecage_run.py")
_STUB.chmod(0o755)
os.environ.setdefault("WAVECAGE_BIN", str(_STUB))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

FAILURES: list[str] = []


def check(cond: bool, label: str) -> bool:
    print(f"  [{'过' if cond else '红'}] {label}")
    if not cond:
        FAILURES.append(label)
    return cond


def post(client: TestClient, path: str, body: dict) -> dict:
    r = client.post(path, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def get(client: TestClient, path: str) -> dict:
    r = client.get(path)
    assert r.status_code == 200, r.text
    return r.json()


def case_state(client: TestClient, cid: str) -> dict:
    return get(client, f"/api/case-state?编号={cid}")


def stamps(history: list[dict]) -> list[str]:
    return [r["时间戳"] for r in history]


def lines_for(history: list[dict], kind_substr: str | None = None) -> list[str]:
    out = []
    for r in history:
        if kind_substr is None or kind_substr in r["种类"]:
            out.append(r["轮次行"])
    return out


def round_seq_ids(history: list[dict]) -> list[int]:
    return [r["序号"] for r in history]


def main() -> int:
    with TestClient(app) as client:
        # 先确认目录就绪
        cat = get(client, "/api/catalog")
        assert any(c["编号"] == "cfl_hot" for c in cat["工况"])
        assert {d["编号"] for d in cat["演练"]} >= {
            "drill_hot_cfl",
            "drill_oob_red",
            "drill_asan_clean",
            "drill_compare",
            "drill_energy",
        }

        # ===================================================== 剧本甲
        print("剧本甲：本工况跑红 → 切邻工况跑绿 → 折返复核红态仍在")
        hot = "cfl_hot"
        neighbor_a = "sine_safe"

        r = post(client, "/api/solve", {"编号": hot})
        check(r["结果"]["稳定比通过"] is False, "甲-1 cfl_hot 求解稳定比红（烫手稳定比）")
        check(r["门闩"]["稳定比"]["通过"] is False, "甲-2 闸列稳定比灯为红")
        hot_after_red = case_state(client, hot)
        check(hot_after_red["红证数"] >= 1, "甲-3 本工况登记至少 1 条历史红证")
        red_round = hot_after_red["历史"][-1]
        red_stamp, red_seq = red_round["时间戳"], red_round["序号"]
        check("稳定比红" in red_round["轮次行"], "甲-4 红证摘要行带稳定比红标注")
        shifts_0 = get(client, "/api/status")

        # 切到邻工况（前端切换会先归档离开工况，再加载新工况）
        post(client, "/api/archive", {"编号": hot, "事由": "弦册切换：离开 cfl_hot"})
        rn = post(client, "/api/solve", {"编号": neighbor_a})
        check(rn["结果"]["总通过"] is True, "甲-5 邻工况 sine_safe 求解为绿")
        check(rn["门闩"]["稳定比"]["通过"] is True, "甲-6 邻工况闸列稳定比灯为绿")

        # 邻工况绿灯不得污染原工况
        hot_view = case_state(client, hot)
        check(hot_view["门闩"]["稳定比"]["通过"] is False, "甲-7 原工况闸列仍为红，未被邻绿覆盖")
        check(hot_view["最近求解"]["稳定比通过"] is False, "甲-8 原工况最近求解仍是自己的红轮")
        check(hot_view["红证数"] >= 1, "甲-9 红证未因切册蒸发")
        still = next(x for x in hot_view["历史"] if x["序号"] == red_seq)
        check(still["时间戳"] == red_stamp, "甲-10 红态时间戳原样可调出核验")
        check("稳定比红" in still["轮次行"], "甲-11 红态摘要行内容未被改写")

        # 折返归档 + 复核
        post(client, "/api/archive", {"编号": neighbor_a, "事由": "弦册切换：离开 sine_safe"})
        back = case_state(client, hot)
        check(back["红证数"] >= 1 and back["历史"][0]["序号"] == red_seq,
              "甲-12 折返本工况，首条红证轮次仍在历史中")

        # 在原工况重新求解 → 崭新一轮，独立成行
        time.sleep(0.012)
        r2 = post(client, "/api/solve", {"编号": hot})
        again = case_state(client, hot)
        check(len(again["历史"]) == len(back["历史"]) + 1, "甲-13 重跑仅追加一轮，旧轮不丢")
        new_round = again["历史"][-1]
        check(new_round["序号"] != red_seq, "甲-14 新轮次序号独立")
        check(new_round["时间戳"] != red_stamp, "甲-15 新旧时间戳互不重叠")
        check(len(set(stamps(again["历史"]))) == len(again["历史"]),
              "甲-16 全部历史时间戳唯一不重叠")
        red_lines = [x for x in again["历史"] if x["有红证"]]
        green_lines = [x for x in again["历史"] if not x["有红证"]]
        check(all("稳定比红" in x["轮次行"] for x in red_lines), "甲-17 红证行与绿轮分行，未揉成一行")
        check(r2["结果"]["稳定比通过"] is False, "甲-18 cfl_hot 重跑依旧稳定比红（同工况性质不变）")

        # 导出与前端工况态同源
        ex = get(client, f"/api/export?编号={hot}")
        check(ex["文本"] == again["导出"]["文本"], "甲-19 导出接口与工况态摘要文本完全一致")
        for rec in again["历史"]:
            check(rec["轮次行"] in ex["文本"], f"甲-20 历史轮次行进入导出（第{rec['序号']}轮）")

        shifts_1 = get(client, "/api/status")
        check(shifts_1["求解次数"] > shifts_0["求解次数"], "甲-21 求解班次累计增长")

        # ===================================================== 剧本乙
        print("剧本乙：本工况跑绿 → 切邻工况触发红态演练 → 折返复核绿态犹存")
        green_case = "fine_mesh"
        drill_case = "oob_drill"

        g0 = post(client, "/api/solve", {"编号": green_case})
        check(g0["结果"]["总通过"] is True, "乙-1 fine_mesh 求解为绿（能量漂移门内）")
        gv = case_state(client, green_case)
        green_stamp, green_seq = gv["历史"][-1]["时间戳"], gv["历史"][-1]["序号"]
        check(gv["门闩"]["稳定比"]["通过"] is True, "乙-2 本工况闸列绿灯")

        post(client, "/api/archive", {"编号": green_case, "事由": "弦册切换：离开 fine_mesh"})

        # 邻工况：越界安检红演练（含一次求解 + 一次安检）
        d_oob = post(client, "/api/drill", {"编号": "drill_oob_red"})
        check(d_oob["演练通过"] is True, "乙-3 越界安检红演练按预期判过（确实非净）")
        check(d_oob["安检"]["安检净"] is False, "乙-4 净化安检抓到越界，安检红")
        oob_view = case_state(client, drill_case)
        check(oob_view["红证数"] >= 1, "乙-5 oob_drill 留下红证（越界安检红）")
        check(any("安检红" in x["轮次行"] for x in oob_view["历史"]),
              "乙-6 红证行明确标注安检红")

        # 烫手稳定比演练也覆盖到
        d_hot = post(client, "/api/drill", {"编号": "drill_hot_cfl"})
        check(d_hot["演练通过"] is True, "乙-7 烫手稳定比演练按预期判过（稳定比确实红）")
        hot_view2 = case_state(client, "cfl_hot")
        check(any("稳定比红" in x["轮次行"] for x in hot_view2["历史"]),
              "乙-8 烫手稳定比红证独立留痕")

        # 对照合取演练不得篡改任何历史红态行
        red_before = [
            (x["序号"], x["时间戳"], x["轮次行"])
            for cid in (hot, drill_case)
            for x in case_state(client, cid)["历史"]
            if x["有红证"]
        ]
        post(client, "/api/drill", {"编号": "drill_compare"})
        red_after = [
            (x["序号"], x["时间戳"], x["轮次行"])
            for cid in (hot, drill_case)
            for x in case_state(client, cid)["历史"]
            if x["有红证"]
        ]
        check(red_before == red_after, "乙-9 对照合取演练未把历史红态行篡改为通过")

        # 能量漂移门演练不得抹去历史红态时间戳
        stamps_before = {x[1] for x in red_after}
        post(client, "/api/drill", {"编号": "drill_energy"})
        stamps_after = {
            x["时间戳"]
            for cid in (hot, drill_case)
            for x in case_state(client, cid)["历史"]
            if x["有红证"]
        }
        check(stamps_before <= stamps_after, "乙-10 能量漂移门演练未抹去任何历史红态时间戳")

        # 安检净跑演练
        d_clean = post(client, "/api/drill", {"编号": "drill_asan_clean"})
        check(d_clean["演练通过"] is True and d_clean["安检"]["安检净"] is True,
              "乙-11 安检净跑演练在净化编译下为净绿")

        # 独立安检接口（演练之外的净化安检班次），同样按工况留痕
        a_solo = post(client, "/api/asan", {"编号": neighbor_a})
        check(a_solo["结果"]["安检净"] is True, "乙-11b 独立净化安检在安全工况为净")
        check(any(r["种类"] == "安检" for r in case_state(client, neighbor_a)["历史"]),
              "乙-11c 独立安检在所属工况独立成轮留痕")

        # 折返原工况：绿态犹存，且演练档案全局不丢
        post(client, "/api/archive", {"编号": drill_case, "事由": "弦册切换：离开 oob_drill"})
        gback = case_state(client, green_case)
        old_green = next(x for x in gback["历史"] if x["序号"] == green_seq)
        check(old_green["时间戳"] == green_stamp, "乙-12 折返后原绿态轮次时间戳仍在")
        check(old_green["有红证"] is False, "乙-13 原绿态轮次未被邻工况红证污染")
        check(gback["门闩"]["稳定比"]["通过"] is True, "乙-14 折返后闸列仍读本工况绿灯")

        # 再跑一轮新绿，独立成行
        time.sleep(0.012)
        post(client, "/api/solve", {"编号": green_case})
        gagain = case_state(client, green_case)
        check(len(set(stamps(gagain["历史"]))) == len(gagain["历史"]),
              "乙-15 绿工况新旧轮次时间戳互不重叠")
        check(round_seq_ids(gagain["历史"])[-1] != green_seq, "乙-16 新绿轮次独立成行")
        check(all(not x["有红证"] for x in gagain["历史"]), "乙-17 绿工况历史未混入红行")

        # 演练档案：五类演练全部覆盖且全局留痕、切册不丢
        log = get(client, "/api/drills")["演练档案"]
        titles = {x["演练编号"] for x in log}
        check({"drill_hot_cfl", "drill_oob_red", "drill_asan_clean",
               "drill_compare", "drill_energy"} <= titles,
              "乙-18 演练条覆盖烫手稳定比/越界安检红/安检净跑/对照合取/能量漂移门")
        check(len(log) >= 5, "乙-19 演练档案全程无丢失")
        check(len({x["序号"] for x in log}) == len(log), "乙-20 演练轮序号互不重复")

        # 归档账册：每次往返切册都有摘要
        arch = get(client, "/api/archive")["归档账册"]
        check(len(arch) >= 4, f"乙-21 每次切册均写出归档（实得 {len(arch)} 条）")
        check(all(a["红证数"] >= 1 for a in arch if a["工况编号"] in (hot, drill_case)),
              "乙-22 红工况归档快照持续保留红证计数")

        # 班次：三类计数全程增长
        st = get(client, "/api/status")
        check(st["求解次数"] >= shifts_0["求解次数"] + 4, "乙-23 求解班次显著增长")
        check(st["安检次数"] >= 3, "乙-24 安检班次增长（越界红 + 净跑演练 + 独立净跑）")
        check(st["演练次数"] >= 5, "乙-25 演练班次增长到 5 类演练")

        # 落盘核验：重启后证据仍在
        arch_file = Path(_TMP) / "data-run" / "rounds.jsonl"
        check(arch_file.exists() and arch_file.stat().st_size > 0, "乙-26 轮次档案已落盘")

    # 新客户端模拟进程重启：从磁盘重建
    from app.workspace import WaveWorkspace  # noqa: E402
    ws2 = WaveWorkspace(Path(_TMP))
    hot_reload = ws2.case_export(hot)
    check(any("稳定比红" in line for line in hot_reload["行"]),
          "重启-1 重启后红态摘要行仍可从磁盘调出")
    check(len(ws2.drill_log) >= 5, "重启-2 重启后演练档案依旧齐全")
    check(ws2.stats.drill_count >= 5, "重启-3 重启后班次计数恢复")

    print("\n" + ("全部判定通过 ✅" if not FAILURES else f"失败 {len(FAILURES)} 项 ❌"))
    for f in FAILURES:
        print("  -", f)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())

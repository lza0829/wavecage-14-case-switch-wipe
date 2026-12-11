# -*- coding: utf-8 -*-
"""弦笼工作区：按工况分存的轮次档案。

核心约束（任何切换弦册的动作都不得违反）：
- 每个工况各自持有不可变的轮次历史（求解轮 / 安检轮 / 演练轮），只追加、不改写。
- 闸列当前读数只取「当前工况」自己的最近一轮，绝不引用其它工况的结果。
- 演练档案全局追加，并挂到所属工况的历史里；演练只新增轮次，从不篡改历史行。
- 班次计数（求解/安检/演练）全局单调累计。
- 历史、演练、归档均落盘到 data-run，重启后仍可核验。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

# 允许测试环境用桩件替代原生二进制（无工具链时的端到端验证通道）。
BIN_OVERRIDE_ENV = "WAVECAGE_BIN"


def now_stamp() -> str:
    """微秒级本地时间戳，配合全局序号保证互不重叠。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")


@dataclass
class Stats:
    solve_count: int = 0
    asan_count: int = 0
    drill_count: int = 0
    process_faults: int = 0
    last_solve_ms: float = 0.0
    last_asan_ms: float = 0.0


@dataclass
class RoundRecord:
    """一轮不可变证据。轮次内的求解与安检结果一起冻结。"""

    序号: int
    时间戳: str
    工况编号: str
    工况标题: str
    种类: str  # 求解 | 安检 | 演练
    演练编号: str | None
    演练标题: str | None
    演练通过: bool | None
    核对: list[dict[str, Any]]
    求解: dict[str, Any] | None
    安检: dict[str, Any] | None
    总通过: bool
    有红证: bool
    轮次行: str


@dataclass
class CaseState:
    编号: str
    标题: str
    历史: list[RoundRecord] = field(default_factory=list)
    最近求解轮号: int | None = None
    最近安检轮号: int | None = None


class WaveWorkspace:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.data = self.root / "data-run"
        self.data.mkdir(parents=True, exist_ok=True)
        self.cpp = self.root / "cpp"
        self.build_n = self.cpp / "build-normal"
        self.build_a = self.cpp / "build-asan"
        self._bin_normal: Path | None = None
        self._bin_asan: Path | None = None

        self.stats = Stats()
        self.cases: dict[str, CaseState] = {}
        self.drill_log: list[RoundRecord] = []
        self._seq = 0
        self._load_persisted()

    # ------------------------------------------------------------------ 持久化
    def _load_persisted(self) -> None:
        stats_path = self.data / "stats.json"
        if stats_path.exists():
            try:
                blob = json.loads(stats_path.read_text(encoding="utf-8"))
                self.stats = Stats(**{k: blob.get(k, getattr(self.stats, k))
                                      for k in Stats.__dataclass_fields__})
            except (json.JSONDecodeError, TypeError, ValueError):
                pass

        rounds_path = self.data / "rounds.jsonl"
        if rounds_path.exists():
            for line in rounds_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    blob = json.loads(line)
                    rec = RoundRecord(**blob)
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
                st = self._state(rec.工况编号, rec.工况标题)
                st.历史.append(rec)
                if rec.种类 in ("求解", "演练") and rec.求解 is not None:
                    st.最近求解轮号 = rec.序号
                if rec.种类 in ("安检", "演练") and rec.安检 is not None:
                    st.最近安检轮号 = rec.序号
                if rec.种类 == "演练":
                    self.drill_log.append(rec)
                self._seq = max(self._seq, rec.序号)

    def _persist_stats(self) -> None:
        (self.data / "stats.json").write_text(
            json.dumps(asdict(self.stats), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _persist_round(self, rec: RoundRecord) -> None:
        with (self.data / "rounds.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(rec), ensure_ascii=False) + "\n")

    # ------------------------------------------------------------------ 工况档
    def _state(self, case_id: str, title: str = "") -> CaseState:
        st = self.cases.get(case_id)
        if st is None:
            st = CaseState(编号=case_id, 标题=title or case_id)
            self.cases[case_id] = st
        elif title and not st.标题:
            st.标题 = title
        return st

    def case_state(self, case_id: str) -> CaseState | None:
        return self.cases.get(case_id)

    def latest_solve(self, case_id: str) -> dict[str, Any] | None:
        st = self.cases.get(case_id)
        if st is None or st.最近求解轮号 is None:
            return None
        for rec in reversed(st.历史):
            if rec.序号 == st.最近求解轮号:
                return rec.求解
        return None

    def latest_asan(self, case_id: str) -> dict[str, Any] | None:
        st = self.cases.get(case_id)
        if st is None or st.最近安检轮号 is None:
            return None
        for rec in reversed(st.历史):
            if rec.序号 == st.最近安检轮号:
                return rec.安检
        return None

    # ------------------------------------------------------------------ 构建
    def ensure_builds(self) -> dict[str, bool]:
        override = os.environ.get(BIN_OVERRIDE_ENV)
        if override:
            # 测试桩：同一份脚本同时充当普通/净化二进制，由 --asan 语义自行区分。
            self._bin_normal = Path(override)
            self._bin_asan = Path(override)
            return {"普通编译": Path(override).exists(), "净化编译": Path(override).exists()}

        ok_n = self._cmake_build(self.build_n, asan=False)
        ok_a = self._cmake_build(self.build_a, asan=True)
        self._bin_normal = self.build_n / "wavecage_run"
        self._bin_asan = self.build_a / "wavecage_run"
        return {"普通编译": ok_n, "净化编译": ok_a}

    def _cmake_build(self, build_dir: Path, asan: bool) -> bool:
        build_dir.mkdir(parents=True, exist_ok=True)
        bin_path = build_dir / "wavecage_run"
        cmake = [
            "cmake",
            "-S",
            str(self.cpp),
            "-B",
            str(build_dir),
            f"-DWAVECAGE_ASAN={'ON' if asan else 'OFF'}",
        ]
        r1 = subprocess.run(cmake, capture_output=True, text=True)
        if r1.returncode != 0:
            return False
        r2 = subprocess.run(
            ["cmake", "--build", str(build_dir), "-j"],
            capture_output=True,
            text=True,
        )
        return r2.returncode == 0 and bin_path.exists()

    def tool_status(self) -> dict[str, bool]:
        if os.environ.get(BIN_OVERRIDE_ENV):
            built = self.ensure_builds()
            return {
                "编译器": True,
                "构建器": True,
                "普通二进制": built["普通编译"],
                "净化二进制": built["净化编译"],
            }
        gpp = subprocess.run(["g++", "--version"], capture_output=True, text=True)
        cmake = subprocess.run(["cmake", "--version"], capture_output=True, text=True)
        built = self.ensure_builds()
        return {
            "编译器": gpp.returncode == 0,
            "构建器": cmake.returncode == 0,
            "普通二进制": built["普通编译"],
            "净化二进制": built["净化编译"],
        }

    # ------------------------------------------------------------------ 解析
    def _parse_kv(self, text: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for line in text.splitlines():
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
        disp = out.get("位移表", "")
        samples: list[dict[str, Any]] = []
        if disp:
            vals = [float(x) for x in disp.split(",") if x != ""]
            n = len(vals)
            step = max(1, n // 24)
            for i in range(0, n, step):
                samples.append({"序号": i, "位移": round(vals[i], 8)})
        yes = lambda s: s == "是"
        return {
            "工况编号": out.get("工况编号", ""),
            "工况标题": out.get("工况标题", ""),
            "总通过": yes(out.get("总通过", "否")),
            "空间步": float(out.get("空间步") or 0),
            "时间步": float(out.get("时间步") or 0),
            "稳定比": float(out.get("稳定比") or 0),
            "稳定比通过": yes(out.get("稳定比通过", "否")),
            "初能量": float(out.get("初能量") or 0),
            "末能量": float(out.get("末能量") or 0),
            "能量漂移": float(out.get("能量漂移") or 0),
            "能量通过": yes(out.get("能量通过", "否")),
            "最大对照误差": float(out.get("最大对照误差") or 0),
            "二范对照误差": float(out.get("二范对照误差") or 0),
            "对照通过": yes(out.get("对照通过", "否")),
            "耗时毫秒": float(out.get("耗时毫秒") or 0),
            "耗时通过": yes(out.get("耗时通过", "否")),
            "净化编译": yes(out.get("净化编译", "否")),
            "越界写": yes(out.get("越界写", "否")),
            "格点数": int(float(out.get("格点数") or 0)),
            "摘要": out.get("摘要", ""),
            "位移抽样": samples,
            "原始退出码": None,
        }

    def _run_bin(self, asan: bool, case_id: str, time_limit_ms: float) -> dict[str, Any]:
        self.ensure_builds()
        bin_path = self._bin_asan if asan else self._bin_normal
        assert bin_path is not None
        env = os.environ.copy()
        if asan:
            env["ASAN_OPTIONS"] = "halt_on_error=1:abort_on_error=1:detect_leaks=0"
        t0 = time.perf_counter()
        try:
            cmd = [
                str(bin_path),
                "--case",
                case_id,
                "--format",
                "kv",
                "--time-limit-ms",
                str(time_limit_ms),
            ]
            if asan:
                # 显式净化标记：原生二进制容忍未知参数，测试桩据此区分两种构建。
                cmd.append("--sanitize")
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                env=env,
                timeout=max(5.0, time_limit_ms / 1000.0 + 5.0),
            )
        except subprocess.TimeoutExpired:
            self.stats.process_faults += 1
            self._persist_stats()
            return {
                "总通过": False,
                "摘要": "求解超时",
                "耗时毫秒": (time.perf_counter() - t0) * 1000,
                "稳定比通过": False,
                "能量通过": False,
                "对照通过": False,
                "耗时通过": False,
                "安检净": False,
                "进程异常": True,
                "位移抽样": [],
                "工况编号": case_id,
                "工况标题": "",
            }
        except OSError:
            self.stats.process_faults += 1
            self._persist_stats()
            return {
                "总通过": False,
                "摘要": "进程未能启动",
                "耗时毫秒": (time.perf_counter() - t0) * 1000,
                "稳定比通过": False,
                "能量通过": False,
                "对照通过": False,
                "耗时通过": False,
                "安检净": False,
                "进程异常": True,
                "位移抽样": [],
                "工况编号": case_id,
                "工况标题": "",
            }

        ms = (time.perf_counter() - t0) * 1000
        text = (proc.stdout or "") + "\n" + (proc.stderr or "")
        asan_hit = bool(
            re.search(r"ERROR: AddressSanitizer|AddressSanitizer:", text)
            or proc.returncode in (66, 1)
            and asan
            and "AddressSanitizer" in text
        )
        if asan and ("AddressSanitizer" in text or proc.returncode < 0):
            asan_hit = True

        parsed = self._parse_kv(proc.stdout or "")
        if not parsed.get("工况编号"):
            parsed["工况编号"] = case_id
        parsed["耗时毫秒"] = round(ms, 3)
        parsed["原始退出码"] = proc.returncode
        parsed["进程异常"] = proc.returncode < 0
        if parsed["进程异常"]:
            self.stats.process_faults += 1

        if asan:
            clean = (not asan_hit) and proc.returncode >= 0 and "AddressSanitizer" not in text
            if "越界写=是" in (proc.stdout or ""):
                if asan_hit or proc.returncode != 0:
                    clean = False
            parsed["安检净"] = clean
            parsed["安检说明"] = "内存安检未报非法访问" if clean else "内存安检发现异常或进程非正常结束"
            if asan_hit:
                parsed["总通过"] = False
                base = (parsed.get("摘要") or "").strip()
                parsed["摘要"] = f"{base}；安检红" if base else "安检红"
        else:
            parsed["安检净"] = None
            parsed["安检说明"] = "本次为普通编译，未跑净化安检"

        return parsed

    # ------------------------------------------------------------------ 轮次行
    @staticmethod
    def _red_reasons(solve: dict[str, Any] | None, asan: dict[str, Any] | None) -> list[str]:
        reasons: list[str] = []
        if solve is not None:
            if not solve.get("稳定比通过"):
                reasons.append("稳定比红")
            if not solve.get("能量通过"):
                reasons.append("能量红")
            if not solve.get("对照通过"):
                reasons.append("对照红")
            if not solve.get("耗时通过"):
                reasons.append("耗时红")
            if solve.get("进程异常"):
                reasons.append("进程异常")
        if asan is not None and not asan.get("安检净"):
            reasons.append("安检红")
        return reasons

    def _round_line(
        self,
        seq: int,
        stamp: str,
        kind: str,
        case_id: str,
        title: str,
        solve: dict[str, Any] | None,
        asan: dict[str, Any] | None,
        drill_title: str | None = None,
        drill_passed: bool | None = None,
    ) -> str:
        """历史行的唯一出处：前端展示与后端导出共用同一段文字。"""
        head = f"[第{seq}轮 {stamp}] {kind}"
        if drill_title is not None:
            verdict = "演练过" if drill_passed else "演练红"
            head += f"《{drill_title}》{verdict}"
        head += f"｜工况 {case_id} {title}"

        cfl = "—"
        if solve is not None and solve.get("稳定比") is not None:
            cfl = f"{solve.get('稳定比')}({'过' if solve.get('稳定比通过') else '红'})"
        asan_txt = "未跑"
        if asan is not None:
            asan_txt = "净" if asan.get("安检净") else "红"

        overall = bool((solve or {}).get("总通过")) and (
            asan is None or bool(asan.get("安检净"))
        )
        reasons = self._red_reasons(solve, asan)
        tail = "｜总评：" + ("绿" if overall else "红")
        if reasons:
            tail += "（" + "、".join(reasons) + "）"
        return f"{head}｜稳定比 {cfl}｜安检 {asan_txt}{tail}"

    def _append_round(
        self,
        case_id: str,
        title: str,
        kind: str,
        solve: dict[str, Any] | None,
        asan: dict[str, Any] | None,
        drill_id: str | None = None,
        drill_title: str | None = None,
        drill_passed: bool | None = None,
        checks: list[dict[str, Any]] | None = None,
    ) -> RoundRecord:
        self._seq += 1
        seq = self._seq
        stamp = now_stamp()
        st = self._state(case_id, title)
        line = self._round_line(
            seq, stamp, kind, case_id, st.标题, solve, asan, drill_title, drill_passed
        )
        overall = bool((solve or {}).get("总通过")) and (
            asan is None or bool(asan.get("安检净"))
        )
        rec = RoundRecord(
            序号=seq,
            时间戳=stamp,
            工况编号=case_id,
            工况标题=st.标题,
            种类=kind,
            演练编号=drill_id,
            演练标题=drill_title,
            演练通过=drill_passed,
            核对=checks or [],
            求解=solve,
            安检=asan,
            总通过=overall,
            有红证=bool(self._red_reasons(solve, asan)),
            轮次行=line,
        )
        st.历史.append(rec)
        if solve is not None:
            st.最近求解轮号 = seq
        if asan is not None:
            st.最近安检轮号 = seq
        self._persist_round(rec)
        return rec

    # ------------------------------------------------------------------ 对外动作
    def solve(self, case_id: str, time_limit_ms: float) -> dict[str, Any]:
        r = self._run_bin(False, case_id, time_limit_ms)
        self.stats.solve_count += 1
        self.stats.last_solve_ms = float(r.get("耗时毫秒") or 0)
        self._persist_stats()
        self._append_round(
            case_id,
            str(r.get("工况标题") or ""),
            "求解",
            solve=r,
            asan=None,
        )
        return r

    def asan_run(self, case_id: str, time_limit_ms: float) -> dict[str, Any]:
        r = self._run_bin(True, case_id, time_limit_ms)
        self.stats.asan_count += 1
        self.stats.last_asan_ms = float(r.get("耗时毫秒") or 0)
        self._persist_stats()
        self._append_round(
            case_id,
            str(r.get("工况标题") or ""),
            "安检",
            solve=None,
            asan=r,
        )
        return r

    def drill(
        self,
        drill: dict[str, Any],
        time_solve_ms: float,
        time_asan_ms: float,
    ) -> dict[str, Any]:
        case_id = drill["工况"]
        solve_r = self._run_bin(False, case_id, time_solve_ms)
        self.stats.solve_count += 1
        self.stats.last_solve_ms = float(solve_r.get("耗时毫秒") or 0)

        asan_r = None
        if drill.get("要安检"):
            asan_r = self._run_bin(True, case_id, time_asan_ms)
            self.stats.asan_count += 1
            self.stats.last_asan_ms = float(asan_r.get("耗时毫秒") or 0)

        self.stats.drill_count += 1
        self._persist_stats()

        checks = []
        if "期望总通过" in drill:
            checks.append(
                ("总通过", bool(solve_r.get("总通过")) == bool(drill["期望总通过"]))
            )
        if drill.get("期望稳定比红"):
            checks.append(("稳定比红", not bool(solve_r.get("稳定比通过"))))
        if "期望安检净" in drill and asan_r is not None:
            checks.append(
                ("安检净", bool(asan_r.get("安检净")) == bool(drill["期望安检净"]))
            )
        passed = all(ok for _, ok in checks) if checks else bool(solve_r.get("总通过"))
        check_dicts = [{"项": k, "通过": v} for k, v in checks]

        rec = self._append_round(
            case_id,
            str(solve_r.get("工况标题") or ""),
            "演练",
            solve=solve_r,
            asan=asan_r,
            drill_id=drill["编号"],
            drill_title=drill["标题"],
            drill_passed=passed,
            checks=check_dicts,
        )
        self.drill_log.append(rec)
        return {
            "演练": drill,
            "求解": solve_r,
            "安检": asan_r,
            "核对": check_dicts,
            "演练通过": passed,
            "轮号": rec.序号,
        }

    # ------------------------------------------------------------------ 导出
    def case_export(self, case_id: str) -> dict[str, Any]:
        """按工况导出：历史红证与新绿轮次逐行分列，绝不揉成一行。"""
        st = self.cases.get(case_id)
        lines: list[str] = ["弦况摘要"]
        if st is None:
            lines.append(f"工况：{case_id}（尚未跑过任何轮次）")
            lines.append("历史轮次：无")
            lines.append(
                f"求解次数：{self.stats.solve_count}；安检次数：{self.stats.asan_count}；"
                f"演练次数：{self.stats.drill_count}"
            )
            return {
                "工况编号": case_id,
                "工况标题": case_id,
                "文本": "\n".join(lines),
                "行": lines,
                "轮次": [],
                "红证数": 0,
            }

        lines.append(f"工况：{st.编号} {st.标题}")
        reds = [r for r in st.历史 if r.有红证]
        lines.append(f"历史红证：{len(reds)} 条（只追加、不抹除）")
        lines.append("历史轮次（每行一轮，红绿分列，时间戳互不重叠）：")
        for rec in st.历史:
            lines.append("  " + rec.轮次行)
        case_drills = [r for r in st.历史 if r.种类 == "演练"]
        if case_drills:
            lines.append("本工况演练档案：")
            for rec in case_drills:
                lines.append(
                    f"  [第{rec.序号}轮 {rec.时间戳}] 《{rec.演练标题}》"
                    f"{'通过' if rec.演练通过 else '未过'}"
                )
        lines.append(
            f"求解次数：{self.stats.solve_count}；安检次数：{self.stats.asan_count}；"
            f"演练次数：{self.stats.drill_count}"
        )
        return {
            "工况编号": case_id,
            "工况标题": st.标题,
            "文本": "\n".join(lines),
            "行": lines,
            "轮次": [asdict(r) for r in st.历史],
            "红证数": len(reds),
        }

    def archive_snapshot(self, case_id: str, note: str = "弦册切换归档") -> dict[str, Any]:
        """每次往返切册都写出一份归档快照，追加到只增不改的归档账册。"""
        payload = self.case_export(case_id)
        stamp = now_stamp()
        entry = {
            "归档时间": stamp,
            "触发": note,
            "工况编号": case_id,
            "工况标题": payload.get("工况标题", ""),
            "轮次数": len(payload.get("轮次", [])),
            "红证数": payload.get("红证数", 0),
            "文本": payload["文本"],
        }
        with (self.data / "archive.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def archive_tail(self) -> list[dict[str, Any]]:
        path = self.data / "archive.jsonl"
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

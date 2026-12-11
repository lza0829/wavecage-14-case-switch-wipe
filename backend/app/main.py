# -*- coding: utf-8 -*-
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .catalog import CASES, DRILLS
from .workspace import WaveWorkspace

ROOT = Path(
    os.environ.get("弦笼目录")
    or os.environ.get("WAVECAGE_ROOT")
    or str(Path(__file__).resolve().parents[2])
)
SOLVE_MS_LIMIT = float(os.environ.get("求解耗时上限毫秒") or 15000)
ASAN_MS_LIMIT = float(os.environ.get("安检耗时上限毫秒") or 30000)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ws.ensure_builds()
    yield


app = FastAPI(title="弦笼", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

ws = WaveWorkspace(ROOT)
CASE_IDS = {c["编号"] for c in CASES}
CASE_TITLES = {c["编号"]: c["标题"] for c in CASES}


class CaseBody(BaseModel):
    编号: str = Field(min_length=1)


class DrillBody(BaseModel):
    编号: str = Field(min_length=1)


class ArchiveBody(BaseModel):
    编号: str = Field(min_length=1)
    事由: str = "弦册切换归档"


def _gates(case_id: str) -> dict[str, Any]:
    """闸列只引用该工况自己的最近一轮：邻近工况的绿灯永远进不来。"""
    solve = ws.latest_solve(case_id) or {}
    asan = ws.latest_asan(case_id)
    faults = ws.stats.process_faults
    solve_ms = float(solve.get("耗时毫秒") or 0)
    asan_ms = float((asan or {}).get("耗时毫秒") or 0) if asan else 0.0
    asan_clean = (asan or {}).get("安检净") if asan else None
    return {
        "工况编号": case_id,
        "进程异常": {
            "通过": faults == 0,
            "实际": faults,
            "上限": 0,
            "说明": "求解/安检不得异常退出",
        },
        "稳定比": {
            "通过": bool(solve.get("稳定比通过")) if solve else False,
            "实际": solve.get("稳定比"),
            "说明": "稳定比须落在门内",
            "未跑": not bool(solve),
        },
        "能量漂移": {
            "通过": bool(solve.get("能量通过")) if solve else False,
            "实际": solve.get("能量漂移"),
            "说明": "能量漂移须落在门内",
            "未跑": not bool(solve),
        },
        "对照误差": {
            "通过": bool(solve.get("对照通过")) if solve else False,
            "实际": solve.get("最大对照误差"),
            "说明": "与参考解最大误差须落在门内",
            "未跑": not bool(solve),
        },
        "求解耗时": {
            "通过": solve_ms <= SOLVE_MS_LIMIT if solve else False,
            "实际毫秒": round(solve_ms, 2),
            "上限毫秒": SOLVE_MS_LIMIT,
            "说明": "单次求解耗时",
            "未跑": not bool(solve),
        },
        "内存安检": {
            "通过": bool(asan_clean) if asan_clean is not None else False,
            "实际": "净" if asan_clean else ("未跑" if asan_clean is None else "红"),
            "说明": "净化编译下不得非法访问",
            "未跑": asan is None,
        },
        "安检耗时": {
            "通过": (asan_ms <= ASAN_MS_LIMIT) if asan else False,
            "实际毫秒": round(asan_ms, 2) if asan else None,
            "上限毫秒": ASAN_MS_LIMIT,
            "说明": "单次安检耗时",
            "未跑": asan is None,
        },
    }


def _case_payload(case_id: str) -> dict[str, Any]:
    from dataclasses import asdict

    st = ws.case_state(case_id)
    export = ws.case_export(case_id)
    return {
        "工况编号": case_id,
        "工况标题": CASE_TITLES.get(case_id, st.标题 if st else case_id),
        "最近求解": ws.latest_solve(case_id),
        "最近安检": ws.latest_asan(case_id),
        "门闩": _gates(case_id),
        "历史": [asdict(r) for r in st.历史] if st else [],
        "演练档案": [asdict(r) for r in st.历史 if r.种类 == "演练"] if st else [],
        "红证数": export["红证数"],
        "导出": export,
    }


def _shifts() -> dict[str, int]:
    return {
        "求解次数": ws.stats.solve_count,
        "安检次数": ws.stats.asan_count,
        "演练次数": ws.stats.drill_count,
    }


@app.get("/api/health")
def health():
    return {"状态": "正常", "服务": "弦笼"}


@app.get("/api/status")
def status():
    tools = ws.tool_status()
    return {
        **_shifts(),
        "进程异常": ws.stats.process_faults,
        "工况数": len(CASES),
        "编译器就绪": tools["编译器"],
        "构建器就绪": tools["构建器"],
        "普通二进制就绪": tools["普通二进制"],
        "净化二进制就绪": tools["净化二进制"],
        "说明": "弦笼实验台运行中。左侧弦册选工况，中间弦床看轮廓，右侧闸列看裁决，底栏跑演练与摘要。",
    }


@app.get("/api/catalog")
def catalog():
    return {"工况": CASES, "演练": DRILLS}


@app.get("/api/case-state")
def case_state(编号: str = Query(..., alias="编号")):
    if 编号 not in CASE_IDS:
        raise HTTPException(400, "未知工况")
    return _case_payload(编号)


@app.post("/api/solve")
def solve(body: CaseBody):
    if body.编号 not in CASE_IDS:
        raise HTTPException(400, "未知工况")
    ws.solve(body.编号, SOLVE_MS_LIMIT)
    payload = _case_payload(body.编号)
    return {"结果": payload["最近求解"], "门闩": payload["门闩"], "班次": _shifts(),
            "工况态": payload}


@app.post("/api/asan")
def asan(body: CaseBody):
    if body.编号 not in CASE_IDS:
        raise HTTPException(400, "未知工况")
    ws.asan_run(body.编号, ASAN_MS_LIMIT)
    payload = _case_payload(body.编号)
    return {"结果": payload["最近安检"], "门闩": payload["门闩"], "班次": _shifts(),
            "工况态": payload}


@app.post("/api/drill")
def drill(body: DrillBody):
    d = next((x for x in DRILLS if x["编号"] == body.编号), None)
    if not d:
        raise HTTPException(400, "未知演练")
    r = ws.drill(d, SOLVE_MS_LIMIT, ASAN_MS_LIMIT)
    payload = _case_payload(d["工况"])
    return {
        **r,
        "门闩": payload["门闩"],
        "班次": _shifts(),
        "工况态": payload,
    }


@app.get("/api/drills")
def drills():
    from dataclasses import asdict

    return {"演练档案": [asdict(r) for r in ws.drill_log], "班次": _shifts()}


@app.get("/api/last")
def last(编号: str | None = Query(None, alias="编号")):
    """兼容旧入口：默认取首个跑过的工况；带编号时严格按工况返回。"""
    if 编号 is None:
        编号 = next(iter(ws.cases), CASES[0]["编号"])
    if 编号 not in CASE_IDS:
        raise HTTPException(400, "未知工况")
    return {
        "工况编号": 编号,
        "最近求解": ws.latest_solve(编号),
        "最近安检": ws.latest_asan(编号),
        "门闩": _gates(编号),
    }


@app.get("/api/export")
def export(编号: str | None = Query(None, alias="编号")):
    if 编号 is None:
        编号 = next(iter(ws.cases), CASES[0]["编号"])
    if 编号 not in CASE_IDS:
        raise HTTPException(400, "未知工况")
    return ws.case_export(编号)


@app.post("/api/archive")
def archive(body: ArchiveBody):
    if body.编号 not in CASE_IDS:
        raise HTTPException(400, "未知工况")
    entry = ws.archive_snapshot(body.编号, body.事由)
    return {"归档": entry, "归档账册": ws.archive_tail(), "班次": _shifts()}


@app.get("/api/archive")
def archive_get():
    return {"归档账册": ws.archive_tail(), "班次": _shifts()}

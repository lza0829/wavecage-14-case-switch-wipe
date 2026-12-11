import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";

async function api(path, opts) {
  const r = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!r.ok) {
    const t = await r.text();
    throw new Error(t || r.statusText);
  }
  return r.json();
}

function Lamp({ ok, label }) {
  const cls = ok == null ? "lamp" : ok ? "lamp ok" : "lamp bad";
  const text = ok == null ? "未跑" : ok ? "过" : "红";
  return (
    <span className={cls}>
      <i />
      {label ? `${label}·${text}` : text}
    </span>
  );
}

function Meter({ title, value, ok, ratio }) {
  const cls = ["meter", ok == null ? "idle" : ok ? "ok" : "bad"].join(" ");
  const width = Math.max(0, Math.min(100, (ratio ?? (ok ? 1 : 0.15)) * 100));
  return (
    <div className={cls}>
      <div className="lab-row">
        <span>{title}</span>
        <Lamp ok={ok} />
      </div>
      <div className="val">{value ?? "—"}</div>
      <div className="bar">
        <i style={{ width: `${width}%` }} />
      </div>
    </div>
  );
}

function wavePath(samples) {
  if (!samples?.length) return "";
  let max = 1e-9;
  for (const s of samples) max = Math.max(max, Math.abs(s.位移 || 0));
  const w = 640;
  const h = 140;
  const mid = h / 2;
  return samples
    .map((s, i) => {
      const x = (i / Math.max(1, samples.length - 1)) * w;
      const y = mid - ((s.位移 || 0) / max) * (h * 0.42);
      return `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
}

function gateLamp(gate) {
  if (!gate || gate.未跑) return null;
  return !!gate.通过;
}

export default function App() {
  const [status, setStatus] = useState(null);
  const [catalog, setCatalog] = useState({ 工况: [], 演练: [] });
  const [caseId, setCaseId] = useState("sine_safe");
  const [drillId, setDrillId] = useState("drill_stable");
  const [caseState, setCaseState] = useState(null);
  const [exportText, setExportText] = useState("");
  const [drillLog, setDrillLog] = useState([]);
  const [archiveLog, setArchiveLog] = useState([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const caseRef = useRef(caseId);

  const solve = caseState?.最近求解;
  const asan = caseState?.最近安检;
  const gates = caseState?.门闩 || null;
  const history = caseState?.历史 || [];
  const samples = solve?.位移抽样 || [];
  const path = useMemo(() => wavePath(samples), [samples]);

  const currentCase = useMemo(
    () => (catalog.工况 || []).find((c) => c.编号 === caseId),
    [catalog, caseId],
  );

  const applyCaseState = useCallback((payload) => {
    setCaseState(payload);
    setExportText(payload?.导出?.文本 || "");
  }, []);

  const loadCase = useCallback(
    async (id) => {
      const payload = await api(`/api/case-state?编号=${encodeURIComponent(id)}`);
      // 防止快速切册时旧工况的响应覆盖新工况
      if (caseRef.current !== id) return;
      applyCaseState(payload);
    },
    [applyCaseState],
  );

  const refreshGlobals = useCallback(async () => {
    const [st, cat, dl, al] = await Promise.all([
      api("/api/status"),
      api("/api/catalog"),
      api("/api/drills"),
      api("/api/archive"),
    ]);
    setStatus(st);
    setCatalog(cat);
    setDrillLog(dl.演练档案 || []);
    setArchiveLog(al.归档账册 || []);
  }, []);

  // 切弦册：先把离开的工况归档留痕，再拉取新工况自己的档案。
  const switchCase = useCallback(
    async (nextId) => {
      if (nextId === caseRef.current) return;
      const prevId = caseRef.current;
      caseRef.current = nextId;
      setCaseId(nextId);
      setErr("");
      try {
        await api("/api/archive", {
          method: "POST",
          body: JSON.stringify({ 编号: prevId, 事由: `弦册切换：离开 ${prevId}` }),
        });
      } catch (e) {
        setErr(String(e.message || e));
      }
      try {
        await loadCase(nextId);
        const al = await api("/api/archive");
        setArchiveLog(al.归档账册 || []);
      } catch (e) {
        setErr(String(e.message || e));
      }
    },
    [loadCase],
  );

  useEffect(() => {
    caseRef.current = caseId;
    (async () => {
      try {
        await refreshGlobals();
        await loadCase(caseRef.current);
      } catch (e) {
        setErr(String(e.message || e));
      }
    })();
  }, [refreshGlobals, loadCase]);

  const afterAction = useCallback(
    async (payload) => {
      if (payload?.工况态) applyCaseState(payload.工况态);
      await refreshGlobals();
    },
    [applyCaseState, refreshGlobals],
  );

  const runSolve = async () => {
    setBusy(true);
    setErr("");
    try {
      const r = await api("/api/solve", {
        method: "POST",
        body: JSON.stringify({ 编号: caseRef.current }),
      });
      await afterAction(r);
    } catch (e) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  };

  const runAsan = async () => {
    setBusy(true);
    setErr("");
    try {
      const r = await api("/api/asan", {
        method: "POST",
        body: JSON.stringify({ 编号: caseRef.current }),
      });
      await afterAction(r);
    } catch (e) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  };

  const runDrill = async () => {
    setBusy(true);
    setErr("");
    try {
      const r = await api("/api/drill", {
        method: "POST",
        body: JSON.stringify({ 编号: drillId }),
      });
      // 演练属于其绑定工况；若当前正停在别的工况，演练后切到该工况并保留档案
      const target = r.工况态?.工况编号;
      if (target && target !== caseRef.current) {
        try {
          await api("/api/archive", {
            method: "POST",
            body: JSON.stringify({ 编号: caseRef.current, 事由: `演练转场：离开 ${caseRef.current}` }),
          });
        } catch (e) {
          setErr(String(e.message || e));
        }
        caseRef.current = target;
        setCaseId(target);
      }
      await afterAction(r);
    } catch (e) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  };

  const writeArchive = async () => {
    setBusy(true);
    setErr("");
    try {
      const r = await api("/api/archive", {
        method: "POST",
        body: JSON.stringify({ 编号: caseRef.current, 事由: "手动写出弦况摘要" }),
      });
      setArchiveLog(r.归档账册 || []);
      setExportText(caseState?.导出?.文本 || "");
    } catch (e) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  };

  const g = gates || {};
  const cflRatio = solve?.稳定比 != null ? Math.min(1, Number(solve.稳定比) / 1.2) : 0;
  const driftRatio =
    solve?.能量漂移 != null ? Math.min(1, 1 - Math.min(1, Number(solve.能量漂移) * 8)) : 0;
  const errRatio =
    solve?.最大对照误差 != null
      ? Math.min(1, 1 - Math.min(1, Number(solve.最大对照误差) * 40))
      : 0;

  return (
    <div className="lab">
      <aside className="rail">
        <div className="rail-brand">
          <strong>弦笼</strong>
          <em>波动求解实验台</em>
        </div>

        <h3>弦册</h3>
        <ul className="case-list">
          {(catalog.工况 || []).map((c) => (
            <li key={c.编号}>
              <button
                type="button"
                className={caseId === c.编号 ? "on" : ""}
                onClick={() => switchCase(c.编号)}
              >
                <span className="t">{c.标题}</span>
                <span className="s">
                  {c.边界} · {c.说明}
                </span>
              </button>
            </li>
          ))}
        </ul>

        <div className="rail-actions">
          <button type="button" className="primary" disabled={busy} onClick={runSolve}>
            推进求解
          </button>
          <button type="button" className="ghost" disabled={busy} onClick={runAsan}>
            净化安检
          </button>
          <button type="button" className="ghost" disabled={busy} onClick={() => loadCase(caseRef.current)}>
            重读弦况
          </button>
        </div>

        <div className="rail-meta">
          求解 {status?.求解次数 ?? 0} · 安检 {status?.安检次数 ?? 0} · 演练{" "}
          {status?.演练次数 ?? 0}
          <br />
          普通二进制 {status?.普通二进制就绪 ? "就绪" : "缺"} · 净化二进制{" "}
          {status?.净化二进制就绪 ? "就绪" : "缺"}
        </div>
      </aside>

      <main className="bench">
        <div className="bench-head">
          <div>
            <h2>{currentCase?.标题 || "未选工况"}</h2>
            <p>{currentCase?.说明 || "从左侧弦册点选一条弦。"}</p>
          </div>
          <div className="bench-actions">
            <button type="button" className="ghost" disabled={busy} onClick={writeArchive}>
              写出弦况摘要（归档）
            </button>
          </div>
        </div>

        {err ? <div className="err">{err}</div> : null}

        <div className="string-stage">
          <div className="cap">
            <span>弦床 · 位移轮廓（仅本工况最近一轮）</span>
            <span>{solve ? `格点抽样 ${samples.length}` : "尚未推进"}</span>
          </div>
          <svg className="wave-svg" viewBox="0 0 640 140" preserveAspectRatio="none">
            <line className="axis" x1="0" y1="70" x2="640" y2="70" />
            {path ? <path d={path} /> : null}
          </svg>
        </div>

        {samples.length ? (
          <div className="sample-strip">
            {samples.slice(0, 12).map((s) => (
              <div key={s.序号}>
                #{s.序号}
                <b>{Number(s.位移).toFixed(4)}</b>
              </div>
            ))}
          </div>
        ) : (
          <div className="note">弦床空闲。选定工况后点「推进求解」，轮廓与抽样会落在这里。</div>
        )}

        <div className="note">{solve?.摘要 || status?.说明 || ""}</div>

        <div className="history-box">
          <div className="history-cap">
            <span>本工况历史轮次（只追加、不抹除；红证 {caseState?.红证数 ?? 0} 条）</span>
            <span>{history.length} 轮</span>
          </div>
          {history.length ? (
            <ul className="round-list">
              {history.map((r) => (
                <li key={r.序号} className={r.有红证 ? "round bad" : "round ok"}>
                  <span className="round-line">{r.轮次行}</span>
                </li>
              ))}
            </ul>
          ) : (
            <div className="note">本工况尚无轮次。邻近工况的绿灯不会出现在这里。</div>
          )}
        </div>
      </main>

      <aside className="gates">
        <h3>闸列 · {currentCase?.标题 || caseId}</h3>
        <Meter
          title="稳定比"
          value={solve?.稳定比 != null ? Number(solve.稳定比).toFixed(4) : null}
          ok={solve ? !!solve.稳定比通过 : null}
          ratio={solve ? (solve.稳定比通过 ? 0.85 : cflRatio) : 0}
        />
        <Meter
          title="能量漂移"
          value={solve?.能量漂移 != null ? Number(solve.能量漂移).toFixed(5) : null}
          ok={solve ? !!solve.能量通过 : null}
          ratio={solve ? (solve.能量通过 ? Math.max(0.35, driftRatio) : 0.2) : 0}
        />
        <Meter
          title="对照误差"
          value={solve?.最大对照误差 != null ? Number(solve.最大对照误差).toFixed(6) : null}
          ok={solve ? !!solve.对照通过 : null}
          ratio={solve ? (solve.对照通过 ? Math.max(0.4, errRatio) : 0.18) : 0}
        />
        <Meter
          title="内存安检"
          value={asan ? (asan.安检净 ? "净" : "红") : null}
          ok={asan ? !!asan.安检净 : null}
          ratio={asan ? (asan.安检净 ? 1 : 0.25) : 0}
        />
        <Meter
          title="求解耗时"
          value={
            solve?.耗时毫秒 != null
              ? `${Number(solve.耗时毫秒).toFixed(1)} ms`
              : null
          }
          ok={g.求解耗时 ? gateLamp(g.求解耗时) : solve ? !!solve.耗时通过 : null}
          ratio={solve ? 0.7 : 0}
        />
        <div className="note" style={{ background: "transparent", color: "#93a0b8", borderColor: "#3a7a5c" }}>
          {asan?.安检说明 || "安检未跑。闸列只承载本工况读数，不接受邻工况绿灯。"}
        </div>
      </aside>

      <footer className="foot">
        <section>
          <h3>演练条</h3>
          <div className="drill-row">
            <select value={drillId} onChange={(e) => setDrillId(e.target.value)}>
              {(catalog.演练 || []).map((d) => (
                <option key={d.编号} value={d.编号}>
                  {d.标题}
                </option>
              ))}
            </select>
            <div className="foot-actions">
              <button type="button" className="primary" disabled={busy} onClick={runDrill}>
                跑演练
              </button>
            </div>
          </div>
          <p className="note" style={{ margin: 0 }}>
            {(catalog.演练 || []).find((d) => d.编号 === drillId)?.说明 || ""}
          </p>
          <div className="table-wrap">
            <table className="drill-table">
              <thead>
                <tr>
                  <th>轮号/时间戳</th>
                  <th>工况</th>
                  <th>演练</th>
                  <th>裁决</th>
                  <th>核对项</th>
                </tr>
              </thead>
              <tbody>
                {drillLog.length ? (
                  drillLog.map((r) => (
                    <tr key={r.序号} className={r.演练通过 ? "ok" : "bad"}>
                      <td>
                        第{r.序号}轮
                        <br />
                        <em>{r.时间戳}</em>
                      </td>
                      <td>{r.工况标题}</td>
                      <td>{r.演练标题}</td>
                      <td>{r.演练通过 ? "通过" : "未过"}</td>
                      <td>
                        {(r.核对 || []).map((k) => (
                          <span key={k.项} className={`chip ${k.通过 ? "ok" : "bad"}`}>
                            {k.项}:{k.通过 ? "过" : "红"}
                          </span>
                        ))}
                      </td>
                    </tr>
                  ))
                ) : (
                  <tr>
                    <td colSpan={5} className="empty">
                      演练档案为空。演练记录全局留痕，切册不丢。
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
        <section>
          <h3>弦况摘要 · {currentCase?.标题 || caseId}</h3>
          <pre>{exportText || "摘要空。求解或写出后显示纯文本行。"}</pre>
          <div className="archive-cap">
            归档账册（每次切册/手动写出追加一条，共 {archiveLog.length} 条）
          </div>
          <ul className="archive-list">
            {archiveLog.length ? (
              archiveLog
                .slice()
                .reverse()
                .map((a, i) => (
                  <li key={`${a.归档时间}-${i}`}>
                    <em>{a.归档时间}</em> · {a.触发} · {a.工况标题} · 轮次 {a.轮次数} · 红证{" "}
                    {a.红证数}
                  </li>
                ))
            ) : (
              <li className="empty">尚无归档。</li>
            )}
          </ul>
        </section>
      </footer>
    </div>
  );
}

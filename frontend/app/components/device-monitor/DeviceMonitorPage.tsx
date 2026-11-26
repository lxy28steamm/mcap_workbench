"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { requestAgent } from "../../lib/agent";
import { DeviceConnect, type DeviceForm } from "./DeviceConnect";
import { QualityDashboard } from "./QualityDashboard";
import { RecordProgress } from "./RecordProgress";
import { ReportViewer } from "./ReportViewer";
import type { DeviceSession, PreflightReport, RecordingTask } from "./types";

const initialForm: DeviceForm = {
  device: "", ip: "", username: "", port: "22", auth_type: "password",
  password: "", key_path: "", passphrase: "", duration: "300", task_name: "",
  output_path: "/home/ls/mcap-agent/web_data/records", recorder_command: "./stereo_recorder",
  platform_url: "", token: "",
};

async function jsonRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await requestAgent(path, init);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof payload.detail === "string" ? payload.detail : JSON.stringify(payload.detail);
    throw new Error(detail || `请求失败（HTTP ${response.status}）`);
  }
  return payload as T;
}

export function DeviceMonitorPage() {
  const [form, setForm] = useState(initialForm);
  const [session, setSession] = useState<DeviceSession | null>(null);
  const [preflight, setPreflight] = useState<PreflightReport | null>(null);
  const [task, setTask] = useState<RecordingTask | null>(null);
  const [history, setHistory] = useState<RecordingTask[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [showReport, setShowReport] = useState(false);

  const loadHistory = useCallback(async () => {
    try { setHistory(await jsonRequest<RecordingTask[]>("/api/recordings")); } catch { /* Agent may be an older version. */ }
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => void loadHistory(), 0);
    return () => window.clearTimeout(timer);
  }, [loadHistory]);
  useEffect(() => {
    if (!task || !["prechecking", "starting", "recording", "stopping", "finalizing"].includes(task.status)) return;
    const timer = window.setInterval(async () => {
      try {
        const next = await jsonRequest<RecordingTask>(`/api/recordings/${task.id}`);
        setTask(next);
        if (next.status === "completed" || next.status === "failed") void loadHistory();
      } catch (reason) { setError(reason instanceof Error ? reason.message : "状态刷新失败"); }
    }, 2000);
    return () => window.clearInterval(timer);
  }, [task, loadHistory]);

  const act = async (operation: () => Promise<void>) => {
    setBusy(true); setError("");
    try { await operation(); } catch (reason) { setError(reason instanceof Error ? reason.message : "操作失败"); }
    finally { setBusy(false); }
  };
  const runPreflight = async () => {
    if (!session) return;
    const report = await jsonRequest<PreflightReport>(`/api/devices/${session.session_id}/preflight`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ platform_host: form.platform_url.replace(/^https?:\/\//, "").split("/")[0] }),
    });
    setPreflight(report);
  };
  const canStart = Boolean(session && preflight?.status === "ready" && preflight.recorder.can_start);
  const selectedHistory = useMemo(() => history.filter((item) => item.status === "completed" || item.status === "failed").slice(0, 8), [history]);

  return (
    <section className="device-workspace">
      {error && <div className="device-error">
        <strong>{error.split("\n")[0]}</strong>
        {error.includes("\n") && <details><summary>展开详细信息</summary><pre>{error.split("\n").slice(1).join("\n")}</pre></details>}
      </div>}
      <div className="device-layout">
        <DeviceConnect value={form} busy={busy} connected={Boolean(session)} onChange={setForm}
          onConnect={() => void act(async () => {
            const connected = await jsonRequest<DeviceSession>("/api/devices/connect", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ ...form, port: Number(form.port), platform_url: undefined, token: undefined }),
            });
            setSession(connected);
            const report = await jsonRequest<PreflightReport>(`/api/devices/${connected.session_id}/preflight`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
            setPreflight(report);
            setForm((current) => ({ ...current, password: "", passphrase: "" }));
          })}
          onPreflight={() => void act(runPreflight)} />
        <div className="device-stack">
          <RecordProgress task={task} canStart={canStart} busy={busy}
            onStart={() => void act(async () => {
              const created = await jsonRequest<RecordingTask>("/api/recordings", {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ session_id: session?.session_id, task_name: form.task_name, duration: Number(form.duration), output_path: form.output_path, recorder_command: form.recorder_command, platform_url: form.platform_url, token: form.token }),
              });
              setTask(created);
            })}
            onStop={() => void act(async () => setTask(await jsonRequest<RecordingTask>(`/api/recordings/${task?.id}/stop`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ session_id: session?.session_id }) })))}
            onReport={() => setShowReport(true)} />
          <QualityDashboard preflight={preflight} task={task} />
        </div>
      </div>
      <section className="device-panel recording-history">
        <header><div><span>AUDIT TRAIL</span><h2>历史检测记录</h2></div><i>{history.length} 条</i></header>
        {selectedHistory.length ? <div className="recording-list">{selectedHistory.map((item) => <button key={item.id} onClick={() => { setTask(item); if (item.quality_report) setShowReport(true); }}><span className={`task-status status-${item.status}`} /> <strong>{item.task_name}</strong><small>{item.device} · {item.id}</small><em>{item.quality_report?.status || item.status}</em></button>)}</div> : <p className="empty-report">暂无远程检测记录</p>}
      </section>
      {showReport && task?.quality_report && <ReportViewer task={task} onClose={() => setShowReport(false)} />}
    </section>
  );
}

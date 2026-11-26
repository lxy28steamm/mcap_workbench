import type { RecordingTask } from "./types";

export function RecordProgress({ task, canStart, busy, onStart, onStop, onReport }: {
  task: RecordingTask | null; canStart: boolean; busy: boolean;
  onStart: () => void; onStop: () => void; onReport: () => void;
}) {
  const active = task && ["prechecking", "starting", "recording", "stopping", "finalizing"].includes(task.status);
  return (
    <section className="device-panel record-progress">
      <header><div><span>REMOTE RECORDING</span><h2>远程录制</h2></div><i className={active ? "recording" : ""}>{task?.status || "待命"}</i></header>
      <div className="progress-track"><b style={{ width: `${task?.progress || 0}%` }} /></div>
      <div className="progress-copy"><strong>{task?.progress || 0}%</strong><span>{task?.message || "预检通过后可开始录制"}</span></div>
      {task && <dl className="task-meta"><div><dt>任务 ID</dt><dd>{task.id}</dd></div><div><dt>远程文件</dt><dd>{task.file_path}</dd></div><div><dt>计划时长</dt><dd>{task.duration}s</dd></div></dl>}
      <div className="device-actions">
        <button className="primary-action" disabled={busy || !canStart || Boolean(active)} onClick={onStart}>开始录制</button>
        <button className="danger-action" disabled={!active || task?.status !== "recording"} onClick={onStop}>停止录制</button>
        <button disabled={!task?.quality_report} onClick={onReport}>查看报告</button>
      </div>
    </section>
  );
}

import type { RecordingTask } from "./types";

export function ReportViewer({ task, onClose }: { task: RecordingTask; onClose: () => void }) {
  const report = task.quality_report;
  if (!report) return null;
  const rows = [
    ["RGB", report.sensors?.RGB?.status || "N/A"],
    ["Depth", report.sensors?.Depth?.status || "N/A"],
    ["IMU", report.sensors?.IMU?.status || "N/A"],
    ["文件完整性", report.integrity?.status || "N/A"],
  ];
  const issues = (report.metrics || []).filter((item) => item.result !== "PASS" && item.result !== "N/A");
  return (
    <div className="report-modal" role="dialog" aria-modal="true" aria-label="远程录制检测报告">
      <section>
        <header><div><span>QUALITY REPORT</span><h2>{task.task_name}</h2></div><button onClick={onClose} aria-label="关闭">×</button></header>
        <div className={`report-verdict verdict-${report.status.toLowerCase()}`}><strong>{report.status}</strong><span>{task.duration}s · {report.integrity ? (report.integrity.file_size / 1024 / 1024 / 1024).toFixed(2) : "—"} GB</span></div>
        <dl className="report-meta"><div><dt>任务 ID</dt><dd>{task.id}</dd></div><div><dt>现有结论任务</dt><dd>{task.existing_job_id || "—"}</dd></div><div><dt>SHA256</dt><dd>{report.integrity?.sha256 || "—"}</dd></div></dl>
        <table><thead><tr><th>项目</th><th>结果</th></tr></thead><tbody>{rows.map(([name, status]) => <tr key={name}><td>{name}</td><td><i className={`result-${status.toLowerCase()}`}>{status}</i></td></tr>)}</tbody></table>
        <h3>问题列表</h3>
        {issues.length ? <ul className="issue-list">{issues.map((issue, index) => <li key={`${issue.metric}-${index}`}><i>{issue.result}</i><div><strong>{issue.metric}</strong><p>{issue.note || issue.actual || "需要复核"}</p></div></li>)}</ul> : <p className="empty-report">未发现质量问题</p>}
      </section>
    </div>
  );
}

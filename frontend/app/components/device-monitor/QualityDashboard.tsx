import type { PreflightReport, RecordingTask } from "./types";

function statusLabel(status?: string) {
  if (!status || status === "idle") return "未采集";
  if (status === "collecting") return "采集中";
  return status === "PASS" || status === "OK" ? "正常" : status;
}

export function QualityDashboard({ preflight, task }: { preflight: PreflightReport | null; task: RecordingTask | null }) {
  const monitor = task?.monitor;
  const report = task?.quality_report;
  const sensors = report?.sensors || {};
  const failed = task?.status === "failed";
  const recording = task?.status === "recording" && task.recording !== false;
  const qualityStatus = failed ? "failed" : recording ? "recording" : task?.quality_status || preflight?.status || "未预检";
  const camera = preflight?.camera;
  return (
    <section className="device-panel quality-dashboard">
      <header><div><span>LIVE QUALITY</span><h2>实时质量监控</h2></div><i className={qualityStatus === "ready" ? "online" : ""}>{qualityStatus}</i></header>
      <div className="sensor-grid">
        {["RGB", "Depth", "IMU"].map((name) => {
          const key = name.toLowerCase() as "rgb" | "depth" | "imu";
          const live = recording ? monitor?.[key] : undefined;
          const final = sensors[name];
          const state = failed ? "idle" : final?.status || live?.status || task?.sensor_state?.[key] || "idle";
          return <article key={name}><span>{name}</span><strong>{statusLabel(state)}</strong><small>{final?.rate ? `${final.rate} ${name === "IMU" ? "Hz" : "FPS"}` : "等待数据"}</small></article>;
        })}
      </div>
      <div className="system-grid">
        <div><span>温度</span><strong>{monitor?.temperature ?? preflight?.system.temperature ?? "—"}<small>℃</small></strong></div>
        <div><span>磁盘写入</span><strong>{monitor?.disk_write_mbps ?? "—"}<small>MB/s</small></strong></div>
        <div><span>已写入</span><strong>{monitor ? (monitor.file_size / 1024 / 1024).toFixed(1) : "—"}<small>MB</small></strong></div>
        <div><span>物理摄像头</span><strong>{camera?.physical_count ?? camera?.devices.length ?? 0}<small>台</small></strong></div>
      </div>
      {preflight && <div className="preflight-summary">
        <p><b>Recorder：</b>{recording ? "录制中" : "空闲"}{!recording && !failed && preflight.recorder.can_start ? "，可启动" : ""}</p>
        <p><b>视频节点：</b>{camera?.video_node_count ?? camera?.video_nodes?.length ?? camera?.devices.length ?? 0} 个</p>
        <p><b>当前采集节点：</b>{camera?.capture_nodes?.join("、") || "未发现"}</p>
        <p><b>摄像头：</b>{camera?.physical_devices?.map((item) => `${item.model}${item.serial ? `（${item.serial}）` : ""}`).join("；") || "未发现"}</p>
        <p><b>供电：</b>{preflight.system.power}</p>
      </div>}
    </section>
  );
}

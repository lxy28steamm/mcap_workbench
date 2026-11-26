"use client";

export type DeviceForm = {
  device: string; ip: string; username: string; port: string;
  auth_type: "password" | "key"; password: string; key_path: string; passphrase: string;
  duration: string; task_name: string; output_path: string; recorder_command: string;
  platform_url: string; token: string;
};

export function DeviceConnect({ value, busy, connected, onChange, onConnect, onPreflight }: {
  value: DeviceForm;
  busy: boolean;
  connected: boolean;
  onChange: (next: DeviceForm) => void;
  onConnect: () => void;
  onPreflight: () => void;
}) {
  const field = (name: keyof DeviceForm, next: string) => onChange({ ...value, [name]: next });
  return (
    <section className="device-panel device-connect">
      <header><div><span>DEVICE CONFIG</span><h2>设备配置</h2></div><i className={connected ? "online" : ""}>{connected ? "已连接" : "未连接"}</i></header>
      <div className="device-form-grid">
        <label>设备名称<input value={value.device} onChange={(e) => field("device", e.target.value)} placeholder="Ego-01" /></label>
        <label>设备 IP<input value={value.ip} onChange={(e) => field("ip", e.target.value)} placeholder="192.168.1.20" /></label>
        <label>SSH 用户名<input value={value.username} onChange={(e) => field("username", e.target.value)} placeholder="ego" autoComplete="username" /></label>
        <label>SSH 端口<input value={value.port} onChange={(e) => field("port", e.target.value)} inputMode="numeric" /></label>
        <label>认证方式<select value={value.auth_type} onChange={(e) => field("auth_type", e.target.value)}><option value="password">密码</option><option value="key">SSH Key</option></select></label>
        {value.auth_type === "password"
          ? <label>SSH 密码<input type="password" value={value.password} onChange={(e) => field("password", e.target.value)} autoComplete="current-password" /></label>
          : <><label>私钥路径<input value={value.key_path} onChange={(e) => field("key_path", e.target.value)} placeholder="/home/user/.ssh/id_ed25519" /></label><label>私钥口令<input type="password" value={value.passphrase} onChange={(e) => field("passphrase", e.target.value)} /></label></>}
        <label>录制时长（秒）<input value={value.duration} onChange={(e) => field("duration", e.target.value)} inputMode="numeric" /></label>
        <label>任务名称<input value={value.task_name} onChange={(e) => field("task_name", e.target.value)} placeholder="road_test_01" /></label>
        <label>MCAP 保存路径<input value={value.output_path} onChange={(e) => field("output_path", e.target.value)} placeholder="/data/records" /></label>
        <label>Recorder 命令<input value={value.recorder_command} onChange={(e) => field("recorder_command", e.target.value)} placeholder="./stereo_recorder" /></label>
        <label>检测平台地址<input value={value.platform_url} onChange={(e) => field("platform_url", e.target.value)} placeholder="https://mcap.example.com" /></label>
        <label>Token<input type="password" value={value.token} onChange={(e) => field("token", e.target.value)} autoComplete="off" /></label>
      </div>
      <p className="credential-note">密码、私钥口令与 Token 仅保留在当前浏览器和 Agent 内存会话，不写入任务记录或日志。</p>
      <div className="device-actions">
        <button className="primary-action" disabled={busy || connected} onClick={onConnect}>{busy ? "连接中…" : "连接测试"}</button>
        <button disabled={busy || !connected} onClick={onPreflight}>设备预检</button>
      </div>
    </section>
  );
}

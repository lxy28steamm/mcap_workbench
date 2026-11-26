"use client";

import { useState, type KeyboardEvent } from "react";
import { agentUrl, requestAgent } from "../lib/agent";
import { formatBytes } from "../utils";

type RemoteFile = { name: string; size: number; modified: number };
type Session = { session_id: string; device: string; ip: string };

const DEFAULT_MCAP_DIRECTORY = "/home/ls";

async function jsonRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await requestAgent(path, init);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.detail || `请求失败（HTTP ${response.status}）`);
  return payload as T;
}

export function DeviceMcapCopyPage() {
  const [form, setForm] = useState({ device: "", ip: "", username: "ls", port: "22", password: "", directory: DEFAULT_MCAP_DIRECTORY });
  const [session, setSession] = useState<Session | null>(null);
  const [files, setFiles] = useState<RemoteFile[]>([]);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("填写设备信息后点击“识别设备与文件”。");
  const [error, setError] = useState("");
  const [directoryMatches, setDirectoryMatches] = useState<string[]>([]);
  const [completingDirectory, setCompletingDirectory] = useState(false);

  const field = (name: keyof typeof form, value: string) => {
    setForm((current) => ({ ...current, [name]: value }));
    if (name === "directory") setDirectoryMatches([]);
  };
  const completeDirectory = async () => {
    if (!session) { setError("请先连接设备，再使用 Tab 补全远程目录"); return; }
    if (!form.directory.trim().startsWith("/")) { setError("请输入以 / 开头的远程绝对路径"); return; }
    if (completingDirectory) return;
    setCompletingDirectory(true); setError("");
    try {
      const result = await jsonRequest<{ matches: string[] }>(`/api/devices/${session.session_id}/directories/complete?path=${encodeURIComponent(form.directory.trim())}`);
      setDirectoryMatches(result.matches);
      if (result.matches.length === 1) {
        field("directory", result.matches[0]);
      } else if (result.matches.length > 1) {
        let common = result.matches[0];
        for (const match of result.matches.slice(1)) {
          while (common && !match.startsWith(common)) common = common.slice(0, -1);
        }
        if (common.length > form.directory.trim().length) setForm((current) => ({ ...current, directory: common }));
      } else {
        setStatus(`没有匹配的远程目录：${form.directory.trim()}`);
      }
    } catch (reason) { setError(reason instanceof Error ? reason.message : "远程目录补全失败"); }
    finally { setCompletingDirectory(false); }
  };
  const handleDirectoryKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key !== "Tab" || event.shiftKey) return;
    event.preventDefault();
    event.stopPropagation();
    event.nativeEvent.stopImmediatePropagation();
    void completeDirectory();
  };
  const loadFiles = async (active: Session, discover = false) => {
    const requestedDirectory = form.directory.trim();
    const safeUsername = /^[A-Za-z0-9._-]+$/.test(form.username.trim()) ? form.username.trim() : "";
    const searchRoots = [requestedDirectory, safeUsername ? `/home/${safeUsername}` : "", "/data"].filter(Boolean);
    const directories = discover
      ? [...new Set(searchRoots)]
      : [requestedDirectory];
    let result: { directory?: string; files: RemoteFile[] } | null = null;
    let matchedDirectory = requestedDirectory;
    let lastError: unknown = null;

    for (const directory of directories) {
      try {
        const candidate = await jsonRequest<{ directory?: string; files: RemoteFile[] }>(`/api/devices/${active.session_id}/mcap-files?directory=${encodeURIComponent(directory)}`);
        if (!result) { result = candidate; matchedDirectory = candidate.directory || directory; }
        if (candidate.files.length > 0) { result = candidate; matchedDirectory = candidate.directory || directory; break; }
      } catch (reason) { lastError = reason; }
    }
    if (!result) throw lastError || new Error("未找到可访问的 MCAP 数据目录");

    setFiles(result.files);
    setSelected(new Set());
    if (matchedDirectory !== requestedDirectory) setForm((current) => ({ ...current, directory: matchedDirectory }));
    setStatus(result.files.length
      ? `已识别设备 ${active.device}，递归搜寻 ${matchedDirectory} 后找到 ${result.files.length} 个 MCAP 文件。`
      : `已识别设备 ${active.device}，已递归搜寻 ${directories.join("、")}，未找到 MCAP 文件。`);
  };
  const connect = async () => {
    setBusy(true); setError(""); setStatus("正在连接设备并读取 MCAP 文件…");
    try {
      const active = await jsonRequest<Session>("/api/devices/connect", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ device: form.device, ip: form.ip, username: form.username, port: Number(form.port), auth_type: "password", password: form.password }),
      });
      setSession(active);
      setForm((current) => ({ ...current, password: "" }));
      await loadFiles(active, true);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "设备识别失败"); setStatus("识别失败"); }
    finally { setBusy(false); }
  };
  const copyOne = async (name: string) => {
    if (!session) return;
    setStatus(`正在只读复制并校验：${name}`);
    const result = await jsonRequest<{ size: number; download_url: string }>(`/api/devices/${session.session_id}/mcap-files/copy`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ directory: form.directory, name }),
    });
    setStatus(`复制和大小校验完成：${name}（${formatBytes(result.size)}），浏览器开始保存。`);
    const anchor = document.createElement("a");
    anchor.href = agentUrl(result.download_url); anchor.download = name.split("/").pop() || "recording.mcap";
    document.body.appendChild(anchor); anchor.click(); anchor.remove();
  };
  const copySelected = async () => {
    if (!selected.size) return setError("请至少选择一个 MCAP 文件");
    setBusy(true); setError("");
    try { for (const name of selected) await copyOne(name); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "复制失败"); }
    finally { setBusy(false); }
  };

  return <section className="device-copy-workspace">
    <section className="device-panel copy-connect-panel">
      <header><div><span>READ-ONLY DEVICE COPY</span><h2>识别设备</h2></div><i className={session ? "online" : ""}>{session ? "已连接" : "未连接"}</i></header>
      <div className="device-form-grid">
        <label>设备名称<input value={form.device} onChange={(e) => field("device", e.target.value)} placeholder="Ego-01" /></label>
        <label>设备 IP<input value={form.ip} onChange={(e) => field("ip", e.target.value)} placeholder="192.168.250.37" /></label>
        <label>SSH 用户名<input value={form.username} onChange={(e) => field("username", e.target.value)} /></label>
        <label>SSH 端口<input value={form.port} onChange={(e) => field("port", e.target.value)} inputMode="numeric" /></label>
        <label>SSH 密码<input type="password" value={form.password} onChange={(e) => field("password", e.target.value)} autoComplete="current-password" /></label>
        <label className="directory-complete-field">MCAP 数据目录
          <input value={form.directory} onChange={(e) => field("directory", e.target.value)}
            onKeyDownCapture={handleDirectoryKeyDown} role="combobox" aria-autocomplete="list" aria-haspopup="listbox"
            aria-controls="directory-complete-menu" aria-expanded={directoryMatches.length > 1} />
          <small>{session ? (completingDirectory ? "正在读取远程目录…" : "输入路径后按 Tab 自动补全") : "连接设备后可按 Tab 自动补全"}</small>
          {directoryMatches.length > 1 && <div id="directory-complete-menu" className="directory-complete-menu" role="listbox">{directoryMatches.map((match) => <button type="button" key={match} onMouseDown={(event) => event.preventDefault()} onClick={() => { field("directory", match); setDirectoryMatches([]); }} role="option" aria-selected={false}>{match}</button>)}</div>}
        </label>
      </div>
      <p className="credential-note">密码仅用于本次 Agent 内存会话，不写入任务记录。复制操作不会删除、移动、改名或写入远程文件。</p>
      <div className="device-actions"><button className="primary-action" disabled={busy || !form.device || !form.ip || !form.username} onClick={connect}>{busy ? "正在识别…" : "识别设备与文件"}</button><button disabled={busy || !session} onClick={() => session && void loadFiles(session)}>刷新文件列表</button></div>
    </section>
    <section className="device-panel copy-files-panel">
      <header><div><span>REMOTE MCAP FILES</span><h2>复制 MCAP 文件</h2></div><i>{files.length} 个</i></header>
      <div className="copy-toolbar"><button className="primary-action" disabled={busy || !selected.size} onClick={() => void copySelected()}>复制已选择 · {selected.size}</button><span>树莓派 → 本机 Agent 校验 → 浏览器保存</span></div>
      {error && <div className="device-error">{error}</div>}
      <p className="copy-status">{status}</p>
      {files.length > 0 ? <div className="copy-file-table"><div className="copy-file-head"><span /><span>文件</span><span>大小</span><span>修改时间</span><span>操作</span></div>{files.map((file) => <div key={file.name} className="copy-file-row"><input type="checkbox" checked={selected.has(file.name)} onChange={(event) => setSelected((current) => { const next = new Set(current); if (event.target.checked) next.add(file.name); else next.delete(file.name); return next; })} /><strong title={file.name}>{file.name}</strong><span>{formatBytes(file.size)}</span><span>{new Date(file.modified * 1000).toLocaleString("zh-CN", { hour12: false })}</span><button disabled={busy} onClick={() => void (async () => { setBusy(true); setError(""); try { await copyOne(file.name); } catch (reason) { setError(reason instanceof Error ? reason.message : "复制失败"); } finally { setBusy(false); } })()}>复制</button></div>)}</div> : <p className="empty-report">尚未读取到 MCAP 文件</p>}
    </section>
  </section>;
}

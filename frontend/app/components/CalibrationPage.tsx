"use client";

import { useState } from "react";
import { requestAgent } from "../lib/agent";

type Document = { name: string; content: string; sha256: string; sources: string[] };

export function CalibrationPage() {
  const [file, setFile] = useState<File | null>(null);
  const [documents, setDocuments] = useState<Document[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [finished, setFinished] = useState(false);
  async function read() {
    if (!file || busy) return;
    setBusy(true); setError(""); setDocuments([]); setFinished(false);
    try {
      const body = new FormData(); body.append("file", file);
      const response = await requestAgent("/api/calibrations", { method: "POST", body });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "读取失败");
      setDocuments(result.documents); setFinished(true);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "无法连接本地服务"); }
    finally { setBusy(false); }
  }
  function download(document: Document) {
    const url = URL.createObjectURL(new Blob([document.content], { type: "text/plain;charset=utf-8" }));
    const anchor = window.document.createElement("a"); anchor.href = url; anchor.download = document.name; anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return <section className="panel upload-panel">
    <div className="panel-heading"><div><span className="eyebrow">标定文件</span><h2>查看和导出相机 / IMU 标定</h2></div></div>
    <p>选择录制完成的 MCAP，读取其中的标定附件和元数据。相同内容合并显示；此操作不会修改原文件，也不会自动校正视频。</p>
    <input type="file" accept=".mcap" disabled={busy} onChange={event => { setFile(event.target.files?.[0] || null); setDocuments([]); setFinished(false); setError(""); }} />
    <button className="primary-button" disabled={!file || busy} onClick={() => void read()}>{busy ? "正在上传并读取…" : "读取标定"}</button>
    {error && <div className="error-banner" role="alert">{error}</div>}
    {finished && !documents.length && <p role="status">未找到标定附件或标定文本元数据。这不代表文件中不存在其他形式的标定消息。</p>}
    {documents.map(document => <article key={document.sha256} style={{ marginTop: 24 }}>
      <h3>{document.name}</h3><p>来源：{document.sources.join("、")}</p>
      <button className="ghost-button" onClick={() => download(document)}>下载标定文件</button>
      <details open><summary>查看完整参数</summary><pre style={{ overflow: "auto", maxHeight: 420, padding: 16, background: "#f3f5f7", color: "#17202a", borderRadius: 8 }}>{document.content}</pre></details>
    </article>)}
  </section>;
}

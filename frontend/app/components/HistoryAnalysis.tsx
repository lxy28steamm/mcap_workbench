"use client";

import { useEffect, useState } from "react";
import { agentUrl, requestAgent } from "../lib/agent";
import { normalizeJob } from "../lib/jobAdapter";
import type { HistoryRecord } from "../lib/historyManager";
import type { ResultItem } from "../types";
import { AnalysisDashboard } from "./AnalysisDashboard";
import { DetailedMetrics } from "./DetailedMetrics";

export function HistoryAnalysis({ record }: { record: HistoryRecord }) {
  const [results, setResults] = useState<ResultItem[] | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [tab, setTab] = useState<"analysis" | "metrics">("analysis");

  useEffect(() => {
    const controller = new AbortController();
    setResults(null);
    setError("");
    async function load() {
      try {
        const response = await requestAgent(`/api/jobs/${encodeURIComponent(record.id)}`, { signal: controller.signal });
        if (!response.ok) throw new Error(response.status === 404 ? "本地任务文件已不存在" : `任务读取失败（HTTP ${response.status}）`);
        const job = normalizeJob(await response.json());
        if (job.id !== record.id) throw new Error("任务结果与历史记录不匹配");
        const analyzed = [...new Map(job.results.filter((item) => item.analysis).map((item) => [item.source, item])).values()];
        if (!controller.signal.aborted) setResults(analyzed);
      } catch (reason) {
        if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "无法读取本地分析结果");
      }
    }
    void load();
    return () => controller.abort();
  }, [record.id, attempt]);

  return <section className="history-analysis" aria-label="历史任务分析结果">
    <nav className="result-tabs" aria-label="历史分析视图">
      <button className={tab === "analysis" ? "active" : ""} onClick={() => setTab("analysis")}>分析概览</button>
      <button className={tab === "metrics" ? "active" : ""} onClick={() => setTab("metrics")}>详细指标</button>
    </nav>
    <div className="tab-content">
      {error ? <div className="empty-inline"><strong>暂时无法展示分析</strong><p>{error}。请确认本地 Agent 已连接；已有下载入口仍保留。</p><button onClick={() => setAttempt((value) => value + 1)}>重新加载分析</button></div>
        : results === null ? <p role="status">正在读取已保存的分析结果，无需重新解析 MCAP…</p>
        : results.length === 0 ? <div className="empty-inline"><strong>此任务未保存分析指标</strong><p>可使用下方已有报告入口查看原始报告。</p></div>
        : tab === "analysis" ? <AnalysisDashboard results={results} /> : <DetailedMetrics results={results} />}
      {record.analysisResults.some((item) => item.reportUrl) && <div className="card-actions">
        {record.analysisResults.filter((item) => item.reportUrl).map((item) => <a key={item.source} href={agentUrl(item.reportUrl!)}>下载 {item.source} 分析 JSON</a>)}
      </div>}
    </div>
  </section>;
}

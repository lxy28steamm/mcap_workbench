export type UploadFileItem = { file: File; key: string };

export type FileSecurityResult = {
  status: "PASS" | "FAIL";
  code: string;
  message: string;
  filename: string;
  size: number;
  max_size: number;
  sha256: string;
};

export type AnalysisMetric = {
  metric: string;
  topic?: string;
  target?: string;
  actual?: string;
  result: "PASS" | "CHECK" | "FAIL" | "N/A" | string;
  note?: string;
};

export type TopicCandidate = {
  topic: string;
  kind?: string;
  media_format?: string;
  message_count?: number;
  hz?: number;
};

export type McapAnalysis = {
  status: "PASS" | "CHECK" | "FAIL" | "ERROR";
  counts: Record<string, number>;
  file_size_mb?: number;
  duration_s?: number;
  total_messages?: number;
  topic_count?: number;
  total_payload_bytes?: number;
  capture_efficiency_pct?: number;
  frame_diagnostics?: {
    topic?: string;
    frame_count?: number;
    average_fps?: number;
    interval_p95_ms?: number;
    interval_max_ms?: number;
    estimated_missing_frames?: number;
  };
  sync_analysis?: {
    status: "PASS" | "CHECK" | "N/A" | string;
    summary?: string;
    data_impact?: string;
    timestamp_issue_count?: number;
    rgb_topic?: string;
    gray_topic?: string;
    imu_topic?: string;
    rgb_to_imu?: SyncPairDiagnostics;
    gray_to_imu?: SyncPairDiagnostics;
    rgb_to_gray?: SyncPairDiagnostics;
    start_offsets?: { imu_minus_rgb_ms?: number; gray_minus_rgb_ms?: number };
    end_offsets?: { imu_minus_rgb_ms?: number; gray_minus_rgb_ms?: number };
  };
  metrics: AnalysisMetric[];
  selected_topics: TopicCandidate[];
  sensors?: Record<string, {
    kind: string;
    status: string;
    topic?: string;
    format?: string;
    rate?: string;
    rate_target?: string;
    resolution?: string;
    resolution_target?: string;
    count?: number | string;
    rate_unit?: string;
  }>;
  error?: string;
  report_url?: string;
};

export type SyncPairDiagnostics = {
  sample_count?: number;
  signed_p50_ms?: number;
  abs_p50_ms?: number;
  abs_p95_ms?: number;
  abs_p99_ms?: number;
  abs_max_ms?: number;
  over_5ms?: number;
  over_10ms?: number;
  first_signed_ms?: number;
  last_signed_ms?: number;
};

export type ResultItem = {
  source: string;
  name: string;
  topic?: string;
  codec?: string;
  width?: number;
  height?: number;
  frames?: number;
  source_frames?: number;
  missing_frames?: number;
  completeness_pct?: number;
  conversion_warning?: string;
  data_impact?: string;
  fps?: number;
  blur_score?: number;
  crop_applied?: boolean;
  method?: string;
  size: number;
  view_url?: string;
  download_url: string;
  report_url: string;
  analysis?: McapAnalysis;
  analysis_only?: boolean;
};

export type LeRobotResult = {
  source: string;
  name: string;
  version?: string;
  robot_type?: string;
  fps?: number;
  episodes?: number;
  frames?: number;
  completeness_pct?: number;
  data_size_mb?: number;
  video_size_mb?: number;
  archive_size: number;
  download_url: string;
  info_url: string;
  preview_url?: string;
  camera_previews?: {
    key?: string;
    label?: string;
    preview_url: string;
  }[];
};

export type Job = {
  id: string;
  status: "queued" | "processing" | "completed" | "failed";
  progress: number;
  created_at: string;
  updated_at?: string;
  started_at?: string;
  finished_at?: string;
  file_count: number;
  files: { name: string; size: number; security?: FileSecurityResult }[];
  security_status?: "PASS" | "FAIL";
  message: string;
  min_decode_ratio: number;
  create_lerobot?: boolean;
  lerobot_fps?: number;
  results: ResultItem[];
  lerobot_results: LeRobotResult[];
  lerobot_errors: { source: string; error: string }[];
  succeeded_count: number;
  failed_count: number;
  return_code?: number;
  pending_operation?: string;
  error?: string;
};

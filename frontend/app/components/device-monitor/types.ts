export type DeviceSession = {
  session_id: string;
  device: string;
  ip: string;
  connect_time: string;
  status: "connected";
};

export type PreflightReport = {
  checked_at: string;
  status: "ready" | "warning" | "blocked";
  camera: {
    devices: string[];
    status: string;
    physical_count?: number;
    video_node_count?: number;
    video_nodes?: string[];
    capture_nodes?: string[];
    physical_devices?: Array<{
      key: string;
      model: string;
      serial: string;
      path: string;
      nodes: string[];
      capture_nodes: string[];
    }>;
  };
  recorder: { processes: string[]; status: string; can_start: boolean };
  system: {
    cpu: string;
    memory: string;
    disk: string;
    temperature?: number | null;
    power: string;
    network: string;
  };
  error?: string | null;
};

export type RecordingTask = {
  id: string;
  device: string;
  ip: string;
  task_name: string;
  start_time?: string | null;
  end_time?: string | null;
  duration: number;
  status: "idle" | "prechecking" | "starting" | "recording" | "stopping" | "finalizing" | "completed" | "failed";
  progress: number;
  file_path: string;
  message: string;
  recording?: boolean;
  quality_status?: string;
  sensor_state?: { rgb: string; depth: string; imu: string };
  existing_job_id?: string | null;
  monitor?: {
    timestamp: string;
    file_size: number;
    disk_write_mbps: number;
    temperature?: number | null;
    rgb?: { status: string; fps?: number; frames?: number; lost?: number };
    depth?: { status: string; fps?: number; frames?: number; invalid?: number };
    imu?: { status: string; hz?: number; messages?: number; missing?: number };
  } | null;
  quality_report?: {
    status: string;
    file_size_mb?: number;
    duration_s?: number;
    integrity?: { status: string; file_size: number; sha256: string; created_at: string; modified_at: string };
    sensors?: Record<string, { status?: string; rate?: string; count?: number | string }>;
    metrics?: Array<{ metric: string; result: string; actual?: string; note?: string }>;
  } | null;
};

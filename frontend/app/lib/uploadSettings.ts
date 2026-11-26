export const UPLOAD_SETTINGS_KEY = "mcap-web-upload-settings-v1";

export type UploadSettings = {
  createLerobot: boolean;
  lerobotFps: string;
};

export const HIGHEST_QUALITY_DEFAULTS: UploadSettings = {
  createLerobot: true,
  lerobotFps: "12",
};

type StorageLike = Pick<Storage, "getItem" | "setItem">;

export function normalizeUploadSettings(value: unknown): UploadSettings {
  const item = value && typeof value === "object" ? value as Partial<UploadSettings> : {};
  return {
    createLerobot: typeof item.createLerobot === "boolean"
      ? item.createLerobot
      : HIGHEST_QUALITY_DEFAULTS.createLerobot,
    lerobotFps: HIGHEST_QUALITY_DEFAULTS.lerobotFps,
  };
}

export function loadUploadSettings(storage: StorageLike): UploadSettings {
  try {
    const raw = storage.getItem(UPLOAD_SETTINGS_KEY);
    return raw ? normalizeUploadSettings(JSON.parse(raw)) : { ...HIGHEST_QUALITY_DEFAULTS };
  } catch {
    return { ...HIGHEST_QUALITY_DEFAULTS };
  }
}

export function saveUploadSettings(storage: StorageLike, settings: UploadSettings): void {
  storage.setItem(UPLOAD_SETTINGS_KEY, JSON.stringify(normalizeUploadSettings(settings)));
}

export function appendUploadSettings(formData: FormData, settings: UploadSettings): void {
  const normalized = normalizeUploadSettings(settings);
  formData.append("create_lerobot", String(normalized.createLerobot));
  formData.append("lerobot_fps", HIGHEST_QUALITY_DEFAULTS.lerobotFps);
}

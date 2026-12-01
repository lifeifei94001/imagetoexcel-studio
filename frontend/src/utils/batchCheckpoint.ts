import type { DocScenarioType } from "../api/convertApi";

export interface CheckpointFileEntry {
  id: string;
  name: string;
  type: string;
  size: number;
  blob: Blob;
}

export interface SliceCheckpoint {
  totalSlices: number;
  seamMode: "smart_seam" | "overlap" | "single";
  hasHeaderAnchor: boolean;
  inheritedHeaderHint: string;
  completedSlices: Record<number, Record<string, unknown>>;
}

export interface BatchCheckpointSettings {
  mode: "excel" | "text";
  docType: DocScenarioType;
  outputMode: "all_in_one" | "per_image";
  mergePerImage: boolean;
  pricesOnly: boolean;
  dualVerify: boolean;
  hydrogenJudge?: boolean;
  modelTier: "fast" | "accurate";
  forceDemo: boolean;
  customHint: string;
}

export interface BatchCheckpointRecord {
  version: 1;
  jobUid: string;
  title: string;
  createdAt: number;
  updatedAt: number;
  stoppedByUser: boolean;
  settings: BatchCheckpointSettings;
  files: CheckpointFileEntry[];
  itemStatuses: Array<"pending" | "processing" | "completed" | "failed">;
  itemMessages: string[];
  itemQuoteTitles: string[];
  sliceProgress: Record<number, SliceCheckpoint>;
}

export interface RecentBatchArchive {
  version: 1;
  jobUid: string;
  title: string;
  createdAt: number;
  updatedAt: number;
  totalBytes: number;
  settings: BatchCheckpointSettings;
  files: CheckpointFileEntry[];
  itemQuoteTitles: string[];
}

const DB_NAME = "i2e_resumable_batch_db_v1";
const STORE_NAME = "checkpoints";
const ACTIVE_KEY = "active_batch"; // 兼容旧版整包记录读取与清理
const ACTIVE_META_KEY = "active_batch_meta"; // 轻量级进度/切片元数据（每次仅写几 KB）
const ACTIVE_FILES_KEY = "active_batch_files"; // 原图二进制 Blob 数组（仅开跑/恢复时写入 1 次）
const LAST_ARCHIVE_KEY = "last_completed_batch";

type BatchCheckpointMetaRecord = Omit<BatchCheckpointRecord, "files">;
let checkpointWriteChain: Promise<boolean> = Promise.resolve(true);

function openCheckpointDb(): Promise<IDBDatabase | null> {
  if (typeof indexedDB === "undefined") {
    return Promise.resolve(null);
  }
  return new Promise((resolve) => {
    try {
      const req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE_NAME)) {
          db.createObjectStore(STORE_NAME);
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

function buildMetaOnly(record: BatchCheckpointRecord): BatchCheckpointMetaRecord {
  return {
    version: record.version,
    jobUid: record.jobUid,
    title: record.title,
    createdAt: record.createdAt,
    updatedAt: Date.now(),
    stoppedByUser: record.stoppedByUser,
    settings: record.settings,
    itemStatuses: [...record.itemStatuses],
    itemMessages: [...record.itemMessages],
    itemQuoteTitles: [...record.itemQuoteTitles],
    sliceProgress: { ...record.sliceProgress },
  };
}

/** 持久化完整批处理断点（原图 Blob + 轻量元数据分开存键，仅在开跑或恢复时写 1 次原图）。 */
export function saveBatchCheckpoint(record: BatchCheckpointRecord): Promise<boolean> {
  const run = async (): Promise<boolean> => {
    const db = await openCheckpointDb();
    if (!db) return false;
    return new Promise((resolve) => {
      try {
        const tx = db.transaction(STORE_NAME, "readwrite");
        const store = tx.objectStore(STORE_NAME);
        store.put(record.files, ACTIVE_FILES_KEY);
        store.put(buildMetaOnly(record), ACTIVE_META_KEY);
        store.delete(ACTIVE_KEY);
        tx.oncomplete = () => {
          db.close();
          resolve(true);
        };
        tx.onerror = () => {
          db.close();
          resolve(false);
        };
      } catch {
        db.close();
        resolve(false);
      }
    });
  };
  checkpointWriteChain = checkpointWriteChain.then(run, run);
  return checkpointWriteChain;
}

/** 仅持久化轻量断点进度/切片 JSON（不重写几十 MB 原图 Blob，耗时 <2ms，彻底消除切片落盘卡顿）。 */
export function saveBatchCheckpointMeta(record: BatchCheckpointRecord): Promise<boolean> {
  const run = async (): Promise<boolean> => {
    const db = await openCheckpointDb();
    if (!db) return false;
    return new Promise((resolve) => {
      try {
        const tx = db.transaction(STORE_NAME, "readwrite");
        const store = tx.objectStore(STORE_NAME);
        store.put(buildMetaOnly(record), ACTIVE_META_KEY);
        tx.oncomplete = () => {
          db.close();
          resolve(true);
        };
        tx.onerror = () => {
          db.close();
          resolve(false);
        };
      } catch {
        db.close();
        resolve(false);
      }
    });
  };
  checkpointWriteChain = checkpointWriteChain.then(run, run);
  return checkpointWriteChain;
}

/** 读取未完成的批处理断点记录（优先读取分键新版，自动兼容旧版整包记录）。 */
export async function loadBatchCheckpoint(): Promise<BatchCheckpointRecord | null> {
  const db = await openCheckpointDb();
  if (!db) return null;
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readonly");
      const store = tx.objectStore(STORE_NAME);
      const reqMeta = store.get(ACTIVE_META_KEY);
      const reqFiles = store.get(ACTIVE_FILES_KEY);
      const reqLegacy = store.get(ACTIVE_KEY);
      tx.oncomplete = () => {
        db.close();
        const meta = reqMeta.result as BatchCheckpointMetaRecord | undefined;
        const files = reqFiles.result as CheckpointFileEntry[] | undefined;
        if (meta && meta.version === 1 && Array.isArray(files) && files.length > 0) {
          resolve({ ...meta, files });
          return;
        }
        const legacy = reqLegacy.result as BatchCheckpointRecord | undefined;
        if (legacy && legacy.version === 1 && Array.isArray(legacy.files) && legacy.files.length > 0) {
          resolve(legacy);
          return;
        }
        resolve(null);
      };
      tx.onerror = () => {
        db.close();
        resolve(null);
      };
    } catch {
      db.close();
      resolve(null);
    }
  });
}

/** 彻底清理本地断点缓存（任务全部完成或用户点击作废时调用）。 */
export async function clearBatchCheckpoint(): Promise<void> {
  await checkpointWriteChain.catch(() => {});
  const db = await openCheckpointDb();
  if (!db) return;
  await new Promise<void>((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readwrite");
      const store = tx.objectStore(STORE_NAME);
      store.delete(ACTIVE_META_KEY);
      store.delete(ACTIVE_FILES_KEY);
      store.delete(ACTIVE_KEY);
      tx.oncomplete = () => {
        db.close();
        resolve();
      };
      tx.onerror = () => {
        db.close();
        resolve();
      };
    } catch {
      db.close();
      resolve();
    }
  });
}

/**
 * 持久化「最近 1 批」原图缓存至本地 IndexedDB（自动覆盖上一批，始终最多仅占最近 1 批空间）。
 * 用于单张原位重跑、整批一键装回队列，以及刷新/重开浏览器后恢复左侧原图对照预览。
 */
export async function saveRecentBatchArchive(archive: RecentBatchArchive): Promise<boolean> {
  const db = await openCheckpointDb();
  if (!db) return false;
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readwrite");
      const store = tx.objectStore(STORE_NAME);
      const totalBytes = archive.files.reduce((acc, f) => acc + (f.size || f.blob?.size || 0), 0);
      const safeArchive: RecentBatchArchive = {
        ...archive,
        totalBytes,
        updatedAt: Date.now(),
      };
      store.put(safeArchive, LAST_ARCHIVE_KEY);
      tx.oncomplete = () => {
        db.close();
        resolve(true);
      };
      tx.onerror = () => {
        db.close();
        resolve(false);
      };
    } catch {
      db.close();
      resolve(false);
    }
  });
}

/** 读取最近 1 批原图本地缓存；若无记录返回 null。 */
export async function loadRecentBatchArchive(): Promise<RecentBatchArchive | null> {
  const db = await openCheckpointDb();
  if (!db) return null;
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readonly");
      const store = tx.objectStore(STORE_NAME);
      const req = store.get(LAST_ARCHIVE_KEY);
      req.onsuccess = () => {
        db.close();
        const data = req.result as RecentBatchArchive | undefined;
        if (!data || data.version !== 1 || !Array.isArray(data.files) || data.files.length === 0) {
          resolve(null);
          return;
        }
        resolve(data);
      };
      req.onerror = () => {
        db.close();
        resolve(null);
      };
    } catch {
      db.close();
      resolve(null);
    }
  });
}

/** 清空最近 1 批原图本地缓存，释放浏览器磁盘占用。 */
export async function clearRecentBatchArchive(): Promise<void> {
  const db = await openCheckpointDb();
  if (!db) return;
  await new Promise<void>((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).delete(LAST_ARCHIVE_KEY);
      tx.oncomplete = () => {
        db.close();
        resolve();
      };
      tx.onerror = () => {
        db.close();
        resolve();
      };
    } catch {
      db.close();
      resolve();
    }
  });
}

/** 将 IndexedDB 中保存的 Blob 还原为标准 File 对象以复用完整切片/上传链路。 */
export function checkpointEntryToFile(entry: CheckpointFileEntry): File {
  if (entry.blob instanceof File && entry.blob.name === entry.name) {
    return entry.blob;
  }
  return new File([entry.blob], entry.name, {
    type: entry.type || entry.blob.type || "image/png",
  });
}

/** 统计断点记录里的已完成图片数与缓存切片总数，用于顶部恢复横幅展示。 */
export function summarizeCheckpoint(cp: BatchCheckpointRecord): {
  total: number;
  completed: number;
  remaining: number;
  cachedSliceCount: number;
} {
  const total = cp.files.length;
  const completed = cp.itemStatuses.filter((s) => s === "completed").length;
  let cachedSliceCount = 0;
  for (const [idxStr, sp] of Object.entries(cp.sliceProgress || {})) {
    const idx = Number(idxStr);
    if (cp.itemStatuses[idx] !== "completed" && sp?.completedSlices) {
      cachedSliceCount += Object.keys(sp.completedSlices).length;
    }
  }
  return {
    total,
    completed,
    remaining: Math.max(0, total - completed),
    cachedSliceCount,
  };
}

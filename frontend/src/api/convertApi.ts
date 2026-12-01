import axios from "axios";

export type ColumnSemanticType = "text" | "number" | "currency" | "percent" | "date";
export type DocScenarioType = "auto" | "quotation" | "general";

export interface CellWarning {
  row: number;
  col: number;
  reason: string;
}

export interface MergeRange {
  start_row: number;
  start_col: number;
  end_row: number;
  end_col: number;
}

export interface ExtractedSheet {
  name: string;
  export_filename?: string;
  headers: string[];
  col_types: ColumnSemanticType[];
  rows: string[][];
  merges: MergeRange[];
  warnings: CellWarning[];
  section_header_rows?: number[];
  source_filename?: string;
  style_preset?: "quotation" | "general";
}

export interface QuotationGroup {
  source_filename: string;
  quote_title: string;
  document_notes: string;
  engine: string;
  is_demo: boolean;
  notice: string;
  detected_doc_type?: "quotation" | "general";
  suggest_split_sheets?: boolean;
  merged_sheet: ExtractedSheet;
  raw_sheets: ExtractedSheet[];
  plain_text?: string;
}

export interface QuotaInfo {
  quota_date: string;
  used_count: number;
  daily_limit: number;
  unlimited?: boolean;
  remaining: number;
  gemini_configured?: boolean;
  gemini_key_count?: number;
  model?: string;
  b2_configured?: boolean;
  model_dict_count?: number;
}

export interface ModelCodeMappingItem {
  id: number;
  model_name: string;
  network_code: string;
  norm_model: string;
  norm_code: string;
  brand_hint: string;
  canonical_brand?: string;
  source: string;
  hit_count: number;
  updated_at?: string;
}

export interface ModelDictBrandSummary {
  brand: string;
  count: number;
}

export interface ExtractResponse {
  title: string;
  mode: string;
  output_mode: "all_in_one" | "per_image";
  engine: string;
  is_demo: boolean;
  notice: string;
  sheets: ExtractedSheet[];
  quotations?: QuotationGroup[];
  plain_text: string;
  quota: QuotaInfo;
}

export interface ConversionRecord {
  id: number;
  filename: string;
  file_size_bytes: number;
  mode: string;
  engine: string;
  sheet_count: number;
  row_count: number;
  col_count: number;
  warning_count: number;
  status: string;
  created_at?: string;
}

export interface BatchJobItem {
  id: number;
  job_uid: string;
  item_index: number;
  source_filename: string;
  quote_title: string;
  engine: string;
  is_demo: boolean;
  row_count: number;
  col_count: number;
  warning_count: number;
  xlsx_b2_key: string;
  xlsx_filename: string;
  status: string;
  error_message: string;
  created_at?: string;
}

export interface BatchJob {
  id: number;
  job_uid: string;
  title: string;
  mode: string;
  output_mode: "all_in_one" | "per_image";
  merge_per_image: boolean;
  total_items: number;
  completed_items: number;
  failed_items: number;
  status: string;
  zip_b2_key: string;
  zip_filename: string;
  json_b2_key: string;
  storage_backend: string;
  can_download_zip?: boolean;
  completed_xlsx_count?: number;
  created_at?: string;
  updated_at?: string;
  items: BatchJobItem[];
}

export interface ActiveJobSummary {
  job_uid: string;
  title: string;
  completed_items: number;
  total_items: number;
  created_at?: string;
  updated_at?: string;
  elapsed_seconds: number;
  is_self: boolean;
}

export interface ActiveJobsResponse {
  has_other_active: boolean;
  other_active_jobs: ActiveJobSummary[];
  active_jobs: ActiveJobSummary[];
}

export interface AuthStatus {
  auth_required: boolean;
  auth_configured: boolean;
  authenticated: boolean;
  username: string;
}

export interface LoginResponse {
  access_token: string;
  token_type: string;
  username: string;
  expires_at: number;
}

export interface StorageStats {
  backend: string;
  bucket: string;
  file_count: number;
  total_bytes: number;
}

export interface ClearRecordsResponse {
  cleared: boolean;
  deleted_jobs: number;
  deleted_records: number;
  deleted_files: number;
  freed_bytes: number;
  storage_warning?: string;
}

const AUTH_TOKEN_STORAGE_KEY = "i2e_auth_token_v1";
const CLIENT_SESSION_KEY = "i2e_client_tab_id_v1";
let unauthorizedCallback: (() => void) | null = null;

export function getClientSessionId(): string {
  try {
    let cid = sessionStorage.getItem(CLIENT_SESSION_KEY);
    if (!cid) {
      cid = `tab_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
      sessionStorage.setItem(CLIENT_SESSION_KEY, cid);
    }
    return cid;
  } catch {
    return `tab_${Math.random().toString(36).slice(2, 10)}`;
  }
}

export function getStoredAuthToken(): string {
  try {
    return localStorage.getItem(AUTH_TOKEN_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

export function setStoredAuthToken(token: string): void {
  try {
    if (token) {
      localStorage.setItem(AUTH_TOKEN_STORAGE_KEY, token);
    } else {
      localStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
    }
  } catch {
    // 忽略浏览器隐私模式存储限制
  }
}

export function clearStoredAuthToken(): void {
  setStoredAuthToken("");
}

export function setUnauthorizedHandler(handler: () => void): void {
  unauthorizedCallback = handler;
}

const http = axios.create({
  baseURL: "/api",
  timeout: 65000,
});

http.interceptors.request.use((config) => {
  const token = getStoredAuthToken();
  if (token) {
    config.headers = config.headers || {};
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

http.interceptors.response.use(
  (resp) => resp,
  (err) => {
    if (axios.isAxiosError(err) && err.response?.status === 401) {
      const reqUrl = String(err.config?.url || "");
      if (!reqUrl.includes("/auth/login")) {
        clearStoredAuthToken();
        unauthorizedCallback?.();
      }
    }
    return Promise.reject(err);
  }
);

export function isRequestCanceledError(err: unknown): boolean {
  if (axios.isCancel(err)) return true;
  if (err instanceof Error && (err.name === "AbortError" || err.name === "CanceledError" || err.name === "TaskAbortedError")) {
    return true;
  }
  if (axios.isAxiosError(err) && err.code === "ERR_CANCELED") {
    return true;
  }
  return false;
}

export function isNetworkOfflineError(err: unknown): boolean {
  if (typeof navigator !== "undefined" && navigator.onLine === false) {
    return true;
  }
  if (axios.isAxiosError(err)) {
    if (err.code === "ERR_CANCELED") return false;
    // 无 HTTP 响应对象（断网 / DNS 失败 / Wi-Fi 切换断开）
    if (!err.response && (err.code === "ERR_NETWORK" || err.message.toLowerCase().includes("network error"))) {
      return true;
    }
  }
  return false;
}

export function extractApiError(err: unknown): string {
  if (isRequestCanceledError(err)) {
    return "任务已手动停止";
  }
  if (axios.isAxiosError(err)) {
    const status = err.response?.status;
    const rawData = err.response?.data;
    const detail =
      typeof rawData === "object" && rawData !== null
        ? (rawData as { detail?: unknown; message?: unknown }).detail ||
          (rawData as { detail?: unknown; message?: unknown }).message
        : undefined;
    if (typeof detail === "string" && detail.trim()) {
      const cleaned = detail.trim();
      if (!cleaned.toLowerCase().includes("cloudflare") && !cleaned.toLowerCase().includes("origin web server")) {
        return cleaned;
      }
    }
    const rawText = typeof rawData === "string" ? rawData : "";
    if (
      status === 502 ||
      status === 520 ||
      status === 522 ||
      status === 524 ||
      status === 504 ||
      rawText.toLowerCase().includes("cloudflare") ||
      rawText.toLowerCase().includes("origin web server")
    ) {
      return `模型通道临时限流或网关超时 (HTTP ${status || 502})，可稍等片刻后点「仅重试失败图片」补跑`;
    }
    if (err.code === "ECONNABORTED") {
      const reqUrl = String(err.config?.url || "");
      const isOcrRoute =
        reqUrl.includes("/extract-slice") ||
        reqUrl.includes("/process-item") ||
        reqUrl.includes("/judge-conflicts") ||
        reqUrl === "/extract";
      if (isOcrRoute) {
        return "单段识别请求超时，请点击「重试失败图片」补跑或切单模型";
      }
      return "服务端或云端数据库响应超时，请稍后重试（若持续超时请检查 Turso 数据库状态）";
    }
    return err.message || "网络请求失败";
  }
  return err instanceof Error ? err.message : "发生未知异常";
}

function triggerBlobDownload(blob: Blob, fallbackName: string, contentDisposition?: string): string {
  let dlName = fallbackName;
  if (contentDisposition) {
    const utf8Match = contentDisposition.match(/filename\*=UTF-8''([^;]+)/i);
    if (utf8Match?.[1]) {
      dlName = decodeURIComponent(utf8Match[1]);
    } else {
      const asciiMatch = contentDisposition.match(/filename="?([^";]+)"?/i);
      if (asciiMatch?.[1]) dlName = asciiMatch[1];
    }
  }
  const blobUrl = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = blobUrl;
  link.download = dlName;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(blobUrl), 1500);
  return dlName;
}

export async function fetchAuthStatus(): Promise<AuthStatus> {
  const { data } = await http.get<AuthStatus>("/auth/status", { timeout: 10000 });
  return data;
}

export async function loginWithPassword(username: string, password: string): Promise<LoginResponse> {
  const { data } = await http.post<LoginResponse>("/auth/login", { username, password }, { timeout: 15000 });
  setStoredAuthToken(data.access_token);
  return data;
}

export async function fetchHealth() {
  const { data } = await http.get<{
    status: string;
    auth_required?: boolean;
    authenticated?: boolean;
    username?: string;
    db_mode?: string;
    gemini_configured?: boolean;
    model?: string;
    b2_configured?: boolean;
    b2_bucket?: string;
  }>("/health", { timeout: 8000 });
  return data;
}

export async function fetchQuota(): Promise<QuotaInfo> {
  const { data } = await http.get<QuotaInfo>("/quota", { timeout: 22000 });
  return data;
}

export async function updateQuotaConfig(params: {
  dailyLimit?: number;
  unlimited?: boolean;
  resetUsed?: boolean;
}): Promise<QuotaInfo> {
  const payload: Record<string, unknown> = {};
  if (params.dailyLimit !== undefined) payload.daily_limit = params.dailyLimit;
  if (params.unlimited !== undefined) payload.unlimited = params.unlimited;
  if (params.resetUsed !== undefined) payload.reset_used = params.resetUsed;
  const { data } = await http.put<QuotaInfo>("/quota", payload);
  return data;
}

export async function fetchHistory(): Promise<ConversionRecord[]> {
  const { data } = await http.get<ConversionRecord[]>("/history");
  return data;
}

export async function fetchModelDict(
  query = "",
  brand = "",
  limit = 500
): Promise<{ total: number; brands: ModelDictBrandSummary[]; items: ModelCodeMappingItem[] }> {
  const params: Record<string, string | number> = { limit };
  if (query.trim()) params.q = query.trim();
  if (brand.trim()) params.brand = brand.trim();
  const { data } = await http.get<{ total: number; brands: ModelDictBrandSummary[]; items: ModelCodeMappingItem[] }>(
    "/model-dict",
    { params }
  );
  return data;
}

export async function upsertModelDict(params: {
  items: Array<{ model_name: string; network_code: string; brand_hint?: string }>;
  source?: "manual" | "auto_edit" | "sheet_import";
}): Promise<{ created: number; updated: number; skipped: number; total: number }> {
  const { data } = await http.post("/model-dict/upsert", {
    items: params.items,
    source: params.source || "manual",
  });
  return data;
}

export async function deleteModelDictItem(id: number): Promise<{ deleted: boolean; id: number; total: number }> {
  const { data } = await http.delete(`/model-dict/${id}`);
  return data;
}

export async function clearModelDict(): Promise<{ cleared: boolean; deleted: number; total: number }> {
  const { data } = await http.delete("/model-dict");
  return data;
}

export async function deleteModelDictByBrand(
  brand: string
): Promise<{ deleted: number; brand: string; total: number }> {
  const { data } = await http.post("/model-dict/delete-by-brand", { brand });
  return data;
}

export async function batchDeleteModelDict(ids: number[]): Promise<{ deleted: number; total: number }> {
  const { data } = await http.post("/model-dict/batch-delete", { ids });
  return data;
}

export async function batchUpdateModelDictBrand(
  ids: number[],
  brand: string
): Promise<{ updated: number; brand: string; total: number }> {
  const { data } = await http.post("/model-dict/batch-update-brand", { ids, brand });
  return data;
}

export async function deleteHistoryRecord(id: number): Promise<void> {
  await http.delete(`/history/${id}`);
}

export async function createBatchJob(params: {
  title: string;
  mode: "excel" | "text";
  outputMode: "all_in_one" | "per_image";
  mergePerImage: boolean;
  totalItems: number;
  clientId?: string;
}): Promise<BatchJob> {
  const { data } = await http.post<BatchJob>(
    "/jobs",
    {
      title: params.title,
      mode: params.mode,
      output_mode: params.outputMode,
      merge_per_image: params.mergePerImage,
      total_items: params.totalItems,
      client_id: params.clientId || getClientSessionId(),
    },
    { timeout: 25000 }
  );
  return data;
}

export async function fetchActiveJobs(clientId?: string): Promise<ActiveJobsResponse> {
  const { data } = await http.get<ActiveJobsResponse>("/jobs/active", {
    params: { client_id: clientId || getClientSessionId() },
    timeout: 12000,
  });
  return data;
}

export async function sendJobHeartbeat(jobUid: string, clientId?: string): Promise<void> {
  await http.post(
    `/jobs/${jobUid}/heartbeat`,
    {
      client_id: clientId || getClientSessionId(),
    },
    { timeout: 12000 }
  );
}

export async function resumeBatchJob(
  jobUid: string,
  clientId?: string
): Promise<{
  job_uid: string;
  title: string;
  total_items: number;
  completed_indices: number[];
  completed_meta: Record<string, { quote_title: string; row_count: number; warning_count: number }>;
}> {
  const { data } = await http.post(
    `/jobs/${jobUid}/resume`,
    {
      client_id: clientId || getClientSessionId(),
    },
    { timeout: 25000 }
  );
  return data;
}

export async function processBatchJobItem(params: {
  jobUid: string;
  file: File;
  itemIndex: number;
  mode: "excel" | "text";
  forceDemo: boolean;
  customHint?: string;
  mergePerImage: boolean;
  modelTier?: "fast" | "accurate";
  pricesOnly?: boolean;
  docType?: DocScenarioType;
  dualVerify?: boolean;
  hydrogenJudge?: boolean;
  signal?: AbortSignal;
}): Promise<{
  job_uid: string;
  item: BatchJobItem;
  quotation: QuotationGroup;
  quota: QuotaInfo;
}> {
  const formData = new FormData();
  formData.append("file", params.file);
  formData.append("item_index", String(params.itemIndex));
  formData.append("mode", params.mode);
  formData.append("force_demo", String(params.forceDemo));
  formData.append("merge_per_image", String(params.mergePerImage));
  formData.append("model_tier", params.modelTier || "fast");
  formData.append("prices_only", String(Boolean(params.pricesOnly)));
  formData.append("doc_type", params.docType || "auto");
  formData.append("dual_verify", String(params.dualVerify ?? true));
  formData.append("hydrogen_judge", String(params.hydrogenJudge ?? true));
  if (params.customHint?.trim()) {
    formData.append("custom_hint", params.customHint.trim());
  }
  const { data } = await http.post(`/jobs/${params.jobUid}/process-item`, formData, {
    headers: { "Content-Type": "multipart/form-data" },
    signal: params.signal,
  });
  return data;
}

export async function extractSlice(params: {
  file: File;
  sliceIndex: number;
  mode: "excel" | "text";
  forceDemo: boolean;
  customHint?: string;
  modelTier?: "fast" | "accurate";
  pricesOnly?: boolean;
  docType?: DocScenarioType;
  dualVerify?: boolean;
  hydrogenJudge?: boolean;
  signal?: AbortSignal;
}): Promise<Record<string, unknown>> {
  const formData = new FormData();
  formData.append("file", params.file);
  formData.append("slice_index", String(params.sliceIndex));
  formData.append("mode", params.mode);
  formData.append("force_demo", String(params.forceDemo));
  formData.append("model_tier", params.modelTier || "fast");
  formData.append("prices_only", String(Boolean(params.pricesOnly)));
  formData.append("doc_type", params.docType || "auto");
  formData.append("dual_verify", String(params.dualVerify ?? true));
  formData.append("hydrogen_judge", String(params.hydrogenJudge ?? true));
  if (params.customHint?.trim()) {
    formData.append("custom_hint", params.customHint.trim());
  }
  const { data } = await http.post("/extract-slice", formData, {
    headers: { "Content-Type": "multipart/form-data" },
    signal: params.signal,
  });
  return data;
}

export async function judgeSliceConflicts(params: {
  file: File;
  rawSheets: unknown[];
  quoteTitle?: string;
  signal?: AbortSignal;
}): Promise<{
  raw_sheets: unknown[];
  fixed_count: number;
  remaining_warnings: number;
  status: string;
  detail: string;
}> {
  const formData = new FormData();
  formData.append("file", params.file);
  formData.append("raw_sheets_json", JSON.stringify(params.rawSheets || []));
  if (params.quoteTitle) {
    formData.append("quote_title", params.quoteTitle);
  }
  const { data } = await http.post("/judge-conflicts", formData, {
    headers: { "Content-Type": "multipart/form-data" },
    timeout: 60000,
    signal: params.signal,
  });
  return data;
}

export async function commitSlicedQuotation(params: {
  jobUid: string;
  itemIndex: number;
  sourceFilename: string;
  fileSizeBytes: number;
  mode: "excel" | "text";
  mergePerImage: boolean;
  docType?: DocScenarioType;
  sliceResults: Record<string, unknown>[];
  failedError?: string;
  signal?: AbortSignal;
}): Promise<{
  job_uid: string;
  item: BatchJobItem;
  quotation?: QuotationGroup;
  quota?: QuotaInfo;
}> {
  const { data } = await http.post(
    `/jobs/${params.jobUid}/commit-quotation`,
    {
      item_index: params.itemIndex,
      source_filename: params.sourceFilename,
      file_size_bytes: params.fileSizeBytes,
      mode: params.mode,
      merge_per_image: params.mergePerImage,
      doc_type: params.docType || "auto",
      slice_results: params.sliceResults,
      failed_error: params.failedError || "",
    },
    { signal: params.signal }
  );
  return data;
}

export async function finalizeBatchJob(params: {
  jobUid: string;
  quotations: QuotationGroup[];
  mergePerImage: boolean;
  outputMode: "all_in_one" | "per_image";
}): Promise<BatchJob> {
  const { data } = await http.post<BatchJob>(`/jobs/${params.jobUid}/finalize`, {
    quotations: params.quotations,
    merge_per_image: params.mergePerImage,
    output_mode: params.outputMode,
  });
  return data;
}

export async function fetchBatchJobs(): Promise<BatchJob[]> {
  const { data } = await http.get<BatchJob[]>("/jobs");
  return data;
}

export async function downloadJobArtifact(params: {
  jobUid: string;
  itemId?: number;
  fallbackFilename: string;
}): Promise<string> {
  const resp = await http.get(`/jobs/${params.jobUid}/download`, {
    params: params.itemId !== undefined ? { item_id: params.itemId } : undefined,
    responseType: "blob",
  });
  return triggerBlobDownload(resp.data, params.fallbackFilename, resp.headers["content-disposition"]);
}

export async function loadJobIntoEditor(jobUid: string): Promise<{
  job_uid: string;
  merge_per_image: boolean;
  output_mode: "all_in_one" | "per_image";
  quotations: QuotationGroup[];
}> {
  const { data } = await http.get(`/jobs/${jobUid}/load`);
  return data;
}

export async function deleteBatchJob(jobUid: string): Promise<{
  deleted: boolean;
  job_uid: string;
  deleted_files?: number;
  freed_bytes?: number;
  storage_warning?: string;
}> {
  const { data } = await http.delete(`/jobs/${jobUid}`);
  return data;
}

export async function clearAllRecords(): Promise<ClearRecordsResponse> {
  const { data } = await http.delete<ClearRecordsResponse>("/records/all");
  return data;
}

export async function fetchStorageStats(): Promise<StorageStats> {
  const { data } = await http.get<StorageStats>("/storage/stats");
  return data;
}

export async function purgeB2Storage(): Promise<{
  purged: boolean;
  deleted_files: number;
  freed_bytes: number;
}> {
  const { data } = await http.post("/storage/purge-b2");
  return data;
}

export async function downloadExportedTables(params: {
  sheets: ExtractedSheet[];
  outputMode: "all_in_one" | "per_image";
  format: "xlsx" | "csv";
  filename: string;
}): Promise<string> {
  const resp = await http.post(
    "/export",
    {
      sheets: params.sheets,
      output_mode: params.outputMode,
      format: params.format,
      filename: params.filename,
    },
    { responseType: "blob" }
  );
  return triggerBlobDownload(
    resp.data,
    `${params.filename || "报价单导出"}.${params.format}`,
    resp.headers["content-disposition"]
  );
}

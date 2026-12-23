import base64
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from requests.adapters import HTTPAdapter

from database import _get_clean_env

_DEFAULT_REQUESTS_POST = requests.post
_GEMINI_HTTP_SESSION = requests.Session()
_GEMINI_HTTP_ADAPTER = HTTPAdapter(pool_connections=16, pool_maxsize=16)
_GEMINI_HTTP_SESSION.mount("https://", _GEMINI_HTTP_ADAPTER)
_GEMINI_HTTP_SESSION.mount("http://", _GEMINI_HTTP_ADAPTER)


def _gemini_http_post(url: str, **kwargs: Any) -> requests.Response:
    """生产环境复用持久 HTTP Keep-Alive 连接池（省去反复 TLS 握手）；单测 monkeypatch requests.post 时自动透传兼容。"""
    if requests.post is not _DEFAULT_REQUESTS_POST:
        return requests.post(url, **kwargs)
    return _GEMINI_HTTP_SESSION.post(url, **kwargs)

GEMINI_INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
VALID_COL_TYPES = {"text", "number", "currency", "percent", "date"}

TABLE_EXTRACTION_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "description": "Concise quotation or document header title visible in the image (e.g. '新军强 靓机 11.24').",
        },
        "document_notes": {
            "type": "string",
            "description": "Top/edge rules, validity notices, or vendor terms outside the table rows (empty string if none).",
        },
        "sheets": {
            "type": "array",
            "description": "List of ALL extracted tables/blocks in order from top to bottom.",
            "items": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Section or worksheet name (concise, under 28 characters).",
                    },
                    "headers": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Column header names for the table.",
                    },
                    "col_types": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": ["text", "number", "currency", "percent", "date"],
                        },
                        "description": "Semantic type of each column matching headers length.",
                    },
                    "rows": {
                        "type": "array",
                        "items": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "description": "ALL data rows from top to bottom. Every row must match headers length.",
                    },
                    "warnings": {
                        "type": "array",
                        "description": "Only genuinely blurry/uncertain cells.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "row": {"type": "integer"},
                                "col": {"type": "integer"},
                                "reason": {"type": "string"},
                            },
                            "required": ["row", "col", "reason"],
                        },
                    },
                },
                "required": ["name", "headers", "col_types", "rows"],
            },
        },
    },
    "required": ["title", "sheets"],
}

# 旗舰第三裁决模型链：优先使用 gemini-4-hydrogen；遇 503 高峰拥堵先换 Key 退避重试，仍不可用/RPD 耗尽时优先切换已验证稳定的 gemini-2.5-flash（易 404 的 3.8-flash 置末位）
HYDROGEN_JUDGE_MODEL = "gemini-4-hydrogen"
CONFLICT_JUDGE_FALLBACK_MODELS = ("gemini-2.5-flash", "gemini-3.8-flash")
# 主提取双轻量模型全败/破死循环仍失败时的强视觉保底阶梯链（平时正常双 Flash Lite 成功 0 额外消耗）
STRONG_EXTRACTION_FALLBACK_MODELS = ("gemini-2.5-flash", "gemini-4-hydrogen", "gemini-3.8-flash")

CONFLICT_JUDGE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "fixes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sheet_index": {"type": "integer"},
                    "row": {"type": "integer"},
                    "col": {"type": "integer"},
                    "value": {"type": "string"},
                },
                "required": ["sheet_index", "row", "col", "value"],
            },
        }
    },
    "required": ["fixes"],
}


import threading


_KEY_STATE_LOCK = threading.Lock()
_KEY_COOLDOWN_UNTIL: Dict[Tuple[str, str], float] = {}
_KEY_RR_IDX = 0


def _get_gemini_api_keys() -> List[str]:
    """
    获取全部可用的 Gemini API Key（支持多 Key 自动轮换，彻底突破单 Key 免费 RPD/RPM 上限）：
    - 优先读取逗号/分号/换行分隔的 GEMINI_API_KEYS；
    - 兼容单个 GEMINI_API_KEY / GOOGLE_API_KEY 及 GEMINI_API_KEY_2..5；
    - 自动去重并保留配置顺序。
    """
    keys: List[str] = []
    seen: set = set()

    def _add(raw_val: str) -> None:
        if not raw_val:
            return
        for part in re.split(r"[,;\s\r\n]+", raw_val):
            tok = part.strip().strip('"').strip("'")
            if tok and tok not in seen:
                seen.add(tok)
                keys.append(tok)

    _add(_get_clean_env("GEMINI_API_KEYS"))
    _add(_get_clean_env("GEMINI_API_KEY"))
    _add(_get_clean_env("GOOGLE_API_KEY"))
    for idx in range(2, 6):
        _add(_get_clean_env(f"GEMINI_API_KEY_{idx}"))
    return keys


def _get_gemini_api_key() -> str:
    keys = _get_gemini_api_keys()
    return keys[0] if keys else ""


def has_gemini_key() -> bool:
    return bool(_get_gemini_api_keys())


def get_gemini_key_count() -> int:
    return len(_get_gemini_api_keys())


def _pick_ordered_keys(all_keys: List[str], model_name: str) -> List[str]:
    """优先返回当前未处于冷却期的 Key（多把健康 Key 轮询负载均衡），冷却中 Key 放末尾兜底。"""
    global _KEY_RR_IDX
    if len(all_keys) <= 1:
        return list(all_keys)
    now = time.monotonic()
    with _KEY_STATE_LOCK:
        start = _KEY_RR_IDX % len(all_keys)
        _KEY_RR_IDX += 1
        rotated = all_keys[start:] + all_keys[:start]
        healthy = [k for k in rotated if _KEY_COOLDOWN_UNTIL.get((k, model_name), 0.0) <= now]
        cooling = [k for k in rotated if _KEY_COOLDOWN_UNTIL.get((k, model_name), 0.0) > now]
    return healthy + cooling


def _mark_key_cooldown(api_key: str, model_name: str, seconds: float) -> None:
    with _KEY_STATE_LOCK:
        _KEY_COOLDOWN_UNTIL[(api_key, model_name)] = max(
            _KEY_COOLDOWN_UNTIL.get((api_key, model_name), 0.0),
            time.monotonic() + max(1.0, seconds),
        )


def _has_healthy_key_for_model(all_keys: List[str], model_name: str) -> bool:
    """检查指定模型是否至少还有 1 把未进入冷却期的 Key（用于 Hydrogen 免费额度用完时 0ms 快速跳过）。"""
    if not all_keys:
        return False
    now = time.monotonic()
    with _KEY_STATE_LOCK:
        return any(_KEY_COOLDOWN_UNTIL.get((k, model_name), 0.0) <= now for k in all_keys)


def _classify_429_reason(resp_text: str) -> str:
    """精准区分 Google AI Studio 的每分钟限速(RPM)与当日免费总次数耗尽(RPD)。"""
    low = (resp_text or "").lower()
    rpd_markers = (
        "perday",
        "per_day",
        "per day",
        "requestsperday",
        "requests_per_day",
        "daily",
        "rpd",
        "free_tier_requests",
    )
    if any(m in low for m in rpd_markers) and not any(m in low for m in ("perminute", "per_minute", "per minute", "rpm")):
        return "rpd"
    if "perday" in low or "per_day" in low or "requestsperday" in low:
        return "rpd"
    return "rpm"


def get_active_model() -> str:
    return _get_clean_env("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL


def normalize_mime_type(filename: str, content_type: Optional[str]) -> str:
    ext = Path(filename or "").suffix.lower()
    ext_map = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".jfif": "image/jpeg",
        ".png": "image/png",
        ".gif": "image/gif",
        ".webp": "image/webp",
        ".heic": "image/heic",
        ".heif": "image/heif",
    }
    if content_type and content_type.startswith("image/"):
        if content_type == "image/jpg":
            return "image/jpeg"
        return content_type
    return ext_map.get(ext, "image/png")


_PLACEHOLDER_SYMBOL_RE = re.compile(r"^[\-\—\–\－_/／\\~～·•]+$")
_PLACEHOLDER_WORDS = {"n/a", "null", "none"}
_QUOTE_WRAP_PAIRS = (('"', '"'), ("'", "'"), ("“", "”"), ("‘", "’"))


def _strip_placeholder_quotes(val: str) -> str:
    """若单元格被模型误包外层引号且内部是纯占位符（如 '\"/\"'、'\"-\"'），剥离多余外引号还原干净符号。"""
    raw = str(val or "").strip()
    if len(raw) >= 3:
        for lq, rq in _QUOTE_WRAP_PAIRS:
            if raw.startswith(lq) and raw.endswith(rq):
                inner = raw[len(lq) : -len(rq)].strip()
                compact = re.sub(r"\s+", "", inner)
                if not compact or compact.lower() in _PLACEHOLDER_WORDS or _PLACEHOLDER_SYMBOL_RE.match(compact):
                    return inner
    return raw


def _is_empty_or_placeholder(val: str) -> bool:
    """
    判断单元格是否为空或无意义纯符号占位符：
    - 放行 `-`、`--`、`—`、`－`、`/`、`／`、`\\`、`~`、`·`、`_` 及重复/混合组合（含偶发被外层引号包裹的 `\"/\"`），以及 `N/A`、`null`、`none`；
    - 严格保留「不收」「询价」「无」等中文业务词及带数字的扣费项（如 `-100`、`+50`），返回 False。
    """
    s = re.sub(r"\s+", "", _strip_placeholder_quotes(str(val or "")))
    if not s:
        return True
    if s.lower() in _PLACEHOLDER_WORDS:
        return True
    return bool(_PLACEHOLDER_SYMBOL_RE.match(s))


_MULTI_CURRENCY_PREFIX_RE = re.compile(
    r"^(?:US\$|HK\$|NT\$|AU\$|CA\$|S\$|RMB|CNY|USD|EUR|GBP|JPY|HKD|[¥￥$€£])\s*",
    re.IGNORECASE,
)


def _parse_financial_number(val: str) -> Optional[float]:
    """
    通用财务数值解析器：
    - 支持会计负数括号：(1,234.56) / （500.00） / ¥(120.50) / ($88.00) -> 负 float；
    - 支持多币种前缀（US$ / HK$ / RMB / CNY / USD / EUR / ¥ / $ / € / £）与千分位逗号；
    - 排除空占位符、百分比与非数值文本（如日期、编号区间），返回 None。
    """
    raw = _strip_placeholder_quotes(str(val or "")).strip()
    if not raw or _is_empty_or_placeholder(raw) or "%" in raw:
        return None
    neg_paren = False
    s = raw
    # 外层币种 + 括号，如 ¥(1,234.56) / US$(50.00)
    s_no_cur = _MULTI_CURRENCY_PREFIX_RE.sub("", s, count=1).strip()
    if (s_no_cur.startswith("(") and s_no_cur.endswith(")")) or (s_no_cur.startswith("（") and s_no_cur.endswith("）")):
        neg_paren = True
        s = s_no_cur[1:-1].strip()
    # 括号内带币种，如 ($1,234.56) / (¥500.00)
    s = _MULTI_CURRENCY_PREFIX_RE.sub("", s, count=1).strip()
    s = s.replace(",", "").replace(" ", "")
    if not s or not re.match(r"^[+-]?\d+(?:\.\d+)?$", s):
        return None
    try:
        num = float(s)
        if neg_paren:
            num = -abs(num)
        return num
    except ValueError:
        return None


def _looks_numeric(val: str) -> bool:
    if _is_empty_or_placeholder(val):
        return True
    raw = _strip_placeholder_quotes(str(val or "")).strip()
    if _parse_financial_number(raw) is not None:
        return True
    if raw.endswith("%"):
        return _parse_financial_number(raw[:-1]) is not None
    cleaned = raw.replace(",", "").replace("¥", "").replace("￥", "").replace("$", "").replace("€", "").replace("£", "").replace("%", "")
    if not cleaned or _is_empty_or_placeholder(cleaned):
        return True
    try:
        float(cleaned)
        return True
    except ValueError:
        return False


def _infer_col_type(values: List[str]) -> str:
    non_empty = [v.strip() for v in values if v and v.strip() and not _is_empty_or_placeholder(v)]
    if not non_empty:
        return "text"
    # 带前导零编号（如 001042）强制保持文本，防止 Excel 丢零
    if any(re.match(r"^0\d+$", v.replace(",", "")) for v in non_empty):
        return "text"

    total = len(non_empty)
    pct_hits = sum(1 for v in non_empty if v.endswith("%") and _looks_numeric(v))
    if pct_hits == total or (total >= 2 and pct_hits / total >= 0.6):
        return "percent"

    cur_symbol_hits = sum(
        1
        for v in non_empty
        if (_MULTI_CURRENCY_PREFIX_RE.match(v.lstrip("(（")) is not None) and _looks_numeric(v)
    )
    if cur_symbol_hits >= 1 and (cur_symbol_hits / total >= 0.5):
        return "currency"

    num_hits = sum(1 for v in non_empty if _looks_numeric(v))
    if num_hits == total or (total >= 3 and num_hits / total >= 0.65):
        return "number"
    return "text"


def normalize_table_grid(payload: Dict[str, Any], fallback_name: str = "Sheet1") -> Dict[str, Any]:
    """
    R1 工程防呆：
    1. 统一对齐每行列数（缺格补 ""，多格自动扩展表头），严禁静默丢行；
    2. 校验 col_types 与合并单元格坐标边界；
    3. 自动补充疑似识别异常或类型不匹配单元格的 warnings 高亮提示。
    """
    raw_sheets = payload.get("sheets") or []
    if not raw_sheets:
        raw_sheets = [
            {
                "name": fallback_name[:28] or "Sheet1",
                "headers": ["内容"],
                "col_types": ["text"],
                "rows": [[payload.get("plain_text") or "未检测到结构化表格"]],
                "merges": [],
                "warnings": [{"row": 0, "col": 0, "reason": "未检测到明确表格边界，已回退为单列文本"}],
            }
        ]

    normalized_sheets: List[Dict[str, Any]] = []
    for idx, sheet in enumerate(raw_sheets):
        headers = [_sanitize_cell_text(h, is_header=True) for h in (sheet.get("headers") or [])]
        raw_rows = sheet.get("rows") or []
        str_rows: List[List[str]] = []
        max_cols = len(headers)
        for row in raw_rows:
            if isinstance(row, list):
                cells = [str(c if c is not None else "") for c in row]
            else:
                cells = [str(row if row is not None else "")]
            max_cols = max(max_cols, len(cells))
            str_rows.append(cells)

        if max_cols == 0:
            max_cols = 1
        while len(headers) < max_cols:
            headers.append(f"列{len(headers) + 1}")
        headers = [h or f"列{i + 1}" for i, h in enumerate(headers)]

        # 先做一次基础换行/空白清洗以便准确做「表头-数据语义对齐纠偏」
        pre_rows: List[List[str]] = []
        for row in str_rows:
            padded = list(row) + [""] * max(0, max_cols - len(row))
            pre_rows.append([_sanitize_cell_text(c) for c in padded[:max_cols]])

        headers, str_rows, max_cols = _repair_shifted_headers_and_trim_dummies(headers, str_rows, pre_rows, max_cols)

        roles = _detect_column_roles(headers)
        model_col = roles["model_col"]
        cap_col = roles["cap_col"]
        note_cols_set = set(roles["note_cols"])

        # 按列语义清洗每个单元格（彻底消除 15 PRO\nMAX 字面量换行与全空行）
        cleaned_str_rows: List[List[str]] = []
        row_remap: Dict[int, int] = {}
        for r_orig_i, row in enumerate(str_rows):
            while len(row) < max_cols:
                row.append("")
            clean_row = [
                _sanitize_cell_text(
                    cell,
                    is_note=(c_i in note_cols_set),
                    is_model=(c_i == model_col),
                    is_cap=(c_i == cap_col),
                )
                for c_i, cell in enumerate(row[:max_cols])
            ]
            # 过滤全空行（如图 2 中第 30 行这类空白绿行）
            if not any(clean_row):
                continue
            row_remap[r_orig_i] = len(cleaned_str_rows)
            cleaned_str_rows.append(clean_row)
        str_rows = cleaned_str_rows

        raw_types = [str(t).lower() for t in (sheet.get("col_types") or [])]
        col_types: List[str] = []
        for col_i in range(max_cols):
            t = raw_types[col_i] if col_i < len(raw_types) else ""
            if col_i == cap_col:
                t = "text"
            elif t not in VALID_COL_TYPES:
                col_vals = [r[col_i] for r in str_rows]
                t = _infer_col_type(col_vals)
            col_types.append(t)

        # 校验合并范围，确保不越界
        valid_merges: List[Dict[str, int]] = []
        row_count = len(str_rows)
        for m in (sheet.get("merges") or []):
            try:
                sr = row_remap[int(m["start_row"])]
                sc = int(m["start_col"])
                er = row_remap[int(m["end_row"])]
                ec = int(m["end_col"])
            except Exception:
                continue
            if 0 <= sr <= er < row_count and 0 <= sc <= ec < max_cols and (sr != er or sc != ec):
                valid_merges.append({"start_row": sr, "start_col": sc, "end_row": er, "end_col": ec})

        # 合并模型提示的 warnings 与本地规则巡检
        warnings_map: Dict[tuple, str] = {}
        for w in (sheet.get("warnings") or []):
            try:
                orig_wr = int(w["row"])
                wc = int(w["col"])
                if orig_wr in row_remap and 0 <= wc < max_cols:
                    mapped_r = row_remap[orig_wr]
                    cell_val = str_rows[mapped_r][wc]
                    # 原图明确为纯占位符号（如 '-'、'/'、'—'）时无业务矫正价值，免标黄免触发 Hydrogen
                    if cell_val and _is_empty_or_placeholder(cell_val):
                        continue
                    warnings_map[(mapped_r, wc)] = str(w.get("reason") or "模型提示需人工核对")
            except Exception:
                continue

        for c_idx, c_type in enumerate(col_types):
            if c_type in ("number", "currency", "percent"):
                for r_idx, row in enumerate(str_rows):
                    cell = row[c_idx]
                    if cell and not _looks_numeric(cell) and (r_idx, c_idx) not in warnings_map:
                        warnings_map[(r_idx, c_idx)] = f"该列预期为{c_type}，当前值「{cell}」可能含 OCR 杂字符"

        warnings_list = [
            {"row": r, "col": c, "reason": reason}
            for (r, c), reason in sorted(warnings_map.items())
        ]

        tab_name = str(sheet.get("name") or f"Sheet{idx + 1}").strip() or f"Sheet{idx + 1}"
        normalized_sheets.append(
            {
                "name": tab_name[:28],
                "headers": headers,
                "col_types": col_types,
                "rows": str_rows,
                "merges": valid_merges,
                "warnings": warnings_list,
            }
        )

    plain_text = str(payload.get("plain_text") or "").strip()
    if not plain_text and normalized_sheets:
        first = normalized_sheets[0]
        lines = [" | ".join(first["headers"]), " | ".join(["---"] * len(first["headers"]))]
        for r in first["rows"]:
            lines.append(" | ".join(r))
        plain_text = "\n".join(lines)

    return {
        "title": str(payload.get("title") or fallback_name).strip(),
        "document_notes": str(payload.get("document_notes") or "").strip(),
        "sheets": normalized_sheets,
        "plain_text": plain_text,
    }


def _pick_quote_title(raw_title: str, fallback_stem: str) -> str:
    t = (raw_title or "").strip()
    generic = {"table", "sheet", "sheet1", "extracted", "extracted table", "quotation", "未命名"}
    if not t or t.lower() in generic:
        return (fallback_stem or "报价单")[:28]
    return t[:28]


def _norm_header(h: str) -> str:
    return re.sub(r"[\s\-_/（）()]+", "", str(h or "").strip()).lower()


_CAP_VALUE_RE = re.compile(
    r"^(?:[\u4e00-\u9fa5a-z0-9+/\-]{1,14}\s+)?"
    r"(?:(?:4|6|8|12|16|18|20|24|32)(?:g|gb)?\+)?(?:(?:32|64|128|256|512|1024)(?:g|gb)?|(?:1|2)t(?:b)?)"
    r"(?:\s*[\u4e00-\u9fa5a-z0-9/\-]{1,12})?$",
    re.IGNORECASE,
)


def _is_capacity_value(val: str) -> bool:
    s = re.sub(r"\s+", " ", str(val or "").strip())
    if not s or len(s) > 28:
        return False
    # 拒绝纯 3~5 位非容量价格数字（如 1450 / 2650）
    if re.match(r"^\d{3,5}$", s) and s not in {"32", "64", "128", "256", "512", "1024"}:
        return False
    return bool(_CAP_VALUE_RE.match(s))


def _repair_shifted_headers_and_trim_dummies(
    headers: List[str],
    raw_rows: List[List[str]],
    pre_rows: List[List[str]],
    max_cols: int,
) -> Tuple[List[str], List[List[str]], int]:
    """
    核心自愈：
    1. 解决平板表头漏掉「小型号」或「版本」导致的整体左移 + 末尾多出 `列10` 问题：
       当检测到表头中 `容量` 在位置 `h_cap`，而实际数据中容量列在更右侧 `d_cap`（且末尾存在足够数量的 `列N` 占位表头），
       自动删除末尾占位表头并在 `h_cap` 之前插入语义列名（如 `小型号` / `版本`），使全部价格列与表头 100% 对齐！
    2. 剔除末尾完全空白且表头为自动占位名 `列N` 的幽灵空列。
    """
    if not pre_rows or max_cols <= 2:
        return headers, raw_rows, max_cols

    dummy_re = re.compile(r"^列\d+$")
    trailing_dummies = 0
    for h in reversed(headers):
        if dummy_re.match(h.strip()):
            trailing_dummies += 1
        else:
            break

    # 1. 检测「容量表头」与「真实容量数据列」是否存在右移错位
    if trailing_dummies > 0:
        hdr_cap_col: Optional[int] = None
        for i, h in enumerate(headers):
            hn = _norm_header(h)
            if any(k in hn for k in ("容量", "内存", "配置", "规格", "storage")):
                hdr_cap_col = i
                break

        sample_rows = [r for r in pre_rows if any(r)][:30]
        actual_cap_col: Optional[int] = None
        best_cap_ratio = 0.0
        for ci in range(1, min(6, max_cols)):
            non_empty = [r[ci] for r in sample_rows if ci < len(r) and r[ci]]
            if not non_empty:
                continue
            cap_hits = sum(1 for v in non_empty if _is_capacity_value(v))
            ratio = cap_hits / len(non_empty)
            if ratio >= 0.55 and ratio > best_cap_ratio:
                best_cap_ratio = ratio
                actual_cap_col = ci

        if hdr_cap_col is not None and actual_cap_col is not None and actual_cap_col > hdr_cap_col:
            delta = actual_cap_col - hdr_cap_col
            if delta <= trailing_dummies:
                # 若表头第 0 列本身已是「小型号/网络型号」且真实数据第 0 列为机型名、第 1 列为网码，
                # 说明模型漏掉了最左侧「型号」表头而非中间「小型号」，应在最左侧插入「型号」避免生成重复 ['小型号', '小型号']
                first_hdr_norm = _norm_header(headers[0]) if headers else ""
                first_is_code_hdr = any(k in first_hdr_norm for k in ("小型号", "网络型号", "型号编码", "机器编码"))
                if delta == 1 and hdr_cap_col == 1 and first_is_code_hdr:
                    headers = ["型号"] + headers[: max_cols - 1]
                else:
                    # 根据漏掉列的数据内容智能命名（如 AST-W00 WIFI -> 小型号，行货/WIFI版 -> 版本）
                    inferred_names: List[str] = []
                    existing_before_cap = {_norm_header(h) for h in headers[:hdr_cap_col]}
                    for offset in range(delta):
                        col_idx = hdr_cap_col + offset
                        col_vals = [r[col_idx] for r in sample_rows if col_idx < len(r) and r[col_idx]]
                        has_code_like = any(re.search(r"[A-Za-z]{2,}[\-\s]?\w*\d+", v) for v in col_vals)
                        has_ver_like = any(k in "".join(col_vals).upper() for k in ("WIFI", "插卡", "行货", "纳米", "柔光"))
                        if has_code_like and "小型号" not in existing_before_cap and not any(n == "小型号" for n in inferred_names):
                            inferred_names.append("小型号")
                        elif has_ver_like:
                            inferred_names.append("版本")
                        else:
                            inferred_names.append("小型号" if (offset == 0 and "小型号" not in existing_before_cap) else "规格")
                    headers = headers[:hdr_cap_col] + inferred_names + headers[hdr_cap_col : max_cols - delta]

    # 1.5 防御性兜底：若前两列表头完全重复为「小型号/网络型号」（如 ['小型号', '小型号', '容量', ...]），第 0 列必为主「型号」
    if len(headers) >= 2:
        h0_n, h1_n = _norm_header(headers[0]), _norm_header(headers[1])
        if h0_n and h0_n == h1_n and any(k in h0_n for k in ("小型号", "网络型号", "型号编码")):
            headers[0] = "型号"

    # 2. 剔除末尾表头为 `列N` 且全部数据行该列皆空的幽灵空列
    while max_cols > 1 and dummy_re.match(headers[-1].strip()):
        last_c = max_cols - 1
        all_empty = all((last_c >= len(r) or not str(r[last_c]).strip()) for r in pre_rows)
        if not all_empty:
            break
        headers.pop()
        for r in raw_rows:
            if len(r) > last_c:
                del r[last_c]
        for r in pre_rows:
            if len(r) > last_c:
                del r[last_c]
        max_cols -= 1

    return headers, raw_rows, max_cols

_MODEL_BRAND_FIXES = [
    (re.compile(r"\biq00\b", re.IGNORECASE), "iQOO"),
    (re.compile(r"\b1qoo\b", re.IGNORECASE), "iQOO"),
    (re.compile(r"\biqoo\b", re.IGNORECASE), "iQOO"),
    (re.compile(r"\br0g\b", re.IGNORECASE), "ROG"),
    (re.compile(r"\b0pp0\b", re.IGNORECASE), "OPPO"),
]


def _sanitize_cell_text(
    raw_val: Any,
    is_note: bool = False,
    is_model: bool = False,
    is_cap: bool = False,
    is_header: bool = False,
) -> str:
    """
    统一清洗单元格文本：
    - 彻底消除模型双转义产生的字面量 `\\n`（如 `15 PRO\\nMAX` -> `15 PRO MAX`）；
    - 非备注列（型号/网络型号/容量/价格）折行规范为单空格，备注列保留真实换行；
    - 常见品牌 OCR 形近纠偏（如 `IQ00` -> `iQOO`）与容量水印噪点清理（如 `256 C` -> `256`）。
    """
    s = str(raw_val if raw_val is not None else "")
    if not s:
        return ""
    # 还原字面量 \r\n / \n / \t
    s = s.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\r", "\n").replace("\\t", " ")
    s = s.replace("\r\n", "\n").replace("\r", "\n")

    if is_note:
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in s.split("\n")]
        return "\n".join(line for line in lines if line)

    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return ""

    if is_header:
        return s

    s = _strip_placeholder_quotes(s)

    if is_model:
        for pat, repl in _MODEL_BRAND_FIXES:
            s = pat.sub(repl, s)
        return s

    if is_cap:
        # 剔除斜向水印混入容量的单字噪点（如 '256 C' -> '256'，不影响 '256G'/'1TB'/'12+256'）
        m_noise = re.match(r"^((?:\d+\+)?(?:\d+(?:G|GB)?|[12]T(?:B)?))\s+[A-Za-z]$", s, re.IGNORECASE)
        if m_noise:
            s = m_noise.group(1)
        return s

    return s


def _is_note_header(h: str) -> bool:
    hn = _norm_header(h)
    return any(
        k in hn
        for k in (
            "备注",
            "蓝光",
            "彩点",
            "面容",
            "拆修",
            "扣费",
            "扣钱",
            "扣款",
            "扣项",
            "减项",
            "扣分",
            "加减价",
            "加价",
            "减价",
            "收机标准",
            "成色要求",
            "弹窗",
            "说明",
            "规则",
            "注意",
            "详细",
            "奖惩",
            "note",
            "remark",
        )
    )


def _detect_column_roles(headers: List[str]) -> Dict[str, Any]:
    """
    动态识别报价单各列语义角色（全品牌手机 + 平板多前置列通用）：
    兼容 `型号 | 容量 | 价格...`、`型号 | 网络型号 | 容量 | 价格...`、
    `Mate pad Air系列 | 小型号 | 容量 | 价格...`、以及 iPad `型号 | 网络型号 | 地区 | 版本 | 容量 | 价格...`。
    """
    sec_col: Optional[int] = None
    model_col: Optional[int] = None
    code_col: Optional[int] = None
    cap_col: Optional[int] = None
    meta_cols: List[int] = []
    note_cols: List[int] = []

    normed = [_norm_header(h) for h in (headers or [])]

    # 1. 先精确匹配主型号列（避免被「网络型号 / 小型号」抢占）
    for i, hn in enumerate(normed):
        if hn == "分类区块":
            sec_col = i
        elif hn in {"型号", "机型", "model", "设备名称", "手机型号", "平板型号"} and model_col is None:
            model_col = i

    # 1.5 防御性兜底：若前两列均命为编码列（如历史残缺数据 ['小型号', '小型号', '容量', ...]），绝不互换角色，第 0 列为型号、第 1 列为编码
    _code_kws = ("网络型号", "小型号", "型号编码", "机器编码", "代号", "sku", "编码")
    if model_col is None and code_col is None and len(normed) >= 2:
        if any(k in normed[0] for k in _code_kws) and any(k in normed[1] for k in _code_kws):
            model_col = 0
            code_col = 1

    # 2. 匹配编码列（含平板「小型号」）、容量列、备注列与系列主型号列
    for i, hn in enumerate(normed):
        if i in (sec_col, model_col, code_col):
            continue
        if code_col is None and any(k in hn for k in _code_kws):
            code_col = i
        elif cap_col is None and any(k in hn for k in ("容量", "内存", "配置", "规格", "storage", "gb")):
            cap_col = i
        elif _is_note_header(headers[i]):
            note_cols.append(i)
        elif model_col is None and any(k in hn for k in ("型号", "机型", "model", "设备", "系列", "pad", "平板")):
            model_col = i

    # 兜底 1：若第 0 列是「*系列」（如 三星 折叠屏系列 / 魅族系列）且第 1 列是「具体型号」，则第 1 列为编码列
    if code_col is None and model_col == 0 and len(normed) > 1 and "具体型号" in normed[1]:
        code_col = 1

    # 兜底 2：若第 0 列非容量/备注/分类，且仍未识别出 model_col，则默认第 0 列为主型号列（如「Mate pad Air系列」）
    if model_col is None and normed and 0 not in (sec_col, code_col, cap_col) and 0 not in note_cols:
        if any(k in " ".join(normed) for k in ("容量", "内存", "靓机", "小花", "充新")):
            model_col = 0

    # 3. 识别位于容量列之前的额外描述列（如 iPad 的「地区/行货」「网络/版本/WIFI版」），归入 meta_cols 不当价格列
    for i, hn in enumerate(normed):
        if i in (sec_col, model_col, code_col, cap_col) or i in note_cols:
            continue
        if (cap_col is not None and i < cap_col) or any(k in hn for k in ("地区", "版本", "网络", "制式", "类型", "颜色", "屏幕", "成色说明")):
            meta_cols.append(i)

    excluded = {c for c in (sec_col, model_col, code_col, cap_col) if c is not None} | set(note_cols) | set(meta_cols)
    price_cols = [i for i in range(len(normed)) if i not in excluded]
    return {
        "sec_col": sec_col,
        "model_col": model_col,
        "code_col": code_col,
        "cap_col": cap_col,
        "meta_cols": meta_cols,
        "note_cols": note_cols,
        "price_cols": price_cols,
    }


def _norm_cap_str(val: str) -> str:
    s = re.sub(r"\s+", "", str(val or "").strip()).lower()
    if s.endswith("gb"):
        s = s[:-2] + "g"
    elif s.endswith("tb"):
        s = s[:-2] + "t"
    return s


def _cap_to_gb(val: str) -> Optional[int]:
    """
    将苹果单容量（64/128/256/512/1T/2T）、安卓 RAM+ROM（12+256/16+1TB）
    及平板带版本前缀容量（wifi版 8+256 / 柔光版 16+512）转为严格可比排序键。
    """
    s = _norm_cap_str(val)
    if not s:
        return None
    # 剥离平板常见前缀/后缀（wifi版 / 柔光版 / 纳米版 / 典藏版等）提取核心容量
    m_android = re.search(r"(\d+)g?\+(\d+(?:\.\d+)?)(tb|t|gb|g)?", s)
    if m_android:
        ram_num = int(m_android.group(1))
        rom_raw = float(m_android.group(2))
        unit = (m_android.group(3) or "").lower()
        rom_gb = int(round(rom_raw * 1024)) if unit.startswith("t") else int(round(rom_raw))
        if rom_gb in {16, 32, 64, 128, 256, 512, 1024, 2048}:
            return ram_num * 10000 + rom_gb
    m_t = re.search(r"(?:^|[^\d])(\d+(?:\.\d+)?)t(?:b)?(?:$|[^\da-z])", s)
    if m_t:
        return int(round(float(m_t.group(1)) * 1024))
    m_g = re.match(r"^(?:[^\d]*?)(\d+)g?$", s)
    if m_g:
        num = int(m_g.group(1))
        if num in {16, 32, 64, 128, 256, 512, 1024, 2048}:
            return num
    return None


def _extract_row_semantics(row: List[str], roles: Optional[Dict[str, Any]] = None) -> tuple[str, str, tuple]:
    """按列语义提取 (normalized_model, normalized_capacity, price_tuple)。"""
    r = row or []
    model_col = roles.get("model_col") if roles else None
    cap_col = roles.get("cap_col") if roles else None
    code_col = roles.get("code_col") if roles else None
    meta_cols = set(roles.get("meta_cols") or []) if roles else set()
    note_cols = set(roles.get("note_cols") or []) if roles else set()

    if model_col is None and r:
        model_col = 0
    if cap_col is None:
        # 动态兜底：在前 6 列中自动寻找形如 128/256G/512/1T/12+256/wifi版 8+256 的容量单元格
        for ci in range(1, min(6, len(r))):
            if ci == code_col or ci in meta_cols:
                continue
            if _is_capacity_value(str(r[ci] or "")):
                cap_col = ci
                break
        if cap_col is None and len(r) > 1:
            cap_col = 1

    m_raw = str(r[model_col] if model_col is not None and model_col < len(r) else "").strip()
    c_raw = str(r[cap_col] if cap_col is not None and cap_col < len(r) else "").strip()
    m_norm = re.sub(r"[\s\-_/]+", "", m_raw).lower()
    c_norm = _norm_cap_str(c_raw)

    skip_set = (
        {c for c in (model_col, cap_col, code_col, roles.get("sec_col") if roles else None) if c is not None}
        | note_cols
        | meta_cols
    )
    prices: List[str] = []
    for ci, val in enumerate(r):
        if ci in skip_set:
            continue
        v = re.sub(r"[¥$€£,\s]", "", str(val or ""))
        if re.match(r"^\d+(\.\d+)?$", v):
            prices.append(v)
    return m_norm, c_norm, tuple(prices)


_COMPAT_MODEL_EXTRA_SUFFIX_RE = re.compile(
    r"^(?:5g|4g|lte|wifi|国行|行货|全网通|[\u4e00-\u9fff+\-].*)$",
    re.IGNORECASE,
)


def _models_compatible_norm(n1: str, n2: str) -> bool:
    """
    判断两个归一化机型名是否指向同一款机型（严格防误合并独立机型）：
    - 完全相同或一方为空 -> True；
    - 仅当较长名以较短名(长度>=2)为前缀，且多出部分仅为网络/渠道/中文颜色加减价注释（如 15promax白色+50 vs 15promax、mate60pro5g vs mate60pro）时 -> True；
    - 严禁把不同独立型号互相吞并（如 X vs XS/XR、12 vs 12MINI、14 vs 14Plus、16 vs 16E、13 vs 13PRO）。
    """
    if not n1 or not n2:
        return True
    if n1 == n2:
        return True
    shorter, longer = (n1, n2) if len(n1) < len(n2) else (n2, n1)
    if len(shorter) >= 2 and longer.startswith(shorter):
        extra = longer[len(shorter) :]
        if extra and _COMPAT_MODEL_EXTRA_SUFFIX_RE.match(extra):
            return True
    return False


def _map_subsheet_columns(
    sh_headers: List[str],
    sh_types: List[str],
    unified_headers: List[str],
    unified_types: List[str],
    header_to_col: Dict[str, int],
    master_len: int,
) -> List[int]:
    """
    智能对齐同一报价单内各子表的列映射（0-indexed，直接对应原图真实列序，不增设分类列）：
    1. 列数与主表相同时，直接按位置 1:1 对齐；
    2. 列数少于主表时，先按列名精确/规范化锚点对齐；剩余未匹配的价格列只落入空闲的价格槽位，
       绝不会漂移挤进最右侧的「备注/扣费说明」槽位。
    """
    n = len(sh_headers)
    if n == master_len:
        return [i for i in range(n)]

    norm_master = {_norm_header(h): idx for idx, h in enumerate(unified_headers)}
    assigned: List[Optional[int]] = [None] * n
    used_targets: set = set()

    for i, h in enumerate(sh_headers):
        h_clean = str(h or f"列{i + 1}").strip() or f"列{i + 1}"
        if h_clean in header_to_col and header_to_col[h_clean] not in used_targets:
            t_col = header_to_col[h_clean]
            assigned[i] = t_col
            used_targets.add(t_col)
            continue
        nh = _norm_header(h_clean)
        if nh and nh in norm_master and norm_master[nh] not in used_targets:
            t_col = norm_master[nh]
            assigned[i] = t_col
            used_targets.add(t_col)

    unmatched_indices = [i for i, v in enumerate(assigned) if v is None]
    unmatched_notes = [i for i in unmatched_indices if _is_note_header(sh_headers[i])]
    unmatched_non_notes = [i for i in unmatched_indices if i not in unmatched_notes]

    free_note_slots = [c for c in range(master_len) if c not in used_targets and _is_note_header(unified_headers[c])]
    free_non_note_slots = [c for c in range(master_len) if c not in used_targets and not _is_note_header(unified_headers[c])]

    # 1. 非备注列（如价格档位列）优先右对齐填入空闲的非备注槽位
    if unmatched_non_notes and len(free_non_note_slots) >= len(unmatched_non_notes):
        offset = len(free_non_note_slots) - len(unmatched_non_notes)
        for k, local_idx in enumerate(unmatched_non_notes):
            slot = free_non_note_slots[offset + k]
            assigned[local_idx] = slot
            used_targets.add(slot)
    else:
        for local_idx in unmatched_non_notes:
            if free_non_note_slots:
                slot = free_non_note_slots.pop(0)
                assigned[local_idx] = slot
                used_targets.add(slot)
            else:
                h_clean = str(sh_headers[local_idx] or f"列{local_idx + 1}").strip()
                new_col = len(unified_headers)
                unified_headers.append(h_clean)
                t = sh_types[local_idx] if local_idx < len(sh_types) else "text"
                unified_types.append(t if t in VALID_COL_TYPES else "text")
                header_to_col[h_clean] = new_col
                assigned[local_idx] = new_col

    # 2. 备注/扣费说明列填入空闲备注槽位，不足时追加到最右侧
    for local_idx in unmatched_notes:
        if free_note_slots:
            slot = free_note_slots.pop(0)
            assigned[local_idx] = slot
            used_targets.add(slot)
        else:
            h_clean = str(sh_headers[local_idx] or f"备注{local_idx + 1}").strip()
            new_col = len(unified_headers)
            unified_headers.append(h_clean)
            unified_types.append("text")
            header_to_col[h_clean] = new_col
            assigned[local_idx] = new_col

    return [int(c if c is not None else 0) for c in assigned]


def _is_condition_legend_sheet(sheet: Dict[str, Any]) -> bool:
    """
    识别报价单顶部的「成色说明 / 等级说明」图例小表（如 成色 | 外屏 | 边框背板 | 内屏显示），
    防止其混入正式报价数据表或抢占主表头。
    """
    headers = [str(h or "").strip() for h in (sheet.get("headers") or [])]
    if not headers:
        return False
    joined_h = " ".join(headers)
    name_s = str(sheet.get("name") or "")
    roles = _detect_column_roles(headers)
    if roles["model_col"] is not None or roles["cap_col"] is not None:
        return False
    legend_hits = sum(
        1 for kw in ("成色说明", "等级说明", "成色等级", "外屏", "触摸外屏", "边框背板", "内屏显示")
        if kw in joined_h or kw in name_s
    )
    if legend_hits >= 2:
        return True
    rows = sheet.get("rows") or []
    if len(rows) <= 8:
        has_any_price = any(
            re.match(r"^\d{3,5}$", re.sub(r"[¥$€£,\s]", "", str(c or "")))
            for r in rows for c in r
        )
        if not has_any_price and legend_hits >= 1:
            return True
    return False


def _is_series_or_header_model(val: str) -> bool:
    """判断机型列值是否为表头占位词或反复出现的绿色「xxx系列」分段标题（绝非具体机型名）。"""
    s = str(val or "").strip()
    if not s:
        return True
    low = s.lower()
    if low in {"型号", "机型", "model", "小型号", "网络型号", "品牌型号", "具体型号", "型号名称", "商品名称"}:
        return True
    if s.endswith("系列") or bool(re.search(r"系列\s*/\s*型号$", s)):
        return True
    return False


def _extract_code_family_prefix(val: str) -> str:
    """从网络型号/小型号中提取机型族前缀（如 'MRO-W00 WIFI' -> 'mro', 'PCE-W30 WIFI版' -> 'pce'）。"""
    s = str(val or "").strip()
    if not s:
        return ""
    m = re.match(r"([A-Za-z0-9]{2,8})(?:[-/\s]|$)", s)
    return m.group(1).lower() if m else ""


_CODE_LEADING_NOISE_TOKENS = {
    "WIFI", "WIFI版", "WLAN", "WLAN版", "5G", "4G", "5G版", "4G版", "LTE",
    "插卡", "插卡版", "蜂窝", "蜂窝版", "全网通", "行货", "国行", "港版", "美版",
    "柔光", "柔光版", "纳米", "纳米版", "典藏版", "悦享版", "灵悦版", "标准版",
    "青春版", "活力版", "性能版", "先锋版", "流金典藏版", "悦享柔光版",
}


def _code_family_key(val: str) -> str:
    """
    提取网络型号/具体型号的「机型族归属键」，用于严格拦截跨网码串机型：
    - 先跳过前导版本/网络修饰词（如 'WIFI HEY4-W09' 跳过 'WIFI' 取真实硬件编码 'HEY4-W09'）；
    - 苹果 A 码（A2896 vs A2892）：每个 A 码唯一对应一款机型，保留全码；
    - 带连字符编码（JAD-AL00 / JAD-AL50, PNM-AN10 / VER-AN10, MRO-W00 / MRO-AL10, HEY4-W09 / HEY4-W19）：取连字符前缀；
    - 三星 5 位码（A9080 / A8050 / A7070 / C5560 / S9480）：取全码；
    - 安卓字母+数字码（V2454A / V2454DA, M582Q / M582V, RMX3663）：取字母+数字主干。
    """
    raw = str(val or "").strip()
    if not raw:
        return ""
    tokens = [t.strip() for t in re.split(r"[\s/(（)）]+", raw) if t.strip()]
    if not tokens:
        return ""
    first_tok = ""
    for tok in tokens:
        if tok in {"-", "—", "不详", "无"}:
            continue
        up_t = tok.upper()
        if up_t in _CODE_LEADING_NOISE_TOKENS or up_t.startswith("WIFI+"):
            continue
        if re.search(r"\d", tok) and re.search(r"[A-Za-z]", tok):
            first_tok = tok
            break
        if not first_tok and not re.match(r"^[\u4e00-\u9fa5]+$", tok):
            first_tok = tok
    if not first_tok:
        first_tok = tokens[0]
    if not first_tok or first_tok in {"-", "—", "不详", "无"}:
        return ""
    up = first_tok.upper()
    if re.match(r"^[A-Z]\d{4}$", up):
        # 苹果 A 码（A2896/A2892）与三星 5 位具体型号码（W9027/W7025/S9380/F9760/A9080/A8050/C5560）一码一机型，保留全码
        return up.lower()
    if "-" in up:
        prefix = up.split("-", 1)[0]
        if len(prefix) >= 2:
            return prefix.lower()
    m_core = re.match(r"^([A-Z]{1,4}\d{3,5})[A-Z]*$", up)
    if m_core:
        return m_core.group(1).lower()
    alnum = re.sub(r"[^A-Za-z0-9]", "", up).lower()
    return alnum[:6] if len(alnum) >= 3 else alnum


def _classify_tablet_net_edition(code_val: str, cap_val: str = "", meta_vals: Optional[List[str]] = None) -> str:
    """
    精准判定平板单行的网络版本类型（仅用于区分平板同机型下的「纯 WiFi 版」与「插卡/5G/4G/蜂窝版」互补版本）：
    - 含 5g/4g/lte/插卡/蜂窝/全网通/cellular -> 'cellular'
    - 仅含 wifi/wlan（不含上述蜂窝词） -> 'wifi'
    - 无明确平板网络版本标识（含常规手机报价单） -> ''
    """
    blob = " ".join([str(code_val or ""), str(cap_val or "")] + [str(m or "") for m in (meta_vals or [])]).lower()
    if not blob.strip():
        return ""
    has_cell = bool(re.search(r"(5g|4g|lte|插卡|蜂窝|全网通|cellular)", blob))
    has_wifi = bool(re.search(r"(wifi|wi-fi|wlan)", blob))
    if has_cell:
        return "cellular"
    if has_wifi:
        return "wifi"
    return ""


_COLLAPSED_MODEL_CODE_RE = re.compile(r"(?<![A-Za-z0-9-])([A-Z]{2,6}\d?[A-Z]?-[A-Z0-9]{2,6})\b")
_COLLAPSED_MODEL_CUE_RE = re.compile(
    r"(寸|平板|pad|pro|air|mini|max|edge|款|年|典藏|高能|畅享|荣耀|小米|红米|联想|小新|拯救者|mate)",
    re.IGNORECASE,
)


def _split_collapsed_model_and_code(text: str) -> Optional[Tuple[str, str]]:
    """
    安全拆回 9 列折叠切片把「型号 + 小型号」拼在同一格的数据（如：
    'Mate pad Pro Max 2026年 13.2寸 GEM-W00 WIFI版' -> ('Mate pad Pro Max 2026年 13.2寸', 'GEM-W00 WIFI版')，
    'Mate pad Pro 2026年 12寸 WIFI 柔光版 DAL-W00' -> ('Mate pad Pro 2026年 12寸', 'WIFI 柔光版 DAL-W00')）。
    纯网码格（如 'AST-W00 WIFI' / 'WIFI HEY4-W09'）直接返回 None，绝不误拆。
    """
    s = str(text or "").strip()
    if len(s) < 10:
        return None
    m = _COLLAPSED_MODEL_CODE_RE.search(s)
    if not m or m.start() < 4:
        return None
    prefix = s[: m.start()].strip()
    suffix = s[m.start() :].strip()
    # 若网码之前带有归属网码格的 'WIFI / WIFI 柔光版 / WIFI 悦享柔光版' 修饰词，一并划归网码列
    m_wifi_tail = re.search(r"(?:\s+|^)((?:wi-?fi|wlan)(?:\s+[\u4e00-\u9fa5]{1,8}版)?)$", prefix, re.IGNORECASE)
    if m_wifi_tail:
        moved = m_wifi_tail.group(1).strip()
        prefix = prefix[: m_wifi_tail.start()].strip()
        suffix = f"{moved} {suffix}".strip()
    if len(prefix) < 4 or not _COLLAPSED_MODEL_CUE_RE.search(prefix):
        return None
    return prefix, suffix


def _codes_same_family(c1: str, c2: str) -> bool:
    k1 = _code_family_key(c1)
    k2 = _code_family_key(c2)
    if not k1 or not k2:
        return True
    return k1 == k2


def _is_protected_blank_warning(reason: str) -> bool:
    s = str(reason or "")
    return "已留空" in s or "核验分歧" in s or "冲突" in s


def _is_summary_row(row: List[str]) -> bool:
    """判断是否为财务/通用表格的汇总行（合计/总计/小计/汇总），严禁被机型继承或当孤立残行丢弃。"""
    for cell in (row or [])[:3]:
        s = str(cell or "").strip().lower()
        if not s:
            continue
        if s in {"合计", "总计", "小计", "汇总", "共计", "total", "subtotal", "grand total"} or any(
            s.startswith(p) for p in ("合计", "总计", "小计", "汇总", "共计", "total:", "subtotal:")
        ):
            return True
    return False


def _is_quotation_sheet(
    headers: List[str],
    rows: List[List[str]],
    title: str = "",
    doc_type: str = "auto",
) -> bool:
    """
    自动区分「3C/数码多档回收报价单」与「通用多场景表格」（财务报表/流水账/发票/工程单/B2B产品报价单/库存/考勤等）：
    - doc_type='quotation' 强制报价单模式；
    - doc_type='general' 强制通用表格模式；
    - doc_type='auto' 基于 3C 成色档位、真实容量列占比、通用商业表头排除项综合判定，杜绝普通 B2B「产品报价单」误入 3C 报价通道。
    """
    dt = (doc_type or "auto").strip().lower()
    if dt == "quotation":
        return True
    if dt == "general":
        return False

    h_list = [str(h or "").strip() for h in (headers or [])]
    h_join = " ".join(h_list)
    score = 0

    strong_quote_kws = ("充新", "靓机", "小花", "大花", "外爆", "内爆", "保修", "蓝光", "彩点", "扣费", "高保")
    strong_hits = sum(1 for kw in strong_quote_kws if kw in h_join)
    score += min(4, strong_hits * 2)

    # 兼容跨渠道 3C 回收报价单的数字成色档位表头（如拍机堂的 99 / 95 / 9 / 85 / 8 / 99新 / 95新）
    numeric_grade_tokens = {"99", "98", "95", "90", "9", "85", "80", "8", "75", "7", "99新", "95新", "9成新", "9成", "8成"}
    numeric_grade_hits = sum(1 for h in h_list if re.sub(r"\s+", "", h) in numeric_grade_tokens)
    if numeric_grade_hits >= 3:
        score += 3

    roles = _detect_column_roles(h_list)
    cap_col = roles.get("cap_col")
    cap_ratio = 0.0
    if cap_col is not None and rows:
        sample_caps = [str(r[cap_col]).strip() for r in rows[:25] if cap_col < len(r) and str(r[cap_col]).strip()]
        if sample_caps:
            cap_ratio = sum(1 for v in sample_caps if _is_capacity_value(v)) / len(sample_caps)
            if cap_ratio >= 0.5:
                score += 2

    # 强通用商业/财务/工程表格特征快速豁免（如 B2B「产品报价单」：序号|产品名称|规格型号|数量|单位|单价|金额）
    general_biz_kws = ("序号", "单位", "数量", "单价", "金额", "摘要", "收入", "支出", "余额", "部门", "物资", "税率", "规格型号", "今年", "去年")
    general_hits = sum(1 for kw in general_biz_kws if kw in h_join)
    has_strong_3c_signal = strong_hits >= 1 or numeric_grade_hits >= 3 or cap_ratio >= 0.5
    if general_hits >= 2 and not has_strong_3c_signal:
        return False

    if any(k in h_join for k in ("型号", "机型", "小型号", "网络型号")) or any(h.endswith("系列") for h in h_list):
        score += 1

    t_s = str(title or "")
    if any(k in t_s for k in ("报价", "回收", "靓机", "过保", "在保", "平板行货")):
        score += 1

    # auto 模式下必须至少命中 1 项 3C 报价强特征（成色档位 / 数字成色组 / 实测容量占比 >=50%），避免单凭「报价+型号」误判
    return has_strong_3c_signal and score >= 2


def _should_keep_multi_sheets_separate(sheets: List[Dict[str, Any]], doc_type: str = "auto") -> bool:
    """
    当通用多场景图片包含多张结构迥异的表格（如发票上方买卖方信息表 + 下方商品明细表）时，
    自动建议拆分为独立 Sheet，避免硬拼成畸形单表。
    """
    if len(sheets) <= 1:
        return False
    dt = (doc_type or "auto").strip().lower()
    if dt == "quotation":
        return False
    if any(_is_quotation_sheet(s.get("headers") or [], s.get("rows") or [], s.get("name", ""), dt) for s in sheets):
        return False

    base_h = {_norm_header(h) for h in (sheets[0].get("headers") or []) if str(h or "").strip()}
    base_len = len(sheets[0].get("headers") or [])
    for sh in sheets[1:]:
        cur_h = {_norm_header(h) for h in (sh.get("headers") or []) if str(h or "").strip()}
        cur_len = len(sh.get("headers") or [])
        union_n = max(1, len(base_h | cur_h))
        overlap = len(base_h & cur_h) / union_n
        if overlap < 0.4 and (cur_len != base_len or overlap < 0.2):
            return True
    return False


def merge_sheets_into_single_quotation(
    sheets: List[Dict[str, Any]],
    quote_title: str,
    fallback_stem: str = "报价单",
    doc_type: str = "auto",
) -> Dict[str, Any]:
    """
    忠实原图合表（兼容报价单与通用表格双模式）：
    - 彻底去掉人工「分类/区块」列，A 列直接为原图第 1 列；
    - 报价单模式下自动过滤顶部「成色说明 / 等级说明」图例表并清理纯重复系列表头；
    - 通用表格模式下跳过报价单专属清洗，保护合计行与原始列结构，标记 style_preset='general'。
    """
    final_name = _pick_quote_title(quote_title, fallback_stem)
    if not sheets:
        return {
            "name": final_name,
            "headers": ["内容"],
            "col_types": ["text"],
            "rows": [[""]],
            "merges": [],
            "warnings": [],
            "section_header_rows": [],
            "style_preset": "general" if doc_type == "general" else "quotation",
        }

    any_quote = any(
        _is_quotation_sheet(sh.get("headers") or [], sh.get("rows") or [], quote_title or sh.get("name", ""), doc_type)
        for sh in sheets
    )

    # 仅在报价单场景下过滤顶部「成色说明」图例表
    if any_quote:
        non_legend = [sh for sh in sheets if not _is_condition_legend_sheet(sh)]
        candidate_sheets = non_legend if non_legend else sheets
    else:
        candidate_sheets = sheets

    # 在各区块独立清洗前，先记录所有原始/内嵌「xxx系列」分段表头（避免被 _clean_quotation_rows 剥离后丢失多系列信号，如苹果 Pro系列/Air系列/Mini系列）
    pre_seen_series_headers: set = set()
    for sh in candidate_sheets:
        sh_hdrs = sh.get("headers") or []
        sh_roles_pre = _detect_column_roles(sh_hdrs)
        m_pre = sh_roles_pre.get("model_col")
        c_pre = sh_roles_pre.get("cap_col")
        if m_pre is not None and m_pre < len(sh_hdrs):
            h_m = str(sh_hdrs[m_pre] or "").strip()
            if h_m.endswith("系列"):
                pre_seen_series_headers.add(h_m)
        if m_pre is not None:
            for r_pre in (sh.get("rows") or []):
                mv_pre = str(r_pre[m_pre] if m_pre < len(r_pre) else "").strip()
                cv_pre = str(r_pre[c_pre] if (c_pre is not None and c_pre < len(r_pre)) else "").strip()
                if mv_pre.endswith("系列") and (cv_pre in {"容量", "内存"} or any("靓机" in str(x) or "充新" in str(x) for x in r_pre)):
                    pre_seen_series_headers.add(mv_pre)

    # 先对每个区块独立清洗（防重复表头/残缺行/合并空型号），通用表则跳过报价单专属规则
    cleaned_sheets: List[Dict[str, Any]] = []
    for sh in candidate_sheets:
        sh_copy = json.loads(json.dumps(sh))
        sh_is_quote = _is_quotation_sheet(
            sh_copy.get("headers") or [],
            sh_copy.get("rows") or [],
            quote_title or sh_copy.get("name", ""),
            doc_type,
        )
        c_rows, c_warns = _clean_quotation_rows(
            sh_copy.get("headers") or [],
            sh_copy.get("rows") or [],
            sh_copy.get("warnings") or [],
            is_quotation=sh_is_quote,
        )
        if c_rows:
            sh_copy["rows"] = c_rows
            sh_copy["warnings"] = c_warns
            sh_copy["style_preset"] = "quotation" if sh_is_quote else "general"
            cleaned_sheets.append(sh_copy)

    if not cleaned_sheets:
        cleaned_sheets = [json.loads(json.dumps(sheets[0]))]

    if len(cleaned_sheets) == 1:
        single = cleaned_sheets[0]
        single["name"] = final_name
        single.setdefault("section_header_rows", [])
        if any_quote and len(pre_seen_series_headers) >= 2:
            s_hdrs = single.get("headers") or []
            s_roles = _detect_column_roles(s_hdrs)
            s_mcol = s_roles.get("model_col")
            if s_mcol is not None and s_mcol < len(s_hdrs) and str(s_hdrs[s_mcol]).strip().endswith("系列"):
                s_hdrs[s_mcol] = "型号"
        return _global_post_clean_and_audit(single, doc_type=doc_type)

    # 选用结构最完整（同时含型号+网码、无重复表头，且列数最多）的子表作为顶部主表头
    def _master_sheet_score(s: Dict[str, Any]) -> Tuple[int, int, int]:
        hs = [str(h or "").strip() for h in (s.get("headers") or [])]
        rl = _detect_column_roles(hs)
        has_both = 1 if (rl.get("model_col") is not None and rl.get("code_col") is not None) else 0
        no_dup_front = 1 if (len(hs) < 2 or _norm_header(hs[0]) != _norm_header(hs[1])) else 0
        return (has_both, no_dup_front, len(hs))

    master_sheet = max(cleaned_sheets, key=_master_sheet_score)
    master_headers = [
        str(h or f"列{i + 1}").strip() or f"列{i + 1}"
        for i, h in enumerate(master_sheet.get("headers") or [])
    ]
    if len(master_headers) >= 2:
        h0_n, h1_n = _norm_header(master_headers[0]), _norm_header(master_headers[1])
        if h0_n and h0_n == h1_n and any(k in h0_n for k in ("小型号", "网络型号", "型号编码")):
            master_headers[0] = "型号"
    master_types = master_sheet.get("col_types") or []
    master_len = len(master_headers)

    unified_headers: List[str] = list(master_headers)
    unified_types: List[str] = [
        (master_types[i] if i < len(master_types) and master_types[i] in VALID_COL_TYPES else "text")
        for i in range(master_len)
    ]
    header_to_col: Dict[str, int] = {}
    for i, h in enumerate(master_headers):
        header_to_col.setdefault(h, i)

    mappings: List[List[int]] = []
    for sh in cleaned_sheets:
        sh_headers = [str(h or f"列{i + 1}").strip() or f"列{i + 1}" for i, h in enumerate(sh.get("headers") or [])]
        sh_types = sh.get("col_types") or []
        mappings.append(
            _map_subsheet_columns(sh_headers, sh_types, unified_headers, unified_types, header_to_col, master_len)
        )

    total_cols = len(unified_headers)
    merged_rows: List[List[str]] = []
    merged_warnings: List[Dict[str, Any]] = []
    section_header_rows: List[int] = []

    # 第 0 区块的表头已作为 Excel 第 1 行表头
    master_roles = _detect_column_roles(unified_headers)
    master_model_col = master_roles.get("model_col")
    skipped_series_header_variants = False
    seen_series_headers: set = set(pre_seen_series_headers)
    if master_model_col is not None and master_model_col < len(unified_headers) and unified_headers[master_model_col].endswith("系列"):
        seen_series_headers.add(unified_headers[master_model_col])

    prev_header_row = [""] * total_cols
    first_headers = cleaned_sheets[0].get("headers") or []
    for i, h in enumerate(first_headers):
        if i < len(mappings[0]):
            prev_header_row[mappings[0][i]] = str(h or "").strip()

    for s_idx, sh in enumerate(cleaned_sheets):
        local_to_global = mappings[s_idx]
        cur_headers = sh.get("headers") or []
        cur_header_row = [""] * total_cols
        for i, h in enumerate(cur_headers):
            if i < len(local_to_global):
                cur_header_row[local_to_global[i]] = str(h or "").strip()
        if master_model_col is not None and master_model_col < len(cur_header_row) and cur_header_row[master_model_col].endswith("系列"):
            seen_series_headers.add(cur_header_row[master_model_col])

        # 若当前区块表头与上一区块存在实质差异（价格/容量/编码列有变化），保留区块小表头行；
        # 若仅末尾备注列为空，或仅第 1 列在「xxx系列 / 型号 / 9列折叠空首列」间切换、或仅同义描述列切换（如 版本 <-> 网络制式）而其余列一致，则视作纯重复表头予以合并清理！
        if s_idx > 0 and cur_header_row != prev_header_row and any(cur_header_row):
            _syn_header_groups = (
                {"版本", "网络制式", "网络", "制式"},
                {"小型号", "网络型号", "具体型号"},
                {"容量", "内存"},
                {"备注", "备注扣费项目", "备注扣费项", "扣费说明", "扣费项"},
            )

            def _hdr_same_or_syn(h1: str, h2: str) -> bool:
                n1, n2 = _norm_header(h1), _norm_header(h2)
                if n1 == n2:
                    return True
                if any_quote and n1 and n2:
                    for grp in _syn_header_groups:
                        if n1 in grp and n2 in grp:
                            return True
                return False

            non_model_diff = any(
                (ci != master_model_col)
                and (not _hdr_same_or_syn(cur_header_row[ci], prev_header_row[ci]))
                and (cur_header_row[ci] != "" or not _is_note_header(prev_header_row[ci]))
                for ci in range(total_cols)
            )
            only_series_model_header_swap = (
                any_quote
                and not non_model_diff
                and master_model_col is not None
                and (not cur_header_row[master_model_col] or _is_series_or_header_model(cur_header_row[master_model_col]))
                and (not prev_header_row[master_model_col] or _is_series_or_header_model(prev_header_row[master_model_col]))
            )
            if non_model_diff:
                section_header_rows.append(len(merged_rows))
                merged_rows.append(cur_header_row)
                prev_header_row = cur_header_row
            elif only_series_model_header_swap:
                skipped_series_header_variants = True
                if cur_header_row[master_model_col]:
                    prev_header_row = cur_header_row

        base_row_offset = len(merged_rows)
        for row in (sh.get("rows") or []):
            new_row = [""] * total_cols
            for local_c, val in enumerate(row):
                if local_c < len(local_to_global):
                    new_row[local_to_global[local_c]] = str(val if val is not None else "")
            merged_rows.append(new_row)

        for w in (sh.get("warnings") or []):
            try:
                lr = int(w["row"])
                lc = int(w["col"])
                if 0 <= lc < len(local_to_global):
                    merged_warnings.append(
                        {
                            "row": base_row_offset + lr,
                            "col": local_to_global[lc],
                            "reason": str(w.get("reason") or "模型提示需人工核对"),
                        }
                    )
            except Exception:
                continue

    # 若同一张连续报价表涵盖多个不同「xxx系列」分段表头（如华为 Mate pad Air/Mate pad、苹果 Pro/Air/Mini），
    # 将顶部 A 列主表头归一为「型号」，避免首个系列名覆盖整表其他系列
    if (
        any_quote
        and (skipped_series_header_variants or len(seen_series_headers) >= 2)
        and master_model_col is not None
        and master_model_col < len(unified_headers)
        and unified_headers[master_model_col].endswith("系列")
    ):
        unified_headers[master_model_col] = "型号"

    result_sheet = {
        "name": final_name,
        "headers": unified_headers,
        "col_types": unified_types,
        "rows": merged_rows,
        "merges": [],
        "warnings": merged_warnings,
        "section_header_rows": section_header_rows,
        "style_preset": "quotation" if any_quote else "general",
    }
    return _global_post_clean_and_audit(result_sheet, doc_type=doc_type)


def _is_subtotal_row_label(row: List[str]) -> bool:
    for cell in (row or [])[:3]:
        s = str(cell or "").strip().lower()
        if s in {"小计", "subtotal"} or any(s.startswith(p) for p in ("小计", "subtotal:", "分项小计")):
            return True
    return False


def _audit_general_table_math(
    sheet: Dict[str, Any],
    *,
    check_horizontal: bool = True,
    check_vertical: bool = True,
    check_balance: bool = True,
) -> int:
    """
    零 Token 财务/发票/银行流水通用表格数学对账自检（绝不擅自改写识别数字，仅挂精确差额标黄告警）：
    1. 横向单行公式：数量 × 单价 == 金额、金额 + 税额 == 价税合计（单图/切片阶段即可触发并联动 Hydrogen 看图复核）；
    2. 纵向汇总对账：小计 / 合计 / 总计 行 == 上方明细（或分层小计）之和（仅整表合并后运行，容差 ±0.02）；
    3. 银行流水余额递推：自动识别正序/倒序与收支方向（主导方向命中率 >= 65% 时启用），精准定位余额跳变异常行。
    返回本次新增数学对账告警数。
    """
    headers: List[str] = sheet.get("headers") or []
    rows: List[List[str]] = sheet.get("rows") or []
    col_types: List[str] = sheet.get("col_types") or []
    if not headers or not rows:
        return 0

    sec_headers_set = set(int(x) for x in (sheet.get("section_header_rows") or []))
    warnings: List[Dict[str, Any]] = list(sheet.get("warnings") or [])
    warn_pos = {(int(w.get("row", -1)), int(w.get("col", -1))) for w in warnings}
    added = 0

    def _add_math_warn(r_i: int, c_i: int, reason: str) -> None:
        nonlocal added
        if 0 <= r_i < len(rows) and 0 <= c_i < len(headers) and (r_i, c_i) not in warn_pos:
            warn_pos.add((r_i, c_i))
            warnings.append({"row": r_i, "col": c_i, "reason": reason})
            added += 1

    norm_hdrs = [_norm_header(h) for h in headers]

    # 1. 横向单行公式对账（数量 × 单价 = 金额；金额 + 税额 = 价税合计）
    if check_horizontal:
        qty_col: Optional[int] = None
        unit_price_col: Optional[int] = None
        amount_col: Optional[int] = None
        tax_col: Optional[int] = None
        gross_col: Optional[int] = None

        for ci, hn in enumerate(norm_hdrs):
            if qty_col is None and any(k in hn for k in ("数量", "件数", "qty", "quantity")) and "金额" not in hn:
                qty_col = ci
            elif unit_price_col is None and any(k in hn for k in ("单价", "unitprice", "不含税单价")):
                unit_price_col = ci
            elif gross_col is None and any(k in hn for k in ("价税合计", "含税金额", "含税总价", "含税合计", "totalamount")):
                gross_col = ci
            elif tax_col is None and any(k in hn for k in ("税额", "增值税额", "taxamount")) and "税率" not in hn and "含税" not in hn:
                tax_col = ci
            elif amount_col is None and (
                hn in {"金额", "总价", "小计", "合价", "amount", "subtotal"}
                or any(k in hn for k in ("不含税金额", "金额(", "金额（", "小计金额"))
            ) and not any(bad in hn for bad in ("含税", "税额", "单价", "余额", "借方", "贷方")):
                amount_col = ci

        for r_i, r in enumerate(rows):
            if r_i in sec_headers_set or _is_summary_row(r):
                continue
            if (
                qty_col is not None
                and unit_price_col is not None
                and amount_col is not None
                and len({qty_col, unit_price_col, amount_col}) == 3
                and max(qty_col, unit_price_col, amount_col) < len(r)
            ):
                qv = _parse_financial_number(r[qty_col])
                pv = _parse_financial_number(r[unit_price_col])
                av = _parse_financial_number(r[amount_col])
                if qv is not None and pv is not None and av is not None:
                    calc = qv * pv
                    tol = max(0.02, abs(av) * 0.0005)
                    if abs(calc - av) > tol:
                        diff = av - calc
                        _add_math_warn(
                            r_i,
                            amount_col,
                            f"数学对账提示：数量({qv:g}) × 单价({pv:g}) = {calc:,.2f}，与识别金额「{str(r[amount_col]).strip()}」相差 {diff:+,.2f}，请对照原图核对",
                        )

            if (
                amount_col is not None
                and tax_col is not None
                and gross_col is not None
                and len({amount_col, tax_col, gross_col}) == 3
                and max(amount_col, tax_col, gross_col) < len(r)
            ):
                av = _parse_financial_number(r[amount_col])
                tv = _parse_financial_number(r[tax_col])
                gv = _parse_financial_number(r[gross_col])
                if av is not None and tv is not None and gv is not None:
                    calc_g = av + tv
                    if abs(calc_g - gv) > 0.02:
                        diff_g = gv - calc_g
                        _add_math_warn(
                            r_i,
                            gross_col,
                            f"数学对账提示：金额({av:,.2f}) + 税额({tv:,.2f}) = {calc_g:,.2f}，与价税合计「{str(r[gross_col]).strip()}」相差 {diff_g:+,.2f}，请对照原图核对",
                        )

    # 2. 纵向小计 / 合计 / 总计对账
    if check_vertical:
        _non_sum_kws = (
            "序号", "编号", "单价", "税率", "百分比", "比例", "占比", "余额", "结余",
            "日期", "时间", "年份", "月份", "电话", "手机", "账号", "卡号", "编码", "代码",
            "凭证", "科目", "邮编", "id", "code", "price", "rate", "balance", "date", "phone",
        )
        summable_cols: List[int] = []
        for ci, hn in enumerate(norm_hdrs):
            ct = col_types[ci] if ci < len(col_types) else ""
            if ct in ("percent", "date"):
                continue
            if any(k in hn for k in _non_sum_kws):
                continue
            # 跳过包含明显编号/前导零/长数字(>11位)的列
            vals_ci = [str(r[ci]).strip() for r in rows if ci < len(r) and str(r[ci]).strip() and not _is_empty_or_placeholder(str(r[ci]))]
            if not vals_ci:
                continue
            if any(re.match(r"^0\d+$", v.replace(",", "")) for v in vals_ci):
                continue
            if any(v.replace(",", "").isdigit() and len(v.replace(",", "")) >= 11 for v in vals_ci):
                continue
            num_ok = sum(1 for v in vals_ci if _parse_financial_number(v) is not None)
            if num_ok >= 2 and (num_ok / len(vals_ci)) >= 0.7:
                summable_cols.append(ci)

        if summable_cols:
            seg_detail_rows: List[int] = []
            seg_subtotal_rows: List[int] = []
            all_detail_rows_since_total: List[int] = []
            for r_i, r in enumerate(rows):
                if r_i in sec_headers_set:
                    seg_detail_rows = []
                    seg_subtotal_rows = []
                    all_detail_rows_since_total = []
                    continue
                if _is_subtotal_row_label(r):
                    for ci in summable_cols:
                        if ci >= len(r):
                            continue
                        tot_v = _parse_financial_number(r[ci])
                        if tot_v is None:
                            continue
                        part_nums = [
                            _parse_financial_number(rows[dr][ci])
                            for dr in seg_detail_rows
                            if ci < len(rows[dr])
                        ]
                        valid_nums = [x for x in part_nums if x is not None]
                        if len(valid_nums) >= 2:
                            calc_s = sum(valid_nums)
                            if abs(calc_s - tot_v) > 0.02:
                                diff_s = tot_v - calc_s
                                _add_math_warn(
                                    r_i,
                                    ci,
                                    f"数学对账提示：上方 {len(valid_nums)} 项明细之和为 {calc_s:,.2f}，与本行小计「{str(r[ci]).strip()}」相差 {diff_s:+,.2f}，请核对是否错读或漏行",
                                )
                    seg_subtotal_rows.append(r_i)
                    seg_detail_rows = []
                elif _is_summary_row(r):
                    # 若上方存在 >=2 个小计行，用小计行之和对账避免重复累加；否则用全部明细行之和对账
                    source_rows = seg_subtotal_rows if len(seg_subtotal_rows) >= 2 else all_detail_rows_since_total
                    for ci in summable_cols:
                        if ci >= len(r):
                            continue
                        tot_v = _parse_financial_number(r[ci])
                        if tot_v is None:
                            continue
                        part_nums = [
                            _parse_financial_number(rows[dr][ci])
                            for dr in source_rows
                            if ci < len(rows[dr])
                        ]
                        valid_nums = [x for x in part_nums if x is not None]
                        if len(valid_nums) >= 2:
                            calc_s = sum(valid_nums)
                            if abs(calc_s - tot_v) > 0.02:
                                diff_s = tot_v - calc_s
                                src_label = "小计" if len(seg_subtotal_rows) >= 2 else "明细"
                                _add_math_warn(
                                    r_i,
                                    ci,
                                    f"数学对账提示：上方 {len(valid_nums)} 项{src_label}之和为 {calc_s:,.2f}，与本行合计「{str(r[ci]).strip()}」相差 {diff_s:+,.2f}，请核对是否错读或漏行",
                                )
                    seg_detail_rows = []
                    seg_subtotal_rows = []
                    all_detail_rows_since_total = []
                else:
                    seg_detail_rows.append(r_i)
                    all_detail_rows_since_total.append(r_i)

    # 3. 银行流水 / 流水账余额递推对账（自动探测正序/倒序与收支符号方向，主导命中 >= 65% 才启用防误报）
    if check_balance:
        bal_col: Optional[int] = None
        in_col: Optional[int] = None
        out_col: Optional[int] = None
        net_col: Optional[int] = None

        for ci, hn in enumerate(norm_hdrs):
            if bal_col is None and any(k in hn for k in ("余额", "结余", "balance")) and "期初" not in hn:
                bal_col = ci
            elif in_col is None and any(k in hn for k in ("收入", "存入", "贷方", "收款", "转入", "credit", "deposit", "income")):
                in_col = ci
            elif out_col is None and any(k in hn for k in ("支出", "取出", "借方", "付款", "转出", "debit", "withdraw", "expense")):
                out_col = ci
        if bal_col is not None and in_col is None and out_col is None:
            for ci, hn in enumerate(norm_hdrs):
                if ci != bal_col and any(k in hn for k in ("交易金额", "发生额", "变动金额", "收支金额", "金额", "amount")):
                    net_col = ci
                    break

        if bal_col is not None and (in_col is not None or out_col is not None or net_col is not None):
            # 抽取有效余额交易行序列
            tx_rows: List[Tuple[int, float, float]] = []
            for r_i, r in enumerate(rows):
                if r_i in sec_headers_set or _is_summary_row(r) or bal_col >= len(r):
                    continue
                bv = _parse_financial_number(r[bal_col])
                if bv is None:
                    continue
                if net_col is not None:
                    nv = _parse_financial_number(r[net_col]) if net_col < len(r) else None
                    if nv is None:
                        continue
                    tx_rows.append((r_i, bv, nv))
                else:
                    iv = (_parse_financial_number(r[in_col]) or 0.0) if (in_col is not None and in_col < len(r)) else 0.0
                    ov = (_parse_financial_number(r[out_col]) or 0.0) if (out_col is not None and out_col < len(r)) else 0.0
                    tx_rows.append((r_i, bv, iv - ov))

            if len(tx_rows) >= 3:
                # 在前 15 对相邻记录上自动探测 (顺序: asc/desc, 方向: +1/-1)
                sample_pairs = list(range(min(len(tx_rows) - 1, 15)))
                best_cfg: Optional[Tuple[str, int]] = None
                best_hits = 0
                second_hits = 0
                for order in ("asc", "desc"):
                    for sign in (1, -1):
                        hits = 0
                        for idx in sample_pairs:
                            _, b_a, n_a = tx_rows[idx]
                            _, b_b, n_b = tx_rows[idx + 1]
                            if order == "asc":
                                if abs((b_a + sign * n_b) - b_b) <= 0.02:
                                    hits += 1
                            else:
                                if abs((b_b + sign * n_a) - b_a) <= 0.02:
                                    hits += 1
                        if hits > best_hits:
                            second_hits = best_hits
                            best_hits = hits
                            best_cfg = (order, sign)
                        elif hits > second_hits:
                            second_hits = hits

                min_ratio = 0.50 if len(sample_pairs) <= 5 else 0.65
                if best_cfg is not None and best_hits >= 2 and best_hits > second_hits and (best_hits / max(1, len(sample_pairs))) >= min_ratio:
                    order, sign = best_cfg
                    for idx in range(len(tx_rows) - 1):
                        r_a, b_a, n_a = tx_rows[idx]
                        r_b, b_b, n_b = tx_rows[idx + 1]
                        if order == "asc":
                            expected = b_a + sign * n_b
                            if abs(expected - b_b) > 0.02:
                                diff_b = b_b - expected
                                _add_math_warn(
                                    r_b,
                                    bal_col,
                                    f"流水余额对账提示：按上行推算余额应为 {expected:,.2f}，与识别值「{str(rows[r_b][bal_col]).strip()}」相差 {diff_b:+,.2f}，请核对该行收支或余额",
                                )
                        else:
                            expected = b_b + sign * n_a
                            if abs(expected - b_a) > 0.02:
                                diff_b = b_a - expected
                                _add_math_warn(
                                    r_a,
                                    bal_col,
                                    f"流水余额对账提示：按下行推算余额应为 {expected:,.2f}，与识别值「{str(rows[r_a][bal_col]).strip()}」相差 {diff_b:+,.2f}，请核对该行收支或余额",
                                )

    sheet["warnings"] = warnings
    return added


def _global_post_clean_and_audit(sheet: Dict[str, Any], doc_type: str = "auto") -> Dict[str, Any]:
    """
    合表后全局二次精洗与异常逻辑自检：
    - 先识别当前表是「报价单」还是「通用多场景表格」并写入 style_preset；
    - 通用表格保留原始结构并运行零 Token 财务数学对账自检（纵向小计/合计 + 横向公式 + 流水余额递推），严禁运行报价单专属去重规则；
    - 报价单则执行跨块幽灵行剔除、网络型号分组一致性纠偏、xxx系列误填回填与价格逻辑自检。
    """
    headers: List[str] = sheet.get("headers") or []
    rows: List[List[str]] = sheet.get("rows") or []
    warnings: List[Dict[str, Any]] = list(sheet.get("warnings") or [])
    sec_headers_set = set(int(x) for x in (sheet.get("section_header_rows") or []))

    is_quote = _is_quotation_sheet(headers, rows, sheet.get("name", ""), doc_type)
    sheet["style_preset"] = "quotation" if is_quote else "general"

    if not headers or not rows:
        return sheet

    if not is_quote:
        _audit_general_table_math(sheet, check_horizontal=True, check_vertical=True, check_balance=True)
        return sheet

    roles = _detect_column_roles(headers)
    model_col = roles["model_col"]
    cap_col = roles["cap_col"]
    code_col = roles["code_col"]
    meta_cols_list_top: List[int] = roles.get("meta_cols") or []
    meta_cols_set_top = set(meta_cols_list_top)
    price_cols: List[int] = roles["price_cols"]

    if model_col is None:
        return sheet

    # 0.5 拆回 9 列折叠切片留下的「型号列空 + 小型号列拼接了机型名与网码」行（不动刻意留空告警行）
    if code_col is not None:
        protected_model_rows_0 = {
            int(w["row"])
            for w in warnings
            if str(w.get("col", "")).isdigit()
            and int(w["col"]) == model_col
            and _is_protected_blank_warning(w.get("reason", ""))
        }
        for r_i, r_val in enumerate(rows):
            if r_i in sec_headers_set or r_i in protected_model_rows_0:
                continue
            if model_col < len(r_val) and code_col < len(r_val):
                if not str(r_val[model_col] or "").strip() and str(r_val[code_col] or "").strip():
                    split_res = _split_collapsed_model_and_code(r_val[code_col])
                    if split_res is not None:
                        r_val[model_col], r_val[code_col] = split_res

    # 预计算每行语义（型号/容量/容量GB/价格序列）
    sem_list = [_extract_row_semantics(r, roles) for r in rows]

    # 检测每行之后同机型是否出现容量明显回跳（例如 13 先出现 512/1T，后面又从 128 重新起排）
    has_later_smaller_cap: List[bool] = [False] * len(rows)
    for i in range(len(rows)):
        if i in sec_headers_set:
            continue
        m_i, c_i, _ = sem_list[i]
        gb_i = _cap_to_gb(c_i)
        if not m_i or gb_i is None:
            continue
        for j in range(i + 1, min(len(rows), i + 6)):
            if j in sec_headers_set:
                break
            m_j, c_j, _ = sem_list[j]
            if m_j != m_i:
                break
            gb_j = _cap_to_gb(c_j)
            if gb_j is not None and gb_j < gb_i:
                has_later_smaller_cap[i] = True
                break

    new_rows: List[List[str]] = []
    new_sec_headers: List[int] = []
    idx_map: Dict[int, int] = {}
    new_sems: List[tuple[str, str, tuple]] = []
    segment_start = 0
    # 记录切缝同网码同价但机型名轻度漂移（如苹果 Mini 8 -> Mini 7 同为 A3595/A3597）的映射，供紧随其后的同网码尾行归正
    seamed_code_model: Dict[Tuple[str, str], str] = {}

    def _metas_compatible(ra: List[str], rb: List[str]) -> bool:
        for mc in meta_cols_list_top:
            va = re.sub(r"\s+", "", str(ra[mc] if mc < len(ra) else "")).lower()
            vb = re.sub(r"\s+", "", str(rb[mc] if mc < len(rb) else "")).lower()
            if not va or not vb or va == vb:
                continue
            if va in vb or vb in va:
                continue
            return False
        return True

    def _is_single_digit_drift(ma: str, mb: str) -> bool:
        # 仅当两个机型名等长且只有 1 个字符不同、且该位置两边都是数字（如 Mini 8 2026款 vs Mini 7 2026款 的切缝漂移）时成立；
        # 「标准版 vs 舒视版」这类真实不同版本（同网码同价）绝不视为漂移，严禁误合并！
        a = re.sub(r"\s+", "", str(ma or "")).lower()
        b = re.sub(r"\s+", "", str(mb or "")).lower()
        if not a or len(a) != len(b) or a == b:
            return False
        diffs = [(x, y) for x, y in zip(a, b) if x != y]
        return len(diffs) == 1 and diffs[0][0].isdigit() and diffs[0][1].isdigit()

    for orig_i, r in enumerate(rows):
        if orig_i in sec_headers_set:
            idx_map[orig_i] = len(new_rows)
            new_sec_headers.append(len(new_rows))
            new_rows.append(list(r))
            new_sems.append(("", "", ()))
            segment_start = len(new_rows)
            continue

        m_cur, c_cur, p_cur = sem_list[orig_i]
        cur_code_norm = (
            re.sub(r"\s+", "", str(r[code_col])).lower()
            if code_col is not None and code_col < len(r)
            else ""
        )
        matched_prev: Optional[int] = None

        if len(p_cur) >= 2:
            lookback_start = max(segment_start, len(new_rows) - 6)
            seen_other_models: set = set()
            for prev_i in range(len(new_rows) - 1, lookback_start - 1, -1):
                m_prev, c_prev, p_prev = new_sems[prev_i]
                # 中间机型隔离栏：若当前行与候选前序行之间已经隔了完全不同的其他机型（如 XS -> XR -> X），严禁跨机型合并！
                if any(
                    not _models_compatible_norm(om, m_cur) and not _models_compatible_norm(om, m_prev)
                    for om in seen_other_models
                ):
                    break
                same_cap = (cap_col is None) or (bool(c_cur) and c_cur == c_prev)
                if same_cap and p_prev == p_cur:
                    prev_code_norm = (
                        re.sub(r"\s+", "", str(new_rows[prev_i][code_col])).lower()
                        if code_col is not None and code_col < len(new_rows[prev_i])
                        else ""
                    )
                    # 若两行均有非空且不同的网络型号编码（如 小米12S Pro 2206122SC vs 小米12S 2206123SC）
                    # 且当前行并非容量回跳幽灵行，则必为两款独立机型，严禁误合并！
                    if cur_code_norm and prev_code_norm and cur_code_norm != prev_code_norm and not has_later_smaller_cap[orig_i]:
                        if m_prev and not _models_compatible_norm(m_prev, m_cur):
                            seen_other_models.add(m_prev)
                        continue
                    same_exact_code_seam = (
                        bool(cur_code_norm)
                        and cur_code_norm == prev_code_norm
                        and len(p_cur) >= 3
                        and _metas_compatible(new_rows[prev_i], r)
                        and _is_single_digit_drift(
                            str(new_rows[prev_i][model_col] if model_col < len(new_rows[prev_i]) else ""),
                            str(r[model_col] if model_col < len(r) else ""),
                        )
                    )
                    if _models_compatible_norm(m_prev, m_cur) or has_later_smaller_cap[orig_i] or same_exact_code_seam:
                        matched_prev = prev_i
                        if same_exact_code_seam and m_prev and m_cur and not _models_compatible_norm(m_prev, m_cur):
                            seamed_code_model[(cur_code_norm, m_cur)] = str(new_rows[prev_i][model_col]).strip()
                        break
                if m_prev and not _models_compatible_norm(m_prev, m_cur):
                    seen_other_models.add(m_prev)

        if matched_prev is not None:
            # 保留前序更完整机型（如 13 PRO + A2639），只补全空白的备注/非编码列，绝不用幽灵行的网络型号覆盖
            pr = new_rows[matched_prev]
            m_prev = new_sems[matched_prev][0]
            prefer_cur_model = (
                _models_compatible_norm(m_prev, m_cur)
                and len(m_cur) > len(m_prev)
                and not has_later_smaller_cap[orig_i]
            )
            if prefer_cur_model and model_col < len(pr) and model_col < len(r):
                pr[model_col] = r[model_col]
                if code_col is not None and code_col < len(pr) and code_col < len(r) and str(r[code_col]).strip():
                    pr[code_col] = r[code_col]
                new_sems[matched_prev] = _extract_row_semantics(pr, roles)
            for ci in range(min(len(pr), len(r))):
                if ci in (model_col, code_col, cap_col):
                    continue
                pv_c = str(pr[ci]).strip()
                rv_c = str(r[ci]).strip()
                if not pv_c and rv_c:
                    pr[ci] = r[ci]
                elif ci in meta_cols_set_top and pv_c and rv_c and len(rv_c) > len(pv_c):
                    if re.sub(r"\s+", "", pv_c).lower() in re.sub(r"\s+", "", rv_c).lower():
                        pr[ci] = r[ci]
            idx_map[orig_i] = matched_prev
        else:
            row_copy = list(r)
            if cur_code_norm and m_cur and (cur_code_norm, m_cur) in seamed_code_model and model_col < len(row_copy):
                row_copy[model_col] = seamed_code_model[(cur_code_norm, m_cur)]
                sem_updated = _extract_row_semantics(row_copy, roles)
            else:
                sem_updated = (m_cur, c_cur, p_cur)
            idx_map[orig_i] = len(new_rows)
            new_rows.append(row_copy)
            new_sems.append(sem_updated)

    # 1.5 网络型号分组一致性自动纠偏：
    # 典型案例：过保 R63 把 A2639 第一行误延用上个机型名 '13 PRO MAX'，但同一 A2639 组后续 3 行均为 '13 PRO'
    # 且容量严格递增（128 < 256 < 512 < 1T）且该误延用机型在前序已出现相同容量 -> 100% 确定性纠准为 '13 PRO'！
    if code_col is not None:
        sec_set_mid = set(new_sec_headers)
        i_run = 0
        while i_run < len(new_rows):
            if i_run in sec_set_mid:
                i_run += 1
                continue
            code_val = re.sub(r"\s+", "", str(new_rows[i_run][code_col] if code_col < len(new_rows[i_run]) else "")).lower()
            if not code_val:
                i_run += 1
                continue
            j_run = i_run + 1
            while j_run < len(new_rows) and j_run not in sec_set_mid:
                c_next = re.sub(r"\s+", "", str(new_rows[j_run][code_col] if code_col < len(new_rows[j_run]) else "")).lower()
                if c_next != code_val:
                    break
                j_run += 1

            run_len = j_run - i_run
            if run_len >= 2:
                # 检查该网络型号连续段内是否容量严格递增（无重启，排除如 华为 MATE XT2 灵盾防窥屏 2 行 + 普通版重启的情况）
                gbs = [_cap_to_gb(new_sems[k][1]) for k in range(i_run, j_run)]
                strictly_inc = all(g is not None for g in gbs) and all(gbs[t] < gbs[t + 1] for t in range(len(gbs) - 1))
                if strictly_inc:
                    models_in_run = [str(new_rows[k][model_col]).strip() for k in range(i_run, j_run)]
                    norm_models = [new_sems[k][0] for k in range(i_run, j_run)]
                    # 仅当边界第 1 行机型名与同组其余全部行不同，且与紧邻前一行机型名相同 -> 判定为上行多延 1 行
                    if len(set(norm_models[1:])) == 1 and norm_models[0] != norm_models[1]:
                        prev_m_norm = new_sems[i_run - 1][0] if (i_run > 0 and (i_run - 1) not in sec_set_mid) else ""
                        if prev_m_norm and norm_models[0] == prev_m_norm:
                            new_rows[i_run][model_col] = models_in_run[1]
                            new_sems[i_run] = _extract_row_semantics(new_rows[i_run], roles)
                    # 对称检查：仅当边界最后 1 行机型名与同组前面全部行不同，且与紧邻下一行机型名相同 -> 判定为下行提前拉 1 行
                    elif len(set(norm_models[:-1])) == 1 and norm_models[-1] != norm_models[0]:
                        next_m_norm = new_sems[j_run][0] if (j_run < len(new_rows) and j_run not in sec_set_mid) else ""
                        if next_m_norm and norm_models[-1] == next_m_norm:
                            new_rows[j_run - 1][model_col] = models_in_run[0]
                            new_sems[j_run - 1] = _extract_row_semantics(new_rows[j_run - 1], roles)
            i_run = j_run

    # 1.6 系列/表头占位机型自动回填纠偏：
    # 典型案例：华为平板绿色重复表头「Mate pad系列」紧贴下方超高 8 行合并单元格「Mate pad Pro 2024年 12.2寸」，
    # 注意：只修复非空的「xxx系列 / 型号」表头占位词，绝不覆盖双模型核验或防串行规则刻意留空的 "" 单元格！
    sec_set_series = set(new_sec_headers)
    i_ph = 0
    while i_ph < len(new_rows):
        if i_ph in sec_set_series or model_col >= len(new_rows[i_ph]):
            i_ph += 1
            continue
        cur_m_raw = str(new_rows[i_ph][model_col] or "").strip()
        if not cur_m_raw or not _is_series_or_header_model(cur_m_raw):
            i_ph += 1
            continue
        j_ph = i_ph + 1
        while (
            j_ph < len(new_rows)
            and j_ph not in sec_set_series
            and model_col < len(new_rows[j_ph])
            and bool(str(new_rows[j_ph][model_col] or "").strip())
            and _is_series_or_header_model(new_rows[j_ph][model_col])
        ):
            j_ph += 1

        # 向下寻找最近的真实机型行（限同一连续区块内 12 行）
        down_idx: Optional[int] = None
        for d in range(j_ph, min(len(new_rows), j_ph + 12)):
            if d in sec_set_series:
                break
            if model_col < len(new_rows[d]) and not _is_series_or_header_model(new_rows[d][model_col]):
                down_idx = d
                break

        # 向上寻找最近的真实机型行（限同一连续区块内 12 行）
        up_idx: Optional[int] = None
        for u in range(i_ph - 1, max(-1, i_ph - 13), -1):
            if u in sec_set_series:
                break
            if model_col < len(new_rows[u]) and not _is_series_or_header_model(new_rows[u][model_col]):
                up_idx = u
                break

        down_model = str(new_rows[down_idx][model_col]).strip() if down_idx is not None else ""
        up_model = str(new_rows[up_idx][model_col]).strip() if up_idx is not None else ""
        down_code_raw = (
            str(new_rows[down_idx][code_col]).strip()
            if (down_idx is not None and code_col is not None and code_col < len(new_rows[down_idx]))
            else ""
        )
        up_code_raw = (
            str(new_rows[up_idx][code_col]).strip()
            if (up_idx is not None and code_col is not None and code_col < len(new_rows[up_idx]))
            else ""
        )
        down_prefix = _extract_code_family_prefix(down_code_raw) if down_code_raw else ""
        up_prefix = _extract_code_family_prefix(up_code_raw) if up_code_raw else ""

        # 收集占位段内全部小型号前缀，辅助判断整段归属
        run_prefixes = {
            _extract_code_family_prefix(new_rows[k][code_col])
            for k in range(i_ph, j_ph)
            if code_col is not None and code_col < len(new_rows[k])
        } - {""}

        step16_blank_rows: List[Tuple[int, str, str]] = []
        for k in range(i_ph, j_ph):
            cur_code_raw = (
                str(new_rows[k][code_col]).strip()
                if (code_col is not None and code_col < len(new_rows[k]))
                else ""
            )
            cur_prefix = _extract_code_family_prefix(cur_code_raw) if cur_code_raw else ""
            cur_fam = _code_family_key(cur_code_raw) if cur_code_raw else ""
            down_fam = _code_family_key(down_code_raw) if down_code_raw else ""
            up_fam = _code_family_key(up_code_raw) if up_code_raw else ""

            chosen_model = ""
            if down_model and ((cur_prefix and down_prefix and cur_prefix == down_prefix) or (cur_fam and down_fam and cur_fam == down_fam)):
                chosen_model = down_model
            elif up_model and ((cur_prefix and up_prefix and cur_prefix == up_prefix) or (cur_fam and up_fam and cur_fam == up_fam)):
                chosen_model = up_model
            elif cur_fam and (down_fam or up_fam):
                # 当前「xxx系列」占位行带有明确网码，但与上下真实机型网码均不同族（如 W9027 vs W7025）-> 严禁瞎套邻行机型，留空标黄！
                orig_ph = str(new_rows[k][model_col]).strip()
                new_rows[k][model_col] = ""
                new_sems[k] = _extract_row_semantics(new_rows[k], roles)
                step16_blank_rows.append((k, orig_ph, cur_code_raw))
            elif down_model and (not up_prefix or down_prefix in run_prefixes or not run_prefixes):
                chosen_model = down_model
            elif down_model:
                chosen_model = down_model
            elif up_model:
                chosen_model = up_model

            if chosen_model:
                new_rows[k][model_col] = chosen_model
                new_sems[k] = _extract_row_semantics(new_rows[k], roles)

        if step16_blank_rows:
            for blk_r, orig_ph, blk_code in step16_blank_rows:
                warnings.append(
                    {
                        "row": blk_r,
                        "col": model_col,
                        "reason": f"防错填拦截：原识别为系列占位「{orig_ph}」且网码「{blk_code}」与邻行不同，已留空请对照原图补录",
                        "_already_mapped": True,
                    }
                )

        i_ph = j_ph

    # 映射原有 warnings
    new_warnings: List[Dict[str, Any]] = []
    warn_keys: set = set()
    for w in warnings:
        try:
            col_c = int(w["col"])
            if w.get("_already_mapped"):
                nr = int(w["row"])
            else:
                orig_r = int(w["row"])
                if orig_r not in idx_map:
                    continue
                nr = idx_map[orig_r]
            if (nr, col_c) not in warn_keys:
                warn_keys.add((nr, col_c))
                new_warnings.append({"row": nr, "col": col_c, "reason": str(w.get("reason") or "")})
        except Exception:
            continue

    # 1.7 跨网码族同机型串行拦截（「宁愿留空也不瞎填」核心护栏）：
    # 典型实测案例：
    # - 三星 R130「A80 | A9080」与 R131「A80 | A8050」同机型不同网码族；
    # - 三星 R134~135「A70S | C5560」承接 R133「A70S | A7070」跨族串行；
    # - 苹果过保 R49~52「14 PRO MAX | A2892」紧接 R45~48「14 PRO MAX | A2896」跨 A 码串行；
    # - 荣耀1 R100~103「Magic V2 5G | PNM-AN10」与 R116「Magic V2 5G | VER-AN10」跨族冲突。
    if code_col is not None:
        sec_set_cc = set(new_sec_headers)
        # 统计每个 code_family 关联了哪些机型名（用于判断如 VER-AN10 已被 Magic V2 至臻版/RSR 佐证）
        fam_to_models: Dict[str, set] = {}
        for r_i, row_val in enumerate(new_rows):
            if r_i in sec_set_cc or code_col >= len(row_val) or model_col >= len(row_val):
                continue
            fk = _code_family_key(row_val[code_col])
            mn = new_sems[r_i][0]
            if fk and mn:
                fam_to_models.setdefault(fk, set()).add(mn)

        # 按连续段归组 (m_norm, code_family) -> 列表 [(start_row, end_row, code_fam, raw_code, caps_set)]
        model_runs: Dict[str, List[Dict[str, Any]]] = {}
        r_cursor = 0
        while r_cursor < len(new_rows):
            if r_cursor in sec_set_cc or model_col >= len(new_rows[r_cursor]) or code_col >= len(new_rows[r_cursor]):
                r_cursor += 1
                continue
            mn = new_sems[r_cursor][0]
            fk = _code_family_key(new_rows[r_cursor][code_col])
            if not mn or not fk:
                r_cursor += 1
                continue
            r_end = r_cursor + 1
            caps_set = {new_sems[r_cursor][1]} if new_sems[r_cursor][1] else set()
            while (
                r_end < len(new_rows)
                and r_end not in sec_set_cc
                and model_col < len(new_rows[r_end])
                and code_col < len(new_rows[r_end])
                and new_sems[r_end][0] == mn
                and _code_family_key(new_rows[r_end][code_col]) == fk
            ):
                if new_sems[r_end][1]:
                    caps_set.add(new_sems[r_end][1])
                r_end += 1
            model_runs.setdefault(mn, []).append(
                {
                    "start": r_cursor,
                    "end": r_end,
                    "fam": fk,
                    "raw_code": str(new_rows[r_cursor][code_col]).strip(),
                    "raw_model": str(new_rows[r_cursor][model_col]).strip(),
                    "caps": caps_set,
                }
            )
            r_cursor = r_end

        for mn, runs in model_runs.items():
            distinct_fams = {g["fam"] for g in runs}
            if len(distinct_fams) < 2:
                continue

            def _run_affinity(g: Dict[str, Any]) -> int:
                score = 0
                fam = g["fam"]
                # 1) 网码族前缀直接命中机型名（如 a8050 -> a80 in 'a80', a7070 -> a70 in 'a70s', w7025 -> w25 in 'w25flip5g'）
                if len(fam) >= 3 and fam in mn:
                    score += 3
                elif re.match(r"^[a-z]\d{4}$", fam):
                    if fam[:3] in mn or (fam[0] == "w" and f"w{fam[-2:]}" in mn):
                        score += 3
                # 2) 同网码族还出现过该机型的衍生版本（如 VER-AN10 同时出现 Magic V2 至臻版/RSR，剥离 4G/5G 后缀比对基名）
                mn_base = re.sub(r"[45]g$", "", mn)
                if any(
                    other != mn
                    and (
                        mn in other
                        or other in mn
                        or (len(mn_base) >= 4 and (mn_base in other or (len(re.sub(r"[45]g$", "", other)) >= 4 and re.sub(r"[45]g$", "", other) in mn_base)))
                    )
                    for other in fam_to_models.get(g["fam"], set())
                ):
                    score += 2
                return score

            affinities = [_run_affinity(g) for g in runs]
            max_aff = max(affinities)
            suspect_indices: List[int] = []

            if max_aff > 0:
                # 有明确网码字面/衍生款归属佐证（如 A8050->A80、VER-AN10->Magic V2 至臻版）：保留有佐证段，无佐证段留空标黄
                suspect_indices = [idx for idx, af in enumerate(affinities) if af < max_aff]
                is_ambiguous_all = False
            else:
                # 精准平板多网码豁免：仅当同一机型下的不同网码族严格对应互补的「纯 WiFi 版」与「插卡/5G/4G/蜂窝版」
                # （如 荣耀平板 V6 的 KJR-W09 WIFI版 vs KRJ-AN00 WIFI+5G、Redmi Pad Pro 的 2405CRPFDC wifi版 vs 24074RPD2C wifi+5G），
                # 且不存在任意两个不同网码族落在同一网络版本内时予以放行；手机表及同版本跨网码继续 100% 严格拦截！
                fam_editions: Dict[str, set] = {}
                for g_run in runs:
                    for rk in range(g_run["start"], g_run["end"]):
                        rk_row = new_rows[rk]
                        rk_code = str(rk_row[code_col]).strip() if code_col < len(rk_row) else ""
                        rk_cap = str(rk_row[cap_col]).strip() if (cap_col is not None and cap_col < len(rk_row)) else ""
                        rk_metas = [str(rk_row[mc]).strip() for mc in meta_cols_list_top if mc < len(rk_row)]
                        ed = _classify_tablet_net_edition(rk_code, rk_cap, rk_metas)
                        if ed:
                            fam_editions.setdefault(g_run["fam"], set()).add(ed)
                is_complementary_tablet_editions = (
                    len(distinct_fams) == 2
                    and all(len(fam_editions.get(fk, set())) == 1 for fk in distinct_fams)
                    and {next(iter(fam_editions[fk])) for fk in distinct_fams} == {"wifi", "cellular"}
                )
                if is_complementary_tablet_editions:
                    suspect_indices = []
                    is_ambiguous_all = False
                else:
                    # 无任何网码字面佐证时（如 BRT-AN00 vs AAK-AN00 都识别为 荣耀 WIN RT 5G，或 A2896 vs A2892 都识别为 14 PRO MAX）：
                    # 无法判断究竟是上段漏字还是下段串行，只要存在容量重合或紧邻无缝切换，将全部冲突段一律留空标黄（彻底 0 静默错填！）
                    seen_caps_in_model: set = set(runs[0]["caps"])
                    has_real_conflict = False
                    for idx in range(1, len(runs)):
                        g_cur = runs[idx]
                        g_prev = runs[idx - 1]
                        has_cap_overlap = bool(g_cur["caps"] & seen_caps_in_model)
                        is_adjacent_switch = g_cur["start"] == g_prev["end"]
                        if has_cap_overlap or is_adjacent_switch:
                            has_real_conflict = True
                            break
                        seen_caps_in_model |= g_cur["caps"]
                    suspect_indices = list(range(len(runs))) if has_real_conflict else []
                    is_ambiguous_all = has_real_conflict

            for s_idx in suspect_indices:
                g_bad = runs[s_idx]
                other_codes = sorted({g["raw_code"] for j, g in enumerate(runs) if j != s_idx and g["raw_code"] != g_bad["raw_code"]})
                other_hint = " / ".join(other_codes[:2])
                warn_reason = (
                    f"防错填拦截：原识别「{g_bad['raw_model']}」同时出现在不同网码（{g_bad['raw_code']} / {other_hint}），无法自动判定归属，已全部留空请对照原图确认"
                    if is_ambiguous_all
                    else f"防错填拦截：原识别「{g_bad['raw_model']}」与网码「{g_bad['raw_code']}」跨族冲突（前序网码 {other_hint}），已留空请对照原图确认"
                )
                for row_k in range(g_bad["start"], g_bad["end"]):
                    new_rows[row_k][model_col] = ""
                    new_sems[row_k] = _extract_row_semantics(new_rows[row_k], roles)
                    if (row_k, model_col) not in warn_keys:
                        warn_keys.add((row_k, model_col))
                        new_warnings.append(
                            {
                                "row": row_k,
                                "col": model_col,
                                "reason": warn_reason,
                            }
                        )

    # 1.8 多行容量粘连精准拆回与兜底标黄（仅作用于单格含 >=2 组 RAM+ROM 的明确异常格，正常单容量格 100% 不碰）
    glued_proxy = {
        "headers": headers,
        "rows": new_rows,
        "warnings": new_warnings,
        "section_header_rows": new_sec_headers,
        "style_preset": "quotation",
    }
    repaired_rows_glued, _ = _repair_glued_capacity_in_sheet(glued_proxy, flag_unresolved=True)
    if repaired_rows_glued:
        for r_rep in repaired_rows_glued:
            if 0 <= r_rep < len(new_rows):
                new_sems[r_rep] = _extract_row_semantics(new_rows[r_rep], roles)
    new_warnings = glued_proxy["warnings"]
    warn_keys = {(int(w["row"]), int(w["col"])) for w in new_warnings if "row" in w and "col" in w}

    # 全局逻辑自检（按区块段检查重复容量、缺价、价格档位倒挂）
    sec_set_new = set(new_sec_headers)
    segments: List[List[int]] = []
    cur_seg: List[int] = []
    for i in range(len(new_rows)):
        if i in sec_set_new:
            if cur_seg:
                segments.append(cur_seg)
                cur_seg = []
        else:
            cur_seg.append(i)
    if cur_seg:
        segments.append(cur_seg)

    def _add_warn(r_idx: int, c_idx: int, reason: str) -> None:
        if 0 <= c_idx < len(headers) and (r_idx, c_idx) not in warn_keys:
            warn_keys.add((r_idx, c_idx))
            new_warnings.append({"row": r_idx, "col": c_idx, "reason": reason})

    for seg in segments:
        # 1. 检测该段是否具备明显的「从左到右价格递减」主导趋势
        dec_pairs = 0
        total_pairs = 0
        seg_has_prices = False
        row_nums: Dict[int, List[Tuple[int, float]]] = {}
        for r_idx in seg:
            r = new_rows[r_idx]
            nums: List[Tuple[int, float]] = []
            for pc in price_cols:
                if pc < len(r):
                    v = re.sub(r"[¥$€£,\s]", "", str(r[pc] or ""))
                    if re.match(r"^\d+(\.\d+)?$", v):
                        nums.append((pc, float(v)))
            row_nums[r_idx] = nums
            if nums:
                seg_has_prices = True
            for k in range(len(nums) - 1):
                total_pairs += 1
                if nums[k][1] >= nums[k + 1][1]:
                    dec_pairs += 1

        is_descending_section = total_pairs >= 6 and (dec_pairs / total_pairs) >= 0.85

        # 2. 逐行检查：同机型(同编码+同前置版本列)重复容量 / 容量列疑似错位成价格 / 全价位空缺 / 价格档位严重倒挂
        meta_cols_list: List[int] = roles.get("meta_cols") or []
        seen_model_cap: Dict[Tuple[str, ...], int] = {}
        for r_idx in seg:
            m_norm, c_norm, _ = new_sems[r_idx]
            nums = row_nums[r_idx]
            code_norm = (
                re.sub(r"\s+", "", str(new_rows[r_idx][code_col])).lower()
                if code_col is not None and code_col < len(new_rows[r_idx])
                else ""
            )
            meta_norm = tuple(
                re.sub(r"\s+", "", str(new_rows[r_idx][mc])).lower() if mc < len(new_rows[r_idx]) else ""
                for mc in meta_cols_list
            )
            if m_norm and c_norm:
                key = (m_norm, code_norm, c_norm) + meta_norm
                if key in seen_model_cap:
                    target_c = cap_col if cap_col is not None else model_col
                    raw_m = str(new_rows[r_idx][model_col]).strip()
                    raw_c = str(new_rows[r_idx][cap_col]).strip() if cap_col is not None else c_norm
                    _add_warn(
                        r_idx,
                        target_c,
                        f"自检提示：同机型「{raw_m}」出现重复容量「{raw_c}」，请对照原图确认是否多识别行",
                    )
                else:
                    seen_model_cap[key] = r_idx

            # 检查容量列是否误入非容量的大额价格数字（例如 2650 左移进了容量列）
            if cap_col is not None and cap_col < len(new_rows[r_idx]):
                raw_cap = str(new_rows[r_idx][cap_col]).strip()
                if re.match(r"^\d{3,5}$", raw_cap) and _cap_to_gb(raw_cap) is None:
                    _add_warn(
                        r_idx,
                        cap_col,
                        f"自检提示：容量列数值「{raw_cap}」疑似价格左移错位，请对照原图核对",
                    )

            has_printed_price_placeholder = any(
                pc < len(new_rows[r_idx]) and str(new_rows[r_idx][pc] or "").strip() != ""
                for pc in price_cols
            )
            if seg_has_prices and m_norm and (cap_col is None or c_norm) and not nums and price_cols and not has_printed_price_placeholder:
                _add_warn(r_idx, price_cols[0], "自检提示：该行未识别到价格数值，请对照原图补录")

            if is_descending_section and len(nums) >= 2:
                for k in range(len(nums) - 1):
                    left_val = nums[k][1]
                    right_col, right_val = nums[k + 1]
                    if left_val > 0 and right_val > left_val * 1.15:
                        _add_warn(
                            r_idx,
                            right_col,
                            f"自检提示：该格价格 ({int(right_val)}) 高于左侧更高成色档位 ({int(left_val)})，疑似错位请核对",
                        )

    sheet["rows"] = new_rows
    sheet["section_header_rows"] = new_sec_headers
    sheet["warnings"] = new_warnings
    return sheet


def _clean_quotation_rows(
    headers: List[str],
    rows: List[List[str]],
    warnings: List[Dict[str, Any]],
    is_quotation: bool = True,
) -> tuple[List[List[str]], List[Dict[str, Any]]]:
    """
    智能清洗异常行（区分报价单与通用表格）：
    - 通用表格（is_quotation=False）：仅剔除与顶部表头完全一致的重复内嵌表头行，完整保留合计/小计行、空白首列分组行与全部原始数据；
    - 报价单（is_quotation=True）：剔除重复表头与切缝残缺行，自动向下继承多层嵌套合并列，并保护合计/小计行不被覆盖。
    """
    if not rows or not headers:
        return rows, warnings

    if not is_quotation:
        norm_hdr = [re.sub(r"\s+", "", str(h or "")).lower() for h in headers]
        kept_rows: List[List[str]] = []
        row_map: Dict[int, int] = {}
        for idx, r in enumerate(rows):
            norm_r = [re.sub(r"\s+", "", str(c or "")).lower() for c in r[: len(norm_hdr)]]
            if norm_r == norm_hdr and any(norm_hdr):
                continue
            row_map[idx] = len(kept_rows)
            kept_rows.append(list(r))
        mapped_warns: List[Dict[str, Any]] = []
        for w in (warnings or []):
            try:
                orig_r = int(w["row"])
                if orig_r in row_map:
                    mapped_warns.append(
                        {"row": row_map[orig_r], "col": int(w["col"]), "reason": str(w.get("reason") or "")}
                    )
            except Exception:
                continue
        return kept_rows, mapped_warns

    roles = _detect_column_roles(headers)
    model_col: Optional[int] = roles["model_col"]
    cap_col: Optional[int] = roles["cap_col"]
    sec_col: Optional[int] = roles["sec_col"]
    code_col: Optional[int] = roles["code_col"]
    meta_cols_list: List[int] = roles.get("meta_cols") or []
    meta_cols_set = set(meta_cols_list)
    note_cols_set = set(roles["note_cols"])

    if model_col is None:
        return rows, warnings

    # 先拆回 9 列折叠切片「型号列空 + 小型号列拼接了机型名与网码」的行（必须早于下方的防错填留空判定，否则会被误判为机型未识别）
    if code_col is not None and code_col != model_col:
        protected_pre = {
            int(w["row"])
            for w in (warnings or [])
            if str(w.get("col", "")).isdigit()
            and int(w["col"]) == model_col
            and _is_protected_blank_warning(w.get("reason", ""))
        }
        rows = [list(r) for r in rows]
        for r_i, r_val in enumerate(rows):
            if r_i in protected_pre or model_col >= len(r_val) or code_col >= len(r_val):
                continue
            if not str(r_val[model_col] or "").strip() and str(r_val[code_col] or "").strip():
                split_res = _split_collapsed_model_and_code(r_val[code_col])
                if split_res is not None:
                    r_val[model_col], r_val[code_col] = split_res

    header_tokens = {"型号", "机型", "model", "小型号", "网络型号", "容量", "内存", "备注", "扣费项", "蓝光", "蓝光/彩点", "面容/拆修"}

    def _is_embedded_header(r: List[str]) -> bool:
        m_val = (r[model_col] if model_col < len(r) else "").strip().lower()
        c_val = (r[cap_col] if cap_col is not None and cap_col < len(r) else "").strip().lower()
        if m_val in {"型号", "机型", "model"} or m_val.endswith("系列"):
            if c_val in {"容量", "内存"} or any("靓机" in str(cell) or "充新" in str(cell) for cell in r):
                return True
        if c_val in {"容量", "内存"}:
            hits = sum(1 for cell in r if cell.strip().lower() in header_tokens or "靓机" in cell or "小花" in cell or "充新" in cell)
            if hits >= 2:
                return True
        return False

    def _price_sig(r: List[str]) -> tuple:
        vals = []
        for idx, val in enumerate(r):
            if idx in (model_col, cap_col, sec_col, code_col) or idx in note_cols_set or idx in meta_cols_set:
                continue
            v = re.sub(r"[¥$€£,\s]", "", str(val or ""))
            if re.match(r"^\d+(\.\d+)?$", v):
                vals.append((idx, v))
        return tuple(vals)

    # 第一遍：过滤重复表头行
    step1_rows: List[List[str]] = []
    step1_map: Dict[int, int] = {}
    for idx, r in enumerate(rows):
        if _is_embedded_header(r):
            continue
        step1_map[idx] = len(step1_rows)
        step1_rows.append(list(r))

    def _norm_model_name(m: str) -> str:
        return re.sub(r"[\s\-_/]+", "", str(m or "").strip()).lower()

    def _models_compatible(m1: str, m2: str) -> bool:
        return _models_compatible_norm(_norm_model_name(m1), _norm_model_name(m2))

    def _merge_dup_pair(row_a: List[str], row_b: List[str]) -> List[str]:
        """合并相邻重复行：优先保留更长更完整的机型名，并补全任一方缺失的备注/扣费项。"""
        na = _norm_model_name(row_a[model_col] if model_col < len(row_a) else "")
        nb = _norm_model_name(row_b[model_col] if model_col < len(row_b) else "")
        score_a = (len(na), sum(1 for c in row_a if str(c or "").strip()), sum(len(str(c or "")) for c in row_a))
        score_b = (len(nb), sum(1 for c in row_b if str(c or "").strip()), sum(len(str(c or "")) for c in row_b))
        primary, secondary = (list(row_a), row_b) if score_a >= score_b else (list(row_b), row_a)
        max_len = max(len(primary), len(secondary))
        while len(primary) < max_len:
            primary.append("")
        for ci in range(max_len):
            p_val = str(primary[ci] if ci < len(primary) else "").strip()
            s_val = str(secondary[ci] if ci < len(secondary) else "").strip()
            if not p_val and s_val:
                primary[ci] = s_val
            elif ci != model_col and ci != cap_col and len(s_val) > len(p_val) and not re.match(r"^\d+(\.\d+)?$", s_val):
                primary[ci] = s_val
        return primary

    # 记录原有刻意留空的告警单元格（双模型分歧留空 / 防串行留空），清洗阶段严禁覆盖或丢弃这些行（同时保护型号列与网络型号列！）
    orig_protected_model_rows: set = {
        int(w["row"])
        for w in (warnings or [])
        if str(w.get("col", "")).isdigit()
        and int(w["col"]) == model_col
        and _is_protected_blank_warning(w.get("reason", ""))
    }
    orig_protected_code_rows: set = (
        {
            int(w["row"])
            for w in (warnings or [])
            if str(w.get("col", "")).isdigit()
            and int(w["col"]) == code_col
            and _is_protected_blank_warning(w.get("reason", ""))
        }
        if code_col is not None
        else set()
    )
    step1_protected: set = {step1_map[orig_r] for orig_r in orig_protected_model_rows if orig_r in step1_map}
    step1_protected_code: set = {step1_map[orig_r] for orig_r in orig_protected_code_rows if orig_r in step1_map}
    extra_step2_warnings: List[Dict[str, Any]] = []

    # 第二遍：去除切片交界处「缺型号但容量+价格与下一行完全相同」的残缺行 + 多层嵌套合并列向下继承
    # 铁律（「宁愿留空也不瞎填」）：若当前空机型行带有不同网码族的新编码（如 A7070 -> C5560），严禁套用上一行机型名！
    step2_rows: List[List[str]] = []
    step2_map: Dict[int, int] = {}
    last_section = None
    last_model = ""
    last_code = ""
    last_metas: Dict[int, str] = {}

    for idx, r in enumerate(step1_rows):
        cur_sec = r[sec_col].strip() if sec_col is not None and sec_col < len(r) else ""
        if cur_sec != last_section:
            last_section = cur_sec
            last_model = ""
            last_code = ""
            last_metas = {}

        m_val = r[model_col].strip() if model_col < len(r) else ""
        c_val = r[cap_col].strip() if cap_col is not None and cap_col < len(r) else ""
        cur_code_val = r[code_col].strip() if code_col is not None and code_col < len(r) else ""

        # 汇总行（合计/总计/小计）原样保留，绝不套用上一行机型名也不丢弃
        if _is_summary_row(r):
            step2_map[idx] = len(step2_rows)
            step2_rows.append(r)
            continue

        # 备注续行自动折叠（如「加减价」列多行换行被拆成的空容量+空价格纯备注续行）：
        # 仅当无容量、无任何非占位价格、且仅备注列有实质文本且归属上一有效机型行时，折叠并入上一行备注列，彻底消除空价幽灵行
        if (
            note_cols_set
            and step2_rows
            and idx not in step1_protected
            and idx not in step1_protected_code
            and not c_val
            and not _price_sig(r)
        ):
            price_cols_list = roles.get("price_cols") or []
            has_real_price_cell = any(
                pi < len(r) and not _is_empty_or_placeholder(r[pi])
                for pi in price_cols_list
            )
            note_entries = [
                (nc, str(r[nc]).strip())
                for nc in sorted(note_cols_set)
                if nc < len(r) and str(r[nc]).strip() and not _is_empty_or_placeholder(r[nc])
            ]
            if not has_real_price_cell and note_entries:
                prev_r = step2_rows[-1]
                prev_sec_val = prev_r[sec_col].strip() if (sec_col is not None and sec_col < len(prev_r)) else ""
                prev_m_val = prev_r[model_col].strip() if model_col < len(prev_r) else ""
                prev_cd_val = prev_r[code_col].strip() if (code_col is not None and code_col < len(prev_r)) else ""
                same_sec_ok = sec_col is None or prev_sec_val == cur_sec
                same_model_ok = (not m_val) or (_norm_model_name(m_val) == _norm_model_name(prev_m_val))
                same_code_ok = (not cur_code_val) or (
                    code_col is not None and _norm_model_name(cur_code_val) == _norm_model_name(prev_cd_val)
                )
                if not _is_summary_row(prev_r) and same_sec_ok and same_model_ok and same_code_ok:
                    for nc, n_txt in note_entries:
                        while len(prev_r) <= nc:
                            prev_r.append("")
                        old_txt = str(prev_r[nc] or "").strip()
                        if not old_txt:
                            prev_r[nc] = n_txt
                        elif n_txt not in old_txt:
                            prev_r[nc] = f"{old_txt} {n_txt}"
                    continue

        if not m_val:
            # 若为双模型分歧刻意留空的保护行，原样保留空机型并打断向下继承
            if idx in step1_protected:
                last_model = ""
                if idx in step1_protected_code:
                    last_code = ""
                elif cur_code_val:
                    last_code = cur_code_val
                step2_map[idx] = len(step2_rows)
                step2_rows.append(r)
                continue

            # 检查是否与后 1~2 行（带完整机型）容量+价格重复
            p_sig = _price_sig(r)
            is_orphan_dup = False
            if p_sig:
                for ahead in range(idx + 1, min(len(step1_rows), idx + 3)):
                    nr = step1_rows[ahead]
                    nm = nr[model_col].strip() if model_col < len(nr) else ""
                    nc = nr[cap_col].strip() if cap_col is not None and cap_col < len(nr) else ""
                    if nm and (cap_col is None or not c_val or nc == c_val) and _price_sig(nr) == p_sig:
                        is_orphan_dup = True
                        break
            if is_orphan_dup:
                continue

            # 关键防瞎填护栏：若当前行有新的不同网码族（如 C5560 紧接 A7070），严禁继承上一行机型，留空并标黄！
            if cur_code_val and last_code and not _codes_same_family(cur_code_val, last_code):
                if c_val or p_sig:
                    last_model = ""
                    last_code = cur_code_val
                    last_metas = {}
                    new_s2_idx = len(step2_rows)
                    step2_map[idx] = new_s2_idx
                    step2_rows.append(r)
                    extra_step2_warnings.append(
                        {
                            "step2_row": new_s2_idx,
                            "col": model_col,
                            "reason": f"防错填拦截：网码已切换为「{cur_code_val}」但机型未识别，已留空请对照原图补录",
                        }
                    )
                continue

            # 若前面同一区块已有合法机型，且本行有容量或价格 -> 继承合并单元格的机型名与嵌套子列
            if last_model and (c_val or p_sig):
                r[model_col] = last_model
                if code_col is not None and code_col < len(r):
                    if idx in step1_protected_code:
                        # 该行网络型号因双模型分歧被刻意留空，严禁继承上一行旧网码，同时打断后续误继承
                        last_code = ""
                    elif cur_code_val:
                        last_code = cur_code_val
                    elif last_code:
                        r[code_col] = last_code
                for mc in meta_cols_list:
                    if mc < len(r):
                        if r[mc].strip():
                            last_metas[mc] = r[mc].strip()
                        elif last_metas.get(mc):
                            r[mc] = last_metas[mc]
            else:
                # 若虽无前序机型但带有明确网码+容量/价格，同样保留留空并标黄，避免静默丢行
                if cur_code_val and (c_val or p_sig):
                    last_code = cur_code_val
                    new_s2_idx = len(step2_rows)
                    step2_map[idx] = new_s2_idx
                    step2_rows.append(r)
                    extra_step2_warnings.append(
                        {
                            "step2_row": new_s2_idx,
                            "col": model_col,
                            "reason": f"防错填拦截：网码「{cur_code_val}」对应机型未识别，已留空请对照原图补录",
                        }
                    )
                continue
        else:
            if _norm_model_name(m_val) != _norm_model_name(last_model):
                last_code = ""
                last_metas = {}
            last_model = m_val
            if code_col is not None and code_col < len(r):
                if idx in step1_protected_code:
                    # 关键护栏：网络型号被双模型分歧刻意留空（如 MATE X2 5G 的 TET-AN50 vs TET-AN00 TET-AN10），严禁用上一行旧网码覆盖！
                    last_code = ""
                elif cur_code_val:
                    last_code = cur_code_val
                elif last_code:
                    r[code_col] = last_code
            for mc in meta_cols_list:
                if mc < len(r):
                    if r[mc].strip():
                        last_metas[mc] = r[mc].strip()
                    elif last_metas.get(mc):
                        r[mc] = last_metas[mc]

        step2_map[idx] = len(step2_rows)
        step2_rows.append(r)

    # 第三遍：智能消除相邻 1~6 行内的「同容量 + 同价格序列 + 截断/兼容机型名」重复行
    # 典型案例：切片缝把 17pro 截断成 17，或把 13 PRO 的 512/1T 错标成 13 / A2634
    # 注意：受保护的刻意留空行（双模型分歧/跨族防串行留空）以及不同网络型号编码的独立机型绝不误合并！
    step2_protected: set = (
        {step2_map[s1_i] for s1_i in step1_protected if s1_i in step2_map}
        | {step2_map[s1_i] for s1_i in step1_protected_code if s1_i in step2_map}
        | {int(ew["step2_row"]) for ew in extra_step2_warnings}
    )
    cleaned_rows: List[List[str]] = []
    cleaned_protected: set = set()
    step3_map: Dict[int, int] = {}
    for idx, r in enumerate(step2_rows):
        m_cur = r[model_col].strip() if model_col < len(r) else ""
        c_cur = _norm_cap_str(r[cap_col]) if cap_col is not None and cap_col < len(r) else ""
        code_cur = (
            re.sub(r"\s+", "", str(r[code_col] or "")).lower()
            if code_col is not None and code_col < len(r)
            else ""
        )
        p_cur = _price_sig(r)
        is_cur_protected = idx in step2_protected

        merged_into: Optional[int] = None
        if p_cur and not is_cur_protected:
            search_start = max(0, len(cleaned_rows) - 6)
            for prev_i in range(len(cleaned_rows) - 1, search_start - 1, -1):
                if prev_i in cleaned_protected:
                    continue
                pr = cleaned_rows[prev_i]
                m_prev = pr[model_col].strip() if model_col < len(pr) else ""
                m_prev_n = _norm_model_name(m_prev)
                m_cur_n = _norm_model_name(m_cur)
                is_compat = _models_compatible(m_prev, m_cur)
                # 仅在紧邻上一行(prev_i == len-1)为孤立 1 行短前缀截断（如切缝把 17pro 截断成 17 后紧跟完整 17pro，且 >=3 档价格全同）时允许合并；
                # 绝不放行「长机型在先、独立短机型在后」的同价异款（如 XS->X、12MINI->12、14Plus->14、16E->16）！
                is_adj_trunc_prefix = (
                    not is_compat
                    and prev_i == len(cleaned_rows) - 1
                    and len(m_prev_n) >= 2
                    and bool(m_cur_n)
                    and m_cur_n.startswith(m_prev_n)
                    and len(p_cur) >= 3
                    and (
                        prev_i == 0
                        or _norm_model_name(cleaned_rows[prev_i - 1][model_col] if model_col < len(cleaned_rows[prev_i - 1]) else "") != m_prev_n
                    )
                )
                # 中间机型隔离栏：一旦遇到不兼容的其他机型（如 XS -> XR -> X），立即停止继续向前回看合并
                if m_prev and m_cur and not is_compat and not is_adj_trunc_prefix:
                    break
                c_prev = _norm_cap_str(pr[cap_col]) if cap_col is not None and cap_col < len(pr) else ""
                code_prev = (
                    re.sub(r"\s+", "", str(pr[code_col] or "")).lower()
                    if code_col is not None and code_col < len(pr)
                    else ""
                )
                p_prev = _price_sig(pr)
                same_cap = (cap_col is None) or (bool(c_cur) and c_cur == c_prev)
                if code_cur and code_prev and code_cur != code_prev:
                    continue
                if same_cap and p_prev == p_cur and (is_compat or is_adj_trunc_prefix):
                    cleaned_rows[prev_i] = _merge_dup_pair(pr, r)
                    merged_into = prev_i
                    break

        if merged_into is not None:
            step3_map[idx] = merged_into
        else:
            new_c_idx = len(cleaned_rows)
            step3_map[idx] = new_c_idx
            cleaned_rows.append(r)
            if is_cur_protected:
                cleaned_protected.add(new_c_idx)

    new_warnings: List[Dict[str, Any]] = []
    for w in (warnings or []):
        try:
            orig_r = int(w["row"])
            if orig_r in step1_map and step1_map[orig_r] in step2_map and step2_map[step1_map[orig_r]] in step3_map:
                new_warnings.append(
                    {
                        "row": step3_map[step2_map[step1_map[orig_r]]],
                        "col": int(w["col"]),
                        "reason": str(w.get("reason") or ""),
                    }
                )
        except Exception:
            continue

    for ew in extra_step2_warnings:
        s2_r = ew["step2_row"]
        if s2_r in step3_map:
            new_warnings.append({"row": step3_map[s2_r], "col": int(ew["col"]), "reason": ew["reason"]})

    return cleaned_rows, new_warnings


def _build_demo_result(filename: str, mode: str) -> Dict[str, Any]:
    """R5 容错兜底：未配置 GEMINI_API_KEY 或选择演示模式时返回高保真结构化示例表。"""
    lower = (filename or "").lower()
    if "finance" in lower or "revenue" in lower or "财务" in lower or "营收" in lower:
        raw = {
            "title": "Q3 区域营收与毛利率汇总表（演示提取）",
            "plain_text": "",
            "sheets": [
                {
                    "name": "Q3区域营收汇总",
                    "headers": ["区域中心", "产品线", "订单量", "含税营收", "同比增长", "毛利率", "备注"],
                    "col_types": ["text", "text", "number", "currency", "percent", "percent", "text"],
                    "rows": [
                        ["华东大区", "企业版 SaaS", "428", "¥1,284,000.00", "24.6%", "68.5%", "超额达成"],
                        ["华南大区", "AI 视觉 API", "315", "¥892,500.00", "31.2%", "72.1%", "新签头部客户 3 家"],
                        ["华北大区", "私有化部署", "112", "¥1,640,000.00", "12.4%", "54.8%", "二期交付中"],
                        ["西南大区", "企业版 SaaS", "196", "¥518,400.00", "18.9%", "66.0%", ""],
                        ["海外亚太", "Pro 订阅包", "640", "¥768,000.00", "45.8%", "79.4%", "重点增长区"],
                    ],
                    "merges": [],
                    "warnings": [
                        {"row": 3, "col": 6, "reason": "演示提示：该单元格原图为空，可双击补充备注"}
                    ],
                }
            ],
        }
    else:
        raw = {
            "title": "智能仓储库存盘点表（演示提取）",
            "plain_text": "",
            "sheets": [
                {
                    "name": "库存盘点明细",
                    "headers": ["SKU 编码", "商品名称", "品类", "当前库存", "安全阈值", "单价", "库存状态"],
                    "col_types": ["text", "text", "text", "number", "number", "currency", "text"],
                    "rows": [
                        ["001042", "Pro 无线机械键盘", "外设配件", "184", "50", "¥499.00", "充足"],
                        ["001089", "4K 27寸高刷显示器", "显示设备", "36", "40", "¥2,199.00", "低于阈值"],
                        ["002105", "雷电4 扩展坞 12合1", "连接器", "92", "30", "¥689.00", "充足"],
                        ["002418", "人体工学升降桌支架", "办公家具", "18", "25", "¥1,280.00", "建议补货"],
                        ["003007", "降噪会议麦克风阵列", "音频设备", "64", "20", "¥899.00", "充足"],
                        ["003152", "Type-C 140W 氮化镓电源", "电源配件", "245", "60", "¥269.00", "充足"],
                    ],
                    "merges": [],
                    "warnings": [
                        {"row": 1, "col": 3, "reason": "演示提示：当前库存 36 低于安全阈值 40，可在线校对高亮格"}
                    ],
                }
            ],
        }
    normalized = normalize_table_grid(raw, fallback_name=Path(filename or "sample").stem)
    raw_sheets = normalized["sheets"]
    quote_title = _pick_quote_title(normalized["title"], Path(filename or "sample").stem)
    merged_sheet = merge_sheets_into_single_quotation(raw_sheets, quote_title, Path(filename or "sample").stem)
    normalized["quote_title"] = quote_title
    normalized["document_notes"] = normalized.get("document_notes") or "演示规则备注：当前展示结构化示例报价单，可修改任意单元格后导出 .xlsx。"
    normalized["raw_sheets"] = raw_sheets
    normalized["merged_sheet"] = merged_sheet
    normalized["sheets"] = [merged_sheet] if mode != "text" else raw_sheets[:1]
    normalized["engine"] = "demo"
    normalized["is_demo"] = True
    normalized["notice"] = "当前为演示提取模式（未配置 GEMINI_API_KEY）。你仍可完整体验在线校对编辑与真实 .xlsx / .csv 导出。"
    return normalized


def _extract_text_from_interactions_response(data: Dict[str, Any]) -> str:
    """兼容 Gemini Interactions API 响应结构（steps / outputs / output_text）。"""
    if isinstance(data.get("output_text"), str) and data["output_text"].strip():
        return data["output_text"]

    texts: List[str] = []
    for step in reversed(data.get("steps") or []):
        if step.get("type") == "model_output":
            for item in (step.get("content") or []):
                if item.get("type") == "text" and item.get("text"):
                    texts.append(item["text"])
            if texts:
                break
    if texts:
        return "\n".join(reversed(texts))

    for out in (data.get("outputs") or []):
        if out.get("type") == "text" and out.get("text"):
            texts.append(out["text"])
    return "\n".join(texts)


def _row_signature(row: List[str]) -> str:
    return "|".join(re.sub(r"\s+", "", str(c or "")).lower() for c in row)


def _row_key_signature(row: List[str]) -> str:
    """用前两列（如 型号 + 容量）作为边界去重辅助键。"""
    parts = [re.sub(r"\s+", "", str(c or "")).lower() for c in row[:2]]
    return "|".join(parts)


def _row_price_values(row: List[str]) -> tuple:
    """提取行内从第 3 列起的数值价格序列，用于跨切片容错去重（抗机型名截断）。"""
    vals: List[str] = []
    for val in row[2:]:
        v = re.sub(r"[¥$€£,\s]", "", str(val or ""))
        if re.match(r"^\d+(\.\d+)?$", v):
            vals.append(v)
    return tuple(vals)


def _rows_overlap_equivalent(
    prev_row: List[str],
    next_row: List[str],
    prev_roles: Optional[Dict[str, Any]] = None,
    next_roles: Optional[Dict[str, Any]] = None,
    allow_diff_code: bool = False,
    is_quotation: bool = True,
) -> bool:
    """
    动态列感知判断两段切片重叠处的两行是否为同一条数据：
    - 通用表格模式（is_quotation=False）：仅在整行完全一致时判定为重叠重复，杜绝误删同金额相邻流水/明细行；
    - 报价单模式（is_quotation=True）：兼容多前置列结构与切缝短机型截断/容量回跳幽灵行。
    """
    if _row_signature(prev_row) == _row_signature(next_row):
        return True
    if not is_quotation:
        return False
    m_a, cap_a, p_prices = _extract_row_semantics(prev_row, prev_roles)
    m_b, cap_b, n_prices = _extract_row_semantics(next_row, next_roles)

    if m_a and m_a == m_b and cap_a and cap_a == cap_b:
        if not p_prices or not n_prices or p_prices == n_prices:
            return True

    # 切缝处容量一致 + 价格序列（>=2 列）完全一致：
    # 仅在机型名兼容（如 17 vs 17pro、13 vs 13 PRO、同机型或空机型）或确认容量回跳幽灵行时判定为切缝重复；
    # 严禁把两款非兼容独立机型（如 Y35 5G vs Y35m 5G，或 小米12S Pro 5G vs 小米12S 5G）仅因同价而误合并！
    if cap_a and cap_a == cap_b and p_prices and p_prices == n_prices:
        if _models_compatible_norm(m_a, m_b) or allow_diff_code:
            # 若编码列存在且双方均有非空不同编码，除非已确认是容量回跳幽灵行（allow_diff_code=True），否则不误删同价异款
            if not allow_diff_code:
                c_col_a = prev_roles.get("code_col") if prev_roles else None
                c_col_b = next_roles.get("code_col") if next_roles else None
                if c_col_a is not None and c_col_b is not None and c_col_a < len(prev_row) and c_col_b < len(next_row):
                    ca = re.sub(r"\s+", "", str(prev_row[c_col_a] or "")).lower()
                    cb = re.sub(r"\s+", "", str(next_row[c_col_b] or "")).lower()
                    if ca and cb and ca != cb:
                        return False
            return True
    return False


def _merge_overlap_row(
    prev_row: List[str],
    next_row: List[str],
    prev_roles: Optional[Dict[str, Any]] = None,
    next_roles: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """重叠行合并：保留更完整的机型名与对应编码，并补齐因切片裁剪丢失的右侧单元格内容。"""
    m_a, _, _ = _extract_row_semantics(prev_row, prev_roles)
    m_b, _, _ = _extract_row_semantics(next_row, next_roles)
    score_a = (len(m_a), sum(1 for c in prev_row if str(c or "").strip()), sum(len(str(c or "")) for c in prev_row))
    score_b = (len(m_b), sum(1 for c in next_row if str(c or "").strip()), sum(len(str(c or "")) for c in next_row))
    primary, secondary = (list(prev_row), next_row) if score_a >= score_b else (list(next_row), prev_row)
    max_len = max(len(primary), len(secondary))
    while len(primary) < max_len:
        primary.append("")
    for i in range(max_len):
        pv = str(primary[i] if i < len(primary) else "").strip()
        sv = str(secondary[i] if i < len(secondary) else "").strip()
        if not pv and sv:
            primary[i] = sv
    return primary


def _merge_overlap_row_and_reconcile_warns(
    prev_rows: List[List[str]],
    target_idx: int,
    next_row: List[str],
    next_idx: int,
    prev_roles: Optional[Dict[str, Any]],
    next_roles: Optional[Dict[str, Any]],
    prev_warnings: Optional[List[Dict[str, Any]]],
    next_warnings: Optional[List[Dict[str, Any]]],
) -> None:
    """合并切缝重叠行，并在相邻无告警切片干净补齐曾留空格时核销失效的「已留空」幽灵告警；若相邻切片同格也有告警则严守留空。"""
    before_row = list(prev_rows[target_idx])
    protected_blank_cols: set = set()
    if prev_warnings:
        for w in prev_warnings:
            try:
                wr = int(w.get("row", -1))
                wc = int(w.get("col", -1))
            except Exception:
                continue
            if wr == target_idx and wc >= 0 and _is_protected_blank_warning(w.get("reason", "")):
                old_v = str(before_row[wc]).strip() if wc < len(before_row) else ""
                if not old_v:
                    protected_blank_cols.add(wc)

    next_warn_cols: set = set()
    if next_warnings:
        for w in next_warnings:
            try:
                if int(w.get("row", -1)) == next_idx:
                    next_warn_cols.add(int(w.get("col", -1)))
            except Exception:
                continue

    merged = _merge_overlap_row(before_row, next_row, prev_roles, next_roles)
    resolved_cols: set = set()
    for wc in protected_blank_cols:
        if wc in next_warn_cols:
            # 下一段同格同样有告警：绝不盲目填入，维持留空标黄
            if wc < len(merged):
                merged[wc] = ""
        elif wc < len(merged) and str(merged[wc] or "").strip():
            # 下一段同格无告警且读出干净值：补齐并核销失效的「已留空」告警
            resolved_cols.add(wc)

    prev_rows[target_idx] = merged
    if resolved_cols and prev_warnings:
        prev_warnings[:] = [
            w
            for w in prev_warnings
            if not (
                int(w.get("row", -1)) == target_idx
                and int(w.get("col", -1)) in resolved_cols
                and _is_protected_blank_warning(w.get("reason", ""))
            )
        ]


def _dedupe_boundary_overlap(
    prev_rows: List[List[str]],
    next_rows: List[List[str]],
    prev_headers: Optional[List[str]] = None,
    next_headers: Optional[List[str]] = None,
    max_window: int = 10,
    is_quotation: bool = True,
    prev_warnings: Optional[List[Dict[str, Any]]] = None,
    next_warnings: Optional[List[Dict[str, Any]]] = None,
) -> int:
    """
    计算前后两段切片在重叠区域的重复行数（动态适配任意前置列布局）：
    - 报价单模式：若匹配到切缝残缺行或跨机型幽灵行，自动保留更完整的一方并跳过 next_rows 起始重复行；
    - 通用表格模式：仅对整行完全一致的切片重叠行去重，避免误删同金额相邻流水/明细。
    """
    if not prev_rows or not next_rows:
        return 0
    prev_roles = _detect_column_roles(prev_headers) if prev_headers else None
    next_roles = _detect_column_roles(next_headers) if next_headers else prev_roles

    prev_tail_start = max(0, len(prev_rows) - max_window)
    prev_tail = prev_rows[prev_tail_start:]
    next_head = next_rows[:max_window]

    # 检测 next_head 中是否存在「容量回跳幽灵行」（仅报价单模式启用）
    next_has_smaller_cap: List[bool] = [False] * len(next_head)
    if is_quotation:
        next_sems = [_extract_row_semantics(r, next_roles) for r in next_rows[: max_window + 6]]
        for i in range(len(next_head)):
            m_i, c_i, _ = next_sems[i]
            gb_i = _cap_to_gb(c_i)
            if not m_i or gb_i is None:
                continue
            for j in range(i + 1, min(len(next_sems), i + 6)):
                m_j, c_j, _ = next_sems[j]
                if m_j != m_i:
                    break
                gb_j = _cap_to_gb(c_j)
                if gb_j is not None and gb_j < gb_i:
                    next_has_smaller_cap[i] = True
                    break

    max_k = min(len(prev_tail), len(next_head))
    for k in range(max_k, 0, -1):
        if all(
            _rows_overlap_equivalent(
                prev_tail[-k + i],
                next_head[i],
                prev_roles,
                next_roles,
                allow_diff_code=next_has_smaller_cap[i],
                is_quotation=is_quotation,
            )
            for i in range(k)
        ):
            for i in range(k):
                target_idx = len(prev_rows) - k + i
                _merge_overlap_row_and_reconcile_warns(
                    prev_rows, target_idx, next_head[i], i, prev_roles, next_roles, prev_warnings, next_warnings
                )
            return k

    skip = 0
    for idx in range(min(6, len(next_head))):
        matched_prev: Optional[int] = None
        for p_offset in range(len(prev_tail) - 1, -1, -1):
            if _rows_overlap_equivalent(
                prev_tail[p_offset],
                next_head[idx],
                prev_roles,
                next_roles,
                allow_diff_code=next_has_smaller_cap[idx],
                is_quotation=is_quotation,
            ):
                matched_prev = prev_tail_start + p_offset
                break
        if matched_prev is not None:
            _merge_overlap_row_and_reconcile_warns(
                prev_rows, matched_prev, next_head[idx], idx, prev_roles, next_roles, prev_warnings, next_warnings
            )
            skip += 1
        else:
            break
    return skip


_HEADER_TIER_PREFIXES = (
    "高保充新",
    "中保靓充",
    "外版无锁靓机",
    "外版无锁小花",
    "大花内爆",
    "小花靓机",
    "充新",
    "靓机",
    "小花",
    "大花",
    "外爆",
    "内爆",
    "花机",
    "完美",
)


def _heal_duplicate_headers_across_blocks(sheets: List[Dict[str, Any]]) -> str:
    """
    跨区块重复列头自愈（如首块 raw[0] 把「靓机 / 小花」两列均误读为「小花 单机 100%+在保200+」，而后续区块正确区分）：
    - 在同图等列数且无重名的兄弟区块中寻找主干列最匹配的参考表头，定向替换重名列中的错读列（若为成色前缀误读，保留其原条件后缀）；
    - 若修复后仍有区块存在重复非占位列头，返回人工核对提醒。
    """
    if not sheets:
        return ""
    clean_refs_by_len: Dict[int, List[List[str]]] = {}
    for sh in sheets:
        hdrs = list(sh.get("headers") or [])
        if hdrs and not _has_duplicate_meaningful_headers(hdrs):
            clean_refs_by_len.setdefault(len(hdrs), []).append(hdrs)

    def _lead_tier(text: str) -> str:
        t = str(text or "").strip()
        for kw in _HEADER_TIER_PREFIXES:
            if t.startswith(kw):
                return kw
        return ""

    still_dup = False
    for sh in sheets:
        hdrs = list(sh.get("headers") or [])
        if not hdrs or not _has_duplicate_meaningful_headers(hdrs):
            continue
        refs = clean_refs_by_len.get(len(hdrs)) or []
        if refs:
            # 找出重复列分组
            norm_groups: Dict[str, List[int]] = {}
            for ci, h in enumerate(hdrs):
                raw_h = str(h or "").strip()
                if not raw_h or _is_empty_or_placeholder(raw_h):
                    continue
                nk = _norm_compare_token(raw_h)
                if nk:
                    norm_groups.setdefault(nk, []).append(ci)
            dup_cols = {ci for cols in norm_groups.values() if len(cols) >= 2 for ci in cols}

            # 选择非重名列重合度最高的参考表头
            best_ref = max(
                refs,
                key=lambda rh: sum(
                    1
                    for ci in range(len(hdrs))
                    if ci not in dup_cols
                    and (
                        _norm_compare_token(hdrs[ci]) == _norm_compare_token(rh[ci])
                        or (_lead_tier(hdrs[ci]) and _lead_tier(hdrs[ci]) == _lead_tier(rh[ci]))
                    )
                ),
            )
            for cols in norm_groups.values():
                if len(cols) < 2:
                    continue
                ref_vals = [str(best_ref[c] or "").strip() for c in cols]
                if len({_norm_compare_token(v) for v in ref_vals if v}) < len(cols):
                    continue
                for c in cols:
                    cur_h = str(hdrs[c] or "").strip()
                    ref_h = str(best_ref[c] or "").strip()
                    if not ref_h:
                        continue
                    cur_tier = _lead_tier(cur_h)
                    ref_tier = _lead_tier(ref_h)
                    if cur_tier and ref_tier and cur_tier == ref_tier:
                        # 这一列本身与参考表头成色前缀一致，保留原样
                        continue
                    if cur_tier and ref_tier and cur_tier != ref_tier:
                        # 仅替换误读的成色前缀，完整保留本区块特有的条件后缀（如「单机 100%+在保200+」）
                        hdrs[c] = ref_tier + cur_h[len(cur_tier) :]
                    else:
                        hdrs[c] = ref_h
            sh["headers"] = hdrs
        if _has_duplicate_meaningful_headers(sh.get("headers") or []):
            still_dup = True

    return "表头存在重复列名，建议核对列标题" if still_dup else ""


def merge_quotation_slices(
    slice_results: List[Dict[str, Any]],
    filename: str,
    merge_per_image: bool = True,
    doc_type: str = "auto",
) -> Dict[str, Any]:
    """将同一张表格（单图独立复核或长图多段切片）无损拼接、重叠去重、跨块表头自愈，并自适应报价单与通用表格双模式。"""
    stem = Path(filename or "extracted").stem
    if not slice_results:
        return _build_demo_result(filename, "excel")

    quote_title = stem[:28]
    for sr in slice_results:
        cand = str(sr.get("quote_title") or "").strip()
        if cand and cand != stem[:28]:
            quote_title = cand[:28]
            break

    notes_parts: List[str] = []
    for sr in slice_results:
        n = str(sr.get("document_notes") or "").strip()
        if n and n not in notes_parts:
            notes_parts.append(n)

    skipped_empty_slices: List[int] = []
    data_slices: List[Tuple[int, Dict[str, Any]]] = []
    for s_idx0, sr in enumerate(slice_results):
        s_pos = s_idx0 + 1
        if sr.get("empty_non_table_slice"):
            skipped_empty_slices.append(s_pos)
            continue
        actual_slice_idx = int(sr.get("slice_index")) if sr.get("slice_index") is not None else s_idx0
        data_slices.append((actual_slice_idx, sr))

    if not data_slices:
        data_slices = [(i, sr) for i, sr in enumerate(slice_results)]

    # 先基于所有有效切片综合判定是否为报价单（避免通用长表误用报价单模糊去重）
    all_slice_sheets = [sh for _, sr in data_slices for sh in (sr.get("raw_sheets") or sr.get("sheets") or [])]
    is_quote_doc = any(
        _is_quotation_sheet(sh.get("headers") or [], sh.get("rows") or [], quote_title or sh.get("name", ""), doc_type)
        for sh in all_slice_sheets
    )

    combined_raw_sheets: List[Dict[str, Any]] = []
    slice_row_ranges_raw: List[Dict[str, int]] = []
    running_row_cursor = 0

    for actual_s_idx, sr in data_slices:
        slice_start_row = running_row_cursor
        for sh in (sr.get("raw_sheets") or sr.get("sheets") or []):
            sh_copy = json.loads(json.dumps(sh))
            if not combined_raw_sheets:
                combined_raw_sheets.append(sh_copy)
                running_row_cursor += len(sh_copy.get("rows") or [])
                continue
            prev = combined_raw_sheets[-1]
            prev_name = str(prev.get("name", "")).strip()
            cur_name = str(sh_copy.get("name", "")).strip()
            same_name = prev_name == cur_name
            same_headers = prev.get("headers") == sh_copy.get("headers")
            is_continuation = cur_name.lower() in {"", "sheet1", "table", "continuation", "续表"}
            if same_name or same_headers or is_continuation:
                prev_rows = prev.get("rows") or []
                next_rows = sh_copy.get("rows") or []
                skip = _dedupe_boundary_overlap(
                    prev_rows,
                    next_rows,
                    prev.get("headers"),
                    sh_copy.get("headers"),
                    is_quotation=is_quote_doc,
                    prev_warnings=prev.setdefault("warnings", []),
                    next_warnings=sh_copy.get("warnings") or [],
                )
                trimmed_next = next_rows[skip:]
                if same_headers:
                    offset = len(prev_rows)
                    prev["rows"] = prev_rows + trimmed_next
                    running_row_cursor += len(trimmed_next)
                    for w in (sh_copy.get("warnings") or []):
                        wr = int(w.get("row", -1)) - skip
                        if wr >= 0:
                            prev.setdefault("warnings", []).append(
                                {"row": offset + wr, "col": int(w.get("col", 0)), "reason": w.get("reason", "")}
                            )
                    continue
                sh_copy["rows"] = trimmed_next
                if skip > 0 and sh_copy.get("warnings"):
                    sh_copy["warnings"] = [
                        {"row": int(w.get("row", -1)) - skip, "col": int(w.get("col", 0)), "reason": w.get("reason", "")}
                        for w in sh_copy["warnings"]
                        if int(w.get("row", -1)) - skip >= 0
                    ]
            else:
                skip = _dedupe_boundary_overlap(
                    prev.get("rows") or [],
                    sh_copy.get("rows") or [],
                    prev.get("headers"),
                    sh_copy.get("headers"),
                    is_quotation=is_quote_doc,
                    prev_warnings=prev.setdefault("warnings", []),
                    next_warnings=sh_copy.get("warnings") or [],
                )
                sh_copy["rows"] = (sh_copy.get("rows") or [])[skip:]
                if skip > 0 and sh_copy.get("warnings"):
                    sh_copy["warnings"] = [
                        {"row": int(w.get("row", -1)) - skip, "col": int(w.get("col", 0)), "reason": w.get("reason", "")}
                        for w in sh_copy["warnings"]
                        if int(w.get("row", -1)) - skip >= 0
                    ]
            if sh_copy.get("rows"):
                combined_raw_sheets.append(sh_copy)
                running_row_cursor += len(sh_copy.get("rows") or [])
        slice_row_ranges_raw.append(
            {
                "slice_index": actual_s_idx,
                "start_row": slice_start_row,
                "end_row": max(slice_start_row, running_row_cursor),
            }
        )

    # 跨区块重复列头自愈（如 raw[0] 双「小花」参考后续区块修复为「靓机 / 小花」）
    dup_hdr_notice = _heal_duplicate_headers_across_blocks(combined_raw_sheets)

    # 切片合并清洗前先收集全图出现过的全部「xxx系列」表头（含内嵌系列小表头），确保苹果 Pro/Air/Mini、华为 Mate pad 等多系列表顶栏正确归一为「型号」
    slice_series_headers: set = set()
    for rsh in combined_raw_sheets:
        r_hdrs = rsh.get("headers") or []
        r_roles = _detect_column_roles(r_hdrs)
        m_i = r_roles.get("model_col")
        c_i = r_roles.get("cap_col")
        if m_i is not None and m_i < len(r_hdrs):
            hm = str(r_hdrs[m_i] or "").strip()
            if hm.endswith("系列"):
                slice_series_headers.add(hm)
        if m_i is not None:
            for rr in (rsh.get("rows") or []):
                mv = str(rr[m_i] if m_i < len(rr) else "").strip()
                cv = str(rr[c_i] if (c_i is not None and c_i < len(rr)) else "").strip()
                if mv.endswith("系列") and (cv in {"容量", "内存"} or any("靓机" in str(x) or "充新" in str(x) for x in rr)):
                    slice_series_headers.add(mv)

    for rsh in combined_raw_sheets:
        rsh_is_quote = _is_quotation_sheet(
            rsh.get("headers") or [], rsh.get("rows") or [], quote_title or rsh.get("name", ""), doc_type
        )
        r_rows, r_warns = _clean_quotation_rows(
            rsh["headers"], rsh["rows"], rsh.get("warnings") or [], is_quotation=rsh_is_quote
        )
        rsh["rows"] = r_rows
        rsh["warnings"] = r_warns
        rsh.setdefault("section_header_rows", [])
        rsh["style_preset"] = "quotation" if rsh_is_quote else "general"

    merged_sheet = merge_sheets_into_single_quotation(combined_raw_sheets, quote_title, stem, doc_type=doc_type)
    if is_quote_doc and len(slice_series_headers) >= 2:
        m_hdrs = merged_sheet.get("headers") or []
        m_roles = _detect_column_roles(m_hdrs)
        m_col = m_roles.get("model_col")
        if m_col is not None and m_col < len(m_hdrs) and str(m_hdrs[m_col]).strip().endswith("系列"):
            m_hdrs[m_col] = "型号"
    suggest_split = _should_keep_multi_sheets_separate(combined_raw_sheets, doc_type=doc_type)
    if suggest_split and not is_quote_doc:
        for rsh in combined_raw_sheets:
            if rsh.get("style_preset") == "general":
                _audit_general_table_math(rsh, check_horizontal=True, check_vertical=True, check_balance=True)
    detected_doc_type = "quotation" if is_quote_doc else "general"

    # 按最终合并表行数校准 slice_row_ranges，供前端「仅补核标黄格」精准定位目标切片
    final_total_rows = len(merged_sheet.get("rows") or [])
    if len(slice_results) == 1:
        slice_row_ranges = [{"slice_index": 0, "start_row": 0, "end_row": final_total_rows}]
    elif running_row_cursor > 0 and final_total_rows > 0:
        scale_r = final_total_rows / float(running_row_cursor)
        slice_row_ranges = [
            {
                "slice_index": item["slice_index"],
                "start_row": min(final_total_rows, int(round(item["start_row"] * scale_r))),
                "end_row": min(final_total_rows, int(round(item["end_row"] * scale_r))),
            }
            for item in slice_row_ranges_raw
        ]
    else:
        slice_row_ranges = slice_row_ranges_raw

    last_res = data_slices[-1][1]
    plain_lines = []
    if merged_sheet.get("headers"):
        plain_lines.append(" | ".join(merged_sheet["headers"]))
        plain_lines.append(" | ".join(["---"] * len(merged_sheet["headers"])))
        for r in merged_sheet.get("rows") or []:
            plain_lines.append(" | ".join(r))

    total_hydrogen_fixed = sum(int(sr.get("hydrogen_fixed_count") or 0) for _, sr in data_slices)
    total_dict_precheck = sum(int(sr.get("dict_precheck_fixed_count") or 0) for _, sr in data_slices)
    hydrogen_statuses = [str(sr.get("hydrogen_status") or "") for _, sr in data_slices if sr.get("hydrogen_status")]
    hydrogen_err_details = [str(sr.get("hydrogen_detail") or "").strip() for _, sr in data_slices if sr.get("hydrogen_detail")]

    dual_engines = [str(sr.get("engine") or "").strip() for _, sr in data_slices if "×" in str(sr.get("engine") or "")]
    single_fallback_slices: List[Tuple[int, str]] = []
    for s_pos, sr in enumerate(slice_results, 1):
        if sr.get("empty_non_table_slice"):
            continue
        eng = str(sr.get("engine") or DEFAULT_GEMINI_MODEL).strip()
        if sr.get("single_model_fallback") or (dual_engines and "×" not in eng):
            single_fallback_slices.append((s_pos, eng))

    mode_tag = "报价单模式" if is_quote_doc else "通用表格模式"
    if len(slice_results) == 1:
        rem_final_warns = len(merged_sheet.get("warnings") or [])
        if dual_engines:
            notice_str = (
                f"双模型交叉核验完成（{mode_tag} · 尚余 {rem_final_warns} 处待核对标黄）"
                if rem_final_warns > 0
                else f"双模型交叉核验 100% 一致通过（{mode_tag}）"
            )
        elif single_fallback_slices:
            fb_reason = str(last_res.get("fallback_reason") or "").strip()
            reason_seg = f"（{fb_reason}）" if fb_reason else ""
            notice_str = f"⚠️ 轻量模型波动{reason_seg}，已由 {last_res.get('engine') or DEFAULT_GEMINI_MODEL} 单模型保底完成（{mode_tag} · 未双核验，建议抽查）"
        else:
            notice_str = f"已通过 {last_res.get('engine') or DEFAULT_GEMINI_MODEL} 多模态引擎完成识别（{mode_tag}）"
    else:
        notice_str = (
            f"长图已分 {len(slice_results)} 段高清切片提取并去重合并"
            f"（共 {final_total_rows} 行 · {mode_tag}）"
        )
    if total_dict_precheck > 0:
        notice_str += f" · 字典预消歧 {total_dict_precheck} 处"
    if total_hydrogen_fixed > 0:
        notice_str += f" · Hydrogen 旗舰复核修正 {total_hydrogen_fixed} 处"
    elif "rpd_exhausted" in hydrogen_statuses:
        notice_str += " · Hydrogen 今日免费额度已用完（残余分歧已标黄）"
    elif "timeout" in hydrogen_statuses:
        notice_str += " · Hydrogen 旗舰复核超时（残余分歧已标黄）"
    elif "error" in hydrogen_statuses:
        err_hint = _summarize_judge_error(hydrogen_err_details[0]) if hydrogen_err_details else ""
        suffix = f"：{err_hint}" if err_hint else ""
        notice_str += f" · Hydrogen 旗舰通道暂忙{suffix}（残余分歧已标黄）"
    if len(slice_results) > 1 and single_fallback_slices:
        seg_str = "、".join(f"第{idx}段" for idx, _ in single_fallback_slices)
        mod_str = "/".join(dict.fromkeys(m for _, m in single_fallback_slices))
        notice_str += f" · ⚠️ 其中{seg_str}由 {mod_str} 单模型保底（未双核验，建议抽查）"
    if skipped_empty_slices:
        skip_str = "、".join(f"第{idx}段" for idx in skipped_empty_slices)
        notice_str += f" · 已自动跳过{skip_str}纯非表格页脚"
    header_diff_notes = list(
        dict.fromkeys(
            [str(sr.get("header_diff_notice") or "").strip() for _, sr in data_slices if sr.get("header_diff_notice")]
            + ([dup_hdr_notice] if dup_hdr_notice else [])
        )
    )
    if header_diff_notes:
        notice_str += f" · {header_diff_notes[0]}"

    if dual_engines and single_fallback_slices:
        merged_engine = f"{dual_engines[0]} (+单核保底)"
    elif dual_engines:
        merged_engine = dual_engines[0]
    else:
        merged_engine = str(last_res.get("engine") or DEFAULT_GEMINI_MODEL)

    return {
        "title": quote_title,
        "quote_title": quote_title,
        "document_notes": " | ".join(notes_parts),
        "raw_sheets": combined_raw_sheets,
        "merged_sheet": merged_sheet,
        "sheets": [merged_sheet] if (merge_per_image and not suggest_split) else combined_raw_sheets,
        "plain_text": "\n".join(plain_lines),
        "engine": merged_engine,
        "is_demo": bool(last_res.get("is_demo", False)),
        "detected_doc_type": detected_doc_type,
        "suggest_split_sheets": suggest_split,
        "hydrogen_fixed_count": total_hydrogen_fixed,
        "dict_precheck_fixed_count": total_dict_precheck,
        "single_model_fallback": bool(single_fallback_slices),
        "header_diff_notice": header_diff_notes[0] if header_diff_notes else "",
        "slice_row_ranges": slice_row_ranges,
        "notice": notice_str,
    }


def _parse_model_json(text_out: str) -> Dict[str, Any]:
    """容错解析模型 JSON：自动剥离 Markdown 代码块、外围说明文字与尾随逗号。"""
    raw = (text_out or "").strip()
    if not raw:
        raise ValueError("模型返回空响应")
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        return json.loads(cleaned, strict=False)
    except json.JSONDecodeError:
        pass
    first_brace = cleaned.find("{")
    last_brace = cleaned.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidate = cleaned[first_brace : last_brace + 1]
        repaired = re.sub(r",\s*([}\]])", r"\1", candidate)
        return json.loads(repaired, strict=False)
    repaired = re.sub(r",\s*([}\]])", r"\1", cleaned)
    return json.loads(repaired, strict=False)


def _summarize_judge_error(detail: str) -> str:
    """将第三模型复核失败详情压缩为简短可读中文状态（不含任何密钥）。"""
    s = str(detail or "").strip()
    if not s:
        return ""
    low = s.lower()
    if "今日额度(rpd)" in low or "rpd" in low:
        return "今日额度(RPD)已耗尽"
    if "返回空表格(0行)" in s or "返回空表格" in s:
        return "返回空表格(0行)"
    if "安全策略拦截" in s or "safety" in low or "blocked" in low:
        return "安全策略拦截"
    if "截断" in s or "max_tokens" in low or "incomplete" in low:
        return "输出截断"
    if "503" in low or "502" in low or "504" in low or "500" in low or "high demand" in low or "unavailable" in low:
        return "上游503拥堵"
    if "404" in low or "not found" in low or "not supported" in low or "模型不可用" in s:
        return "模型不可用"
    if "400" in low or "invalid" in low:
        return "参数不兼容"
    if "429" in low or "rpm" in low or "速率限制" in s:
        return "RPM限流"
    if "超时" in s or "timeout" in low or "预算不足" in s or "耗时上限" in s:
        return "复核超时"
    if "解析异常" in s or "json" in low:
        return "返回结构异常"
    if "返回空文本" in s:
        return "返回空文本"
    return s[:28]


def _summarize_ocr_error_tag(detail: str) -> str:
    """将主提取模型波动/失败详情压缩为简短中文状态（供重试与报错透传）。"""
    tag = _summarize_judge_error(detail)
    return "响应超时" if tag == "复核超时" else tag


def _diagnose_empty_interactions_response(raw_json: Dict[str, Any]) -> str:
    """分析 Interactions API 返回空文本的真实原因，区分安全拦截、输出截断与普通空响应。"""
    if not isinstance(raw_json, dict):
        return "返回空文本"
    parts: List[str] = []
    for k in ("status", "finish_reason", "block_reason", "error"):
        val = raw_json.get(k)
        if val:
            parts.append(str(val))
    for step in (raw_json.get("steps") or []):
        if isinstance(step, dict):
            for k in ("status", "finish_reason", "block_reason", "error"):
                if step.get(k):
                    parts.append(str(step.get(k)))
    for out in (raw_json.get("outputs") or []):
        if isinstance(out, dict):
            for k in ("status", "finish_reason", "block_reason", "error"):
                if out.get(k):
                    parts.append(str(out.get(k)))
    for cand in (raw_json.get("candidates") or []):
        if isinstance(cand, dict):
            for k in ("finishReason", "finish_reason", "blockReason"):
                if cand.get(k):
                    parts.append(str(cand.get(k)))
    joined = " ".join(parts).lower()
    if any(tok in joined for tok in ("safety", "blocked", "prohibited", "policy", "recitation")):
        return "安全策略拦截"
    if any(tok in joined for tok in ("max_tokens", "max_output", "incomplete", "length")):
        return "输出超长被截断"
    return "返回空文本"


def _sheets_have_rows(parsed_obj: Any) -> bool:
    if not isinstance(parsed_obj, dict):
        return False
    sheets_val = parsed_obj.get("sheets")
    return isinstance(sheets_val, list) and any(
        isinstance(s, dict) and isinstance(s.get("rows"), list) and len(s["rows"]) > 0
        for s in sheets_val
    )


def _is_clean_empty_table_err(err: str) -> bool:
    return "返回空表格(0行)" in str(err or "")


def _is_model_unavailable_err(err: str) -> bool:
    low = str(err or "").lower()
    return any(tok in low for tok in ("http 404", "not found", "not supported", "unknown model", "不可用 (http 404)"))


def _norm_compare_token(val: str) -> str:
    """宽松比对键：忽略空格、大小写、全半角括号与连接符/斜杠，并将数字后的中文单位「英寸」归一为「寸」、年份「年」归一为「款」（如 12.1英寸 <-> 12.1寸、2026年 <-> 2026款）。"""
    s = str(val or "").strip().lower()
    s = s.replace("（", "(").replace("）", ")").replace("＋", "+").replace("／", "/")
    s = re.sub(r"(\d(?:\.\d+)?)\s*英寸", r"\1寸", s)
    s = re.sub(r"(?<!\d)((?:20)?\d{2})\s*年", r"\1款", s)
    return re.sub(r"[\s\-_/·]+", "", s)


def _norm_cap_compare(val: str) -> str:
    """容量核验比对键：忽略空格/大小写及 256 vs 256G/GB、1T vs 1TB 写法差异，但严格区分 16+512 vs 16+1TB、8+128 vs 8+256。"""
    s = _norm_cap_str(val)
    s = s.replace("（", "(").replace("）", ")").replace("＋", "+").replace("／", "/")
    # 统一内部 tb/gb 别名（如 16+1tb尊享版 -> 16+1t尊享版，12+256gb -> 12+256）
    s = re.sub(r"(\d+(?:\.\d+)?)tb", r"\1t", s)
    s = re.sub(r"(\d+)gb?", r"\1", s)
    return re.sub(r"[\s\-_]+", "", s)


def _norm_price_token(val: str) -> str:
    raw = str(val or "").strip()
    if _is_empty_or_placeholder(raw):
        return ""
    cleaned = re.sub(r"[¥￥$€£,\s]", "", raw)
    return "" if _is_empty_or_placeholder(cleaned) else cleaned


_API_REJECTS_GEN_CONFIG = False
_API_MAX_RESOLUTION = "ultra_high"


def _redact_keys(text: str, api_keys: List[str]) -> str:
    out = str(text or "")
    for k in api_keys:
        if k:
            out = out.replace(k, "***")
    return out


def _call_single_gemini_model(
    model_name: str,
    instruction: str,
    b64_data: str,
    mime_type: str,
    headers: Dict[str, str],
    api_key: str,
    req_timeout: int,
    target_resolution: str = "ultra_high",
    deadline: Optional[float] = None,
    api_keys: Optional[List[str]] = None,
    response_schema: Optional[Dict[str, Any]] = None,
    temperature: float = 0.0,
    allow_empty_sheets: bool = False,
) -> Tuple[Optional[Dict[str, Any]], str, bool]:
    """
    调用单个 Gemini 模型（默认 temperature=0.0，破死循环重试时支持微调温度与分辨率；
    支持多 Key 自动轮换、5xx 瞬时拥堵换 Key、400 参数能力缓存与 RPM/RPD 精准区分）。
    严格受 deadline 墙钟预算约束，杜绝超时撞穿 Vercel 60s 导致 Cloudflare 520。
    返回 (parsed_dict_or_None, error_msg, is_fatal_auth_or_4xx)。
    """
    global _API_REJECTS_GEN_CONFIG, _API_MAX_RESOLUTION

    key_pool = [k for k in (api_keys or ([api_key] if api_key else [])) if k]
    if not key_pool:
        return None, "未配置 GEMINI_API_KEY，请检查环境变量。", True
    ordered_keys = _pick_ordered_keys(key_pool, model_name)

    def _effective_timeout() -> Optional[Tuple[float, float]]:
        if deadline is None:
            return (6.0, float(max(5, req_timeout)))
        rem = deadline - time.monotonic()
        if rem < 4.0:
            return None
        read_t = min(float(max(5, req_timeout)), rem)
        return (min(6.0, max(2.0, read_t * 0.4)), read_t)

    last_err = ""
    all_auth_failed = True

    for key_idx, active_key in enumerate(ordered_keys):
        req_headers = dict(headers)
        req_headers["x-goog-api-key"] = active_key

        eff_res = _API_MAX_RESOLUTION if target_resolution == "ultra_high" else target_resolution
        image_block: Dict[str, Any] = {
            "type": "image",
            "data": b64_data,
            "mime_type": mime_type,
        }
        if eff_res:
            image_block["resolution"] = eff_res

        payload: Dict[str, Any] = {
            "model": model_name,
            "store": False,
            "input": [
                {"type": "text", "text": instruction},
                image_block,
            ],
            "response_format": {
                "type": "text",
                "mime_type": "application/json",
                "schema": response_schema or TABLE_EXTRACTION_SCHEMA,
            },
        }
        if not _API_REJECTS_GEN_CONFIG:
            payload["generation_config"] = {"temperature": float(temperature)}

        try:
            t_pair = _effective_timeout()
            if t_pair is None:
                return None, last_err or f"Gemini 模型 {model_name} 接近单次安全耗时上限", False
            resp = _gemini_http_post(
                GEMINI_INTERACTIONS_URL,
                json=payload,
                headers=req_headers,
                timeout=t_pair,
            )
            # 兼容不接受 generation_config 或 resolution 的端点，按需降级重试并缓存能力避免重复 400 往返
            for _ in range(3):
                if resp.status_code != 400:
                    break
                err_low = resp.text.lower()
                retried = False
                if ("generation_config" in err_low or "temperature" in err_low) and "generation_config" in payload:
                    _API_REJECTS_GEN_CONFIG = True
                    payload.pop("generation_config", None)
                    retried = True
                elif "resolution" in err_low:
                    if image_block.get("resolution") == "ultra_high":
                        _API_MAX_RESOLUTION = "high"
                        image_block["resolution"] = "high"
                        retried = True
                    elif "resolution" in image_block:
                        _API_MAX_RESOLUTION = ""
                        image_block.pop("resolution", None)
                        retried = True
                if not retried:
                    break
                t_pair = _effective_timeout()
                if t_pair is None:
                    return None, last_err or f"Gemini 模型 {model_name} 接近单次安全耗时上限", False
                resp = _gemini_http_post(GEMINI_INTERACTIONS_URL, json=payload, headers=req_headers, timeout=t_pair)
        except requests.RequestException as exc:
            all_auth_failed = False
            last_err = f"连接 Gemini 模型 {model_name} 超时或网络异常({type(exc).__name__})"
            continue

        if resp.status_code in (401, 403):
            last_err = "GEMINI_API_KEY 鉴权失败，请检查 Vercel 或 .env 中的密钥配置是否正确。"
            if key_idx < len(ordered_keys) - 1:
                _mark_key_cooldown(active_key, model_name, 3600.0)
                continue
            return None, last_err, all_auth_failed

        all_auth_failed = False

        if resp.status_code == 429:
            limit_kind = _classify_429_reason(resp.text)
            if limit_kind == "rpd":
                _mark_key_cooldown(active_key, model_name, 900.0)
                last_err = (
                    f"Google 免费 API 今日额度(RPD)已耗尽（模型 {model_name}），"
                    "每日北京时间 16:00 自动重置；或在 Vercel 配置 GEMINI_API_KEYS 添加备用 Key 轮换。"
                )
            else:
                _mark_key_cooldown(active_key, model_name, 25.0)
                last_err = f"Google API 触发每分钟速率限制(RPM 429，模型 {model_name})"
            # 若还有其它备用 Key 且剩余预算充足，立即无感切换下一把 Key！
            if key_idx < len(ordered_keys) - 1 and (deadline is None or (deadline - time.monotonic()) >= 8.0):
                continue
            return None, last_err, False

        if resp.status_code in (500, 502, 503, 504):
            err_preview = _redact_keys(resp.text[:240], key_pool)
            _mark_key_cooldown(active_key, model_name, 12.0)
            last_err = f"Gemini 模型 {model_name} 上游拥堵 (HTTP {resp.status_code})：{err_preview}"
            # 存在健康备用 Key 且预算充足时，立即换 Key 重试 1 次避免整轮白费
            if key_idx < len(ordered_keys) - 1 and (deadline is None or (deadline - time.monotonic()) >= 10.0):
                continue
            return None, last_err, False

        if resp.status_code == 404 or any(
            tok in resp.text.lower() for tok in ("not found", "not supported", "unknown model")
        ):
            err_preview = _redact_keys(resp.text[:200], key_pool)
            for k_item in key_pool:
                _mark_key_cooldown(k_item, model_name, 3600.0)
            return None, f"Gemini 模型 {model_name} 不可用 (HTTP {resp.status_code})：{err_preview}", False

        if resp.status_code != 200:
            err_preview = _redact_keys(resp.text[:240], key_pool)
            return None, f"Gemini 视觉识别接口返回异常 (HTTP {resp.status_code})：{err_preview}", True

        try:
            raw_json = resp.json()
            text_out = _extract_text_from_interactions_response(raw_json).strip()
            if not text_out:
                diag = _diagnose_empty_interactions_response(raw_json)
                return None, f"Gemini 模型 {model_name} {diag}", False
            try:
                candidate_parsed = _parse_model_json(text_out)
            except json.JSONDecodeError:
                cleaned_out = re.sub(r"^```(?:json)?\s*|\s*```$", "", text_out, flags=re.IGNORECASE | re.DOTALL).strip()
                if cleaned_out.startswith("{") and not cleaned_out.endswith("}"):
                    return None, f"Gemini 模型 {model_name} JSON输出截断", False
                return None, f"Gemini 模型 {model_name} 返回结构解析异常(JSONDecodeError)", False
            if response_schema is not None:
                return candidate_parsed, "", False
            if not _sheets_have_rows(candidate_parsed):
                if allow_empty_sheets and isinstance(candidate_parsed, dict):
                    return candidate_parsed, "", False
                return None, f"Gemini 模型 {model_name} 返回空表格(0行)", False
            return candidate_parsed, "", False
        except Exception as exc:
            return None, f"Gemini 模型 {model_name} 返回结构解析异常({type(exc).__name__})", False

    return None, last_err or f"Gemini 模型 {model_name} 暂时不可用", False


def _extract_code_tokens(val: str) -> List[str]:
    """提取单元格内的独立入网小型号词元（如 'ABR-AL60 ABR-AL90' -> ['abral60', 'abral90']）。"""
    raw = str(val or "").strip()
    if not raw:
        return []
    parts = re.split(r"[\s/、,;，]+", raw)
    tokens: List[str] = []
    for p in parts:
        clean = re.sub(r"[^A-Za-z0-9]", "", p).lower()
        if len(clean) >= 4 and re.search(r"[a-z]", clean) and re.search(r"\d", clean):
            tokens.append(clean)
    return tokens


def _is_same_family_code_superset(big_raw: str, small_raw: str) -> bool:
    """
    判断一方是否完整保留了无横线合并格内的全部同族多码（如 'BAL-AL00 BAL-AL80' / 'ABR-AL60 ABR-AL90'），
    而另一方误将其拆成了单个子码（如 'BAL-AL00' / 'ABR-AL60'）。
    仅当大集合含 >=2 个同族网码、且小集合是其非空真子集时返回 True，绝不放过异族错码（如 A2896 vs A2892）。
    """
    big_toks = _extract_code_tokens(big_raw)
    small_toks = _extract_code_tokens(small_raw)
    big_set = set(big_toks)
    small_set = set(small_toks)
    if len(big_set) < 2 or not small_set or not (small_set < big_set):
        return False
    # 校验大集合内所有原始子码属于同一网码族（如 bal / abr / jad / hbn / mro / lya）
    raw_parts = [p for p in re.split(r"[\s/、,;，]+", str(big_raw or "").strip()) if re.search(r"[A-Za-z]", p) and re.search(r"\d", p)]
    fams = {_code_family_key(p) for p in raw_parts} - {""}
    return len(fams) == 1


_RAM_ROM_PAIR_RE = re.compile(
    r"\d{1,2}\s*[+＋]\s*(?:(?:32|64|128|256|512|1024)(?:g(?:b)?)?|1t(?:b)?|2t(?:b)?)(?![0-9A-Za-z])",
    re.I,
)


def _split_glued_capacity_segments(val: str) -> Optional[List[str]]:
    """
    将误把上下多行容量粘进同一格的文本按原序拆回独立单容量条目（仅当包含 >=2 组 RAM+ROM 规格时触发）：
    - 前置版本标签型：如 `典藏版 12+512 素皮版 12+1TB` -> `['典藏版 12+512', '素皮版 12+1TB']`
    - 后置版本标签 / 纯容量型：如 `12+512 12+512 先锋版` -> `['12+512', '12+512 先锋版']`、`8+256 8+512` -> `['8+256', '8+512']`
    - 若首尾同时存在难以归属的多余文本，返回 None 交由标黄/Hydrogen 复核，绝不猜测。
    """
    s = re.sub(r"\s+", " ", str(val or "")).strip()
    if not s:
        return None
    matches = list(_RAM_ROM_PAIR_RE.finditer(s))
    if len(matches) < 2:
        return None

    prefix = s[: matches[0].start()].strip(" /、,;，|")
    suffix = s[matches[-1].end() :].strip(" /、,;，|")
    raw_segs: List[str] = []

    if prefix and not suffix:
        # 前置版本标签型：每条以 RAM+ROM 结尾（如 `典藏版 12+512` / `素皮版 12+1TB`）
        prev_end = 0
        for m in matches:
            raw_segs.append(s[prev_end : m.end()])
            prev_end = m.end()
    elif not prefix:
        # 后置版本标签 / 纯容量型：每条以 RAM+ROM 开头（如 `12+512` / `12+512 先锋版`）
        for idx, m in enumerate(matches):
            next_start = matches[idx + 1].start() if idx + 1 < len(matches) else len(s)
            raw_segs.append(s[m.start() : next_start])
    else:
        return None

    cleaned = [re.sub(r"\s+", " ", seg).strip(" /、,;，|") for seg in raw_segs]
    if len(cleaned) != len(matches):
        return None
    if any(not seg or len(list(_RAM_ROM_PAIR_RE.finditer(seg))) != 1 for seg in cleaned):
        return None
    return cleaned


def _repair_glued_capacity_in_sheet(
    sheet: Dict[str, Any],
    flag_unresolved: bool = True,
) -> Tuple[List[int], int]:
    """
    零成本精准拆回连续 N 行同款粘连容量 + 无法 1:1 对应时标黄交 Hydrogen 看图复核：
    - 仅作用于报价单中「容量列单格包含 >=2 组 RAM+ROM 规格」的明确异常格，正常单容量格 100% 不碰；
    - 连续 N 行（同机型、同网码、同前置版本列）均粘成同一串且可无歧义拆出恰好 N 段时，按原顺序直接拆回各行并清除粘连/重复告警；
    - 行数与段数不匹配或首尾歧义时，保持原值不瞎猜，并按 flag_unresolved 打上标黄提示以触发 Hydrogen 看图复核。
    返回 (repaired_row_indices, flagged_count)。
    """
    if sheet.get("style_preset") == "general":
        return [], 0
    headers: List[str] = sheet.get("headers") or []
    rows: List[List[str]] = sheet.get("rows") or []
    if not headers or not rows:
        return [], 0

    roles = _detect_column_roles(headers)
    model_col = roles.get("model_col")
    cap_col = roles.get("cap_col")
    code_col = roles.get("code_col")
    meta_cols_list: List[int] = roles.get("meta_cols") or []
    if model_col is None or cap_col is None:
        return [], 0

    sec_set = {int(x) for x in (sheet.get("section_header_rows") or [])}
    warnings: List[Dict[str, Any]] = list(sheet.get("warnings") or [])
    warn_pos = {(int(w.get("row", -1)), int(w.get("col", -1))) for w in warnings}

    def _row_group_key(ri: int) -> Tuple[str, ...]:
        r = rows[ri]
        m_val = _norm_compare_token(r[model_col] if model_col < len(r) else "")
        cd_val = _norm_compare_token(r[code_col] if (code_col is not None and code_col < len(r)) else "")
        metas = tuple(_norm_compare_token(r[mc] if mc < len(r) else "") for mc in meta_cols_list)
        cap_norm = re.sub(r"\s+", " ", str(r[cap_col] if cap_col < len(r) else "")).strip().lower()
        return (m_val, cd_val, cap_norm) + metas

    repaired_rows: List[int] = []
    repaired_set: set = set()
    flagged_count = 0
    i = 0
    n_rows = len(rows)

    while i < n_rows:
        if i in sec_set or cap_col >= len(rows[i]):
            i += 1
            continue
        raw_cap = str(rows[i][cap_col] or "").strip()
        if len(list(_RAM_ROM_PAIR_RE.finditer(raw_cap))) < 2:
            i += 1
            continue

        g_key = _row_group_key(i)
        j = i + 1
        while j < n_rows and j not in sec_set and cap_col < len(rows[j]) and _row_group_key(j) == g_key:
            j += 1

        run_len = j - i
        segs = _split_glued_capacity_segments(raw_cap)
        if segs is not None and len(segs) == run_len and run_len >= 2:
            for k, seg in enumerate(segs):
                r_idx = i + k
                rows[r_idx][cap_col] = seg
                repaired_rows.append(r_idx)
                repaired_set.add(r_idx)
        elif flag_unresolved:
            for r_idx in range(i, j):
                if (r_idx, cap_col) not in warn_pos:
                    warn_pos.add((r_idx, cap_col))
                    warnings.append(
                        {
                            "row": r_idx,
                            "col": cap_col,
                            "reason": f"疑似多行容量粘连（原识别：{raw_cap}），请对照原图核对单行容量",
                        }
                    )
                    flagged_count += 1
        i = j

    if repaired_set:
        warnings = [
            w
            for w in warnings
            if not (
                int(w.get("row", -1)) in repaired_set
                and int(w.get("col", -1)) == cap_col
                and any(k in str(w.get("reason") or "") for k in ("容量粘连", "重复容量"))
            )
        ]

    sheet["warnings"] = warnings
    return repaired_rows, flagged_count


def _is_glued_multi_cap_vs_clean(glued_val: str, clean_val: str) -> bool:
    """
    识别副模型误把上下两行容量粘成一串的典型幻觉（如 `典藏版 12+512 素皮版 12+1TB` vs 干净的 `典藏版 12+512`，
    或 `12+512 12+512 先锋版` vs 干净的 `12+512`）：
    仅当一方包含 >=2 组 RAM+ROM 容量对、另一方恰好是 1 组 RAM+ROM 且完整作为前者子串出现时返回 True。
    """
    g_matches = list(_RAM_ROM_PAIR_RE.finditer(str(glued_val or "")))
    c_matches = list(_RAM_ROM_PAIR_RE.finditer(str(clean_val or "")))
    if len(g_matches) < 2 or len(c_matches) != 1:
        return False
    g_norm = _norm_cap_compare(glued_val)
    c_norm = _norm_cap_compare(clean_val)
    return bool(c_norm and g_norm and c_norm in g_norm and len(g_norm) > len(c_norm))


def _norm_general_cell(val: str) -> Tuple[str, bool]:
    """
    通用表格单元格标准化比对键，返回 (normalized_key, is_numeric_like)：
    - 数值/金额/百分比：剥离货币符号与千分位逗号，并去掉无意义的末尾 .00（如 ¥1,200.00 <-> 1200），确保真实数字差异 100% 检出；
    - 文本/日期/编号：统一全半角括号与常见标点、忽略多余空格与大小写、数字后「英寸」归一为「寸」。
    """
    raw = str(val or "").strip()
    if _is_empty_or_placeholder(raw):
        return "", False
    # 数值/金额/百分比判定（原生支持会计负数括号 (1,234.56) 与多币种前缀 US$/HK$/RMB）
    is_pct = raw.endswith("%")
    fin_num = _parse_financial_number(raw[:-1] if is_pct else raw)
    if fin_num is not None:
        if fin_num == int(fin_num):
            norm_n = str(int(fin_num))
        else:
            norm_n = f"{fin_num:.8f}".rstrip("0").rstrip(".")
        return (f"{norm_n}%" if is_pct else norm_n), True
    s = raw.lower()
    s = (
        s.replace("（", "(").replace("）", ")").replace("＋", "+").replace("／", "/")
        .replace("，", ",").replace("。", ".").replace("：", ":").replace("；", ";")
        .replace("、", ",").replace("—", "-").replace("－", "-")
    )
    s = re.sub(r"(\d(?:\.\d+)?)\s*英寸", r"\1寸", s)
    s = re.sub(r"\s+", "", s)
    return s, False


def _general_cells_substantively_equal(v1: str, v2: str) -> bool:
    """判断通用表格两个单元格是否实质一致（数字严格比对；长段纯说明忽略极细微标点差异但仍严查数字）。"""
    n1, is_num1 = _norm_general_cell(v1)
    n2, is_num2 = _norm_general_cell(v2)
    if n1 == n2:
        return True
    if not n1 or not n2:
        return False
    if is_num1 or is_num2:
        return False
    # 剥离外围纯标点后一致（如末尾句号/冒号微差）
    p1 = re.sub(r"[,.;:()\[\]\"'`·\-_/]+", "", n1)
    p2 = re.sub(r"[,.;:()\[\]\"'`·\-_/]+", "", n2)
    if p1 and p1 == p2:
        return True
    # 长段纯说明文本（>30 字）：仅当提取出的全部数字序列完全一致且字符相似度 >= 0.88 时视作无害断句/标点微差
    if max(len(n1), len(n2)) > 30:
        if re.findall(r"\d+(?:\.\d+)?", n1) == re.findall(r"\d+(?:\.\d+)?", n2):
            import difflib
            if difflib.SequenceMatcher(None, n1, n2).ratio() >= 0.88:
                return True
    return False


def _cross_verify_general_sheets(
    primary_sheets: List[Dict[str, Any]],
    secondary_sheets: List[Dict[str, Any]],
    primary_model: str,
    secondary_model: str,
) -> int:
    """
    通用多场景表格（财务报表/流水账/工程单/提料清单/B2B产品报价单/发票等）全列逐格双模型交叉核验：
    - 要求同列数且副模型行数覆盖 >= 80%（避免截断副模型误伤）；
    - 在局部窗口内按整行细胞重合度对齐主副模型行；
    - 对对齐行的每一列做标准化比对，凡数值/金额/日期/关键文本存在实质分歧一律置空 '' 并标黄提示双方读数。
    """
    if not primary_sheets or not secondary_sheets:
        return 0
    conflict_count = 0
    used_sec_sheets: set = set()

    for p_idx, psh in enumerate(primary_sheets):
        p_hdrs = psh.get("headers") or []
        p_rows = psh.get("rows") or []
        if not p_hdrs or not p_rows:
            continue
        ncols = len(p_hdrs)

        # 优先按同下标匹配列数一致的副表，否则找首个未用且同列数的副表
        matched_ssh = None
        if p_idx < len(secondary_sheets) and p_idx not in used_sec_sheets and len(secondary_sheets[p_idx].get("headers") or []) == ncols:
            matched_ssh = secondary_sheets[p_idx]
            used_sec_sheets.add(p_idx)
        else:
            for s_i, cand in enumerate(secondary_sheets):
                if s_i not in used_sec_sheets and len(cand.get("headers") or []) == ncols:
                    matched_ssh = cand
                    used_sec_sheets.add(s_i)
                    break
        if matched_ssh is None:
            continue

        s_rows = matched_ssh.get("rows") or []
        if len(s_rows) < max(1, int(len(p_rows) * 0.80)):
            continue

        p_warns = psh.setdefault("warnings", [])
        existing_warn_pos = {(int(w.get("row", -1)), int(w.get("col", -1))) for w in p_warns}
        used_s_rows: set = set()
        same_len = len(p_rows) == len(s_rows)

        for r_i, p_row in enumerate(p_rows):
            lo = max(0, r_i - 4)
            hi = min(len(s_rows), r_i + 5)
            best_si: Optional[int] = None
            best_score = -1.0

            p_nonempty = [ci for ci in range(ncols) if ci < len(p_row) and not _is_empty_or_placeholder(str(p_row[ci] or ""))]
            denom = max(1, len(p_nonempty))

            for si in range(lo, hi):
                if si in used_s_rows:
                    continue
                s_row = s_rows[si]
                s_nonempty = [ci for ci in range(ncols) if ci < len(s_row) and not _is_empty_or_placeholder(str(s_row[ci] or ""))]
                row_denom = max(denom, len(s_nonempty), 1)
                eq_cnt = 0
                for ci in range(ncols):
                    pv = str(p_row[ci] if ci < len(p_row) else "").strip()
                    sv = str(s_row[ci] if ci < len(s_row) else "").strip()
                    if _is_empty_or_placeholder(pv) and _is_empty_or_placeholder(sv):
                        continue
                    if _general_cells_substantively_equal(pv, sv):
                        eq_cnt += 1
                ratio = eq_cnt / row_denom
                dist = abs(si - r_i)
                min_req = 0.50 if (same_len and dist == 0) else 0.60
                if ratio >= min_req:
                    sc = ratio * 100.0 - dist * 2.5
                    if sc > best_score:
                        best_score = sc
                        best_si = si

            if best_si is None:
                continue
            used_s_rows.add(best_si)
            s_row = s_rows[best_si]

            for ci in range(ncols):
                pv = str(p_row[ci] if ci < len(p_row) else "").strip()
                sv = str(s_row[ci] if ci < len(s_row) else "").strip()
                if _is_empty_or_placeholder(pv) and _is_empty_or_placeholder(sv):
                    # 双模型均为空或无意义占位符：免标黄免复核；一空一符号时直接留空 ''，双方均读出符号时忠实保留原样
                    if (not pv or not sv) and ci < len(p_row):
                        p_row[ci] = ""
                    continue
                if not _general_cells_substantively_equal(pv, sv):
                    if ci < len(p_row):
                        p_row[ci] = ""
                    if (r_i, ci) not in existing_warn_pos:
                        existing_warn_pos.add((r_i, ci))
                        col_label = str(p_hdrs[ci] or f"列{ci + 1}").strip()
                        p_warns.append(
                            {
                                "row": r_i,
                                "col": ci,
                                "reason": f"双模型「{col_label}」分歧（{primary_model}: {pv or '空'} / {secondary_model}: {sv or '空'}），已留空请对照原图确认",
                            }
                        )
                        conflict_count += 1

    return conflict_count


def _cross_verify_dual_sheets(
    primary_sheets: List[Dict[str, Any]],
    secondary_sheets: List[Dict[str, Any]],
    primary_model: str,
    secondary_model: str,
    is_quotation: bool = True,
) -> int:
    """
    双模型逐行逐格交叉核验（「宁愿留空也不瞎填」核心）：
    - 通用表格（is_quotation=False）：按全列逐格比对全部数值/金额/日期/关键文本列，任何实质分歧置空标黄；
    - 3C 报价单（is_quotation=True）：按价格签名与局部行序精准对齐，忽略纯空格/大小写/单位别名微差，
      凡「型号 / 网络型号 / 容量 / 价格」出现实质分歧一律置空 '' 并写入明确分歧告警。
    返回共拦截并留空的实质分歧单元格数。
    """
    if not is_quotation:
        return _cross_verify_general_sheets(primary_sheets, secondary_sheets, primary_model, secondary_model)
    # 收集副模型全部有效数据行（带各自列角色）
    sec_entries: List[Dict[str, Any]] = []
    for ssh in secondary_sheets:
        s_hdrs = ssh.get("headers") or []
        s_roles = _detect_column_roles(s_hdrs)
        s_m_col = s_roles.get("model_col")
        s_cd_col = s_roles.get("code_col")
        s_cap_col = s_roles.get("cap_col")
        s_p_cols: List[int] = s_roles.get("price_cols") or []
        for s_row in (ssh.get("rows") or []):
            s_prices = tuple(
                _norm_price_token(s_row[c])
                for c in s_p_cols
                if c < len(s_row) and _norm_price_token(s_row[c])
            )
            sec_entries.append(
                {
                    "row": s_row,
                    "roles": s_roles,
                    "model": str(s_row[s_m_col]).strip() if (s_m_col is not None and s_m_col < len(s_row)) else "",
                    "code": str(s_row[s_cd_col]).strip() if (s_cd_col is not None and s_cd_col < len(s_row)) else "",
                    "cap": str(s_row[s_cap_col]).strip() if (s_cap_col is not None and s_cap_col < len(s_row)) else "",
                    "prices": s_prices,
                    "price_list": [_norm_price_token(s_row[c]) if c < len(s_row) else "" for c in s_p_cols],
                    "price_raw_list": [str(s_row[c]).strip() if c < len(s_row) else "" for c in s_p_cols],
                }
            )

    total_primary_rows = sum(len(sh.get("rows") or []) for sh in primary_sheets)
    if total_primary_rows == 0 or len(sec_entries) < max(1, int(total_primary_rows * 0.55)):
        # 若副模型疑似截断或漏大半内容，跳过交叉留空以免误伤完整主模型结果
        return 0

    used_sec: set = set()
    conflict_count = 0
    global_p_idx = 0

    for psh in primary_sheets:
        p_hdrs = psh.get("headers") or []
        p_roles = _detect_column_roles(p_hdrs)
        p_m_col = p_roles.get("model_col")
        p_cd_col = p_roles.get("code_col")
        p_cap_col = p_roles.get("cap_col")
        p_p_cols: List[int] = p_roles.get("price_cols") or []
        p_rows = psh.get("rows") or []
        p_warns = psh.setdefault("warnings", [])
        existing_warn_pos = {(int(w.get("row", -1)), int(w.get("col", -1))) for w in p_warns}

        for r_i, p_row in enumerate(p_rows):
            cur_g_idx = global_p_idx
            global_p_idx += 1

            p_m = str(p_row[p_m_col]).strip() if (p_m_col is not None and p_m_col < len(p_row)) else ""
            p_cd = str(p_row[p_cd_col]).strip() if (p_cd_col is not None and p_cd_col < len(p_row)) else ""
            p_cap = str(p_row[p_cap_col]).strip() if (p_cap_col is not None and p_cap_col < len(p_row)) else ""
            p_prices = tuple(
                _norm_price_token(p_row[c])
                for c in p_p_cols
                if c < len(p_row) and _norm_price_token(p_row[c])
            )
            p_price_list = [_norm_price_token(p_row[c]) if c < len(p_row) else "" for c in p_p_cols]

            # 在局部窗口内寻找最匹配的副模型行（优先价格序列完全一致，其次同网码/同机型+同容量）
            lo = max(0, cur_g_idx - 8)
            hi = min(len(sec_entries), cur_g_idx + 9)
            best_s_idx: Optional[int] = None
            best_score = -1

            p_m_norm = _norm_compare_token(p_m)
            p_cd_norm = _norm_compare_token(p_cd)
            p_cap_norm = _norm_cap_str(p_cap)

            for s_idx in range(lo, hi):
                if s_idx in used_sec:
                    continue
                se = sec_entries[s_idx]
                dist = abs(s_idx - cur_g_idx)
                score = 0
                if len(p_prices) >= 3 and se["prices"] == p_prices:
                    score += 100
                elif len(p_prices) >= 2 and se["prices"] == p_prices and dist <= 4:
                    score += 80
                elif len(p_price_list) >= 3 and len(se["price_list"]) == len(p_price_list):
                    same_p = sum(1 for a, b in zip(p_price_list, se["price_list"]) if a and a == b)
                    if same_p >= len(p_price_list) - 1 and dist <= 3:
                        score += 60

                se_cd_norm = _norm_compare_token(se["code"])
                se_m_norm = _norm_compare_token(se["model"])
                if p_cd_norm and (
                    se_cd_norm == p_cd_norm
                    or (p_m_norm and (se["roles"].get("model_col") is None or not se_m_norm) and p_cd_norm in se_cd_norm and p_m_norm in se_cd_norm)
                    or (se_m_norm and (p_m_col is None or not p_m_norm) and se_cd_norm and se_cd_norm in p_cd_norm and se_m_norm in p_cd_norm)
                ):
                    score += 20
                if p_m_norm and se_m_norm == p_m_norm:
                    score += 15
                if p_cap_norm and _norm_cap_str(se["cap"]) == p_cap_norm:
                    score += 15

                if score >= 80:
                    adj_score = score * 10 - dist
                    if adj_score > best_score:
                        best_score = adj_score
                        best_s_idx = s_idx

            if best_s_idx is None:
                continue
            used_sec.add(best_s_idx)
            se = sec_entries[best_s_idx]

            def _flag_conflict(col_i: int, label: str, v_primary: str, v_secondary: str) -> None:
                nonlocal conflict_count
                if col_i < len(p_row):
                    p_row[col_i] = ""
                if (r_i, col_i) not in existing_warn_pos:
                    existing_warn_pos.add((r_i, col_i))
                    p_warns.append(
                        {
                            "row": r_i,
                            "col": col_i,
                            "reason": f"双模型{label}分歧（{primary_model}: {v_primary or '空'} / {secondary_model}: {v_secondary or '空'}），已留空请对照原图确认",
                        }
                    )
                    conflict_count += 1

            # 1) 核验「型号」
            if p_m_col is not None and se["roles"].get("model_col") is not None:
                s_m = se["model"]
                if _is_empty_or_placeholder(p_m) and _is_empty_or_placeholder(s_m):
                    if (not p_m or not s_m) and p_m_col < len(p_row):
                        p_row[p_m_col] = ""
                elif (p_m or s_m) and _norm_compare_token(p_m) != _norm_compare_token(s_m):
                    p_is_ph = bool(p_m) and _is_series_or_header_model(p_m)
                    s_is_ph = bool(s_m) and _is_series_or_header_model(s_m)
                    if s_is_ph and p_m and not p_is_ph:
                        # 副模型误将「A系列/W系列/C系列」分组表头填入型号列，采信主模型真实机型名，不误伤留空
                        pass
                    elif p_is_ph and s_m and not s_is_ph:
                        # 主模型误填「xxx系列」占位而副模型读出真实机型名，自动采纳真实机型名
                        if p_m_col < len(p_row):
                            p_row[p_m_col] = s_m
                    else:
                        # 实质型号分歧（如 14 PRO MAX vs 14 PRO、A80 vs A90 5G），一律留空并给出双候选供 1 秒核对
                        _flag_conflict(p_m_col, "型号", p_m, s_m)

            # 2) 核验「网络型号 / 具体型号 / 小型号」
            if p_cd_col is not None and se["roles"].get("code_col") is not None:
                s_cd = se["code"]
                if _is_empty_or_placeholder(p_cd) and _is_empty_or_placeholder(s_cd):
                    if (not p_cd or not s_cd) and p_cd_col < len(p_row):
                        p_row[p_cd_col] = ""
                elif (p_cd or s_cd) and _norm_compare_token(p_cd) != _norm_compare_token(s_cd):
                    same_model_ok = (p_m_col is None) or (_norm_compare_token(p_m) == _norm_compare_token(se["model"]))
                    # 兼容一方把「型号 + 小型号」折叠成 9 列单格而另一方正常分成 10 列两格的情况（实质完全一致，不误判分歧）
                    p_norm_cd = _norm_compare_token(p_cd)
                    s_norm_cd = _norm_compare_token(s_cd)
                    p_norm_m = _norm_compare_token(p_m)
                    s_norm_m = _norm_compare_token(se["model"])
                    sec_collapsed_match = (
                        bool(p_norm_m)
                        and bool(p_norm_cd)
                        and (se["roles"].get("model_col") is None or not s_norm_m)
                        and (s_norm_cd == p_norm_m + p_norm_cd or (p_norm_m in s_norm_cd and p_norm_cd in s_norm_cd))
                    )
                    pri_collapsed_match = (
                        bool(s_norm_m)
                        and bool(s_norm_cd)
                        and (p_m_col is None or not p_norm_m)
                        and (p_norm_cd == s_norm_m + s_norm_cd or (s_norm_m in p_norm_cd and s_norm_cd in p_norm_cd))
                    )
                    if sec_collapsed_match or pri_collapsed_match:
                        pass
                    elif same_model_ok and _is_same_family_code_superset(p_cd, s_cd):
                        # 主模型完整保留了合并格内的全部同族多码（如 BAL-AL00 BAL-AL80），副模型误拆成单码 -> 采纳完整合并格
                        pass
                    elif same_model_ok and _is_same_family_code_superset(s_cd, p_cd):
                        # 副模型完整保留了合并格内的全部同族多码，主模型误拆成单码 -> 自动采纳完整合并格
                        if p_cd_col < len(p_row):
                            p_row[p_cd_col] = s_cd
                    else:
                        _flag_conflict(p_cd_col, "网络型号", p_cd, s_cd)

            # 3) 核验「容量」（严格捕获 16+1TB vs 16+512、8+128 vs 8+256；若一方误把两行容量粘连在一起，自动采信另一方干净单容量）
            if p_cap_col is not None and se["roles"].get("cap_col") is not None:
                s_cap = se["cap"]
                if _is_empty_or_placeholder(p_cap) and _is_empty_or_placeholder(s_cap):
                    if (not p_cap or not s_cap) and p_cap_col < len(p_row):
                        p_row[p_cap_col] = ""
                elif (p_cap or s_cap) and _norm_cap_compare(p_cap) != _norm_cap_compare(s_cap):
                    if _is_glued_multi_cap_vs_clean(s_cap, p_cap):
                        # 副模型把上下两行容量粘成一串（如 典藏版 12+512 素皮版 12+1TB），采信主模型干净单容量
                        pass
                    elif _is_glued_multi_cap_vs_clean(p_cap, s_cap):
                        # 主模型粘连双容量，自动采纳副模型干净单容量
                        if p_cap_col < len(p_row):
                            p_row[p_cap_col] = s_cap
                    else:
                        _flag_conflict(p_cap_col, "容量", p_cap, s_cap)

            # 4) 核验「价格列」（当列数一致且单格价格出现分歧）
            if len(p_p_cols) == len(se["price_list"]) and len(p_p_cols) >= 2:
                s_raw_prices = se.get("price_raw_list") or se["price_list"]
                for p_col_pos, s_val, s_val_raw in zip(p_p_cols, se["price_list"], s_raw_prices):
                    p_val_raw = str(p_row[p_col_pos]).strip() if p_col_pos < len(p_row) else ""
                    if _is_empty_or_placeholder(p_val_raw) and _is_empty_or_placeholder(s_val_raw):
                        # 双方均为空或无意义占位符（如 '-' vs ''、'/' vs ''）：免标黄免复核；一空一符号时留空 ''，双符号保留原样
                        if (not p_val_raw or not s_val_raw) and p_col_pos < len(p_row):
                            p_row[p_col_pos] = ""
                        continue
                    p_val_n = _norm_price_token(p_val_raw)
                    if (p_val_n or s_val) and p_val_n != s_val:
                        _flag_conflict(p_col_pos, "价格", p_val_raw, s_val_raw or s_val)

    return conflict_count


def _has_duplicate_meaningful_headers(headers: List[str]) -> bool:
    """判断表头中是否存在重复的非占位列名（如主模型误把「靓机 / 小花」两列都读成「小花」）。"""
    seen: set = set()
    for h in (headers or []):
        raw = str(h or "").strip()
        if not raw or _is_empty_or_placeholder(raw):
            continue
        norm = _norm_compare_token(raw)
        if not norm:
            continue
        if norm in seen:
            return True
        seen.add(norm)
    return False


def _reconcile_dual_headers(
    primary_sheets: List[Dict[str, Any]],
    secondary_sheets: List[Dict[str, Any]],
) -> str:
    """
    双模型表头纠偏与分歧核验：
    1. 当主表出现重复非占位列头（如两列均被误读为「小花」）而副表同列数且无重名列头时，自动采纳副表干净列头；
    2. 对同列数主副表间仍存在实质差异的关键列头，返回简短可读提醒（不误清空数据行）。
    """
    if not primary_sheets or not secondary_sheets:
        return ""
    header_diffs: List[str] = []
    for idx, psh in enumerate(primary_sheets):
        if idx >= len(secondary_sheets):
            break
        ssh = secondary_sheets[idx]
        p_hdrs = list(psh.get("headers") or [])
        s_hdrs = list(ssh.get("headers") or [])
        if not p_hdrs or len(p_hdrs) != len(s_hdrs):
            continue
        p_dup = _has_duplicate_meaningful_headers(p_hdrs)
        s_dup = _has_duplicate_meaningful_headers(s_hdrs)
        if p_dup and not s_dup:
            psh["headers"] = s_hdrs
            p_hdrs = s_hdrs
            continue
        for ci, (ph, sh) in enumerate(zip(p_hdrs, s_hdrs)):
            p_clean = str(ph or "").strip()
            s_clean = str(sh or "").strip()
            if _is_empty_or_placeholder(p_clean) and _is_empty_or_placeholder(s_clean):
                continue
            if _norm_compare_token(p_clean) == _norm_compare_token(s_clean):
                continue
            # 忽略纯首列「xx系列」与「型号」、以及同义描述词（内存/容量、小型号/网络型号）
            p_low, s_low = _norm_header(p_clean), _norm_header(s_clean)
            if ci == 0 and (p_low.endswith("系列") or s_low.endswith("系列") or {p_low, s_low} <= {"型号", "机型", "model"}):
                continue
            if {p_low, s_low} <= {"容量", "内存"} or {p_low, s_low} <= {"小型号", "网络型号"} or {p_low, s_low} <= {"版本", "网络制式"}:
                continue
            # 提取公共前缀后的真实分歧片段，避免前 10 字相同时截断成无意义同名对比
            lcp = 0
            for ch_a, ch_b in zip(p_clean, s_clean):
                if ch_a == ch_b:
                    lcp += 1
                else:
                    break
            if len(p_clean) <= 18 and len(s_clean) <= 18:
                p_disp, s_disp = p_clean, s_clean
            elif lcp >= 6:
                cut = max(0, lcp - 3)
                p_disp = f"…{p_clean[cut:cut + 20]}"
                s_disp = f"…{s_clean[cut:cut + 20]}"
            else:
                p_disp, s_disp = p_clean[:20], s_clean[:20]
            diff_item = f"列{ci + 1}({p_disp} vs {s_disp})"
            if diff_item not in header_diffs:
                header_diffs.append(diff_item)
            if len(header_diffs) >= 3:
                break
        if len(header_diffs) >= 3:
            break
    if not header_diffs:
        return ""
    return f"表头存在双模型差异（{'、'.join(header_diffs)}），建议核对列标题"


def _run_hydrogen_conflict_judge(
    raw_sheets: List[Dict[str, Any]],
    b64_data: str,
    mime_type: str,
    headers: Dict[str, str],
    api_key: str,
    api_keys: List[str],
    deadline: float,
    target_resolution: str = "high",
    filename: str = "",
) -> Tuple[int, str, str]:
    """
    旗舰第三裁决法官（gemini-4-hydrogen）：
    仅在双 Flash Lite 交叉核验 + 云端字典预查后仍有未解决标黄格（如机型+入网号双空、内存/容量分歧、价格分歧）时触发 1 次复核。
    - 仅对左侧合并列（型号/网码/属性）的连续相同冲突折叠为 1 组请求并同步回填（价格列与容量列仍严格逐行独立核验），大幅压缩 Prompt 与超时率；
    - 独立裁决预算充裕时单次上限放宽至 34s；禁止备选模型 404 覆盖主模型真实的 503/超时错误；
    返回 (fixed_count, status, detail_msg)。
    """
    if not raw_sheets:
        return 0, "no_conflicts", ""
    judge_chain = (HYDROGEN_JUDGE_MODEL,) + tuple(CONFLICT_JUDGE_FALLBACK_MODELS)
    if not any(_has_healthy_key_for_model(api_keys, m) for m in judge_chain):
        return 0, "rpd_exhausted", "第三裁决模型免费额度冷却中"
    rem_sec = deadline - time.monotonic()
    if rem_sec < 8.0:
        return 0, "timeout", f"剩余预算不足({rem_sec:.1f}s)"

    sheet_roles: Dict[int, Dict[str, Any]] = {}
    # rep_to_targets[(s_idx, rep_row, c_i)] -> [(target_row, c_i), ...]
    rep_to_targets: Dict[Tuple[int, int, int], List[Tuple[int, int]]] = {}
    # grouped_rep_warns[(s_idx, rep_row)] -> List[(c_i, reason, row_span_rows)]
    grouped_rep_warns: Dict[Tuple[int, int], List[Tuple[int, str, List[int]]]] = {}

    for s_idx, sh in enumerate(raw_sheets):
        sh_hdrs = sh.get("headers") or []
        sh_rows = sh.get("rows") or []
        sh_warns = sh.get("warnings") or []
        if not sh_hdrs or not sh_rows or not sh_warns:
            continue
        roles = _detect_column_roles(sh_hdrs)
        sheet_roles[s_idx] = roles
        mergeable_cols = {c for c in (roles.get("model_col"), roles.get("code_col")) if c is not None} | set(
            roles.get("meta_cols") or []
        )
        code_col = roles.get("code_col")

        # 先按 (col, row) 排序，便于对左侧合并列的连续相同冲突做安全折叠
        valid_warns: List[Tuple[int, int, str]] = []
        seen_wc: set = set()
        for w in sh_warns:
            try:
                r_i = int(w.get("row", -1))
                c_i = int(w.get("col", -1))
            except Exception:
                continue
            if 0 <= r_i < len(sh_rows) and 0 <= c_i < len(sh_hdrs) and (r_i, c_i) not in seen_wc:
                seen_wc.add((r_i, c_i))
                valid_warns.append((r_i, c_i, str(w.get("reason") or "")))

        by_col: Dict[int, List[Tuple[int, str]]] = {}
        for r_i, c_i, reason in sorted(valid_warns, key=lambda x: (x[1], x[0])):
            by_col.setdefault(c_i, []).append((r_i, reason))

        for c_i, items in by_col.items():
            if c_i in mergeable_cols:
                # 仅合并连续行 + 完全相同 reason（且当 code_col 存在且当前非 code_col 冲突时要求网码一致）
                cur_group_rows: List[int] = []
                cur_reason = ""
                cur_code = ""
                def _flush_merge_group() -> None:
                    if not cur_group_rows:
                        return
                    rep_r = cur_group_rows[0]
                    rep_to_targets[(s_idx, rep_r, c_i)] = [(rr, c_i) for rr in cur_group_rows]
                    grouped_rep_warns.setdefault((s_idx, rep_r), []).append((c_i, cur_reason, list(cur_group_rows)))

                for r_i, reason in items:
                    row_code = (
                        _norm_compare_token(sh_rows[r_i][code_col])
                        if (code_col is not None and c_i != code_col and code_col < len(sh_rows[r_i]))
                        else ""
                    )
                    if (
                        cur_group_rows
                        and r_i == cur_group_rows[-1] + 1
                        and reason == cur_reason
                        and row_code == cur_code
                    ):
                        cur_group_rows.append(r_i)
                    else:
                        _flush_merge_group()
                        cur_group_rows = [r_i]
                        cur_reason = reason
                        cur_code = row_code
                _flush_merge_group()
            else:
                # 价格列 / 容量列 / 通用数据列绝不折叠，逐行独立看图裁决
                for r_i, reason in items:
                    rep_to_targets[(s_idx, r_i, c_i)] = [(r_i, c_i)]
                    grouped_rep_warns.setdefault((s_idx, r_i), []).append((c_i, reason, [r_i]))

    if not grouped_rep_warns:
        return 0, "no_conflicts", ""

    # 每段切片最多集中复核前 18 个代表行/合并组（可覆盖 50+ 行冲突且提示词极紧凑）
    selected_row_keys = sorted(grouped_rep_warns.keys())[:18]
    selected_rep_pos = {
        (s_i, r_i, c_i)
        for s_i, r_i in selected_row_keys
        for c_i, _, _ in grouped_rep_warns[(s_i, r_i)]
    }
    total_target_cells = sum(len(rep_to_targets[pos]) for pos in selected_rep_pos)

    prompt_blocks: List[str] = []
    for s_idx, r_idx in selected_row_keys:
        sh = raw_sheets[s_idx]
        sh_hdrs = sh.get("headers") or []
        sh_rows = sh.get("rows") or []
        w_entries = grouped_rep_warns[(s_idx, r_idx)]
        w_cols = {c_i: (reason, span_rows) for c_i, reason, span_rows in w_entries}

        def _fmt_row(ri: int, mask_conflicts: bool = False) -> str:
            r = sh_rows[ri]
            parts = []
            for ci, h in enumerate(sh_hdrs):
                val = str(r[ci] if ci < len(r) else "").strip()
                if mask_conflicts and ci in w_cols:
                    parts.append(f"[{ci}:{h}]=???")
                else:
                    parts.append(f"[{ci}:{h}]={val or '(empty)'}")
            return " | ".join(parts)

        lines = [f"Case (sheet_index={s_idx}, row={r_idx}):"]
        if r_idx > 0:
            lines.append(f"  PrevRow: {_fmt_row(r_idx - 1)}")
        lines.append(f"  Target : {_fmt_row(r_idx, mask_conflicts=True)}")
        if r_idx + 1 < len(sh_rows):
            lines.append(f"  NextRow: {_fmt_row(r_idx + 1)}")
        for ci, (reason, span_rows) in sorted(w_cols.items()):
            col_name = sh_hdrs[ci] if ci < len(sh_hdrs) else f"col_{ci}"
            span_note = (
                f" [merged cell spanning rows {span_rows[0]}..{span_rows[-1]}; return single fix for row={r_idx}]"
                if len(span_rows) > 1
                else ""
            )
            lines.append(f"  NeedFix col={ci} ({col_name}){span_note}: {reason}")
        prompt_blocks.append("\n".join(lines))

    judge_instruction = (
        "You are a fast, high-precision vision referee verifying specific ambiguous cells in an image table (financial statement, invoice, BOM, B2B/3C quotation sheet, schedule, or general Chinese/English table). "
        "Keep reasoning minimal and direct. Two lightweight models disagreed on the cells marked '???' below. "
        "Locate EACH exact target row in the image using its intact neighboring columns and PrevRow/NextRow context, read the TRUE cell values directly from the image pixels, and return ONLY verified cells in `fixes`.\n"
        "STRICT RULES:\n"
        "1. Vertically merged left-hand cells apply to EVERY row inside that horizontal border box. If ONE single grid box (with no internal horizontal border) wraps 2+ lines of text/codes, join all lines inside that box with a single space—NEVER split one box across different rows or combine two separate rows into one cell.\n"
        "2. Preserve exact Chinese/English characters, numbers, currency symbols, decimals, dates, capacities, and codes directly from the pixels. Never output a column header label as a data value.\n"
        "3. Ignore faint diagonal watermarks. If a cell is genuinely blurry, cut off, or unreadable in the image, OMIT it from `fixes` instead of guessing.\n\n"
        + "\n\n".join(prompt_blocks)
    )

    t0 = time.monotonic()
    err_msg = ""
    primary_judge_err = ""
    last_non_404_err = ""
    judged: Optional[Dict[str, Any]] = None
    judge_model_used = HYDROGEN_JUDGE_MODEL
    tried_log: List[str] = []
    saw_rpd = False
    saw_non_rpd_err = False

    for cand_model in judge_chain:
        if not _has_healthy_key_for_model(api_keys, cand_model):
            continue
        max_attempts = 2 if cand_model == HYDROGEN_JUDGE_MODEL else 1
        for attempt_i in range(max_attempts):
            rem_now = deadline - time.monotonic()
            if rem_now < 5.0:
                budget_err = f"剩余预算不足({rem_now:.1f}s)"
                if not primary_judge_err and cand_model == HYDROGEN_JUDGE_MODEL:
                    primary_judge_err = budget_err
                last_non_404_err = last_non_404_err or budget_err
                err_msg = err_msg or budget_err
                break
            per_req_cap = (34 if rem_now >= 36.0 else 26) if cand_model == HYDROGEN_JUDGE_MODEL else 20
            req_timeout = min(per_req_cap, max(6, int(rem_now - 1.0)))
            try:
                cand_judged, cand_err, _ = _call_single_gemini_model(
                    cand_model,
                    judge_instruction,
                    b64_data,
                    mime_type,
                    headers,
                    api_key,
                    req_timeout,
                    target_resolution,
                    deadline,
                    api_keys,
                    response_schema=CONFLICT_JUDGE_SCHEMA,
                )
            except Exception as exc:
                cand_judged, cand_err = None, str(exc)

            if isinstance(cand_judged, dict) and isinstance(cand_judged.get("fixes"), list):
                judged = cand_judged
                judge_model_used = cand_model
                break

            if isinstance(cand_judged, dict) and "fixes" not in cand_judged:
                cand_err = f"{cand_model} 返回缺少 fixes 字段"
            low_cand = (cand_err or "").lower()
            is_404_unavail = _is_model_unavailable_err(cand_err or "")
            if cand_model == HYDROGEN_JUDGE_MODEL and cand_err:
                primary_judge_err = cand_err
            if cand_err and not is_404_unavail:
                last_non_404_err = cand_err
            err_msg = cand_err or err_msg
            tried_log.append(f"{cand_model}#{attempt_i + 1}:{(cand_err or 'empty')[:70]}")

            if "rpd" in low_cand or "今日额度" in (cand_err or ""):
                saw_rpd = True
                break
            saw_non_rpd_err = True
            # 若备选模型明确返回 404 / not found / not supported，立即进入长冷却避免后续切片重复空跑
            if cand_model != HYDROGEN_JUDGE_MODEL and is_404_unavail:
                for k_item in api_keys:
                    _mark_key_cooldown(k_item, cand_model, 3600.0)
                break
            # Hydrogen 遇到瞬时 503/502/504/RPM 限流时，短暂退避 1.2s 后自动换 Key 重试 1 次；仍拥堵则立刻切备选独立 Flash
            is_transient = any(tok in low_cand for tok in ("http 503", "http 502", "http 504", "http 500", "rpm 429", "high demand"))
            if is_transient and attempt_i + 1 < max_attempts and (deadline - time.monotonic()) >= 12.0:
                time.sleep(1.2)
                continue
            break

        if isinstance(judged, dict):
            break

    elapsed = time.monotonic() - t0

    if not isinstance(judged, dict):
        # 优先汇报 Hydrogen 主模型或最后一个非 404 的真实错误，杜绝备选模型 404 覆盖真实超时/503 原因
        effective_err = primary_judge_err or last_non_404_err or err_msg
        low_err = (effective_err or "").lower()
        if (saw_rpd and not saw_non_rpd_err) or ("rpd" in low_err or "今日额度" in effective_err):
            status = "rpd_exhausted"
        elif "超时" in effective_err or "timeout" in low_err or "安全耗时上限" in effective_err or "剩余预算不足" in effective_err:
            status = "timeout"
        else:
            status = "error"
        print(
            f"[hydrogen-judge] {filename}: status={status} elapsed={elapsed:.1f}s tried={' ; '.join(tried_log)[:240]}",
            flush=True,
        )
        return 0, status, effective_err

    fixes = judged.get("fixes")
    if not isinstance(fixes, list):
        return 0, "no_change", ""

    invalid_vals = {"", "空", "未知", "无法识别", "不确定", "n/a", "null", "none", "???"}
    fixed_positions: Dict[int, set] = {}
    fixed_count = 0

    for fx in fixes:
        if not isinstance(fx, dict):
            continue
        try:
            s_i = int(fx.get("sheet_index", -1))
            r_i = int(fx.get("row", -1))
            c_i = int(fx.get("col", -1))
        except Exception:
            continue
        if (s_i, r_i, c_i) not in selected_rep_pos:
            continue
        val = _strip_placeholder_quotes(re.sub(r"\s+", " ", str(fx.get("value") or "")).strip())
        if not val or val.lower() in invalid_vals:
            continue
        roles = sheet_roles.get(s_i) or {}
        if roles.get("model_col") == c_i and _is_series_or_header_model(val):
            continue
        if roles.get("cap_col") == c_i and len(list(_RAM_ROM_PAIR_RE.finditer(val))) >= 2:
            continue
        sh = raw_sheets[s_i]
        rows = sh.get("rows") or []
        for target_r, target_c in rep_to_targets.get((s_i, r_i, c_i), [(r_i, c_i)]):
            if 0 <= target_r < len(rows) and 0 <= target_c < len(rows[target_r]):
                rows[target_r][target_c] = val
                fixed_positions.setdefault(s_i, set()).add((target_r, target_c))
                fixed_count += 1

    for s_i, pos_set in fixed_positions.items():
        sh = raw_sheets[s_i]
        sh["warnings"] = [
            w
            for w in (sh.get("warnings") or [])
            if (int(w.get("row", -1)), int(w.get("col", -1))) not in pos_set
        ]

    status = "fixed" if fixed_count > 0 else "no_change"
    print(
        f"[hydrogen-judge] {filename}: model={judge_model_used} status={status} fixed={fixed_count}/{total_target_cells} groups={len(selected_rep_pos)} elapsed={elapsed:.1f}s",
        flush=True,
    )
    return fixed_count, status, f"model={judge_model_used}"


def judge_slice_conflicts_with_hydrogen(
    image_bytes: bytes,
    filename: str,
    raw_sheets: List[Dict[str, Any]],
    content_type: Optional[str] = None,
    timeout_sec: float = 45.0,
) -> Dict[str, Any]:
    """
    独立 Hydrogen 第三裁决入口（供 `/api/judge-conflicts` 调用）：
    不与双 Flash Lite 抢夺同一次请求的 38s 预算，独享 45s 专属超时 + `high` 分辨率加速。
    """
    api_keys = _get_gemini_api_keys()
    if not api_keys:
        rem = sum(len(sh.get("warnings") or []) for sh in (raw_sheets or []))
        return {
            "raw_sheets": raw_sheets,
            "fixed_count": 0,
            "remaining_warnings": rem,
            "status": "error",
            "detail": "未配置 GEMINI_API_KEY",
        }
    mime_type = normalize_mime_type(filename, content_type)
    b64_data = base64.b64encode(image_bytes).decode("ascii")
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_keys[0],
        "Api-Revision": "2026-05-20",
    }
    deadline = time.monotonic() + max(15.0, float(timeout_sec))
    fixed_count, status, detail = _run_hydrogen_conflict_judge(
        raw_sheets=raw_sheets,
        b64_data=b64_data,
        mime_type=mime_type,
        headers=headers,
        api_key=api_keys[0],
        api_keys=api_keys,
        deadline=deadline,
        target_resolution="high",
        filename=filename,
    )
    rem = sum(len(sh.get("warnings") or []) for sh in (raw_sheets or []))
    return {
        "raw_sheets": raw_sheets,
        "fixed_count": fixed_count,
        "remaining_warnings": rem,
        "status": status,
        "detail": detail,
    }


def extract_tables_from_image(
    image_bytes: bytes,
    filename: str,
    content_type: Optional[str] = None,
    mode: str = "excel",
    force_demo: bool = False,
    custom_hint: str = "",
    merge_per_image: bool = True,
    model_tier: str = "fast",
    prices_only: bool = False,
    doc_type: str = "auto",
    dual_verify: bool = False,
    hydrogen_judge: bool = True,
    dict_precheck_fn: Optional[Any] = None,
    slice_index: int = 0,
) -> Dict[str, Any]:
    """
    核心图像表格提取函数（双模式自适应 + 双模型并发交叉核验 + 高可靠加固版）：
    - 支持 doc_type='auto'（智能自动识别报价单/通用表格）、'quotation'（报价单专精）、'general'（通用多场景表格）；
    - 支持 dual_verify=True：并发调用 3.5-flash-lite 与 3.1-flash-lite（均锁 temperature=0）逐格交叉核验，
      凡型号/网络型号/容量/价格出现实质分歧一律留空并标黄批注（「宁愿留空也不瞎填」）；
    - 超时预算严格控制在 Vercel 60s 函数上限内，单模型异常时自动平滑降级兜底。
    """
    norm_doc_type = (doc_type or "auto").strip().lower()
    if norm_doc_type not in {"auto", "quotation", "general"}:
        norm_doc_type = "auto"
    effective_prices_only = bool(prices_only) and norm_doc_type != "general"

    api_keys = _get_gemini_api_keys()
    api_key = api_keys[0] if api_keys else ""
    if force_demo or not api_keys:
        demo_res = _build_demo_result(filename, mode)
        demo_res["detected_doc_type"] = "general"
        demo_res["suggest_split_sheets"] = False
        if not merge_per_image:
            demo_res["sheets"] = demo_res["raw_sheets"]
        return demo_res

    mime_type = normalize_mime_type(filename, content_type)
    b64_data = base64.b64encode(image_bytes).decode("ascii")
    env_model = _get_clean_env("GEMINI_MODEL")

    if model_tier == "accurate":
        raw_candidates = ["gemini-4-hydrogen", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
        timeout_budget = [24, 16, 12]
    else:
        # 严格锁定极速稳定档：主备交替重试（去重后形成 主 -> 备 -> 主 的 3 次高可靠尝试）
        fast_primary = env_model if (env_model and "flash" in env_model.lower()) else DEFAULT_GEMINI_MODEL
        fast_backup = "gemini-3.1-flash-lite" if fast_primary != "gemini-3.1-flash-lite" else "gemini-3.5-flash-lite"
        raw_candidates = [fast_primary, fast_backup, fast_primary]
        timeout_budget = [22, 16, 12]

    candidate_models: List[str] = raw_candidates[:3]
    primary_model = candidate_models[0]

    if norm_doc_type == "general":
        instruction = (
            "You are an expert universal document-and-table OCR extraction engine (supporting financial statements, ledgers, invoices, receipts, B2B/engineering quotations, inventory/BOM lists, schedules, attendance logs, ERP/web screenshots, and general Chinese/English tables). "
            "CRITICAL: Extract EVERY SINGLE ROW, EVERY VISIBLE COLUMN, and EVERY distinct table from top to bottom. "
            "NEVER omit columns (including leftmost category columns and rightmost remark columns), NEVER omit summary/subtotal/total rows ('合计', '小计', '总计', 'Total'), NEVER output blank empty rows, and NEVER truncate the output. "
            "LEFTMOST COLUMN RETENTION RULE (CRITICAL): Count EVERY visible vertical column in the table grid from left to right. "
            "The leftmost column header—even if it is a series or category title (such as 'XX系列', '部门', '分类', '项目')—MUST remain `headers[0]` and its cell values MUST be extracted as column 0 in EVERY row. "
            "NEVER move the leftmost column header into `sheet.name` and start `headers` from column 2, and NEVER merge column 0 and column 1 into a single column! "
            "VISUAL HEADER ANCHOR RULE: If there is a bright RED horizontal divider bar near the top of the image, the strip ABOVE the red bar is a copied visual column-header reference—use it ONLY to keep exact column names and left-to-right column alignment, and put ONLY the data rows BELOW the red bar into `rows`. "
            "MULTI-TABLE SEPARATION RULE: If the image contains multiple structurally distinct tables (for example an invoice header block at the top and an itemized table below), output each distinct table as a separate item in `sheets` with a concise `name`. "
            "MULTI-ROW GROUPED HEADERS: When a table has 2-tier grouped column headers (e.g. a top parent header like '本期发生额' spanning sub-headers '借方' and '贷方'), flatten each column header as 'Parent-Sub' (e.g. '本期发生额-借方', '本期发生额-贷方') so every column name is unique and self-explanatory. "
            "MERGED CELLS & TEXT FIDELITY: When a left-hand column cell is vertically merged across multiple detail rows (with no internal horizontal border), repeat that exact cell value onto EVERY corresponding row inside that horizontal border box (EXCEPT summary/total rows like '合计'/'小计', which keep their own layout). "
            "If a single grid box wraps text across multiple lines, join all lines inside that box with a single space (never emit literal '\\n' in non-remark cells, and never split one box's stacked lines across different rows). "
            "PIXEL-LEVEL ANTI-HALLUCINATION RULE: Read EVERY character, digit, currency symbol, thousands separator, decimal, percentage, date, leading zero, and code directly from the image pixels—NEVER extrapolate, auto-complete, or guess from neighboring rows! Ignore faint diagonal watermarks. If a cell is genuinely blurry, cut off, or unreadable, output empty string '' instead of guessing. "
            "Put non-tabular page headers, footnotes, or disclaimers into `document_notes`. Set `title` to the main document title visible in the image. "
            "Every row in `rows` MUST have the exact same length as `headers` (use '' for blank cells), and set `col_types` accurately (`text`, `number`, `currency`, `percent`, `date`)."
        )
    else:
        right_col_rule = (
            "PRICES-ONLY MODE ENABLED (for multi-tier price sheets): Extract ONLY the left identification columns and all numeric price tier columns; SKIP long rightmost remark/deduction text columns. (If this image is a general table such as a financial report, invoice, ledger, or B2B itemized list, keep ALL columns faithfully.) "
            if effective_prices_only
            else "NEVER omit rightmost remark or deduction columns—ALWAYS extract them faithfully as dedicated rightmost column(s). "
        )
        instruction = (
            "You are an expert universal visual table-and-quotation OCR extraction engine designed for ALL real-world table images (financial statements, ledgers, invoices, engineering/B2B quotations, inventory/BOM lists, schedules, and multi-vendor 3C price/quotation sheets). "
            "CRITICAL: Extract EVERY SINGLE ROW, EVERY VISIBLE COLUMN, and EVERY table/block from the very top to the very bottom. "
            "NEVER omit rows, NEVER omit numeric/price cells, NEVER output empty blank rows, NEVER stop early, and NEVER truncate the output. "
            "LEFTMOST COLUMN RETENTION RULE (CRITICAL): Count EVERY visible vertical column in the table grid from left to right. "
            "The leftmost column header—even if it is a series or category title (such as 'XX系列', '型号', '部门', '分类', '项目')—MUST remain `headers[0]` and its cells MUST be extracted as column 0 in EVERY row! "
            "NEVER move the leftmost column header into `sheet.name` and start `headers` from column 2, and NEVER collapse column 0 and column 1 into a single column! Every row MUST align 1-to-1 with every visible column header. "
            "VISUAL HEADER ANCHOR RULE: If there is a bright RED horizontal divider bar near the top of the image, the strip ABOVE the red bar is a copied visual column-header reference from the top of the sheet—use it ONLY to keep exact column names and left-to-right column alignment, and put ONLY the data rows BELOW the red bar into `rows`. "
            "NESTED VERTICALLY MERGED CELLS RULE: When left-hand columns contain vertically merged boxes (including nested multi-level merged boxes spanning multiple rows), repeat EVERY merged box's true text onto EVERY row inside its horizontal grid borders! "
            "If a tall vertically merged box starts directly below a colored header bar and its label is centered lower down inside that same box, read the real label inside that box and apply it to all rows of that box (NEVER copy the header bar label itself into data rows, and NEVER pull a label across a dark horizontal border from a different box above or below). "
            "SINGLE-BOX INDIVISIBILITY RULE: Treat EVERY single cell box (with NO internal horizontal dividing line) as ONE indivisible cell value! When ONE cell wraps 2 or more lines of text, model names, or stacked codes, join ALL lines inside that single box with a single space (no literal '\\n' in non-remark columns) and repeat that complete value on every row of that box—NEVER split stacked lines across different rows, and NEVER merge two separate rows into one cell. "
            "KEEP EDITION/SPEC LABELS IN THEIR OWN COLUMN: Keep every text token strictly inside the visual column where it is printed (for example edition suffixes printed inside a capacity/spec cell stay in that column; never shift tokens between adjacent columns). "
            "GENERAL & SUMMARY TABLE FIDELITY: Preserve exact Chinese/English characters verbatim (never substitute lookalike characters and never translate), preserve currency symbols, thousands separators, accounting negative parentheses like (1,234.56), percentages, dates, range strings, leading zeros, and all '合计/小计/总计' summary rows. When a table has 2-tier grouped column headers (e.g. '本期发生额' spanning '借方' and '贷方'), flatten each column header as 'Parent-Sub' (e.g. '本期发生额-借方', '本期发生额-贷方'). Represent structurally distinct tables or repeated sub-header blocks as items in `sheets` with their exact `headers` (do NOT mix repeated header rows into `rows`). Keep '-' or blank placeholder columns so column counts stay aligned. "
            "STRICT PIXEL-LEVEL ANTI-HALLUCINATION RULE: Read EVERY digit, letter, code, capacity, and Chinese character directly from the image pixels—NEVER auto-complete, extrapolate, or carry over a value across a horizontal grid border when the adjacent code/identifier changed! Completely ignore faint diagonal background watermarks. If a cell is genuinely blurry, clipped, or unreadable, output empty string '' instead of guessing. "
            + right_col_rule
            + "Set `title` to the main document title visible in the image. Put non-tabular page notices, rules, disclaimers, or top legend/grade-definition mini-tables (when main data rows exist below) into `document_notes` rather than mixing them into data rows. "
            "Every row in `rows` MUST have the exact same length as `headers` (use '' for blank cells), and set `col_types` accurately (`text`, `number`, `currency`, `percent`, `date`)."
        )
    if custom_hint.strip():
        instruction += f"\nAdditional user hint: {custom_hint.strip()}"

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
        "Api-Revision": "2026-05-20",
    }

    target_resolution = "ultra_high"
    used_model = primary_model
    parsed: Optional[Dict[str, Any]] = None
    secondary_parsed: Optional[Dict[str, Any]] = None
    secondary_model_used = ""
    last_error = ""

    # 严格控制单次请求墙钟预算（在 Vercel 60s 上限内留足安全缓冲：内联 Hydrogen 52s，切片/单图 46s 给破死循环与强模型保底留出余量）
    wall_deadline = time.monotonic() + (52.0 if (dual_verify and hydrogen_judge) else 46.0)
    single_model_fallback = False
    fallback_reason = ""
    attempt_errors: List[str] = []
    empty_non_table_confirmed = False
    empty_non_table_notes = ""

    def _record_err(m_name: str, err_txt: str) -> None:
        if not err_txt:
            return
        tag = _summarize_ocr_error_tag(err_txt)
        label = f"{m_name} {tag}".strip()
        if label and label not in attempt_errors:
            attempt_errors.append(label)

    def _try_strong_rescue_chain(allow_confirm_empty: bool) -> Tuple[Optional[Dict[str, Any]], str, bool]:
        """双轻量模型均失败后，按健康冷却池依次升级强视觉模型保底（3.8-flash -> 2.5-flash -> 4-hydrogen）。"""
        for strong_m in STRONG_EXTRACTION_FALLBACK_MODELS:
            if not _has_healthy_key_for_model(api_keys, strong_m):
                continue
            rem_now = wall_deadline - time.monotonic()
            if rem_now < 6.0:
                break
            req_t = min(18, max(5, int(rem_now - 1.0)))
            s_parsed, s_err, s_fatal = _call_single_gemini_model(
                strong_m,
                instruction,
                b64_data,
                mime_type,
                headers,
                api_key,
                req_t,
                "high",
                wall_deadline,
                api_keys,
                temperature=0.0,
                allow_empty_sheets=allow_confirm_empty,
            )
            if s_parsed is not None:
                if _sheets_have_rows(s_parsed):
                    return s_parsed, strong_m, False
                if allow_confirm_empty:
                    return s_parsed, strong_m, True
                _record_err(strong_m, f"{strong_m} 返回空表格(0行)")
                continue
            _record_err(strong_m, s_err)
            if s_fatal:
                raise RuntimeError(s_err)
        return None, "", False

    # 双模型并发交叉核验（3.5-flash-lite ∥ 3.1-flash-lite，并发耗时约等于单模型，几乎不增等待时间）
    if dual_verify and mode == "excel":
        m1 = candidate_models[0]
        m2 = next((c for c in candidate_models[1:] if c != m1), "gemini-3.1-flash-lite" if m1 != "gemini-3.1-flash-lite" else "gemini-3.5-flash-lite")
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_call_single_gemini_model, m1, instruction, b64_data, mime_type, headers, api_key, 20, target_resolution, wall_deadline, api_keys)
            f2 = pool.submit(_call_single_gemini_model, m2, instruction, b64_data, mime_type, headers, api_key, 20, target_resolution, wall_deadline, api_keys)
            p1, err1, fatal1 = f1.result()
            p2, err2, fatal2 = f2.result()

        if p1 is not None and p2 is not None:
            parsed = p1
            used_model = m1
            secondary_parsed = p2
            secondary_model_used = m2
        elif (p1 is not None) != (p2 is not None):
            # 单边成功、另一边波动：若剩余预算充足则自动补位 1 次尽量保住双模型交叉核验；补位失败再透明降级单核保底
            ok_parsed, ok_model = (p1, m1) if p1 is not None else (p2, m2)
            fail_model, fail_err, fail_fatal = (m2, err2, fatal2) if p1 is not None else (m1, err1, fatal1)
            parsed = ok_parsed
            used_model = ok_model
            _record_err(fail_model, fail_err)

            rem_sec = wall_deadline - time.monotonic()
            comp_done = False
            if not fail_fatal and rem_sec >= 11.0:
                fail_hard = any(k in (fail_err or "") for k in ("今日额度(RPD)", "503", "502", "504", "不可用", "404"))
                if fail_hard:
                    comp_model = next(
                        (cm for cm in ("gemini-2.5-flash", "gemini-3.8-flash") if cm != ok_model and _has_healthy_key_for_model(api_keys, cm)),
                        fail_model,
                    )
                    comp_temp = 0.0 if comp_model != fail_model else 0.1
                else:
                    comp_model = fail_model
                    comp_temp = 0.1
                comp_p, comp_err, _ = _call_single_gemini_model(
                    comp_model,
                    instruction,
                    b64_data,
                    mime_type,
                    headers,
                    api_key,
                    min(14, max(6, int(rem_sec - 2.0))),
                    "high",
                    wall_deadline,
                    api_keys,
                    temperature=comp_temp,
                )
                if comp_p is not None:
                    secondary_parsed = comp_p
                    secondary_model_used = comp_model
                    comp_done = True
                elif comp_err:
                    _record_err(comp_model, comp_err)
                    fallback_reason = _summarize_ocr_error_tag(comp_err)
            if not comp_done:
                single_model_fallback = True
                fallback_reason = fallback_reason or _summarize_ocr_error_tag(fail_err)
        else:
            _record_err(m1, err1)
            _record_err(m2, err2)
            if fatal1:
                raise RuntimeError(err1)
            if fatal2:
                raise RuntimeError(err2)
            # 若两个模型均已触发 RPD 当日免费上限耗尽，先检查强视觉模型池是否还有健康 Key；全池耗尽则立即清晰报错
            both_rpd = ("今日额度(RPD)" in (err1 or "")) and ("今日额度(RPD)" in (err2 or ""))
            saw_clean_empty = _is_clean_empty_table_err(err1) or _is_clean_empty_table_err(err2)
            rem_sec = wall_deadline - time.monotonic()

            # 1) 破同参死循环重试：始终避开刚失败/限流的原参数组合，切换另一轻量模型 + high 分辨率 + temperature=0.1
            if not both_rpd and rem_sec >= 8.0:
                m1_hard = any(k in (err1 or "") for k in ("429", "503", "502", "504", "超时", "Timeout", "RPD", "不可用"))
                m2_hard = any(k in (err2 or "") for k in ("429", "503", "502", "504", "超时", "Timeout", "RPD", "不可用"))
                if m1_hard and not m2_hard:
                    retry_lite_m = m2
                elif m2_hard and not m1_hard:
                    retry_lite_m = m1
                else:
                    # 两者均空表/解析异常时切去 m2（杜绝继续打回刚空表的 m1）
                    retry_lite_m = m2
                p3, err3, fatal3 = _call_single_gemini_model(
                    retry_lite_m,
                    instruction,
                    b64_data,
                    mime_type,
                    headers,
                    api_key,
                    min(14, max(5, int(rem_sec - 1.0))),
                    "high",
                    wall_deadline,
                    api_keys,
                    temperature=0.1,
                )
                if p3 is not None:
                    parsed = p3
                    used_model = retry_lite_m
                    single_model_fallback = True
                    fallback_reason = _summarize_ocr_error_tag(err1 or err2)
                else:
                    _record_err(retry_lite_m, err3)
                    if _is_clean_empty_table_err(err3):
                        saw_clean_empty = True
                    if fatal3:
                        raise RuntimeError(err3)
                    last_error = err3 or err1 or err2

            # 2) 轻量模型全线失守：自动阶梯升级强视觉模型保底（3.8-flash -> 2.5-flash -> 4-hydrogen）
            if parsed is None and (wall_deadline - time.monotonic()) >= 6.5:
                allow_empty_confirm = (slice_index > 0) and saw_clean_empty
                s_parsed, s_model, s_confirmed_empty = _try_strong_rescue_chain(allow_confirm_empty=allow_empty_confirm)
                if s_parsed is not None and not s_confirmed_empty:
                    parsed = s_parsed
                    used_model = s_model
                    single_model_fallback = True
                    fallback_reason = _summarize_ocr_error_tag(err1 or err2)
                elif s_parsed is not None and s_confirmed_empty:
                    empty_non_table_confirmed = True
                    used_model = s_model
                    empty_non_table_notes = str(s_parsed.get("document_notes") or "").strip()

            if parsed is None and not empty_non_table_confirmed:
                if both_rpd and not any(_has_healthy_key_for_model(api_keys, m) for m in STRONG_EXTRACTION_FALLBACK_MODELS):
                    last_error = err1 or err2
                else:
                    summary_txt = " / ".join(attempt_errors[:4])
                    last_error = f"多模型提取未完成（{summary_txt}），请稍后重试" if summary_txt else (last_error or err1 or err2)
    else:
        single_budget = [18, 14] if model_tier != "accurate" else [20, 14]
        saw_clean_empty = False
        # 单模型保底模式：第 1 次原参 -> 第 2 次换模型 + high + temp=0.1 破死循环 -> 仍失败升级强视觉保底链
        lite_attempts = candidate_models[:2]
        for attempt_idx, candidate in enumerate(lite_attempts):
            rem_sec = wall_deadline - time.monotonic()
            if rem_sec < 5.0:
                break
            if attempt_idx > 0:
                time.sleep(min(0.5, max(0.0, rem_sec - 5.0)))
            req_timeout = min(single_budget[min(attempt_idx, len(single_budget) - 1)], int(max(5.0, wall_deadline - time.monotonic())))
            cand_res = target_resolution if attempt_idx == 0 else "high"
            cand_temp = 0.0 if attempt_idx == 0 else 0.1
            cand_parsed, err_msg, is_fatal = _call_single_gemini_model(
                candidate,
                instruction,
                b64_data,
                mime_type,
                headers,
                api_key,
                req_timeout,
                cand_res,
                wall_deadline,
                api_keys,
                temperature=cand_temp,
            )
            if cand_parsed is not None:
                parsed = cand_parsed
                used_model = candidate
                if attempt_idx > 0:
                    single_model_fallback = True
                    fallback_reason = _summarize_ocr_error_tag(last_error)
                break
            _record_err(candidate, err_msg)
            if _is_clean_empty_table_err(err_msg):
                saw_clean_empty = True
            last_error = err_msg
            if is_fatal:
                raise RuntimeError(last_error)

        if parsed is None and (wall_deadline - time.monotonic()) >= 6.5:
            allow_empty_confirm = (slice_index > 0) and saw_clean_empty
            s_parsed, s_model, s_confirmed_empty = _try_strong_rescue_chain(allow_confirm_empty=allow_empty_confirm)
            if s_parsed is not None and not s_confirmed_empty:
                parsed = s_parsed
                used_model = s_model
                single_model_fallback = True
                fallback_reason = _summarize_ocr_error_tag(last_error)
            elif s_parsed is not None and s_confirmed_empty:
                empty_non_table_confirmed = True
                used_model = s_model
                empty_non_table_notes = str(s_parsed.get("document_notes") or "").strip()

        if parsed is None and not empty_non_table_confirmed and attempt_errors:
            last_error = f"多模型提取未完成（{' / '.join(attempt_errors[:4])}），请稍后重试"

    if empty_non_table_confirmed:
        stem = Path(filename or "extracted").stem
        empty_sheet = {"name": stem[:28], "headers": [], "col_types": [], "rows": [], "warnings": []}
        return {
            "title": stem[:28],
            "quote_title": stem[:28],
            "document_notes": empty_non_table_notes,
            "raw_sheets": [],
            "merged_sheet": empty_sheet,
            "sheets": [],
            "plain_text": "",
            "engine": used_model,
            "is_demo": False,
            "detected_doc_type": "general",
            "suggest_split_sheets": False,
            "hydrogen_fixed_count": 0,
            "hydrogen_status": "",
            "hydrogen_detail": "",
            "dict_precheck_fixed_count": 0,
            "single_model_fallback": False,
            "empty_non_table_slice": True,
            "slice_index": int(slice_index),
            "fallback_reason": "",
            "notice": f"第 {int(slice_index) + 1} 段经 {used_model} 强模型确认无表格数据行（已保留页脚备注并安全跳过）",
        }

    if parsed is None:
        raise RuntimeError(last_error or "Gemini 视觉识别服务暂时繁忙，请稍后重试。")

    stem = Path(filename or "extracted").stem
    normalized = normalize_table_grid(parsed, fallback_name=stem)
    quote_title = _pick_quote_title(normalized["title"], stem)

    any_quote = any(
        _is_quotation_sheet(sh.get("headers") or [], sh.get("rows") or [], quote_title or sh.get("name", ""), norm_doc_type)
        for sh in normalized["sheets"]
    )
    if any_quote:
        raw_sheets = [sh for sh in normalized["sheets"] if not _is_condition_legend_sheet(sh)] or normalized["sheets"]
    else:
        raw_sheets = normalized["sheets"]

    # 若启用「仅提机型+价格列」，仅对报价单剥离右侧备注/扣费列，绝不误删通用财务/发票表的备注列
    if effective_prices_only and any_quote:
        for rsh in raw_sheets:
            sh_hdrs = rsh.get("headers") or []
            keep_cols = [i for i, h in enumerate(sh_hdrs) if not _is_note_header(h)]
            if keep_cols and len(keep_cols) < len(sh_hdrs):
                col_remap = {old_i: new_i for new_i, old_i in enumerate(keep_cols)}
                rsh["headers"] = [sh_hdrs[i] for i in keep_cols]
                old_types = rsh.get("col_types") or []
                rsh["col_types"] = [old_types[i] if i < len(old_types) else "text" for i in keep_cols]
                rsh["rows"] = [[r[i] if i < len(r) else "" for i in keep_cols] for r in (rsh.get("rows") or [])]
                rsh["warnings"] = [
                    {"row": w["row"], "col": col_remap[int(w["col"])], "reason": w.get("reason", "")}
                    for w in (rsh.get("warnings") or [])
                    if int(w.get("col", -1)) in col_remap
                ]

    for rsh in raw_sheets:
        rsh_is_quote = _is_quotation_sheet(
            rsh.get("headers") or [], rsh.get("rows") or [], quote_title or rsh.get("name", ""), norm_doc_type
        )
        r_rows, r_warns = _clean_quotation_rows(
            rsh["headers"], rsh["rows"], rsh.get("warnings") or [], is_quotation=rsh_is_quote
        )
        rsh["rows"] = r_rows
        rsh["warnings"] = r_warns
        rsh.setdefault("section_header_rows", [])
        rsh["style_preset"] = "quotation" if rsh_is_quote else "general"

    # 若双模型均返回有效结果：先对副模型同步做规范化+合并继承清洗，再逐格交叉核验（分歧留空标黄！）
    dual_verified = False
    dual_conflicts = 0
    dict_precheck_fixed = 0
    hydrogen_fixed = 0
    hydrogen_status = ""
    hydrogen_detail = ""
    header_diff_notice = ""
    if secondary_parsed is not None:
        sec_norm = normalize_table_grid(secondary_parsed, fallback_name=stem)
        sec_raw = (
            [sh for sh in sec_norm["sheets"] if not _is_condition_legend_sheet(sh)] or sec_norm["sheets"]
            if any_quote
            else sec_norm["sheets"]
        )
        for ssh in sec_raw:
            ssh_is_quote = _is_quotation_sheet(
                ssh.get("headers") or [], ssh.get("rows") or [], quote_title or ssh.get("name", ""), norm_doc_type
            )
            s_rows, s_warns = _clean_quotation_rows(
                ssh["headers"], ssh["rows"], ssh.get("warnings") or [], is_quotation=ssh_is_quote
            )
            ssh["rows"] = s_rows
            ssh["warnings"] = s_warns
            ssh.setdefault("section_header_rows", [])
            ssh["style_preset"] = "quotation" if ssh_is_quote else "general"

        # 双模型结构择优：若主模型把「型号+小型号」折叠成 9 列或漏掉了型号列，而副模型完整读出两列且行数齐全（>=85%），
        # 直接以结构更完整的副模型为骨架进行双向交叉核验（保留全部价格/容量核验，杜绝 9 列折叠导致的整段 A 列留空与误报分歧）
        verify_pri_model = used_model
        verify_sec_model = secondary_model_used
        if any_quote and raw_sheets and sec_raw:
            def _dual_col_completeness(sheet_list: List[Dict[str, Any]]) -> Tuple[int, int]:
                tot = 0
                both = 0
                for sh_item in sheet_list:
                    rl = _detect_column_roles(sh_item.get("headers") or [])
                    mc, cc = rl.get("model_col"), rl.get("code_col")
                    sh_rows = sh_item.get("rows") or []
                    tot += len(sh_rows)
                    if mc is not None and cc is not None:
                        for rv in sh_rows:
                            mv = str(rv[mc]).strip() if mc < len(rv) else ""
                            cv = str(rv[cc]).strip() if cc < len(rv) else ""
                            if mv and cv:
                                both += 1
                return tot, both

            pri_tot, pri_both = _dual_col_completeness(raw_sheets)
            sec_tot, sec_both = _dual_col_completeness(sec_raw)
            if (
                pri_tot > 0
                and sec_tot >= max(2, int(pri_tot * 0.85))
                and sec_both >= max(2, int(sec_tot * 0.60))
                and pri_both < max(1, int(pri_tot * 0.40))
            ):
                if effective_prices_only:
                    for ssh in sec_raw:
                        sh_hdrs = ssh.get("headers") or []
                        keep_cols = [i for i, h in enumerate(sh_hdrs) if not _is_note_header(h)]
                        if keep_cols and len(keep_cols) < len(sh_hdrs):
                            col_remap = {old_i: new_i for new_i, old_i in enumerate(keep_cols)}
                            ssh["headers"] = [sh_hdrs[i] for i in keep_cols]
                            old_types = ssh.get("col_types") or []
                            ssh["col_types"] = [old_types[i] if i < len(old_types) else "text" for i in keep_cols]
                            ssh["rows"] = [[r[i] if i < len(r) else "" for i in keep_cols] for r in (ssh.get("rows") or [])]
                            ssh["warnings"] = [
                                {"row": w["row"], "col": col_remap[int(w["col"])], "reason": w.get("reason", "")}
                                for w in (ssh.get("warnings") or [])
                                if int(w.get("col", -1)) in col_remap
                            ]
                raw_sheets, sec_raw = sec_raw, raw_sheets
                verify_pri_model, verify_sec_model = secondary_model_used, used_model

        # 双模型表头纠偏：主表存在重复非占位列头而副表无重名时自动替换，并记录剩余关键表头分歧提醒
        header_diff_notice = _reconcile_dual_headers(raw_sheets, sec_raw)

        dual_conflicts = _cross_verify_dual_sheets(
            raw_sheets, sec_raw, verify_pri_model, verify_sec_model, is_quotation=any_quote
        )
        dual_verified = True

    # 无论双模型一致还是单模型降级：
    # - 报价单：先零成本拆回连续多行同款粘连容量，对不上行数则标黄交由 Hydrogen 看图复核；
    # - 通用财务/发票表：先跑横向单行公式预检（数量×单价=金额 / 金额+税额=价税合计），异常格联动 Hydrogen 看图复核 1 次！
    for rsh in raw_sheets:
        if rsh.get("style_preset") == "general":
            _audit_general_table_math(rsh, check_horizontal=True, check_vertical=False, check_balance=False)
        else:
            _repair_glued_capacity_in_sheet(rsh, flag_unresolved=True)

    # 仅当存在未解决分歧/粘连/单行数学公式异常标黄格时：1) 先用 0 Token 云端字典预消歧省下 Hydrogen 额度；2) 若开启内联 Hydrogen 则使用 high 分辨率+充足预算复核
    if dual_verified or dual_verify:
        remaining_warns = sum(len(sh.get("warnings") or []) for sh in raw_sheets)
        if remaining_warns > 0 and dict_precheck_fn is not None:
            try:
                dict_precheck_fixed = int(dict_precheck_fn(raw_sheets, quote_title, filename) or 0)
            except Exception:
                dict_precheck_fixed = 0
            remaining_warns = sum(len(sh.get("warnings") or []) for sh in raw_sheets)

        if remaining_warns > 0 and hydrogen_judge and used_model != HYDROGEN_JUDGE_MODEL:
            hydrogen_fixed, hydrogen_status, hydrogen_detail = _run_hydrogen_conflict_judge(
                raw_sheets=raw_sheets,
                b64_data=b64_data,
                mime_type=mime_type,
                headers=headers,
                api_key=api_key,
                api_keys=api_keys,
                deadline=wall_deadline,
                target_resolution="high",
                filename=filename,
            )

    dup_hdr_notice = _heal_duplicate_headers_across_blocks(raw_sheets)
    if dup_hdr_notice and not header_diff_notice:
        header_diff_notice = dup_hdr_notice

    merged_sheet = merge_sheets_into_single_quotation(raw_sheets, quote_title, stem, doc_type=norm_doc_type)
    suggest_split = _should_keep_multi_sheets_separate(raw_sheets, doc_type=norm_doc_type)
    if suggest_split and not any_quote:
        for rsh in raw_sheets:
            if rsh.get("style_preset") == "general":
                _audit_general_table_math(rsh, check_horizontal=True, check_vertical=True, check_balance=True)
    detected_doc_type = "quotation" if any_quote else "general"

    normalized["quote_title"] = quote_title
    normalized["raw_sheets"] = raw_sheets
    normalized["merged_sheet"] = merged_sheet
    normalized["sheets"] = [merged_sheet] if (merge_per_image and not suggest_split) else raw_sheets
    normalized["engine"] = f"{used_model} × {secondary_model_used}" if dual_verified else used_model
    normalized["is_demo"] = False
    normalized["detected_doc_type"] = detected_doc_type
    normalized["suggest_split_sheets"] = suggest_split
    normalized["hydrogen_fixed_count"] = hydrogen_fixed
    normalized["hydrogen_status"] = hydrogen_status
    normalized["hydrogen_detail"] = hydrogen_detail
    normalized["dict_precheck_fixed_count"] = dict_precheck_fixed
    normalized["single_model_fallback"] = bool(single_model_fallback and not dual_verified)
    normalized["empty_non_table_slice"] = False
    normalized["slice_index"] = int(slice_index)
    normalized["fallback_reason"] = fallback_reason if not dual_verified else ""
    normalized["header_diff_notice"] = header_diff_notice
    normalized["slice_row_ranges"] = [
        {"slice_index": int(slice_index), "start_row": 0, "end_row": len(merged_sheet.get("rows") or [])}
    ]
    mode_tag = "报价单模式" if any_quote else "通用表格模式"
    if dual_verified:
        rem_final_warns = len(merged_sheet.get("warnings") or [])
        if rem_final_warns > 0:
            notice_txt = f"双模型交叉核验完成（{mode_tag} · 尚余 {rem_final_warns} 处待核对标黄）"
        else:
            notice_txt = f"双模型交叉核验 100% 一致通过（{mode_tag}）"
        if dict_precheck_fixed > 0:
            notice_txt += f" · 字典预消歧 {dict_precheck_fixed} 处"
        if hydrogen_fixed > 0:
            notice_txt += f" · Hydrogen 旗舰复核修正 {hydrogen_fixed} 处"
        elif hydrogen_status == "rpd_exhausted":
            notice_txt += " · Hydrogen 今日免费额度已用完（残余分歧已标黄）"
        elif hydrogen_status == "timeout":
            notice_txt += " · Hydrogen 旗舰复核超时（残余分歧已标黄）"
        elif hydrogen_status == "error":
            err_hint = _summarize_judge_error(hydrogen_detail)
            suffix = f"：{err_hint}" if err_hint else ""
            notice_txt += f" · Hydrogen 旗舰通道暂忙{suffix}（残余分歧已标黄）"
        if header_diff_notice:
            notice_txt += f" · {header_diff_notice}"
        normalized["notice"] = notice_txt
    elif dual_verify or single_model_fallback:
        reason_seg = f"（{fallback_reason}）" if fallback_reason else ""
        normalized["notice"] = f"⚠️ 轻量模型波动{reason_seg}，已由 {used_model} 单模型保底完成（{mode_tag} · 未双核验，建议抽查）"
    elif used_model != primary_model:
        normalized["notice"] = f"主模型高峰限流，已自动切换 {used_model} 完成识别（{mode_tag}）"
    else:
        normalized["notice"] = f"已通过 {used_model} 多模态引擎完成识别（{mode_tag}）"
    return normalized

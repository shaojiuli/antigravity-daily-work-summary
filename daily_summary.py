"""Daily Antigravity conversation summary gate, logical-day clusterer, and JSON/MD store."""

import argparse
import datetime
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
STATE_PATH = BASE_DIR / "state.json"
STORE_PATH = BASE_DIR / "summaries_store.json"
META_CACHE_PATH = BASE_DIR / "metadata_cache.json"
DIGEST_PATH = BASE_DIR / "latest_digest.md"

SECRET_PATTERNS = [
    re.compile(r"(sk-[A-Za-z0-9_-]{16,})"),
    re.compile(r"(Bearer\s+[A-Za-z0-9._-]{16,})", re.IGNORECASE),
    re.compile(r"(x-antigravity-csrf-token:\s*\S+)", re.IGNORECASE),
    re.compile(r"(x-codeium-csrf-token:\s*\S+)", re.IGNORECASE),
]


def load_json(path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
    if not path.exists():
        return dict(default)
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return dict(default)


def save_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_local_tz(cfg: Dict[str, Any]) -> datetime.tzinfo:
    return datetime.timezone(datetime.timedelta(hours=cfg.get("utc_offset_hours", 8)))


def parse_iso_dt(value: str, fallback_tz: datetime.tzinfo) -> datetime.datetime:
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=fallback_tz)
    return dt


def redact_secrets(text: str) -> str:
    cleaned = text
    for pattern in SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return cleaned


def clean_user_content(raw: str) -> str:
    match = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", raw, re.DOTALL)
    text = match.group(1) if match else raw
    return redact_secrets(text.strip())


def truncate_text(text: str, limit: int) -> str:
    text = re.sub(r"\n{3,}", "\n\n", text.strip())
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def is_summary_automation_conv(transcript_path: Path, tag: str, meta: Optional[Dict[str, Any]] = None) -> bool:
    if meta:
        proj = (meta.get("project") or "").lower()
        title = (meta.get("title") or "").lower()
        if proj.startswith("daily-work-summary") or title.startswith("daily work summary"):
            return True
    try:
        with transcript_path.open("r", encoding="utf-8") as f:
            first_line = f.readline()
            return f"[{tag}]" in first_line or "daily-work-summary" in first_line
    except OSError:
        return False


def sanitize_account_key(account: Optional[str]) -> str:
    raw = str(account or "").strip()
    if not raw:
        return "default"
    cleaned = re.sub(r"[^A-Za-z0-9._@-]+", "_", raw)
    return cleaned or "default"


def fetch_current_account() -> str:
    """Detect currently logged-in Antigravity account email via Language Server GetUserStatus."""
    ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
    if ls_addr:
        try:
            req = urllib.request.Request(
                f"http://{ls_addr}/exa.language_server_pb.LanguageServerService/GetUserStatus",
                data=b"{}",
                headers={
                    "Content-Type": "application/json",
                    "Connect-Protocol-Version": "1",
                    "x-codeium-csrf-token": csrf,
                },
                method="POST",
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=1.2) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                us = data.get("userStatus") or {}
                email = str(us.get("email") or us.get("name") or "").strip()
                if email:
                    return email
        except Exception:
            pass
    state = load_json(STATE_PATH, {})
    return str(state.get("last_account") or "default").strip() or "default"


def resolve_workspace_dir(cfg: Optional[Dict[str, Any]] = None, account: Optional[str] = None) -> Path:
    """Resolve the account-scoped DailyWorkSummary folder under storage_root."""
    if cfg is None:
        cfg = load_json(CONFIG_PATH, {})
    raw = (cfg.get("storage_root") or cfg.get("output_dir") or str(Path.home() / "Documents")).strip()
    base = Path(raw)
    root_dir = base if base.name.lower() in ("dailyworksummary", "daily-summaries") else (base / "DailyWorkSummary")
    acc_key = sanitize_account_key(account or fetch_current_account())
    accounts_root = root_dir / "accounts"
    acc_dir = accounts_root / acc_key

    # One-time seamless migration of legacy single-account files into the first detected account folder.
    legacy_store = root_dir / "summaries_store.json"
    if legacy_store.exists() and not accounts_root.exists():
        try:
            acc_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(legacy_store), str(acc_dir / "summaries_store.json"))
            for md in root_dir.glob("*.md"):
                shutil.move(str(md), str(acc_dir / md.name))
        except Exception:
            pass
    return acc_dir


def load_account_state(account: str) -> Dict[str, Any]:
    raw = load_json(STATE_PATH, {})
    accounts = raw.get("accounts")
    if isinstance(accounts, dict):
        return dict(accounts.get(account) or {})
    # Migrate legacy top-level watermark into the first account.
    if raw.get("last_cutoff_iso"):
        return {
            "last_cutoff_iso": raw.get("last_cutoff_iso"),
            "last_summary_date": raw.get("last_summary_date", ""),
            "updated_at": raw.get("updated_at", ""),
            "auto_weekly_triggered_key": raw.get("auto_weekly_triggered_key", ""),
            "auto_weekly_triggered_at": raw.get("auto_weekly_triggered_at", ""),
        }
    return {}


def save_account_state(account: str, acc_state: Dict[str, Any]) -> None:
    raw = load_json(STATE_PATH, {})
    accounts = raw.get("accounts")
    if not isinstance(accounts, dict):
        accounts = {}
        if raw.get("last_cutoff_iso"):
            prev_acc = str(raw.get("last_account") or account)
            accounts[prev_acc] = {
                "last_cutoff_iso": raw.get("last_cutoff_iso"),
                "last_summary_date": raw.get("last_summary_date", ""),
                "updated_at": raw.get("updated_at", ""),
                "auto_weekly_triggered_key": raw.get("auto_weekly_triggered_key", ""),
                "auto_weekly_triggered_at": raw.get("auto_weekly_triggered_at", ""),
            }
    accounts[account] = acc_state
    known = list(dict.fromkeys([*(raw.get("known_accounts") or []), account]))
    save_json(
        STATE_PATH,
        {
            "last_account": account,
            "known_accounts": known,
            "accounts": accounts,
        },
    )


def load_project_name_map() -> Dict[str, str]:
    """Read project_id -> real project name mapping from conversation_summaries.db."""
    db_path = Path(cfg.get("summary_db_path", str(Path.home() / ".gemini" / "antigravity" / "conversation_summaries.db")))
    mapping: Dict[str, str] = {}
    if not db_path.exists():
        return mapping
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.0)
        # 1. Prefer explicit project names from conversations_fts (covers named projects like 日常).
        fts_rows = conn.execute(
            "SELECT DISTINCT cs.project_id, fts.project "
            "FROM conversation_summaries cs "
            "JOIN conversations_fts fts ON cs.conversation_id = fts.conversation_id "
            "WHERE cs.project_id IS NOT NULL AND cs.project_id != '' "
            "AND fts.project IS NOT NULL AND fts.project != ''"
        ).fetchall()
        for pid, proj_name in fts_rows:
            if pid not in mapping and proj_name:
                mapping[pid] = str(proj_name).strip()

        # 2. Fallback to workspace_uris folder name.
        rows = conn.execute(
            "SELECT DISTINCT project_id, workspace_uris FROM conversation_summaries "
            "WHERE project_id IS NOT NULL AND project_id != '' AND workspace_uris IS NOT NULL AND workspace_uris != ''"
        ).fetchall()
        conn.close()
        for pid, uris_raw in rows:
            if pid in mapping:
                continue
            try:
                uris = json.loads(uris_raw)
                if isinstance(uris, list) and uris:
                    decoded = urllib.parse.unquote(str(uris[0]))
                    name = Path(decoded.replace("file:///", "").replace("file://", "")).name
                    if name:
                        mapping[pid] = name
            except Exception:
                continue
    except Exception:
        pass
    return mapping


def fetch_conversation_metadata(cfg: Dict[str, Any], force_refresh: bool = False, account: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """Fetch conversation titles, projects, and archived flags from ConversationService."""
    acc = account or fetch_current_account()
    cache = load_json(META_CACHE_PATH, {"items": {}, "fetched_at": 0, "account": acc})
    items: Dict[str, Dict[str, Any]] = cache.get("items", {}) if cache.get("account") in (None, acc) else {}
    now_ts = datetime.datetime.now().timestamp()
    proj_map = load_project_name_map()

    # Backfill real project names into existing cached items if they still hold UUIDs.
    for cid, item in items.items():
        p = item.get("project", "")
        if p in proj_map:
            item["project"] = proj_map[p]

    if not force_refresh and items and cache.get("account") == acc and (now_ts - float(cache.get("fetched_at", 0))) < 300:
        save_json(META_CACHE_PATH, {"items": items, "fetched_at": cache.get("fetched_at", now_ts), "account": acc})
        return items

    ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
    if not ls_addr:
        return items

    try:
        payload = json.dumps({"pageSize": 100, "includeArchived": True}).encode("utf-8")
        req = urllib.request.Request(
            f"http://{ls_addr}/product.v1.ConversationService/ListConversations",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf,
            },
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=0.8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for conv in data.get("conversations", []):
            cid = conv.get("id")
            if not cid:
                continue
            ann = conv.get("annotations") or {}
            meta = conv.get("metadata") or {}
            state = conv.get("state") or {}
            title = (ann.get("title") or state.get("summary") or cid[:8]).strip()
            project_raw = meta.get("projectId") or "默认工作区"
            if project_raw in proj_map:
                project_name = proj_map[project_raw]
            elif "/" in project_raw or "\\" in project_raw:
                project_name = Path(project_raw).name
            else:
                project_name = project_raw
            items[cid] = {
                "id": cid,
                "title": title,
                "project": project_name or "默认工作区",
                "archived": bool(ann.get("archived", False)),
                "updateTime": state.get("updateTime", ""),
            }
        save_json(META_CACHE_PATH, {"items": items, "fetched_at": now_ts, "account": acc})
    except Exception:
        pass
    return items


def assign_logical_day(
    dt_local: datetime.datetime,
    prev_dt: Optional[datetime.datetime],
    prev_day: Optional[str],
    cfg: Dict[str, Any],
) -> str:
    """Assign logical day: late-night work before a sleep gap stays on the previous day."""
    gap_hours = float(cfg.get("sleep_gap_hours", 5))
    dawn_hour = int(cfg.get("dawn_cutoff_hour", 5))
    cal_day = dt_local.date().isoformat()

    if prev_dt is not None and prev_day is not None:
        gap = (dt_local - prev_dt).total_seconds() / 3600.0
        if dt_local.hour < dawn_hour and gap < gap_hours:
            return prev_day
    if dt_local.hour < dawn_hour and prev_dt is None:
        return (dt_local.date() - datetime.timedelta(days=1)).isoformat()
    return cal_day


def extract_conversations(
    brain_dir: Path,
    cutoff_start: datetime.datetime,
    cutoff_end: datetime.datetime,
    cfg: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], int]:
    tz = get_local_tz(cfg)
    max_turn = int(cfg.get("max_chars_per_turn", 800))
    tag = cfg.get("summary_tag", "daily-work-summary")
    meta_map = fetch_conversation_metadata(cfg)
    raw_events: List[Tuple[datetime.datetime, str, Dict[str, str]]] = []
    conv_titles: Dict[str, str] = {}

    if not brain_dir.exists():
        return [], 0

    for conv_dir in brain_dir.iterdir():
        if not conv_dir.is_dir():
            continue
        transcript_path = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
        if not transcript_path.exists():
            continue
        try:
            if transcript_path.stat().st_mtime < cutoff_start.timestamp():
                continue
        except OSError:
            continue
        cid = conv_dir.name
        if is_summary_automation_conv(transcript_path, tag, meta_map.get(cid)):
            continue
        try:
            with transcript_path.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    created_raw = item.get("created_at")
                    if not created_raw:
                        continue
                    dt_local = parse_iso_dt(created_raw, tz).astimezone(tz)
                    if not (cutoff_start < dt_local <= cutoff_end):
                        continue

                    msg_type = item.get("type")
                    content = (item.get("content") or "").strip()
                    if not content:
                        continue

                    if msg_type == "USER_INPUT":
                        cleaned = clean_user_content(content)
                        if cid not in conv_titles and cleaned:
                            conv_titles[cid] = cleaned.splitlines()[0][:40]
                        text = truncate_text(cleaned, max_turn)
                        raw_events.append((dt_local, cid, {"role": "User", "time": dt_local.strftime("%H:%M"), "text": text}))
                    elif msg_type == "PLANNER_RESPONSE" and item.get("source") == "MODEL":
                        text = truncate_text(redact_secrets(content), max_turn)
                        raw_events.append((dt_local, cid, {"role": "Assistant", "time": dt_local.strftime("%H:%M"), "text": text}))
        except OSError:
            continue

    if not raw_events:
        return [], 0

    raw_events.sort(key=lambda x: x[0])
    grouped: Dict[Tuple[str, str], Dict[str, Any]] = {}
    prev_dt: Optional[datetime.datetime] = None
    prev_day: Optional[str] = None

    for dt_local, cid, turn in raw_events:
        logical_day = assign_logical_day(dt_local, prev_dt, prev_day, cfg)
        prev_dt = dt_local
        prev_day = logical_day

        key = (logical_day, cid)
        if key not in grouped:
            m = meta_map.get(cid, {})
            grouped[key] = {
                "logical_day": logical_day,
                "conversation_id": cid,
                "title": m.get("title") or conv_titles.get(cid) or cid[:8],
                "project": m.get("project") or "默认工作区",
                "archived": bool(m.get("archived", False)),
                "first_ts": dt_local.isoformat(timespec="seconds"),
                "first_hm": dt_local.strftime("%Y-%m-%d %H:%M"),
                "last_ts": dt_local.isoformat(timespec="seconds"),
                "last_hm": dt_local.strftime("%Y-%m-%d %H:%M"),
                "turn_count": 0,
                "turns": [],
            }
        entry = grouped[key]
        entry["last_ts"] = dt_local.isoformat(timespec="seconds")
        entry["last_hm"] = dt_local.strftime("%Y-%m-%d %H:%M")
        if turn.get("role") == "User":
            entry["turn_count"] += 1
        entry["turns"].append(turn)

    result = sorted(grouped.values(), key=lambda x: x["last_ts"])
    return result, len(raw_events)


def write_digest(
    conversations: List[Dict[str, Any]],
    cutoff_start: datetime.datetime,
    cutoff_end: datetime.datetime,
    max_total_chars: int,
    cfg: Optional[Dict[str, Any]] = None,
    account: Optional[str] = None,
) -> Path:
    store = load_store(cfg, account)
    existing_map: Dict[Tuple[str, str], str] = {}
    for dk, dobj in (store.get("days") or {}).items():
        for e in dobj.get("entries", []):
            if e.get("conversation_id") and e.get("summary"):
                existing_map[(dk, e["conversation_id"])] = e["summary"]

    lines = [
        "# Daily Conversation Digest",
        f"- Window: {cutoff_start.isoformat(timespec='seconds')} -> {cutoff_end.isoformat(timespec='seconds')}",
        f"- Grouped (logical_day, conversation) entries: {len(conversations)}",
        "",
    ]
    current_len = sum(len(x) + 1 for x in lines)

    for idx, conv in enumerate(conversations, start=1):
        header = (
            f"## Entry {idx} | Day: {conv['logical_day']} | Title: {conv['title']} "
            f"| Project: {conv['project']} | ConvID: `{conv['conversation_id']}` "
            f"| FirstTime: {conv['first_hm']} | LastTime: {conv['last_hm']} | TurnCount: {conv.get('turn_count', 1)}\n"
        )
        prev_sum = existing_map.get((conv["logical_day"], conv["conversation_id"]), "")
        if prev_sum:
            header += f"> ExistingSummary (今天之前已总结过，请结合下方新增对话合并重写为一份完整精炼的总结): {prev_sum}\n"
        if current_len + len(header) > max_total_chars:
            lines.append("\n... (truncated due to max_total_chars limit)")
            break
        lines.append(header)
        current_len += len(header)

        for turn in conv["turns"]:
            entry = f"- **[{turn['time']}] {turn['role']}**: {turn['text']}\n"
            if current_len + len(entry) > max_total_chars:
                lines.append("\n... (truncated due to max_total_chars limit)")
                break
            lines.append(entry)
            current_len += len(entry)
        lines.append("")

    DIGEST_PATH.write_text("\n".join(lines), encoding="utf-8")
    return DIGEST_PATH


def get_store_path(cfg: Optional[Dict[str, Any]] = None, account: Optional[str] = None) -> Path:
    return resolve_workspace_dir(cfg, account) / "summaries_store.json"


def load_store(cfg: Optional[Dict[str, Any]] = None, account: Optional[str] = None) -> Dict[str, Any]:
    path = get_store_path(cfg, account)
    if path.exists():
        return load_json(path, {"days": {}})
    if STORE_PATH.exists():
        return load_json(STORE_PATH, {"days": {}})
    return {"days": {}}


def export_day_markdown(logical_day: str, day_data: Dict[str, Any], output_dir: Path) -> Path:
    """Render a logical day's structured JSON into a clean Markdown file."""
    output_dir.mkdir(parents=True, exist_ok=True)
    out_file = output_dir / f"{logical_day}.md"
    entries = sorted(day_data.get("entries", []), key=lambda e: e.get("last_ts", ""))
    lines = [f"# {logical_day} 工作总结", ""]
    brief = (day_data.get("brief_summary") or "").strip()
    if brief:
        lines.append("## 今日精简")
        for b in [s.strip() for s in brief.splitlines() if s.strip()]:
            lines.append(b)
        lines.append("")
    for item in entries:
        title = item.get("title") or item.get("conversation_id", "")[:8]
        first_hm = (item.get("first_hm") or item.get("first_ts") or "")[11:16]
        last_hm = (item.get("last_hm") or item.get("last_ts") or "").replace("T", " ")[11:16]
        time_range = f"{first_hm}~{last_hm}" if first_hm and first_hm != last_hm else last_hm
        turns = item.get("turn_count") or 1
        project = item.get("project") or "默认工作区"
        lines.append(f"### [{project}] {title} · {time_range}（{turns}次）")
        summary_lines = [s.strip() for s in (item.get("summary") or "").splitlines() if s.strip()]
        for s in summary_lines:
            lines.append(s if s.startswith("-") else f"- {s}")
        lines.append("")
    cheer = (day_data.get("cheer_quote") or "").strip()
    if cheer:
        lines.extend(["---", f"> {cheer}", ""])
    out_file.write_text("\n".join(lines), encoding="utf-8")
    return out_file


def upsert_summary_results(payload: Dict[str, Any], cfg: Dict[str, Any], account: Optional[str] = None) -> List[str]:
    """Merge AI-generated JSON entries into summaries_store.json and re-export Markdown."""
    acc = account or fetch_current_account()
    store = load_store(cfg, acc)
    days = store.setdefault("days", {})
    output_dir = resolve_workspace_dir(cfg, acc)
    touched_days: List[str] = []

    for day_key, incoming in (payload.get("days") or {}).items():
        day_obj = days.setdefault(
            day_key,
            {"entries": [], "brief_summary": "", "original_brief_summary": "", "brief_edited": False, "cheer_quote": "", "cheer_history": []},
        )
        existing_by_cid = {e["conversation_id"]: e for e in day_obj.get("entries", [])}
        for item in incoming.get("entries", []):
            cid = item["conversation_id"]
            if cid in existing_by_cid:
                cur = existing_by_cid[cid]
                new_text = item.get("summary", "").strip()
                if new_text:
                    cur["summary"] = new_text
                    if not cur.get("edited"):
                        cur["original_summary"] = new_text
                cur["last_ts"] = item.get("last_ts", cur.get("last_ts"))
                cur["last_hm"] = item.get("last_hm", cur.get("last_hm"))
                if not cur.get("first_ts") and item.get("first_ts"):
                    cur["first_ts"] = item["first_ts"]
                if not cur.get("first_hm") and item.get("first_hm"):
                    cur["first_hm"] = item["first_hm"]
                cur["turn_count"] = int(cur.get("turn_count") or 0) + int(item.get("turn_count") or 1)
                cur["title"] = item.get("title", cur.get("title"))
                cur["project"] = item.get("project", cur.get("project"))
            else:
                new_entry = {
                    "conversation_id": cid,
                    "title": item.get("title", cid[:8]),
                    "project": item.get("project", "默认工作区"),
                    "archived": bool(item.get("archived", False)),
                    "first_ts": item.get("first_ts", item.get("last_ts", "")),
                    "first_hm": item.get("first_hm", item.get("last_hm", "")),
                    "last_ts": item.get("last_ts", ""),
                    "last_hm": item.get("last_hm", ""),
                    "turn_count": int(item.get("turn_count") or 1),
                    "summary": item.get("summary", "").strip(),
                    "original_summary": item.get("summary", "").strip(),
                    "edited": False,
                }
                day_obj["entries"].append(new_entry)
                existing_by_cid[cid] = new_entry

        new_brief = (incoming.get("brief_summary") or "").strip()
        if new_brief:
            if not day_obj.get("brief_edited"):
                day_obj["brief_summary"] = new_brief
                day_obj["original_brief_summary"] = new_brief
            elif not day_obj.get("original_brief_summary"):
                day_obj["original_brief_summary"] = new_brief
        new_cheer = (incoming.get("cheer_quote") or "").strip()
        if new_cheer:
            old_cheer = (day_obj.get("cheer_quote") or "").strip()
            if old_cheer and old_cheer != new_cheer:
                hist = day_obj.setdefault("cheer_history", [])
                hist.append({"ts": datetime.datetime.now(get_local_tz(cfg)).strftime("%H:%M"), "quote": old_cheer})
            day_obj["cheer_quote"] = new_cheer
        export_day_markdown(day_key, day_obj, output_dir)
        touched_days.append(day_key)

    now_iso = datetime.datetime.now(get_local_tz(cfg)).isoformat(timespec="seconds")
    total_entries = sum(len(v.get("entries", [])) for v in (payload.get("days") or {}).values())
    store["updated_at"] = now_iso
    store["last_ingest"] = {
        "ts": now_iso,
        "days": touched_days,
        "entry_count": total_entries,
    }
    save_json(get_store_path(cfg, acc), store)
    return touched_days


def should_trigger_scheduled(
    now_local: datetime.datetime, last_cutoff: Optional[datetime.datetime], cfg: Dict[str, Any]
) -> Tuple[bool, str]:
    target_h = int(cfg.get("target_hour", 18))
    target_m = int(cfg.get("target_minute", 0))
    today_target = now_local.replace(hour=target_h, minute=target_m, second=0, microsecond=0)
    yesterday_target = today_target - datetime.timedelta(days=1)

    if last_cutoff is None:
        return (True, "initial_scheduled_run") if now_local >= today_target else (False, "waiting_for_first_target_time")
    if last_cutoff < yesterday_target:
        return True, "catchup_missed_run"
    if now_local >= today_target and last_cutoff < today_target:
        return True, "daily_scheduled_run"
    return False, "already_up_to_date_or_before_target"


DEFAULT_PROMPTS = {
    "zh": {
        "summary": "以用户的提问和核心目的为主，用自然精简的大白话概括“想做什么、结果如何”；如果对话里做了几个小任务，尽量一句话带过；如果持续较长、包含多个明显阶段，再按阶段分条换行写出；尽量少写长英文单词、技术术语和文件路径。",
        "brief": "挑出当天最活跃的几个对话，用正常简洁的大白话按时间顺序串成一段连贯的每日总览，每做一件事就换行（不写编号、不加引号、不要浮夸语气）。",
        "weekly": "基于本周每天的精简总结与核心工作，按项目或工作主线提炼 3~6 条本周核心产出与关键进展，语言自然简洁、直奔主题，每条独立一行（可用简短主线词开头，不写空话套话）。",
        "cheer": "用可爱、软萌的猫娘语气（适当带“喵~”、“主人”等自然口癖）对今天实际完成的工作给出一句俏皮具体的夸夸或小吐槽",
    },
    "en": {
        "summary": "Focus on the user's intent and outcome in plain, concise English (what was attempted and whether it succeeded). Keep small-task threads to one sentence; split long multi-phase threads into one sentence per line. Minimize verbose file paths and unnecessary jargon.",
        "brief": "Pick the day's most active threads and weave them chronologically into a concise daily overview, one action per line (no numbering, no quotes, natural tone).",
        "weekly": "Distill 3 to 6 key weekly outcomes and milestones by project or theme from the daily briefs. Keep each line crisp, concrete, and free of fluff.",
        "cheer": "Give a warm, playful, upbeat closing note praising today's actual progress in a cute companion tone.",
    },
}


def get_lang(cfg: Dict[str, Any]) -> str:
    return "en" if str(cfg.get("ui_lang") or "zh").lower() == "en" else "zh"


def get_prompt_rule(cfg: Dict[str, Any], kind: str) -> str:
    lang = get_lang(cfg)
    key_map = {
        "summary": ("summary_prompt_template_en", "summary_prompt_template"),
        "brief": ("brief_prompt_template_en", "brief_prompt_template"),
        "weekly": ("weekly_prompt_template_en", "weekly_prompt_template"),
        "cheer": ("cheer_prompt_template_en", "cheer_prompt_template"),
    }
    en_k, zh_k = key_map[kind]
    if lang == "en":
        return (cfg.get(en_k) or DEFAULT_PROMPTS["en"][kind]).strip()
    return (cfg.get(zh_k) or DEFAULT_PROMPTS["zh"][kind]).strip()


def build_agent_prompt(
    digest_path: Path,
    cutoff_start: datetime.datetime,
    cutoff_end: datetime.datetime,
    reason: str,
    cfg: Dict[str, Any],
    account: Optional[str] = None,
) -> str:
    acc = account or fetch_current_account()
    tag = cfg.get("summary_tag", "daily-work-summary")
    cutoff_iso = cutoff_end.isoformat(timespec="seconds")
    lang = get_lang(cfg)
    summary_rule = get_prompt_rule(cfg, "summary")
    brief_rule = get_prompt_rule(cfg, "brief")
    cheer_enabled = bool(cfg.get("enable_cheer_quote", True))
    cheer_tmpl = get_prompt_rule(cfg, "cheer")
    if lang == "en":
        cheer_rule = (
            f"Generate a `cheer_quote` for each logical day ({cheer_tmpl})."
            if cheer_enabled
            else 'Leave `cheer_quote` as an empty string `""`.'
        )
    else:
        cheer_rule = (
            f"并为每个逻辑日生成一句 `cheer_quote`（{cheer_tmpl}）。"
            if cheer_enabled
            else "不需要生成 `cheer_quote`（设为空字符串 `\"\"`）。"
        )
    staging_path = BASE_DIR / "pending_result.json"
    archive_step = (
        f"\n3) `{sys.executable} \"{Path(__file__).resolve()}\" --archive-self`"
        if cfg.get("auto_archive_summary_conv")
        else ""
    )
    return (
        f"[{tag}] Read `{digest_path}` (window: {cutoff_start.strftime('%Y-%m-%d %H:%M')} -> "
        f"{cutoff_end.strftime('%Y-%m-%d %H:%M')}, trigger: {reason}).\n\n"
        f"总结要求：\n1. {summary_rule}\n2. 为每个逻辑日生成 `brief_summary`（{brief_rule}）。\n3. {cheer_rule}\n"
        f"4. 若条目带有 `ExistingSummary`，请将其与本次新增对话合并重写为一份连贯精炼的总结，不要重复拼接。\n\n"
        f"请将结果写为合法 JSON 到 `{staging_path}`，结构如下：\n"
        f'{{"days": {{"YYYY-MM-DD": {{"entries": [{{"conversation_id": "...", "title": "...", '
        f'"project": "...", "archived": false, "first_ts": "...", "first_hm": "YYYY-MM-DD HH:MM", '
        f'"last_ts": "...", "last_hm": "YYYY-MM-DD HH:MM", "turn_count": 3, '
        f'"summary": "第一阶段做了什么\\n第二阶段做了什么"}}], "brief_summary": "第一件事\\n第二件事\\n第三件事", "cheer_quote": "..."}}}}}}\n\n'
        f"写入成功后依次执行：\n"
        f"1) `{sys.executable} \"{Path(__file__).resolve()}\" --account \"{acc}\" --ingest \"{staging_path}\"`\n"
        f"2) `{sys.executable} \"{Path(__file__).resolve()}\" --account \"{acc}\" --commit \"{cutoff_iso}\"`{archive_step}"
    )


def archive_current_conversation() -> None:
    ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
    cid = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "")
    if not ls_addr or not cid:
        return
    payload = json.dumps({"conversationId": cid, "annotations": {"archived": True}}).encode("utf-8")
    req = urllib.request.Request(
        f"http://{ls_addr}/product.v1.ConversationService/UpdateConversation",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=5):
        pass


def run_third_party_api_summary(
    digest_path: Path,
    cutoff_start: datetime.datetime,
    cutoff_end: datetime.datetime,
    cfg: Dict[str, Any],
    account: Optional[str] = None,
    advance_watermark: bool = True,
) -> List[str]:
    """Call an OpenAI-compatible chat completions API directly and ingest the JSON result."""
    base_url = (cfg.get("api_base_url") or "").strip().rstrip("/")
    api_key = (cfg.get("api_key") or "").strip()
    model = (cfg.get("api_model") or "gpt-4o-mini").strip()
    if not base_url or not api_key:
        raise RuntimeError("第三方 API 的 Base URL 或 API Key 未配置。")

    endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    digest_text = digest_path.read_text(encoding="utf-8")
    lang = get_lang(cfg)
    summary_rule = get_prompt_rule(cfg, "summary")
    brief_rule = get_prompt_rule(cfg, "brief")
    cheer_enabled = bool(cfg.get("enable_cheer_quote", True))
    cheer_tmpl = get_prompt_rule(cfg, "cheer")
    if lang == "en":
        cheer_rule = (
            f"Generate a `cheer_quote` for each logical day ({cheer_tmpl})."
            if cheer_enabled
            else 'Leave `cheer_quote` as `""`.'
        )
        sys_prompt = (
            "You are a daily work summary assistant. Output strictly valid JSON only, no markdown fences or extra text.\n"
            f"1. {summary_rule}\n2. Generate `brief_summary` per day ({brief_rule}).\n3. {cheer_rule}\n"
            'Schema: {"days": {"YYYY-MM-DD": {"entries": [{"conversation_id": "...", "title": "...", '
            '"project": "...", "archived": false, "last_ts": "...", "last_hm": "YYYY-MM-DD HH:MM", '
            '"summary": "Line 1\\nLine 2"}], "brief_summary": "Action 1\\nAction 2", "cheer_quote": "..."}}}'
        )
    else:
        cheer_rule = (
            f"并为每个逻辑日生成一句 `cheer_quote`（{cheer_tmpl}）。"
            if cheer_enabled
            else '不需要生成 `cheer_quote`（设为空字符串 `""`）。'
        )
        sys_prompt = (
            "你是工作日报总结助手。请严格只输出合法 JSON，不要包含 Markdown 代码块或其他多余文字。\n"
            f"1. {summary_rule}\n2. 为每个逻辑日生成 `brief_summary`（{brief_rule}）。\n3. {cheer_rule}\n"
            '输出格式：{"days": {"YYYY-MM-DD": {"entries": [{"conversation_id": "...", "title": "...", '
            '"project": "...", "archived": false, "last_ts": "...", "last_hm": "YYYY-MM-DD HH:MM", '
            '"summary": "第一句\\n第二句"}], "brief_summary": "第一件事\\n第二件事", "cheer_quote": "..."}}}'
        )
    req_body = json.dumps(
        {
            "model": model,
            "temperature": 0.3,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": digest_text},
            ],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=req_body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        raw = json.loads(resp.read().decode("utf-8"))

    content = raw["choices"][0]["message"]["content"].strip()
    # Strip optional ```json ... ``` wrapper if model included it.
    match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", content, re.DOTALL)
    json_str = match.group(1) if match else content
    acc = account or fetch_current_account()
    parsed = json.loads(json_str)
    days = upsert_summary_results(parsed, cfg, acc)
    if advance_watermark:
        acc_state = load_account_state(acc)
        save_account_state(
            acc,
            {
                **acc_state,
                "last_cutoff_iso": cutoff_end.isoformat(timespec="seconds"),
                "last_summary_date": cutoff_end.date().isoformat(),
                "updated_at": datetime.datetime.now(get_local_tz(cfg)).isoformat(timespec="seconds"),
            },
        )
    return days


ANTIGRAVITY_MODEL_EFFORTS = {
    "gemini-helium": ("low", "medium", "high", "xhigh"),
    "gemini-4-hydrogen": ("low", "medium", "high", "xhigh"),
    "gemini-4-neon": ("low", "medium", "high", "xhigh"),
    "gemini-4-carbon": ("low", "medium", "high"),
    "claude-sonnet-5-5": ("low", "medium", "high"),
    "claude-opus-5-5": ("low", "medium", "high"),
}


def resolve_antigravity_model(cfg: Dict[str, Any]) -> str:
    base = str(cfg.get("antigravity_model") or "gemini-helium").strip()
    effort = str(cfg.get("antigravity_effort") or "medium").strip().lower()
    if not base:
        return "flash"
    if base in ANTIGRAVITY_MODEL_EFFORTS:
        allowed = ANTIGRAVITY_MODEL_EFFORTS[base]
        eff = effort if effort in allowed else ("high" if effort == "xhigh" else allowed[0])
        return f"{base}-{eff}"
    return base


def trigger_agent_conversation(prompt: str, tag: str) -> None:
    agentapi_bin = shutil.which("agentapi")
    if agentapi_bin:
        subprocess.run([agentapi_bin, "new-conversation", "--", prompt], check=True)
        return

    ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
    if not ls_addr:
        raise RuntimeError("Neither 'agentapi' nor ANTIGRAVITY_LS_ADDRESS is available.")

    cfg = load_json(CONFIG_PATH, {})
    model_id = resolve_antigravity_model(cfg)
    payload = json.dumps(
        {
            "title": f"Daily Work Summary ({datetime.date.today().isoformat()})",
            "model": model_id,
            "tags": [tag],
            "prompt": [{"text": prompt}],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"http://{ls_addr}/product.v1.ConversationService/CreateConversation",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=15) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"CreateConversation failed with HTTP {resp.status}")


def prepare_summary_payload(force: bool = True, account: Optional[str] = None) -> Dict[str, Any]:
    cfg = load_json(CONFIG_PATH, {})
    tz = get_local_tz(cfg)
    now_local = datetime.datetime.now(tz)
    acc = account or fetch_current_account()
    state = load_account_state(acc)
    last_cutoff_raw = state.get("last_cutoff_iso")
    last_cutoff = parse_iso_dt(last_cutoff_raw, tz).astimezone(tz) if last_cutoff_raw else None

    if force:
        should_run, reason = True, "manual_early_summary"
        cutoff_end = now_local
    else:
        should_run, reason = should_trigger_scheduled(now_local, last_cutoff, cfg)
        today_target = now_local.replace(
            hour=int(cfg.get("target_hour", 18)),
            minute=int(cfg.get("target_minute", 0)),
            second=0,
            microsecond=0,
        )
        cutoff_end = min(now_local, today_target)

    if not should_run:
        return {"should_run": False, "reason": reason, "account": acc}

    cutoff_start = last_cutoff or (cutoff_end - datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    brain_dir = Path(cfg.get("brain_dir", str(Path.home() / ".gemini" / "antigravity" / "brain")))
    conversations, total_turns = extract_conversations(brain_dir, cutoff_start, cutoff_end, cfg)
    if not conversations:
        if not force:
            save_account_state(
                acc,
                {
                    **state,
                    "last_cutoff_iso": cutoff_end.isoformat(timespec="seconds"),
                    "last_summary_date": cutoff_end.date().isoformat(),
                    "updated_at": now_local.isoformat(timespec="seconds"),
                },
            )
        return {
            "should_run": False,
            "reason": "no_new_conversations",
            "account": acc,
            "window_start": cutoff_start.isoformat(timespec="seconds"),
            "window_end": cutoff_end.isoformat(timespec="seconds"),
        }

    digest_path = write_digest(conversations, cutoff_start, cutoff_end, int(cfg.get("max_total_chars", 40000)), cfg, acc)
    prompt = build_agent_prompt(digest_path, cutoff_start, cutoff_end, reason, cfg, acc)
    return {
        "should_run": True,
        "reason": reason,
        "account": acc,
        "window_start": cutoff_start.isoformat(timespec="seconds"),
        "window_end": cutoff_end.isoformat(timespec="seconds"),
        "conversation_count": len(conversations),
        "turn_count": total_turns,
        "digest_path": str(digest_path),
        "prompt": prompt,
        "tag": cfg.get("summary_tag", "daily-work-summary"),
    }


def prepare_backfill_payload(days_back: int, all_history: bool = False, account: Optional[str] = None) -> Dict[str, Any]:
    """Extract unsummarized historical conversations from past N days or all history."""
    cfg = load_json(CONFIG_PATH, {})
    tz = get_local_tz(cfg)
    now_local = datetime.datetime.now(tz)
    acc = account or fetch_current_account()
    if all_history:
        cutoff_start = datetime.datetime(2000, 1, 1, 0, 0, 0, tzinfo=tz)
        scope_label = "all unsummarized history"
        reason_tag = "backfill_all"
    else:
        cutoff_start = (now_local - datetime.timedelta(days=max(1, int(days_back)))).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        scope_label = f"past {days_back} days"
        reason_tag = f"backfill_{days_back}_days"
    brain_dir = Path(cfg.get("brain_dir", str(Path.home() / ".gemini" / "antigravity" / "brain")))
    all_convs, total_turns = extract_conversations(brain_dir, cutoff_start, now_local, cfg)

    # Skip (logical_day, conversation_id) pairs that already exist in summaries_store.json.
    store = load_store(cfg, acc)
    existing_pairs = set()
    for dk, dobj in (store.get("days") or {}).items():
        for e in dobj.get("entries", []):
            existing_pairs.add((dk, e.get("conversation_id")))

    convs = [c for c in all_convs if (c["logical_day"], c["conversation_id"]) not in existing_pairs]
    if not convs:
        return {"should_run": False, "reason": "no_unsummarized_history", "account": acc}

    digest_path = write_digest(convs, cutoff_start, now_local, int(cfg.get("max_total_chars", 40000)), cfg, acc)
    # Build prompt without advancing the forward watermark (--no-commit).
    tag = cfg.get("summary_tag", "daily-work-summary")
    lang = get_lang(cfg)
    summary_rule = get_prompt_rule(cfg, "summary")
    brief_rule = get_prompt_rule(cfg, "brief")
    cheer_enabled = bool(cfg.get("enable_cheer_quote", True))
    cheer_tmpl = get_prompt_rule(cfg, "cheer")
    cheer_rule = (
        (f"Generate `cheer_quote` per day ({cheer_tmpl})." if lang == "en" else f"并为每个逻辑日生成一句 `cheer_quote`（{cheer_tmpl}）。")
        if cheer_enabled
        else ('Leave `cheer_quote` as `""`.' if lang == "en" else '不需要生成 `cheer_quote`（设为空字符串 `""`）。')
    )
    staging_path = BASE_DIR / "pending_backfill.json"
    prompt = (
        f"[{tag}] Read `{digest_path}` (historical backfill: {scope_label}).\n\n"
        f"总结要求：\n1. {summary_rule}\n2. 为每个逻辑日生成 `brief_summary`（{brief_rule}）。\n3. {cheer_rule}\n\n"
        f"请将结果写为合法 JSON 到 `{staging_path}`，结构如下：\n"
        f'{{"days": {{"YYYY-MM-DD": {{"entries": [{{"conversation_id": "...", "title": "...", '
        f'"project": "...", "archived": false, "first_ts": "...", "first_hm": "YYYY-MM-DD HH:MM", '
        f'"last_ts": "...", "last_hm": "YYYY-MM-DD HH:MM", "turn_count": 3, '
        f'"summary": "第一句\\n第二句"}}], "brief_summary": "第一件事\\n第二件事", "cheer_quote": "..."}}}}}}\n\n'
        f"写入成功后执行：\n"
        f"`{sys.executable} \"{Path(__file__).resolve()}\" --account \"{acc}\" --ingest \"{staging_path}\"`"
    )
    return {
        "should_run": True,
        "reason": reason_tag,
        "account": acc,
        "window_start": cutoff_start.isoformat(timespec="seconds"),
        "window_end": now_local.isoformat(timespec="seconds"),
        "conversation_count": len(convs),
        "turn_count": total_turns,
        "digest_path": str(digest_path),
        "prompt": prompt,
        "tag": tag,
    }


def regen_day_brief(day_key: str, cfg: Dict[str, Any], account: Optional[str] = None) -> Dict[str, Any]:
    """Regenerate only brief_summary for a single logical day from its existing entries."""
    acc = account or fetch_current_account()
    store = load_store(cfg, acc)
    day_obj = (store.get("days") or {}).get(day_key)
    if not day_obj or not day_obj.get("entries"):
        return {"status": "empty", "message": f"{day_key} 暂无已总结的对话条目。"}

    entries = sorted(day_obj.get("entries", []), key=lambda e: e.get("first_ts") or e.get("last_ts") or "")
    lines = [f"# {day_key} 当日全部对话总结（共 {len(entries)} 个）", ""]
    for e in entries:
        t1 = (e.get("first_hm") or "")[11:16]
        t2 = (e.get("last_hm") or "")[11:16]
        tr = f"{t1}~{t2}" if t1 and t1 != t2 else t2
        lines.append(f"- [{e.get('project', '默认工作区')}] {e.get('title', '')}（{e.get('turn_count', 1)}次, {tr}）：")
        for s in (e.get("summary") or "").splitlines():
            if s.strip():
                lines.append(f"  {s.strip()}")
    source_text = "\n".join(lines)
    brief_rule = get_prompt_rule(cfg, "brief")

    if cfg.get("api_provider") == "openai":
        base_url = (cfg.get("api_base_url") or "").strip().rstrip("/")
        api_key = (cfg.get("api_key") or "").strip()
        model = (cfg.get("api_model") or "gpt-4o-mini").strip()
        if not base_url or not api_key:
            raise RuntimeError("第三方 API 的 Base URL 或 API Key 未配置。")
        endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        sys_prompt = (
            "你是工作日报精简总结助手。请只输出最终的每日精简总结纯文本，不要输出 JSON、不要输出 Markdown 标题或引号。\n"
            f"要求：{brief_rule}"
        )
        req_body = json.dumps(
            {
                "model": model,
                "temperature": 0.3,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": source_text},
                ],
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=req_body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=90) as resp:
            resp_json = json.loads(resp.read().decode("utf-8"))
        new_brief = resp_json["choices"][0]["message"]["content"].strip()
        ingest_day_brief(day_key, new_brief, cfg, acc)
        return {"status": "done", "logical_day": day_key}

    brief_src = BASE_DIR / "latest_brief_source.md"
    brief_src.write_text(source_text, encoding="utf-8")
    staging = BASE_DIR / "pending_brief.json"
    tag = cfg.get("summary_tag", "daily-work-summary")
    archive_step = (
        f"\n2) `{sys.executable} \"{Path(__file__).resolve()}\" --archive-self`"
        if cfg.get("auto_archive_summary_conv")
        else ""
    )
    prompt = (
        f"[{tag}] Read `{brief_src}` and regenerate `brief_summary` for `{day_key}`.\n\n"
        f"要求：{brief_rule}\n\n"
        f"请将结果写为合法 JSON 到 `{staging}`，格式：`{{\"logical_day\": \"{day_key}\", \"brief_summary\": \"第一件事\\n第二件事\"}}`\n\n"
        f"写入成功后执行：\n"
        f"1) `{sys.executable} \"{Path(__file__).resolve()}\" --account \"{acc}\" --ingest-brief \"{staging}\"`{archive_step}"
    )
    trigger_agent_conversation(prompt, tag)
    return {"status": "ok", "logical_day": day_key}


def ingest_day_brief(day_key: str, new_brief: str, cfg: Dict[str, Any], account: Optional[str] = None) -> None:
    acc = account or fetch_current_account()
    store = load_store(cfg, acc)
    day_obj = (store.get("days") or {}).get(day_key)
    if not day_obj:
        return
    clean = (new_brief or "").strip()
    if not clean:
        return
    day_obj["brief_summary"] = clean
    day_obj["original_brief_summary"] = clean
    day_obj["brief_edited"] = False
    now_iso = datetime.datetime.now(get_local_tz(cfg)).isoformat(timespec="seconds")
    store["updated_at"] = now_iso
    store["last_ingest"] = {"ts": now_iso, "days": [day_key], "entry_count": 1, "kind": "brief"}
    export_day_markdown(day_key, day_obj, resolve_workspace_dir(cfg, acc))
    save_json(get_store_path(cfg, acc), store)


def iso_week_key(day_str: str) -> str:
    d = datetime.date.fromisoformat(day_str)
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def period_date_range(kind: str, period_key: str) -> Tuple[str, str]:
    if kind == "weekly":
        y_s, w_s = period_key.split("-W")
        mon = datetime.date.fromisocalendar(int(y_s), int(w_s), 1)
        sun = mon + datetime.timedelta(days=6)
        return mon.isoformat(), sun.isoformat()
    y_s, m_s = period_key.split("-")
    y, m = int(y_s), int(m_s)
    start = datetime.date(y, m, 1)
    nxt = datetime.date(y + 1, 1, 1) if m == 12 else datetime.date(y, m + 1, 1)
    end = nxt - datetime.timedelta(days=1)
    return start.isoformat(), end.isoformat()


def export_period_markdown(kind: str, period_obj: Dict[str, Any], output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    key = period_obj["key"]
    prefix = "weekly" if kind == "weekly" else "monthly"
    label = f"{key} 周报（{period_obj.get('start_date', '')} ~ {period_obj.get('end_date', '')}）" if kind == "weekly" else f"{key} 月报"
    out_file = output_dir / f"{prefix}-{key}.md"
    lines = [
        f"# {label}",
        "",
        f"> 覆盖活跃天数：{period_obj.get('day_count', 0)} 天 · 对话条目：{period_obj.get('conv_count', 0)} 条",
        "",
    ]
    for s in (period_obj.get("summary") or "").splitlines():
        if s.strip():
            lines.append(s.strip())
    lines.append("")
    out_file.write_text("\n".join(lines), encoding="utf-8")
    return out_file


def collect_period_days(store: Dict[str, Any], kind: str, period_key: str) -> List[Tuple[str, Dict[str, Any]]]:
    matched = []
    for dk, dobj in sorted((store.get("days") or {}).items()):
        if not (dobj.get("entries") or dobj.get("brief_summary")):
            continue
        k = iso_week_key(dk) if kind == "weekly" else dk[:7]
        if k == period_key:
            matched.append((dk, dobj))
    return matched


def ingest_period_summary(kind: str, period_key: str, summary_text: str, cfg: Dict[str, Any], account: Optional[str] = None) -> None:
    if kind not in ("weekly", "monthly") or not period_key:
        return
    clean = (summary_text or "").strip()
    if not clean:
        return
    acc = account or fetch_current_account()
    store = load_store(cfg, acc)
    matched = collect_period_days(store, kind, period_key)
    start_d, end_d = period_date_range(kind, period_key)
    now_iso = datetime.datetime.now(get_local_tz(cfg)).isoformat(timespec="seconds")
    periods = store.setdefault("periods", {})
    bucket = periods.setdefault(kind, {})
    period_obj = {
        "key": period_key,
        "start_date": start_d,
        "end_date": end_d,
        "day_count": len(matched),
        "conv_count": sum(len(d.get("entries", [])) for _, d in matched),
        "summary": clean,
        "original_summary": clean,
        "edited": False,
        "updated_at": now_iso,
    }
    bucket[period_key] = period_obj
    store["updated_at"] = now_iso
    store["last_ingest"] = {"ts": now_iso, "days": [period_key], "entry_count": 1, "kind": kind}
    export_period_markdown(kind, period_obj, resolve_workspace_dir(cfg, acc))
    save_json(get_store_path(cfg, acc), store)


def generate_period_summary(kind: str, period_key: str, cfg: Dict[str, Any], account: Optional[str] = None) -> Dict[str, Any]:
    if kind not in ("weekly", "monthly"):
        return {"status": "error", "message": "无效的周期类型。"}
    acc = account or fetch_current_account()
    store = load_store(cfg, acc)
    matched = collect_period_days(store, kind, period_key)
    if not matched:
        return {"status": "empty", "message": f"{period_key} 暂无已总结的日报数据。"}

    start_d, end_d = period_date_range(kind, period_key)
    kind_cn = "周报" if kind == "weekly" else "月报"
    lines = [f"# {period_key} {kind_cn}素材（{start_d} ~ {end_d}，共 {len(matched)} 天活跃）", ""]
    proj_counts: Dict[str, int] = {}
    for dk, dobj in matched:
        entries = dobj.get("entries", [])
        for e in entries:
            p = e.get("project") or "默认工作区"
            proj_counts[p] = proj_counts.get(p, 0) + 1
        lines.append(f"## {dk}（{len(entries)} 个对话）")
        brief = (dobj.get("brief_summary") or "").strip()
        if brief:
            lines.append(brief)
        else:
            for e in entries:
                lines.append(f"- [{e.get('project', '默认工作区')}] {e.get('title', '')}：{(e.get('summary') or '').replace(chr(10), ' ')}")
        lines.append("")
    if proj_counts:
        top_projs = ", ".join(f"{k}({v})" for k, v in sorted(proj_counts.items(), key=lambda x: -x[1])[:8])
        lines.insert(2, f"主要活跃项目分布：{top_projs}")
        lines.insert(3, "")
    source_text = "\n".join(lines)

    weekly_rule = get_prompt_rule(cfg, "weekly")
    if get_lang(cfg) == "en":
        rule = weekly_rule if kind == "weekly" else f"Summarize the full month's key outcomes (style: {weekly_rule}, expand to 4~8 lines if appropriate)."
    else:
        rule = weekly_rule if kind == "weekly" else f"请按月度维度汇总全月主线成果（风格参考：{weekly_rule}，可适当扩充至 4~8 条）。"

    if cfg.get("api_provider") == "openai":
        base_url = (cfg.get("api_base_url") or "").strip().rstrip("/")
        api_key = (cfg.get("api_key") or "").strip()
        model = (cfg.get("api_model") or "gpt-4o-mini").strip()
        if not base_url or not api_key:
            raise RuntimeError("第三方 API 的 Base URL 或 API Key 未配置。")
        endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        sys_prompt = (
            f"你是工作{kind_cn}汇总助手。请只输出最终{kind_cn}纯文本，不要输出 JSON、Markdown 标题或多余解释。\n"
            f"要求：{rule}"
        )
        req_body = json.dumps(
            {
                "model": model,
                "temperature": 0.3,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": source_text},
                ],
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=req_body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=90) as resp:
            resp_json = json.loads(resp.read().decode("utf-8"))
        summary_text = resp_json["choices"][0]["message"]["content"].strip()
        ingest_period_summary(kind, period_key, summary_text, cfg, acc)
        return {"status": "done", "kind": kind, "key": period_key}

    src_path = BASE_DIR / "latest_period_source.md"
    src_path.write_text(source_text, encoding="utf-8")
    staging = BASE_DIR / "pending_period.json"
    tag = cfg.get("summary_tag", "daily-work-summary")
    archive_step = (
        f"\n2) `{sys.executable} \"{Path(__file__).resolve()}\" --archive-self`"
        if cfg.get("auto_archive_summary_conv")
        else ""
    )
    prompt = (
        f"[{tag}] Read `{src_path}` and generate `{kind}` summary for `{period_key}` ({start_d} ~ {end_d}).\n\n"
        f"要求：{rule}\n\n"
        f"请将结果写为合法 JSON 到 `{staging}`，格式：`{{\"kind\": \"{kind}\", \"key\": \"{period_key}\", \"summary\": \"第一条\\n第二条\"}}`\n\n"
        f"写入成功后执行：\n"
        f"1) `{sys.executable} \"{Path(__file__).resolve()}\" --account \"{acc}\" --ingest-period \"{staging}\"`{archive_step}"
    )
    trigger_agent_conversation(prompt, tag)
    return {"status": "ok", "kind": kind, "key": period_key}


def check_and_run_auto_weekly(cfg: Dict[str, Any], account: Optional[str] = None) -> Dict[str, Any]:
    if not cfg.get("enable_auto_weekly", False):
        return {"triggered": False, "reason": "disabled"}
    tz = get_local_tz(cfg)
    now_local = datetime.datetime.now(tz)
    today = now_local.date()
    target_h = int(cfg.get("target_hour", 9))
    target_m = int(cfg.get("target_minute", 0))
    monday_date = today - datetime.timedelta(days=today.weekday())
    monday_target = datetime.datetime.combine(monday_date, datetime.time(target_h, target_m), tzinfo=tz)
    if now_local < monday_target:
        return {"triggered": False, "reason": "waiting_for_monday_target_time"}

    acc = account or fetch_current_account()
    state = load_account_state(acc)
    last_cutoff_raw = state.get("last_cutoff_iso")
    if not last_cutoff_raw:
        return {"triggered": False, "reason": "waiting_for_monday_daily_summary"}
    try:
        last_cutoff = parse_iso_dt(last_cutoff_raw, tz).astimezone(tz)
    except Exception:
        return {"triggered": False, "reason": "invalid_last_cutoff"}
    if last_cutoff < monday_target:
        return {"triggered": False, "reason": "waiting_for_monday_daily_summary"}

    prev_week_date = today - datetime.timedelta(days=7)
    prev_week_key = iso_week_key(prev_week_date.isoformat())
    store = load_store(cfg, acc)
    existing = ((store.get("periods") or {}).get("weekly") or {}).get(prev_week_key)
    if existing and (existing.get("summary") or "").strip():
        return {"triggered": False, "reason": "already_exists", "key": prev_week_key}
    if not collect_period_days(store, "weekly", prev_week_key):
        return {"triggered": False, "reason": "no_days_in_prev_week", "key": prev_week_key}

    last_auto_w = state.get("auto_weekly_triggered_key")
    last_auto_ts = state.get("auto_weekly_triggered_at", "")
    if last_auto_w == prev_week_key and last_auto_ts:
        try:
            prev_dt = parse_iso_dt(last_auto_ts, tz)
            if (now_local - prev_dt).total_seconds() < 3600:
                return {"triggered": False, "reason": "recently_triggered", "key": prev_week_key}
        except Exception:
            pass

    state["auto_weekly_triggered_key"] = prev_week_key
    state["auto_weekly_triggered_at"] = now_local.isoformat(timespec="seconds")
    save_account_state(acc, state)
    res = generate_period_summary("weekly", prev_week_key, cfg, acc)
    return {"triggered": True, "key": prev_week_key, "account": acc, "result": res}


def main() -> int:
    parser = argparse.ArgumentParser(description="Daily Antigravity work summary gate & store.")
    parser.add_argument("--force", action="store_true", help="Trigger early summary immediately.")
    parser.add_argument("--extract-only", action="store_true", help="Extract digest and print metadata.")
    parser.add_argument("--backfill-days", type=int, default=0, help="Backfill unsummarized history from past N days.")
    parser.add_argument("--backfill-all", action="store_true", help="Backfill all unsummarized history.")
    parser.add_argument("--regen-brief", metavar="YYYY-MM-DD", help="Regenerate brief_summary for a single logical day.")
    parser.add_argument("--ingest-brief", metavar="JSON_FILE", help="Ingest single-day regenerated brief_summary.")
    parser.add_argument("--period-kind", choices=["weekly", "monthly"], help="Generate weekly or monthly summary.")
    parser.add_argument("--period-key", metavar="KEY", help="Target period key (YYYY-WXX or YYYY-MM).")
    parser.add_argument("--ingest-period", metavar="JSON_FILE", help="Ingest generated weekly/monthly summary JSON.")
    parser.add_argument("--check-auto-weekly", action="store_true", help="Auto-generate previous week's summary if enabled and missing.")
    parser.add_argument("--account", metavar="EMAIL", help="Explicit Antigravity account email/key.")
    parser.add_argument("--ingest", metavar="JSON_FILE", help="Ingest AI summary JSON into store & MD.")
    parser.add_argument("--commit", metavar="ISO_TS", help="Advance watermark timestamp.")
    parser.add_argument("--archive-self", action="store_true", help="Archive current ANTIGRAVITY_CONVERSATION_ID.")
    args = parser.parse_args()

    cfg = load_json(CONFIG_PATH, {})
    tz = get_local_tz(cfg)
    acc = (args.account or "").strip() or fetch_current_account()

    if args.archive_self:
        archive_current_conversation()
        return 0

    if args.ingest_brief:
        data = load_json(Path(args.ingest_brief), {})
        ingest_day_brief(str(data.get("logical_day", "")), str(data.get("brief_summary", "")), cfg, acc)
        print(f"Ingested brief: {data.get('logical_day', '')}")
        return 0

    if args.ingest_period:
        data = load_json(Path(args.ingest_period), {})
        ingest_period_summary(str(data.get("kind", "")), str(data.get("key", "")), str(data.get("summary", "")), cfg, acc)
        print(f"Ingested period: {data.get('kind', '')} {data.get('key', '')}")
        return 0

    if args.period_kind and args.period_key:
        res = generate_period_summary(args.period_kind, args.period_key.strip(), cfg, acc)
        print(json.dumps(res, ensure_ascii=False))
        return 0

    if args.check_auto_weekly:
        res = check_and_run_auto_weekly(cfg, acc)
        print(json.dumps(res, ensure_ascii=False))
        return 0

    if args.regen_brief:
        res = regen_day_brief(args.regen_brief.strip(), cfg, acc)
        print(json.dumps(res, ensure_ascii=False))
        return 0

    if args.ingest:
        data = load_json(Path(args.ingest), {})
        days = upsert_summary_results(data, cfg, acc)
        print(f"Ingested days: {', '.join(days)}")
        return 0

    if args.commit:
        cutoff_dt = parse_iso_dt(args.commit, tz).astimezone(tz)
        acc_state = load_account_state(acc)
        save_account_state(
            acc,
            {
                **acc_state,
                "last_cutoff_iso": cutoff_dt.isoformat(timespec="seconds"),
                "last_summary_date": cutoff_dt.date().isoformat(),
                "updated_at": datetime.datetime.now(tz).isoformat(timespec="seconds"),
            },
        )
        print(f"Committed watermark ({acc}): {cutoff_dt.isoformat(timespec='seconds')}")
        return 0

    if args.backfill_all or args.backfill_days > 0:
        payload = prepare_backfill_payload(args.backfill_days, all_history=bool(args.backfill_all), account=acc)
        if not payload.get("should_run"):
            if args.extract_only:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if args.extract_only:
            print(json.dumps({k: v for k, v in payload.items() if k != "prompt"}, ensure_ascii=False, indent=2))
            return 0
        if cfg.get("api_provider") == "openai":
            days = run_third_party_api_summary(
                Path(payload["digest_path"]),
                parse_iso_dt(payload["window_start"], tz).astimezone(tz),
                parse_iso_dt(payload["window_end"], tz).astimezone(tz),
                cfg,
                account=acc,
                advance_watermark=False,
            )
            print(f"Backfilled days via API: {', '.join(days)}")
            return 0
        trigger_agent_conversation(payload["prompt"], payload["tag"])
        return 0

    payload = prepare_summary_payload(force=bool(args.force or args.extract_only), account=acc)
    if not payload.get("should_run"):
        if args.extract_only:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if args.extract_only:
        print(json.dumps({k: v for k, v in payload.items() if k != "prompt"}, ensure_ascii=False, indent=2))
        return 0

    if cfg.get("api_provider") == "openai":
        days = run_third_party_api_summary(
            Path(payload["digest_path"]),
            parse_iso_dt(payload["window_start"], tz).astimezone(tz),
            parse_iso_dt(payload["window_end"], tz).astimezone(tz),
            cfg,
            account=acc,
            advance_watermark=True,
        )
        print(f"Third-party API summarized days: {', '.join(days)}")
        return 0

    trigger_agent_conversation(payload["prompt"], payload["tag"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

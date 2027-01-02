"""What `helper list`, `show`, `stats`, `export`, `mark` and `sync-notion` print (spec 11)."""

from __future__ import annotations

import csv
import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any, Optional

from ..ats import job_id_key, normalize_url, site_job_key
from ..companies import norm_title, same_company
from ..config import Paths, env_value
from ..errors import HelperError
from ..models import Config
from . import repo
from .db import APPLICATION_COLUMNS, LOCAL_ONLY_STATUSES, SUBMITTED_STATUSES, connect, init_db


def open_db(paths: Paths, cfg: Config) -> sqlite3.Connection:
    db = paths.db(cfg)
    init_db(db)  # creates or migrates
    return connect(db)


def notion_state(row: sqlite3.Row) -> str:
    if row["notion_page_id"] and row["notion_synced"]:
        return "synced"
    if row["status"] in LOCAL_ONLY_STATUSES and not row["notion_page_id"]:
        return "-"
    return "pending"


def _cut(text: Optional[str], width: int) -> str:
    text = text or ""
    return text if len(text) <= width else text[: width - 3] + "..."


def format_list(rows: list[sqlite3.Row], total: int) -> str:
    if not rows:
        return "No applications yet."
    lines = [f"{'id':>5}  {'applied':<10}  {'status':<20}  {'company':<22}  {'role':<44}  {'ats':<15}  notion"]
    for r in rows:
        lines.append(f"{r['id']:>5}  {(r['date_applied'] or '')[:10]:<10}  {r['status']:<20}  {_cut(r['company'], 22):<22}  "
                     f"{_cut(r['role_title'], 44):<44}  {(r['ats'] or ''):<15}  {notion_state(r)}")
    if total > len(rows):
        lines.append(f"... {len(rows)} of {total}. Use --limit or --all, --status or --company.")
    return "\n".join(lines)


def format_show(row: sqlite3.Row, history: list[sqlite3.Row], paths: Paths) -> str:
    lines = [f"#{row['id']} {row['company']}: {row['role_title']}"]
    for key in APPLICATION_COLUMNS[1:]:
        value = row[key]
        if value in (None, "") or key in ("company", "role_title"):
            continue
        if key in ("projects_used", "flags"):
            try:
                value = ", ".join(json.loads(value)) if key == "projects_used" else "\n      ".join(json.loads(value))
            except (ValueError, TypeError):
                pass
        if key == "notion_page_id":
            value = f"{value}  (https://www.notion.so/{str(value).replace('-', '')})"
        lines.append(f"  {key}: {value}")
    if row["run_id"]:
        lines.append(f"  run folder: {paths.runs.relative_to(paths.root) / row['run_id']}")
    lines.append(f"  notion: {notion_state(row)}")
    lines.append("  history:")
    lines += [f"    {h['changed_at']}  {h['status']}{'  (' + h['note'] + ')' if h['note'] else ''}" for h in history]
    return "\n".join(lines)


def format_stats(stats: dict[str, Any]) -> str:
    lines = [f"Applications: {stats['total']} tracked, {stats['sent']} sent"]
    lines.append("Sent per week (week starting):")
    peak = max(stats["per_week"].values() or [0]) or 1
    for week, n in stats["per_week"].items():
        lines.append(f"  {week}  {n:>4}  {'#' * round(30 * n / peak)}")
    lines.append("By ATS (sent): " + (", ".join(f"{k} {v}" for k, v in stats["by_ats"].items()) or "none"))
    lines.append("By status: " + (", ".join(f"{k} {v}" for k, v in stats["by_status"].items()) or "none"))
    return "\n".join(lines)


def export_csv(conn: sqlite3.Connection, path: Path) -> tuple[Path, int]:
    rows = conn.execute("SELECT * FROM applications ORDER BY id").fetchall()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(APPLICATION_COLUMNS)
        for r in rows:
            writer.writerow([r[c] for c in APPLICATION_COLUMNS])
    return path, len(rows)


def default_export_path(paths: Paths) -> Path:
    return paths.exports / f"applications_{date.today().isoformat()}.csv"


def notion_configured(paths: Paths) -> bool:
    return bool(env_value(paths, "NOTION_TOKEN") and env_value(paths, "NOTION_DATABASE_ID"))


def already_tracked(conn: sqlite3.Connection, *, company: str, role_title: str, applied_on: str,
                    job_url: Optional[str] = None, job_id: Optional[str] = None) -> Optional[sqlite3.Row]:
    """The tracker's row for this application: the same link or job number, else the same company and title sent within
    30 days of it with no number or link on one of them to tell the two apart."""
    site_key, link, number = site_job_key(job_url), normalize_url(job_url) or "", job_id_key(job_id)
    for row in conn.execute("SELECT * FROM applications ORDER BY id DESC"):
        theirs = job_id_key(row["job_id"])
        if site_key and site_key == site_job_key(row["job_url"]) or link and link == normalize_url(row["job_url"]):
            return row  # type: ignore[no-any-return]
        if not same_company(row["company"], company):
            continue
        if number and number == theirs:
            return row  # type: ignore[no-any-return]
        if norm_title(row["role_title"]) != norm_title(role_title) or number and theirs or link and row["job_url"]:
            continue
        try:
            days = (date.fromisoformat((row["date_applied"] or "")[:10]) - date.fromisoformat(applied_on)).days
        except ValueError:
            return row  # type: ignore[no-any-return]
        if abs(days) <= 30:
            return row  # type: ignore[no-any-return]
    return None


def add_sent(conn: sqlite3.Connection, *, company: str, role_title: str, applied_on: str, status: str = "applied",
             job_url: Optional[str] = None, job_id: Optional[str] = None, location: Optional[str] = None,
             note: str) -> int:
    """An application Vatsal sent himself that no run made, such as his Google, Amazon and Microsoft ones (2027-01-02:
    "i dont usually put them in notion, do it for me"). Its source is "vatsal", so his edits in Notion come back."""
    if status not in SUBMITTED_STATUSES:
        raise HelperError(f"'{status}' isn't a status of a sent application. Use one of: {', '.join(SUBMITTED_STATUSES)}")
    day = date.fromisoformat(applied_on).isoformat()  # raises ValueError on a bad date
    same = already_tracked(conn, company=company, role_title=role_title, applied_on=day, job_url=job_url, job_id=job_id)
    if same is not None:
        raise HelperError(f"that's already in the tracker: #{same['id']} {same['company']}, {same['role_title']} "
                          f"({same['status']}); `helper mark {same['id']} <status>` changes it")
    extra = {k: v for k, v in (("job_url", job_url), ("job_id", job_id), ("location", location)) if v}
    return repo.insert(conn, company=company, role_title=role_title, date_applied=day, status=status, source="vatsal",
                       history_note=note, **extra)


def push_one(paths: Paths, conn: sqlite3.Connection, app_id: int) -> str:
    """Send one row to Notion right away (after `helper mark`). A failure leaves it pending."""
    from .notion import client_from_env, load_mapping, sync

    row = repo.get(conn, app_id)
    if row["status"] in LOCAL_ONLY_STATUSES and not row["notion_page_id"]:
        return "Notion: not sent (helper writes to Notion only after you apply)."
    if not notion_configured(paths):
        return "Notion: not set up, so this row stays notion_pending."
    mapping = load_mapping(paths)
    try:
        report = sync(conn, client_from_env(paths, mapping), mapping, paths.root, pull=False, only_ids=[app_id])
    except HelperError as exc:
        return f"Notion: not synced ({exc}); `helper sync-notion` retries it."
    if report.created:
        return "Notion: added to your tracker."
    if report.updated:
        return "Notion: updated in your tracker."
    if report.failed:
        return f"Notion: failed ({report.failed[0][1]}); `helper sync-notion` retries it."
    return "Notion: nothing to send."

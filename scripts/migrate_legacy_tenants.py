"""Prepare a NEW Metan.iQ SQLite copy with explicitly assigned legacy plants.

Maintenance/offline tool, never an in-place migration. Default is dry-run;
execution requires the exact dry-run plan hash. Ownership must be externally
verified. Do not expose the output until auth/backup/tenant checks pass.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import uuid
from datetime import date

PRIMARY_KEYS = {"daily_entries": ("plant_id", "date", "feedstock_type"), "daily_hours": ("plant_id", "date"), "month_meta": ("plant_id", "year", "month")}
TABLES = {
    "daily_entries": {"plant_id", "date", "feedstock_type", "qty_t", "notes", "updated_at"},
    "daily_hours": {"plant_id", "date", "hours_per_day"},
    "month_meta": {"plant_id", "year", "month", "regime", "threshold", "saved_at"},
}


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _clean_input(path: Path) -> Path:
    path = path.resolve(strict=True)
    if not path.is_file():
        raise ValueError("Database input must be a regular file")
    for suffix in ("-wal", "-shm", "-journal"):
        if Path(str(path) + suffix).exists():
            raise ValueError("Database sidecar exists; stop writers and checkpoint safely first")
    return path


def _open_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=ON")
    return conn


def _check(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite integrity check failed")
    if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("SQLite foreign key check failed")


def _mapping(rows: list[dict]) -> list[tuple[str, str, str]]:
    if not isinstance(rows, list) or not rows:
        raise ValueError("Mapping must be a non-empty JSON list")
    entries = []
    sources, targets = set(), set()
    for item in rows:
        if not isinstance(item, dict) or set(item) != {"legacy_plant", "tenant_id", "target_plant"}:
            raise ValueError("Each mapping must have exactly legacy_plant, tenant_id, target_plant")
        source, tenant, plant = (item[k] for k in ("legacy_plant", "tenant_id", "target_plant"))
        if not all(isinstance(v, str) and v and v == v.strip() and "\x00" not in v for v in (source, tenant, plant)):
            raise ValueError("Empty or ambiguous mapping field")
        if source.startswith("t::") or "::" in plant or "::" in tenant:
            raise ValueError("Already namespaced or ambiguous identifiers not migratable by this helper")
        try:
            if str(uuid.UUID(tenant)) != tenant:
                raise ValueError
        except (ValueError, AttributeError):
            raise ValueError("Tenant must be an exact canonical UUID") from None
        target = f"t::{tenant}::{plant}"
        if source in sources or target in targets:
            raise ValueError("Duplicate mapping source or target")
        sources.add(source); targets.add(target); entries.append((source, tenant, target))
    return sorted(entries)


def _inventory(db: sqlite3.Connection) -> tuple[dict, dict]:
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not set(TABLES) <= tables:
        raise ValueError("Required daily database table missing")
    # Unknown tables with plant_id would leave unscoped records behind.
    for name in tables - set(TABLES):
        # Parameter-bound table-valued PRAGMA avoids interpolating arbitrary schema names.
        cols = {r[0] for r in db.execute("SELECT name FROM pragma_table_info(?)", (name,))}
        if "plant_id" in cols:
            raise ValueError("Unknown plant-scoped table: manual schema review required")
    for table, expected in TABLES.items():
        info = db.execute("SELECT name, pk FROM pragma_table_info(?)", (table,)).fetchall()
        cols = {r[0] for r in info}
        pk = tuple(name for name, pos in sorted(info, key=lambda x:x[1]) if pos)
        if pk != PRIMARY_KEYS[table]:
            raise ValueError(f"Unexpected primary key in {table}")
        if not expected <= cols:
            raise ValueError(f"Schema missing columns in {table}")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name IN ('daily_entries','daily_hours','month_meta')").fetchone():
        raise ValueError("Unexpected trigger on plant records; manual review required")
    # No row payload or identity attributes are exported.
    plants, totals = {}, {}
    for table in TABLES:
        groups = dict(db.execute(f"SELECT plant_id, count(*) FROM {table} GROUP BY plant_id"))
        totals[table] = sum(groups.values())
        for plant, count in groups.items():
            plants.setdefault(plant, {})[table] = count
    return plants, totals


def _verify_periods(db: sqlite3.Connection, plant: str) -> None:
    periods = set(db.execute("SELECT year, month FROM month_meta WHERE plant_id=?", (plant,)))
    for y,m in periods:
        date(y,m,1)
    for table in ("daily_entries", "daily_hours"):
        for (day,) in db.execute(f"SELECT DISTINCT date FROM {table} WHERE plant_id=?", (plant,)):
            if not isinstance(day, str):
                raise ValueError("Invalid date in legacy period")
            value = date.fromisoformat(day)
            if value.isoformat() != day or (value.year,value.month) not in periods:
                raise ValueError("Legacy date/period missing corresponding month metadata")


def _payload_digest(db: sqlite3.Connection, table: str, plant: str) -> str:
    # Compare every original payload column, preserving NULL, zero, text and bytes.
    columns = [r[0] for r in db.execute("SELECT name FROM pragma_table_info(?)", (table,)) if r[0] != "plant_id"]
    names = ",".join('"'+n.replace('"','""')+'"' for n in columns)
    sort = ",".join(PRIMARY_KEYS[table][1:])
    h = hashlib.sha256()
    for row in db.execute(f"SELECT {names} FROM {table} WHERE plant_id=? ORDER BY {sort}", (plant,)):
        value = repr(tuple(row)).encode("utf-8")
        h.update(len(value).to_bytes(8,"big")); h.update(value)
    return h.hexdigest()


def plan(source: Path, users: Path, mapping: list[dict]) -> dict:
    source, users = _clean_input(source), _clean_input(users)
    if source == users:
        raise ValueError("Daily and users databases must be distinct")
    entries = _mapping(mapping)
    before = {"daily_sha256": _digest(source), "users_sha256": _digest(users)}
    with closing(_open_ro(source)) as db, closing(_open_ro(users)) as auth:
        _check(db); _check(auth)
        cols = {r[0] for r in auth.execute("SELECT name FROM pragma_table_info('users')")}
        if not {"tenant_id", "is_active"} <= cols:
            raise ValueError("Users database lacks required identity schema")
        plants, totals = _inventory(db)
        planned = []
        for legacy, tenant, target in entries:
            if not auth.execute("SELECT 1 FROM users WHERE tenant_id=? AND is_active=1 LIMIT 1", (tenant,)).fetchone():
                raise ValueError("Mapped tenant is not active in users snapshot")
            if legacy not in plants:
                raise ValueError("Mapped legacy plant not present")
            if target in plants:
                raise ValueError("Target already contains records; explicit reconciliation required")
            _verify_periods(db, legacy)
            planned.append({"legacy_plant": legacy, "tenant_id": tenant, "target": target,
                            "rows": {t: plants[legacy].get(t, 0) for t in TABLES},
                            "payload_sha256": {t: _payload_digest(db,t,legacy) for t in TABLES}})
        legacy_remaining = len([p for p in plants if isinstance(p,str) and not p.startswith("t::") and p not in {e[0] for e in entries}])
        suspicious = len([p for p in plants if not isinstance(p,str) or not p or (p.startswith("t::") and len(p.split("::")) != 3)])
        demo_count = len([p for p in plants if isinstance(p,str) and (p.startswith("t::demo-") or p.startswith("t::demo::"))])
        unknown_tenants = set()
        for p in plants:
            if isinstance(p,str) and p.startswith("t::") and len(p.split("::")) == 3:
                _, tenant, target_plant = p.split("::")
                if not tenant or not target_plant:
                    suspicious += 1
                elif tenant != "demo" and not tenant.startswith("demo-") and not auth.execute("SELECT 1 FROM users WHERE tenant_id=? AND is_active=1 LIMIT 1", (tenant,)).fetchone():
                    unknown_tenants.add(tenant)
        if suspicious:
            raise ValueError("Ambiguous existing plant identifiers require manual review")
    after = {"daily_sha256": _digest(_clean_input(source)), "users_sha256": _digest(_clean_input(users))}
    if before != after:
        raise ValueError("Input changed during planning; stop writers and repeat dry run")
    report = {**before, "mapping": planned, "source_row_totals": totals,
              "unmapped_legacy_plants": legacy_remaining, "demo_namespaces_preserved": demo_count,
              "existing_inactive_or_unknown_tenants": len(unknown_tenants),
              "mode": "copy-only"}
    report["plan_sha256"] = hashlib.sha256(json.dumps(report, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return report


def execute_copy(source: Path, users: Path, mapping: list[dict], output: Path, expected_plan: str) -> dict:
    source, users = _clean_input(source), _clean_input(users)
    output = output.resolve()
    if output in (source, users) or output.exists():
        raise ValueError("Output must be a new path; no overwrite")
    if any(Path(str(output)+s).exists() for s in ("-wal", "-shm", "-journal")):
        raise ValueError("Output path has SQLite sidecars")
    report = plan(source, users, mapping)
    if report["plan_sha256"] != expected_plan:
        raise ValueError("Approved plan hash does not match; repeat dry run")
    if report["unmapped_legacy_plants"]:
        raise ValueError("Unmapped legacy plants remain; complete ownership mapping first")
    created = False
    try:
        with source.open("rb") as inp, output.open("xb") as out:
            created = True
            shutil.copyfileobj(inp, out)
            out.flush(); os.fsync(out.fileno())
        if _digest(output) != report["daily_sha256"]:
            raise ValueError("Output copy hash differs from approved source snapshot")
        with closing(sqlite3.connect(output, isolation_level=None)) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            try:
                for item in report["mapping"]:
                    for table in TABLES:
                        cur = db.execute(f"UPDATE {table} SET plant_id=? WHERE plant_id=?", (item["target"], item["legacy_plant"]))
                        if cur.rowcount != item["rows"][table]:
                            raise ValueError("Unexpected migration row count")
                plants, totals = _inventory(db)
                if totals != report["source_row_totals"]:
                    raise ValueError("Migration changed total row counts")
                for item in report["mapping"]:
                    if item["legacy_plant"] in plants or any(plants.get(item["target"], {}).get(t, 0) != item["rows"][t] for t in TABLES):
                        raise ValueError("Migrated namespace verification failed")
                    if any(_payload_digest(db,t,item["target"]) != item["payload_sha256"][t] for t in TABLES):
                        raise ValueError("Migrated row contents differ from source")
                _check(db); db.commit()
            except BaseException:
                db.rollback(); raise
        with closing(_open_ro(_clean_input(output))) as db:
            _check(db)
        if _digest(_clean_input(source)) != report["daily_sha256"] or _digest(_clean_input(users)) != report["users_sha256"]:
            raise ValueError("Source snapshot changed during migration")
        return {**report, "output_sha256": _digest(output), "output_verified": True}
    except BaseException:
        # Remove ONLY the new file exclusively created by this invocation.
        if created:
            output.unlink(missing_ok=True)
        raise


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", required=True, type=Path)
    p.add_argument("--users", required=True, type=Path)
    p.add_argument("--mapping", required=True, type=Path)
    p.add_argument("--execute-copy", action="store_true", help="Create a NEW migrated copy; no in-place changes")
    p.add_argument("--output", type=Path)
    p.add_argument("--plan-sha256")
    args = p.parse_args()
    try:
        mapping = json.loads(args.mapping.read_text(encoding="utf-8"))
        if args.execute_copy:
            if not args.output or not args.plan_sha256:
                p.error("--execute-copy requires --output and --plan-sha256 from dry-run")
            report = execute_copy(args.source,args.users,mapping,args.output,args.plan_sha256)
        else:
            if args.output or args.plan_sha256:
                p.error("Dry-run does not accept an output path or approved hash")
            report = plan(args.source,args.users,mapping)
        print(json.dumps(report, indent=2, ensure_ascii=False))
    except (OSError, sqlite3.Error, ValueError) as exc:
        p.exit(2, f"Migration refused: {exc}\n")


if __name__ == "__main__":
    main()

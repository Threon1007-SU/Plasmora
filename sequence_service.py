"""Persistent identity, fixed snapshots, parse caching, and A1-A3 services."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import threading
import time
from collections import Counter, OrderedDict, defaultdict
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import sequence_engine as engine

SCHEMA_VERSION = 2
PARSE_CACHE_MAX = 256

_CACHE_LOCK = threading.RLock()
_PARSE_CACHE: OrderedDict[tuple[str, int], dict] = OrderedDict()


class StructuredApiError(Exception):
    """Error carrying a stable machine-readable code, HTTP status, and details."""

    def __init__(self, message: str, code: str, status: int = 400, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}

    def to_payload(self) -> dict:
        return {"error": str(self), "code": self.code, **self.details}


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def get_cached_parse(sha256: str) -> dict | None:
    key = (sha256, engine.PARSER_VERSION)
    with _CACHE_LOCK:
        cached = _PARSE_CACHE.get(key)
        if cached is None:
            return None
        _PARSE_CACHE.move_to_end(key)
        return dict(cached)


def put_cached_parse(sha256: str, parsed: dict) -> None:
    key = (sha256, engine.PARSER_VERSION)
    stored = dict(parsed)
    stored.pop("file_mtime_ns", None)
    with _CACHE_LOCK:
        _PARSE_CACHE[key] = stored
        _PARSE_CACHE.move_to_end(key)
        while len(_PARSE_CACHE) > PARSE_CACHE_MAX:
            _PARSE_CACHE.popitem(last=False)


def clear_parse_cache() -> None:
    with _CACHE_LOCK:
        _PARSE_CACHE.clear()


def init_schema(c: sqlite3.Connection, db_path: Path | None = None, local_data: Path | None = None) -> None:
    """Idempotently migrate schema to SCHEMA_VERSION and ensure all v0.11 tables exist."""
    row = c.execute("SELECT value FROM app_settings WHERE key='schema_version'").fetchone()
    current_version = int(row[0]) if row and str(row[0]).isdigit() else 1

    # Before upgrading an existing non-empty database, save a rollback SQLite copy.
    if current_version < SCHEMA_VERSION and db_path and local_data and db_path.is_file():
        has_records = c.execute("SELECT 1 FROM library_plasmids LIMIT 1").fetchone() is not None
        if has_records:
            rollback_dir = local_data / "rollback"
            rollback_dir.mkdir(parents=True, exist_ok=True)
            backup_name = f"Pre-migrate-v{SCHEMA_VERSION}-{datetime.now():%Y%m%d-%H%M%S}.sqlite3"
            backup_target = rollback_dir / backup_name
            if not backup_target.exists():
                try:
                    c.commit()
                    shutil.copy2(db_path, backup_target)
                except OSError:
                    pass

    columns = {col[1] for col in c.execute("PRAGMA table_info(library_plasmids)")}
    if "entry_uid" not in columns:
        c.execute("ALTER TABLE library_plasmids ADD COLUMN entry_uid TEXT NOT NULL DEFAULT ''")
    if "note_rev" not in columns:
        c.execute("ALTER TABLE library_plasmids ADD COLUMN note_rev INTEGER NOT NULL DEFAULT 0")
    if "topology_confirmed" not in columns:
        c.execute("ALTER TABLE library_plasmids ADD COLUMN topology_confirmed INTEGER NOT NULL DEFAULT 1")
    if "topology_override" not in columns:
        c.execute("ALTER TABLE library_plasmids ADD COLUMN topology_override INTEGER")

    c.execute("UPDATE library_plasmids SET entry_uid=lower(hex(randomblob(16))) WHERE entry_uid=''")
    c.execute("DROP INDEX IF EXISTS idx_library_plasmids_entry_uid")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_library_plasmids_entry_uid ON library_plasmids(entry_uid) WHERE entry_uid <> ''")
    c.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_library_plasmids_entry_uid
        AFTER INSERT ON library_plasmids
        WHEN NEW.entry_uid = ''
        BEGIN
            UPDATE library_plasmids SET entry_uid = lower(hex(randomblob(16))) WHERE id = NEW.id;
        END
        """
    )

    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS plasmid_sequence_index (
            plasmid_id INTEGER PRIMARY KEY REFERENCES library_plasmids(id) ON DELETE CASCADE,
            sha256 TEXT NOT NULL DEFAULT '',
            parser_version INTEGER NOT NULL DEFAULT 0,
            seq_length INTEGER NOT NULL DEFAULT 0,
            circular INTEGER NOT NULL DEFAULT 1,
            topology_confirmed INTEGER NOT NULL DEFAULT 1,
            has_ambiguous INTEGER NOT NULL DEFAULT 0,
            ambiguous_count INTEGER NOT NULL DEFAULT 0,
            exact_seq_hash TEXT NOT NULL DEFAULT '',
            canonical_seq_hash TEXT NOT NULL DEFAULT '',
            canonical_strand INTEGER NOT NULL DEFAULT 1,
            canonical_offset INTEGER NOT NULL DEFAULT 0,
            kmer_sketch TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'pending',
            error_message TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_seq_index_canonical ON plasmid_sequence_index(canonical_seq_hash);
        CREATE INDEX IF NOT EXISTS idx_seq_index_exact ON plasmid_sequence_index(exact_seq_hash);

        CREATE TABLE IF NOT EXISTS fixed_snapshots (
            id INTEGER PRIMARY KEY,
            snapshot_uid TEXT NOT NULL UNIQUE,
            plasmid_id INTEGER REFERENCES library_plasmids(id) ON DELETE SET NULL,
            entry_uid TEXT NOT NULL,
            source_version_id INTEGER,
            file_name TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            file_size INTEGER NOT NULL,
            snapshot_path TEXT NOT NULL,
            created_at TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_fixed_snapshots_entry ON fixed_snapshots(entry_uid, id);

        CREATE TABLE IF NOT EXISTS snapshot_references (
            id INTEGER PRIMARY KEY,
            snapshot_id INTEGER NOT NULL REFERENCES fixed_snapshots(id) ON DELETE RESTRICT,
            ref_type TEXT NOT NULL,
            ref_id TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(snapshot_id, ref_type, ref_id)
        );
        """
    )

    c.execute(
        "INSERT INTO app_settings(key,value) VALUES('schema_version',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(SCHEMA_VERSION),),
    )


def ensure_entry_uid(c: sqlite3.Connection, item_id: int, preferred: str | None = None) -> str:
    row = c.execute("SELECT entry_uid FROM library_plasmids WHERE id=?", (item_id,)).fetchone()
    if row and row[0]:
        return row[0]
    uid = preferred
    if not uid or c.execute("SELECT 1 FROM library_plasmids WHERE entry_uid=? AND id<>?", (uid, item_id)).fetchone():
        uid = uuid4().hex
    c.execute("UPDATE library_plasmids SET entry_uid=? WHERE id=?", (uid, item_id))
    return uid


def save_sequence_index(c: sqlite3.Connection, item_id: int, parsed: dict) -> dict:
    """Compute and upsert canonical sequence fingerprint & k-mer sketch for one plasmid."""
    row = c.execute(
        "SELECT topology_confirmed, topology_override FROM library_plasmids WHERE id=?",
        (item_id,),
    ).fetchone()
    topo_confirmed = bool(row[0]) if row is not None else True
    override = row[1] if row is not None else None
    effective_circular = bool(parsed["circular"]) if override is None else bool(override)
    identity = engine.compute_sequence_identity(
        parsed["sequence"], effective_circular, topology_confirmed=topo_confirmed
    )
    sketch = engine.build_kmer_sketch(parsed["sequence"], effective_circular)
    stamp = now_iso()
    c.execute(
        """
        INSERT INTO plasmid_sequence_index(
            plasmid_id, sha256, parser_version, seq_length, circular, topology_confirmed,
            has_ambiguous, ambiguous_count, exact_seq_hash, canonical_seq_hash,
            canonical_strand, canonical_offset, kmer_sketch, status, error_message, updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'ok','',?)
        ON CONFLICT(plasmid_id) DO UPDATE SET
            sha256=excluded.sha256,
            parser_version=excluded.parser_version,
            seq_length=excluded.seq_length,
            circular=excluded.circular,
            topology_confirmed=excluded.topology_confirmed,
            has_ambiguous=excluded.has_ambiguous,
            ambiguous_count=excluded.ambiguous_count,
            exact_seq_hash=excluded.exact_seq_hash,
            canonical_seq_hash=excluded.canonical_seq_hash,
            canonical_strand=excluded.canonical_strand,
            canonical_offset=excluded.canonical_offset,
            kmer_sketch=excluded.kmer_sketch,
            status='ok',
            error_message='',
            updated_at=excluded.updated_at
        """,
        (
            item_id,
            parsed["sha256"],
            engine.PARSER_VERSION,
            identity["length"],
            int(identity["circular"]),
            int(identity["topologyConfirmed"]),
            int(identity["hasAmbiguous"]),
            identity["ambiguousCount"],
            identity["exactSeqHash"],
            identity["canonicalSeqHash"],
            identity["canonicalStrand"],
            identity["canonicalOffset"],
            json.dumps(sketch),
            stamp,
        ),
    )
    return identity


def record_sequence_index_error(c: sqlite3.Connection, item_id: int, sha256: str, message: str) -> None:
    c.execute(
        """
        INSERT INTO plasmid_sequence_index(
            plasmid_id, sha256, parser_version, status, error_message, updated_at
        ) VALUES(?,?,?,'error',?,?)
        ON CONFLICT(plasmid_id) DO UPDATE SET
            sha256=excluded.sha256,
            parser_version=excluded.parser_version,
            status='error',
            error_message=excluded.error_message,
            updated_at=excluded.updated_at
        """,
        (item_id, sha256, engine.PARSER_VERSION, str(message)[:500], now_iso()),
    )


def set_topology_confirmation(item_id: int, confirmed: bool, circular: bool | None = None) -> dict:
    """Confirm or mark unknown topology for an entry and refresh its canonical fingerprint."""
    import server

    if type(confirmed) is not bool:
        raise ValueError("请指定拓扑确认状态")
    with server.LOCK:
        with server.db() as c:
            row = c.execute(
                "SELECT id,storage_path,sha256 FROM library_plasmids WHERE id=?", (item_id,)
            ).fetchone()
            if not row:
                raise FileNotFoundError("仓库中已没有这条质粒记录")
            path = Path(row["storage_path"])
        parsed = server.parse_dna(path)
        override_val = None if circular is None else int(bool(circular))
        with server.db() as c:
            c.execute(
                "UPDATE library_plasmids SET topology_confirmed=?, topology_override=? WHERE id=?",
                (int(confirmed), override_val, item_id),
            )
            identity = save_sequence_index(c, item_id, parsed)
    return {"ok": True, "id": item_id, "identity": identity}


# ---------------------------------------------------------------------------
# Background Index Job Manager (A1, Section 6.3 #5)
# ---------------------------------------------------------------------------


class IndexJobManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._state = {
            "running": False,
            "processed": 0,
            "total": 0,
            "succeeded": 0,
            "failed": 0,
            "cancelled": False,
            "startedAt": None,
            "finishedAt": None,
            "lastError": "",
        }

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._state)

    def start(self, only_pending: bool = True, only_failed: bool = False) -> dict:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return self.snapshot()
            self._cancel.clear()
            self._state = {
                "running": True,
                "processed": 0,
                "total": 0,
                "succeeded": 0,
                "failed": 0,
                "cancelled": False,
                "startedAt": now_iso(),
                "finishedAt": None,
                "lastError": "",
            }
            self._thread = threading.Thread(
                target=self._run,
                args=(only_pending, only_failed),
                name="plasmora-seq-index",
                daemon=True,
            )
            self._thread.start()
            return self.snapshot()

    def cancel(self) -> dict:
        self._cancel.set()
        with self._lock:
            if self._state["running"]:
                self._state["cancelled"] = True
            return dict(self._state)

    def _run(self, only_pending: bool, only_failed: bool) -> None:
        try:
            rebuild_sequence_index(
                only_pending=only_pending,
                only_failed=only_failed,
                cancel=self._cancel.is_set,
                on_step=self._on_step,
            )
        except Exception as exc:
            with self._lock:
                self._state["lastError"] = str(exc)
        finally:
            with self._lock:
                self._state["running"] = False
                self._state["finishedAt"] = now_iso()

    def _on_step(self, processed: int, total: int, succeeded: int, failed: int, cancelled: bool) -> None:
        with self._lock:
            self._state["processed"] = processed
            self._state["total"] = total
            self._state["succeeded"] = succeeded
            self._state["failed"] = failed
            self._state["cancelled"] = cancelled


INDEX_JOBS = IndexJobManager()


def get_index_status() -> dict:
    import server

    with server.db() as c:
        rows = c.execute(
            """
            SELECT p.id, p.file_name, p.sha256,
                   s.sha256 AS idx_sha, s.parser_version, s.status, s.error_message
            FROM library_plasmids p
            LEFT JOIN plasmid_sequence_index s ON s.plasmid_id = p.id
            ORDER BY p.id
            """
        ).fetchall()
    total = len(rows)
    indexed = 0
    pending = 0
    failed_items = []
    for r in rows:
        if r["status"] == "ok" and r["idx_sha"] == r["sha256"] and r["parser_version"] == engine.PARSER_VERSION:
            indexed += 1
        elif r["status"] == "error":
            failed_items.append({"id": r["id"], "name": r["file_name"], "error": r["error_message"] or "解析失败"})
        else:
            pending += 1
    return {
        "total": total,
        "indexed": indexed,
        "pending": pending,
        "failed": len(failed_items),
        "partial": indexed < total,
        "parserVersion": engine.PARSER_VERSION,
        "failedItems": failed_items[:100],
        "job": INDEX_JOBS.snapshot(),
    }


def rebuild_sequence_index(
    only_pending: bool = False,
    only_failed: bool = False,
    cancel=None,
    on_step=None,
) -> dict:
    """Incrementally or fully build plasmid_sequence_index without holding global lock across parses."""
    import server

    with server.db() as c:
        rows = c.execute(
            """
            SELECT p.id, p.file_name, p.storage_path, p.sha256,
                   s.sha256 AS idx_sha, s.parser_version, s.status
            FROM library_plasmids p
            LEFT JOIN plasmid_sequence_index s ON s.plasmid_id = p.id
            ORDER BY p.id
            """
        ).fetchall()

    targets = []
    for r in rows:
        up_to_date = (
            r["status"] == "ok"
            and r["idx_sha"] == r["sha256"]
            and r["parser_version"] == engine.PARSER_VERSION
        )
        if only_failed:
            if r["status"] == "error":
                targets.append(r)
        elif only_pending:
            if not up_to_date:
                targets.append(r)
        else:
            targets.append(r)

    total = len(targets)
    processed = succeeded = failed = 0
    cancelled = False
    errors = []
    if on_step:
        on_step(0, total, 0, 0, False)

    for row in targets:
        if cancel and cancel():
            cancelled = True
            break
        item_id = row["id"]
        path = Path(row["storage_path"])
        try:
            # Parse outside the DB write transaction to keep lock contention minimal (P3)
            parsed = server.parse_dna(path)
            with server.LOCK, server.db() as c:
                # Re-verify record still exists before committing
                cur = c.execute(
                    "SELECT storage_path,sha256 FROM library_plasmids WHERE id=?", (item_id,)
                ).fetchone()
                if cur and Path(cur["storage_path"]) == path:
                    save_sequence_index(c, item_id, parsed)
            succeeded += 1
        except Exception as exc:
            failed += 1
            errors.append({"id": item_id, "name": row["file_name"], "error": str(exc)})
            with server.LOCK, server.db() as c:
                if c.execute("SELECT 1 FROM library_plasmids WHERE id=?", (item_id,)).fetchone():
                    record_sequence_index_error(c, item_id, row["sha256"], str(exc))
        processed += 1
        if on_step:
            on_step(processed, total, succeeded, failed, False)

    if on_step:
        on_step(processed, total, succeeded, failed, cancelled)
    return {
        "total": total,
        "processed": processed,
        "succeeded": succeeded,
        "failed": failed,
        "cancelled": cancelled,
        "errors": errors,
        "status": get_index_status(),
    }


# ---------------------------------------------------------------------------
# A1: Deduplication Report & Import Hint
# ---------------------------------------------------------------------------


def inspect_sequence_matches(parsed: dict, file_name: str, exclude_id: int | None = None) -> dict:
    """Return read-only exact, same-name-diff-seq, and local similarity candidates for an incoming DNA."""
    import server

    identity = engine.compute_sequence_identity(parsed["sequence"], bool(parsed["circular"]), True)
    sketch = engine.build_kmer_sketch(parsed["sequence"], bool(parsed["circular"]))
    seq_len = len(parsed["sequence"])

    with server.db() as c:
        rows = c.execute(
            """
            SELECT p.id, p.file_name, p.storage_path, p.sha256, p.imported_at,
                   s.seq_length, s.circular, s.topology_confirmed,
                   s.exact_seq_hash, s.canonical_seq_hash, s.kmer_sketch, s.status
            FROM library_plasmids p
            LEFT JOIN plasmid_sequence_index s ON s.plasmid_id = p.id
            ORDER BY p.id
            """
        ).fetchall()

    exact_matches = []
    same_name_diff = []
    similar_matches = []
    for r in rows:
        if exclude_id is not None and r["id"] == exclude_id:
            continue
        if r["status"] != "ok":
            continue
        same_name = r["file_name"].casefold() == file_name.casefold()
        if r["sha256"] == parsed["sha256"] or r["canonical_seq_hash"] == identity["canonicalSeqHash"]:
            # Load sequence to get exact relation tags and rotation offset
            try:
                other_parsed = server.parse_dna(Path(r["storage_path"]))
                classified = engine.classify_exact_sequence_relation(
                    other_parsed["sequence"],
                    bool(r["circular"]),
                    r["sha256"],
                    r["file_name"],
                    parsed["sequence"],
                    bool(parsed["circular"]),
                    parsed["sha256"],
                    file_name,
                    bool(r["topology_confirmed"]),
                    True,
                )
            except Exception:
                classified = {"relations": ["identical_sequence_diff_annotation"], "details": {}}
            if classified["relations"]:
                exact_matches.append(
                    {
                        "id": r["id"],
                        "name": r["file_name"],
                        "importedAt": r["imported_at"],
                        "length": r["seq_length"],
                        "circular": bool(r["circular"]),
                        "relations": classified["relations"],
                        "details": classified["details"],
                    }
                )
            continue

        if same_name:
            same_name_diff.append(
                {
                    "id": r["id"],
                    "name": r["file_name"],
                    "importedAt": r["imported_at"],
                    "length": r["seq_length"],
                    "circular": bool(r["circular"]),
                    "relations": ["same_name_diff_sequence"],
                }
            )
            continue

        try:
            other_sketch = json.loads(r["kmer_sketch"] or "[]")
        except ValueError:
            other_sketch = []
        sim = engine.estimate_sketch_similarity(sketch, seq_len, other_sketch, r["seq_length"])
        if sim["containment"] >= 0.45 or sim["jaccard"] >= 0.35:
            similar_matches.append(
                {
                    "id": r["id"],
                    "name": r["file_name"],
                    "length": r["seq_length"],
                    "circular": bool(r["circular"]),
                    "containment": sim["containment"],
                    "jaccard": sim["jaccard"],
                    "estimatedSharedBp": sim["estimatedSharedBp"],
                    "backboneClue": sim["containment"] < 0.85,
                }
            )

    similar_matches.sort(key=lambda m: (-m["containment"], -m["jaccard"]))
    return {
        "exactMatches": exact_matches[:20],
        "sameNameDiffSequence": same_name_diff[:20],
        "similarMatches": similar_matches[:10],
        "hasAny": bool(exact_matches or same_name_diff or similar_matches),
    }


def build_dedup_report(
    ensure_indexed: bool = False,
    include_similar: bool = True,
    min_containment: float = 0.35,
    max_similar_pairs: int = 150,
) -> dict:
    """Generate a comprehensive read-only library deduplication report (A1)."""
    import server

    if ensure_indexed:
        rebuild_sequence_index(only_pending=True)

    status = get_index_status()
    with server.db() as c:
        rows = c.execute(
            """
            SELECT p.id, p.entry_uid, p.file_name, p.storage_path, p.sha256, p.file_size,
                   p.imported_at, p.topology_confirmed AS p_topo_confirmed,
                   s.seq_length, s.circular, s.topology_confirmed, s.has_ambiguous,
                   s.ambiguous_count, s.exact_seq_hash, s.canonical_seq_hash,
                   s.canonical_strand, s.canonical_offset, s.kmer_sketch, s.status, s.error_message
            FROM library_plasmids p
            LEFT JOIN plasmid_sequence_index s ON s.plasmid_id = p.id
            ORDER BY p.id
            """
        ).fetchall()

    indexed_rows = [
        dict(r)
        for r in rows
        if r["status"] == "ok" and r["canonical_seq_hash"]
    ]

    # 1. Exact canonical sequence groups (only group confirmed topologies with matching circularity,
    #    or identical exact_seq_hash)
    canon_buckets: dict[tuple, list[dict]] = defaultdict(list)
    for r in indexed_rows:
        # Linear vs circular never share an exact equivalence bucket even if hash collided
        key = (r["canonical_seq_hash"], int(r["circular"]), int(r["topology_confirmed"]))
        canon_buckets[key].append(r)

    exact_groups = []
    exact_pair_ids: set[tuple[int, int]] = set()
    parsed_local_cache: dict[int, dict] = {}

    def get_parsed(rec: dict) -> dict | None:
        pid = rec["id"]
        if pid not in parsed_local_cache:
            try:
                parsed_local_cache[pid] = server.parse_dna(Path(rec["storage_path"]))
            except Exception:
                parsed_local_cache[pid] = None
        return parsed_local_cache[pid]

    for (canon_hash, is_circ, topo_ok), members in canon_buckets.items():
        if len(members) < 2:
            continue
        group_relations: set[str] = set()
        pairs = []
        anchor = members[0]
        anchor_parsed = get_parsed(anchor)
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                exact_pair_ids.add((min(a["id"], b["id"]), max(a["id"], b["id"])))
                pa = anchor_parsed if a["id"] == anchor["id"] else get_parsed(a)
                pb = get_parsed(b)
                if pa and pb:
                    classified = engine.classify_exact_sequence_relation(
                        pa["sequence"], bool(a["circular"]), a["sha256"], a["file_name"],
                        pb["sequence"], bool(b["circular"]), b["sha256"], b["file_name"],
                        bool(a["topology_confirmed"]), bool(b["topology_confirmed"]),
                    )
                    rels = classified["relations"]
                    details = classified["details"]
                else:
                    rels = ["identical_file"] if a["sha256"] == b["sha256"] else ["identical_sequence_diff_annotation"]
                    details = {}
                # If filename is also identical, note it as well without overwriting
                if not rels:
                    rels = ["identical_sequence_diff_annotation"]
                group_relations.update(rels)
                pairs.append(
                    {
                        "leftId": a["id"],
                        "leftName": a["file_name"],
                        "rightId": b["id"],
                        "rightName": b["file_name"],
                        "relations": rels,
                        "details": details,
                    }
                )
        exact_groups.append(
            {
                "canonicalSeqHash": canon_hash,
                "length": members[0]["seq_length"],
                "circular": bool(is_circ),
                "topologyConfirmed": bool(topo_ok),
                "hasAmbiguous": any(bool(m["has_ambiguous"]) for m in members),
                "relations": sorted(group_relations),
                "members": [
                    {
                        "id": m["id"],
                        "entryUid": m["entry_uid"],
                        "name": m["file_name"],
                        "sha256": m["sha256"],
                        "importedAt": m["imported_at"],
                        "length": m["seq_length"],
                        "circular": bool(m["circular"]),
                        "hasAmbiguous": bool(m["has_ambiguous"]),
                        "ambiguousCount": m["ambiguous_count"],
                    }
                    for m in members
                ],
                "pairs": pairs,
            }
        )
    exact_groups.sort(key=lambda g: (-len(g["members"]), g["members"][0]["name"].casefold()))

    # 2. Same filename (case-insensitive) with different DNA sequence
    name_buckets: dict[str, list[dict]] = defaultdict(list)
    for r in indexed_rows:
        name_buckets[r["file_name"].casefold()].append(r)

    same_name_diff = []
    for _, members in name_buckets.items():
        if len(members) < 2:
            continue
        distinct_canon = {(m["canonical_seq_hash"], m["circular"]) for m in members}
        if len(distinct_canon) > 1:
            pairs = []
            for i in range(len(members)):
                for j in range(i + 1, len(members)):
                    a, b = members[i], members[j]
                    if (a["canonical_seq_hash"], a["circular"]) != (b["canonical_seq_hash"], b["circular"]):
                        pairs.append(
                            {
                                "leftId": a["id"],
                                "leftName": a["file_name"],
                                "leftLength": a["seq_length"],
                                "rightId": b["id"],
                                "rightName": b["file_name"],
                                "rightLength": b["seq_length"],
                                "relations": ["same_name_diff_sequence"],
                            }
                        )
            same_name_diff.append(
                {
                    "name": members[0]["file_name"],
                    "members": [
                        {
                            "id": m["id"],
                            "name": m["file_name"],
                            "length": m["seq_length"],
                            "circular": bool(m["circular"]),
                            "sha256": m["sha256"],
                            "importedAt": m["imported_at"],
                        }
                        for m in members
                    ],
                    "pairs": pairs,
                }
            )

    # 3. Local similarity via inverted index over bottom-k k-mer sketches
    similar_pairs = []
    if include_similar and len(indexed_rows) >= 2:
        sketches: dict[int, list[int]] = {}
        inverted: dict[int, list[int]] = defaultdict(list)
        by_id = {r["id"]: r for r in indexed_rows}
        for r in indexed_rows:
            try:
                sk = json.loads(r["kmer_sketch"] or "[]")
            except ValueError:
                sk = []
            if not sk:
                continue
            sketches[r["id"]] = sk
            for h in sk:
                inverted[h].append(r["id"])

        candidate_hits: Counter[tuple[int, int]] = Counter()
        for ids in inverted.values():
            if len(ids) < 2 or len(ids) > 250:
                continue
            for i in range(len(ids)):
                a_id = ids[i]
                for j in range(i + 1, len(ids)):
                    b_id = ids[j]
                    pair = (a_id, b_id) if a_id < b_id else (b_id, a_id)
                    if pair not in exact_pair_ids:
                        candidate_hits[pair] += 1

        # Evaluate top candidates by shared sketch hits
        for (a_id, b_id), _ in candidate_hits.most_common(max_similar_pairs * 4):
            a, b = by_id[a_id], by_id[b_id]
            sim = engine.estimate_sketch_similarity(
                sketches[a_id], a["seq_length"], sketches[b_id], b["seq_length"]
            )
            if sim["containment"] < min_containment and sim["jaccard"] < 0.25:
                continue
            shorter = min(a["seq_length"], b["seq_length"])
            longer = max(a["seq_length"], b["seq_length"])
            est_diff_bp = max(0, longer - sim["estimatedSharedBp"])
            len_ratio = shorter / longer if longer else 0.0
            backbone_clue = sim["containment"] < 0.85 or len_ratio < 0.80
            rels = ["local_similar"]
            if a["file_name"].casefold() == b["file_name"].casefold():
                rels.append("same_name_diff_sequence")
            if est_diff_bp == 0:
                basis = "k-mer 高度重合（≥99.5%，存在少量碱基或片段差异，建议用差异比较核对精确位点）"
            else:
                basis = (
                    f"k-mer 覆盖约 {round(sim['containment'] * 100, 1)}%（估算共享 {sim['estimatedSharedBp']:,} bp，"
                    f"差异约 {est_diff_bp:,} bp）"
                    + ("；骨架相似仅作线索，需进一步对比" if backbone_clue else "；高度相似，建议用差异比较核对具体位点")
                )
            similar_pairs.append(
                {
                    "leftId": a_id,
                    "leftName": a["file_name"],
                    "leftLength": a["seq_length"],
                    "leftCircular": bool(a["circular"]),
                    "rightId": b_id,
                    "rightName": b["file_name"],
                    "rightLength": b["seq_length"],
                    "rightCircular": bool(b["circular"]),
                    "relations": rels,
                    "containment": sim["containment"],
                    "jaccard": sim["jaccard"],
                    "coveragePct": round(sim["containment"] * 100, 1),
                    "estimatedSharedBp": sim["estimatedSharedBp"],
                    "estimatedDiffBp": est_diff_bp,
                    "backboneClue": backbone_clue,
                    "basis": basis,
                }
            )
        similar_pairs.sort(key=lambda item: (-item["containment"], -item["jaccard"]))
        similar_pairs = similar_pairs[:max_similar_pairs]

    unconfirmed_topology = [
        {"id": r["id"], "name": r["file_name"], "length": r["seq_length"], "circular": bool(r["circular"])}
        for r in indexed_rows
        if not r["topology_confirmed"]
    ]
    ambiguous_entries = [
        {"id": r["id"], "name": r["file_name"], "length": r["seq_length"], "ambiguousCount": r["ambiguous_count"]}
        for r in indexed_rows
        if r["has_ambiguous"]
    ]

    return {
        "indexStatus": status,
        "exactGroups": exact_groups,
        "sameNameDiffSequence": same_name_diff,
        "similarPairs": similar_pairs,
        "unconfirmedTopology": unconfirmed_topology,
        "ambiguousEntries": ambiguous_entries,
        "summary": {
            "exactGroupCount": len(exact_groups),
            "sameNameDiffCount": len(same_name_diff),
            "similarPairCount": len(similar_pairs),
            "unconfirmedTopologyCount": len(unconfirmed_topology),
            "ambiguousCount": len(ambiguous_entries),
        },
    }


# ---------------------------------------------------------------------------
# A2: Version / Snapshot Resolution & Comparison Service
# ---------------------------------------------------------------------------


def resolve_compare_target(spec: dict) -> tuple[dict, dict]:
    """Resolve {kind: 'plasmid'|'version'|'snapshot', ...} -> (parsed_dna, target_meta)."""
    import server

    if not isinstance(spec, dict):
        raise ValueError("请指定有效的比较对象")
    kind = spec.get("kind") or ("snapshot" if spec.get("snapshotUid") else ("version" if spec.get("versionId") not in (None, "") else "plasmid"))

    if kind == "snapshot":
        uid = str(spec.get("snapshotUid") or "").strip()
        if not uid:
            raise ValueError("请指定固定快照标识")
        with server.db() as c:
            row = c.execute("SELECT * FROM fixed_snapshots WHERE snapshot_uid=?", (uid,)).fetchone()
        if not row:
            raise FileNotFoundError("指定的固定快照不存在")
        path = Path(row["snapshot_path"])
        parsed = server.parse_dna(path)
        if parsed["sha256"] != row["sha256"]:
            raise ValueError("固定快照校验失败")
        meta = {
            "kind": "snapshot",
            "snapshotUid": row["snapshot_uid"],
            "plasmidId": row["plasmid_id"],
            "entryUid": row["entry_uid"],
            "versionId": row["source_version_id"],
            "name": row["file_name"],
            "versionLabel": row["label"] or f"固定快照 ({row['created_at'][:16].replace('T', ' ')})",
            "versionTime": row["created_at"],
        }
        return parsed, meta

    plasmid_id = int(spec.get("plasmidId") or 0)
    if plasmid_id <= 0:
        raise ValueError("请指定有效的质粒条目")

    with server.db() as c:
        library = c.execute("SELECT * FROM library_plasmids WHERE id=?", (plasmid_id,)).fetchone()
        if not library:
            raise FileNotFoundError("仓库中已没有这条质粒记录")
        if kind == "version":
            version_id = int(spec.get("versionId") or 0)
            if version_id == 0:
                path = Path(library["storage_path"])
                meta = {
                    "kind": "plasmid",
                    "plasmidId": plasmid_id,
                    "entryUid": library["entry_uid"],
                    "versionId": 0,
                    "name": library["file_name"],
                    "versionLabel": "当前工作版",
                    "versionTime": library["imported_at"],
                }
                parsed = server.parse_dna(path)
                return parsed, meta
            ver = c.execute(
                "SELECT * FROM plasmid_versions WHERE id=? AND plasmid_id=?", (version_id, plasmid_id)
            ).fetchone()
            if not ver:
                raise FileNotFoundError("指定的历史副本不存在")
            path = Path(ver["snapshot_path"])
            parsed = server.parse_dna(path)
            if parsed["sha256"] != ver["sha256"]:
                raise ValueError("历史副本校验失败")
            is_latest = ver["path"] == library["storage_path"]
            meta = {
                "kind": "version",
                "plasmidId": plasmid_id,
                "entryUid": library["entry_uid"],
                "versionId": ver["id"],
                "name": ver["name"],
                "entryName": library["file_name"],
                "versionLabel": "当前工作版" if is_latest else ("导入原件" if ver["original"] else f"历史副本 ({ver['day'] or ver['modified_at'][:10]})"),
                "versionTime": ver["modified_at"],
                "latest": is_latest,
                "original": bool(ver["original"]),
            }
            return parsed, meta

    # Default: latest working copy of plasmid
    path = Path(library["storage_path"])
    parsed = server.parse_dna(path)
    meta = {
        "kind": "plasmid",
        "plasmidId": plasmid_id,
        "entryUid": library["entry_uid"],
        "versionId": None,
        "name": library["file_name"],
        "versionLabel": "当前工作版",
        "versionTime": library["imported_at"],
        "latest": True,
    }
    return parsed, meta


def compare_targets(
    ref_spec: dict,
    qry_spec: dict,
    cds_index: int | None = None,
    genetic_code: int = 1,
) -> dict:
    ref_parsed, ref_meta = resolve_compare_target(ref_spec)
    qry_parsed, qry_meta = resolve_compare_target(qry_spec)
    if genetic_code not in engine.GENETIC_CODES:
        genetic_code = 1
    return engine.compare_dna_records(
        ref_parsed, qry_parsed, ref_meta, qry_meta, cds_index=cds_index, genetic_code=genetic_code
    )


# ---------------------------------------------------------------------------
# A3: Library Sequence Search Service
# ---------------------------------------------------------------------------


def search_library_sequences(
    mode: str,
    raw_query: str,
    include_history: bool = False,
    include_six_frame: bool = False,
    genetic_code: int = 1,
) -> dict:
    """Search across latest working copies and optionally historical revisions (A3)."""
    import server

    validation = engine.clean_search_sequence(raw_query, mode)
    if not validation["ok"]:
        raise StructuredApiError(
            validation["error"],
            code=validation["code"],
            status=400,
            details={"invalidChars": validation["invalidChars"], "cleaned": validation["cleaned"]},
        )
    cleaned = validation["cleaned"]
    if genetic_code not in engine.GENETIC_CODES:
        genetic_code = 1

    with server.db() as c:
        plasmids = c.execute(
            "SELECT id, entry_uid, file_name, storage_path, sha256, imported_at FROM library_plasmids ORDER BY file_name COLLATE NOCASE"
        ).fetchall()
        versions_by_plasmid: dict[int, list] = defaultdict(list)
        if include_history:
            for v in c.execute(
                "SELECT id, plasmid_id, name, day, modified_at, path, snapshot_path, sha256, original "
                "FROM plasmid_versions ORDER BY modified_at DESC, id DESC"
            ).fetchall():
                versions_by_plasmid[v["plasmid_id"]].append(v)

    t0 = time.perf_counter()
    total_targets = 0
    scanned_targets = 0
    errors = []

    results = []
    saved_primer_results = []
    template_match_results = []

    for row in plasmids:
        pid = row["id"]
        # Build list of targets for this plasmid: latest first, then distinct historical snapshots if requested
        targets = [
            {
                "isLatest": True,
                "versionId": None,
                "versionName": row["file_name"],
                "versionLabel": "当前工作版",
                "versionTime": row["imported_at"],
                "path": Path(row["storage_path"]),
                "sha256": row["sha256"],
            }
        ]
        if include_history:
            seen_shas = {row["sha256"]}
            for v in versions_by_plasmid.get(pid, []):
                if v["path"] == row["storage_path"]:
                    # Update latest's versionId/time metadata
                    targets[0]["versionId"] = v["id"]
                    targets[0]["versionTime"] = v["modified_at"]
                    continue
                if v["sha256"] in seen_shas:
                    continue
                seen_shas.add(v["sha256"])
                targets.append(
                    {
                        "isLatest": False,
                        "versionId": v["id"],
                        "versionName": v["name"],
                        "versionLabel": "导入原件" if v["original"] else f"历史副本 ({v['day'] or v['modified_at'][:10]})",
                        "versionTime": v["modified_at"],
                        "path": Path(v["snapshot_path"]),
                        "sha256": v["sha256"],
                    }
                )

        for target in targets:
            total_targets += 1
            try:
                parsed = server.parse_dna(target["path"])
            except Exception as exc:
                errors.append(
                    {
                        "plasmidId": pid,
                        "name": target["versionName"],
                        "versionId": target["versionId"],
                        "error": str(exc),
                    }
                )
                continue
            scanned_targets += 1
            base_entry = {
                "plasmidId": pid,
                "entryUid": row["entry_uid"],
                "name": row["file_name"],
                "versionName": target["versionName"],
                "versionId": target["versionId"],
                "versionLabel": target["versionLabel"],
                "versionTime": target["versionTime"],
                "isLatest": target["isLatest"],
                "length": len(parsed["sequence"]),
                "circular": bool(parsed["circular"]),
            }

            if mode == "dna":
                hits = engine.search_dna_in_sequence(parsed["sequence"], bool(parsed["circular"]), cleaned)
                if hits:
                    results.append({**base_entry, "hitCount": len(hits), "hits": hits[:100]})
            elif mode == "protein":
                hits = engine.search_protein_in_parsed(
                    parsed, cleaned, include_six_frame=include_six_frame, genetic_code=genetic_code
                )
                if hits:
                    results.append({**base_entry, "hitCount": len(hits), "hits": hits[:100]})
            elif mode == "primer":
                found = engine.search_primer_in_parsed(parsed, cleaned)
                if found["savedPrimers"]:
                    saved_primer_results.append(
                        {**base_entry, "hitCount": len(found["savedPrimers"]), "primers": found["savedPrimers"]}
                    )
                if found["templateMatches"]:
                    template_match_results.append(
                        {**base_entry, "hitCount": len(found["templateMatches"]), "hits": found["templateMatches"][:100]}
                    )

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    idx_status = get_index_status()
    partial = scanned_targets < total_targets or idx_status["partial"]

    payload = {
        "mode": mode,
        "query": cleaned,
        "queryLength": len(cleaned),
        "includeHistory": bool(include_history),
        "includeSixFrame": bool(include_six_frame),
        "geneticCode": genetic_code,
        "elapsedMs": elapsed_ms,
        "coverage": {
            "scannedCount": scanned_targets,
            "totalCount": total_targets,
            "failedCount": len(errors),
            "partial": partial,
            "indexIndexed": idx_status["indexed"],
            "indexTotal": idx_status["total"],
            "indexFailed": idx_status["failed"],
            "parserVersion": engine.PARSER_VERSION,
        },
        "errors": errors[:50],
    }
    if mode == "primer":
        payload["savedPrimerResults"] = saved_primer_results
        payload["templateMatchResults"] = template_match_results
        payload["totalMatches"] = len(saved_primer_results) + len(template_match_results)
    else:
        payload["results"] = results
        payload["totalMatches"] = len(results)
    return payload


# ---------------------------------------------------------------------------
# P5: Fixed Snapshots & Reference Protection
# ---------------------------------------------------------------------------


def _snapshot_dir() -> Path:
    import server

    return server.STORAGE_ROOT / ".plasmora-history" / "snapshots"


def snapshot_paths(c: sqlite3.Connection, plasmid_id: int | None = None) -> set[Path]:
    if plasmid_id is None:
        rows = c.execute("SELECT snapshot_path FROM fixed_snapshots").fetchall()
    else:
        rows = c.execute("SELECT snapshot_path FROM fixed_snapshots WHERE plasmid_id=?", (plasmid_id,)).fetchall()
    return {Path(r[0]) for r in rows if r[0]}


def create_fixed_snapshot(
    plasmid_id: int,
    version_id: int | None = None,
    label: str = "",
    reason: str = "",
    ref_type: str | None = None,
    ref_id: str | None = None,
    ref_label: str = "",
) -> dict:
    """Pin an immutable snapshot copy that survives same-day edits, daily-versions OFF, renames, and migration."""
    import server
    import versions

    with server.LOCK:
        if version_id is None:
            server.sync_plasmid_if_changed(plasmid_id)
        with server.db() as c:
            library = c.execute("SELECT * FROM library_plasmids WHERE id=?", (plasmid_id,)).fetchone()
            if not library:
                raise FileNotFoundError("仓库中已没有这条质粒记录")
            entry_uid = ensure_entry_uid(c, plasmid_id)
            if version_id is not None and version_id != 0:
                ver = c.execute(
                    "SELECT * FROM plasmid_versions WHERE id=? AND plasmid_id=?", (version_id, plasmid_id)
                ).fetchone()
                if not ver:
                    raise FileNotFoundError("指定的副本不存在")
                source_path = Path(ver["snapshot_path"])
                digest, size = ver["sha256"], ver["file_size"]
                file_name = ver["name"]
                src_vid = ver["id"]
            else:
                source_path = Path(library["storage_path"])
                digest, size = library["sha256"], library["file_size"]
                file_name = library["file_name"]
                src_vid = None

            if not source_path.is_file():
                raise FileNotFoundError("无法找到源文件以创建固定快照")

        snap_uid = uuid4().hex
        folder = _snapshot_dir()
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{snap_uid}.dna"
        stamp = now_iso()
        try:
            versions.copy_checked(source_path, target, digest, size)
            with server.db() as c:
                snap_id = c.execute(
                    """
                    INSERT INTO fixed_snapshots(
                        snapshot_uid, plasmid_id, entry_uid, source_version_id,
                        file_name, sha256, file_size, snapshot_path, created_at, label, reason
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        snap_uid, plasmid_id, entry_uid, src_vid,
                        file_name, digest, size, str(target), stamp,
                        str(label or "").strip()[:120], str(reason or "").strip()[:500],
                    ),
                ).lastrowid
                if ref_type and ref_id:
                    c.execute(
                        "INSERT OR IGNORE INTO snapshot_references(snapshot_id,ref_type,ref_id,label,created_at) VALUES(?,?,?,?,?)",
                        (snap_id, str(ref_type), str(ref_id), str(ref_label or ""), stamp),
                    )
        except Exception:
            target.unlink(missing_ok=True)
            raise
    return {
        "id": snap_id,
        "snapshotUid": snap_uid,
        "plasmidId": plasmid_id,
        "entryUid": entry_uid,
        "sourceVersionId": src_vid,
        "fileName": file_name,
        "sha256": digest,
        "size": size,
        "createdAt": stamp,
        "label": str(label or "").strip()[:120],
        "reason": str(reason or "").strip()[:500],
    }


def add_snapshot_reference(snapshot_uid: str, ref_type: str, ref_id: str, label: str = "") -> dict:
    import server

    with server.LOCK, server.db() as c:
        snap = c.execute("SELECT id FROM fixed_snapshots WHERE snapshot_uid=?", (snapshot_uid,)).fetchone()
        if not snap:
            raise FileNotFoundError("固定快照不存在")
        c.execute(
            "INSERT OR IGNORE INTO snapshot_references(snapshot_id,ref_type,ref_id,label,created_at) VALUES(?,?,?,?,?)",
            (snap["id"], str(ref_type), str(ref_id), str(label or ""), now_iso()),
        )
    return {"ok": True, "snapshotUid": snapshot_uid, "refType": ref_type, "refId": ref_id}


def list_fixed_snapshots(plasmid_id: int | None = None, entry_uid: str | None = None) -> list[dict]:
    import server

    with server.db() as c:
        if plasmid_id is not None:
            lib = c.execute("SELECT entry_uid FROM library_plasmids WHERE id=?", (plasmid_id,)).fetchone()
            uid = lib["entry_uid"] if lib else None
            rows = c.execute(
                "SELECT * FROM fixed_snapshots WHERE plasmid_id=? OR (entry_uid=? AND ? IS NOT NULL) ORDER BY id DESC",
                (plasmid_id, uid, uid),
            ).fetchall()
        elif entry_uid:
            rows = c.execute(
                "SELECT * FROM fixed_snapshots WHERE entry_uid=? ORDER BY id DESC", (entry_uid,)
            ).fetchall()
        else:
            rows = c.execute("SELECT * FROM fixed_snapshots ORDER BY id DESC").fetchall()

        refs_by_snap: dict[int, list[dict]] = defaultdict(list)
        if rows:
            ids = [r["id"] for r in rows]
            placeholders = ",".join("?" for _ in ids)
            for ref in c.execute(
                f"SELECT snapshot_id,ref_type,ref_id,label,created_at FROM snapshot_references WHERE snapshot_id IN ({placeholders}) ORDER BY id",
                ids,
            ).fetchall():
                refs_by_snap[ref["snapshot_id"]].append(
                    {
                        "refType": ref["ref_type"],
                        "refId": ref["ref_id"],
                        "label": ref["label"],
                        "createdAt": ref["created_at"],
                    }
                )
    return [
        {
            "id": r["id"],
            "snapshotUid": r["snapshot_uid"],
            "plasmidId": r["plasmid_id"],
            "entryUid": r["entry_uid"],
            "sourceVersionId": r["source_version_id"],
            "name": r["file_name"],
            "sha256": r["sha256"],
            "size": r["file_size"],
            "createdAt": r["created_at"],
            "label": r["label"],
            "reason": r["reason"],
            "references": refs_by_snap.get(r["id"], []),
            "referenceCount": len(refs_by_snap.get(r["id"], [])),
        }
        for r in rows
    ]


def preview_fixed_snapshot(snapshot_uid: str) -> dict:
    import server

    with server.LOCK, server.db() as c:
        row = c.execute("SELECT * FROM fixed_snapshots WHERE snapshot_uid=?", (snapshot_uid,)).fetchone()
        if not row:
            raise FileNotFoundError("固定快照不存在")
        parsed = server.parse_dna(Path(row["snapshot_path"]))
        if parsed["sha256"] != row["sha256"]:
            raise ValueError("固定快照校验失败")
        alignments = (
            server.preview_alignments(c, row["plasmid_id"], parsed)
            if row["plasmid_id"]
            and c.execute("SELECT 1 FROM library_plasmids WHERE id=?", (row["plasmid_id"],)).fetchone()
            else [{"name": a["name"], "alignedAt": a["alignedAt"], "firstSeenAt": None} for a in parsed["alignments"]]
        )
    return {
        "snapshotUid": row["snapshot_uid"],
        "plasmidId": row["plasmid_id"],
        "entryUid": row["entry_uid"],
        "name": row["file_name"],
        "label": row["label"],
        "reason": row["reason"],
        "length": len(parsed["sequence"]),
        "circular": parsed["circular"],
        "features": parsed["features"],
        "primers": parsed["primers"],
        "alignments": alignments,
        "alignmentFileDate": parsed["alignmentFileDate"],
        "sha256": row["sha256"],
        "createdAt": row["created_at"],
    }


def delete_fixed_snapshot(snapshot_uid: str) -> dict:
    import server

    with server.LOCK:
        with server.db() as c:
            row = c.execute("SELECT * FROM fixed_snapshots WHERE snapshot_uid=?", (snapshot_uid,)).fetchone()
            if not row:
                raise FileNotFoundError("固定快照不存在")
            refs = c.execute(
                "SELECT ref_type,ref_id,label,created_at FROM snapshot_references WHERE snapshot_id=? ORDER BY id",
                (row["id"],),
            ).fetchall()
            if refs:
                raise StructuredApiError(
                    f"该固定快照仍被 {len(refs)} 条记录引用，无法直接删除",
                    code="SNAPSHOT_REFERENCED",
                    status=409,
                    details={
                        "snapshotUid": snapshot_uid,
                        "referenceCount": len(refs),
                        "references": [
                            {
                                "refType": r["ref_type"],
                                "refId": r["ref_id"],
                                "label": r["label"],
                                "createdAt": r["created_at"],
                            }
                            for r in refs
                        ],
                    },
                )
            path = Path(row["snapshot_path"])
            c.execute("DELETE FROM fixed_snapshots WHERE id=?", (row["id"],))
        if server.STORAGE_ROOT.resolve() in path.resolve().parents:
            path.unlink(missing_ok=True)
    return {"ok": True, "snapshotUid": snapshot_uid}


# ---------------------------------------------------------------------------
# Backup, Restore, Storage Migration, and Trash Integration for Fixed Snapshots
# ---------------------------------------------------------------------------


def stage_snapshot_migration(c, target_dir, created, journal, progress, cancel):
    import server
    import versions

    rows = c.execute("SELECT * FROM fixed_snapshots ORDER BY id").fetchall()
    changes = []
    old_paths = set()
    folder = target_dir / ".plasmora-history" / "snapshots"
    for index, row in enumerate(rows):
        server.check_cancel(cancel)
        server.report_progress(progress, "move", index, len(rows), "正在迁移固定快照")
        old = Path(row["snapshot_path"])
        old_paths.add(old)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / server.safe_storage_name(f"{row['snapshot_uid']}.dna", folder)
        journal["created"].append(str(target))
        server._write_migration_journal(journal)
        versions.copy_checked(old, target, row["sha256"], row["file_size"])
        created.append(target)
        changes.append((str(target), row["id"]))
    return changes, old_paths


def backup_snapshots(snapshot_db, archive, manifest, progress=None, cancel=None):
    import server

    exists = snapshot_db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='fixed_snapshots' AND type='table'"
    ).fetchone()
    rows = snapshot_db.execute(
        "SELECT id,snapshot_uid,snapshot_path,sha256,file_size FROM fixed_snapshots ORDER BY id"
    ).fetchall() if exists else []
    if not rows:
        return
    manifest["snapshots"] = []
    for index, row in enumerate(rows):
        server.check_cancel(cancel)
        server.report_progress(progress, "backup", index, len(rows), "正在备份固定快照")
        with Path(row["snapshot_path"]).open("rb") as source, archive.open(f"snapshots/{row['id']}.dna", "w") as output:
            digest, size = server._copy_with_hash(source, output)
        if (digest, size) != (row["sha256"], row["file_size"]):
            raise ValueError("固定快照校验失败，已停止备份")
        manifest["snapshots"].append({"id": row["id"], "uid": row["snapshot_uid"], "sha256": digest, "size": size})


def verify_snapshots(snapshot_db, archive, manifest, work, extract, cancel=None):
    import server

    exists = snapshot_db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='fixed_snapshots' AND type='table'"
    ).fetchone()
    rows = snapshot_db.execute("SELECT * FROM fixed_snapshots ORDER BY id").fetchall() if exists else []
    files = manifest.get("snapshots", [])
    if not isinstance(files, list) or len(files) != len(rows):
        raise ValueError("备份固定快照清单与数据库不一致")
    by_id = {entry["id"]: entry for entry in files}
    if len(by_id) != len(rows) or set(by_id) != {row["id"] for row in rows}:
        raise ValueError("备份固定快照清单无效")
    for row in rows:
        server.check_cancel(cancel)
        entry = by_id[row["id"]]
        if (entry["sha256"], entry["size"]) != (row["sha256"], row["file_size"]):
            raise ValueError("备份固定快照校验信息不一致")
        path = Path(work) / f"snapshot-{row['id']}.dna"
        with archive.open(f"snapshots/{row['id']}.dna") as source:
            if extract:
                with path.open("xb") as output:
                    digest, size = server._copy_with_hash(source, output)
            else:
                digest, size = server._copy_with_hash(source)
        if (digest, size) != (row["sha256"], row["file_size"]):
            raise ValueError("备份固定快照内容校验失败")


def restore_backup_snapshots(c, work, created):
    import server
    import versions

    init_schema(c)
    rows = c.execute("SELECT * FROM fixed_snapshots ORDER BY id").fetchall()
    col_names = [col[1] for col in c.execute("PRAGMA table_info(fixed_snapshots)")]
    folder = _snapshot_dir()
    for row in rows:
        item = dict(zip(col_names, row))
        source = Path(work) / f"snapshot-{item['id']}.dna"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{item['snapshot_uid']}-{uuid4().hex[:8]}.dna"
        versions.copy_checked(source, target, item["sha256"], item["file_size"])
        created.append(target)
        c.execute("UPDATE fixed_snapshots SET snapshot_path=? WHERE id=?", (str(target), item["id"]))


def archive_entry_snapshots(c, item_id: int, entry_uid: str, folder: Path) -> list[dict]:
    import versions

    rows = c.execute(
        "SELECT * FROM fixed_snapshots WHERE plasmid_id=? OR entry_uid=? ORDER BY id",
        (item_id, entry_uid),
    ).fetchall()
    archived = []
    try:
        for row in rows:
            target = folder / f"{uuid4().hex}.dna"
            versions.copy_checked(row["snapshot_path"], target, row["sha256"], row["file_size"])
            refs = [
                dict(r)
                for r in c.execute(
                    "SELECT ref_type,ref_id,label,created_at FROM snapshot_references WHERE snapshot_id=?",
                    (row["id"],),
                ).fetchall()
            ]
            item = dict(row)
            item["archive_path"] = str(target)
            item["references"] = refs
            archived.append(item)
    except Exception:
        for item in archived:
            Path(item["archive_path"]).unlink(missing_ok=True)
        raise
    return archived


def delete_entry_snapshots_from_db(c, item_id: int, entry_uid: str) -> set[Path]:
    rows = c.execute(
        "SELECT id,snapshot_path FROM fixed_snapshots WHERE plasmid_id=? OR entry_uid=?",
        (item_id, entry_uid),
    ).fetchall()
    paths = {Path(r["snapshot_path"]) for r in rows}
    for r in rows:
        c.execute("DELETE FROM snapshot_references WHERE snapshot_id=?", (r["id"],))
        c.execute("DELETE FROM fixed_snapshots WHERE id=?", (r["id"],))
    return paths


def restore_trashed_snapshots(c, item_id: int, entry_uid: str, archived_rows: list[dict], created: list[Path]) -> None:
    import server
    import versions

    folder = _snapshot_dir()
    for row in archived_rows:
        source = Path(row["archive_path"])
        if (server.LOCAL_DATA / "Trash").resolve() not in source.resolve().parents:
            raise ValueError("固定快照回收站路径无效")
        folder.mkdir(parents=True, exist_ok=True)
        uid = row["snapshot_uid"]
        if c.execute("SELECT 1 FROM fixed_snapshots WHERE snapshot_uid=?", (uid,)).fetchone():
            uid = uuid4().hex
        target = folder / server.safe_storage_name(f"{uid}.dna", folder)
        versions.copy_checked(source, target, row["sha256"], row["file_size"])
        created.append(target)
        snap_id = c.execute(
            """
            INSERT INTO fixed_snapshots(
                snapshot_uid, plasmid_id, entry_uid, source_version_id,
                file_name, sha256, file_size, snapshot_path, created_at, label, reason
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                uid, item_id, entry_uid, row.get("source_version_id"),
                row["file_name"], row["sha256"], row["file_size"], str(target),
                row["created_at"], row.get("label", ""), row.get("reason", ""),
            ),
        ).lastrowid
        for ref in row.get("references", []):
            c.execute(
                "INSERT OR IGNORE INTO snapshot_references(snapshot_id,ref_type,ref_id,label,created_at) VALUES(?,?,?,?,?)",
                (snap_id, ref["ref_type"], ref["ref_id"], ref.get("label", ""), ref["created_at"]),
            )


def clean_trash_snapshots(metadata: dict) -> None:
    import server

    for row in metadata.get("fixed_snapshots", []):
        path = Path(row["archive_path"])
        if (server.LOCAL_DATA / "Trash").resolve() not in path.resolve().parents:
            raise ValueError("固定快照回收站路径无效")
        path.unlink(missing_ok=True)

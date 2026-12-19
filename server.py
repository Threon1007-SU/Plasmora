from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import quote, unquote, urlparse
from uuid import uuid4

from recombination import LibraryCalculator, dispatch as recombination_dispatch
import sequence_engine
import sequence_service

SOURCE_ROOT = Path(__file__).resolve().parent
RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", SOURCE_ROOT))
LOCAL_DATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "PlasmidLibrary"
DB_PATH = LOCAL_DATA / "library.sqlite3"
LOG_PATH = LOCAL_DATA / "logs" / "Plasmora.log"
APP_VERSION = "0.11.0"
PROJECT_URL = "https://github.com/Threon1007-SU/Plasmora"
SETTINGS_DIR = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "PlasmidLibrary"
SETTINGS_PATH = SETTINGS_DIR / "settings.json"
DEFAULT_STORAGE = Path.home() / "Documents" / "Plasmora" / "原件"
STORAGE_ROOT = DEFAULT_STORAGE
LEGACY_ROOT = None
LOCK = threading.RLock()
LOGGER = logging.getLogger("plasmora")
SORT_ORDERS = {"name_asc", "name_desc", "import_new", "import_old", "size_large", "size_small"}
CLOSE_BEHAVIORS = {"ask", "tray", "quit"}


def init_logging():
    if LOGGER.handlers:
        return
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(LOG_PATH, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOGGER.addHandler(handler)
    LOGGER.setLevel(logging.INFO)


def report_progress(callback, phase, current, total, message=""):
    if callback:
        callback({"phase": phase, "current": current, "total": total, "message": message})


class OperationCancelled(Exception):
    pass


def check_cancel(cancel):
    if cancel and cancel():
        raise OperationCancelled("操作已取消；已完成的步骤会保留")


def get_close_behavior():
    with db() as c:
        row = c.execute("SELECT value FROM app_settings WHERE key='close_behavior'").fetchone()
    value = row["value"] if row else "ask"
    return value if value in CLOSE_BEHAVIORS else "ask"


def set_close_behavior(value):
    if value not in CLOSE_BEHAVIORS:
        raise ValueError("未知的关闭行为")
    with db() as c:
        c.execute("INSERT INTO app_settings(key,value) VALUES('close_behavior',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (value,))
    return value


def load_legacy_settings():
    global LEGACY_ROOT
    try:
        settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        old_path = settings.get("repository")
        if old_path:
            candidate = Path(old_path).expanduser().resolve()
            if candidate.is_dir():
                LEGACY_ROOT = candidate
    except (OSError, ValueError, TypeError):
        pass


@contextmanager
def db():
    LOCAL_DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def trash_db():
    LOCAL_DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(LOCAL_DATA / "trash.sqlite3", timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_trash():
    (LOCAL_DATA / "Trash").mkdir(parents=True, exist_ok=True)
    with trash_db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS trash_items (
            id INTEGER PRIMARY KEY,
            deleted_at TEXT NOT NULL,
            reason TEXT NOT NULL,
            metadata_json TEXT NOT NULL,
            trash_path TEXT NOT NULL
        )""")


def _archive_plasmid(c, item_id, reason):
    row = c.execute("SELECT * FROM library_plasmids WHERE id=?", (item_id,)).fetchone()
    if not row:
        raise FileNotFoundError("仓库中已没有这条质粒记录")
    source = Path(row["storage_path"])
    if not source.is_file():
        raise FileNotFoundError("原件文件不存在，无法保留可恢复副本")
    metadata = dict(row)
    metadata["tags"] = [dict(tag) for tag in c.execute(
        "SELECT tag,tag_kind FROM plasmid_tags WHERE plasmid_id=?", (item_id,))]
    metadata["groups"] = [group[0] for group in c.execute(
        "SELECT g.name FROM groups g JOIN plasmid_groups pg ON pg.group_id=g.id WHERE pg.plasmid_id=?", (item_id,))]
    folder = LOCAL_DATA / "Trash"
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder / f"{uuid4().hex}.dna"
    try:
        with source.open("rb") as original, destination.open("xb") as output:
            digest, size = _copy_with_hash(original, output)
        if digest != row["sha256"] or size != row["file_size"]:
            raise ValueError("原件已在仓库外修改，请先同步后重试")
        import versions
        metadata['versions'] = versions.archive_history(c, item_id, folder)
        if reason == "deleted":
            metadata['fixed_snapshots'] = sequence_service.archive_entry_snapshots(
                c, item_id, row["entry_uid"], folder
            )
        with trash_db() as trash:
            entry_id = trash.execute(
                "INSERT INTO trash_items(deleted_at,reason,metadata_json,trash_path) VALUES(?,?,?,?)",
                (datetime.now().isoformat(timespec="seconds"), reason,
                 json.dumps(metadata, ensure_ascii=False), str(destination)),
            ).lastrowid
        return entry_id, destination
    except Exception:
        destination.unlink(missing_ok=True)
        import versions
        versions.clean_trash_history(metadata)
        sequence_service.clean_trash_snapshots(metadata)
        raise


def get_trash():
    init_trash()
    with trash_db() as c:
        rows = c.execute("SELECT id,deleted_at,reason,metadata_json FROM trash_items ORDER BY id DESC").fetchall()
    return [{"id": row["id"], "deletedAt": row["deleted_at"], "reason": row["reason"],
             "name": json.loads(row["metadata_json"])["file_name"]} for row in rows]


def restore_trash(entry_id):
    with LOCK:
        with trash_db() as trash:
            entry = trash.execute("SELECT * FROM trash_items WHERE id=?", (entry_id,)).fetchone()
        if not entry:
            raise FileNotFoundError("回收站中没有这条记录")
        metadata = json.loads(entry["metadata_json"])
        if metadata.get('kind') == 'version':
            import versions
            return versions.restore_deleted_version(entry, metadata)
        source = Path(entry["trash_path"])
        if not source.is_file() or (LOCAL_DATA / "Trash").resolve() not in source.resolve().parents:
            raise FileNotFoundError("回收站中的质粒文件不存在")
        STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
        history_created = []
        with db() as c:
            name = metadata["file_name"]
            if c.execute("SELECT 1 FROM library_plasmids WHERE file_name=? COLLATE NOCASE", (name,)).fetchone():
                name = _numbered_import_name(c, name)
            stored_name = safe_storage_name(name, STORAGE_ROOT)
            target = STORAGE_ROOT / stored_name
            try:
                with source.open("rb") as original, target.open("xb") as output:
                    digest, size = _copy_with_hash(original, output)
                if digest != metadata["sha256"] or size != metadata["file_size"]:
                    raise ValueError("回收站文件校验失败")
                old_id = metadata["id"]
                reuse_id = not c.execute("SELECT 1 FROM library_plasmids WHERE id=?", (old_id,)).fetchone()
                restored_uid = metadata.get("entry_uid") or ""
                if not restored_uid or c.execute("SELECT 1 FROM library_plasmids WHERE entry_uid=?", (restored_uid,)).fetchone():
                    restored_uid = uuid4().hex
                columns = "file_name,stored_name,storage_path,sha256,file_size,imported_at,note,favorite,last_viewed_at,file_mtime_ns,alignment_first_seen,entry_uid"
                values = (name, stored_name, str(target), digest, size, metadata["imported_at"],
                          metadata.get("note", ""), metadata.get("favorite", 0),
                          metadata.get("last_viewed_at"), target.stat().st_mtime_ns, metadata.get("alignment_first_seen"),
                          restored_uid)
                if reuse_id:
                    item_id = c.execute(f"INSERT INTO library_plasmids(id,{columns}) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                        (old_id, *values)).lastrowid
                else:
                    item_id = c.execute(f"INSERT INTO library_plasmids({columns}) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                        values).lastrowid
                family_key = metadata.get('version_family_key')
                if not family_key or c.execute('SELECT 1 FROM library_plasmids WHERE version_family_key=? AND id<>?', (family_key, item_id)).fetchone():
                    family_key = uuid4().hex
                entry_uid = restored_uid
                c.execute(
                    'UPDATE library_plasmids SET version_family_key=?,note_rev=?,topology_confirmed=?,topology_override=? WHERE id=?',
                    (family_key, int(metadata.get('note_rev', 0) or 0),
                     int(metadata.get('topology_confirmed', 1) if metadata.get('topology_confirmed') is not None else 1),
                     metadata.get('topology_override'), item_id),
                )
                c.executemany("INSERT INTO plasmid_tags(plasmid_id,tag,tag_kind) VALUES(?,?,?)",
                              [(item_id, tag["tag"], tag["tag_kind"]) for tag in metadata["tags"]])
                parsed = parse_dna(target)
                save_primer_index(c, item_id, parsed)
                sequence_service.save_sequence_index(c, item_id, parsed)
                record_alignment_first_seen(c, item_id, parsed)
                import versions
                versions.restore_history(c, item_id, metadata.get('versions', []), target, history_created)
                if not metadata.get('versions'):
                    versions.register_import(c, item_id)
                sequence_service.restore_trashed_snapshots(
                    c, item_id, entry_uid, metadata.get('fixed_snapshots', []), history_created
                )
                for group_name in metadata["groups"]:
                    group = c.execute("SELECT id FROM groups WHERE name=?", (group_name,)).fetchone()
                    group_id = group["id"] if group else c.execute(
                        "INSERT INTO groups(name,created_at) VALUES(?,?)",
                        (group_name, datetime.now().isoformat(timespec="seconds"))).lastrowid
                    c.execute("INSERT OR IGNORE INTO plasmid_groups(plasmid_id,group_id) VALUES(?,?)", (item_id, group_id))
            except Exception:
                target.unlink(missing_ok=True)
                for created in history_created:
                    created.unlink(missing_ok=True)
                raise
        with trash_db() as trash:
            trash.execute("DELETE FROM trash_items WHERE id=?", (entry_id,))
        source.unlink(missing_ok=True)
        versions.clean_trash_history(metadata)
        sequence_service.clean_trash_snapshots(metadata)
        return {"id": item_id, "name": name}


def purge_trash(entry_id):
    with LOCK, trash_db() as trash:
        entry = trash.execute("SELECT trash_path,metadata_json FROM trash_items WHERE id=?", (entry_id,)).fetchone()
        if not entry:
            raise FileNotFoundError("回收站中没有这条记录")
        path = Path(entry["trash_path"])
        if (LOCAL_DATA / "Trash").resolve() not in path.resolve().parents:
            raise ValueError("回收站路径无效")
        if path.exists():
            path.unlink()
        import versions
        meta = json.loads(entry['metadata_json'])
        versions.clean_trash_history(meta)
        sequence_service.clean_trash_snapshots(meta)
        trash.execute("DELETE FROM trash_items WHERE id=?", (entry_id,))


def parse_dna(path: Path):
    before = path.stat()
    raw = path.read_bytes()
    after = path.stat()
    if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
        raise ValueError("文件仍在写入，请稍后重试")
    digest = hashlib.sha256(raw).hexdigest()
    cached = sequence_service.get_cached_parse(digest)
    if cached is not None:
        cached["file_mtime_ns"] = after.st_mtime_ns
        return cached
    pos = 0
    feature_xml = None
    primer_xml = None
    alignment_xml = None
    notes_xml = None
    sequence = ""
    circular = False
    if len(raw) < 19 or raw[5:13] != b"SnapGene":
        raise ValueError("不是可识别的 SnapGene .dna 文件")
    while pos + 5 <= len(raw):
        tag = raw[pos]
        size = int.from_bytes(raw[pos + 1:pos + 5], "big")
        start, end = pos + 5, pos + 5 + size
        if end > len(raw):
            raise ValueError("文件数据不完整")
        data = raw[start:end]
        if tag == 0x00 and data:
            circular = bool(data[0] & 0x01)
            sequence = data[1:].decode("ascii", errors="ignore").upper()
        elif tag == 0x0A:
            feature_xml = data
        elif tag == 0x05:
            primer_xml = data
        elif tag == 0x11:
            alignment_xml = data
        elif tag == 0x06:
            notes_xml = data
        pos = end
    if not sequence:
        raise ValueError("文件中没有 DNA 序列")
    features = []
    if feature_xml:
        root = ET.fromstring(feature_xml)
        for node in root.findall(".//Feature"):
            qualifiers = {}
            for q in node.findall("Q"):
                v = q.find("V")
                if v is None:
                    continue
                value = v.get("text") or v.get("int") or v.get("predef") or ""
                value = re.sub(r"<[^>]*>", " ", html.unescape(value))
                value = re.sub(r"\s+", " ", value).strip()
                if value:
                    qualifiers.setdefault(q.get("name", ""), []).append(value)
            segments = []
            for seg in node.findall("Segment"):
                match = re.match(r"(\d+)-(\d+)", seg.get("range", ""))
                if match:
                    segments.append([int(match.group(1)), int(match.group(2))])
            features.append({
                "name": node.get("name", "Unnamed feature"),
                "type": node.get("type", "misc_feature"),
                "direction": int(node.get("directionality", "0") or 0),
                "segments": segments,
                "qualifiers": qualifiers,
            })
    tags = extract_tags(features)
    primers = parse_primers(primer_xml, len(sequence)) if primer_xml else []
    alignments = parse_alignments(alignment_xml) if alignment_xml else []
    result = {"sequence": sequence, "circular": circular, "features": features, "primers": primers,
              "alignments": alignments, "alignmentFileDate": snapgene_modified_date(notes_xml) if alignments and notes_xml else None,
              "sha256": digest, "tags": tags, "file_size": len(raw), "file_mtime_ns": after.st_mtime_ns}
    sequence_service.put_cached_parse(digest, result)
    return result


def parse_alignments(xml):
    """Read the metadata of sequences stored in the SnapGene 0x11 packet."""
    try:
        root = ET.fromstring(xml)
    except (ET.ParseError, LookupError, ValueError):
        return []
    if root.tag != "AlignableSequences":
        return []
    alignments = []
    occurrences = Counter()
    for node in root.findall("Sequence"):
        name = node.get("name", "").strip()
        identity = (node.get("ID", ""), name)
        occurrences[identity] += 1
        alignments.append({
            "name": name,
            "alignedAt": (node.get("alignedAt") or node.get("alignmentTime") or "").strip() or None,
            "key": json.dumps((*identity, occurrences[identity]), ensure_ascii=False),
        })
    return alignments


def snapgene_modified_date(xml):
    try:
        root = ET.fromstring(xml)
        value = root.findtext("LastModified", "").strip()
        return datetime.strptime(value, "%Y.%m.%d").date().isoformat()
    except (ET.ParseError, LookupError, ValueError):
        return None


def parse_primers(xml, sequence_length):
    """Read saved primers; display binding coordinates as 1-based inclusive ranges."""
    root = ET.fromstring(xml)

    def text(value):
        return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", html.unescape(value or ""))).strip()

    def number(value):
        try:
            result = float(value)
            return result if float('-inf') < result < float('inf') else None
        except (TypeError, ValueError):
            return None

    params = root.find(".//HybridizationParams")
    minimum_length = number(params.get("minContinuousMatchLen")) if params is not None else None
    minimum_tm = number(params.get("minMeltingTemperature")) if params is not None else None
    primers = []
    for node in root.findall(".//Primer"):
        sequence = re.sub(r"\s+", "", node.get("sequence", ""))
        sites, seen = [], set()
        for site in node.findall(".//BindingSite"):
            match = re.fullmatch(r"(\d+)-(\d+)", site.get("location", ""))
            if not match:
                continue
            # Unlike Feature ranges, saved primer ranges use zero-based inclusive positions.
            start, end = (int(value) + 1 for value in match.groups())
            if not (1 <= start <= sequence_length and 1 <= end <= sequence_length):
                continue
            annealed = re.sub(r"\s+", "", site.get("annealedBases", ""))
            tm = number(site.get("meltingTemperature"))
            if minimum_length is not None and annealed and len(annealed) < minimum_length:
                continue
            if minimum_tm is not None and tm is not None and tm < minimum_tm:
                continue
            strand = -1 if site.get("boundStrand") == "1" else 1
            key = (start, end, strand)
            if key in seen:
                continue
            seen.add(key)
            sites.append({"start": start, "end": end, "strand": strand,
                          "annealedSequence": annealed, "meltingTemperature": tm})
        upper = sequence.upper()
        gc = round(100 * (upper.count("G") + upper.count("C")) / len(upper), 1) if upper and set(upper) <= set("ACGT") else None
        primers.append({"name": text(node.get("name")), "sequence": sequence, "length": len(sequence),
                        "gcPercent": gc, "description": text(node.get("description")), "bindingSites": sites})
    return primers


def init_primer_index(c):
    columns = {row[1] for row in c.execute("PRAGMA table_info(library_plasmids)")}
    if "primer_indexed" not in columns:
        c.execute("ALTER TABLE library_plasmids ADD COLUMN primer_indexed INTEGER NOT NULL DEFAULT 0")
    c.execute("""CREATE TABLE IF NOT EXISTS plasmid_primer_names (
        plasmid_id INTEGER NOT NULL REFERENCES library_plasmids(id) ON DELETE CASCADE,
        name TEXT NOT NULL COLLATE NOCASE,
        PRIMARY KEY (plasmid_id, name)
    )""")


def save_primer_index(c, item_id, parsed):
    c.execute("DELETE FROM plasmid_primer_names WHERE plasmid_id=?", (item_id,))
    c.executemany("INSERT OR IGNORE INTO plasmid_primer_names(plasmid_id,name) VALUES(?,?)",
                  [(item_id, primer["name"]) for primer in parsed["primers"] if primer["name"]])
    c.execute("UPDATE library_plasmids SET primer_indexed=1 WHERE id=?", (item_id,))


def init_alignment_tracking(c):
    columns = {row[1] for row in c.execute("PRAGMA table_info(library_plasmids)")}
    if "alignment_first_seen" not in columns:
        c.execute("ALTER TABLE library_plasmids ADD COLUMN alignment_first_seen TEXT")


def record_alignment_first_seen(c, item_id, parsed):
    stored = c.execute("SELECT alignment_first_seen FROM library_plasmids WHERE id=?", (item_id,)).fetchone()[0]
    first_seen = json.loads(stored) if stored is not None else {}
    new_keys = {alignment["key"] for alignment in parsed["alignments"]} - first_seen.keys()
    if stored is None or new_keys:
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        first_seen.update(dict.fromkeys(new_keys, stamp))
        c.execute("UPDATE library_plasmids SET alignment_first_seen=? WHERE id=?",
                  (json.dumps(first_seen, ensure_ascii=False), item_id))


def preview_alignments(c, item_id, parsed):
    if not parsed["alignments"]:
        return []
    stored = c.execute("SELECT alignment_first_seen FROM library_plasmids WHERE id=?", (item_id,)).fetchone()[0]
    first_seen = json.loads(stored) if stored is not None else {}
    if merge_saved_alignment_times(c, item_id, parsed, first_seen):
        c.execute("UPDATE library_plasmids SET alignment_first_seen=? WHERE id=?",
                  (json.dumps(first_seen, ensure_ascii=False), item_id))
    return [{"name": alignment["name"], "alignedAt": alignment["alignedAt"],
             "firstSeenAt": first_seen.get(alignment["key"])} for alignment in parsed["alignments"]]


def merge_saved_alignment_times(c, item_id, parsed, first_seen):
    """Merge the earliest saved evidence for the alignments in this preview."""
    pending = {alignment["key"] for alignment in parsed["alignments"]}
    observed = {key: datetime.fromisoformat(first_seen[key]).astimezone()
                for key in pending if first_seen.get(key)}
    revisions = c.execute("SELECT modified_at,snapshot_path,sha256 FROM plasmid_versions WHERE plasmid_id=?",
                          (item_id,)).fetchall()
    dated_revisions = [(datetime.fromisoformat(row["modified_at"]).astimezone(), row) for row in revisions]
    snapshots = {parsed["sha256"]: pending.copy()}
    updated = False
    for timestamp, revision in sorted(dated_revisions, key=lambda entry: entry[0]):
        pending = {key for key in pending if key not in observed or timestamp < observed[key]}
        if not pending:
            break
        digest = revision["sha256"]
        if digest not in snapshots:
            try:
                saved = parse_dna(Path(revision["snapshot_path"]))
            except (OSError, ValueError, ET.ParseError):
                continue
            if saved["sha256"] != digest:
                continue
            snapshots[digest] = {alignment["key"] for alignment in saved["alignments"]}
        found = pending & snapshots[digest]
        for key in found:
            first_seen[key] = revision["modified_at"]
        if found:
            updated = True
            pending.difference_update(found)
    return updated


def extract_tags(features):
    tags = {}
    for feature in features:
        name = feature.get("name", "").strip()
        if name:
            tags.setdefault(name.casefold(), {"tag": name, "kind": "feature"})
        for key in ("gene", "label", "product", "locus_tag", "standard_name"):
            for value in feature.get("qualifiers", {}).get(key, []):
                value = re.sub(r"\s+", " ", str(value)).strip()
                if value:
                    tags.setdefault(value.casefold(), {"tag": value, "kind": key})
    return list(tags.values())


def init_db():
    global STORAGE_ROOT
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS library_plasmids (
            id INTEGER PRIMARY KEY,
            file_name TEXT NOT NULL,
            stored_name TEXT NOT NULL,
            storage_path TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            file_size INTEGER NOT NULL,
            imported_at TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            favorite INTEGER NOT NULL DEFAULT 0,
            last_viewed_at TEXT,
            file_mtime_ns INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS plasmid_tags (
            plasmid_id INTEGER NOT NULL REFERENCES library_plasmids(id) ON DELETE CASCADE,
            tag TEXT NOT NULL COLLATE NOCASE,
            tag_kind TEXT NOT NULL,
            PRIMARY KEY (plasmid_id, tag, tag_kind)
        );
        CREATE INDEX IF NOT EXISTS idx_plasmid_tags_tag ON plasmid_tags(tag COLLATE NOCASE);
        CREATE TABLE IF NOT EXISTS groups (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS plasmid_groups (
            plasmid_id INTEGER NOT NULL REFERENCES library_plasmids(id) ON DELETE CASCADE,
            group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
            PRIMARY KEY (plasmid_id, group_id)
        );
        CREATE TABLE IF NOT EXISTS synonym_clusters (
            id INTEGER PRIMARY KEY
        );
        CREATE TABLE IF NOT EXISTS synonym_terms (
            id INTEGER PRIMARY KEY,
            cluster_id INTEGER NOT NULL REFERENCES synonym_clusters(id) ON DELETE CASCADE,
            term TEXT NOT NULL,
            term_key TEXT NOT NULL UNIQUE
        );
        CREATE INDEX IF NOT EXISTS idx_synonym_terms_cluster ON synonym_terms(cluster_id);
        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """)
        plasmid_columns = {row["name"] for row in c.execute("PRAGMA table_info(library_plasmids)")}
        if "note" not in plasmid_columns:
            c.execute("ALTER TABLE library_plasmids ADD COLUMN note TEXT NOT NULL DEFAULT ''")
        if "favorite" not in plasmid_columns:
            c.execute("ALTER TABLE library_plasmids ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0")
        if "last_viewed_at" not in plasmid_columns:
            c.execute("ALTER TABLE library_plasmids ADD COLUMN last_viewed_at TEXT")
        if "file_mtime_ns" not in plasmid_columns:
            c.execute("ALTER TABLE library_plasmids ADD COLUMN file_mtime_ns INTEGER NOT NULL DEFAULT 0")
        migrate_plasmid_uniqueness(c)
        init_primer_index(c)
        init_alignment_tracking(c)
        import versions
        versions.init_schema(c)
        sequence_service.init_schema(c, DB_PATH, LOCAL_DATA)
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='aliases'").fetchone():
            for row in c.execute("SELECT canonical,alias FROM aliases").fetchall():
                if str(row["canonical"]).strip().casefold() != str(row["alias"]).strip().casefold():
                    save_synonym_cluster(c, [row["canonical"], row["alias"]])
            c.execute("DROP TABLE aliases")
            c.execute("INSERT OR IGNORE INTO app_settings(key,value) VALUES('synonym_seeded','1')")
        if not c.execute("SELECT 1 FROM app_settings WHERE key='synonym_seeded'").fetchone():
            save_synonym_cluster(c, ["ITPR1", "IP3R1"])
            c.execute("INSERT INTO app_settings(key,value) VALUES('synonym_seeded','1')")
        row = c.execute("SELECT value FROM app_settings WHERE key='storage_dir'").fetchone()
        if row:
            STORAGE_ROOT = Path(row["value"]).expanduser()
        else:
            STORAGE_ROOT = DEFAULT_STORAGE
            c.execute("INSERT INTO app_settings(key,value) VALUES('storage_dir',?)", (str(STORAGE_ROOT),))
    STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
    init_trash()
    recover_storage_migration()
    migrate_legacy_database()


def clean_synonym_terms(raw_terms):
    if not isinstance(raw_terms, list):
        raise ValueError("请提供同义词列表")
    terms = {}
    for value in raw_terms:
        if not isinstance(value, str):
            raise ValueError("同义词必须是文字")
        term = value.strip()
        if not term or len(term) > 100 or any(char in term for char in "\r\n"):
            raise ValueError("每个同义词应为 1–100 个字符")
        key = re.sub(r"[\s_-]+", "", term).casefold()
        if not key:
            raise ValueError("同义词需要包含字母或数字")
        terms.setdefault(key, term)
    if not 2 <= len(terms) <= 100:
        raise ValueError("每个集群需要 2–100 个不同的词")
    return terms


def save_synonym_cluster(c, raw_terms, cluster_id=None):
    terms = clean_synonym_terms(raw_terms)
    if cluster_id is not None and not c.execute("SELECT 1 FROM synonym_clusters WHERE id=?", (cluster_id,)).fetchone():
        raise FileNotFoundError("同义词集群不存在")
    keys = list(terms)
    placeholders = ",".join("?" for _ in keys)
    matching = c.execute(f"SELECT DISTINCT cluster_id FROM synonym_terms WHERE term_key IN ({placeholders})", keys).fetchall()
    matched_ids = {row["cluster_id"] for row in matching}
    if cluster_id is None:
        cluster_id = min(matched_ids) if matched_ids else c.execute("INSERT INTO synonym_clusters DEFAULT VALUES").lastrowid
    else:
        c.execute(f"DELETE FROM synonym_terms WHERE cluster_id=? AND term_key NOT IN ({placeholders})", [cluster_id, *keys])
    for other_id in sorted(matched_ids - {cluster_id}):
        c.execute("UPDATE synonym_terms SET cluster_id=? WHERE cluster_id=?", (cluster_id, other_id))
        c.execute("DELETE FROM synonym_clusters WHERE id=?", (other_id,))
    for key, term in terms.items():
        c.execute("INSERT INTO synonym_terms(cluster_id,term,term_key) VALUES(?,?,?) ON CONFLICT(term_key) DO UPDATE SET term=excluded.term", (cluster_id, term, key))
    return cluster_id


def get_synonym_clusters():
    with db() as c:
        rows = c.execute("SELECT c.id,t.term FROM synonym_clusters c JOIN synonym_terms t ON t.cluster_id=c.id ORDER BY c.id,t.term COLLATE NOCASE").fetchall()
    clusters = {}
    for row in rows:
        clusters.setdefault(row["id"], {"id": row["id"], "terms": []})["terms"].append(row["term"])
    return list(clusters.values())


def migrate_plasmid_uniqueness(c):
    unique_indexes = c.execute("PRAGMA index_list(library_plasmids)").fetchall()
    old_hash_constraint = any(
        [column[2] for column in c.execute(f"PRAGMA index_info({index[1]!r})")] == ["sha256"]
        for index in unique_indexes if index[2]
    )
    if old_hash_constraint:
        c.commit()
        c.execute("PRAGMA foreign_keys=OFF")
        try:
            c.execute("BEGIN IMMEDIATE")
            c.execute("""CREATE TABLE library_plasmids_new (
                id INTEGER PRIMARY KEY,
                file_name TEXT NOT NULL,
                stored_name TEXT NOT NULL,
                storage_path TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                file_size INTEGER NOT NULL,
                imported_at TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                favorite INTEGER NOT NULL DEFAULT 0,
                last_viewed_at TEXT,
                file_mtime_ns INTEGER NOT NULL DEFAULT 0
            )""")
            columns = "id,file_name,stored_name,storage_path,sha256,file_size,imported_at,note,favorite,last_viewed_at,file_mtime_ns"
            c.execute(f"INSERT INTO library_plasmids_new({columns}) SELECT {columns} FROM library_plasmids")
            c.execute("DROP TABLE library_plasmids")
            c.execute("ALTER TABLE library_plasmids_new RENAME TO library_plasmids")
            if c.execute("PRAGMA foreign_key_check").fetchone():
                raise sqlite3.IntegrityError("质粒数据库迁移后的分组或标签关联无效")
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.execute("PRAGMA foreign_keys=ON")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_library_plasmids_name_hash ON library_plasmids(file_name COLLATE NOCASE,sha256)")


def safe_storage_name(file_name: str, folder: Path):
    base = Path(file_name).name
    stem, suffix = Path(base).stem, Path(base).suffix or ".dna"
    candidate = base
    serial = 2
    while (folder / candidate).exists():
        candidate = f"{stem} ({serial}){suffix}"
        serial += 1
    return candidate


def inspect_import_conflict(source_path):
    source = Path(source_path).expanduser().resolve()
    if source.suffix.lower() != ".dna" or not source.is_file():
        raise ValueError("请选择有效的 .dna 文件")
    parsed = parse_dna(source)
    with db() as c:
        rows = c.execute("SELECT id,file_name,sha256,file_size,imported_at FROM library_plasmids WHERE file_name=? COLLATE NOCASE ORDER BY id", (source.name,)).fetchall()
    if not rows or any(row["sha256"] == parsed["sha256"] for row in rows):
        return None
    return {"incoming": {"name": source.name, "size": parsed["file_size"], "sha256": parsed["sha256"]},
            "existing": [{"id": row["id"], "name": row["file_name"], "size": row["file_size"],
                          "sha256": row["sha256"], "importedAt": row["imported_at"]} for row in rows],
            "sequenceMatches": sequence_service.inspect_sequence_matches(parsed, source.name)}


def _numbered_import_name(c, name):
    stem, suffix = Path(name).stem, Path(name).suffix
    number = 1
    while True:
        candidate = f"{stem} ({number}){suffix}"
        if not c.execute("SELECT 1 FROM library_plasmids WHERE file_name=? COLLATE NOCASE", (candidate,)).fetchone():
            return candidate
        number += 1


def _replace_imported_plasmid(source, parsed, existing, group_id):
    import versions
    with db() as c:
        history = c.execute('SELECT 1 FROM plasmid_versions WHERE plasmid_id=?', (existing['id'],)).fetchone()
    if history:
        versions.sync_family(existing['id'])
        with db() as c:
            trash_id, _ = _archive_plasmid(c, existing['id'], 'replaced')
        versions.accept_change(existing['id'], source, parsed, force_copy=True)
        with db() as c:
            c.execute('UPDATE library_plasmids SET imported_at=? WHERE id=?', (datetime.now().isoformat(timespec='seconds'), existing['id']))
            grouped = c.execute('INSERT OR IGNORE INTO plasmid_groups(plasmid_id,group_id) VALUES(?,?)', (existing['id'], group_id)).rowcount if group_id is not None else 0
        return {'id': existing['id'], 'name': existing['file_name'], 'replaced': True, 'grouped': grouped, 'trashId': trash_id}
    target = Path(existing["storage_path"])
    if STORAGE_ROOT.resolve() not in target.resolve().parents or not target.is_file():
        raise FileNotFoundError("仓库中的原有质粒文件不存在，无法替换")
    fd, temporary_name = tempfile.mkstemp(prefix=".plasmora-import-", suffix=".tmp", dir=STORAGE_ROOT)
    temporary = Path(temporary_name)
    staged = target.with_name(f".plasmora-original-{existing['id']}-{uuid4().hex}.tmp")
    old_staged = False
    trash_id = None
    try:
        with os.fdopen(fd, "wb") as output, source.open("rb") as original:
            digest, size = _copy_with_hash(original, output)
        if digest != parsed["sha256"] or size != parsed["file_size"]:
            raise ValueError("导入文件在读取过程中发生变化，请重试")
        with db() as c:
            trash_id, _ = _archive_plasmid(c, existing["id"], "replaced")
        os.replace(target, staged)
        old_staged = True
        os.replace(temporary, target)
        with db() as c:
            c.execute("UPDATE library_plasmids SET sha256=?,file_size=?,imported_at=?,file_mtime_ns=? WHERE id=?",
                      (digest, size, datetime.now().isoformat(timespec="seconds"), target.stat().st_mtime_ns, existing["id"]))
            c.execute("DELETE FROM plasmid_tags WHERE plasmid_id=?", (existing["id"],))
            c.executemany("INSERT OR IGNORE INTO plasmid_tags(plasmid_id,tag,tag_kind) VALUES(?,?,?)",
                          [(existing["id"], tag["tag"], tag["kind"]) for tag in parsed["tags"]])
            save_primer_index(c, existing["id"], parsed)
            sequence_service.save_sequence_index(c, existing["id"], parsed)
            record_alignment_first_seen(c, existing["id"], parsed)
            grouped = c.execute("INSERT OR IGNORE INTO plasmid_groups(plasmid_id,group_id) VALUES(?,?)",
                                (existing["id"], group_id)).rowcount if group_id is not None else 0
        try:
            staged.unlink(missing_ok=True)
        except OSError:
            pass
        return {"id": existing["id"], "name": existing["file_name"], "replaced": True, "grouped": grouped,
                "trashId": trash_id}
    except Exception:
        if old_staged:
            target.unlink(missing_ok=True)
            os.replace(staged, target)
        raise
    finally:
        temporary.unlink(missing_ok=True)


def import_one(source_path, group_id=None, on_conflict="copy", existing_id=None):
    source = Path(source_path).expanduser().resolve()
    if source.suffix.lower() != ".dna" or not source.is_file():
        raise ValueError("请选择有效的 .dna 文件")
    parsed = parse_dna(source)
    with LOCK:
        with db() as c:
            if group_id is not None and not c.execute("SELECT 1 FROM groups WHERE id=?", (group_id,)).fetchone():
                raise FileNotFoundError("目标分组不存在")
            duplicate = c.execute("SELECT id,file_name FROM library_plasmids WHERE file_name=? COLLATE NOCASE AND sha256=?", (source.name, parsed["sha256"])).fetchone()
            if duplicate:
                grouped = c.execute("INSERT OR IGNORE INTO plasmid_groups(plasmid_id,group_id) VALUES(?,?)", (duplicate["id"], group_id)).rowcount if group_id is not None else 0
                return {"id": duplicate["id"], "name": duplicate["file_name"], "duplicate": True, "grouped": grouped}
            same_name = c.execute("SELECT id,file_name,storage_path FROM library_plasmids WHERE file_name=? COLLATE NOCASE ORDER BY id", (source.name,)).fetchall()
            if same_name:
                if on_conflict not in {"copy", "keep_existing", "replace"}:
                    raise ValueError("请选择同名文件的处理方式")
                if on_conflict in {"keep_existing", "replace"}:
                    existing = next((row for row in same_name if row["id"] == existing_id), None)
                    if existing is None:
                        raise ValueError("请选择一个仓库中已有的同名质粒")
                    if on_conflict == "keep_existing":
                        grouped = c.execute("INSERT OR IGNORE INTO plasmid_groups(plasmid_id,group_id) VALUES(?,?)", (existing["id"], group_id)).rowcount if group_id is not None else 0
                        return {"id": existing["id"], "name": existing["file_name"], "skipped": True, "grouped": grouped}
                    return _replace_imported_plasmid(source, parsed, existing, group_id)
                name = _numbered_import_name(c, source.name)
            else:
                name = source.name
        STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
        stored_name = safe_storage_name(name, STORAGE_ROOT)
        target = STORAGE_ROOT / stored_name
        created = False
        try:
            with source.open("rb") as original, target.open("xb") as managed:
                created = True
                digest, size = _copy_with_hash(original, managed)
            if digest != parsed["sha256"] or size != parsed["file_size"]:
                raise ValueError("导入文件在读取过程中发生变化，请重试")
            with db() as c:
                duplicate = c.execute("SELECT id,file_name FROM library_plasmids WHERE file_name=? COLLATE NOCASE AND sha256=?", (name, parsed["sha256"])).fetchone()
                if duplicate:
                    grouped = c.execute("INSERT OR IGNORE INTO plasmid_groups(plasmid_id,group_id) VALUES(?,?)", (duplicate["id"], group_id)).rowcount if group_id is not None else 0
                    if created:
                        target.unlink(missing_ok=True)
                    return {"id": duplicate["id"], "name": duplicate["file_name"], "duplicate": True, "grouped": grouped}
                cur = c.execute("INSERT INTO library_plasmids(file_name,stored_name,storage_path,sha256,file_size,imported_at,file_mtime_ns,entry_uid) VALUES(?,?,?,?,?,?,?,?)",
                                (name, stored_name, str(target), parsed["sha256"], parsed["file_size"],
                                 datetime.now().isoformat(timespec="seconds"), target.stat().st_mtime_ns, uuid4().hex))
                item_id = cur.lastrowid
                c.executemany("INSERT OR IGNORE INTO plasmid_tags(plasmid_id,tag,tag_kind) VALUES(?,?,?)",
                              [(item_id, t["tag"], t["kind"]) for t in parsed["tags"]])
                save_primer_index(c, item_id, parsed)
                sequence_service.save_sequence_index(c, item_id, parsed)
                record_alignment_first_seen(c, item_id, parsed)
                import versions
                versions.register_import(c, item_id)
                grouped = c.execute("INSERT INTO plasmid_groups(plasmid_id,group_id) VALUES(?,?)", (item_id, group_id)).rowcount if group_id is not None else 0
            seq_matches = sequence_service.inspect_sequence_matches(parsed, name, exclude_id=item_id)
            return {"id": item_id, "name": name, "duplicate": False, "grouped": grouped, "sequenceMatches": seq_matches}
        except Exception:
            if created:
                target.unlink(missing_ok=True)
            raise


def import_files(paths, group_id=None):
    if group_id is not None and (type(group_id) is not int or group_id <= 0):
        raise ValueError("目标分组无效")
    imported, duplicates, skipped, replaced, errors = [], [], [], [], []
    for path in paths:
        try:
            result = import_one(path, group_id)
            (duplicates if result.get("duplicate") else skipped if result.get("skipped") else replaced if result.get("replaced") else imported).append(result)
        except Exception as exc:
            errors.append({"file": Path(path).name, "error": str(exc)})
    return {"imported": imported, "duplicates": duplicates, "skipped": skipped, "replaced": replaced, "errors": errors,
            "grouped": sum(item["grouped"] for item in imported + duplicates + skipped + replaced),
            "groupId": group_id, "plasmids": get_plasmids()}


def get_plasmids():
    with db() as c:
        rows = c.execute(
            """
            SELECT p.id, p.entry_uid, p.file_name, p.stored_name, p.sha256, p.file_size,
                   p.imported_at, p.note, p.note_rev, p.favorite, p.last_viewed_at,
                   p.primer_indexed, p.alignment_first_seen, p.topology_confirmed,
                   s.seq_length, s.circular, s.has_ambiguous, s.canonical_seq_hash, s.status AS seq_status
            FROM library_plasmids p
            LEFT JOIN plasmid_sequence_index s ON s.plasmid_id = p.id
            ORDER BY p.file_name COLLATE NOCASE
            """
        ).fetchall()
        latest_modified = {}
        for r in c.execute("SELECT plasmid_id, MAX(modified_at) AS latest_mod FROM plasmid_versions GROUP BY plasmid_id"):
            latest_modified[r["plasmid_id"]] = r["latest_mod"]
        snapshot_counts = {}
        for r in c.execute("SELECT plasmid_id, COUNT(*) AS cnt FROM fixed_snapshots WHERE plasmid_id IS NOT NULL GROUP BY plasmid_id"):
            snapshot_counts[r["plasmid_id"]] = r["cnt"]
        primer_names = {}
        for r in c.execute("SELECT plasmid_id,name FROM plasmid_primer_names ORDER BY name COLLATE NOCASE"):
            primer_names.setdefault(r["plasmid_id"], []).append(r["name"])
        tags = {}
        for r in c.execute("SELECT plasmid_id,tag FROM plasmid_tags ORDER BY tag COLLATE NOCASE"):
            tags.setdefault(r["plasmid_id"], []).append(r["tag"])
        groups = {}
        for r in c.execute("SELECT pg.plasmid_id,g.id,g.name FROM plasmid_groups pg JOIN groups g ON g.id=pg.group_id ORDER BY g.name COLLATE NOCASE"):
            groups.setdefault(r["plasmid_id"], []).append((r["id"], r["name"]))
        result = []
        for r in rows:
            align_raw = r["alignment_first_seen"]
            has_alignments = bool(align_raw and align_raw != "{}" and align_raw != "null")
            seq_ok = r["seq_status"] == "ok"
            result.append({
                "id": r["id"], "entryUid": r["entry_uid"], "name": r["file_name"], "storedName": r["stored_name"],
                "size": r["file_size"], "sha256": r["sha256"], "importedAt": r["imported_at"],
                "modifiedAt": latest_modified.get(r["id"]) or r["imported_at"],
                "note": r["note"], "noteRev": int(r["note_rev"] or 0),
                "favorite": bool(r["favorite"]), "lastViewedAt": r["last_viewed_at"],
                "tags": tags.get(r["id"], []),
                "primerNames": primer_names.get(r["id"], []), "primerIndexed": bool(r["primer_indexed"]),
                "groups": [g[1] for g in groups.get(r["id"], [])],
                "groupIds": [g[0] for g in groups.get(r["id"], [])],
                "seqLength": int(r["seq_length"]) if seq_ok and r["seq_length"] else None,
                "circular": bool(r["circular"]) if seq_ok else None,
                "topologyConfirmed": bool(r["topology_confirmed"]),
                "hasAmbiguous": bool(r["has_ambiguous"]) if seq_ok else False,
                "canonicalSeqHash": r["canonical_seq_hash"] if seq_ok else None,
                "seqIndexStatus": r["seq_status"] or "pending",
                "hasAlignments": has_alignments,
                "snapshotCount": snapshot_counts.get(r["id"], 0),
            })
        return result


def check_plasmid_content_conflict(c, item_id, name, digest):
    if c.execute("SELECT 1 FROM library_plasmids WHERE file_name=? COLLATE NOCASE AND sha256=? AND id<>?",
                 (name, digest, item_id)).fetchone():
        raise ValueError("修改后的文件与仓库中的同名质粒完全相同，请先重命名其中一份")


def index_plasmid_content(c, item_id, parsed, mtime_ns):
    c.execute("UPDATE library_plasmids SET sha256=?,file_size=?,file_mtime_ns=? WHERE id=?",
              (parsed["sha256"], parsed["file_size"], mtime_ns, item_id))
    c.execute("DELETE FROM plasmid_tags WHERE plasmid_id=?", (item_id,))
    c.executemany("INSERT OR IGNORE INTO plasmid_tags(plasmid_id,tag,tag_kind) VALUES(?,?,?)",
                  [(item_id, tag["tag"], tag["kind"]) for tag in parsed["tags"]])
    save_primer_index(c, item_id, parsed)
    sequence_service.save_sequence_index(c, item_id, parsed)
    record_alignment_first_seen(c, item_id, parsed)


def sync_plasmid(item_id, parsed=None):
    with LOCK:
        with db() as c:
            row = c.execute(
                """
                SELECT p.id, p.file_name, p.storage_path, p.sha256, p.file_size, p.file_mtime_ns,
                       p.primer_indexed, p.alignment_first_seen IS NULL AS alignment_pending,
                       (s.plasmid_id IS NULL OR s.status <> 'ok' OR s.sha256 <> p.sha256 OR s.parser_version <> ?) AS seq_pending
                FROM library_plasmids p
                LEFT JOIN plasmid_sequence_index s ON s.plasmid_id = p.id
                WHERE p.id=?
                """,
                (sequence_engine.PARSER_VERSION, item_id),
            ).fetchone()
        if not row:
            raise FileNotFoundError("仓库中已没有这条质粒记录")
        path = Path(row["storage_path"])
        if not path.is_file():
            raise FileNotFoundError("导入的原件文件不存在，请检查仓库目录")
        parsed = parsed or parse_dna(path)
        stat = path.stat()
        if parsed["file_size"] != stat.st_size or parsed.get("file_mtime_ns", stat.st_mtime_ns) != stat.st_mtime_ns:
            raise ValueError("文件仍在写入，请稍后重试")
        changed = parsed["sha256"] != row["sha256"] or parsed["file_size"] != row["file_size"]
        if changed:
            import versions
            if versions.accept_change(item_id, path, parsed) is not None:
                return parsed, True
        with db() as c:
            if changed:
                check_plasmid_content_conflict(c, item_id, row["file_name"], parsed["sha256"])
                index_plasmid_content(c, item_id, parsed, stat.st_mtime_ns)
            else:
                c.execute("UPDATE library_plasmids SET file_mtime_ns=? WHERE id=?",
                          (stat.st_mtime_ns, item_id))
                if not row["primer_indexed"]:
                    save_primer_index(c, item_id, parsed)
                if row["seq_pending"]:
                    sequence_service.save_sequence_index(c, item_id, parsed)
                if row["alignment_pending"]:
                    record_alignment_first_seen(c, item_id, parsed)
        return parsed, changed or not row["primer_indexed"] or bool(row["seq_pending"])


def sync_plasmid_if_changed(item_id):
    with db() as c:
        row = c.execute("SELECT id,storage_path,sha256,file_size,file_mtime_ns,primer_indexed,alignment_first_seen IS NULL AS alignment_pending FROM library_plasmids WHERE id=?",
                        (item_id,)).fetchone()
    if not row:
        raise FileNotFoundError("仓库中已没有这条质粒记录")
    path = Path(row["storage_path"])
    stat = path.stat()
    if not row["primer_indexed"] or row["alignment_pending"]:
        _, changed = sync_plasmid(item_id)
        return changed
    if stat.st_mtime_ns == row["file_mtime_ns"] and stat.st_size == row["file_size"]:
        return False
    if stat.st_size == row["file_size"]:
        with path.open("rb") as source:
            digest, _ = _copy_with_hash(source)
        if digest == row["sha256"]:
            with db() as c:
                c.execute("UPDATE library_plasmids SET file_mtime_ns=? WHERE id=?", (stat.st_mtime_ns, item_id))
            return False
    _, changed = sync_plasmid(item_id)
    return changed


def sync_changed_plasmids(progress=None, cancel=None):
    with LOCK, db() as c:
        rows = c.execute("SELECT id,file_name,storage_path,sha256,file_size,file_mtime_ns FROM library_plasmids ORDER BY id").fetchall()
    updated, errors = [], []
    for index, row in enumerate(rows, 1):
        check_cancel(cancel)
        report_progress(progress, "sync", index - 1, len(rows), row["file_name"])
        try:
            import versions
            if versions.sync_family(row["id"]):
                updated.append(row["id"])
        except Exception as exc:
            LOGGER.exception("同步质粒失败：%s", row["file_name"])
            errors.append({"id": row["id"], "name": row["file_name"], "error": str(exc)})
    report_progress(progress, "sync", len(rows), len(rows), "同步完成")
    return {"updated": updated, "errors": errors, "checked": len(rows)}


def managed_plasmid_path(item_id):
    with db() as c:
        row = c.execute("SELECT storage_path FROM library_plasmids WHERE id=?", (item_id,)).fetchone()
    if not row:
        raise FileNotFoundError("仓库中已没有这条质粒记录")
    path = Path(row["storage_path"])
    if not path.is_file():
        raise FileNotFoundError("导入的原件文件不存在，请检查仓库目录")
    return path


def rename_plasmid(item_id, name):
    name = str(name).strip()
    if not name or name in {".", ".."} or any(c in name for c in '<>:"/\\|?*') or name.endswith((" ", ".")):
        raise ValueError("请输入有效的质粒名称，不能包含文件路径或特殊字符")
    if not name.lower().endswith(".dna"):
        name += ".dna"
    if len(name) > 200:
        raise ValueError("质粒名称不能超过 200 个字符")
    with LOCK, db() as c:
        current = c.execute("SELECT sha256 FROM library_plasmids WHERE id=?", (item_id,)).fetchone()
        if not current:
            raise FileNotFoundError("仓库中已没有这条质粒记录")
        if c.execute("SELECT 1 FROM library_plasmids WHERE file_name=? COLLATE NOCASE AND sha256=? AND id<>?", (name, current["sha256"], item_id)).fetchone():
            raise ValueError("已有同名且内容相同的质粒")
        c.execute("UPDATE library_plasmids SET file_name=? WHERE id=?", (name, item_id))
    return name


def update_plasmid_note_versioned(item_id, note, expected_rev=None):
    if not isinstance(note, str) or len(note) > 10000:
        raise ValueError("备注不能超过 10000 个字符")
    if expected_rev is not None and (type(expected_rev) is not int or expected_rev < 0):
        raise ValueError("无效的备注修订号")
    with LOCK, db() as c:
        row = c.execute("SELECT note, note_rev FROM library_plasmids WHERE id=?", (item_id,)).fetchone()
        if not row:
            raise FileNotFoundError("仓库中已没有这条质粒记录")
        current_rev = int(row["note_rev"] or 0)
        if expected_rev is not None and current_rev != expected_rev:
            raise sequence_service.StructuredApiError(
                "备注已被其他操作更新，请核对差异后再保存",
                code="NOTE_CONFLICT",
                status=409,
                details={
                    "itemId": item_id,
                    "expectedRev": expected_rev,
                    "currentRev": current_rev,
                    "currentNote": row["note"],
                },
            )
        new_rev = current_rev + 1
        c.execute("UPDATE library_plasmids SET note=?, note_rev=? WHERE id=?", (note, new_rev, item_id))
    return note, new_rev


def update_plasmid_note(item_id, note, expected_rev=None):
    saved_note, _ = update_plasmid_note_versioned(item_id, note, expected_rev=expected_rev)
    return saved_note


def set_plasmid_groups(item_id, group_ids):
    if not isinstance(group_ids, list) or any(type(group_id) is not int or group_id <= 0 for group_id in group_ids):
        raise ValueError('请选择有效的分组')
    selected = set(group_ids)
    with LOCK, db() as c:
        if not c.execute('SELECT 1 FROM library_plasmids WHERE id=?', (item_id,)).fetchone():
            raise FileNotFoundError('仓库中已没有这条质粒记录')
        if not selected.issubset(row['id'] for row in c.execute('SELECT id FROM groups')):
            raise ValueError('选择中包含已删除的分组，请重新选择')
        c.execute('DELETE FROM plasmid_groups WHERE plasmid_id=?', (item_id,))
        c.executemany('INSERT INTO plasmid_groups(plasmid_id,group_id) VALUES(?,?)',
                      [(item_id, group_id) for group_id in selected])


def set_plasmid_favorite(item_id, favorite):
    if not isinstance(favorite, bool):
        raise ValueError("收藏状态必须为是或否")
    with LOCK, db() as c:
        cur = c.execute("UPDATE library_plasmids SET favorite=? WHERE id=?", (int(favorite), item_id))
        if not cur.rowcount:
            raise FileNotFoundError("仓库中已没有这条质粒记录")
    return favorite


def mark_plasmid_viewed(item_id):
    viewed_at = datetime.now().isoformat(timespec="microseconds")
    with LOCK, db() as c:
        cur = c.execute("UPDATE library_plasmids SET last_viewed_at=? WHERE id=?", (viewed_at, item_id))
        if not cur.rowcount:
            raise FileNotFoundError("仓库中已没有这条质粒记录")
    return viewed_at


def delete_plasmid(item_id):
    with LOCK:
        import versions
        with db() as c:
            has_history = c.execute('SELECT 1 FROM plasmid_versions WHERE plasmid_id=?', (item_id,)).fetchone()
        if has_history:
            versions.sync_family(item_id)
        with db() as c:
            row = c.execute("SELECT storage_path, entry_uid FROM library_plasmids WHERE id=?", (item_id,)).fetchone()
        if not row:
            raise FileNotFoundError("仓库中已没有这条质粒记录")
        path = Path(row["storage_path"])
        # Only an imported copy inside the configured repository may be removed.
        if STORAGE_ROOT.resolve() not in path.resolve().parents:
            raise ValueError("原件路径不在当前仓库中，无法安全删除")
        with db() as c:
            history_paths = versions.version_paths(c, item_id)
            trash_id, _ = _archive_plasmid(c, item_id, "deleted")
            snap_paths = sequence_service.delete_entry_snapshots_from_db(c, item_id, row["entry_uid"])
            c.execute("DELETE FROM library_plasmids WHERE id=?", (item_id,))
        try:
            path.unlink(missing_ok=True)
            for history_path in history_paths | snap_paths:
                if STORAGE_ROOT.resolve() in history_path.resolve().parents:
                    history_path.unlink(missing_ok=True)
        except OSError:
            LOGGER.exception("删除后清理原件失败：%s", path.name)
        return {"trashId": trash_id}


def preview_plasmid(item_id):
    t_total = time.perf_counter()
    with db() as c:
        pre_row = c.execute("SELECT file_name, storage_path, entry_uid, note_rev, topology_confirmed, topology_override FROM library_plasmids WHERE id=?", (item_id,)).fetchone()
    if not pre_row:
        raise FileNotFoundError("仓库中已没有这条质粒记录")
    pre_path = Path(pre_row["storage_path"])
    candidate = None
    t_parse = time.perf_counter()
    if pre_path.is_file():
        try:
            candidate = parse_dna(pre_path)
        except (OSError, ValueError, ET.ParseError):
            candidate = None
    parse_ms = round((time.perf_counter() - t_parse) * 1000, 2)
    t_lock = time.perf_counter()
    with LOCK:
        lock_wait_ms = round((time.perf_counter() - t_lock) * 1000, 2)
        with db() as c:
            row = c.execute("SELECT file_name, storage_path, entry_uid, note_rev, topology_confirmed, topology_override FROM library_plasmids WHERE id=?", (item_id,)).fetchone()
        if not row:
            raise FileNotFoundError("仓库中已没有这条质粒记录")
        cur_path = Path(row["storage_path"])
        use_candidate = None
        if candidate is not None and cur_path == pre_path and cur_path.is_file():
            try:
                st = cur_path.stat()
                if st.st_size == candidate["file_size"] and st.st_mtime_ns == candidate["file_mtime_ns"]:
                    use_candidate = candidate
            except OSError:
                use_candidate = None
        parsed, changed = sync_plasmid(item_id, parsed=use_candidate)
        with db() as c:
            alignments = preview_alignments(c, item_id, parsed)
            snapshots = sequence_service.list_fixed_snapshots(plasmid_id=item_id)
    effective_circular = parsed["circular"] if row["topology_override"] is None else bool(row["topology_override"])
    total_ms = round((time.perf_counter() - t_total) * 1000, 2)
    LOGGER.debug("preview_plasmid id=%s parse_ms=%.2f lock_wait_ms=%.2f total_ms=%.2f", item_id, parse_ms, lock_wait_ms, total_ms)
    return {"id": item_id, "entryUid": row["entry_uid"], "name": row["file_name"], "length": len(parsed["sequence"]),
            "circular": effective_circular, "topologyConfirmed": bool(row["topology_confirmed"]),
            "features": parsed["features"], "primers": parsed["primers"],
            "alignments": alignments, "alignmentFileDate": parsed["alignmentFileDate"],
            "sha256": parsed["sha256"], "noteRev": int(row["note_rev"] or 0),
            "snapshots": snapshots, "metadataChanged": changed}


def _copy_with_hash(source, destination=None):
    digest = hashlib.sha256()
    size = 0
    while chunk := source.read(1024 * 1024):
        digest.update(chunk)
        size += len(chunk)
        if destination is not None:
            destination.write(chunk)
    return digest.hexdigest(), size


def output_path(destination, suffix):
    path = Path(destination).expanduser().absolute()
    if path.suffix.lower() != suffix:
        raise ValueError(f'请选择以 {suffix} 结尾的保存路径')
    return path


def _temporary_archive_path(destination):
    destination = Path(destination).expanduser().absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".plasmora-archive-", suffix=".tmp", dir=destination.parent)
    os.close(fd)
    return destination, Path(name)


def _snapshot_database(target):
    with closing(sqlite3.connect(DB_PATH, timeout=30)) as source, closing(sqlite3.connect(target)) as snapshot:
        source.backup(snapshot)


def backup_library(destination, progress=None, cancel=None):
    destination = output_path(destination, '.plasmora')
    check_cancel(cancel)
    synchronized = sync_changed_plasmids(progress, cancel)
    if synchronized["errors"]:
        raise ValueError(f"有 {len(synchronized['errors'])} 个质粒无法同步，请先检查原件后再备份")
    with LOCK, tempfile.TemporaryDirectory(prefix="plasmora-snapshot-") as work:
        snapshot_path = Path(work) / "library.sqlite3"
        _snapshot_database(snapshot_path)
        with closing(sqlite3.connect(snapshot_path)) as snapshot:
            snapshot.row_factory = sqlite3.Row
            records = snapshot.execute("SELECT id,storage_path,sha256,file_size FROM library_plasmids ORDER BY id").fetchall()
        destination, temporary = _temporary_archive_path(destination)
        try:
            manifest = {"format": "PlasmoraBackup", "version": 1,
                        "createdAt": datetime.now().isoformat(timespec="seconds"), "files": []}
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                archive.write(snapshot_path, "library.sqlite3")
                manifest["dbSha256"] = hashlib.sha256(snapshot_path.read_bytes()).hexdigest()
                for index, record in enumerate(records, 1):
                    check_cancel(cancel)
                    report_progress(progress, "backup", index - 1, len(records), "正在写入质粒原件")
                    path = Path(record["storage_path"])
                    if not path.is_file():
                        raise FileNotFoundError(f"备份失败，缺少质粒文件：{path}")
                    entry = f"files/{record['id']}.dna"
                    with path.open("rb") as source, archive.open(entry, "w") as output:
                        digest, size = _copy_with_hash(source, output)
                    if digest != record["sha256"] or size != record["file_size"]:
                        raise ValueError(f"备份失败，质粒文件与仓库记录不一致：{path.name}")
                    manifest["files"].append({"id": record["id"], "sha256": digest, "size": size})
                import versions
                with closing(sqlite3.connect(snapshot_path)) as snapshot:
                    snapshot.row_factory = sqlite3.Row
                    versions.backup_history(snapshot, archive, manifest, progress, cancel)
                    sequence_service.backup_snapshots(snapshot, archive, manifest, progress, cancel)
                archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            check_cancel(cancel)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
    report_progress(progress, "backup", len(records), len(records), "备份完成")
    return {"path": str(destination), "count": len(manifest["files"])}


def _verify_backup_archive(path, work, extract_files=False, progress=None, cancel=None):
    archive_path = Path(path).expanduser().resolve()
    if not archive_path.is_file():
        raise FileNotFoundError("找不到备份文件")
    with zipfile.ZipFile(archive_path) as archive:
        if "manifest.json" not in archive.namelist() or archive.getinfo("manifest.json").file_size > 10 * 1024 * 1024:
            raise ValueError("备份清单缺失或过大")
        manifest = json.loads(archive.read("manifest.json"))
        if manifest.get("format") != "PlasmoraBackup" or manifest.get("version") != 1:
            raise ValueError("不是受支持的 Plasmora 备份")
        files = manifest.get("files")
        if not isinstance(files, list) or not all(isinstance(item, dict) for item in files):
            raise ValueError("备份文件清单无效")
        expected = {"manifest.json", "library.sqlite3"}
        for item in files:
            if type(item.get("id")) is not int or item["id"] <= 0 or not isinstance(item.get("sha256"), str) or type(item.get("size")) is not int or item["size"] < 0:
                raise ValueError("备份文件清单无效")
            expected.add(f"files/{item['id']}.dna")
        history_files = manifest.get('versions', [])
        if not isinstance(history_files, list):
            raise ValueError('备份副本清单无效')
        for item in history_files:
            if not isinstance(item, dict) or type(item.get('id')) is not int or item['id'] <= 0 or type(item.get('size')) is not int or item['size'] < 0 or not isinstance(item.get('sha256'), str):
                raise ValueError('备份副本清单无效')
            expected.add(f"versions/{item['id']}.dna")
        snapshot_files = manifest.get('snapshots', [])
        if not isinstance(snapshot_files, list):
            raise ValueError('备份固定快照清单无效')
        for item in snapshot_files:
            if not isinstance(item, dict) or type(item.get('id')) is not int or item['id'] <= 0 or type(item.get('size')) is not int or item['size'] < 0 or not isinstance(item.get('sha256'), str):
                raise ValueError('备份固定快照清单无效')
            expected.add(f"snapshots/{item['id']}.dna")
        names = archive.namelist()
        if len(names) != len(expected) or set(names) != expected:
            raise ValueError("备份内容与清单不一致")
        snapshot_path = Path(work) / "library.sqlite3"
        with archive.open("library.sqlite3") as source, snapshot_path.open("wb") as target:
            digest, _ = _copy_with_hash(source, target)
        if digest != manifest.get("dbSha256"):
            raise ValueError("备份数据库校验失败")
        try:
            with closing(sqlite3.connect(snapshot_path)) as snapshot:
                snapshot.row_factory = sqlite3.Row
                if snapshot.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("备份数据库完整性检查失败")
                records = snapshot.execute("SELECT id,sha256,file_size,stored_name FROM library_plasmids ORDER BY id").fetchall()
                needed = {"library_plasmids", "plasmid_tags", "groups", "plasmid_groups", "synonym_clusters", "synonym_terms", "app_settings"}
                actual = {row[0] for row in snapshot.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not needed.issubset(actual):
                    raise ValueError("备份数据库缺少仓库表")
                import versions
                versions.verify_history(snapshot, archive, manifest, work, extract_files, cancel)
                sequence_service.verify_snapshots(snapshot, archive, manifest, work, extract_files, cancel)
        except sqlite3.Error as exc:
            raise ValueError(f"备份数据库无法读取：{exc}") from exc
        by_id = {item["id"]: item for item in files}
        if len(by_id) != len(files) or set(by_id) != {row["id"] for row in records}:
            raise ValueError("备份质粒清单与数据库不一致")
        for index, record in enumerate(records, 1):
            check_cancel(cancel)
            report_progress(progress, "verify", index - 1, len(records), "正在校验备份")
            item = by_id[record["id"]]
            if item["sha256"] != record["sha256"] or item["size"] != record["file_size"]:
                raise ValueError("备份质粒信息与数据库不一致")
            entry = f"files/{record['id']}.dna"
            if archive.getinfo(entry).file_size != item["size"]:
                raise ValueError(f"备份文件大小不正确：{entry}")
            target_path = Path(work) / f"{record['id']}.dna" if extract_files else None
            with archive.open(entry) as source:
                if target_path is None:
                    digest, size = _copy_with_hash(source)
                else:
                    with target_path.open("wb") as target:
                        digest, size = _copy_with_hash(source, target)
            if digest != item["sha256"] or size != item["size"]:
                raise ValueError(f"备份文件校验失败：{entry}")
    return manifest, records, snapshot_path


def inspect_backup(path):
    with tempfile.TemporaryDirectory(prefix="plasmora-inspect-") as work:
        manifest, records, _ = _verify_backup_archive(path, work)
    return {"path": str(Path(path).resolve()), "count": len(records), "createdAt": manifest.get("createdAt", "")}


def list_rollback_backups():
    folder = LOCAL_DATA / "rollback"
    if not folder.is_dir():
        return []
    paths = list(folder.glob('Before-restore-*.plasmora')) + list(folder.glob('Before-restore-*.recovery.zip'))
    return [{"name": path.name, "size": path.stat().st_size, 'incomplete': path.name.endswith('.recovery.zip')}
            for path in sorted(paths, reverse=True) if path.is_file()]


def restore_backup(path, progress=None, cancel=None):
    with LOCK, tempfile.TemporaryDirectory(prefix="plasmora-restore-", dir=LOCAL_DATA) as work:
        manifest, records, snapshot_path = _verify_backup_archive(path, work, extract_files=True,
                                                                  progress=progress, cancel=cancel)
        with db() as c:
            old_paths = [Path(row["storage_path"]) for row in c.execute("SELECT storage_path FROM library_plasmids")]
            import versions
            old_paths = list(set(old_paths) | versions.version_paths(c) | sequence_service.snapshot_paths(c))
        rollback_path = None
        protection = {'incomplete': False}
        if old_paths:
            check_cancel(cancel)
            rollback_dir = LOCAL_DATA / "rollback"
            rollback_dir.mkdir(parents=True, exist_ok=True)
            rollback_path = rollback_dir / f"Before-restore-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:6]}.plasmora"
            try:
                backup_library(rollback_path, progress, cancel)
            except (ValueError, FileNotFoundError) as error:
                # Health problems in the current repository must not prevent
                # recovery from an independently verified backup. Preserve the
                # unfiltered index and readable public/snapshot files first.
                import recovery
                rollback_path = rollback_path.with_suffix('.recovery.zip')
                protection = recovery.capture_repository(rollback_path, error, progress, cancel)
        STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
        created_paths = []
        nonce = uuid4().hex[:8]
        head_map = {}
        try:
            with closing(sqlite3.connect(snapshot_path)) as restored:
                columns = {row[1] for row in restored.execute("PRAGMA table_info(library_plasmids)")}
                if "file_mtime_ns" not in columns:
                    restored.execute("ALTER TABLE library_plasmids ADD COLUMN file_mtime_ns INTEGER NOT NULL DEFAULT 0")
                for index, record in enumerate(records, 1):
                    check_cancel(cancel)
                    report_progress(progress, "restore", index - 1, len(records), "正在恢复质粒原件")
                    stored_name = f"Plasmora-{record['id']}-{record['sha256'][:12]}-{nonce}.dna"
                    target = STORAGE_ROOT / stored_name
                    previous_head = restored.execute('SELECT storage_path FROM library_plasmids WHERE id=?', (record['id'],)).fetchone()[0]
                    head_map[record['id']] = (previous_head, target)
                    with (Path(work) / f"{record['id']}.dna").open("rb") as source, target.open("xb") as output:
                        created_paths.append(target)
                        shutil.copyfileobj(source, output)
                    restored.execute("UPDATE library_plasmids SET stored_name=?,storage_path=?,file_mtime_ns=? WHERE id=?",
                                     (stored_name, str(target), target.stat().st_mtime_ns, record["id"]))
                restored.execute("INSERT INTO app_settings(key,value) VALUES('storage_dir',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(STORAGE_ROOT),))
                restored.commit()
                migrate_plasmid_uniqueness(restored)
                init_primer_index(restored)
                init_alignment_tracking(restored)
                versions.restore_backup_history(restored, work, head_map, created_paths)
                sequence_service.restore_backup_snapshots(restored, work, created_paths)
                restored.commit()
                if restored.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("恢复后的数据库完整性检查失败")
            check_cancel(cancel)
            os.replace(snapshot_path, DB_PATH)
        except Exception:
            for target in created_paths:
                target.unlink(missing_ok=True)
            raise
        root = STORAGE_ROOT.resolve()
        for path in ([] if protection['incomplete'] else old_paths):
            try:
                if root in path.resolve().parents and path not in created_paths:
                    path.unlink(missing_ok=True)
            except OSError:
                pass
    report_progress(progress, "restore", len(records), len(records), "恢复完成")
    return {"ok": True, "count": len(records), "createdAt": manifest.get("createdAt", ""),
            "rollbackPath": str(rollback_path) if rollback_path else None,
            'rollbackIncomplete': protection['incomplete'],
            'preservedFileCount': protection.get('readableCount', 0),
            'unavailableFileCount': protection.get('unavailableCount', 0)}


def export_one_plasmid(item_id, destination):
    destination = output_path(destination, '.dna')
    destination.parent.mkdir(parents=True, exist_ok=True)
    sync_plasmid_if_changed(item_id)
    with LOCK, db() as c:
        row = c.execute("SELECT file_name,storage_path,sha256,file_size FROM library_plasmids WHERE id=?", (item_id,)).fetchone()
        if not row:
            raise FileNotFoundError("仓库中已没有这条质粒记录")
        import versions
        paths = {Path(item['storage_path']) for item in c.execute('SELECT storage_path FROM library_plasmids')}
        paths |= versions.version_paths(c) | sequence_service.snapshot_paths(c)
        managed_paths = {os.path.normcase(str(path.resolve())) for path in paths}
        if os.path.normcase(str(destination.resolve())) in managed_paths:
            raise ValueError("不能覆盖仓库中受管理的质粒文件")
        source = Path(row["storage_path"])
        if not source.is_file():
            raise FileNotFoundError("导入的原件文件不存在，请检查仓库目录")
        fd, temporary_name = tempfile.mkstemp(prefix=".plasmora-export-", suffix=".tmp", dir=destination.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as output, source.open("rb") as original:
                digest, size = _copy_with_hash(original, output)
            if digest != row["sha256"] or size != row["file_size"]:
                raise ValueError("导出失败，质粒文件与仓库记录不一致")
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
    return {"path": str(destination), "name": row["file_name"], "size": size}


def export_plasmids(item_ids, destination, progress=None, cancel=None):
    if not isinstance(item_ids, list) or not item_ids or any(type(item) is not int for item in item_ids):
        raise ValueError("请至少选择一个质粒")
    ids = sorted(set(item_ids))
    destination = output_path(destination, '.zip')
    for index, item_id in enumerate(ids, 1):
        check_cancel(cancel)
        report_progress(progress, "export", index - 1, len(ids), "正在检查质粒原件")
        sync_plasmid_if_changed(item_id)
    with LOCK, db() as c:
        placeholders = ",".join("?" for _ in ids)
        rows = c.execute(f"SELECT id,file_name,storage_path,sha256,file_size,imported_at,note FROM library_plasmids WHERE id IN ({placeholders}) ORDER BY file_name COLLATE NOCASE", ids).fetchall()
        if len(rows) != len(ids):
            raise ValueError("选择中包含不存在的质粒")
        tags = {}
        groups = {}
        for row in c.execute(f"SELECT plasmid_id,tag FROM plasmid_tags WHERE plasmid_id IN ({placeholders}) ORDER BY tag COLLATE NOCASE", ids):
            tags.setdefault(row["plasmid_id"], []).append(row["tag"])
        for row in c.execute(f"SELECT pg.plasmid_id,g.name FROM plasmid_groups pg JOIN groups g ON pg.group_id=g.id WHERE pg.plasmid_id IN ({placeholders}) ORDER BY g.name COLLATE NOCASE", ids):
            groups.setdefault(row["plasmid_id"], []).append(row["name"])
        destination, temporary = _temporary_archive_path(destination)
        try:
            used_names = set()
            csv_rows = []
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                for index, row in enumerate(rows, 1):
                    check_cancel(cancel)
                    report_progress(progress, "export", index - 1, len(rows), row["file_name"])
                    name = Path(row["file_name"]).name
                    stem, suffix = Path(name).stem, Path(name).suffix or ".dna"
                    export_name = name
                    serial = 2
                    while export_name.casefold() in used_names:
                        export_name = f"{stem} ({serial}){suffix}"
                        serial += 1
                    used_names.add(export_name.casefold())
                    path = Path(row["storage_path"])
                    if not path.is_file():
                        raise FileNotFoundError(f"导出失败，缺少质粒文件：{path}")
                    with path.open("rb") as source, archive.open(f"质粒/{export_name}", "w") as output:
                        digest, size = _copy_with_hash(source, output)
                    if digest != row["sha256"] or size != row["file_size"]:
                        raise ValueError(f"导出失败，质粒文件与仓库记录不一致：{name}")
                    csv_rows.append([str(row["id"]), export_name, row["file_name"], str(row["file_size"]), row["imported_at"],
                                     "; ".join(tags.get(row["id"], [])), "; ".join(groups.get(row["id"], [])), row["note"], row["sha256"]])
                import csv
                import io
                output = io.StringIO()
                writer = csv.writer(output)
                writer.writerow(["仓库编号", "导出文件名", "质粒名称", "文件大小（字节）", "导入时间", "Feature 标签", "所属分组", "备注", "SHA-256"])
                writer.writerows(csv_rows)
                archive.writestr("质粒清单.csv", output.getvalue().encode("utf-8-sig"))
            check_cancel(cancel)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
    report_progress(progress, "export", len(rows), len(rows), "导出完成")
    return {"path": str(destination), "count": len(rows)}


def _write_migration_journal(data):
    journal = LOCAL_DATA / "storage-migration.json"
    temporary = journal.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, journal)


def recover_storage_migration():
    journal = LOCAL_DATA / "storage-migration.json"
    if not journal.is_file():
        return
    try:
        data = json.loads(journal.read_text(encoding="utf-8"))
        target_root = Path(data["target"]).resolve()
        with db() as c:
            referenced = {Path(row[0]).resolve() for row in c.execute("SELECT storage_path FROM library_plasmids")}
            import versions
            referenced |= {path.resolve() for path in versions.version_paths(c) | sequence_service.snapshot_paths(c)}
        for name in data.get("created", []):
            path = Path(name).resolve()
            if target_root in path.parents and path not in referenced:
                path.unlink(missing_ok=True)
        journal.unlink()
        LOGGER.info("已清理中断的存储迁移")
    except Exception:
        LOGGER.exception("无法清理中断的存储迁移")


def set_storage_directory(path, progress=None, cancel=None):
    global STORAGE_ROOT
    target_dir = Path(path).expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    old_dir = STORAGE_ROOT.resolve()
    if target_dir == old_dir:
        return {"path": str(target_dir), "moved": 0}
    with LOCK:
        with db() as c:
            items = c.execute("SELECT id,stored_name,storage_path,sha256,file_size FROM library_plasmids ORDER BY id").fetchall()
            history_size = c.execute('SELECT COALESCE(SUM(file_size),0)*2 FROM plasmid_versions').fetchone()[0]
            snapshot_size = c.execute('SELECT COALESCE(SUM(file_size),0) FROM fixed_snapshots').fetchone()[0]
        required = sum(item["file_size"] for item in items) + history_size + snapshot_size + 16 * 1024 * 1024
        if items and shutil.disk_usage(target_dir).free < required:
            raise OSError("目标磁盘空间不足，无法安全迁移整个仓库")
        moved_rows, created_paths = [], []
        journal = {"target": str(target_dir), "created": []}
        _write_migration_journal(journal)
        try:
            for index, item in enumerate(items, 1):
                check_cancel(cancel)
                report_progress(progress, "move", index - 1, len(items), "正在迁移质粒原件")
                old_path = Path(item["storage_path"])
                if not old_path.is_file():
                    raise FileNotFoundError(f"找不到已导入文件：{old_path}")
                name = safe_storage_name(item["stored_name"], target_dir)
                new_path = target_dir / name
                if old_path.resolve() != new_path.resolve() and not new_path.exists():
                    journal["created"].append(str(new_path))
                    _write_migration_journal(journal)
                    fd, temp_name = tempfile.mkstemp(prefix=".plasmid-move-", suffix=".tmp", dir=target_dir)
                    os.close(fd)
                    temp_path = Path(temp_name)
                    try:
                        with old_path.open("rb") as source, temp_path.open("wb") as output:
                            digest, size = _copy_with_hash(source, output)
                        if digest != item["sha256"] or size != item["file_size"]:
                            raise ValueError(f"迁移校验失败：{old_path.name}")
                        os.replace(temp_path, new_path)
                    finally:
                        temp_path.unlink(missing_ok=True)
                    created_paths.append(new_path)
                elif new_path.exists():
                    # safe_storage_name should have selected a free name; guard against a race.
                    raise FileExistsError(f"目标文件已存在：{new_path}")
                moved_rows.append((str(new_path), name, item["id"], old_path))
            import versions
            with db() as c:
                history_changes, history_old = versions.stage_migration(c, target_dir, moved_rows, created_paths, journal, progress, cancel)
                snap_changes, snap_old = sequence_service.stage_snapshot_migration(c, target_dir, created_paths, journal, progress, cancel)
            check_cancel(cancel)
            with db() as c:
                c.executemany("UPDATE library_plasmids SET storage_path=?,stored_name=? WHERE id=?",
                              [(new_path, name, item_id) for new_path, name, item_id, _ in moved_rows])
                c.executemany('UPDATE plasmid_versions SET path=?,snapshot_path=?,file_mtime_ns=? WHERE id=?', history_changes)
                c.executemany('UPDATE fixed_snapshots SET snapshot_path=? WHERE id=?', snap_changes)
                c.execute("INSERT INTO app_settings(key,value) VALUES('storage_dir',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(target_dir),))
            STORAGE_ROOT = target_dir
        except Exception:
            for created in created_paths:
                created.unlink(missing_ok=True)
            (LOCAL_DATA / "storage-migration.json").unlink(missing_ok=True)
            raise
        # Remove only managed copies still inside the old storage directory.
        for old_path in {row[3] for row in moved_rows} | history_old | snap_old:
            try:
                if old_dir in old_path.resolve().parents:
                    old_path.unlink(missing_ok=True)
            except OSError:
                pass
        (LOCAL_DATA / "storage-migration.json").unlink(missing_ok=True)
    report_progress(progress, "move", len(items), len(items), "迁移完成")
    return {"path": str(target_dir), "moved": len(moved_rows)}


def migrate_legacy_database():
    legacy_candidates = []
    if LEGACY_ROOT:
        legacy_candidates.append(LEGACY_ROOT / "plasmid_manager.sqlite3")
    legacy_candidates.append(SOURCE_ROOT / "plasmid_manager.sqlite3")
    legacy = next((p for p in legacy_candidates if p.is_file() and p.resolve() != DB_PATH.resolve()), None)
    if not legacy:
        return
    key = "legacy_migration:" + str(legacy.resolve())
    with db() as c:
        if c.execute("SELECT 1 FROM app_settings WHERE key=?", (key,)).fetchone():
            return
    try:
        old = sqlite3.connect(legacy)
        old.row_factory = sqlite3.Row
        tables = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "plasmids" not in tables:
            old.close()
            return
        old_plasmids = old.execute("SELECT id,file_name,file_path FROM plasmids").fetchall()
        groups = old.execute("SELECT id,name,created_at FROM groups").fetchall() if "groups" in tables else []
        aliases = old.execute("SELECT canonical,alias FROM aliases").fetchall() if "aliases" in tables else []
        memberships = old.execute("SELECT plasmid_id,group_id FROM plasmid_groups").fetchall() if "plasmid_groups" in tables else []
        old.close()
        old_root = legacy.parent
        id_map, group_map = {}, {}
        for group in groups:
            with db() as c:
                c.execute("INSERT OR IGNORE INTO groups(name,created_at) VALUES(?,?)", (group["name"], group["created_at"] or datetime.now().isoformat(timespec="seconds")))
                group_map[group["id"]] = c.execute("SELECT id FROM groups WHERE name=?", (group["name"],)).fetchone()["id"]
        for alias in aliases:
            with db() as c:
                if str(alias["canonical"]).strip().casefold() != str(alias["alias"]).strip().casefold():
                    save_synonym_cluster(c, [alias["canonical"], alias["alias"]])
        for record in old_plasmids:
            candidate = Path(record["file_path"])
            source = candidate if candidate.is_absolute() else old_root / candidate
            if not source.is_file():
                continue
            result = import_one(source)
            id_map[record["id"]] = result["id"]
        for membership in memberships:
            if membership["plasmid_id"] in id_map and membership["group_id"] in group_map:
                with db() as c:
                    c.execute("INSERT OR IGNORE INTO plasmid_groups(plasmid_id,group_id) VALUES(?,?)", (id_map[membership["plasmid_id"]], group_map[membership["group_id"]]))
        with db() as c:
            c.execute("INSERT INTO app_settings(key,value) VALUES(?,?)", (key, "done"))
    except Exception as exc:
        print(f"旧版数据迁移未完成：{exc}")


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map,
                      '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
                      '.css': 'text/css; charset=utf-8', '.png': 'image/png'}
    STATIC_ROUTES = frozenset({
        '/', '/index.html', '/app.js', '/map_renderer.js', '/sequence_tools.js',
        '/enhancements.js', '/history.js', '/recombination.js',
        '/recombination/index.html', '/recombination/app.js', '/recombination/styles.css',
        '/recombination/integration.css', '/styles.css', '/compat.css', '/themes.css', '/app-icon.png',
    })

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(RESOURCE_ROOT), **kwargs)

    def log_message(self, fmt, *args):
        pass

    def parse_request(self):
        if not super().parse_request():
            return False
        port = self.server.server_port
        hosts = self.headers.get_all('Host', [])
        host = hosts[0].lower() if hosts else f'127.0.0.1:{port}'
        if len(hosts) > 1 or host not in (f'127.0.0.1:{port}', f'localhost:{port}'):
            self.send_json({'error': '仅允许访问本机 Plasmora 服务'}, 403)
            return False
        origins = self.headers.get_all('Origin', [])
        if self.command in ('POST', 'PATCH', 'DELETE') and origins and origins != [f'http://{host}']:
            self.send_json({'error': '不允许从其他页面修改本机仓库'}, 403)
            return False
        return True

    def send_json(self, obj, status=200):
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(payload)

    def body(self):
        if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) > 1:
            raise ValueError('请求长度无效')
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 <= size <= 1024 * 1024:
            raise ValueError('请求长度无效或超过 1 MB')
        payload = self.rfile.read(size)
        if len(payload) != size:
            raise ValueError('请求数据不完整')
        data = json.loads(payload or b'{}')
        if not isinstance(data, dict):
            raise ValueError('请求内容必须为对象')
        return data

    def do_HEAD(self):
        if urlparse(self.path).path in self.STATIC_ROUTES:
            super().do_HEAD()
        else:
            self.send_error(404)

    def do_GET(self):
        route = urlparse(self.path).path
        if route == "/api/plasmids":
            self.send_json({"plasmids": get_plasmids()})
        elif route == "/api/storage":
            self.send_json({"path": str(STORAGE_ROOT)})
        elif route == "/api/about":
            self.send_json({"version": APP_VERSION, "projectUrl": PROJECT_URL,
                            "license": "MIT", "logPath": str(LOG_PATH)})
        elif route == "/api/trash":
            self.send_json({"items": get_trash()})
        elif route == "/api/rollback":
            self.send_json({"items": list_rollback_backups()})
        elif route == "/api/settings/theme":
            with db() as c:
                row = c.execute("SELECT value FROM app_settings WHERE key='theme'").fetchone()
            self.send_json({"theme": row["value"] if row else "nocturne"})
        elif route == "/api/settings/sort":
            with db() as c:
                row = c.execute("SELECT value FROM app_settings WHERE key='sort_order'").fetchone()
            self.send_json({"sort": row["value"] if row and row["value"] in SORT_ORDERS else "name_asc"})
        elif route == "/api/settings/close_behavior":
            self.send_json({"behavior": get_close_behavior()})
        elif route == "/api/settings/daily_versions":
            import versions
            self.send_json({"enabled": versions.enabled()})
        elif re.fullmatch(r"/api/plasmids/\d+/versions(?:/\d+/preview)?", route):
            import versions
            parts = route.split('/')
            try:
                item_id = int(parts[3])
                self.send_json(versions.preview(item_id, int(parts[5])) if len(parts) > 5 else {"versions": versions.list_versions(item_id)})
            except FileNotFoundError as exc:
                self.send_json({"error": str(exc)}, 404)
            except Exception as exc:
                self.send_json({"error": str(exc)}, 400)
        elif route == "/api/groups":
            with db() as c:
                rows = c.execute("SELECT g.id,g.name,COUNT(pg.plasmid_id) AS count FROM groups g LEFT JOIN plasmid_groups pg ON pg.group_id=g.id GROUP BY g.id ORDER BY g.name COLLATE NOCASE").fetchall()
            self.send_json([dict(r) for r in rows])
        elif route == "/api/synonym-clusters":
            self.send_json(get_synonym_clusters())
        elif route == "/api/sequence/index-status":
            self.send_json(sequence_service.get_index_status())
        elif route == "/api/sequence/dedup":
            try:
                query_str = urlparse(self.path).query
                include_similar = "similar=0" not in query_str
                ensure_idx = "ensure=1" in query_str
                self.send_json(sequence_service.build_dedup_report(ensure_indexed=ensure_idx, include_similar=include_similar))
            except sequence_service.StructuredApiError as exc:
                self.send_json(exc.to_payload(), exc.status)
            except Exception as exc:
                self.send_json({"error": str(exc)}, 400)
        elif re.fullmatch(r"/api/plasmids/\d+/snapshots", route):
            try:
                item_id = int(route.split("/")[3])
                self.send_json({"snapshots": sequence_service.list_fixed_snapshots(plasmid_id=item_id)})
            except Exception as exc:
                self.send_json({"error": str(exc)}, 400)
        elif re.fullmatch(r"/api/snapshots/[0-9a-fA-F]+/preview", route):
            try:
                uid = route.split("/")[3]
                self.send_json(sequence_service.preview_fixed_snapshot(uid))
            except FileNotFoundError as exc:
                self.send_json({"error": str(exc)}, 404)
            except Exception as exc:
                self.send_json({"error": str(exc)}, 400)
        elif route.startswith("/api/plasmids/") and route.endswith("/preview"):
            try:
                item_id = int(route.split("/")[3])
                self.send_json(preview_plasmid(item_id))
            except FileNotFoundError as exc:
                self.send_json({"error": str(exc)}, 404)
            except Exception as exc:
                self.send_json({"error": str(exc)}, 400)
        elif route.startswith("/api/file/"):
            try:
                item_id = int(route.split("/")[3])
                with db() as c:
                    row = c.execute("SELECT file_name,storage_path FROM library_plasmids WHERE id=?", (item_id,)).fetchone()
                if not row or not Path(row["storage_path"]).is_file():
                    self.send_error(404)
                    return
                target = Path(row["storage_path"])
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(row['file_name'])}")
                self.send_header("Content-Length", str(target.stat().st_size))
                self.end_headers()
                with target.open("rb") as f:
                    shutil.copyfileobj(f, self.wfile)
            except Exception:
                self.send_error(404)
        elif route in self.STATIC_ROUTES:
            super().do_GET()
        else:
            self.send_error(404)

    def do_POST(self):
        route = urlparse(self.path).path
        if route.startswith('/api/recombination/'):
            self.recombination_request(route.removeprefix('/api/recombination/'))
            return
        try:
            data = self.body()
            if route == "/api/settings/daily_versions":
                import versions
                self.send_json(versions.set_enabled(data.get('enabled')))
            elif route == "/api/groups":
                name = str(data.get("name", "")).strip()
                if not name:
                    self.send_json({"error": "分组名称不能为空"}, 400)
                    return
                with db() as c:
                    c.execute("INSERT INTO groups(name,created_at) VALUES(?,?)", (name, datetime.now().isoformat(timespec="seconds")))
                self.send_json({"ok": True})
            elif route == "/api/settings/theme":
                theme = str(data.get("theme", "nocturne"))
                if theme not in {"nocturne", "ocean", "forest", "violet", "amber", "paper", "corporate-clean"}:
                    self.send_json({"error": "未知的配色方案"}, 400)
                    return
                with db() as c:
                    c.execute("INSERT INTO app_settings(key,value) VALUES('theme',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (theme,))
                self.send_json({"ok": True, "theme": theme})
            elif route == "/api/settings/sort":
                sort_order = data.get("sort")
                if sort_order not in SORT_ORDERS:
                    raise ValueError("未知的排序方式")
                with db() as c:
                    c.execute("INSERT INTO app_settings(key,value) VALUES('sort_order',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (sort_order,))
                self.send_json({"ok": True, "sort": sort_order})
            elif route == "/api/settings/close_behavior":
                self.send_json({"ok": True, "behavior": set_close_behavior(data.get("behavior"))})
            elif route == "/api/sync":
                self.send_json(sync_changed_plasmids())
            elif re.fullmatch(r"/api/trash/\d+/restore", route):
                self.send_json(restore_trash(int(route.split("/")[3])))
            elif re.fullmatch(r"/api/groups/\d+/members", route):
                group_id = int(route.split("/")[3])
                raw_ids = data.get("plasmid_ids")
                if not isinstance(raw_ids, list):
                    raise ValueError("请选择要加入分组的质粒")
                ids = sorted({int(item) for item in raw_ids})
                with LOCK, db() as c:
                    if not c.execute("SELECT 1 FROM groups WHERE id=?", (group_id,)).fetchone():
                        raise FileNotFoundError("分组不存在")
                    if ids:
                        placeholders = ",".join("?" for _ in ids)
                        count = c.execute(f"SELECT COUNT(*) FROM library_plasmids WHERE id IN ({placeholders})", ids).fetchone()[0]
                        if count != len(ids):
                            raise ValueError("选择中包含不存在的质粒")
                    c.execute("DELETE FROM plasmid_groups WHERE group_id=?", (group_id,))
                    c.executemany("INSERT INTO plasmid_groups(plasmid_id,group_id) VALUES(?,?)", [(item_id, group_id) for item_id in ids])
                self.send_json({"ok": True, "count": len(ids)})
            elif route.startswith("/api/groups/") and route.endswith("/plasmids"):
                group_id = int(route.split("/")[3])
                with db() as c:
                    c.execute("INSERT OR IGNORE INTO plasmid_groups(plasmid_id,group_id) VALUES(?,?)", (int(data["plasmid_id"]), group_id))
                self.send_json({"ok": True})
            elif re.fullmatch(r"/api/plasmids/\d+/view", route):
                viewed_at = mark_plasmid_viewed(int(route.split("/")[3]))
                self.send_json({"ok": True, "lastViewedAt": viewed_at})
            elif re.fullmatch(r"/api/plasmids/\d+/groups", route):
                set_plasmid_groups(int(route.split("/")[3]), data.get('group_ids'))
                self.send_json({'ok': True})
            elif route == "/api/synonym-clusters":
                with LOCK, db() as c:
                    cluster_id = save_synonym_cluster(c, data.get("terms"))
                self.send_json({"ok": True, "id": cluster_id})
            elif route == "/api/sequence/reindex":
                only_pending = bool(data.get("onlyPending", False))
                only_failed = bool(data.get("onlyFailed", False))
                if data.get("sync"):
                    self.send_json(sequence_service.rebuild_sequence_index(only_pending=only_pending, only_failed=only_failed))
                else:
                    job = sequence_service.INDEX_JOBS.start(only_pending=only_pending, only_failed=only_failed)
                    self.send_json({"ok": True, "job": job})
            elif route == "/api/sequence/reindex/cancel":
                self.send_json({"ok": True, "job": sequence_service.INDEX_JOBS.cancel()})
            elif route == "/api/compare":
                cds_idx = data.get("cdsIndex")
                if cds_idx is not None:
                    cds_idx = int(cds_idx)
                genetic_code = int(data.get("geneticCode", 1))
                self.send_json(sequence_service.compare_targets(data.get("ref"), data.get("query"), cds_index=cds_idx, genetic_code=genetic_code))
            elif route == "/api/compare/export":
                cds_idx = data.get("cdsIndex")
                if cds_idx is not None:
                    cds_idx = int(cds_idx)
                genetic_code = int(data.get("geneticCode", 1))
                diff_res = sequence_service.compare_targets(data.get("ref"), data.get("query"), cds_index=cds_idx, genetic_code=genetic_code)
                payload = sequence_engine.format_diff_csv(diff_res)
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote("Plasmora-差异比较报告.csv"))
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(payload)
            elif route == "/api/search/sequence":
                mode = str(data.get("mode", "dna")).lower()
                query_text = data.get("query", "")
                include_history = bool(data.get("includeHistory", False))
                include_six_frame = bool(data.get("includeSixFrame", False))
                genetic_code = int(data.get("geneticCode", 1))
                self.send_json(sequence_service.search_library_sequences(
                    mode, query_text, include_history=include_history,
                    include_six_frame=include_six_frame, genetic_code=genetic_code,
                ))
            elif re.fullmatch(r"/api/plasmids/\d+/snapshots", route):
                item_id = int(route.split("/")[3])
                ver_id = data.get("versionId")
                if ver_id is not None:
                    ver_id = int(ver_id)
                snap = sequence_service.create_fixed_snapshot(
                    item_id, version_id=ver_id,
                    label=data.get("label", ""), reason=data.get("reason", ""),
                    ref_type=data.get("refType"), ref_id=data.get("refId"), ref_label=data.get("refLabel", ""),
                )
                self.send_json({"ok": True, "snapshot": snap})
            elif re.fullmatch(r"/api/snapshots/[0-9a-fA-F]+/references", route):
                uid = route.split("/")[3]
                self.send_json(sequence_service.add_snapshot_reference(
                    uid, data.get("refType", ""), data.get("refId", ""), data.get("label", "")
                ))
            else:
                self.send_error(404)
        except sequence_service.StructuredApiError as exc:
            self.send_json(exc.to_payload(), exc.status)
        except FileNotFoundError as exc:
            self.send_json({'error': str(exc)}, 404)
        except sqlite3.IntegrityError:
            self.send_json({"error": "这个名称已经存在"}, 409)
        except Exception as exc:
            self.send_json({"error": str(exc)}, 400)

    def recombination_request(self, action):
        try:
            result = recombination_dispatch(self.server.recombination, action, self.body())
            if isinstance(result, bytes):
                self.send_response(200)
                self.send_header('Content-Type', 'text/csv; charset=utf-8')
                self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote('Plasmora-重组体系计算结果.csv'))
                self.send_header('Content-Length', str(len(result)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(result)
            else:
                self.send_json(result)
        except (KeyError, TypeError, ValueError, OSError) as exc:
            self.send_json({'error': str(exc)}, 400)

    def do_PATCH(self):
        route = urlparse(self.path).path
        try:
            data = self.body()
            if re.fullmatch(r"/api/plasmids/\d+/note", route):
                expected_rev = data.get("expectedRev")
                note, note_rev = update_plasmid_note_versioned(int(route.split("/")[3]), data.get("note"), expected_rev=expected_rev)
                self.send_json({"ok": True, "note": note, "noteRev": note_rev})
            elif re.fullmatch(r"/api/plasmids/\d+/topology", route):
                item_id = int(route.split("/")[3])
                confirmed = data.get("confirmed", True)
                circular = data.get("circular")
                self.send_json(sequence_service.set_topology_confirmation(item_id, confirmed, circular=circular))
            elif re.fullmatch(r"/api/plasmids/\d+/favorite", route):
                favorite = set_plasmid_favorite(int(route.split("/")[3]), data.get("favorite"))
                self.send_json({"ok": True, "favorite": favorite})
            elif re.fullmatch(r"/api/plasmids/\d+", route):
                name = rename_plasmid(int(route.rsplit("/", 1)[1]), data.get("name", ""))
                self.send_json({"ok": True, "name": name})
            elif re.fullmatch(r"/api/groups/\d+", route):
                group_id = int(route.rsplit("/", 1)[1])
                name = str(data.get("name", "")).strip()
                if not name or len(name) > 40:
                    raise ValueError("分组名称应为 1–40 个字符")
                with db() as c:
                    cur = c.execute("UPDATE groups SET name=? WHERE id=?", (name, group_id))
                    if not cur.rowcount:
                        raise FileNotFoundError("分组不存在")
                self.send_json({"ok": True, "name": name})
            elif re.fullmatch(r"/api/synonym-clusters/\d+", route):
                with LOCK, db() as c:
                    cluster_id = save_synonym_cluster(c, data.get("terms"), int(route.rsplit("/", 1)[1]))
                self.send_json({"ok": True, "id": cluster_id})
            else:
                self.send_error(404)
        except sequence_service.StructuredApiError as exc:
            self.send_json(exc.to_payload(), exc.status)
        except FileNotFoundError as exc:
            self.send_json({"error": str(exc)}, 404)
        except sqlite3.IntegrityError:
            self.send_json({"error": "这个名称已经存在"}, 409)
        except Exception as exc:
            self.send_json({"error": str(exc)}, 400)

    def do_DELETE(self):
        route = urlparse(self.path).path
        try:
            if re.fullmatch(r'/api/plasmids/\d+/versions/\d+', route):
                import versions
                parts = route.split('/')
                self.send_json(versions.delete_version(int(parts[3]), int(parts[5])))
            elif re.fullmatch(r"/api/snapshots/[0-9a-fA-F]+", route):
                uid = route.rsplit("/", 1)[1]
                self.send_json(sequence_service.delete_fixed_snapshot(uid))
            elif re.fullmatch(r"/api/plasmids/\d+", route):
                self.send_json({"ok": True, **delete_plasmid(int(route.rsplit("/", 1)[1]))})
            elif re.fullmatch(r"/api/trash/\d+", route):
                purge_trash(int(route.rsplit("/", 1)[1]))
                self.send_json({"ok": True})
            elif route.startswith("/api/groups/") and "/plasmids/" in route:
                parts = route.split("/")
                with db() as c:
                    c.execute("DELETE FROM plasmid_groups WHERE group_id=? AND plasmid_id=?", (int(parts[3]), int(parts[5])))
                self.send_json({"ok": True})
            elif re.fullmatch(r"/api/groups/\d+", route):
                with db() as c:
                    cur = c.execute("DELETE FROM groups WHERE id=?", (int(route.split("/")[3]),))
                    if not cur.rowcount:
                        raise FileNotFoundError("分组不存在")
                self.send_json({"ok": True})
            elif re.fullmatch(r"/api/synonym-clusters/\d+", route):
                with LOCK, db() as c:
                    cur = c.execute("DELETE FROM synonym_clusters WHERE id=?", (int(route.rsplit("/", 1)[1]),))
                    if not cur.rowcount:
                        raise FileNotFoundError("同义词集群不存在")
                self.send_json({"ok": True})
            else:
                self.send_error(404)
        except sequence_service.StructuredApiError as exc:
            self.send_json(exc.to_payload(), exc.status)
        except FileNotFoundError as exc:
            self.send_json({"error": str(exc)}, 404)
        except Exception as exc:
            self.send_json({"error": str(exc)}, 400)


def run_server():
    init_logging()
    load_legacy_settings()
    init_db()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.recombination = LibraryCalculator()
    return httpd


if __name__ == "__main__":
    httpd = run_server()
    httpd.serve_forever()

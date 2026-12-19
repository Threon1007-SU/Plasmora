"""Comprehensive tests for Plasmora v0.11 (A1, A2, A3, P3, P5, U7, R01, R02, R05)."""
import hashlib
import json
import random
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import sequence_engine
import sequence_service
import server
import versions


def build_dna_bytes(
    sequence: str,
    circular: bool = True,
    features: list[dict] | None = None,
    primers: list[dict] | None = None,
    notes_date: str | None = None,
) -> bytes:
    seq_bytes = sequence.encode("ascii")
    cookie = b"\x09" + (14).to_bytes(4, "big") + b"SnapGene" + b"\x00" * 6
    flags = b"\x01" if circular else b"\x00"
    seq_pkt = b"\x00" + (len(seq_bytes) + 1).to_bytes(4, "big") + flags + seq_bytes
    parts = [cookie, seq_pkt]

    if features:
        f_nodes = []
        for f in features:
            segs = "".join(f'<Segment range="{s[0]}-{s[1]}"/>' for s in f.get("segments", []))
            quals = ""
            for k, vals in (f.get("qualifiers") or {}).items():
                for v in vals:
                    quals += f'<Q name="{k}"><V text="{v}"/></Q>'
            direction = f.get("direction", 1)
            f_nodes.append(
                f'<Feature name="{f["name"]}" type="{f.get("type", "misc_feature")}" directionality="{direction}">{segs}{quals}</Feature>'
            )
        xml = f"<Features>{''.join(f_nodes)}</Features>".encode("utf-8")
        parts.append(b"\x0a" + len(xml).to_bytes(4, "big") + xml)

    if primers:
        p_nodes = []
        for p in primers:
            sites = ""
            for s in p.get("bindingSites", []):
                # SnapGene primer binding sites are 0-based inclusive
                loc = f"{s['start'] - 1}-{s['end'] - 1}"
                bound_strand = "1" if s.get("strand", 1) == -1 else "0"
                tm_attr = f' meltingTemperature="{s["meltingTemperature"]}"' if s.get("meltingTemperature") is not None else ""
                sites += f'<BindingSite location="{loc}" boundStrand="{bound_strand}"{tm_attr}/>'
            desc = p.get("description", "")
            p_nodes.append(
                f'<Primer name="{p["name"]}" sequence="{p["sequence"]}" description="{desc}">{sites}</Primer>'
            )
        xml = f"<Primers>{''.join(p_nodes)}</Primers>".encode("utf-8")
        parts.append(b"\x05" + len(xml).to_bytes(4, "big") + xml)

    if notes_date:
        xml = f"<Notes><LastModified>{notes_date}</LastModified></Notes>".encode("utf-8")
        parts.append(b"\x06" + len(xml).to_bytes(4, "big") + xml)

    return b"".join(parts)


class SequenceEngineUnitTest(unittest.TestCase):
    def test_minimal_rotation_matches_bruteforce(self):
        rng = random.Random(20261219)
        cases = ["", "A", "AAAA", "ABABAB", "CBACBA", "BBAB", "ATGCGATGCG", "GATTACA"]
        for _ in range(80):
            length = rng.randint(2, 40)
            cases.append("".join(rng.choice("ACGT") for _ in range(length)))
        for s in cases:
            if not s:
                self.assertEqual(sequence_engine.minimal_rotation(s), 0)
                continue
            got = sequence_engine.minimal_rotation(s)
            rot_got = s[got:] + s[:got]
            best = min(s[i:] + s[:i] for i in range(len(s)))
            self.assertEqual(rot_got, best, f"Failed for {s!r}")

    def test_circular_vs_linear_canonical_identity_and_ambiguous_bases(self):
        rng = random.Random(101)
        seq = "".join(rng.choice("ACGT") for _ in range(300))
        shifted = seq[73:] + seq[:73]
        rc = sequence_engine.reverse_complement(seq)
        rc_shifted = rc[119:] + rc[:119]
        mutated = ("T" if seq[50] != "T" else "A")
        one_snp = seq[:50] + mutated + seq[51:]

        id_orig = sequence_engine.compute_sequence_identity(seq, True, True)
        id_shift = sequence_engine.compute_sequence_identity(shifted, True, True)
        id_rc = sequence_engine.compute_sequence_identity(rc, True, True)
        id_rc_shift = sequence_engine.compute_sequence_identity(rc_shifted, True, True)
        id_snp = sequence_engine.compute_sequence_identity(one_snp, True, True)

        self.assertEqual(id_orig["canonicalSeqHash"], id_shift["canonicalSeqHash"])
        self.assertEqual(id_orig["canonicalSeqHash"], id_rc["canonicalSeqHash"])
        self.assertEqual(id_orig["canonicalSeqHash"], id_rc_shift["canonicalSeqHash"])
        self.assertNotEqual(id_orig["canonicalSeqHash"], id_snp["canonicalSeqHash"])

        # Linear: origin shift MUST NOT match, while exact RC DOES match
        lin_orig = sequence_engine.compute_sequence_identity(seq, False, True)
        lin_shift = sequence_engine.compute_sequence_identity(shifted, False, True)
        lin_rc = sequence_engine.compute_sequence_identity(rc, False, True)
        self.assertNotEqual(lin_orig["canonicalSeqHash"], lin_shift["canonicalSeqHash"])
        self.assertEqual(lin_orig["canonicalSeqHash"], lin_rc["canonicalSeqHash"])

        # Ambiguous bases compared literally and reported
        amb = seq[:10] + "NNR" + seq[13:]
        id_amb = sequence_engine.compute_sequence_identity(amb, True, True)
        self.assertTrue(id_amb["hasAmbiguous"])
        self.assertEqual(id_amb["ambiguousCount"], 3)
        self.assertEqual(id_amb["ambiguousRegions"], [[11, 13]])
        self.assertNotEqual(id_amb["canonicalSeqHash"], id_orig["canonicalSeqHash"])

    def test_diff_circular_shifted_single_snp_and_rc_coordinate_mapping(self):
        rng = random.Random(2026)
        ref_seq = "".join(rng.choice("ACGT") for _ in range(1200))
        # Mutate 1 base at 1-based position 450 (0-based 449)
        orig_base = ref_seq[449]
        new_base = "G" if orig_base != "G" else "C"
        mut_seq = ref_seq[:449] + new_base + ref_seq[450:]
        # Rotate by 300 bp
        shifted_mut = mut_seq[300:] + mut_seq[:300]

        ref_parsed = {"sequence": ref_seq, "circular": True, "features": [], "primers": [], "sha256": "ref"}
        qry_parsed = {"sequence": shifted_mut, "circular": True, "features": [], "primers": [], "sha256": "qry"}
        diff = sequence_engine.compare_dna_records(ref_parsed, qry_parsed, {"name": "ref.dna"}, {"name": "qry.dna"})

        self.assertTrue(diff["dnaChanged"])
        self.assertTrue(diff["alignment"]["originShifted"])
        self.assertEqual(len(diff["dnaDiffs"]), 1)
        d = diff["dnaDiffs"][0]
        self.assertEqual(d["kind"], "substitution")
        self.assertEqual((d["refStart"], d["refEnd"]), (450, 450))
        self.assertEqual(d["refSeq"], orig_base)
        self.assertEqual(d["qrySeq"], new_base)
        # Verify mapped coordinate back into shifted_mut points to exact mutated base
        self.assertEqual(shifted_mut[d["qryStart"] - 1], new_base)
        self.assertEqual(d["qryStart"], 150)

        # Reverse complement + shift of mutated sequence
        rc_mut = sequence_engine.reverse_complement(shifted_mut)
        qry_rc_parsed = {"sequence": rc_mut, "circular": True, "features": [], "primers": [], "sha256": "qry_rc"}
        diff_rc = sequence_engine.compare_dna_records(ref_parsed, qry_rc_parsed, {"name": "ref.dna"}, {"name": "rc.dna"})
        self.assertEqual(len(diff_rc["dnaDiffs"]), 1)
        d_rc = diff_rc["dnaDiffs"][0]
        self.assertEqual(d_rc["qryStrand"], -1)
        self.assertEqual(
            sequence_engine.reverse_complement(rc_mut[d_rc["qryStart"] - 1]),
            new_base,
        )

    def test_diff_cds_amino_acid_effects_and_warnings(self):
        # CDS: ATG GCT CTA CAA TAA (M A L Q *)
        prefix = "CGTACGTACGTACGTACGTA" * 3  # 60 bp
        cds_ref = "ATGGCTCTACAATAA"
        suffix = "TTGCATGCATGCATGCATGC" * 3  # 60 bp
        ref_seq = prefix + cds_ref + suffix
        # Mutate GCT (Ala) -> GTT (Val) at CDS pos 5 (1-based 65 in ref_seq)
        cds_mut = "ATGGTTCTACAATAA"
        qry_seq = prefix + cds_mut + suffix
        features = [{"name": "GeneA", "type": "CDS", "direction": 1, "segments": [[61, 75]], "qualifiers": {}}]
        diff = sequence_engine.compare_dna_records(
            {"sequence": ref_seq, "circular": True, "features": features, "primers": [], "sha256": "a"},
            {"sequence": qry_seq, "circular": True, "features": features, "primers": [], "sha256": "b"},
            {"name": "a.dna"}, {"name": "b.dna"},
        )
        self.assertEqual(len(diff["cdsAnalysis"]["effects"]), 1)
        eff = diff["cdsAnalysis"]["effects"][0]
        self.assertEqual(eff["effect"], "missense")
        self.assertEqual(eff["notation"], "p.Ala2Val")

        # Frameshift insertion inside CDS
        qry_fs = prefix + "ATGA" + cds_ref[3:] + suffix
        diff_fs = sequence_engine.compare_dna_records(
            {"sequence": ref_seq, "circular": True, "features": features, "primers": [], "sha256": "a"},
            {"sequence": qry_fs, "circular": True, "features": features, "primers": [], "sha256": "c"},
            {"name": "a.dna"}, {"name": "c.dna"},
        )
        self.assertEqual(diff_fs["cdsAnalysis"]["effects"][0]["effect"], "frameshift")


class SequenceFeaturesIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = self.root / "repository"
        for name, value in (
            ("LOCAL_DATA", self.root / "data"),
            ("DB_PATH", self.root / "data" / "library.sqlite3"),
            ("DEFAULT_STORAGE", self.store),
            ("STORAGE_ROOT", self.store),
            ("SOURCE_ROOT", self.root),
            ("LEGACY_ROOT", None),
        ):
            p = patch.object(server, name, value)
            p.start()
            self.addCleanup(p.stop)
        sequence_service.clear_parse_cache()
        server.init_db()
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.recombination = server.LibraryCalculator()
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def req(self, method, path, body=None):
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        r = Request(
            f"http://127.0.0.1:{self.httpd.server_port}{path}",
            data=payload,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        with urlopen(r) as resp:
            return resp.status, json.load(resp)

    def write_and_import(self, filename, sequence, circular=True, features=None, primers=None):
        src = self.root / "src" / filename
        src.parent.mkdir(exist_ok=True)
        src.write_bytes(build_dna_bytes(sequence, circular=circular, features=features, primers=primers))
        return server.import_one(src)

    def test_a1_dedup_acceptance_criteria(self):
        rng = random.Random(42)
        seq = "".join(rng.choice("ACGT") for _ in range(500))
        shifted = seq[120:] + seq[:120]
        rc = sequence_engine.reverse_complement(seq)
        one_snp = seq[:250] + ("A" if seq[250] != "A" else "C") + seq[251:]

        f1 = [{"name": "GFP", "type": "CDS", "direction": 1, "segments": [[10, 100]]}]
        f2 = [{"name": "eGFP-renamed", "type": "CDS", "direction": 1, "segments": [[10, 100]]}]

        p_orig = self.write_and_import("A-orig.dna", seq, circular=True, features=f1)
        p_renamed = self.write_and_import("A-copy.dna", seq, circular=True, features=f1)
        p_annot = self.write_and_import("A-annot.dna", seq, circular=True, features=f2)
        p_shift = self.write_and_import("A-shift.dna", shifted, circular=True)
        p_rc = self.write_and_import("A-rc.dna", rc, circular=True)
        p_snp = self.write_and_import("A-snp.dna", one_snp, circular=True)

        # Linear origin-rotated pair must NOT be grouped as identical
        lin_orig = self.write_and_import("L-orig.dna", seq, circular=False)
        lin_shift = self.write_and_import("L-shift.dna", shifted, circular=False)

        _, report = self.req("GET", "/api/sequence/dedup")
        self.assertEqual(len(report["exactGroups"]), 1)
        grp = report["exactGroups"][0]
        member_ids = {m["id"] for m in grp["members"]}
        self.assertEqual(member_ids, {p_orig["id"], p_renamed["id"], p_annot["id"], p_shift["id"], p_rc["id"]})
        self.assertNotIn(p_snp["id"], member_ids)
        self.assertNotIn(lin_orig["id"], member_ids)
        self.assertNotIn(lin_shift["id"], member_ids)
        self.assertTrue({"identical_file", "identical_sequence_diff_annotation", "circular_shifted", "reverse_complement"}.issubset(set(grp["relations"])))
        # 1-bp SNP entry appears in similarPairs instead of exactGroups
        self.assertTrue(any(p_snp["id"] in (sp["leftId"], sp["rightId"]) for sp in report["similarPairs"]))
        # Every independent record remains intact and openable
        self.assertEqual(len(server.get_plasmids()), 8)
        for item in (p_orig, p_renamed, p_annot, p_shift, p_rc, p_snp, lin_orig, lin_shift):
            self.assertEqual(server.preview_plasmid(item["id"])["length"], 500)

    def test_a2_primer_only_change_and_csv_export(self):
        rng = random.Random(77)
        seq = "".join(rng.choice("ACGT") for _ in range(400))
        p1 = self.write_and_import("Ref.dna", seq, primers=[{"name": "P1-F", "sequence": seq[10:30], "bindingSites": [{"start": 11, "end": 30, "strand": 1}]}])
        p2 = self.write_and_import("ModPrimer.dna", seq, primers=[{"name": "P1-F", "sequence": "AAAA" + seq[10:30], "bindingSites": [{"start": 11, "end": 30, "strand": 1}]}])

        _, diff = self.req("POST", "/api/compare", {"ref": {"kind": "plasmid", "plasmidId": p1["id"]}, "query": {"kind": "plasmid", "plasmidId": p2["id"]}})
        self.assertFalse(diff["dnaChanged"])
        self.assertEqual(diff["dnaDiffs"], [])
        self.assertEqual(diff["featureDiffs"], [])
        self.assertEqual(len(diff["primerDiffs"]), 1)
        self.assertEqual(diff["primerDiffs"][0]["status"], "modified")
        self.assertIn("引物序列", diff["primerDiffs"][0]["changes"])

        csv_bytes = sequence_engine.format_diff_csv(diff)
        self.assertIn("DNA 序列未变化", csv_bytes.decode("utf-8-sig"))
        self.assertIn("P1-F", csv_bytes.decode("utf-8-sig"))

    def test_a3_search_dna_protein_primer_and_history_scope(self):
        # Feature-less circular plasmid with wrap-around target, reverse target, and old-version-only target
        versions.set_enabled(True)
        # Put "ATGGCTCAATAA" (MAQ*) spanning origin (last 6 bp + first 6 bp)
        core = "CCCGGGTTTAAACCCTTTGGGAAACCCGGGTTTAAACCCTTTGGGAAA" * 4
        old_only = "GCTAGCTAGCTAACGTACGT"  # unique fragment only in v1
        seq_v1 = "CAATAA" + old_only + core + "ATGGCT"
        seq_v2 = "CAATAA" + ("T" * len(old_only)) + core + "ATGGCT"

        unbound_primer = "CCCCCCCCCCCCCCCCCCCC"
        p = self.write_and_import(
            "NoFeature.dna", seq_v1, circular=True, features=[],
            primers=[{"name": "SavedOnly-F", "sequence": unbound_primer, "bindingSites": []}],
        )
        working = versions.prepare_edit(p["id"])
        working.write_bytes(build_dna_bytes(
            seq_v2, circular=True, features=[],
            primers=[{"name": "SavedOnly-F", "sequence": unbound_primer, "bindingSites": []}],
        ))
        server.sync_plasmid_if_changed(p["id"])

        # 1. Cross-origin DNA search
        _, wrap_res = self.req("POST", "/api/search/sequence", {"mode": "dna", "query": "ATG GCT CAA TAA"})
        self.assertEqual(wrap_res["totalMatches"], 1)
        hit = wrap_res["results"][0]["hits"][0]
        self.assertTrue(hit["wrapsOrigin"])
        self.assertEqual(hit["strand"], 1)

        # 2. Reverse-strand DNA search
        rc_query = sequence_engine.reverse_complement("ATGGCTCAATAA")
        _, rc_res = self.req("POST", "/api/search/sequence", {"mode": "dna", "query": rc_query})
        self.assertTrue(any(h["strand"] == -1 and h["wrapsOrigin"] for h in rc_res["results"][0]["hits"]))

        # 3. Old-version-only fragment hidden when includeHistory=False, found when True
        _, no_hist = self.req("POST", "/api/search/sequence", {"mode": "dna", "query": old_only, "includeHistory": False})
        self.assertEqual(no_hist["totalMatches"], 0)
        _, with_hist = self.req("POST", "/api/search/sequence", {"mode": "dna", "query": old_only, "includeHistory": True})
        self.assertEqual(with_hist["totalMatches"], 1)
        self.assertFalse(with_hist["results"][0]["isLatest"])

        # 4. Protein search: 0 hits without 6-frame (feature-less file), hits cross-origin with 6-frame!
        _, prot_cds = self.req("POST", "/api/search/sequence", {"mode": "protein", "query": "MAQ*", "includeSixFrame": False})
        self.assertEqual(prot_cds["totalMatches"], 0)
        _, prot_6f = self.req("POST", "/api/search/sequence", {"mode": "protein", "query": "MAQ*", "includeSixFrame": True})
        self.assertEqual(prot_6f["totalMatches"], 1)
        self.assertEqual(prot_6f["results"][0]["hits"][0]["source"], "six_frame")

        # 5. Primer reverse lookup separates saved primers vs template matches
        _, primer_res = self.req("POST", "/api/search/sequence", {"mode": "primer", "query": unbound_primer})
        self.assertEqual(len(primer_res["savedPrimerResults"]), 1)
        self.assertEqual(primer_res["savedPrimerResults"][0]["primers"][0]["primerName"], "SavedOnly-F")
        self.assertEqual(len(primer_res["templateMatchResults"]), 0)

        # 6. Invalid characters return structured 400 error
        with self.assertRaises(HTTPError) as ctx:
            self.req("POST", "/api/search/sequence", {"mode": "dna", "query": "ATGC123$%"})
        self.assertEqual(ctx.exception.code, 400)
        err_body = json.loads(ctx.exception.read().decode("utf-8"))
        self.assertEqual(err_body["code"], "INVALID_SEQUENCE_CHARS")

    def test_unified_acceptance_scenario_snapshots_with_daily_on_and_off(self):
        """Section 3 Unified Acceptance Scenario & R02/R05:
        Morning pin snapshot -> afternoon edit 1 bp -> rename -> migrate storage ->
        snapshot still openable, diff shows 1 bp, entry_uid preserved, works with daily versions OFF and ON.
        """
        for daily_enabled in (False, True):
            with self.subTest(daily_versions=daily_enabled):
                versions.set_enabled(daily_enabled)
                seq_am = "ATGCGTACGT" * 40
                seq_pm = seq_am[:100] + ("A" if seq_am[100] != "A" else "G") + seq_am[101:]
                name = f"Construct-{'on' if daily_enabled else 'off'}.dna"
                item = self.write_and_import(name, seq_am)
                pid = item["id"]
                orig_uid = next(p["entryUid"] for p in server.get_plasmids() if p["id"] == pid)

                # Morning: pin snapshot and attach an audit reference
                _, snap_resp = self.req("POST", f"/api/plasmids/{pid}/snapshots", {
                    "label": "上午验收快照", "reason": "测序通过", "refType": "verification", "refId": f"ver-{daily_enabled}"
                })
                snap_uid = snap_resp["snapshot"]["snapshotUid"]

                # Deleting referenced snapshot must fail with 409 SNAPSHOT_REFERENCED
                with self.assertRaises(HTTPError) as ctx:
                    self.req("DELETE", f"/api/snapshots/{snap_uid}")
                self.assertEqual(ctx.exception.code, 409)
                conflict = json.loads(ctx.exception.read().decode("utf-8"))
                self.assertEqual(conflict["code"], "SNAPSHOT_REFERENCED")
                self.assertEqual(conflict["referenceCount"], 1)

                # Afternoon: edit 1 bp in working copy (same day), rename, migrate storage
                edit_path = versions.prepare_edit(pid)
                edit_path.write_bytes(build_dna_bytes(seq_pm))
                server.sync_plasmid_if_changed(pid)
                server.rename_plasmid(pid, f"Renamed-{'on' if daily_enabled else 'off'}.dna")
                new_dir = self.root / f"migrated-{'on' if daily_enabled else 'off'}"
                server.set_storage_directory(new_dir)

                # Verify entry_uid unchanged, morning snapshot still opens, diff shows exact 1 bp!
                cur_entry = next(p for p in server.get_plasmids() if p["id"] == pid)
                self.assertEqual(cur_entry["entryUid"], orig_uid)
                _, snap_prev = self.req("GET", f"/api/snapshots/{snap_uid}/preview")
                self.assertEqual(snap_prev["length"], len(seq_am))

                _, diff = self.req("POST", "/api/compare", {
                    "ref": {"kind": "snapshot", "snapshotUid": snap_uid},
                    "query": {"kind": "plasmid", "plasmidId": pid},
                })
                self.assertTrue(diff["dnaChanged"])
                self.assertEqual(len(diff["dnaDiffs"]), 1)
                self.assertEqual(diff["dnaDiffs"][0]["refStart"], 101)

                # Delete -> trash -> restore preserves entry_uid and snapshot + references
                trash_id = server.delete_plasmid(pid)["trashId"]
                restored = server.restore_trash(trash_id)
                restored_entry = next(p for p in server.get_plasmids() if p["id"] == restored["id"])
                self.assertEqual(restored_entry["entryUid"], orig_uid)
                snaps_after = sequence_service.list_fixed_snapshots(plasmid_id=restored["id"])
                self.assertEqual(len(snaps_after), 1)
                self.assertEqual(snaps_after[0]["referenceCount"], 1)

                # Full backup -> restore preserves snapshots too
                backup_path = self.root / f"bak-{daily_enabled}.plasmora"
                server.backup_library(backup_path)
                server.restore_backup(backup_path)
                snaps_restored = sequence_service.list_fixed_snapshots(plasmid_id=restored["id"])
                self.assertEqual(len(snaps_restored), 1)
                self.assertEqual(sequence_service.preview_fixed_snapshot(snaps_restored[0]["snapshotUid"])["length"], len(seq_am))

    def test_u7_note_optimistic_concurrency_and_r01_idempotent_migration(self):
        item = self.write_and_import("NoteTest.dna", "ATGC" * 50)
        pid = item["id"]
        _, r1 = self.req("PATCH", f"/api/plasmids/{pid}/note", {"note": "第一版备注", "expectedRev": 0})
        self.assertEqual(r1["noteRev"], 1)
        # Stale expectedRev=0 must return 409 NOTE_CONFLICT with currentNote
        with self.assertRaises(HTTPError) as ctx:
            self.req("PATCH", f"/api/plasmids/{pid}/note", {"note": "过期覆盖", "expectedRev": 0})
        self.assertEqual(ctx.exception.code, 409)
        body = json.loads(ctx.exception.read().decode("utf-8"))
        self.assertEqual(body["code"], "NOTE_CONFLICT")
        self.assertEqual(body["currentRev"], 1)
        self.assertEqual(body["currentNote"], "第一版备注")

        # R01: Running init_db() twice is strictly idempotent
        before = server.get_plasmids()
        server.init_db()
        server.init_db()
        after = server.get_plasmids()
        self.assertEqual(len(before), len(after))
        self.assertEqual(before[0]["entryUid"], after[0]["entryUid"])
        self.assertEqual(before[0]["note"], after[0]["note"])
        self.assertEqual(before[0]["noteRev"], after[0]["noteRev"])

    def test_p3_parse_cache_and_topology_override_survives_sync(self):
        item = self.write_and_import("Topo.dna", "ATGCGTAC" * 30, circular=True)
        pid = item["id"]
        # Mark topology as unconfirmed, then confirm as linear (override)
        self.req("PATCH", f"/api/plasmids/{pid}/topology", {"confirmed": False})
        self.assertFalse(next(p for p in server.get_plasmids() if p["id"] == pid)["topologyConfirmed"])
        self.req("PATCH", f"/api/plasmids/{pid}/topology", {"confirmed": True, "circular": False})
        rec = next(p for p in server.get_plasmids() if p["id"] == pid)
        self.assertTrue(rec["topologyConfirmed"])
        self.assertFalse(rec["circular"])

        # External save must NOT overwrite human-confirmed linear topology
        path = server.managed_plasmid_path(pid)
        path.write_bytes(build_dna_bytes("ATGCGTAC" * 30 + "AAAA", circular=True))
        server.sync_plasmid_if_changed(pid)
        rec_after = next(p for p in server.get_plasmids() if p["id"] == pid)
        self.assertFalse(rec_after["circular"])
        self.assertTrue(rec_after["topologyConfirmed"])


if __name__ == "__main__":
    unittest.main()

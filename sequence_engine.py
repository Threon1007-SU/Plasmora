"""Sequence identity, deduplication, pairwise diff, and search algorithms.

Pure-Python implementation with no third-party dependencies.
Coordinates exposed to callers are 1-based inclusive intervals.
"""
from __future__ import annotations

import csv
import difflib
import hashlib
import io
import re
from collections import Counter, defaultdict

PARSER_VERSION = 1

DNA_STRICT = frozenset("ACGT")
DNA_IUPAC = frozenset("ACGTRYSWKMBDHVN")
PROTEIN_CHARS = frozenset("ACDEFGHIKLMNPQRSTVWY*X")

_COMPLEMENT_TABLE = str.maketrans(
    "ACGTRYSWKMBDHVNacgtryswkmbdhvn",
    "TGCAYRSWMKVHDBNtgcayrswmkvhdbn",
)

IUPAC_REGEX_MAP = {
    "A": "A", "C": "C", "G": "G", "T": "T",
    "R": "[AG]", "Y": "[CT]", "S": "[GC]", "W": "[AT]",
    "K": "[GT]", "M": "[AC]", "B": "[CGT]", "D": "[AGT]",
    "H": "[ACT]", "V": "[ACG]", "N": "[ACGTRYSWKMBDHVN]",
}

# NCBI genetic code tables (1: Standard, 2: Vertebrate Mitochondrial, 11: Bacterial/Plastid)
GENETIC_CODES = {
    1: {
        "name": "标准遗传密码表 (Table 1)",
        "table": {
            "TTT": "F", "TTC": "F", "TTA": "L", "TTG": "L",
            "CTT": "L", "CTC": "L", "CTA": "L", "CTG": "L",
            "ATT": "I", "ATC": "I", "ATA": "I", "ATG": "M",
            "GTT": "V", "GTC": "V", "GTA": "V", "GTG": "V",
            "TCT": "S", "TCC": "S", "TCA": "S", "TCG": "S",
            "CCT": "P", "CCC": "P", "CCA": "P", "CCG": "P",
            "ACT": "T", "ACC": "T", "ACA": "T", "ACG": "T",
            "GCT": "A", "GCC": "A", "GCA": "A", "GCG": "A",
            "TAT": "Y", "TAC": "Y", "TAA": "*", "TAG": "*",
            "CAT": "H", "CAC": "H", "CAA": "Q", "CAG": "Q",
            "AAT": "N", "AAC": "N", "AAA": "K", "AAG": "K",
            "GAT": "D", "GAC": "D", "GAA": "E", "GAG": "E",
            "TGT": "C", "TGC": "C", "TGA": "*", "TGG": "W",
            "CGT": "R", "CGC": "R", "CGA": "R", "CGG": "R",
            "AGT": "S", "AGC": "S", "AGA": "R", "AGG": "R",
            "GGT": "G", "GGC": "G", "GGA": "G", "GGG": "G",
        },
    },
    2: {
        "name": "脊椎动物线粒体密码表 (Table 2)",
        "table": {
            "TTT": "F", "TTC": "F", "TTA": "L", "TTG": "L",
            "CTT": "L", "CTC": "L", "CTA": "L", "CTG": "L",
            "ATT": "I", "ATC": "I", "ATA": "M", "ATG": "M",
            "GTT": "V", "GTC": "V", "GTA": "V", "GTG": "V",
            "TCT": "S", "TCC": "S", "TCA": "S", "TCG": "S",
            "CCT": "P", "CCC": "P", "CCA": "P", "CCG": "P",
            "ACT": "T", "ACC": "T", "ACA": "T", "ACG": "T",
            "GCT": "A", "GCC": "A", "GCA": "A", "GCG": "A",
            "TAT": "Y", "TAC": "Y", "TAA": "*", "TAG": "*",
            "CAT": "H", "CAC": "H", "CAA": "Q", "CAG": "Q",
            "AAT": "N", "AAC": "N", "AAA": "K", "AAG": "K",
            "GAT": "D", "GAC": "D", "GAA": "E", "GAG": "E",
            "TGT": "C", "TGC": "C", "TGA": "W", "TGG": "W",
            "CGT": "R", "CGC": "R", "CGA": "R", "CGG": "R",
            "AGT": "S", "AGC": "S", "AGA": "*", "AGG": "*",
            "GGT": "G", "GGC": "G", "GGA": "G", "GGG": "G",
        },
    },
    11: {
        "name": "细菌与质体密码表 (Table 11)",
        "table": {
            "TTT": "F", "TTC": "F", "TTA": "L", "TTG": "L",
            "CTT": "L", "CTC": "L", "CTA": "L", "CTG": "L",
            "ATT": "I", "ATC": "I", "ATA": "I", "ATG": "M",
            "GTT": "V", "GTC": "V", "GTA": "V", "GTG": "V",
            "TCT": "S", "TCC": "S", "TCA": "S", "TCG": "S",
            "CCT": "P", "CCC": "P", "CCA": "P", "CCG": "P",
            "ACT": "T", "ACC": "T", "ACA": "T", "ACG": "T",
            "GCT": "A", "GCC": "A", "GCA": "A", "GCG": "A",
            "TAT": "Y", "TAC": "Y", "TAA": "*", "TAG": "*",
            "CAT": "H", "CAC": "H", "CAA": "Q", "CAG": "Q",
            "AAT": "N", "AAC": "N", "AAA": "K", "AAG": "K",
            "GAT": "D", "GAC": "D", "GAA": "E", "GAG": "E",
            "TGT": "C", "TGC": "C", "TGA": "*", "TGG": "W",
            "CGT": "R", "CGC": "R", "CGA": "R", "CGG": "R",
            "AGT": "S", "AGC": "S", "AGA": "R", "AGG": "R",
            "GGT": "G", "GGC": "G", "GGA": "G", "GGG": "G",
        },
    },
}

AA_THREE_LETTER = {
    "A": "Ala", "R": "Arg", "N": "Asn", "D": "Asp", "C": "Cys",
    "E": "Glu", "Q": "Gln", "G": "Gly", "H": "His", "I": "Ile",
    "L": "Leu", "K": "Lys", "M": "Met", "F": "Phe", "P": "Pro",
    "S": "Ser", "T": "Thr", "W": "Trp", "Y": "Tyr", "V": "Val",
    "*": "Ter", "X": "Xaa",
}


def reverse_complement(seq: str) -> str:
    """Return the 5'->3' reverse complement, preserving IUPAC ambiguity symbols."""
    return seq.translate(_COMPLEMENT_TABLE)[::-1]


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("ascii", errors="replace")).hexdigest()


def minimal_rotation(seq: str) -> int:
    """Return the 0-based start index of the lexicographically minimal rotation in O(n)."""
    n = len(seq)
    if n <= 1:
        return 0
    doubled = seq + seq
    i, j, k = 0, 1, 0
    while i < n and j < n and k < n:
        a = doubled[i + k]
        b = doubled[j + k]
        if a == b:
            k += 1
        else:
            if a > b:
                i += k + 1
            else:
                j += k + 1
            if i == j:
                j += 1
            k = 0
    return min(i, j)


def find_ambiguous_regions(seq: str) -> tuple[int, list[list[int]]]:
    """Return count and 1-based inclusive [start, end] spans of non-ACGT bases."""
    upper = seq.upper()
    count = 0
    regions: list[list[int]] = []
    start = None
    for idx, ch in enumerate(upper, 1):
        if ch not in DNA_STRICT:
            count += 1
            if start is None:
                start = idx
        elif start is not None:
            regions.append([start, idx - 1])
            start = None
    if start is not None:
        regions.append([start, len(upper)])
    return count, regions


def compute_sequence_identity(
    sequence: str,
    circular: bool,
    topology_confirmed: bool = True,
) -> dict:
    """Compute canonical identity, orientation, origin offset, and ambiguity summary.

    - Confirmed circular dsDNA: canonical across both strands and all rotations.
    - Confirmed linear dsDNA: canonical across forward and reverse complement (no rotation).
    - Unconfirmed topology: exact sequence hash only; never assumes circular equivalence.
    """
    seq = sequence.upper()
    exact_hash = sha256_text(seq)
    ambiguous_count, ambiguous_regions = find_ambiguous_regions(seq)
    rc = reverse_complement(seq)

    if not topology_confirmed or not seq:
        canonical_hash = exact_hash
        canonical_strand = 1
        canonical_offset = 0
    elif circular:
        off_f = minimal_rotation(seq)
        rot_f = seq[off_f:] + seq[:off_f]
        off_r = minimal_rotation(rc)
        rot_r = rc[off_r:] + rc[:off_r]
        if rot_f <= rot_r:
            canonical_hash = sha256_text(rot_f)
            canonical_strand = 1
            canonical_offset = off_f
        else:
            canonical_hash = sha256_text(rot_r)
            canonical_strand = -1
            canonical_offset = off_r
    else:
        if seq <= rc:
            canonical_hash = exact_hash
            canonical_strand = 1
            canonical_offset = 0
        else:
            canonical_hash = sha256_text(rc)
            canonical_strand = -1
            canonical_offset = 0

    return {
        "length": len(seq),
        "circular": bool(circular),
        "topologyConfirmed": bool(topology_confirmed),
        "exactSeqHash": exact_hash,
        "canonicalSeqHash": canonical_hash,
        "canonicalStrand": canonical_strand,
        "canonicalOffset": canonical_offset,
        "hasAmbiguous": ambiguous_count > 0,
        "ambiguousCount": ambiguous_count,
        "ambiguousRegions": ambiguous_regions[:50],
    }


def build_kmer_sketch(
    sequence: str,
    circular: bool,
    k: int = 17,
    sketch_size: int = 200,
) -> list[int]:
    """Build a deterministic bottom-k canonical k-mer hash sketch for similarity search."""
    seq = sequence.upper()
    n = len(seq)
    if n < k:
        k = min(11, n)
    if k < 6:
        return []
    text = seq + seq[: k - 1] if circular and n >= k else seq
    limit = n if circular and n >= k else n - k + 1
    rc_table = _COMPLEMENT_TABLE
    seen: set[int] = set()
    for idx in range(limit):
        kmer = text[idx : idx + k]
        rc_kmer = kmer.translate(rc_table)[::-1]
        canon = kmer if kmer <= rc_kmer else rc_kmer
        # Fast 64-bit deterministic hash using blake2b
        digest = hashlib.blake2b(canon.encode("ascii", errors="replace"), digest_size=8).digest()
        seen.add(int.from_bytes(digest, "big"))
    if len(seen) <= sketch_size:
        return sorted(seen)
    return sorted(seen)[:sketch_size]


def estimate_sketch_similarity(
    sketch_a: list[int],
    len_a: int,
    sketch_b: list[int],
    len_b: int,
    sketch_size: int = 200,
) -> dict:
    """Estimate Jaccard and max-containment from bottom-k sketches."""
    if not sketch_a or not sketch_b:
        return {"jaccard": 0.0, "containment": 0.0, "sharedHashes": 0, "estimatedSharedBp": 0}
    full_a = len(sketch_a) >= sketch_size
    full_b = len(sketch_b) >= sketch_size
    if full_a and full_b:
        cutoff = min(sketch_a[-1], sketch_b[-1])
        set_a = {h for h in sketch_a if h <= cutoff}
        set_b = {h for h in sketch_b if h <= cutoff}
    elif full_a:
        cutoff = sketch_a[-1]
        set_a = set(sketch_a)
        set_b = {h for h in sketch_b if h <= cutoff}
    elif full_b:
        cutoff = sketch_b[-1]
        set_a = {h for h in sketch_a if h <= cutoff}
        set_b = set(sketch_b)
    else:
        set_a = set(sketch_a)
        set_b = set(sketch_b)

    if not set_a or not set_b:
        return {"jaccard": 0.0, "containment": 0.0, "sharedHashes": 0, "estimatedSharedBp": 0}
    shared = len(set_a & set_b)
    union = len(set_a | set_b)
    jaccard = shared / union if union else 0.0
    denom = min(len(set_a), len(set_b))
    containment = shared / denom if denom else 0.0
    shorter = min(len_a, len_b)
    est_shared_bp = int(round(containment * shorter))
    return {
        "jaccard": round(jaccard, 4),
        "containment": round(containment, 4),
        "sharedHashes": shared,
        "estimatedSharedBp": est_shared_bp,
    }


def classify_exact_sequence_relation(
    seq_a: str,
    circular_a: bool,
    sha_a: str,
    name_a: str,
    seq_b: str,
    circular_b: bool,
    sha_b: str,
    name_b: str,
    topology_confirmed_a: bool = True,
    topology_confirmed_b: bool = True,
) -> dict:
    """Classify all exact and name relationships between two DNA records.

    Multiple relationships can co-occur (e.g. reverse_complement + circular_shifted).
    """
    a = seq_a.upper()
    b = seq_b.upper()
    relations: list[str] = []
    details: dict = {}
    same_name = name_a.casefold() == name_b.casefold()

    if sha_a == sha_b:
        relations.append("identical_file")
        return {"relations": relations, "details": details}

    same_len = len(a) == len(b)
    both_confirmed_circular = (
        circular_a and circular_b and topology_confirmed_a and topology_confirmed_b
    )
    both_confirmed_linear = (
        (not circular_a) and (not circular_b) and topology_confirmed_a and topology_confirmed_b
    )

    if same_len and a == b:
        if topology_confirmed_a == topology_confirmed_b and circular_a == circular_b:
            relations.append("identical_sequence_diff_annotation")
        else:
            relations.append("identical_sequence_diff_topology")
    elif same_len:
        rc_b = reverse_complement(b)
        if both_confirmed_circular:
            doubled = a + a
            fwd_shift = doubled.find(b)
            rc_shift = doubled.find(rc_b)
            if fwd_shift > 0:
                relations.append("circular_shifted")
                details["shiftOffset"] = fwd_shift
            if rc_shift != -1:
                relations.append("reverse_complement")
                details["rcShiftOffset"] = rc_shift
                if rc_shift > 0 and "circular_shifted" not in relations:
                    relations.append("circular_shifted")
                    details["shiftOffset"] = rc_shift
        elif both_confirmed_linear:
            if a == rc_b:
                relations.append("reverse_complement")
        else:
            # Unknown or mismatched topology: check if sequences are exact RC without assuming circular
            if a == rc_b:
                relations.append("reverse_complement")
                if circular_a != circular_b or not (topology_confirmed_a and topology_confirmed_b):
                    details["topologyWarning"] = "两条记录的拓扑不同或待确认，请核实后再判断等价性"

    if same_name and not relations:
        relations.append("same_name_diff_sequence")

    return {"relations": relations, "details": details}


# ---------------------------------------------------------------------------
# A2: Pairwise Alignment & Diff Engine
# ---------------------------------------------------------------------------


def _find_best_alignment_transform(
    ref_seq: str,
    qry_seq: str,
    ref_circular: bool,
    qry_circular: bool,
) -> tuple[int, int, int]:
    """Determine (qry_strand, qry_shift, anchor_score) aligning qry to ref.

    - qry_strand: +1 or -1
    - qry_shift: 0-based circular rotation applied to oriented qry (always 0 for linear qry)
    """
    n_ref = len(ref_seq)
    n_qry = len(qry_seq)
    if not n_ref or not n_qry:
        return 1, 0, 0

    rc_qry = reverse_complement(qry_seq)
    allow_rotate = bool(ref_circular and qry_circular)

    # Fast exact checks first
    if ref_seq == qry_seq:
        return 1, 0, n_ref
    if ref_seq == rc_qry:
        return -1, 0, n_ref
    if allow_rotate and n_ref == n_qry:
        doubled_qry = qry_seq + qry_seq
        pos = doubled_qry.find(ref_seq)
        if pos != -1:
            return 1, pos, n_ref
        doubled_rc = rc_qry + rc_qry
        pos_rc = doubled_rc.find(ref_seq)
        if pos_rc != -1:
            return -1, pos_rc, n_ref

    min_len = min(n_ref, n_qry)
    k = 21 if min_len >= 80 else (11 if min_len >= 24 else max(4, min_len // 2))
    if min_len < 4:
        # Tiny sequence fallback: brute force
        best = (1, 0, -1)
        for strand, cand in ((1, qry_seq), (-1, rc_qry)):
            shifts = range(n_qry) if allow_rotate else (0,)
            for sh in shifts:
                rot = cand[sh:] + cand[:sh] if sh else cand
                score = sum(1 for a, b in zip(ref_seq, rot) if a == b)
                if score > best[2]:
                    best = (strand, sh, score)
        return best

    # Index unique k-mers of ref
    ref_text = ref_seq + ref_seq[: k - 1] if ref_circular else ref_seq
    ref_limit = n_ref if ref_circular else n_ref - k + 1
    ref_kmers: dict[str, int | None] = {}
    step_ref = 1 if n_ref <= 30000 else 2
    for idx in range(0, ref_limit, step_ref):
        km = ref_text[idx : idx + k]
        if km in ref_kmers:
            ref_kmers[km] = None  # non-unique
        else:
            ref_kmers[km] = idx
    unique_ref = {km: pos for km, pos in ref_kmers.items() if pos is not None}

    if not unique_ref:
        return 1, 0, 0

    best_strand = 1
    best_shift = 0
    best_score = -1

    for strand, cand in ((1, qry_seq), (-1, rc_qry)):
        cand_text = cand + cand[: k - 1] if qry_circular else cand
        cand_limit = n_qry if qry_circular else n_qry - k + 1
        if allow_rotate:
            votes: Counter[int] = Counter()
            for q_idx in range(cand_limit):
                r_idx = unique_ref.get(cand_text[q_idx : q_idx + k])
                if r_idx is not None:
                    # We want rot(cand, shift)[r_idx] == cand[(r_idx + shift) % n_qry] == cand[q_idx]
                    shift = (q_idx - r_idx) % n_qry
                    votes[shift] += 1
            if not votes:
                continue
            # Prefer larger vote count; break ties toward shift=0, then +1 strand
            top_shift, top_votes = max(
                votes.items(),
                key=lambda item: (item[1], 1 if item[0] == 0 else 0, -item[0]),
            )
            if top_votes > best_score or (
                top_votes == best_score and strand == 1 and best_strand == -1
            ):
                best_strand, best_shift, best_score = strand, top_shift, top_votes
        else:
            # Linear: no rotation permitted; score total matching anchors (consistent order)
            matched = 0
            for q_idx in range(cand_limit):
                if cand_text[q_idx : q_idx + k] in unique_ref:
                    matched += 1
            if matched > best_score or (
                matched == best_score and strand == 1 and best_strand == -1
            ):
                best_strand, best_shift, best_score = strand, 0, matched

    return best_strand, best_shift, max(best_score, 0)


def _map_aligned_qry_span_to_original(
    a: int,
    b: int,
    n_qry: int,
    strand: int,
    shift: int,
    circular: bool,
) -> dict:
    """Map 0-based half-open interval [a, b) in oriented+rotated query back to 1-based original coords."""
    if n_qry == 0:
        return {"start": 0, "end": 0, "strand": strand, "wrapsOrigin": False}
    if a >= b:
        # Point position (e.g., deletion in query occurring between a-1 and a)
        anchor = a % n_qry if circular else min(max(a, 0), n_qry)
        if strand == 1:
            after_pos = ((anchor - 1 + shift) % n_qry) + 1 if (anchor > 0 or circular) else 0
            return {"start": after_pos, "end": after_pos, "strand": 1, "wrapsOrigin": False}
        after_pos = n_qry - ((anchor + shift) % n_qry) if anchor < n_qry else 0
        return {"start": after_pos, "end": after_pos, "strand": -1, "wrapsOrigin": False}

    if strand == 1:
        start = ((a + shift) % n_qry) + 1
        end = ((b - 1 + shift) % n_qry) + 1
        wraps = bool(circular and start > end)
        return {"start": start, "end": end, "strand": 1, "wrapsOrigin": wraps}
    # strand == -1: index a maps to higher original coordinate, index b-1 maps to lower original coordinate
    pos_a = n_qry - ((a + shift) % n_qry)
    pos_b = n_qry - ((b - 1 + shift) % n_qry)
    wraps = bool(circular and pos_b > pos_a)
    return {"start": pos_b, "end": pos_a, "strand": -1, "wrapsOrigin": wraps}


def _find_exact_anchors(ref_seq: str, qry_seq: str, k: int = 21) -> list[tuple[int, int, int]]:
    """Find non-overlapping monotonic exact matching anchor blocks (r_start, q_start, length)."""
    n_ref, n_qry = len(ref_seq), len(qry_seq)
    if min(n_ref, n_qry) < k * 2:
        return []
    ref_pos: dict[str, int | None] = {}
    for i in range(n_ref - k + 1):
        km = ref_seq[i : i + k]
        ref_pos[km] = None if km in ref_pos else i
    qry_pos: dict[str, int | None] = {}
    for j in range(n_qry - k + 1):
        km = qry_seq[j : j + k]
        if ref_pos.get(km) is not None:
            qry_pos[km] = None if km in qry_pos else j

    pairs = sorted(
        (ref_pos[km], q_idx)
        for km, q_idx in qry_pos.items()
        if q_idx is not None and ref_pos.get(km) is not None
    )
    if not pairs:
        return []

    # Longest increasing subsequence on q_idx (O(m log m))
    import bisect

    tails: list[int] = []
    tail_idx: list[int] = []
    prev = [-1] * len(pairs)
    for idx, (_, q_idx) in enumerate(pairs):
        pos = bisect.bisect_left(tails, q_idx)
        if pos == len(tails):
            tails.append(q_idx)
            tail_idx.append(idx)
        else:
            tails[pos] = q_idx
            tail_idx[pos] = idx
        if pos > 0:
            prev[idx] = tail_idx[pos - 1]

    lis: list[tuple[int, int]] = []
    cur = tail_idx[-1]
    while cur != -1:
        lis.append(pairs[cur])
        cur = prev[cur]
    lis.reverse()

    # Merge contiguous anchors and extend maximally without overlapping
    blocks: list[tuple[int, int, int]] = []
    last_r, last_q = 0, 0
    for r_i, q_i in lis:
        if r_i < last_r or q_i < last_q:
            continue
        # Extend left
        while r_i > last_r and q_i > last_q and ref_seq[r_i - 1] == qry_seq[q_i - 1]:
            r_i -= 1
            q_i -= 1
        # Extend right
        length = k
        while (
            r_i + length < n_ref
            and q_i + length < n_qry
            and ref_seq[r_i + length] == qry_seq[q_i + length]
        ):
            length += 1
        blocks.append((r_i, q_i, length))
        last_r = r_i + length
        last_q = q_i + length
    return blocks


def _diff_aligned_sequences(ref_seq: str, qry_aligned: str) -> list[tuple[str, int, int, int, int]]:
    """Return list of (tag, r1, r2, q1, q2) opcodes for non-equal spans in 0-based half-open coords."""
    if ref_seq == qry_aligned:
        return []

    # Fast path for equal-length sequences with localized mismatches (e.g. SNPs)
    if len(ref_seq) == len(qry_aligned):
        mismatches = [i for i, (a, b) in enumerate(zip(ref_seq, qry_aligned)) if a != b]
        if len(mismatches) <= max(64, len(ref_seq) // 20):
            ops: list[tuple[str, int, int, int, int]] = []
            start = prev = mismatches[0]
            for idx in mismatches[1:]:
                if idx == prev + 1:
                    prev = idx
                else:
                    ops.append(("replace", start, prev + 1, start, prev + 1))
                    start = prev = idx
            ops.append(("replace", start, prev + 1, start, prev + 1))
            return ops

    anchors = _find_exact_anchors(ref_seq, qry_aligned, k=21)
    if not anchors:
        anchors = _find_exact_anchors(ref_seq, qry_aligned, k=11)

    gaps: list[tuple[int, int, int, int]] = []
    cur_r, cur_q = 0, 0
    for r_s, q_s, length in anchors:
        if r_s > cur_r or q_s > cur_q:
            gaps.append((cur_r, r_s, cur_q, q_s))
        cur_r = r_s + length
        cur_q = q_s + length
    if cur_r < len(ref_seq) or cur_q < len(qry_aligned):
        gaps.append((cur_r, len(ref_seq), cur_q, len(qry_aligned)))

    ops = []
    for r_start, r_end, q_start, q_end in gaps:
        r_sub = ref_seq[r_start:r_end]
        q_sub = qry_aligned[q_start:q_end]
        if not r_sub:
            ops.append(("insert", r_start, r_end, q_start, q_end))
            continue
        if not q_sub:
            ops.append(("delete", r_start, r_end, q_start, q_end))
            continue
        # Guard against huge completely divergent gaps slowing down SequenceMatcher
        if len(r_sub) * len(q_sub) > 12_000_000:
            ops.append(("replace", r_start, r_end, q_start, q_end))
            continue
        matcher = difflib.SequenceMatcher(None, r_sub, q_sub, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            ops.append((tag, r_start + i1, r_start + i2, q_start + j1, q_start + j2))
    return ops


def _transform_qry_coord_to_ref_frame(
    pos_1based: int,
    n_qry: int,
    strand: int,
    shift: int,
) -> int:
    """Map a 1-based position on original query into 1-based position in aligned Q' frame."""
    if n_qry <= 0:
        return pos_1based
    orig0 = (pos_1based - 1) % n_qry
    if strand == 1:
        aligned0 = (orig0 - shift) % n_qry
    else:
        rc0 = n_qry - 1 - orig0
        aligned0 = (rc0 - shift) % n_qry
    return aligned0 + 1


def _normalize_feature_in_ref_frame(
    feature: dict,
    n_seq: int,
    strand: int,
    shift: int,
) -> dict:
    segs = []
    for seg in feature.get("segments", []):
        if len(seg) != 2:
            continue
        s, e = int(seg[0]), int(seg[1])
        if strand == 1 and shift == 0:
            segs.append([s, e])
        elif strand == 1:
            ns = _transform_qry_coord_to_ref_frame(s, n_seq, 1, shift)
            ne = _transform_qry_coord_to_ref_frame(e, n_seq, 1, shift)
            segs.append([ns, ne])
        else:
            ns = _transform_qry_coord_to_ref_frame(e, n_seq, -1, shift)
            ne = _transform_qry_coord_to_ref_frame(s, n_seq, -1, shift)
            segs.append([ns, ne])
    direction = int(feature.get("direction", 0) or 0)
    if strand == -1 and direction in (1, 2):
        direction = 2 if direction == 1 else 1
    qualifiers = {
        k: sorted(str(v) for v in vals)
        for k, vals in sorted((feature.get("qualifiers") or {}).items())
    }
    return {
        "name": feature.get("name", ""),
        "type": feature.get("type", ""),
        "direction": direction,
        "segments": segs,
        "rawSegments": [list(seg) for seg in feature.get("segments", [])],
        "rawDirection": int(feature.get("direction", 0) or 0),
        "qualifiers": qualifiers,
    }


def _diff_features(
    ref_features: list[dict],
    qry_features: list[dict],
    n_ref: int,
    n_qry: int,
    qry_strand: int,
    qry_shift: int,
) -> list[dict]:
    ref_norm = [
        (idx, _normalize_feature_in_ref_frame(f, n_ref, 1, 0))
        for idx, f in enumerate(ref_features)
    ]
    qry_norm = [
        (idx, _normalize_feature_in_ref_frame(f, n_qry, qry_strand, qry_shift))
        for idx, f in enumerate(qry_features)
    ]

    ref_by_key: dict[tuple[str, str], list[tuple[int, dict]]] = defaultdict(list)
    qry_by_key: dict[tuple[str, str], list[tuple[int, dict]]] = defaultdict(list)
    for item in ref_norm:
        ref_by_key[(item[1]["name"].casefold(), item[1]["type"].casefold())].append(item)
    for item in qry_norm:
        qry_by_key[(item[1]["name"].casefold(), item[1]["type"].casefold())].append(item)

    diffs: list[dict] = []
    all_keys = sorted(set(ref_by_key) | set(qry_by_key))
    for key in all_keys:
        r_list = list(ref_by_key.get(key, []))
        q_list = list(qry_by_key.get(key, []))
        # Greedy pair exact matches first, then nearest segment start
        unmatched_r = []
        used_q: set[int] = set()
        for r_idx, rf in r_list:
            exact = next(
                (
                    qi
                    for qi, (_, qf) in enumerate(q_list)
                    if qi not in used_q
                    and rf["segments"] == qf["segments"]
                    and rf["direction"] == qf["direction"]
                    and rf["qualifiers"] == qf["qualifiers"]
                ),
                None,
            )
            if exact is not None:
                used_q.add(exact)
            else:
                unmatched_r.append((r_idx, rf))
        unmatched_q = [(q_idx, qf) for qi, (q_idx, qf) in enumerate(q_list) if qi not in used_q]

        paired_q: set[int] = set()
        for r_idx, rf in unmatched_r:
            best_qi = None
            best_dist = None
            r_start = rf["segments"][0][0] if rf["segments"] else 0
            for qi, (_, qf) in enumerate(unmatched_q):
                if qi in paired_q:
                    continue
                q_start = qf["segments"][0][0] if qf["segments"] else 0
                dist = abs(r_start - q_start)
                if best_dist is None or dist < best_dist:
                    best_dist = dist
                    best_qi = qi
            if best_qi is not None:
                paired_q.add(best_qi)
                q_idx, qf = unmatched_q[best_qi]
                changed_fields = []
                if rf["segments"] != qf["segments"]:
                    changed_fields.append("坐标范围")
                if rf["direction"] != qf["direction"]:
                    changed_fields.append("方向")
                if rf["qualifiers"] != qf["qualifiers"]:
                    changed_fields.append("注释/限定词")
                if rf["name"] != qf["name"]:
                    changed_fields.append("名称大小写")
                diffs.append(
                    {
                        "status": "modified",
                        "name": rf["name"],
                        "type": rf["type"],
                        "changes": changed_fields or ["属性变化"],
                        "refFeatureIndex": r_idx,
                        "qryFeatureIndex": q_idx,
                        "refSegments": rf["rawSegments"],
                        "qrySegments": qf["rawSegments"],
                        "refDirection": rf["rawDirection"],
                        "qryDirection": qf["rawDirection"],
                    }
                )
            else:
                diffs.append(
                    {
                        "status": "removed",
                        "name": rf["name"],
                        "type": rf["type"],
                        "changes": ["仅存在于参考端"],
                        "refFeatureIndex": r_idx,
                        "qryFeatureIndex": None,
                        "refSegments": rf["rawSegments"],
                        "qrySegments": [],
                        "refDirection": rf["rawDirection"],
                        "qryDirection": None,
                    }
                )
        for qi, (q_idx, qf) in enumerate(unmatched_q):
            if qi in paired_q:
                continue
            diffs.append(
                {
                    "status": "added",
                    "name": qf["name"],
                    "type": qf["type"],
                    "changes": ["待比较端新增"],
                    "refFeatureIndex": None,
                    "qryFeatureIndex": q_idx,
                    "refSegments": [],
                    "qrySegments": qf["rawSegments"],
                    "refDirection": None,
                    "qryDirection": qf["rawDirection"],
                }
            )
    return diffs


def _normalize_primer_sites(sites: list[dict], n_seq: int, strand: int, shift: int) -> list[tuple]:
    normalized = []
    for s in sites or []:
        st, en, sd = int(s["start"]), int(s["end"]), int(s.get("strand", 1))
        if strand == 1 and shift == 0:
            normalized.append((st, en, sd))
        elif strand == 1:
            normalized.append(
                (
                    _transform_qry_coord_to_ref_frame(st, n_seq, 1, shift),
                    _transform_qry_coord_to_ref_frame(en, n_seq, 1, shift),
                    sd,
                )
            )
        else:
            normalized.append(
                (
                    _transform_qry_coord_to_ref_frame(en, n_seq, -1, shift),
                    _transform_qry_coord_to_ref_frame(st, n_seq, -1, shift),
                    -sd,
                )
            )
    return sorted(normalized)


def _diff_primers(
    ref_primers: list[dict],
    qry_primers: list[dict],
    n_ref: int,
    n_qry: int,
    qry_strand: int,
    qry_shift: int,
) -> list[dict]:
    ref_by_name: dict[str, list[dict]] = defaultdict(list)
    qry_by_name: dict[str, list[dict]] = defaultdict(list)
    for p in ref_primers or []:
        ref_by_name[(p.get("name") or "").casefold()].append(p)
    for p in qry_primers or []:
        qry_by_name[(p.get("name") or "").casefold()].append(p)

    diffs: list[dict] = []
    for key in sorted(set(ref_by_name) | set(qry_by_name)):
        r_list = list(ref_by_name.get(key, []))
        q_list = list(qry_by_name.get(key, []))
        used_q: set[int] = set()
        unmatched_r = []
        for rp in r_list:
            r_sites = _normalize_primer_sites(rp.get("bindingSites", []), n_ref, 1, 0)
            match = next(
                (
                    qi
                    for qi, qp in enumerate(q_list)
                    if qi not in used_q
                    and (rp.get("sequence") or "").upper() == (qp.get("sequence") or "").upper()
                    and (rp.get("description") or "") == (qp.get("description") or "")
                    and r_sites == _normalize_primer_sites(qp.get("bindingSites", []), n_qry, qry_strand, qry_shift)
                ),
                None,
            )
            if match is not None:
                used_q.add(match)
            else:
                unmatched_r.append(rp)
        unmatched_q = [qp for qi, qp in enumerate(q_list) if qi not in used_q]

        for idx in range(max(len(unmatched_r), len(unmatched_q))):
            rp = unmatched_r[idx] if idx < len(unmatched_r) else None
            qp = unmatched_q[idx] if idx < len(unmatched_q) else None
            if rp and qp:
                changes = []
                if (rp.get("sequence") or "").upper() != (qp.get("sequence") or "").upper():
                    changes.append("引物序列")
                if (rp.get("description") or "") != (qp.get("description") or ""):
                    changes.append("引物说明")
                r_sites = _normalize_primer_sites(rp.get("bindingSites", []), n_ref, 1, 0)
                q_sites = _normalize_primer_sites(qp.get("bindingSites", []), n_qry, qry_strand, qry_shift)
                if r_sites != q_sites:
                    changes.append("结合位点")
                diffs.append(
                    {
                        "status": "modified",
                        "name": rp.get("name") or qp.get("name") or "未命名引物",
                        "changes": changes or ["属性变化"],
                        "refSequence": rp.get("sequence", ""),
                        "qrySequence": qp.get("sequence", ""),
                        "refBindingSites": rp.get("bindingSites", []),
                        "qryBindingSites": qp.get("bindingSites", []),
                    }
                )
            elif rp:
                diffs.append(
                    {
                        "status": "removed",
                        "name": rp.get("name") or "未命名引物",
                        "changes": ["仅存在于参考端"],
                        "refSequence": rp.get("sequence", ""),
                        "qrySequence": "",
                        "refBindingSites": rp.get("bindingSites", []),
                        "qryBindingSites": [],
                    }
                )
            elif qp:
                diffs.append(
                    {
                        "status": "added",
                        "name": qp.get("name") or "未命名引物",
                        "changes": ["待比较端新增"],
                        "refSequence": "",
                        "qrySequence": qp.get("sequence", ""),
                        "refBindingSites": [],
                        "qryBindingSites": qp.get("bindingSites", []),
                    }
                )
    return diffs


def extract_segment_positions(segments: list[list[int]], seq_len: int, circular: bool) -> list[int]:
    """Return ordered list of 0-based DNA indices covered by 1-based inclusive segments."""
    positions: list[int] = []
    for seg in segments:
        if len(seg) != 2:
            continue
        start, end = int(seg[0]), int(seg[1])
        if not (1 <= start <= seq_len and 1 <= end <= seq_len):
            continue
        if start <= end:
            positions.extend(range(start - 1, end))
        elif circular:
            positions.extend(range(start - 1, seq_len))
            positions.extend(range(0, end))
    return positions


def translate_dna(dna: str, genetic_code: int = 1) -> str:
    table = GENETIC_CODES.get(genetic_code, GENETIC_CODES[1])["table"]
    upper = dna.upper()
    out = []
    for i in range(0, len(upper) - 2, 3):
        codon = upper[i : i + 3]
        out.append(table.get(codon, "X"))
    return "".join(out)


def _analyze_cds_effects(
    ref_seq: str,
    ref_circular: bool,
    ref_features: list[dict],
    dna_diffs: list[dict],
    cds_index: int | None = None,
    genetic_code: int = 1,
) -> dict:
    """Compute amino acid changes for DNA diffs overlapping an eligible CDS."""
    cds_candidates = []
    for idx, feat in enumerate(ref_features):
        if (feat.get("type") or "").upper() != "CDS" or not feat.get("segments"):
            continue
        positions = extract_segment_positions(feat["segments"], len(ref_seq), ref_circular)
        if not positions:
            continue
        cds_candidates.append(
            {
                "index": idx,
                "name": feat.get("name") or f"CDS #{idx + 1}",
                "direction": int(feat.get("direction", 1) or 1),
                "segments": feat["segments"],
                "lengthBp": len(positions),
                "completeFrame": len(positions) % 3 == 0,
                "_positions": positions,
            }
        )

    warnings: list[str] = []
    if not cds_candidates:
        return {
            "geneticCode": genetic_code,
            "geneticCodeName": GENETIC_CODES.get(genetic_code, GENETIC_CODES[1])["name"],
            "cdsList": [],
            "selectedCdsIndex": None,
            "effects": [],
            "warnings": ["参考文件中未找到已注释的 CDS 编码区，无法自动推断氨基酸变化。"],
        }

    # Filter or select target CDS
    selected = None
    if cds_index is not None:
        selected = next((c for c in cds_candidates if c["index"] == cds_index), None)
        if selected is None:
            warnings.append("指定的参考编码区不存在，已改为自动识别。")

    if selected is None and dna_diffs:
        # Find CDSs that overlap at least one DNA diff
        overlapping = []
        for cand in cds_candidates:
            pos_set = set(cand["_positions"])
            hit_count = 0
            for d in dna_diffs:
                r_start = d["refStart"] - 1
                r_end = d["refEnd"]
                if d["kind"] == "insertion":
                    if r_start in pos_set and (r_start + 1) in pos_set:
                        hit_count += 1
                elif any(p in pos_set for p in range(max(0, r_start), min(len(ref_seq), r_end))):
                    hit_count += 1
            if hit_count > 0:
                overlapping.append((hit_count, cand))
        if len(overlapping) > 1:
            warnings.append(
                f"差异位点与 {len(overlapping)} 个 CDS 编码区重叠，当前展示重叠最多的“{overlapping[0][1]['name']}”，可在上方手动切换参考编码区。"
            )
            overlapping.sort(key=lambda item: (-item[0], -item[1]["lengthBp"]))
            selected = overlapping[0][1]
        elif len(overlapping) == 1:
            selected = overlapping[0][1]
        else:
            selected = max(cds_candidates, key=lambda c: c["lengthBp"])
    elif selected is None:
        selected = max(cds_candidates, key=lambda c: c["lengthBp"])

    cds_list_public = [
        {k: v for k, v in cand.items() if not k.startswith("_")} for cand in cds_candidates
    ]

    if not selected or not dna_diffs:
        return {
            "geneticCode": genetic_code,
            "geneticCodeName": GENETIC_CODES.get(genetic_code, GENETIC_CODES[1])["name"],
            "cdsList": cds_list_public,
            "selectedCdsIndex": selected["index"] if selected else None,
            "effects": [],
            "warnings": warnings,
        }

    positions = selected["_positions"]
    reverse = selected["direction"] == 2
    ordered_positions = list(reversed(positions)) if reverse else list(positions)
    pos_to_cds_idx = {pos: i for i, pos in enumerate(ordered_positions)}
    cds_dna = "".join(
        reverse_complement(ref_seq[p]) if reverse else ref_seq[p] for p in ordered_positions
    )
    if not selected["completeFrame"]:
        warnings.append(
            f"编码区“{selected['name']}”长度 ({len(cds_dna)} bp) 不是 3 的倍数，读框可能不完整，翻译结果仅供参考。"
        )
    if any(ch not in DNA_STRICT for ch in cds_dna):
        warnings.append("参考编码区包含模糊碱基，相关密码子将标为 X。")

    table = GENETIC_CODES.get(genetic_code, GENETIC_CODES[1])["table"]
    effects: list[dict] = []

    for diff in dna_diffs:
        kind = diff["kind"]
        if kind == "insertion":
            # Insertion after 0-based ref position `insertAfterRef` (0 = before base 1)
            ins_after = diff.get("insertAfterRef", diff["refStart"])
            left_p = ins_after - 1
            right_p = ins_after
            if left_p < 0 or left_p not in pos_to_cds_idx or right_p not in pos_to_cds_idx:
                continue
            ins_len = diff["qryLen"]
            cds_i = min(pos_to_cds_idx[left_p], pos_to_cds_idx[right_p]) + 1
            aa_pos = (cds_i // 3) + 1
            if ins_len % 3 != 0:
                effects.append(
                    {
                        "diffId": diff["id"],
                        "cdsName": selected["name"],
                        "aaPos": aa_pos,
                        "effect": "frameshift",
                        "label": "移码插入",
                        "notation": f"p.pos{aa_pos}fs (+{ins_len} bp)",
                        "refCodon": "",
                        "qryCodon": diff["qrySeq"][:30],
                        "refAA": "",
                        "qryAA": "",
                    }
                )
            else:
                ins_seq = reverse_complement(diff["qrySeq"]) if reverse else diff["qrySeq"]
                ins_aa = translate_dna(ins_seq, genetic_code)
                effects.append(
                    {
                        "diffId": diff["id"],
                        "cdsName": selected["name"],
                        "aaPos": aa_pos,
                        "effect": "inframe_insertion",
                        "label": "整码子插入",
                        "notation": f"p.pos{aa_pos}ins{ins_aa}",
                        "refCodon": "",
                        "qryCodon": ins_seq[:30],
                        "refAA": "",
                        "qryAA": ins_aa,
                    }
                )
            continue

        # substitution or deletion
        r_indices = [
            p for p in range(diff["refStart"] - 1, diff["refEnd"]) if p in pos_to_cds_idx
        ]
        if not r_indices:
            continue
        cds_indices = sorted(pos_to_cds_idx[p] for p in r_indices)
        c_start, c_end = cds_indices[0], cds_indices[-1] + 1
        delta = diff["qryLen"] - diff["refLen"]

        if kind == "deletion" or delta != 0:
            aa_pos = (c_start // 3) + 1
            if delta % 3 != 0:
                effects.append(
                    {
                        "diffId": diff["id"],
                        "cdsName": selected["name"],
                        "aaPos": aa_pos,
                        "effect": "frameshift",
                        "label": "移码突变",
                        "notation": f"p.pos{aa_pos}fs ({delta:+d} bp)",
                        "refCodon": cds_dna[c_start : min(c_end, c_start + 30)],
                        "qryCodon": "",
                        "refAA": "",
                        "qryAA": "",
                    }
                )
            else:
                del_aa_start = (c_start // 3) + 1
                del_aa_end = ((c_end - 1) // 3) + 1
                effects.append(
                    {
                        "diffId": diff["id"],
                        "cdsName": selected["name"],
                        "aaPos": del_aa_start,
                        "effect": "inframe_deletion" if delta < 0 else "inframe_indel",
                        "label": "整码子缺失" if delta < 0 else "整码子替换",
                        "notation": f"p.pos{del_aa_start}_{del_aa_end}del" if delta < 0 else f"p.pos{del_aa_start}delins",
                        "refCodon": cds_dna[c_start : min(c_end, c_start + 30)],
                        "qryCodon": "",
                        "refAA": "",
                        "qryAA": "",
                    }
                )
            continue

        # Equal-length substitution inside CDS
        codon_start = (c_start // 3) * 3
        codon_end = ((c_end - 1) // 3 + 1) * 3
        if codon_end > len(cds_dna):
            continue
        ref_codons = cds_dna[codon_start:codon_end]
        mut_list = list(cds_dna)
        # Apply substitution bases at their exact CDS positions
        for offset, p in enumerate(range(diff["refStart"] - 1, diff["refEnd"])):
            if p in pos_to_cds_idx and offset < len(diff["qrySeq"]):
                base = diff["qrySeq"][offset]
                mut_list[pos_to_cds_idx[p]] = reverse_complement(base) if reverse else base
        qry_codons = "".join(mut_list[codon_start:codon_end])
        aa_start = (codon_start // 3) + 1
        ref_aa = "".join(table.get(ref_codons[i : i + 3], "X") for i in range(0, len(ref_codons), 3))
        qry_aa = "".join(table.get(qry_codons[i : i + 3], "X") for i in range(0, len(qry_codons), 3))

        if "X" in ref_aa or "X" in qry_aa:
            effect, label = "ambiguous", "模糊密码子"
        elif ref_aa == qry_aa:
            effect, label = "synonymous", "同义突变"
        elif "*" in qry_aa and "*" not in ref_aa:
            effect, label = "nonsense", "无义突变（提前终止）"
        elif "*" in ref_aa and "*" not in qry_aa:
            effect, label = "stop_loss", "终止密码子丢失"
        else:
            effect, label = "missense", "错义突变"

        if len(ref_aa) == 1:
            r3 = AA_THREE_LETTER.get(ref_aa, ref_aa)
            q3 = AA_THREE_LETTER.get(qry_aa, qry_aa)
            notation = f"p.{r3}{aa_start}=" if ref_aa == qry_aa else f"p.{r3}{aa_start}{q3}"
        else:
            notation = f"p.{ref_aa}{aa_start}_{aa_start + len(ref_aa) - 1}delins{qry_aa}"

        effects.append(
            {
                "diffId": diff["id"],
                "cdsName": selected["name"],
                "aaPos": aa_start,
                "effect": effect,
                "label": label,
                "notation": notation,
                "refCodon": ref_codons,
                "qryCodon": qry_codons,
                "refAA": ref_aa,
                "qryAA": qry_aa,
            }
        )

    return {
        "geneticCode": genetic_code,
        "geneticCodeName": GENETIC_CODES.get(genetic_code, GENETIC_CODES[1])["name"],
        "cdsList": cds_list_public,
        "selectedCdsIndex": selected["index"],
        "effects": effects,
        "warnings": warnings,
    }


def compare_dna_records(
    ref_parsed: dict,
    qry_parsed: dict,
    ref_meta: dict,
    qry_meta: dict,
    cds_index: int | None = None,
    genetic_code: int = 1,
) -> dict:
    """Compare two parsed SnapGene DNA records (same or different plasmids/versions)."""
    ref_seq = ref_parsed["sequence"].upper()
    qry_seq = qry_parsed["sequence"].upper()
    ref_circ = bool(ref_parsed["circular"])
    qry_circ = bool(qry_parsed["circular"])

    qry_strand, qry_shift, anchor_score = _find_best_alignment_transform(
        ref_seq, qry_seq, ref_circ, qry_circ
    )
    oriented_qry = qry_seq if qry_strand == 1 else reverse_complement(qry_seq)
    aligned_qry = (
        oriented_qry[qry_shift:] + oriented_qry[:qry_shift]
        if (qry_shift and ref_circ and qry_circ)
        else oriented_qry
    )

    ops = _diff_aligned_sequences(ref_seq, aligned_qry)
    dna_diffs: list[dict] = []
    sub_count = ins_count = del_count = 0
    for idx, (tag, r1, r2, q1, q2) in enumerate(ops, 1):
        r_sub = ref_seq[r1:r2]
        q_sub = aligned_qry[q1:q2]
        if tag == "insert":
            kind = "insertion"
            ins_count += 1
            ref_start = r1 if r1 > 0 else 1
            ref_end = min(r1 + 1, len(ref_seq)) if ref_seq else 0
            qry_map = _map_aligned_qry_span_to_original(q1, q2, len(qry_seq), qry_strand, qry_shift, qry_circ)
        elif tag == "delete":
            kind = "deletion"
            del_count += 1
            ref_start = r1 + 1
            ref_end = r2
            qry_map = _map_aligned_qry_span_to_original(q1, q1, len(qry_seq), qry_strand, qry_shift, qry_circ)
        else:
            kind = "substitution"
            sub_count += 1
            ref_start = r1 + 1
            ref_end = r2
            qry_map = _map_aligned_qry_span_to_original(q1, q2, len(qry_seq), qry_strand, qry_shift, qry_circ)

        dna_diffs.append(
            {
                "id": idx,
                "kind": kind,
                "refStart": ref_start,
                "refEnd": ref_end,
                "insertAfterRef": r1 if kind == "insertion" else None,
                "refStrand": 1,
                "qryStart": qry_map["start"],
                "qryEnd": qry_map["end"],
                "qryStrand": qry_map["strand"],
                "qryWrapsOrigin": qry_map["wrapsOrigin"],
                "refLen": len(r_sub),
                "qryLen": len(q_sub),
                "refSeq": r_sub[:200],
                "qrySeq": q_sub[:200],
                "truncated": len(r_sub) > 200 or len(q_sub) > 200,
            }
        )

    feature_diffs = _diff_features(
        ref_parsed.get("features", []),
        qry_parsed.get("features", []),
        len(ref_seq),
        len(qry_seq),
        qry_strand,
        qry_shift,
    )
    primer_diffs = _diff_primers(
        ref_parsed.get("primers", []),
        qry_parsed.get("primers", []),
        len(ref_seq),
        len(qry_seq),
        qry_strand,
        qry_shift,
    )
    cds_analysis = _analyze_cds_effects(
        ref_seq,
        ref_circ,
        ref_parsed.get("features", []),
        dna_diffs,
        cds_index=cds_index,
        genetic_code=genetic_code,
    )

    dna_changed = len(dna_diffs) > 0
    origin_shifted = bool(ref_circ and qry_circ and qry_shift != 0)
    strand_flipped = qry_strand == -1

    signed_shift = (qry_shift - len(qry_seq)) if (origin_shifted and qry_shift > len(qry_seq) // 2) else qry_shift
    shift_desc = f"{signed_shift:+d} bp" if origin_shifted else "0 bp"
    summary_notes: list[str] = []
    if not dna_changed:
        if origin_shifted and strand_flipped:
            summary_notes.append(f"DNA 序列内容未变化（环状起点偏移 {shift_desc} 且反向互补）")
        elif origin_shifted:
            summary_notes.append(f"DNA 序列内容未变化（环状起点偏移 {shift_desc}）")
        elif strand_flipped:
            summary_notes.append("DNA 序列内容未变化（整体反向互补）")
        else:
            summary_notes.append("DNA 序列未变化")
    else:
        if origin_shifted:
            summary_notes.append(f"已先校正环状起点偏移（{shift_desc}）后再比较")
        if strand_flipped:
            summary_notes.append("已先按反向互补对齐后再比较")
    if ref_circ != qry_circ:
        summary_notes.append("注意：两侧拓扑类型不同（一侧为环状，另一侧为线性），未执行环状起点轮换。")

    return {
        "reference": {
            **ref_meta,
            "length": len(ref_seq),
            "circular": ref_circ,
            "sha256": ref_parsed["sha256"],
        },
        "query": {
            **qry_meta,
            "length": len(qry_seq),
            "circular": qry_circ,
            "sha256": qry_parsed["sha256"],
        },
        "alignment": {
            "qryStrand": qry_strand,
            "qryShift": qry_shift,
            "originShifted": origin_shifted,
            "strandFlipped": strand_flipped,
            "anchorScore": anchor_score,
            "topologyMismatch": ref_circ != qry_circ,
        },
        "dnaChanged": dna_changed,
        "summary": {
            "substitutions": sub_count,
            "insertions": ins_count,
            "deletions": del_count,
            "dnaTotal": len(dna_diffs),
            "featuresAdded": sum(1 for d in feature_diffs if d["status"] == "added"),
            "featuresRemoved": sum(1 for d in feature_diffs if d["status"] == "removed"),
            "featuresModified": sum(1 for d in feature_diffs if d["status"] == "modified"),
            "primersAdded": sum(1 for d in primer_diffs if d["status"] == "added"),
            "primersRemoved": sum(1 for d in primer_diffs if d["status"] == "removed"),
            "primersModified": sum(1 for d in primer_diffs if d["status"] == "modified"),
            "notes": summary_notes,
        },
        "dnaDiffs": dna_diffs,
        "featureDiffs": feature_diffs,
        "primerDiffs": primer_diffs,
        "cdsAnalysis": cds_analysis,
    }


def format_diff_csv(diff_result: dict) -> bytes:
    """Export pairwise diff report as UTF-8 with BOM CSV for Excel compatibility."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    ref = diff_result["reference"]
    qry = diff_result["query"]
    writer.writerow(["# Plasmora 差异比较报告"])
    writer.writerow(["参考端", ref.get("name", ""), ref.get("versionLabel", ""), f"{ref.get('length', 0)} bp", ref.get("sha256", "")])
    writer.writerow(["待比较端", qry.get("name", ""), qry.get("versionLabel", ""), f"{qry.get('length', 0)} bp", qry.get("sha256", "")])
    writer.writerow(["DNA 是否变化", "是" if diff_result["dnaChanged"] else "否（DNA 序列未变化）", "; ".join(diff_result["summary"]["notes"])])
    writer.writerow([])
    writer.writerow(["类别", "变化类型", "对象/位点", "参考端坐标(1-based)", "待比较端坐标(1-based)", "方向", "参考内容", "待比较内容", "氨基酸/补充说明"])

    effects_by_id = {e["diffId"]: e for e in diff_result.get("cdsAnalysis", {}).get("effects", [])}
    kind_labels = {"substitution": "替换", "insertion": "插入", "deletion": "缺失"}
    for d in diff_result.get("dnaDiffs", []):
        eff = effects_by_id.get(d["id"])
        eff_text = f"{eff['cdsName']}: {eff['notation']} ({eff['label']})" if eff else ""
        ref_coord = f"{d['refStart']}..{d['refEnd']}"
        qry_coord = f"{d['qryStart']}..{d['qryEnd']}" + (" (跨起点)" if d["qryWrapsOrigin"] else "")
        strand = "+" if d["qryStrand"] == 1 else "-"
        writer.writerow(["DNA", kind_labels.get(d["kind"], d["kind"]), f"#{d['id']}", ref_coord, qry_coord, strand, d["refSeq"], d["qrySeq"], eff_text])

    status_labels = {"added": "新增", "removed": "删除", "modified": "修改"}
    for f in diff_result.get("featureDiffs", []):
        r_seg = ", ".join(f"{s[0]}..{s[1]}" for s in f.get("refSegments", []))
        q_seg = ", ".join(f"{s[0]}..{s[1]}" for s in f.get("qrySegments", []))
        writer.writerow(["Feature", status_labels.get(f["status"], f["status"]), f"{f['name']} ({f['type']})", r_seg, q_seg, "", "", "", "; ".join(f.get("changes", []))])

    for p in diff_result.get("primerDiffs", []):
        writer.writerow(["引物", status_labels.get(p["status"], p["status"]), p["name"], "", "", "", p.get("refSequence", ""), p.get("qrySequence", ""), "; ".join(p.get("changes", []))])

    return buf.getvalue().encode("utf-8-sig")


# ---------------------------------------------------------------------------
# A3: Library DNA, Protein, and Primer Sequence Search
# ---------------------------------------------------------------------------


def clean_search_sequence(raw_query: str, mode: str) -> dict:
    """Strip FASTA headers, whitespace, and coordinate digits; validate characters."""
    lines = [line.strip() for line in str(raw_query or "").splitlines() if not line.strip().startswith(">")]
    joined = "".join(lines)
    # Remove whitespace and coordinate numerals
    cleaned = re.sub(r"[\s0-9\-]+", "", joined).upper()
    if mode in ("dna", "primer"):
        allowed = DNA_IUPAC
        min_len = 4
    elif mode == "protein":
        allowed = PROTEIN_CHARS
        min_len = 2
    else:
        raise ValueError("不支持的序列搜索模式")

    invalid = []
    for idx, ch in enumerate(cleaned, 1):
        if ch not in allowed:
            invalid.append({"char": ch, "position": idx})
    if invalid:
        chars = "".join(dict.fromkeys(item["char"] for item in invalid))
        return {
            "ok": False,
            "code": "INVALID_SEQUENCE_CHARS",
            "cleaned": cleaned,
            "invalidChars": invalid[:20],
            "error": f"序列包含非法字符：{chars}（已自动忽略空白与数字）",
        }
    if len(cleaned) < min_len:
        return {
            "ok": False,
            "code": "SEQUENCE_TOO_SHORT",
            "cleaned": cleaned,
            "invalidChars": [],
            "error": f"请输入至少 {min_len} 个有效{'氨基酸' if mode == 'protein' else '碱基'}字符",
        }
    return {"ok": True, "cleaned": cleaned, "invalidChars": []}


def _iter_dna_matches(template: str, query: str, circular: bool) -> list[int]:
    """Return 0-based start positions in template where query matches (exact or IUPAC)."""
    n = len(template)
    m = len(query)
    if m == 0 or m > n:
        return []
    haystack = template + template[: m - 1] if circular else template
    limit = n if circular else n - m + 1
    if set(query) <= DNA_STRICT:
        starts = []
        pos = haystack.find(query, 0)
        while pos != -1 and pos < limit:
            starts.append(pos)
            pos = haystack.find(query, pos + 1)
        return starts
    pattern = re.compile("(?=(" + "".join(IUPAC_REGEX_MAP[ch] for ch in query) + "))")
    return [match.start() for match in pattern.finditer(haystack) if match.start() < limit]


def search_dna_in_sequence(sequence: str, circular: bool, query: str) -> list[dict]:
    """Search DNA query on both strands, including circular wrap-around."""
    seq = sequence.upper()
    q = query.upper()
    n, m = len(seq), len(q)
    if m == 0 or m > n:
        return []
    hits: list[dict] = []
    # Forward strand (+)
    for s0 in _iter_dna_matches(seq, q, circular):
        start = s0 + 1
        end = ((s0 + m - 1) % n) + 1
        hits.append(
            {
                "strand": 1,
                "start": start,
                "end": end,
                "wrapsOrigin": bool(circular and start > end),
                "matchedLength": m,
            }
        )
    # Reverse strand (-)
    rc_q = reverse_complement(q)
    for s0 in _iter_dna_matches(seq, rc_q, circular):
        start = s0 + 1
        end = ((s0 + m - 1) % n) + 1
        hits.append(
            {
                "strand": -1,
                "start": start,
                "end": end,
                "wrapsOrigin": bool(circular and start > end),
                "matchedLength": m,
            }
        )
    hits.sort(key=lambda h: (h["start"], -h["strand"]))
    return hits


def search_protein_in_parsed(
    parsed: dict,
    query_aa: str,
    include_six_frame: bool = False,
    genetic_code: int = 1,
) -> list[dict]:
    """Search protein query across annotated CDS translations and optional 6-frame translations."""
    seq = parsed["sequence"].upper()
    circular = bool(parsed["circular"])
    n = len(seq)
    q = query_aa.upper()
    if not q or n < len(q) * 3:
        return []

    hits: list[dict] = []

    # 1. Annotated CDS features
    for idx, feat in enumerate(parsed.get("features", [])):
        if (feat.get("type") or "").upper() != "CDS" or not feat.get("segments"):
            continue
        positions = extract_segment_positions(feat["segments"], n, circular)
        if len(positions) < len(q) * 3:
            continue
        reverse = int(feat.get("direction", 1) or 1) == 2
        ordered = list(reversed(positions)) if reverse else positions
        cds_dna = "".join(reverse_complement(seq[p]) if reverse else seq[p] for p in ordered)
        protein = translate_dna(cds_dna, genetic_code)
        pos = protein.find(q, 0)
        while pos != -1:
            dna_slice_start = pos * 3
            dna_slice_end = (pos + len(q)) * 3 - 1
            if dna_slice_end < len(ordered):
                p_first = ordered[dna_slice_start] + 1
                p_last = ordered[dna_slice_end] + 1
                start, end = (p_last, p_first) if reverse else (p_first, p_last)
                hits.append(
                    {
                        "source": "annotated_cds",
                        "sourceLabel": f"已注释 CDS · {feat.get('name') or f'CDS #{idx + 1}'}",
                        "cdsName": feat.get("name") or f"CDS #{idx + 1}",
                        "featureIndex": idx,
                        "strand": -1 if reverse else 1,
                        "frame": "-1 (CDS)" if reverse else "+1 (CDS)",
                        "start": start,
                        "end": end,
                        "wrapsOrigin": bool(circular and start > end),
                        "aaStart": pos + 1,
                        "aaEnd": pos + len(q),
                    }
                )
            pos = protein.find(q, pos + 1)

    # 2. Optional 6-frame translation
    if include_six_frame:
        q_bp = len(q) * 3
        rc_seq = reverse_complement(seq)
        for strand, base_seq in ((1, seq), (-1, rc_seq)):
            # Extend circular sequence by query length so codons spanning origin are found once
            extended = base_seq + base_seq[: q_bp + 2] if circular else base_seq
            for frame_off in range(3):
                translated = translate_dna(extended[frame_off:], genetic_code)
                pos = translated.find(q, 0)
                while pos != -1:
                    s0 = frame_off + pos * 3
                    if s0 < n:
                        e0 = (s0 + q_bp - 1) % n if circular else (s0 + q_bp - 1)
                        if e0 < n:
                            if strand == 1:
                                start, end = s0 + 1, e0 + 1
                            else:
                                start = n - e0
                                end = n - s0
                            hits.append(
                                {
                                    "source": "six_frame",
                                    "sourceLabel": f"六框翻译 ({'+' if strand == 1 else '-'}{frame_off + 1})",
                                    "cdsName": None,
                                    "featureIndex": None,
                                    "strand": strand,
                                    "frame": f"{'+' if strand == 1 else '-'}{frame_off + 1}",
                                    "start": start,
                                    "end": end,
                                    "wrapsOrigin": bool(circular and start > end),
                                    "aaStart": pos + 1,
                                    "aaEnd": pos + len(q),
                                }
                            )
                    pos = translated.find(q, pos + 1)

    return hits


def search_primer_in_parsed(parsed: dict, query_primer: str) -> dict:
    """Separately search saved primers and template binding sites."""
    q = query_primer.upper()
    saved_hits: list[dict] = []
    for idx, primer in enumerate(parsed.get("primers", [])):
        p_seq = (primer.get("sequence") or "").upper()
        if not p_seq:
            continue
        match_kind = None
        if p_seq == q:
            match_kind = "exact"
        elif q in p_seq:
            match_kind = "subsequence"
        elif p_seq in q:
            match_kind = "contains_saved"
        if match_kind:
            saved_hits.append(
                {
                    "primerIndex": idx,
                    "primerName": primer.get("name") or "未命名引物",
                    "sequence": primer.get("sequence", ""),
                    "length": primer.get("length", len(p_seq)),
                    "matchKind": match_kind,
                    "bindingSites": primer.get("bindingSites", []),
                }
            )
    template_hits = search_dna_in_sequence(parsed["sequence"], bool(parsed["circular"]), q)
    return {"savedPrimers": saved_hits, "templateMatches": template_hits}

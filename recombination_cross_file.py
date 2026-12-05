"""Build per-file pairing catalogs without mixing coordinates across DNA files."""
from __future__ import annotations

import copy
import hashlib
from collections import Counter

from recombination_core import (BindingSite, Primer, PrimerPair, automatic_pairings,
                                cross_file_name_match, parse_primer_name)

_COMPLEMENT = str.maketrans('ACGTRYMKSWBDHVN', 'TGCAYRKMSWVHDBN')


def rebase_primer(primer, source, destination):
    """Transfer only a bound sequence that is present in the destination DNA.

    SnapGene coordinates are local to each file. Identical sequence/topology
    permits direct reuse; otherwise locate the exact bound template span on
    the destination, including circular origin crossings or reverse orientation.
    More than one equally credible hit remains ambiguous in Primer.best_site.
    """
    if source.sequence == destination.sequence and source.circular == destination.circular:
        return copy.deepcopy(primer)
    sequence = destination.sequence
    n = len(sequence)
    sites = {}
    for site in primer.candidate_sites():
        if not source.sequence or not sequence or not 0 <= site.start < len(source.sequence) or not 0 <= site.end < len(source.sequence):
            continue
        if site.end < site.start and not source.circular:
            continue
        motif = (source.sequence[site.start:] + source.sequence[:site.end + 1]
                 if site.end < site.start else source.sequence[site.start:site.end + 1])
        if not motif or len(motif) > n or any(base not in 'ACGT' for base in motif):
            continue
        haystack = sequence + sequence[:len(motif) - 1] if destination.circular else sequence
        for needle, strand in ((motif, site.strand), (motif.translate(_COMPLEMENT)[::-1], 1 - site.strand)):
            offset = 0
            # Two equal matches suffice to reject an ambiguous binding site;
            # do not enumerate repetitive megabase sequences without a bound.
            for _ in range(2):
                start = haystack.find(needle, offset)
                if start < 0 or start >= n:
                    break
                end = (start + len(needle) - 1) % n
                mapped = BindingSite(strand, start, end, site.melting_temperature, site.annealed_bases, site.simplified)
                key = (strand, start, end)
                if key not in sites or sites[key].melting_temperature < mapped.melting_temperature:
                    sites[key] = mapped
                offset = start + 1
    return Primer(primer.name, primer.sequence, list(sites.values()))


def pair_identifier(refs, local_count, forward, reverse):
    if forward < local_count and reverse < local_count:
        return f'p{forward}-p{reverse}'
    value = repr((refs[forward], refs[reverse])).encode('utf-8')
    return 'x' + hashlib.sha256(value).hexdigest()


def pairing_catalog(group_id, groups):
    """Return primers, stable references, provenance and auto pairing choices."""
    group = groups[group_id]
    local = group['local_parsed']
    primers = list(local.primers)
    count = len(primers)
    refs = [(group_id, i) for i in range(count)]
    origins = [dict(group=group_id, index=i, file=group['name'], external=False) for i in range(count)]
    def signature(primer):
        return (primer.name,primer.sequence.upper(),tuple(sorted(
            (s.strand,s.start,s.end,s.melting_temperature,len(s.annealed_bases))
            for s in primer.candidate_sites())))
    equivalents = {signature(p) for p in primers}
    authoritative = {(p.name,p.sequence.upper()) for p in primers if p.candidate_sites()}
    for source_id, source_group in groups.items():
        source = source_group.get('local_parsed')
        if source_id == group_id or source is None:
            continue
        for index, primer in enumerate(source.primers):
            identity = (primer.name, primer.sequence.upper())
            if identity in authoritative or not any(cross_file_name_match(p.name, primer.name) for p in local.primers):
                continue
            mapped = rebase_primer(primer, source, local)
            if signature(mapped) in equivalents:
                continue
            equivalents.add(signature(mapped))
            primers.append(mapped)
            refs.append((source_id, index))
            origins.append(dict(group=source_id, index=index, file=source_group['name'], external=True))
    pairs = automatic_pairings(local.primers)
    for foreign in range(count, len(primers)):
        for own in range(count):
            if cross_file_name_match(primers[own].name, primers[foreign].name):
                info = parse_primer_name(primers[own].name)
                f, r = (own, foreign) if info.direction == 'f' else (foreign, own)
                pairs.append(PrimerPair(f, r, identifier=pair_identifier(refs, count, f, r)))
                if len(pairs) > 2000:
                    raise ValueError(f'{group["name"]}：跨文件候选超过 2000 对，请减少本批文件')
    def family(pair):
        info = parse_primer_name(primers[pair.forward].name)
        return info.first, info.last, info.template, info.scheme, info.rough_length_bp, info.annealing_c
    alternatives = Counter(family(pair) for pair in pairs)
    for pair in pairs:
        pair.included = None if alternatives[family(pair)] > 1 else True
    return primers, refs, origins, pairs

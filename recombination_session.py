"""Pairing session based on 重组体系计算 v1.2.1 (2026-10-21).

Plasmora extends versioned pairing across batch files using stable origins.
Plasmora's library adapter lives in recombination.py.
"""
from __future__ import annotations
import base64
import hashlib
import math
import tempfile
import threading
from dataclasses import asdict, replace
from pathlib import Path
from recombination_core import (PrimerPair, parse_dna_file, parse_primer_name, automatic_pairings, infer_template_name,
                                evaluate_pairings, summarize_groups, export_csv, validate_concentration, cross_file_name_match)
from recombination_cross_file import pairing_catalog, pair_identifier

class CalculatorSession:
    def __init__(self):
        self.groups = {}
        self.lock = threading.RLock()
    @property
    def products(self):
        return [p for group in self.groups.values() for p in group['products']]
    def state(self):
        result = []
        for key, group in self.groups.items():
            products = []
            for p in group['products']:
                item = asdict(p)
                item.update(target_mass_ng=p.target_mass_ng, volume_ul=p.volume_ul, display_name=p.display_name)
                products.append(item)
            summary = summarize_groups(group['products'])
            parsed = group.get('parsed')
            primer_items, pair_items = [], []
            if parsed:
                product_by_pair = {p.pairing_id:p for p in parsed.products}
                for index, primer in enumerate(parsed.primers):
                    info = parse_primer_name(primer.name)
                    primer_items.append(dict(id=index, name=primer.name or '(未命名)', sequence_length=len(primer.sequence),
                        strands=sorted({s.strand for s in primer.candidate_sites()}), naming=asdict(info) if info else None))
                for pair in parsed.pairings:
                    p = product_by_pair.get(pair.key)
                    pair_items.append(dict(id=pair.key, **asdict(pair), label=p.display_name if p else (pair.name or pair.key),
                        template_name=infer_template_name(parsed.primers[pair.forward],parsed.primers[pair.reverse],parsed.primers) or '未识别',
                        length_bp=p.length_bp if p else None, error=parsed.pairing_errors.get(pair.key, '')))
            result.append(dict(id=key, name=group['name'], warnings=group['warnings'], products=products,
                summary=asdict(summary[0]) if summary else None, primers=primer_items, pairings=pair_items,
                unpaired=parsed.unpaired if parsed else [], ignored=parsed.ignored if parsed else [],
                needs_pairing=bool(parsed and (parsed.unpaired or any(pair.included is None or (pair.included and pair.key in parsed.pairing_errors) for pair in parsed.pairings)))))
            result[-1]['revision'] = group.get('revision', 0)
            origins = group.get('primer_origins', [])
            for index, item in enumerate(primer_items):
                item['origin'] = origins[index] if index < len(origins) else dict(file=group['name'], external=False)
            for item in pair_items:
                item['forward_source'] = primer_items[item['forward']]['origin']['file']
                item['reverse_source'] = primer_items[item['reverse']]['origin']['file']
                item['cross_file'] = any(primer_items[i]['origin']['external'] for i in (item['forward'], item['reverse']))
            pair_metadata = {item['id']:item for item in pair_items}
            for item in products:
                item['cross_file'] = pair_metadata.get(item['pairing_id'],{}).get('cross_file',False)
        return {'groups':result}

    def refresh_cross_file_pairings(self, groups=None, reset_groups=()):
        """Rebuild catalogs transactionally; stable origin IDs retain concentrations."""
        staged = {key:dict(group) for key, group in (self.groups if groups is None else groups).items()}
        for group in staged.values():
            if group.get('parsed') is not None:
                group.setdefault('local_parsed', group['parsed'])
        changed = []
        for key, group in staged.items():
            local = group.get('local_parsed')
            if local is None:
                continue
            primers, refs, origins, automatic = pairing_catalog(key, staged)
            original = group['parsed']
            old_refs = group.get('primer_refs', [(key,i) for i in range(len(local.primers))])
            lookup = {ref:i for i, ref in enumerate(refs)}
            old_automatic = group.get('auto_pair_keys', {pair.key for pair in original.pairings})
            old_selections = {pair.key:pair.included for pair in original.pairings}
            resetting = key in reset_groups
            ignored = [] if resetting else [lookup[old_refs[i]] for i in original.ignored if old_refs[i] in lookup]
            pairs, used = [], set()
            if group.get('pairing_edited') and not resetting:
                for pair in original.pairings:
                    f, r = (lookup.get(old_refs[i]) for i in (pair.forward, pair.reverse))
                    if f is None or r is None:
                        continue
                    identifier = pair_identifier(refs, len(local.primers), f, r)
                    pairs.append(replace(pair, forward=f, reverse=r, identifier=identifier))
                    used.add(frozenset((f,r)))
            for pair in automatic:
                if pair.forward in ignored or pair.reverse in ignored:
                    continue
                if frozenset((pair.forward,pair.reverse)) in used:
                    continue
                if group.get('pairing_edited') and not resetting and pair.key in old_automatic:
                    continue
                if not resetting and pair.key in old_selections:
                    pair.included = old_selections[pair.key]
                pairs.append(pair)
            if len(pairs) > 2000:
                raise ValueError(f'{group["name"]}：配对超过 2000 对，请减少本批文件或配对')
            used = {i for pair in pairs for i in (pair.forward,pair.reverse)}
            # Unused foreign catalog entries are optional references. Only
            # original file primers require a pair or an explicit ignore.
            ignored = sorted(set(ignored) | (set(range(len(local.primers),len(primers))) - used))
            parsed = evaluate_pairings(key,group['name'],local.sequence_length,local.circular,primers,pairs,ignored)
            parsed.sequence = local.sequence
            previous = {p.pairing_id:p.concentration for p in group['products']}
            pairs_by_id = {pair.key:pair for pair in pairs}
            for p in parsed.products:
                p.concentration = previous.get(p.pairing_id)
                pair = pairs_by_id[p.pairing_id]
                if pair.forward >= len(local.primers) or pair.reverse >= len(local.primers):
                    p.note += f'；跨文件配对：F 来源 {origins[pair.forward]["file"]}；R 来源 {origins[pair.reverse]["file"]}；结合位置以当前文件为准'
            signature = (tuple(refs), tuple((pair.key, pair.mode) for pair in automatic))
            if resetting or signature != group.get('catalog_signature'):
                group['revision'] = group.get('revision',0)+1
                changed.append(key)
            group.update(parsed=parsed,products=parsed.products,warnings=parsed.warnings,
                         primer_refs=refs,primer_origins=origins,catalog_signature=signature,
                         auto_pair_keys={pair.key for pair in automatic})
            if resetting:
                group['pairing_edited'] = False
                group.pop('vector',None)
            chosen = group.get('vector')
            active = [p for p in parsed.products if p.included and not p.selection_required]
            vector = next((p for p in active if p.pairing_id == chosen),None)
            if vector is not None and vector.length_bp == max(p.length_bp for p in active):
                for p in active:
                    p.role = '载体' if p is vector else '插入片段'
                    p.role_confirmation_required = False
                group['warnings'] = [w for w in group['warnings'] if '并列最长' not in w]
            elif chosen:
                group.pop('vector',None)
        self.groups = staged
        return changed
    def import_files(self, files):
        if not isinstance(files,list) or len(files) > 100:
            raise ValueError('每批最多导入 100 个文件')
        decoded=[]
        for item in files:
            if not isinstance(item, dict) or not isinstance(item.get('name'), str) or not isinstance(item.get('data'), str):
                raise ValueError('导入文件信息无效')
            name = str(item['name']).replace('\\','/').split('/')[-1]
            if not name.lower().endswith('.dna'):
                raise ValueError('请选择 .dna 文件')
            raw = base64.b64decode(item['data'], validate=True)
            decoded.append((name,raw))
        imported=[]
        staged = dict(self.groups)
        for name,raw in decoded:
            key = hashlib.sha256(name.encode('utf-8')+b'\0'+raw).hexdigest()
            # Re-import of an identical file retains entered concentrations.
            if key in staged:
                imported.append(key)
                continue
            group_name = name[:-4]
            try:
                with tempfile.TemporaryDirectory(prefix='assembly-') as tmp:
                    source = Path(tmp)/name
                    source.write_bytes(raw)
                    parsed = parse_dna_file(source)
                for p in parsed.products:
                    p.source_path = key
                staged[key] = dict(name=group_name,products=parsed.products,warnings=parsed.warnings,parsed=parsed)
            except ValueError as exc:
                staged[key] = dict(name=group_name,products=[],warnings=[str(exc)])
            imported.append(key)
        changed = self.refresh_cross_file_pairings(staged)
        return {**self.state(),'imported':list(dict.fromkeys(imported+changed))}
    def concentrations(self, entries):
        if not isinstance(entries, list):
            raise ValueError('浓度列表无效')
        lookup = {(p.source_path,identifier):p for p in self.products for identifier in (p.pairing_id, p.pair_id)}
        pending = {}
        for entry in entries:
            key=(entry['group'],entry['pair'])
            if key not in lookup:
                raise ValueError('产物已发生变化，请重新打开浓度窗口')
            product = lookup[key]
            if not product.included or product.selection_required:
                raise ValueError('请先选择要计入配方的产物，再填写浓度')
            if product.key in pending:
                raise ValueError('同一产物的浓度不能重复提交')
            value=validate_concentration(str(entry['value']))
            volume=product.target_mass_ng/value
            if not math.isfinite(volume * max(2,len(lookup)*2)):
                raise ValueError('浓度过小，计算结果超出范围')
            pending[product.key]=(product,value)
        for product,value in pending.values():
            product.concentration=value
        return self.state()
    def vector(self, group, pair):
        products=self.groups[group]['products']
        active = [p for p in products if p.included and not p.selection_required]
        selected=next((p for p in active if pair in (p.pair_id,p.pairing_id)),None)
        if selected is None or selected.length_bp != max(p.length_bp for p in active):
            raise ValueError('请选择该组最长的产物')
        for p in active:
            p.role='载体' if p is selected else '插入片段'
            p.role_confirmation_required=False
        self.groups[group]['vector'] = selected.pairing_id
        self.groups[group]['warnings'] = [w for w in self.groups[group]['warnings'] if '并列最长' not in w]
        return self.state()

    def update_pairings(self, group_id, rows, ignored, revision=None):
        group = self.groups[group_id]
        original = group.get('parsed')
        if original is None:
            raise ValueError('此文件未能读取引物，请重新导入有效的 .dna 文件')
        if revision is not None and revision != group.get('revision',0):
            raise ValueError('批次文件已变化，请重新打开配对窗口')
        if not isinstance(rows, list) or len(rows) > 2000 or not isinstance(ignored, list):
            raise ValueError('配对列表无效（每组最多 2000 对）')
        if any(not isinstance(row, dict) for row in rows):
            raise ValueError('配对信息无效')
        pairs = []
        for row in rows:
            mode = row.get('mode', 'manual')
            name = row.get('name', '')
            if not isinstance(name, str) or any(ch in name for ch in '\r\n\0'):
                raise ValueError('引物组名称须为单行文字')
            pairs.append(PrimerPair(row['forward'], row['reverse'], row.get('included', True),
                                    mode, name=name.strip() if mode == 'manual' else ''))
        refs = group.get('primer_refs',[(group_id,i) for i in range(len(original.primers))])
        local_count = len(group.get('local_parsed',original).primers)
        for pair in pairs:
            if any(type(i) is not int or not 0 <= i < len(refs) for i in (pair.forward,pair.reverse)):
                raise ValueError('配对引用了不存在的引物')
            if pair.forward >= local_count or pair.reverse >= local_count:
                if (pair.forward >= local_count and pair.reverse >= local_count) or not cross_file_name_match(original.primers[pair.forward].name,original.primers[pair.reverse].name):
                    raise ValueError('跨文件配对需至少一条本文件引物，且带 v 的组合须编号、模板、日期一致及 F/R 互补')
            pair.identifier = pair_identifier(refs,local_count,pair.forward,pair.reverse)
        parsed = evaluate_pairings(group_id, group['name'], original.sequence_length, original.circular, original.primers, pairs, ignored)
        parsed.sequence = original.sequence
        previous = {p.pairing_id:p.concentration for p in group['products']}
        for p in parsed.products:
            p.concentration = previous.get(p.pairing_id)
        group.update(products=parsed.products,warnings=parsed.warnings,parsed=parsed)
        group['revision'] = group.get('revision', 0) + 1
        group['pairing_edited'] = True
        origins = group.get('primer_origins',[])
        pairs_by_id = {pair.key:pair for pair in pairs}
        for p in parsed.products:
            pair = pairs_by_id[p.pairing_id]
            if origins and (pair.forward >= local_count or pair.reverse >= local_count):
                p.note += f'；跨文件配对：F 来源 {origins[pair.forward]["file"]}；R 来源 {origins[pair.reverse]["file"]}；结合位置以当前文件为准'
        chosen = group.get('vector')
        if chosen and any(p.pairing_id == chosen and p.included and not p.selection_required and p.role_confirmation_required for p in parsed.products):
            try:
                self.vector(group_id, chosen)
            except ValueError:
                group.pop('vector', None)
        return self.state()

    def reset_pairings(self, group_id):
        parsed = self.groups[group_id].get('parsed')
        if parsed is None:
            raise ValueError('此文件没有可读取的引物')
        self.refresh_cross_file_pairings(reset_groups=(group_id,))
        return self.state()

    def remove_group(self, group_id):
        self.refresh_cross_file_pairings({key:group for key,group in self.groups.items() if key != group_id})
        return self.state()
    def export(self):
        if not self.groups or any(not group['products'] or summarize_groups(group['products'])[0].dna_volume_ul is None for group in self.groups.values()):
            raise ValueError('有文件的配对、版本选择、载体或浓度尚未完成，请修正或移除后再导出')
        with tempfile.TemporaryDirectory(prefix='assembly-export-') as tmp:
            target=Path(tmp)/'result.csv'
            export_csv(target,self.products)
            return target.read_bytes()

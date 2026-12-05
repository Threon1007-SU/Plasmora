"""Local SnapGene parsing and auditable recombination calculations (stdlib only)."""
from __future__ import annotations
import csv
import math
import re
import struct
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Optional
from xml.etree import ElementTree as ET

PAIR_NAME_RE = re.compile(r"^(?P<first>\d+)(?P<direction>[fr])(?P<rough>\d+)-(?P<template>.+)-(?P<tm>\d+(?:\.\d+)?)-(?P<last>\d+)$", re.I)
LEGACY_NAME_RE = re.compile(r"^(?P<first>\d+)(?:v(?P<version>\d+))?-(?P<template>.+)-(?P<direction>[fr])-(?P<last>\d+)$", re.I)

class DnaParseError(ValueError):
    pass

@dataclass(frozen=True)
class PrimerName:
    first: str
    last: str
    direction: str
    template: str
    rough_length_bp: Optional[int] = None
    annealing_c: Optional[float] = None
    version: Optional[int] = None
    scheme: str = 'compact'


@lru_cache(maxsize=8192)
def parse_primer_name(name: str) -> Optional[PrimerName]:
    match = PAIR_NAME_RE.fullmatch(name.strip())
    if match:
        try:
            rough, tm = int(match['rough']) * 100, float(match['tm'])
        except ValueError:
            return None
        if not math.isfinite(tm):
            return None
        return PrimerName(match['first'], match['last'], match['direction'].lower(), match['template'], rough, tm)
    match = LEGACY_NAME_RE.fullmatch(name.strip())
    if match:
        try:
            version = int(match['version']) if match['version'] is not None else None
        except ValueError:
            return None
        return PrimerName(match['first'], match['last'], match['direction'].lower(), match['template'], version=version, scheme='legacy')
    return None

@dataclass
class BindingSite:
    strand: int
    start: int
    end: int
    melting_temperature: float
    annealed_bases: str
    simplified: bool

@dataclass
class Primer:
    name: str
    sequence: str
    sites: list[BindingSite] = field(default_factory=list)

    def candidate_sites(self):
        unique = {}
        for site in self.sites:
            key = (site.strand, site.start, site.end)
            if key not in unique or (unique[key].simplified and not site.simplified):
                unique[key] = site
        return list(unique.values())

    def best_site(self):
        sites = self.candidate_sites()
        if not sites:
            return None
        sites.sort(key=lambda s: (s.melting_temperature, len(s.annealed_bases)), reverse=True)
        if len(sites) > 1 and (sites[0].melting_temperature, len(sites[0].annealed_bases)) == (sites[1].melting_temperature, len(sites[1].annealed_bases)):
            raise DnaParseError(f'引物 {self.name} 存在同等可信的多个结合位置，请在 SnapGene 中确认后重新导入')
        return sites[0]

@dataclass
class Product:
    source_path: str
    group_name: str
    pair_id: str
    forward_primer: str
    reverse_primer: str
    length_bp: int
    role: str = '插入片段'
    concentration: Optional[float] = None
    note: str = ''
    template_name: str = ''
    annealing_c: Optional[float] = None
    rough_length_bp: Optional[int] = None
    calculation_blocked: bool = False
    role_confirmation_required: bool = False
    pairing_id: str = ''
    included: bool = True
    selection_required: bool = False
    pairing_mode: str = 'auto'
    custom_name: str = ''

    @property
    def display_name(self):
        return self.custom_name or self.pair_id

    @property
    def primer_names(self):
        return f'{self.forward_primer} / {self.reverse_primer}'
    @property
    def mass_factor(self):
        return 0.01 if self.role == '载体' else 0.03
    @property
    def target_mass_ng(self):
        return self.length_bp * self.mass_factor
    @property
    def volume_ul(self):
        if not self.included or self.selection_required or self.calculation_blocked or self.role_confirmation_required or self.concentration is None or not math.isfinite(self.concentration) or self.concentration <= 0:
            return None
        value = self.target_mass_ng / self.concentration
        return value if math.isfinite(value) else None
    @property
    def key(self):
        return (self.source_path, self.pair_id)

@dataclass
class PrimerPair:
    forward: int
    reverse: int
    included: Optional[bool] = True
    mode: str = 'auto'
    identifier: str = ''
    name: str = ''

    @property
    def key(self):
        return self.identifier or f'p{self.forward}-p{self.reverse}'


@dataclass
class ParseResult:
    products: list[Product]
    warnings: list[str]
    primers: list[Primer] = field(default_factory=list)
    pairings: list[PrimerPair] = field(default_factory=list)
    unpaired: list[int] = field(default_factory=list)
    ignored: list[int] = field(default_factory=list)
    pairing_errors: dict[str, str] = field(default_factory=dict)
    sequence_length: int = 0
    circular: bool = False
    sequence: str = ''

@dataclass
class GroupSummary:
    group_name: str
    product_count: int
    dna_volume_ul: Optional[float]
    enzyme_2x_volume_ul: Optional[float]
    final_volume_ul: Optional[float]
    source_path: str = ''


def validate_concentration(text):
    try:
        value = float(text.strip())
    except (ValueError, AttributeError):
        raise ValueError('请输入大于 0 的有限数值')
    if not math.isfinite(value) or value <= 0:
        raise ValueError('请输入大于 0 的有限数值')
    return value


def _iter_packets(data):
    offset = 0
    while offset < len(data):
        if offset + 5 > len(data):
            raise DnaParseError('文件末尾的数据包头不完整')
        packet_type = data[offset]
        length = struct.unpack('>I', data[offset + 1:offset + 5])[0]
        start, end = offset + 5, offset + 5 + length
        if end > len(data):
            raise DnaParseError('文件中的数据包长度超出文件末尾')
        yield packet_type, data[start:end]
        offset = end


def _parse_location(value):
    try:
        start, end = map(int, value.split('-'))
        if min(start, end) < 0:
            raise ValueError
        return start, end
    except (AttributeError, TypeError, ValueError):
        raise DnaParseError(f'无法识别引物结合位置：{value!r}')


def _parse_primers(xml_data):
    try:
        root = ET.fromstring(xml_data)
        params = root.find('HybridizationParams')
        min_tm = float(params.get('minMeltingTemperature', '0')) if params is not None else 0
        min_len = int(params.get('minContinuousMatchLen', '0')) if params is not None else 0
        primers = []
        for element in root.findall('.//Primer'):
            primer = Primer((element.get('name') or '').strip(), re.sub(r'\s+', '', element.get('sequence') or ''))
            for node in element.findall('./BindingSite'):
                if not node.get('location'):
                    continue
                start, end = _parse_location(node.get('location'))
                strand = int(node.get('boundStrand', '-1'))
                tm = float(node.get('meltingTemperature', '0'))
                annealed = re.sub(r'\s+', '', node.get('annealedBases') or '')
                if strand not in (0, 1) or not math.isfinite(tm) or tm < min_tm or len(annealed) < min_len:
                    continue
                primer.sites.append(BindingSite(strand, start, end, tm, annealed, node.get('simplified') == '1'))
            primers.append(primer)
        return primers
    except (ET.ParseError, UnicodeDecodeError, ValueError) as exc:
        raise DnaParseError(f'引物信息无法读取：{exc}') from exc


def read_snapgene(path, *, include_sequence=False):
    try:
        packets = list(_iter_packets(Path(path).read_bytes()))
    except OSError as exc:
        raise DnaParseError(f'无法读取文件：{exc}') from exc
    if not packets or packets[0][0] != 9 or len(packets[0][1]) != 14 or packets[0][1][:8] != b'SnapGene':
        raise DnaParseError('不是有效的 SnapGene .dna 文件')
    length, circular, primer_xml, sequence = None, False, None, ''
    for kind, payload in packets:
        if kind == 0:
            if length is not None or len(payload) < 2:
                raise DnaParseError('DNA 序列数据包缺失内容或重复')
            circular, length = bool(payload[0] & 1), len(payload) - 1
            if include_sequence:
                try:
                    sequence = payload[1:].decode('ascii').upper()
                except UnicodeDecodeError as exc:
                    raise DnaParseError('DNA 序列包含无法识别的字符') from exc
        elif kind == 5:
            if primer_xml is not None:
                raise DnaParseError('文件中存在重复的引物数据包')
            primer_xml = payload
    if length is None or primer_xml is None:
        raise DnaParseError('文件中没有 DNA 序列或引物信息')
    return (sequence if include_sequence else length), circular, _parse_primers(primer_xml)


def _amplicon_length(sequence_length, circular, forward, forward_site, reverse, reverse_site):
    # Primer packet coordinates are zero-based and inclusive.
    def span(site):
        if min(site.start, site.end) < 0 or max(site.start, site.end) >= sequence_length:
            raise DnaParseError('引物结合位置超出序列范围')
        if not circular and site.end < site.start:
            raise DnaParseError('线性序列上存在跨起点结合位置')
        return (site.end - site.start) % sequence_length + 1
    f_span, r_span = span(forward_site), span(reverse_site)
    if not forward.sequence or not reverse.sequence:
        raise DnaParseError('缺少完整引物序列，无法确认扩增长度')
    if circular:
        template_span = (reverse_site.end - forward_site.start) % sequence_length + 1
    else:
        template_span = reverse_site.end - forward_site.start + 1
    if template_span < max(f_span, r_span):
        raise DnaParseError('正反向引物位置无法形成有效扩增区间')
    # Replace the two bound template spans with full primer lengths. This
    # includes tails and accounts for primer indels without counting internal
    # mismatches as extra 5-prime bases.
    length = template_span - f_span - r_span + len(forward.sequence) + len(reverse.sequence)
    if length <= 0:
        raise DnaParseError('计算得到的 PCR 产物长度无效')
    return length


def _name_family(info):
    return (info.first, info.last, info.template, info.scheme, info.rough_length_bp, info.annealing_c)


def cross_file_name_match(first, second):
    """Only v-name pairs may cross files; v numbers do not constrain a match."""
    a, b = parse_primer_name(first), parse_primer_name(second)
    return bool(a and b and a.scheme == b.scheme == 'legacy'
                and (a.version is not None or b.version is not None)
                and (a.first, a.template, a.last) == (b.first, b.template, b.last)
                and a.direction != b.direction)


def infer_template_name(forward, reverse, primers):
    """Extract from supported names, then match known file-local template tokens."""
    infos = [parse_primer_name(p.name) for p in (forward, reverse)]
    named = {info.template for info in infos if info}
    if len(named) > 1:
        return ''
    known = {info.template for p in primers if (info := parse_primer_name(p.name))}
    hits = []
    for primer, info in zip((forward, reverse), infos):
        hits.append({info.template} if info else {name for name in known if re.search(r'(?<![^\W_])' + re.escape(name) + r'(?![^\W_])', primer.name)})
    common = hits[0] & hits[1]
    if len(common) == 1:
        return next(iter(common))
    if len(named) == 1 and not any(hit - named for hit in hits):
        return next(iter(named))
    return ''


def automatic_pairings(primers):
    """Version numbers label alternatives; they never constrain a match."""
    families = {}
    for index, primer in enumerate(primers):
        info = parse_primer_name(primer.name)
        if info:
            families.setdefault(_name_family(info), []).append((index, info))
    pairings = []
    def number_key(value):
        digits = value.lstrip('0') or '0'
        return len(digits), digits, value
    for family, members in sorted(families.items(), key=lambda x: (number_key(x[0][0]), number_key(x[0][1]), str(x[0]))):
        slots = {}
        for index, info in members:
            slots.setdefault((info.direction, info.version), []).append(index)
        # Duplicate names/versions are ambiguous. Leave those primers available
        # for explicit manual pairing instead of picking one by import order.
        forward = [values[0] for (direction, _), values in slots.items() if direction == 'f' and len(values) == 1]
        reverse = [values[0] for (direction, _), values in slots.items() if direction == 'r' and len(values) == 1]
        if len(pairings) + len(forward) * len(reverse) > 2000:
            continue  # Excessive alternatives stay available for manual selection.
        alternatives = len(forward) * len(reverse) > 1
        for f in forward:
            for r in reverse:
                pairings.append(PrimerPair(f, r, None if alternatives else True))
    return pairings


def evaluate_pairings(source, group, length, circular, primers, pairings, ignored=()):
    """Evaluate a file-local pairing plan without altering the original DNA file."""
    ignored = set(ignored)
    if any(type(i) is not int or not 0 <= i < len(primers) for i in ignored):
        raise ValueError('忽略列表含无效引物')
    used, keys = set(), set()
    for pair in pairings:
        if any(type(i) is not int or not 0 <= i < len(primers) for i in (pair.forward, pair.reverse)):
            raise ValueError('配对引用了不存在的引物')
        if pair.forward == pair.reverse:
            raise ValueError('一条引物不能与自己配对')
        if pair.included is not None and type(pair.included) is not bool:
            raise ValueError('请选择是否将产物计入配方')
        if pair.mode not in ('auto', 'manual'):
            raise ValueError('配对信息无效')
        unordered = tuple(sorted((pair.forward, pair.reverse)))
        if unordered in keys:
            raise ValueError('同一对引物不能重复添加（包括交换正反向）')
        keys.add(unordered)
        used.update((pair.forward, pair.reverse))
    if used & ignored:
        raise ValueError('参与配对的引物不能同时标记为忽略')
    unpaired = sorted(set(range(len(primers))) - used - ignored)
    warnings, products, errors, labels = [], [], {}, {}
    for index in unpaired:
        warnings.append(f'{group}：{primers[index].name or "(未命名)"} 待手动配对，或明确标记为忽略')
    if any(pair.included is None for pair in pairings):
        warnings.append(f'{group}：有多个版本组合，请在「引物配对 / 版本选择」中选择要计入配方的产物，可多选')
    for index, pair in enumerate(pairings):
        named_f, named_r = primers[pair.forward], primers[pair.reverse]
        f_info, r_info = parse_primer_name(named_f.name), parse_primer_name(named_r.name)
        same_family = f_info and r_info and _name_family(f_info) == _name_family(r_info)
        if same_family:
            label = f'{f_info.first}-{f_info.last}'
            if f_info.version is not None or r_info.version is not None:
                fv = '基础' if f_info.version is None else f'v{f_info.version}'
                rv = '基础' if r_info.version is None else f'v{r_info.version}'
                label += f' [f:{fv} / r:{rv}]'
        else:
            label = f'手动-{index + 1}'
        # Template-specific families can share a numeric prefix and date.
        # The stable pairing_id remains the identity even if labels change.
        if label in labels:
            label += f' [{f_info.template if same_family else pair.key}]'
        if label in labels:
            label += f' ({pair.key})'
        labels[label] = pair.key
        try:
            selected = [(p, p.best_site()) for p in (named_f, named_r)]
            if any(site is None for _, site in selected):
                raise DnaParseError('缺少满足文件杂交阈值的有效结合位置')
            plus = [(p, s) for p, s in selected if s.strand == 0]
            minus = [(p, s) for p, s in selected if s.strand == 1]
            if len(plus) != 1 or len(minus) != 1:
                raise DnaParseError('两条引物结合在同一方向，不能确定 PCR 产物')
            bp = _amplicon_length(length, circular, *plus[0], *minus[0])
            notes = ['手动指定引物配对' if pair.mode == 'manual' else '按名称自动配对']
            for p, s in selected:
                if len(p.candidate_sites()) > 1:
                    note = f'{p.name} 存在多个结合位置，已按 Tm / 结合长度选择，请核对'
                    notes.append(note)
                    warnings.append(f'{group} / {label}：{note}')
                notes.append(f'{p.name}：{s.start}–{s.end}（0-based，含两端）')
            rough = f_info.rough_length_bp if same_family else None
            if rough is not None and abs(bp - rough) > max(200, rough * 0.3):
                warnings.append(f'{group} / {label}：实际 {bp} bp 与名称粗略长度 {rough} bp 差异较大，请核对')
            template = infer_template_name(named_f, named_r, primers)
            if not template:
                notes.append('无法从名称可靠推断 PCR 模板名；扩增长度仍按文件内结合位置计算')
            products.append(Product(source, group, label, named_f.name, named_r.name, bp,
                note='；'.join(notes), template_name=template or '未识别',
                annealing_c=f_info.annealing_c if same_family else None, rough_length_bp=rough,
                pairing_id=pair.key, included=pair.included is not False,
                selection_required=pair.included is None, pairing_mode=pair.mode, custom_name=pair.name))
        except DnaParseError as exc:
            errors[pair.key] = str(exc)
            # An explicitly excluded alternative cannot affect the recipe.
            if pair.included is not False:
                warnings.append(f'{group} / {label}：{exc}；该组不输出完整体系体积')
    incomplete = bool(unpaired) or any(pair.included is None or (pair.included and pair.key in errors) for pair in pairings)
    active = [p for p in products if p.included and not p.selection_required]
    for p in products:
        p.calculation_blocked = incomplete
        if not p.included or p.selection_required:
            p.role = '待选择' if p.selection_required else '未选用'
    if active:
        maximum = max(p.length_bp for p in active)
        longest = [p for p in active if p.length_bp == maximum]
        longest[0].role = '载体'
        if len(longest) > 1:
            warnings.append(f'{group}：有并列最长的已选产物，请在界面确认载体')
            for p in active:
                p.role_confirmation_required = True
    elif not incomplete:
        warnings.append(f'{group}：尚未选择可计入配方的产物')
    if not products:
        warnings.append(f'{group}：没有找到可计算的完整引物对')
    return ParseResult(products, warnings, primers, list(pairings), unpaired, sorted(ignored), errors, length, circular)


def parse_dna_file(path):
    source, group = str(Path(path).resolve()), Path(path).stem
    sequence, circular, primers = read_snapgene(path, include_sequence=True)
    parsed = evaluate_pairings(source, group, len(sequence), circular, primers, automatic_pairings(primers))
    parsed.sequence = sequence
    return parsed


def parse_dna_files(paths):
    products, warnings, seen = [], [], set()
    for path in paths:
        resolved = str(Path(path).resolve()).casefold()
        if resolved in seen:
            continue
        seen.add(resolved)
        try:
            result = parse_dna_file(path)
            products.extend(result.products)
            warnings.extend(result.warnings)
        except DnaParseError as exc:
            warnings.append(f'{Path(path).name}：{exc}')
    return ParseResult(products, warnings)


def summarize_groups(products):
    grouped = {}
    for p in products:
        grouped.setdefault((p.source_path, p.group_name), []).append(p)
    summaries = []
    for (source, name), members in grouped.items():
        active = [p for p in members if p.included and not p.selection_required]
        volumes = [p.volume_ul for p in active]
        try:
            total = math.fsum(volumes) if active and not any(p.selection_required or p.calculation_blocked for p in members) and all(v is not None for v in volumes) else None
        except OverflowError:
            total = None
        if total is not None and (not math.isfinite(total) or not math.isfinite(total * 2)):
            total = None
        summaries.append(GroupSummary(name, len(active), total, total, total * 2 if total is not None else None, source))
    return summaries


def export_csv(path, products):
    summaries = summarize_groups(products)
    if not products or any(s.dna_volume_ul is None for s in summaries):
        raise ValueError('有未完成的浓度或未解决的配对问题，无法导出最终配方')
    products = [p for p in products if p.included and not p.selection_required]
    # Escape user-provided spreadsheet formula prefixes.
    def safe(value):
        return "'" + value if isinstance(value, str) and value.startswith(('=', '+', '-', '@', '\t', '\r')) else value
    with Path(path).open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.writer(handle)
        writer.writerow(['组别(.dna文件)', '引物对', '正向引物', '反向引物', 'PCR模板', '退火温度(°C)', '粗略长度(bp)', '产物长度(bp)', '类型', '目标质量(ng)', '浓度(ng/uL)', '所需体积(uL)', '备注', '源文件'])
        for p in products:
            writer.writerow(list(map(safe, [p.group_name, p.display_name, p.forward_primer, p.reverse_primer, p.template_name, p.annealing_c if p.annealing_c is not None else '', p.rough_length_bp if p.rough_length_bp is not None else '', p.length_bp, p.role, f'{p.target_mass_ng:.6g}', f'{p.concentration:.9g}', f'{p.volume_ul:.9g}', p.note, p.source_path])))
        writer.writerow([])
        writer.writerow(['组别汇总', '产物数', 'DNA体积合计(uL)', '2x重组酶体积(uL)', '最终反应总体积(uL)', '源文件'])
        for s in summarize_groups(products):
            writer.writerow([safe(s.group_name), s.product_count, f'{s.dna_volume_ul:.9g}', f'{s.enzyme_2x_volume_ul:.9g}', f'{s.final_volume_ul:.9g}', safe(s.source_path)])
        writer.writerow([])
        writer.writerow(['计算规则', '载体 bp×0.01 ng；插入 bp×0.03 ng；DNA体积=质量/浓度；无额外水或缓冲液时，2×重组酶体积=DNA体积之和'])

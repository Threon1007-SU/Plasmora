"""Plasmora library snapshots for the v1.2.1 recombination workflow."""
from __future__ import annotations

import csv
import hashlib
import io
import tempfile
from datetime import datetime
from pathlib import Path

from recombination_core import DnaParseError, parse_dna_file
from recombination_session import CalculatorSession


class LibraryCalculator(CalculatorSession):
    def state(self):
        result = super().state()
        for item in result['groups']:
            item['source'] = self.groups[item['id']].get('source', {})
        return result

    def import_library(self, item_ids):
        import server
        import versions

        if (not isinstance(item_ids, list) or not 1 <= len(item_ids) <= 100
                or any(type(item) is not int or item <= 0 for item in item_ids)):
            raise ValueError('每批请选择 1–100 个仓库质粒')
        item_ids = list(dict.fromkeys(item_ids))
        staged, imported = {}, []
        # Session lock is held by the caller; repository lock stabilizes our
        # selection while taking a byte snapshot. No concentrations touch DNA.
        with server.LOCK:
            with server.db() as c:
                for item_id in item_ids:
                    if not c.execute('SELECT 1 FROM library_plasmids WHERE id=?', (item_id,)).fetchone():
                        raise ValueError(f'质粒 #{item_id} 已不存在，请重新选择')
            for item_id in item_ids:
                versions.sync_family(item_id)
                with server.db() as c:
                    # Older imports made with daily versions disabled can have
                    # an empty family key. Assign identity before caching.
                    c.execute("UPDATE library_plasmids SET version_family_key=lower(hex(randomblob(16))) WHERE id=? AND version_family_key=''", (item_id,))
                    row = c.execute('SELECT file_name,storage_path,sha256,version_family_key FROM library_plasmids WHERE id=?', (item_id,)).fetchone()
                path = Path(row['storage_path'])
                raw = path.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                if digest != row['sha256']:
                    raise ValueError(f'{row["file_name"]} 正在被修改，请保存后重新添加')
                key = hashlib.sha256(f'{item_id}:{row["version_family_key"]}:{digest}'.encode()).hexdigest()
                imported.append(key)
                if key in self.groups:
                    continue  # Identical content retains file-local choices.
                name = Path(row['file_name']).stem
                source = dict(plasmid_id=item_id, file_name=row['file_name'],
                              version_name=path.name, sha256=digest,
                              captured_at=datetime.now().astimezone().isoformat(timespec='seconds'))
                try:
                    with tempfile.TemporaryDirectory(prefix='plasmora-assembly-') as folder:
                        snapshot = Path(folder) / 'snapshot.dna'
                        snapshot.write_bytes(raw)
                        parsed = parse_dna_file(snapshot)
                    for p in parsed.products:
                        p.source_path, p.group_name = key, name
                    parsed.warnings = [name + w[len('snapshot'):] if w.startswith('snapshot') else w for w in parsed.warnings]
                    staged[key] = dict(name=name, products=parsed.products,
                                       warnings=parsed.warnings, parsed=parsed, source=source)
                except DnaParseError as exc:
                    staged[key] = dict(name=name, products=[], warnings=[str(exc)], source=source)
        changed = self.refresh_cross_file_pairings({**self.groups, **staged})
        return {**self.state(), 'imported': list(dict.fromkeys(imported + changed))}

    def export(self):
        content = super().export().decode('utf-8-sig')
        output = io.StringIO(newline='')
        output.write(content)
        writer = csv.writer(output)
        writer.writerow([])
        writer.writerow(['Plasmora 文件快照', '仓库编号', '质粒名称', '读取副本', 'SHA-256', '读取时间'])
        for key, group in self.groups.items():
            source = group.get('source', {})
            values = [key, source.get('plasmid_id', ''), source.get('file_name', ''),
                      source.get('version_name', ''), source.get('sha256', ''), source.get('captured_at', '')]
            writer.writerow(["'" + v if isinstance(v, str) and v.startswith(('=', '+', '-', '@', '\t', '\r')) else v for v in values])
        return output.getvalue().encode('utf-8-sig')


def dispatch(calculator, action, data):
    """One lock covers each complete read or mutation, including CSV export."""
    if not isinstance(data, dict):
        raise ValueError('请求内容必须为对象')
    with calculator.lock:
        if action == 'state':
            return calculator.state()
        if action == 'import':
            return calculator.import_library(data.get('plasmid_ids'))
        if action == 'concentrations':
            return calculator.concentrations(data['entries'])
        if action == 'pairings':
            return calculator.update_pairings(data['group'], data['pairings'], data.get('ignored', []),data.get('revision'))
        if action == 'reset-pairings':
            return calculator.reset_pairings(data['group'])
        if action == 'vector':
            return calculator.vector(data['group'], data['pair'])
        if action == 'remove':
            return calculator.remove_group(data['group'])
        if action == 'clear':
            calculator.groups.clear()
            return calculator.state()
        if action == 'export':
            return calculator.export()
    raise ValueError('未知的重组计算操作')

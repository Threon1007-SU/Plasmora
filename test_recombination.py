import copy
import csv
import io
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import server
import versions
from recombination import LibraryCalculator, dispatch
from test_recombination_core import fixture
from test_recombination_pairing import VERSIONED


class LibraryRecombinationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name, value in (
            ('LOCAL_DATA', self.root/'data'), ('DB_PATH', self.root/'data'/'library.sqlite3'),
            ('DEFAULT_STORAGE', self.root/'repository'), ('STORAGE_ROOT', self.root/'repository'),
            ('SOURCE_ROOT', self.root), ('LEGACY_ROOT', None),
        ):
            mocked = patch.object(server, name, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        server.init_db()
        self.calculator = LibraryCalculator()

    def add(self, name='construct.dna', pairs=None):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        fixture(path, pairs)
        return server.import_one(path)['id']

    def fill(self, calculator=None):
        calculator = calculator or self.calculator
        return dispatch(calculator, 'concentrations', {'entries': [
            dict(group=g, pair=p.pairing_id, value=100)
            for g, group in calculator.groups.items() for p in group['products']
            if p.included and not p.selection_required]})

    def test_batch_independence_dedup_and_auditable_csv(self):
        a, b = self.add('one.dna'), self.add('two.dna')
        result = dispatch(self.calculator, 'import', {'plasmid_ids': [a, b, a]})
        self.assertEqual(2, len(result['groups']))
        self.fill()
        before = copy.deepcopy(self.calculator.state())
        dispatch(self.calculator, 'import', {'plasmid_ids': [a]})
        self.assertEqual(before, self.calculator.state())
        for group in before['groups']:
            self.assertAlmostEqual(.06, group['summary']['dna_volume_ul'])
            self.assertAlmostEqual(.12, group['summary']['final_volume_ul'])
        exported = self.calculator.export()
        self.assertTrue(exported.startswith(b'\xef\xbb\xbf'))
        rows = list(csv.reader(io.StringIO(exported.decode('utf-8-sig'))))
        self.assertIn(['Plasmora 文件快照', '仓库编号', '质粒名称', '读取副本', 'SHA-256', '读取时间'], rows)
        self.assertIn('one.dna', exported.decode('utf-8-sig'))
        self.assertIn(before['groups'][0]['source']['sha256'], exported.decode('utf-8-sig'))

    def test_latest_daily_copy_is_used_and_changed_content_gets_new_group(self):
        item_id = self.add()
        dispatch(self.calculator, 'import', {'plasmid_ids': [item_id]})
        self.fill()
        old = copy.deepcopy(self.calculator.state()['groups'][0])
        versions.set_enabled(True)
        with patch.object(versions, 'now', return_value='2026-10-21T12:00:00+08:00'):
            working = versions.prepare_edit(item_id)
            fixture(working, [('01-X-f-1', 100, 119, 0, 20), ('01-X-r-1', 880, 899, 1, 20)])
            result = dispatch(self.calculator, 'import', {'plasmid_ids': [item_id]})
        self.assertEqual(2, len(result['groups']))
        self.assertEqual(old, result['groups'][0])
        latest = result['groups'][1]
        self.assertEqual(800, latest['products'][0]['length_bp'])
        self.assertEqual(working.name, latest['source']['version_name'])
        self.assertIsNone(latest['products'][0]['concentration'])
        self.assertNotEqual(old['source']['sha256'], latest['source']['sha256'])

    def test_version_multiselect_manual_ignore_and_tie(self):
        a = self.add('versioned.dna', VERSIONED)
        b = self.add('manual.dna', [('custom-F', 100, 119, 0, 20), ('custom-R', 680, 699, 1, 20), ('seq', 10, 29, 0, 20)])
        state = dispatch(self.calculator, 'import', {'plasmid_ids': [a, b]})
        first, second = state['groups']
        self.assertTrue(any(w.startswith('versioned') for w in first['warnings']))
        self.assertFalse(any(w.startswith('snapshot') for w in first['warnings']))
        with self.assertRaises(ValueError):
            self.calculator.export()
        rows = [dict(forward=p['forward'], reverse=p['reverse'], included=p['reverse'] in (1, 2), mode=p['mode']) for p in first['pairings']]
        dispatch(self.calculator, 'pairings', dict(group=first['id'], pairings=rows, ignored=[]))
        dispatch(self.calculator, 'pairings', dict(group=second['id'], pairings=[dict(forward=0, reverse=1, included=True, mode='manual')], ignored=[2]))
        self.fill()
        self.calculator.export()
        self.assertFalse(any(g['needs_pairing'] for g in self.calculator.state()['groups']))
        self.assertEqual([600, 500], [p.length_bp for p in self.calculator.groups[first['id']]['products'] if p.included])
        tie = self.add('tied.dna', [('01-X-f-1', 100, 119, 0, 20), ('01-X-r-1', 680, 699, 1, 20), ('02-Y-f-1', 200, 219, 0, 20), ('02-Y-r-1', 780, 799, 1, 20)])
        result = dispatch(self.calculator, 'import', {'plasmid_ids': [tie]})
        group = result['groups'][-1]
        self.fill()
        with self.assertRaises(ValueError): self.calculator.export()
        dispatch(self.calculator, 'vector', dict(group=group['id'], pair=group['products'][1]['pairing_id']))
        self.calculator.export()

    def test_invalid_import_is_atomic_and_does_not_accept_paths(self):
        item_id = self.add()
        for values in ([], [True], ['1'], [item_id, 99999], list(range(1, 102)), str(server.STORAGE_ROOT)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                dispatch(self.calculator, 'import', {'plasmid_ids': values})
            self.assertEqual([], self.calculator.state()['groups'])

    def test_manual_pair_name_survives_refresh_and_is_used_in_csv(self):
        item_id = self.add('manual.dna')
        group, = dispatch(self.calculator, 'import', {'plasmid_ids': [item_id]})['groups']
        pair, = group['pairings']
        self.fill()
        row = dict(forward=pair['forward'], reverse=pair['reverse'], mode='manual', name='  自定义 “A”  ')
        dispatch(self.calculator, 'pairings', dict(group=group['id'], pairings=[row], ignored=[]))

        other_id = self.add('other.dna')
        groups = dispatch(self.calculator, 'import', {'plasmid_ids': [other_id]})['groups']
        remaining, = dispatch(self.calculator, 'remove', {'group': groups[1]['id']})['groups']
        product, = remaining['products']
        self.assertEqual('自定义 “A”', remaining['pairings'][0]['name'])
        self.assertEqual('自定义 “A”', product['display_name'])
        self.assertEqual(pair['id'], product['pairing_id'])
        self.assertEqual(100, product['concentration'])
        rows = list(csv.reader(io.StringIO(self.calculator.export().decode('utf-8-sig'))))
        self.assertEqual('自定义 “A”', rows[1][1])

        row['name'] = ''
        reverted, = dispatch(self.calculator, 'pairings', dict(group=group['id'], pairings=[row], ignored=[]))['groups']
        product, = reverted['products']
        self.assertEqual(product['pair_id'], product['display_name'])
        self.assertEqual(100, product['concentration'])

    def test_reused_library_id_does_not_inherit_deleted_plasmid_concentration(self):
        item_id = self.add()
        dispatch(self.calculator, 'import', {'plasmid_ids': [item_id]})
        self.fill()
        server.delete_plasmid(item_id)
        new_id = self.add('replacement.dna')
        self.assertEqual(item_id, new_id)
        result = dispatch(self.calculator, 'import', {'plasmid_ids': [new_id]})
        self.assertEqual(2, len(result['groups']))
        self.assertIsNone(result['groups'][1]['products'][0]['concentration'])

    def test_unreadable_primers_block_export_but_can_be_removed(self):
        item_id = self.add()
        source = self.root/'no-primers.dna'
        from test_stability import dna_bytes
        source.write_bytes(dna_bytes(b'ATGCATGC', 'feature'))
        bad = server.import_one(source)['id']
        result = dispatch(self.calculator, 'import', {'plasmid_ids': [item_id, bad]})
        self.fill()
        with self.assertRaises(ValueError): self.calculator.export()
        dispatch(self.calculator, 'remove', {'group': result['groups'][1]['id']})
        self.calculator.export()

    def test_native_save_cancel_and_complete_csv(self):
        import desktop
        api = desktop.DesktopApi()
        api._calculator = self.calculator
        from unittest.mock import Mock
        api._window = Mock()
        api._window.create_file_dialog.return_value = None
        dispatch(self.calculator, 'import', {'plasmid_ids': [self.add()]})
        self.assertIn('error', api.export_recombination())
        api._window.create_file_dialog.assert_not_called()
        self.fill()
        self.assertEqual({'cancelled': True}, api.export_recombination())
        destination = self.root/'results.csv'
        api._window.create_file_dialog.return_value = (str(destination),)
        self.assertTrue(api.export_recombination()['ok'])
        self.assertEqual(self.calculator.export(), destination.read_bytes())
        destination.write_bytes(b'Previously saved CSV')
        api._window.create_file_dialog.return_value = (str(destination.with_suffix('.txt')),)
        self.assertIn('保存路径', api.export_recombination()['error'])
        self.assertEqual(destination.read_bytes(), b'Previously saved CSV')

    def test_http_routes_validation_export_and_assets(self):
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.recombination = self.calculator
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        base = f'http://127.0.0.1:{httpd.server_port}'
        def post(action, data, **headers):
            return urlopen(Request(base+'/api/recombination/'+action, json.dumps(data).encode(), {'Content-Type':'application/json', **headers}), timeout=5)
        with post('import', {'plasmid_ids': [self.add()]}) as response:
            self.assertEqual(1, len(json.load(response)['groups']))
        with self.assertRaises(HTTPError) as blocked:
            post('clear', {}, Origin='https://example.com')
        self.assertEqual(403, blocked.exception.code)
        blocked.exception.close()
        for data in ([], {'entries': [{'group':'missing'}]}):
            with self.assertRaises(HTTPError) as error: post('concentrations', data)
            self.assertEqual(400, error.exception.code)
            error.exception.close()
        self.fill()
        with post('export', {}) as response:
            self.assertEqual('text/csv', response.headers.get_content_type())
            self.assertEqual(self.calculator.export(), response.read())
        for asset in ('recombination.js', 'recombination/index.html', 'recombination/app.js', 'recombination/styles.css', 'recombination/integration.css'):
            with urlopen(base+'/'+asset) as response: self.assertEqual(200, response.status)


if __name__ == '__main__':
    unittest.main()

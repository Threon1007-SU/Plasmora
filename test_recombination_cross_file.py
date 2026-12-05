import base64
import copy
import random
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from recombination_core import cross_file_name_match, parse_dna_file, Primer, BindingSite
from recombination_cross_file import rebase_primer
from recombination_session import CalculatorSession
from test_recombination_core import packet


def dna_fixture(path, sequence, rows, circular=False):
    root = ET.Element('Primers')
    for name, start, end, strand in rows:
        motif = sequence[start:end+1] if end >= start else sequence[start:]+sequence[:end+1]
        bases = motif if strand == 0 else motif.translate(str.maketrans('ACGT','TGCA'))[::-1]
        primer = ET.SubElement(root,'Primer',name=name,sequence=bases)
        ET.SubElement(primer,'BindingSite',location=f'{start}-{end}',boundStrand=str(strand),annealedBases=bases,meltingTemperature='68')
    path.write_bytes(packet(9,b'SnapGene'+b'\x00\x01'*3)+packet(0,bytes([int(circular)])+sequence.encode())+packet(5,ET.tostring(root)))


class CrossFileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        rng = random.Random(20261021)
        self.sequence = ''.join(rng.choice('ACGT') for _ in range(1000))
        self.session = CalculatorSession()

    def add(self, name, rows, sequence=None, circular=False):
        path = self.root/name
        dna_fixture(path, self.sequence if sequence is None else sequence, rows, circular)
        return self.session.import_files([dict(name=name,data=base64.b64encode(path.read_bytes()).decode())])

    def setup_pair(self):
        self.a = self.add('F-file.dna',[('02-LH446-f-1018',100,119,0)])['groups'][0]['id']
        prefix = 'CTGATTCGAGGTCAGTACCGTCTGAGCTGATCGTACG'
        result = self.add('R-file.dna',[('02v2-LH446-r-1018',680+len(prefix),699+len(prefix),1)],prefix+self.sequence)
        self.b = result['groups'][1]['id']
        return result

    def test_name_rules_are_exact_and_require_one_v(self):
        for f,r in [('02-LH446-f-1018','02v2-LH446-r-1018'),
                    ('02v3-LH446-f-1018','02-LH446-r-1018'),
                    ('02v1-LH446-F-1018','02v9-LH446-R-1018')]:
            self.assertTrue(cross_file_name_match(f,r))
        for r in ['2v1-LH446-r-1018','03v1-LH446-r-1018','02v1-lh446-r-1018',
                  '02v1-LH447-r-1018','02v1-LH446-r-1019','02v1-LH446-f-1018',
                  '02-LH446-r-1018','02r6-LH446-68-1018','Custom reverse']:
            with self.subTest(r=r): self.assertFalse(cross_file_name_match('02-LH446-f-1018',r))

    def test_cross_file_pair_reanchors_positions_and_keeps_groups_independent(self):
        result = self.setup_pair()
        self.assertEqual(2,len(result['groups']))
        for group in result['groups']:
            self.assertEqual(600,group['products'][0]['length_bp'])
            self.assertFalse(group['needs_pairing'])
            self.assertTrue(group['pairings'][0]['cross_file'])
            self.assertEqual('F-file',group['pairings'][0]['forward_source'])
            self.assertEqual('R-file',group['pairings'][0]['reverse_source'])
            self.assertIn('跨文件配对',group['products'][0]['note'])
        state = self.session.concentrations([dict(group=g['id'],pair=g['products'][0]['pairing_id'],value=100*(i+1)) for i,g in enumerate(result['groups'])])
        self.assertAlmostEqual(.06,state['groups'][0]['summary']['dna_volume_ul'])
        self.assertAlmostEqual(.03,state['groups'][1]['summary']['dna_volume_ul'])
        self.assertIn('跨文件配对',self.session.export().decode('utf-8-sig'))

    def test_non_versioned_names_remain_file_local(self):
        self.add('F.dna',[('02-LH446-f-1018',100,119,0)])
        result = self.add('R.dna',[('02-LH446-r-1018',680,699,1)])
        self.assertTrue(all(not g['pairings'] for g in result['groups']))

    def test_explicit_ignore_survives_new_file_and_reset_can_enable_cross_pair(self):
        first = self.add('F.dna',[('02-LH446-f-1018',100,119,0)])['groups'][0]
        self.session.update_pairings(first['id'],[],[0])
        result = self.add('R.dna',[('02v2-LH446-r-1018',680,699,1)])
        self.assertEqual([],result['groups'][0]['pairings'])
        self.assertIn(0,result['groups'][0]['ignored'])
        reset = self.session.reset_pairings(first['id'])
        self.assertTrue(reset['groups'][0]['pairings'][0]['cross_file'])

    def test_name_match_with_missing_target_binding_is_visible_but_blocks_export(self):
        self.add('F.dna',[('02-LH446-f-1018',100,119,0)])
        result = self.add('R.dna',[('02v2-LH446-r-1018',680,699,1)],'C'*1000)
        for group in result['groups']:
            self.assertEqual(1,len(group['pairings']))
            self.assertTrue(group['pairings'][0]['error'])
            self.assertTrue(group['needs_pairing'])
        with self.assertRaises(ValueError): self.session.export()

    def test_added_versions_require_selection_and_stable_ids_survive_removal(self):
        initial = self.setup_pair()
        first = initial['groups'][0]
        old_pair = first['products'][0]['pairing_id']
        self.session.concentrations([dict(group=self.a,pair=old_pair,value=100)])
        result = self.add('v1-file.dna',[('02v1-LH446-r-1018',480,499,1)])
        first = result['groups'][0]
        self.assertTrue(first['needs_pairing'])
        self.assertEqual(2,len(first['pairings']))
        self.assertEqual(100,next(p for p in first['products'] if p['pairing_id']==old_pair)['concentration'])
        rows = [dict(forward=p['forward'],reverse=p['reverse'],included=True,mode=p['mode']) for p in first['pairings']]
        self.session.update_pairings(self.a,rows,[],first['revision'])
        newer = next(p for p in self.session.groups[self.a]['products'] if p.pairing_id != old_pair)
        self.session.concentrations([dict(group=self.a,pair=newer.pairing_id,value=333)])
        old_revision = first['revision']
        updated = self.session.remove_group(self.b)
        current = updated['groups'][0]
        self.assertEqual(1,len(current['products']))
        self.assertEqual(newer.pairing_id,current['products'][0]['pairing_id'])
        self.assertEqual(333,current['products'][0]['concentration'])
        self.assertNotEqual(old_revision,current['revision'])
        with self.assertRaisesRegex(ValueError,'批次文件已变化'):
            self.session.update_pairings(self.a,rows,[],old_revision)

    def test_manual_cross_file_pair_cannot_bypass_name_rules(self):
        result = self.setup_pair()
        group = result['groups'][0]
        row = group['pairings'][0]
        before = copy.deepcopy(self.session.state())
        with self.assertRaises(ValueError):
            self.session.update_pairings(self.a,[dict(forward=row['reverse'],reverse=row['reverse'],included=True,mode='manual')],[])
        self.assertEqual(before,self.session.state())

    def test_saved_or_reset_plan_rejects_stale_window(self):
        group = self.setup_pair()['groups'][0]
        rows = [dict(forward=p['forward'],reverse=p['reverse'],included=True,mode=p['mode']) for p in group['pairings']]
        self.session.update_pairings(group['id'],rows,[],group['revision'])
        with self.assertRaisesRegex(ValueError,'批次文件已变化'):
            self.session.update_pairings(group['id'],rows,[],group['revision'])
        saved = self.session.state()['groups'][0]
        self.session.reset_pairings(group['id'])
        with self.assertRaisesRegex(ValueError,'批次文件已变化'):
            self.session.update_pairings(group['id'],rows,[],saved['revision'])

    def test_removing_source_blocks_dependents_and_preserves_unrelated_recipe(self):
        result = self.setup_pair()
        unrelated = self.add('independent.dna',[('01-X-f-1',100,119,0),('01-X-r-1',580,599,1)])['groups'][-1]
        self.session.concentrations([dict(group=g['id'],pair=p['pairing_id'],value=123)
                                     for g in self.session.state()['groups'] for p in g['products']])
        before = copy.deepcopy(self.session.state()['groups'][-1])
        updated = self.session.remove_group(self.b)
        self.assertEqual(2,len(updated['groups']))
        self.assertEqual(before,updated['groups'][-1])
        dependent = updated['groups'][0]
        self.assertEqual([],dependent['products'])
        self.assertTrue(dependent['needs_pairing'])
        with self.assertRaises(ValueError): self.session.export()
        remaining = self.session.remove_group(self.a)
        self.assertEqual(unrelated['id'],remaining['groups'][0]['id'])
        self.assertIsNotNone(remaining['groups'][0]['summary']['final_volume_ul'])
        self.session.export()

    def test_same_named_foreign_copies_are_not_duplicated(self):
        self.setup_pair()
        result = self.add('R-copy.dna',[('02v2-LH446-r-1018',680,699,1)])
        self.assertEqual(1,len(result['groups'][0]['pairings']))

    def test_reset_keeps_cross_file_candidates_and_preserves_other_file(self):
        self.setup_pair()
        before = copy.deepcopy(self.session.state()['groups'][1])
        result = self.session.reset_pairings(self.a)
        self.assertTrue(result['groups'][0]['pairings'][0]['cross_file'])
        self.assertEqual(before,result['groups'][1])

    def test_rebase_circular_origin_reverse_complement_and_ambiguous_sites(self):
        path = self.root/'source.dna'
        dna_fixture(path,self.sequence,[('02v1-X-r-1',980,999,1)])
        source = parse_dna_file(path)
        primer = source.primers[0]
        rotated = self.sequence[990:]+self.sequence[:990]
        dna_fixture(path,rotated,[('02-X-f-1',100,119,0)],True)
        destination = parse_dna_file(path)
        mapped = rebase_primer(primer,source,destination)
        self.assertEqual((990,9,1),(mapped.best_site().start,mapped.best_site().end,mapped.best_site().strand))
        reversed_sequence = self.sequence.translate(str.maketrans('ACGT','TGCA'))[::-1]
        dna_fixture(path,reversed_sequence,[('02-X-f-1',100,119,0)])
        mapped = rebase_primer(primer,source,parse_dna_file(path))
        self.assertEqual((0,19,0),(mapped.best_site().start,mapped.best_site().end,mapped.best_site().strand))
        dna_fixture(path,self.sequence+self.sequence,[('02-X-f-1',100,119,0)])
        mapped = rebase_primer(primer,source,parse_dna_file(path))
        with self.assertRaises(ValueError): mapped.best_site()


if __name__ == '__main__': unittest.main()

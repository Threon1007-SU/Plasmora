import base64
import copy
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

from recombination_session import CalculatorSession
from recombination_core import Primer, PrimerPair, evaluate_pairings, infer_template_name, parse_dna_file, parse_dna_files, parse_primer_name, summarize_groups
from test_recombination_core import fixture


VERSIONED = [
    ('02-LH446-f-1018', 100, 119, 0, 20),
    ('02-LH446-r-1018', 680, 699, 1, 20),
    ('02v1-LH446-r-1018', 580, 599, 1, 20),
    ('02v2-LH446-r-1018', 880, 899, 1, 20),
]


class VersionPairingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'versions.dna'

    def tearDown(self):
        self.tmp.cleanup()

    def parse(self, rows=VERSIONED):
        fixture(self.path, rows)
        return parse_dna_file(self.path)

    def test_version_name_metadata_and_arbitrary_template(self):
        info = parse_primer_name('02v2-任意-模板名-r-1018')
        self.assertEqual(('02', 2, '任意-模板名', 'r', '1018'), (info.first, info.version, info.template, info.direction, info.last))
        self.assertEqual(1, parse_primer_name('02V1-LH446-F-1018').version)
        self.assertIsNone(parse_primer_name('02v1-LH446-fr-1018'))

    def test_only_v2_does_not_require_v1(self):
        parsed = self.parse([VERSIONED[0], VERSIONED[3]])
        self.assertEqual([800], [p.length_bp for p in parsed.products])
        self.assertEqual([], parsed.unpaired)
        self.assertTrue(parsed.products[0].included)
        self.assertFalse(parsed.products[0].selection_required)

    def test_only_forward_version_matches_basic_reverse(self):
        parsed=self.parse([('02v2-LH446-f-1018',100,119,0,20),VERSIONED[1]])
        self.assertEqual(1,len(parsed.products))
        self.assertEqual('LH446',parsed.products[0].template_name)
        self.assertFalse(parsed.products[0].selection_required)

    def test_template_inference_without_user_input(self):
        catalog=[Primer(name,'A'*20) for name in ['02v1-LH446-r-1018','01f6-JH97-68-922','03-PCAG-f-1018']]
        for f,r,expected in [('02-LH446-f-1018','02v1-LH446-r-1018','LH446'),
                             ('LH446_custom_F','LH446_custom_R','LH446'),
                             ('01f6-JH97-68-922','custom_R','JH97'),
                             ('LH446_custom_F','LH4469_custom_R',''),
                             ('03-PCAG-f-1018','02v1-LH446-r-1018',''),
                             ('unknown_F','unknown_R','')]:
            with self.subTest(f=f,r=r):
                self.assertEqual(expected,infer_template_name(Primer(f,''),Primer(r,''),catalog))

    def test_all_reverse_versions_share_forward_but_require_selection(self):
        parsed = self.parse()
        self.assertEqual([600, 500, 800], [p.length_bp for p in parsed.products])
        self.assertEqual({0}, {p.forward for p in parsed.pairings})
        self.assertTrue(all(p.included is None for p in parsed.pairings))
        self.assertTrue(all(p.calculation_blocked for p in parsed.products))
        self.assertEqual(3, len({p.pairing_id for p in parsed.products}))

    def test_both_directions_generate_every_matching_combination(self):
        parsed = self.parse(VERSIONED[:2] + [('02v2-LH446-f-1018', 200, 219, 0, 20), VERSIONED[3]])
        self.assertEqual(4, len(parsed.pairings))
        self.assertEqual({(0, 1), (0, 3), (2, 1), (2, 3)}, {(p.forward, p.reverse) for p in parsed.pairings})

    def test_prefix_template_and_date_are_all_exact(self):
        for r in ['2v1-LH446-r-1018', '01v1-LH446-r-1018', '02v1-lh446-r-1018', '02v1-other-r-1018', '02v1-LH446-r-1019']:
            with self.subTest(r=r):
                parsed = self.parse([VERSIONED[0], (r, 680, 699, 1, 20)])
                self.assertEqual([], parsed.pairings)
                self.assertEqual([0, 1], parsed.unpaired)

    def test_different_template_families_with_same_prefix_date(self):
        parsed = self.parse(VERSIONED[:2] + [('02-other-f-1018',200,219,0,20), ('02-other-r-1018',480,499,1,20)])
        self.assertEqual(2, len(parsed.products))
        self.assertEqual(2, len({p.pair_id for p in parsed.products}))
        self.assertEqual({'LH446','other'}, {p.template_name for p in parsed.products})

    def test_duplicate_same_version_is_not_chosen_arbitrarily(self):
        parsed = self.parse([VERSIONED[0], VERSIONED[0], VERSIONED[3]])
        self.assertEqual([], parsed.products)
        self.assertEqual([0, 1, 2], parsed.unpaired)

    def test_low_level_parser_keeps_geometry_file_local(self):
        # Cross-file candidates are resolved by CalculatorSession against the
        # target sequence, rather than by mixing raw per-file coordinates.
        self.parse([VERSIONED[0]])
        other = self.path.parent/'other.dna'
        fixture(other, [VERSIONED[3]])
        self.assertEqual([], parse_dna_files([self.path,other]).products)

    def test_manual_unrecognized_names_and_reuse(self):
        parsed = self.parse([('custom forward',100,119,0,20),('custom reverse',680,699,1,20),('other reverse',480,499,1,20)])
        result = evaluate_pairings('source','group',1000,False,parsed.primers,[PrimerPair(0,1,True,'manual'),PrimerPair(0,2,True,'manual')])
        self.assertEqual([600,400], [p.length_bp for p in result.products])
        self.assertEqual([], result.unpaired)
        self.assertTrue(all(not p.calculation_blocked for p in result.products))

    def test_unknown_primers_require_explicit_ignore(self):
        parsed = self.parse(VERSIONED[:2]+[('M13 sequencing',10,29,0,20)])
        self.assertTrue(parsed.products[0].calculation_blocked)
        result = evaluate_pairings('source','group',1000,False,parsed.primers,parsed.pairings,[2])
        self.assertFalse(result.products[0].calculation_blocked)
        self.assertEqual([],result.unpaired)


class PairingSessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)/'versions.dna'
        fixture(self.path,VERSIONED)
        self.session = CalculatorSession()
        self.payload = {'name':self.path.name,'data':base64.b64encode(self.path.read_bytes()).decode()}
        self.key=self.session.import_files([self.payload])['groups'][0]['id']

    def tearDown(self):
        self.tmp.cleanup()

    def rows(self):
        return [asdict(p) for p in self.session.groups[self.key]['parsed'].pairings]

    def choose(self, reverse_ids):
        rows=self.rows()
        for row in rows: row['included']=row['reverse'] in reverse_ids
        return self.session.update_pairings(self.key,rows,[])

    def fill(self):
        return self.session.concentrations([{'group':self.key,'pair':p.pairing_id,'value':100} for p in self.session.products if p.included and not p.selection_required])

    def test_multiselect_recalculates_longest_and_excludes_others(self):
        self.choose({1,2})
        self.fill()
        selected=[p for p in self.session.products if p.included]
        self.assertEqual([600,500],[p.length_bp for p in selected])
        self.assertEqual(['载体','插入片段'],[p.role for p in selected])
        self.assertAlmostEqual(.21,summarize_groups(self.session.products)[0].dna_volume_ul)
        csv=self.session.export().decode('utf-8-sig')
        self.assertIn('02v1-LH446-r-1018',csv)
        self.assertNotIn('02v2-LH446-r-1018',csv)
        self.assertIn('0.42',csv)

    def test_selection_is_isolated_and_concentrations_survive_relabeling(self):
        other={**self.payload,'name':'other.dna'}
        other_key=self.session.import_files([other])['groups'][1]['id']
        self.choose({1})
        self.fill()
        self.choose({1,3})
        first=self.session.groups[self.key]['products'][0]
        self.assertEqual(100,first.concentration)
        self.assertEqual('插入片段',first.role)
        self.assertTrue(all(p.selection_required for p in self.session.groups[other_key]['products']))
        self.assertTrue(all(p.concentration is None for p in self.session.groups[other_key]['products']))

    def test_none_selected_and_reset_block_export(self):
        self.choose(set())
        with self.assertRaises(ValueError):self.session.export()
        self.choose({3});self.fill();self.session.export()
        self.session.reset_pairings(self.key)
        with self.assertRaises(ValueError):self.session.export()
        self.assertTrue(self.session.state()['groups'][0]['needs_pairing'])

    def test_import_validation_does_not_partially_modify_batch(self):
        before=copy.deepcopy(self.session.state())
        with self.assertRaises(ValueError):
            self.session.import_files([{**self.payload,'name':'valid-new.dna'},{'name':'bad.txt','data':'AA=='}])
        self.assertEqual(before,self.session.state())

    def test_invalid_plan_is_atomic(self):
        self.choose({1})
        before=copy.deepcopy(self.session.state())
        invalid=[([{'forward':0,'reverse':0}],[]),([{'forward':0,'reverse':99}],[]),
                 ([{'forward':0,'reverse':1},{'forward':1,'reverse':0}],[]),
                 ([{'forward':0,'reverse':1}],[0]),([{'forward':False,'reverse':1}],[])]
        for rows,ignored in invalid:
            with self.subTest(rows=rows),self.assertRaises(ValueError):
                self.session.update_pairings(self.key,rows,ignored)
            self.assertEqual(before,self.session.state())

    def test_invalid_geometry_only_blocks_if_included(self):
        rows=[{'forward':0,'reverse':1,'included':True,'mode':'manual'},
              {'forward':1,'reverse':2,'included':False,'mode':'manual'}]
        self.session.update_pairings(self.key,rows,[3]);self.fill()
        self.assertFalse(self.session.state()['groups'][0]['needs_pairing'])
        self.session.export()
        rows[1]['included']=True
        self.session.update_pairings(self.key,rows,[3])
        with self.assertRaises(ValueError):self.session.export()


if __name__=='__main__':unittest.main()

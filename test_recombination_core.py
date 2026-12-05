import math
import struct
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET
from recombination_core import (DnaParseError, Product, parse_primer_name, parse_dna_file, parse_dna_files, summarize_groups, export_csv, validate_concentration)

ROOT = Path(__file__).parent

def packet(kind, data):
    return bytes([kind]) + struct.pack('>I', len(data)) + data

def fixture(path, pairs=None, circular=False, n=1000):
    pairs = pairs or [('05f6-JH97-68-922', 100, 119, 0, 20), ('05r6-JH97-68-922', 680, 699, 1, 20)]
    root = ET.Element('Primers')
    for name, start, end, strand, seq_len in pairs:
        primer = ET.SubElement(root, 'Primer', name=name, sequence='A' * seq_len)
        ET.SubElement(primer, 'BindingSite', location=f'{start}-{end}', boundStrand=str(strand), annealedBases='A' * min(seq_len, 20), meltingTemperature='68')
    data = packet(9, b'SnapGene' + struct.pack('>HHH', 1, 1, 1)) + packet(0, bytes([int(circular)]) + b'A' * n) + packet(5, ET.tostring(root))
    path.write_bytes(data)
    return root, data

class NameAndInputTests(unittest.TestCase):
    def test_new_and_legacy_names(self):
        for name in ['05f6-JH97-68-922','05R6-JH97-68-922','01-MI01-f-708','01-MI01-r-708']:
            self.assertIsNotNone(parse_primer_name(name))
        p = parse_primer_name('05f6-JH-97-68.5-922')
        self.assertEqual(('05','922','f','JH-97',600,68.5), (p.first,p.last,p.direction,p.template,p.rough_length_bp,p.annealing_c))
        self.assertIsNone(parse_primer_name('M13 Forward'))
    def test_invalid_concentrations(self):
        for value in ['', '0', '-5', 'nan', 'NaN', 'inf', '-inf', '1e309', '1,5', 'abc']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_concentration(value)
        self.assertEqual(12.5, validate_concentration(' 12.5 '))
        self.assertEqual(100, validate_concentration('1e2'))
    def test_model_rejects_nonfinite_concentration(self):
        p = Product('a','a','01-1','f','r',1000)
        for value in [None, 0, -1, math.nan, math.inf, 1e-320]:
            p.concentration = value
            self.assertIsNone(p.volume_ul)

class SyntheticDnaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)/'test.dna'
    def tearDown(self):
        self.temp.cleanup()
    def test_linear_length(self):
        fixture(self.path)
        self.assertEqual(600, parse_dna_file(self.path).products[0].length_bp)
    def test_five_prime_tails(self):
        fixture(self.path, [('05f6-JH97-68-922',100,119,0,25),('05r6-JH97-68-922',680,699,1,27)])
        self.assertEqual(612, parse_dna_file(self.path).products[0].length_bp)
    def test_internal_mismatch_not_extra_tail(self):
        root, data = fixture(self.path)
        for site in root.findall('.//BindingSite'):
            site.set('annealedBases','A'*18)
        start = data.index(b'<Primers') - 5
        self.path.write_bytes(data[:start] + packet(5, ET.tostring(root)))
        self.assertEqual(600, parse_dna_file(self.path).products[0].length_bp)
    def test_circular_origin(self):
        fixture(self.path, [('01f2-X-60-1',900,919,0,20),('01r2-X-60-1',80,99,1,20)], circular=True)
        self.assertEqual(200, parse_dna_file(self.path).products[0].length_bp)
    def test_binding_site_spans_origin(self):
        fixture(self.path, [('01f1-X-60-1',990,9,0,20),('01r1-X-60-1',80,99,1,20)], circular=True)
        self.assertEqual(110, parse_dna_file(self.path).products[0].length_bp)
    def test_outward_linear_pair_rejected(self):
        fixture(self.path, [('01f2-X-60-1',900,919,0,20),('01r2-X-60-1',80,99,1,20)])
        self.assertFalse(parse_dna_file(self.path).products)
    def test_same_direction_and_metadata_mismatch(self):
        for names, strands in [(['01f6-X-60-1','01f6-X-60-1'],[0,1]), (['01f6-X-60-1','01r6-X-60-1'],[0,0]), (['01f6-X-60-1','01r6-Y-60-1'],[0,1])]:
            fixture(self.path, [(names[0],100,119,strands[0],20),(names[1],680,699,strands[1],20)])
            self.assertFalse(parse_dna_file(self.path).products)
    def test_missing_pair_blocks_whole_group(self):
        fixture(self.path, [('01f6-X-60-1',100,119,0,20),('01r6-X-60-1',680,699,1,20),('02f1-Y-60-1',50,69,0,20)])
        result = parse_dna_file(self.path)
        self.assertTrue(result.products[0].calculation_blocked)
        result.products[0].concentration = 100
        self.assertIsNone(summarize_groups(result.products)[0].dna_volume_ul)
    def test_equal_best_sites_rejected(self):
        root, data = fixture(self.path)
        ET.SubElement(root.find('Primer'), 'BindingSite', location='200-219', boundStrand='0', annealedBases='A'*20, meltingTemperature='68')
        start = data.index(b'<Primers') - 5
        self.path.write_bytes(data[:start] + packet(5, ET.tostring(root)))
        self.assertFalse(parse_dna_file(self.path).products)
    def test_tied_vectors_need_confirmation(self):
        fixture(self.path, [('01f6-X-60-1',100,119,0,20),('01r6-X-60-1',680,699,1,20),('02f6-Y-60-1',200,219,0,20),('02r6-Y-60-1',780,799,1,20)])
        products = parse_dna_file(self.path).products
        self.assertTrue(all(p.role_confirmation_required for p in products))
        self.assertTrue(all(not p.calculation_blocked for p in products))
    def test_both_formats_in_one_file(self):
        fixture(self.path, [('01f6-X-60-1',100,119,0,20),('01r6-X-60-1',680,699,1,20),('02-Y-f-1',200,219,0,20),('02-Y-r-1',480,499,1,20)])
        self.assertEqual([600,300], [p.length_bp for p in parse_dna_file(self.path).products])
    def test_damaged_files_dont_stop_batch(self):
        self.path.write_bytes(b'not a dna file')
        with self.assertRaises(DnaParseError):
            parse_dna_file(self.path)
        valid = self.path.parent/'valid.dna'
        fixture(valid)
        result = parse_dna_files([self.path, valid])
        self.assertEqual(1,len(result.products))
        self.assertTrue(result.warnings)
    def test_same_basename_separate_groups(self):
        fixture(self.path)
        other = self.path.parent/'sub'
        other.mkdir()
        fixture(other/'test.dna')
        self.assertEqual(2, len(summarize_groups(parse_dna_files([self.path,other/'test.dna']).products)))

if __name__ == '__main__':
    unittest.main()

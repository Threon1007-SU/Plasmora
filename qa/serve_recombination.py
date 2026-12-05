"""Run an isolated UI fixture; never reads or modifies the user's warehouse."""
import sys
import tempfile
import random
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
from recombination import LibraryCalculator
from test_recombination_core import fixture
from test_recombination_pairing import VERSIONED
from test_recombination_cross_file import dna_fixture


with tempfile.TemporaryDirectory(prefix='plasmora-ui-') as folder:
    root = Path(folder)
    server.LOCAL_DATA = root/'data'
    server.DB_PATH = root/'data'/'library.sqlite3'
    server.DEFAULT_STORAGE = server.STORAGE_ROOT = root/'repository'
    server.LEGACY_ROOT = None
    server.init_db()
    cases = [
        ('单组合示例.dna', [
            ('01-PCAG-f-1', 100,119,0,20), ('01-PCAG-r-1',4858,4877,1,20),
            ('02-JH97-f-1', 100,119,0,20), ('02-JH97-r-1',646,665,1,20),
            ('03-JH30-f-1', 100,119,0,20), ('03-JH30-r-1',793,812,1,20)]),
        ('多版本与手动配对示例.dna', VERSIONED + [
            ('Custom forward',50,69,0,20), ('Custom reverse',280,299,1,20), ('M13 sequencing',10,29,0,20)]),
    ]
    for name, pairs in cases:
        path = root/name
        fixture(path, pairs, n=6000)
        server.import_one(path)
    rng = random.Random(20261021)
    sequence = ''.join(rng.choice('ACGT') for _ in range(1000))
    for name, rows in [
        ('跨文件-F.dna',[('02-CrossTemplate-f-1018',100,119,0)]),
        ('跨文件-R-v1.dna',[('02v1-CrossTemplate-r-1018',580,599,1)]),
        ('跨文件-R-v2.dna',[('02v2-CrossTemplate-r-1018',680,699,1)]),
    ]:
        path = root/name
        dna_fixture(path,sequence,rows)
        server.import_one(path)
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.recombination = LibraryCalculator()
    print(f'http://127.0.0.1:{httpd.server_port}', flush=True)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()

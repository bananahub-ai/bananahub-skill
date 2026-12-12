import csv
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
import compare


def test_eval_cases_and_empty_sheet(tmp_path):
    cases = compare.load_cases()
    assert 30 <= len(cases) <= 50
    assert len({case['group'] for case in cases.values()}) == 6
    assert all(case['input'] for case in cases.values() if case['aspect'] == 'source')
    sheet = tmp_path / 'eval.csv'
    compare.prepare(sheet, cases)
    with pytest.raises(FileExistsError):
        compare.prepare(sheet, cases)
    report = compare.summarize(sheet, cases)
    assert report['matched'] == 0 and report['metrics']['usable']['lean'] is None
    assert len(sheet.read_text(encoding='utf-8-sig').splitlines()) == 1 + 3 * len(cases)


def test_only_paired_observations_count(tmp_path):
    cases = compare.load_cases()
    sheet = tmp_path / 'eval.csv'
    with sheet.open('w', encoding='utf8', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(compare.FIELDS)
        for index, arm in enumerate(compare.ARMS):
            writer.writerow(['01', arm, int(index > 0), 1 + index, 0.02, '', '', ''])
        writer.writerow(['02', 'raw', 1, 100, 10, 1, 1, ''])
    report = compare.summarize(sheet, cases)
    assert report['matched'] == 1
    assert report['metrics']['usable']['raw'] == 0
    assert report['metrics']['usable']['lean'] == 1
    assert report['metrics']['cost_usd']['raw'] == 0.02
    assert report['metrics']['seconds']['lean'] == 3
    assert report['metrics']['edit_ok']['lean'] is None
    with sheet.open('a', encoding='utf8', newline='') as stream:
        csv.writer(stream).writerow(['01', 'raw', 1, 1, 0, '', '', ''])
    with pytest.raises(ValueError, match='duplicate'):
        compare.summarize(sheet, cases)

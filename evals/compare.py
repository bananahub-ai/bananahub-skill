"""Prepare and summarize matched, manually reviewed image trials. Never calls an API."""
import argparse
import csv
import json
import math
import random
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent
FIXTURES = {
    'headphones': 'product-white-bg/samples/sample-3.1-flash-01.png',
    'case': 'product-white-bg/samples/sample-gpt-image-2-01.png',
    'board': 'background-replace-edit/samples/sample-gpt-image-2-01.png',
}
ARMS = ('raw', 'legacy', 'lean')
FIELDS = ('id', 'arm', 'usable', 'seconds', 'cost_usd', 'text_ok', 'edit_ok', 'notes')


def load_cases():
    with (ROOT / 'cases.tsv').open(encoding='utf-8-sig', newline='') as stream:
        cases = list(csv.DictReader(stream, delimiter='\t'))
    if len({row['id'] for row in cases}) != len(cases):
        raise ValueError('Duplicate case ID')
    for row in cases:
        name = row['input']
        if name:
            row['input'] = str(Path('references/templates') / FIXTURES[name])
            if not (ROOT.parent / row['input']).is_file():
                raise ValueError(f"Missing source for {row['id']}")
        if not all(row[key] for key in ('id', 'brief', 'group', 'aspect', 'check')):
            raise ValueError('Incomplete case')
    return {row['id']: row for row in cases}


def prepare(path, cases):
    rows = [(key, arm) for key in cases for arm in ARMS]
    random.Random(42).shuffle(rows)
    with path.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(FIELDS)
        writer.writerows([key, arm, *([''] * (len(FIELDS) - 2))] for key, arm in rows)


def summarize(path, cases):
    trials = {}
    with path.open(encoding='utf-8-sig', newline='') as stream:
        for row in csv.DictReader(stream):
            key, arm = row['id'].zfill(2), row['arm']
            if key not in cases or arm not in ARMS or (key, arm) in trials:
                raise ValueError(f'Unknown or duplicate trial {key}/{arm}')
            for field in ('usable', 'text_ok', 'edit_ok'):
                if row[field] not in ('', '0', '1'):
                    raise ValueError(f'Expected 0, 1 or blank for {key}/{arm}/{field}')
            for field in ('seconds', 'cost_usd'):
                if row[field] != '':
                    number = float(row[field])
                    if not math.isfinite(number) or number < 0:
                        raise ValueError(f'Invalid {key}/{arm}/{field}')
            trials[key, arm] = row

    def matched(field):
        return [key for key in cases if all(trials.get((key, arm), {}).get(field) for arm in ARMS)]

    complete = matched('usable')
    report = {'cases': len(cases), 'matched': len(complete), 'metrics': {}}
    for field, agg in [('usable', lambda xs: sum(xs) / len(xs)), ('text_ok', lambda xs: sum(xs) / len(xs)),
                       ('edit_ok', lambda xs: sum(xs) / len(xs)), ('seconds', median), ('cost_usd', sum)]:
        keys = [key for key in matched(field) if key in complete]
        report['metrics'][field] = {'matched': len(keys), **{
            arm: round(agg([float(trials[key, arm][field]) for key in keys]), 6) if keys else None
            for arm in ARMS}}
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('prepare', 'summarize'))
    parser.add_argument('file', type=Path)
    args = parser.parse_args()
    try:
        cases = load_cases()
        if args.action == 'prepare':
            prepare(args.file, cases)
            print(f'{len(cases)} cases, {len(cases) * len(ARMS)} empty rows. No API calls.')
        else:
            print(json.dumps(summarize(args.file, cases), indent=2))
    except (ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))

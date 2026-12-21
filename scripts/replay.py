"""Recalculate the published aggregates from de-identified scored runs."""
import json
from pathlib import Path
from bench import summarize, compare, markdown

def replay():
    data=json.loads((Path(__file__).resolve().parents[1]/'evidence/runs.json').read_text())
    rows=data['rows']
    if len(rows)!=9 or {(r['case'],r['arm']) for r in rows}!={(i,a) for i in range(1,4) for a in 'abc'}:
        raise ValueError('Expected three complete triplets')
    for r in rows:
        if r['success']!=(r['answer_pass'] and r['compliant']) or r['success']!=(r['status']=='PASS'):
            raise ValueError('Inconsistent outcome')
    if sum(r['tokens'] for r in rows)!=data['costs']['children']['tokens']:
        raise ValueError('Token total mismatch')
    return markdown(dict(data,stats=summarize(rows),pairs=compare(rows)))

if __name__=='__main__':
    print(replay(),end='')

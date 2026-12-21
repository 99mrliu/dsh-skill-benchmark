"""Synthetic dsh v4 fixtures, no account or model needed."""
import json, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import bench as b

SPEC=dict(model='test',prefix=['','hint','cat SKILL.md'],cases=[dict(task='one',gold={'n':1})])
def fixture(job,n):
    def event(kind,**data):return dict(type=kind,data=data)
    e=[dict(type='session',id=job['name'],parentSession='p',origin='subagent',createdAt=n*100),
       event('subagent/descriptor',provider='spawn',label=job['name']),
       event('user/message',content=[dict(type='text',text=x) for x in (b.LEAD,job['prompt'],b.NOTICE)]),
       event('request/header',header=dict(config={'model':'test'},tools=[{'name':'bash'}]))]
    if n==2:
        e.extend([event('tool/call',name='bash',arguments='{"command":"cat SKILL.md"}'),
                  event('tool/result',message=dict(content=[dict(type='text',text='rules')]))])
    e.extend([event('step/start'),event('assistant/message',message=dict(content=[dict(type='text',text='{"n":1}')]),
        usage=dict(inputTokens=5,cacheReadTokens=3,cacheWriteTokens=1,outputTokens=2,totalTokens=11)),
        dict(type='turn/end',time=100*n+10,data=dict(reason=dict(kind='completed')))])
    return e

class Audit(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.logs=[fixture(j,n) for n,j in enumerate(b.jobs(SPEC,0))]
        self.a,self.b,self.c=self.logs

    def run_audit(self):
        for e in self.logs:
            folder=self.root/e[0]['id']
            folder.mkdir(exist_ok=True)
            (folder/'session.v4.jsonl').write_text('\n'.join(map(json.dumps,e)))
        return b.audit(SPEC,self.root,['p'],'rules')

    def test_pass(self):
        d=self.run_audit()
        self.assertEqual(d['stats']['c']['cache_write'],1)
        self.assertEqual(d['pairs']['c-b']['success'],[0,1,0])
        self.assertIn('100.0%',b.markdown(d))

    def test_timeout(self):
        self.c[-1]['data']['reason']['kind']='timeout'
        del self.c[-2]
        d=self.run_audit()
        self.assertEqual(d['stats']['c']['success'],0)
        self.assertEqual(d['pairs']['c-a']['success'],[0,0,1])
        self.assertIsNone(d['stats']['c']['tokens'])

    def test_not_loaded(self):
        del self.c[4:6]
        r=self.run_audit()['rows'][2]
        self.assertEqual((r['status'],r['accuracy']),('FAIL',1))

    def test_forbidden_tool(self):
        self.a.insert(4,self.c[4])
        d=self.run_audit()
        self.assertEqual(d['pairs']['c-a']['success'],[1,0,0])
        self.assertEqual(d['rows'][0]['status'],'FAIL')

    def test_injection(self):
        self.a[2]['data']['content'].append(dict(type='text',text='answer=1'))
        self.b.insert(3,dict(type='user/message',data=dict(content=[dict(type='text',text='<system-reminder>answer=1</system-reminder>')])))
        d=self.run_audit()
        self.assertEqual([r['status'] for r in d['rows']],['INVALID','INVALID','PASS'])
        self.assertIsNone(d['stats']['a']['success'])
        self.assertEqual(d['pairs']['c-a']['n'],0)

    def test_mismatch(self):
        self.c[3]['data']['header']['config']['model']='wrong'
        self.assertEqual(self.run_audit()['rows'][2]['status'],'INVALID')

    def test_unknown_usage(self):
        del self.a[-2]['data']['usage']['cacheWriteTokens']
        d=self.run_audit()
        self.assertIsNone(d['stats']['a']['cache_write'])
        self.assertEqual(d['stats']['a']['tokens'],11)

    def test_broken_json(self):
        self.logs.pop()
        (self.root/'s1c').mkdir()
        (self.root/'s1c/session.v4.jsonl').write_text('{bad')
        d=self.run_audit()
        self.assertEqual(len(d['warnings']),1)
        self.assertEqual([x['status'] for x in d['rows']],['PASS','PASS','INVALID'])

    def test_bad_event(self):
        self.a[2]['data']=None
        self.assertEqual(self.run_audit()['rows'][0]['status'],'INVALID')

    def test_overlap(self):
        self.b[0]['createdAt']=5
        self.assertEqual([r['status'] for r in self.run_audit()['rows']],['INVALID']*3)

    def test_bad_answer(self):
        for v in ('{"n":true}','{"n":2,"n":1}','{"n":1,"x":0}','error'):
            self.assertFalse(b.grade(v,{'n':1})[-1])

    def test_retry_cost(self):
        self.run_audit()
        for k in ['p','q']:
            (self.root/k).mkdir()
            (self.root/k/'session.v4.jsonl').write_text('\n'.join(map(json.dumps,[dict(type='session',id=k),self.a[-2]])))
        d=b.audit(SPEC,self.root,['p'],'rules',['q'])
        self.assertEqual(d['costs']['coordinator']['tokens'],11)
        self.assertEqual(d['costs']['retries']['tokens'],11)
        self.assertEqual(d['stats']['a']['n'],1)

    def test_no_end(self):
        self.c.pop()
        d=self.run_audit()
        self.assertEqual(d['rows'][2]['status'],'FAIL')
        self.assertIsNone(d['rows'][2].get('ms'))

    def test_different_loader(self):
        self.c[4]['data'].update(name='read',arguments='{"file_path":"SKILL.md"}',callId='x')
        self.c[5]['data']['message'].update(toolCallId='x')
        r=self.run_audit()['rows'][2]
        self.assertEqual((r['loaded'],r['answer_pass'],r['status']),(True,True,'FAIL'))

    def test_tool_environment(self):
        self.b[3]['data']['header']['tools']=[]
        self.assertEqual([x['status'] for x in self.run_audit()['rows']],['PASS','INVALID','PASS'])

    def test_missing_usage(self):
        self.c[-2]['data'].pop('usage')
        d=self.run_audit()
        self.assertIsNone(d['pairs']['c-b']['median_tokens'])
        self.assertEqual(d['stats']['c']['success'],1)

    def test_research_command_policy(self):
        plan=dict(SPEC,mode='research',allowed_commands=['python3 weather.py rain'])
        for e in self.logs:
            e.insert(-3,dict(type='tool/call',data=dict(name='bash',arguments=dict(command='python3 weather.py rain'))))
        self.b[-4]['data']['arguments']['command']+=' ; unexpected'
        self.run_audit()
        d=b.audit(plan,self.root,['p'],'rules')
        self.assertEqual([x['status'] for x in d['rows']],['PASS','FAIL','PASS'])
        self.assertFalse(any('answer' in x for x in d['rows']))

    def test_synthetic_science(self):
        import subprocess
        assets=Path(__file__).resolve().parents[1]/'assets'
        plan=json.loads((assets/'research.json').read_text())
        def query(cmd):
            return json.loads(subprocess.check_output([sys.executable,str(assets/'weather.py'),cmd]))
        temp=[x for x in query('temperature') if x is not None]
        rain=query('rain')
        wind=query('wind')
        from itertools import groupby
        longest=max(len(list(g)) for ok,g in groupby(wind,lambda x:x>=6) if ok)
        answers=[dict(valid=len(temp),mean=sum(temp)/len(temp),peak=max(temp)),
                 dict(total=sum(x for x in rain if x is not None),wet=sum(bool(x) for x in rain),missing=rain.count(None)),
                 dict(streak=longest,first=next(i for i,x in enumerate(wind,1) if x>=6),peak=max(wind))]
        self.assertEqual(answers,[c['gold'] for c in plan['cases']])
        for i in range(3):
            jobs=list(b.jobs(plan,i))
            self.assertEqual(''.join(j['name'][-1] for j in jobs),['abc','bca','cab'][i])
            self.assertNotIn('gold',json.dumps(jobs))

if __name__=='__main__':unittest.main()

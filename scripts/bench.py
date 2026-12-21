"""Small dsh v4 audit. Only execute trusted code. Logs and answers are untrusted data."""
import argparse, hashlib, json, re, subprocess
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median

FIELDS = dict(tokens='totalTokens', uncached='inputTokens', output='outputTokens',
              cache='cacheReadTokens', cache_write='cacheWriteTokens')
MEASURES = ['success','accuracy',*FIELDS,'requests','ms']
NOTICE = ('Your final answer is delivered automatically if your parent is still online. '
          'Include the result and relevant evidence in that answer; the parent does not receive your full transcript, tool output, or reasoning. '
          'If your last action is a message to your parent, the completion notice omits your final answer; include the result and relevant evidence in that message.')
LEAD = 'Agent lead sent a message: '
DISPATCH = '按数组逐个启动全新 subagent，当前模型，不 fork，逐字复制每个对象，不能增删 prompt。每次启动立刻 wait_agent 收到最终答复再派下一个。只负责派发，结束仅答 DONE。'

def digest(x):
    return hashlib.sha256(x.encode()).hexdigest()

def jobs(spec,i):
    for j in range(3):
        k=(i+j)%3
        name=f's{i+1}{"abc"[k]}'
        yield dict(name=name,description=name,prompt='\n'.join(filter(None,[spec['prefix'][k],spec['cases'][i]['task']])))

def blocks(e,t):
    return [x['data'] for x in e if x.get('type')==t]

def cost(e):
    usage=[m.get('usage') or {} for m in blocks(e,'assistant/message')]
    def total(key):
        nums=[u.get(key) for u in usage]
        return sum(nums) if nums and all(type(n) is int and n>=0 for n in nums) else None
    m={k:total(v) for k,v in FIELDS.items()}
    m['requests']=len(blocks(e,'step/start')) or len(usage) or None
    if m['requests']!=len(usage):
        m.update(dict.fromkeys(FIELDS))
    parts=[m[k] for k in FIELDS if k!='tokens']
    if m['tokens'] is not None and (sum(x or 0 for x in parts)>m['tokens'] or
            (None not in parts and sum(parts)!=m['tokens'])):
        m.update(dict.fromkeys(FIELDS))
        m['usage_warning']='inconsistent'
    return m

def index(root):
    sessions=defaultdict(list)
    warnings=[]
    for f in sorted(root.glob('*/session.v4.jsonl*')):
        e=[]
        try:
            raw=subprocess.check_output(['zstd','-dc',str(f)],stderr=subprocess.DEVNULL) if f.suffix in ('.zstd','.zst') else f.read_bytes()
            for line in raw.splitlines():
                if line.strip():
                    x=json.loads(line)
                    if not isinstance(x,dict): raise ValueError()
                    e.append(x)
            if any(not isinstance(x.get('type'),str) for x in e):raise ValueError()
            if not e or e[0].get('type')!='session' or not isinstance(e[0].get('id'),str): raise ValueError()
            sessions[e[0]['id']].append(e)
        except (ValueError,OSError,subprocess.SubprocessError):
            warnings.append(f.parent.name+'/'+f.name)
    return sessions,warnings

def check_messages(e,prompt):
    msgs=blocks(e,'user/message')
    if not msgs: return False
    def texts(m):
        return [b['text'] for b in m['content'] if b.get('type')=='text' and set(b)=={'type','text'}]
    first=texts(msgs[0])
    if len(first)!=len(msgs[0]['content']) or first not in ([prompt],[LEAD,prompt],[LEAD,prompt,NOTICE]): return False
    seen=set()
    for m in msgs[1:]:
        if len(m['content'])!=1 or len(texts(m))!=1:return False
        t=texts(m)[0]
        kind=next((k for k in ('The following information describes your current session:', 'A skill is a reusable set of task-specific instructions.') if t.startswith('<system-reminder>\n'+k)),None)
        if not kind or kind in seen or not t.endswith('</system-reminder>') or t.count('</system-reminder>')!=1:return False
        seen.add(kind)
    return True

def strict_object(pairs):
    if len(dict(pairs))!=len(pairs):raise ValueError()
    return dict(pairs)

def grade(raw,gold):
    try: ans=json.loads(raw,object_pairs_hook=strict_object)
    except ValueError: ans=None
    def canon(v):return json.dumps(v,sort_keys=True,ensure_ascii=False)
    hits={k:isinstance(ans,dict) and k in ans and canon(ans[k])==canon(v) for k,v in gold.items()}
    return ans,hits,all(hits.values()) and set(ans)==set(gold)

def invalidate(r,why):
    r['status']='INVALID'
    r['success']=None
    r['reasons'].append(why)

def inspect_run(r,e,job,spec,gold,skill):
    h=e[0]
    r.update(id=h['id'],start=h.get('createdAt'),**cost(e))
    desc=blocks(e,'subagent/descriptor')
    if h.get('origin')!='subagent' or h.get('isSeeded') or not desc or desc[0].get('provider')!='spawn':
        invalidate(r,'not_fresh_spawn')
    if not check_messages(e,job['prompt']):invalidate(r,'prompt_or_extra_message')
    headers=[d['header'] for d in blocks(e,'request/header')]
    if not headers:
        selection=blocks(e,'model/selection')
        if not selection or selection[0].get('model')!=spec['model'] or ('provider' in spec and selection[0].get('provider')!=spec['provider']):
            invalidate(r,'missing_config')
        else:r['config_warning']='selection_only'
    for hdr in headers:
        cfg=hdr['config']
        if any(cfg.get(k)!=spec[k] for k in ('model','provider','reasoningEffort') if k in spec):
            invalidate(r,'config_mismatch')
        fp=digest(json.dumps([cfg,sorted(t['name'] for t in hdr['tools'])],sort_keys=True))
        if r.setdefault('environment',fp)!=fp:invalidate(r,'environment_changed')
    ends=[x for x in e if x['type']=='turn/end']
    reason=ends[-1]['data']['reason']['kind'] if ends else 'unfinished'
    if len(ends)>1 or len(blocks(e,'turn/start'))>1:invalidate(r,'multiple_turns')
    if not ends:r['reasons'].append('no_end_record')
    r['end']=ends[-1].get('time') if ends else None
    if r['start'] is not None and r['end'] is not None:r['ms']=r['end']-r['start']
    r['termination']=reason
    if reason!='completed':r['reasons'].append(reason)
    calls=blocks(e,'tool/call')
    results=blocks(e,'tool/result')
    r['tool_chars']=[sum(len(b.get('text','')) for b in t['message']['content']) for t in results]
    r['tools']=[c['name'] for c in calls]
    commands=[]
    loaded=False
    cli=False
    custom=spec.get('mode')=='research'
    for i,c in enumerate(calls):
        args=c.get('arguments',{})
        if isinstance(args,str):args=json.loads(args)
        cmd=args.get('command','').strip()
        if c['name']=='bash':commands.append(cmd)
        if c['name']=='bash' and cmd=='cat SKILL.md' and r['arm']=='c' and i==0:
            for j,res in enumerate(results):
                m=res['message']
                if (m.get('toolCallId')==c['callId'] if c.get('callId') else j==i) and not m.get('isError'):
                    loaded=any(b.get('text','').strip()==skill.strip() for b in m['content'])
        elif c['name']=='read' and args.get('file_path') in ('SKILL.md','./SKILL.md') and r['arm']=='c' and i==0:
            for res in results:
                m=res['message']
                if c.get('callId') and m.get('toolCallId')==c['callId'] and not m.get('isError'):
                    loaded=any(skill.strip() in re.sub(r'(?m)^\d+: ','',b.get('text','')) for b in m['content'])
            r['reasons'].append('wrong_loader')
        elif custom and c['name']=='bash' and cmd in spec['allowed_commands']:
            cli=True
        elif custom and c['name']=='send_message' and i==len(calls)-1 and args.get('agent',args.get('target')) in ('lead','parent'):
            pass
        else:r['reasons'].append('tool_violation')
    if custom:
        r['help_calls']=sum(x.count('--help') for x in commands)
        r['cli_invocations']=sum(x in spec['allowed_commands'] for x in commands)
        r['command_hashes']=[digest(x) for x in commands]
        if not cli or len(commands)>6:r['reasons'].append('cli_budget_or_missing')
    r['loaded']=loaded
    if r['arm']=='c' and not loaded:r['reasons'].append('skill_not_loaded')
    msgs=blocks(e,'assistant/message')
    raw=''.join(x['text'] for x in msgs[-1]['message']['content'] if x.get('type')=='text') if msgs else ''
    _,r['hits'],correct=grade(raw,gold)
    r['answer_pass']=correct
    r['accuracy']=mean(r['hits'].values())
    r['compliant']=not r['reasons']
    if not correct:r['reasons'].append('wrong_or_missing_answer')
    r['reasons']=list(dict.fromkeys(r['reasons']))
    if r['status']!='INVALID':
        r['success']=not r['reasons']
        r['status']='PASS' if r['success'] else 'FAIL'

def summarize(rows):
    stats={}
    for k in 'abc':
        group=[r for r in rows if r['arm']==k]
        valid=[r for r in group if r['status']!='INVALID']
        s=dict(counts=dict(Counter(r['status'] for r in group)),n=len(valid),known={})
        for m in MEASURES+['answer_pass']:
            vs=[r[m] for r in valid if r.get(m) is not None]
            s['known'][m]=len(vs)
            s[m]=mean(vs) if vs and len(vs)==len(valid) else None
        stats[k]=s
    return stats

def compare(rows):
    pairs={}
    for k in 'ab':
        ds=[]
        for i in sorted(set(r['case'] for r in rows)):
            arms={r['arm']:r for r in rows if r['case']==i and r['status']!='INVALID'}
            if k not in arms or 'c' not in arms:continue
            a,c=arms[k],arms['c']
            ds.append(dict(case=i,**{m:c[m]-a[m] if None not in (a.get(m),c.get(m)) else None for m in MEASURES}))
        vs=[d['tokens'] for d in ds if d['tokens'] is not None]
        pairs['c-'+k]=dict(n=len(ds),deltas=ds,median_tokens=median(vs) if vs else None,token_pairs=len(vs),
            **{m:[sum((d[m]>0)-(d[m]<0)==j for d in ds) for j in (1,0,-1)] for m in ['success','accuracy']})
    return pairs

def audit(spec,root,parents,skill,retries=()):
    sessions,warnings=index(root)
    groups=defaultdict(list)
    for batch in sessions.values():
        for e in batch:
            pid=e[0].get('parentSession')
            if isinstance(pid,str):groups[pid].append(e)
    rows=[]
    timing=[]
    extra=[]
    for i,parent in enumerate(parents):
        planned=list(jobs(spec,i))
        children=sorted(groups[parent],key=lambda e:str(e[0].get('createdAt','')))
        slots=defaultdict(list)
        for n,e in enumerate(children):
            labels=blocks(e,'subagent/descriptor')
            label=labels[0].get('label','') if labels and isinstance(labels[0],dict) else ''
            match=[j for j in planned if j['name']==label]
            if not match:
                try:match=[j for j in planned if check_messages(e,j['prompt'])]
                except (KeyError,TypeError,ValueError,AttributeError):pass
            if not match and n<len(planned):match=[planned[n]]
            if match:slots[match[0]['name']].append(e)
            else:extra.append(e[0]['id'])
        batch=[]
        for job in planned:
            group=slots[job['name']]
            r=dict(name=job['name'],case=i+1,arm=job['name'][-1],parent=parent,status='PENDING',reasons=[])
            batch.append(r)
            if len(group)!=1:
                r['ids']=[x[0]['id'] for x in group]
                invalidate(r,'duplicate_or_missing_child')
                continue
            e=group[0]
            try:
                inspect_run(r,e,job,spec,spec['cases'][i]['gold'],skill)
                if len(sessions[e[0]['id']])!=1:invalidate(r,'duplicate_session')
                if not isinstance(r.get('start'),int) or r.get('ms',0)<0 or (r['termination']=='completed' and not isinstance(r.get('end'),int)):invalidate(r,'bad_time')
                r['handoff']=r.get('end')
                if spec.get('mode')=='research' and r.get('tools',[])[-1:]==['send_message']:
                    result=[x for x in e if x['type']=='tool/result']
                    if result and 'message delivered to agent lead' in str(result[-1]['data']):
                        r['handoff']=result[-1]['time']
            except (KeyError,IndexError,TypeError,ValueError,AttributeError,ArithmeticError):
                invalidate(r,'malformed_event')
        if len(children)>3 or (len(children)==3 and all(r.get('id') for r in batch) and any(r.get('id')!=e[0]['id'] for r,e in zip(batch,children))):
            for r in batch:invalidate(r,'extra_child_or_wrong_order')
        for l,r in zip(batch,batch[1:]):
            if all(type(x) is int for x in (l.get('end'),r.get('start'),l.get('handoff'))) and l['end']>r['start']:
                timing.append(dict(case=i+1,from_arm=l['arm'],to_arm=r['arm'],overlap_ms=l['end']-r['start'],after_delivery=l['handoff']<=r['start']))
                if l['handoff']>r['start']:
                    for item in batch:invalidate(item,'parallel_execution')
        rows.extend(batch)
    environments=Counter(r['environment'] for r in rows if 'environment' in r and r['status']!='INVALID')
    if len(environments)>1:
        for r in rows:
            if environments[r.get('environment')]*2<=sum(environments.values()):invalidate(r,'mixed_environment')
    sha=digest(skill)
    if spec.get('skill_sha256',sha)!=sha:
        for r in rows:
            if r['arm']=='c':invalidate(r,'changed_skill')
    for r in rows:
        if r['status']=='INVALID':
            r['compliant']=False

    excluded={r['case'] for r in rows if not r.get('compliant')}
    clean=[r for r in rows if r['case'] not in excluded]
    def budget(ids):
        parts=[]
        for sid in ids:
            try: parts.append(cost(sessions[sid][0])['tokens'] if len(sessions[sid])==1 else None)
            except (KeyError,TypeError,AttributeError):parts.append(None)
        return dict(tokens=sum(parts) if None not in parts else None,known=sum(v or 0 for v in parts),missing=parts.count(None),sessions=len(parts))
    return dict(skill_sha256=sha,model=spec['model'],mode=spec.get('mode','quick'),loading='forced',
        stats=summarize(rows),compliant_only=summarize(clean),pairs=compare(rows),rows=rows,
        timing=timing,warnings=warnings,extra=extra,
        costs=dict(coordinator=budget(parents),children=budget([e[0]['id'] for p in parents for e in groups[p]]),
                   retries=budget([sid for p in retries for sid in [p]+[e[0]['id'] for e in groups[p]]])))

def markdown(data):
    def fmt(x,pct=False):
        if x is None:return '未知'
        return f'{x:.1%}' if pct else (f'{x:,.0f}' if int(x)==x else f'{x:,.1f}')
    s=data['stats']
    lines=['# DSH Skill Benchmark', '',f"模型 {data['model']} · {data['mode']} · Forced Loading",'',
           '|指标|Baseline|Prompt|Skill|','|---|---:|---:|---:|']
    for k in ['PASS','FAIL','INVALID']:
        lines.append('|'+k+'|'+'|'.join(str(x['counts'].get(k,0)) for x in s.values())+'|')
    lines.append('|整题答案通过率|'+'|'.join(fmt(x['answer_pass'],True) for x in s.values())+'|')
    for k,label in zip(MEASURES,['成功率','字段准确率','平均总 Token','非缓存输入','输出','缓存读','缓存写','平均请求数','平均毫秒']):
        lines.append('|'+label+'|'+'|'.join(fmt(x[k],k in ('accuracy','success')) for x in s.values())+'|')
    lines+=['','成功率（每格 5 个百分点）','', '```text']
    for label,x in zip(['Baseline','Prompt','Skill'],s.values()):
        n=round(20*(x['success'] or 0))
        lines.append(f"{label:9} "+('█'*n+'░'*(20-n) if x['n'] else ' '*20)+' '+fmt(x['success'],True))
    lines+=['```','','|比较|可比题|成功胜/平/负|准确率胜/平/负|Token 差中位数|有效成本对|','|---|---:|---|---|---:|---:|']
    for k,x in data['pairs'].items():
        lines.append('|'+k.upper()+'|'+str(x['n'])+'|'+'|'.join('/'.join(map(str,x[m])) for m in ('success','accuracy'))+'|'+fmt(x['median_tokens'])+'|'+str(x['token_pairs'])+'|')
    lines+=['','FAIL 计入分母。INVALID 仅从涉及该样本的统计中排除。字段准确率独立于工具合规。成本含失败，缺项不补零。','','## 开发建议','']
    a,b,c=[x['success'] for x in s.values()]
    if None in (a,b,c) or any(x['counts'].get('INVALID') for x in s.values()) or data['warnings']:decision='先核对无效样本和日志，再判断是否投入。'
    elif max(a,b,c)==0:decision='先复查真值、工具和任务可行性。'
    elif any('wrong_loader' in r['reasons'] for r in data['rows']):decision='先检查加载方式是否属于产品要求，单列答案质量与协议遵循率。'
    elif c<max(a,b):decision='先定位 Skill 退步的题目，区分加载失败与答案错误。'
    elif c>b and c>a:decision='用留出题复查 Skill 独有收益，逐条删减规则验证贡献。'
    elif a<b==c:decision='优先验证短提示能否稳定替代完整 Skill。'
    elif data['pairs']['c-b']['median_tokens'] is not None and data['pairs']['c-b']['median_tokens']>0:decision='成功率未提升，优先精简加载和工具返回。'
    else:decision='暂缓扩展，先核验成功题的配对成本及重复性。'
    lines+=[decision+' 这是探索性判断。','','## 样本明细','','|样本|状态|原因|Token|','|---|---|---|---:|']
    for r in data['rows']:
        lines.append(f"|{r['name']}|{r['status']}|{', '.join(r['reasons']) or '—'}|{fmt(r.get('tokens'))}|")
    lines+=['','## 开销','']
    for k,v in data['costs'].items():
        lines.append(f"- {k} 共 {v['sessions']} 个会话，{fmt(v['tokens'])} Token，缺失 {v['missing']} 个。")
    lines+=['',f"读取异常 {len(data['warnings'])} 个，时间重叠 {len(data['timing'])} 次。详见 JSON。重试只统计显式登记的父会话及其子会话。"]
    return '\n'.join(lines)+'\n'

def main():
    p=argparse.ArgumentParser()
    p.add_argument('spec',type=Path)
    p.add_argument('--audit',nargs='+')
    p.add_argument('--retry',nargs='*',default=[])
    p.add_argument('--root',type=Path)
    p.add_argument('--skill',type=Path,default=Path('SKILL.md'))
    p.add_argument('--markdown',type=Path)
    a=p.parse_args()
    spec=json.loads(a.spec.read_text())
    if not spec.get('cases') or len(spec['prefix'])!=3 or spec.get('mode','quick') not in ('quick','research'):p.error('invalid plan')
    for c in spec['cases']:
        if not isinstance(c.get('gold'),dict) or not c['gold']:p.error('empty rubric')
    if spec.get('mode')=='research' and (not isinstance(spec.get('allowed_commands'),list) or not spec['allowed_commands']):
        p.error('research mode requires allowed_commands')
    if not a.audit:
        for i in range(len(spec['cases'])):print(DISPATCH+json.dumps(list(jobs(spec,i)),ensure_ascii=False))
        return
    ids=a.audit+a.retry
    if not a.root or not a.root.is_dir() or len(a.audit)!=len(spec['cases']) or len(set(ids))!=len(ids):
        p.error('specify log root, one unique parent per case and separate retry IDs')
    skill=a.skill.read_text()
    if not skill.strip():p.error('empty skill')
    data=audit(spec,a.root,a.audit,skill,a.retry)
    if a.markdown:a.markdown.write_text(markdown(data))
    print(json.dumps(data,ensure_ascii=False,indent=2))

if __name__=='__main__':main()

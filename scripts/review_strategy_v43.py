"""Audit research ledgers, build portable artifacts and explain paper eligibility."""
import argparse,csv,json
from pathlib import Path
import strategy_v43 as v
import check_strategy_v43 as c
from check_strategy_v4 import write

def issues(m):
    if not m:return ['no_history']
    problems=[]
    if m['unknown']:problems.append('unresolved_execution')
    if m['entries']<v.MIN_TEST:problems.append('small_sample')
    if m['winRate'] is None or m['winRate']<v.TARGET:problems.append('win_rate')
    if m['fullRate'] is None or m['fullRate']<v.TARGET:problems.append('full_2R_rate')
    for key in ('netUsd','stressUsd'):
        if m[key] is None or m[key]<=0:problems.append(key)
    return problems

def screening(studies):
    """Diagnostics remain visible even if the historical paper gate rejected a rule."""
    reasons={}
    for name in ('dev','rep','walk'):
        study=studies.get(name,{})
        m=study.get('result',study).get('metrics')
        reasons[name]=issues(m)
    if studies.get('dev',{}).get('locked')!=studies.get('rep',{}).get('locked'):
        reasons['rep'].append('different_rule')
    passed=not any(reasons.values())
    return dict(decision='paper_review' if passed else 'WAIT',reasons=reasons,
                productionApproved=False)

def audit(rows,metrics):
    if v.metrics(rows)!=metrics:raise ValueError('aggregate mismatch')
    last={};sleeve={coin:25. for coin in v.COINS}
    for r in sorted(rows,key=lambda x:x['entryTime']):
        coin=r['coin'];d=1 if r['side']=='LONG' else -1
        if coin not in sleeve or sleeve[coin] is None or last.get(coin,0)>r['entryTime']:raise ValueError('overlap or blocked sleeve')
        if r['riskUsd']>min(1.,.04*sleeve[coin])+1e-9 or r['margin']>.80*sleeve[coin]+1e-9:
            raise ValueError('position limits')
        if not (r['plannedRR']>=2 and r['entryTime']<r['knownBy']<=r['start']+r['horizon']*v.H):
            raise ValueError('RR or timing')
        last[coin]=r['knownBy']
        if r['status']!='closed':
            sleeve[coin]=None
            continue
        entry=r['entry']*(1+d*.0002);exit_price=r['exit']*(1-d*.0002)
        net=r['quantity']*(d*(exit_price-entry)-.0005*(entry+exit_price))+r['fundingUsd']
        if abs(net-r['netUsd'])>1e-6:raise ValueError('execution accounting')
        sleeve[coin]+=r['netUsd']
    return sleeve

FIELDS='study coin side setup horizon start entryTime exitBar knownBy entry stop target exit plannedRR status reason riskUsd entryNotional quantity margin feeUsd fundingUsd beforeFundingUsd netUsd realizedR oiChange reserve stressUsd'.split()
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path);parser.add_argument('output',type=Path)
    args=parser.parse_args();dest=args.output;dest.mkdir(parents=True,exist_ok=True)
    studies={}
    for name in ('dev','rep','walk'):
        path=args.root/(name+'43.json')
        data=json.loads(path.read_text())
        if name=='dev':development_hash=c.digest(data)
        if name=='rep' and data['developmentDigest']!=development_hash:raise ValueError('mismatched study')
        rows=data.pop('trades');metrics=data.get('result',data)['metrics']
        balances=audit(rows,metrics)
        if balances!=data.get('result',data)['balances']:raise ValueError('ending balances')
        with (dest/('strategy-v43-'+name+'.csv')).open('w',newline='') as f:
            w=csv.DictWriter(f,fieldnames=FIELDS,extrasaction='ignore',lineterminator='\n');w.writeheader()
            for row in rows:
                item=dict(row,study=name)
                for k in ('start','entryTime','exitBar','knownBy'):
                    if k in row:item[k]=c.iso(row[k])
                w.writerow(item)
        data['reportSha256']=c.hashlib.sha256(path.read_bytes()).hexdigest()
        data['sumKnownR']=sum(r.get('realizedR',0) for r in rows)
        studies[name]=data
    studies['notes']=['Separate simulation ledgers. Walk reuses dates. Do not sum across studies.','No exchange account or live orders. All price levels before simulated slippage.','Dates in Moscow, end excluded. Earlier periods have reduced independent timeframe coverage.','Aggregate net and drawdown null with unknown outcomes. Wilson intervals are descriptive.']
    (dest/'strategy-v43-history.json').write_text(json.dumps(studies,indent=2,ensure_ascii=False,allow_nan=False)+'\n')
    result=screening(studies)
    result['walkDecisions']=[dict(start=r['start'],reasons=issues(r.get('training')),
                                   decision='WAIT' if issues(r.get('training')) else 'paper_review')
                             for r in studies['walk']['periods']]
    write(dest/'strategy-v43-screen.json',result)
    print(result)
if __name__=='__main__':main()

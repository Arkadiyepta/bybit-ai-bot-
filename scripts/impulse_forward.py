"""Prospective comparison on five-minute sampled alerts. JSONL append-only; no orders."""
import argparse, json, statistics, time, urllib.parse, urllib.request
from pathlib import Path
BASE=Path(__file__).parent
JOURNAL=BASE/'impulse-forward.jsonl'
API='https://fapi.binance.com'
MIN=60000; COST=.0014; STOP=.0075; R=STOP+COST; TARGET=2*R+COST

def get(path,params={}):
 return json.load(urllib.request.urlopen(API+path+('?' + urllib.parse.urlencode(params) if params else ''),timeout=10))
def append(o):
 with JOURNAL.open('a') as f:f.write(json.dumps(o,separators=(',',':'))+'\n')
def read():
 if not JOURNAL.exists():return []
 return [json.loads(x) for x in JOURNAL.read_text().splitlines() if x.strip()]
def server_now():return int(get('/fapi/v1/time')['serverTime'])
def as_bar(x):return (int(x[0]),*[float(y) for y in x[1:5]],float(x[7]))
def open_plan(symbol):
 a=get('/fapi/v1/klines',{'symbol':symbol,'interval':'5m','limit':14});now=server_now();a=[as_bar(x) for x in a if int(x[6])<now]
 if len(a)<13:return 'insufficient data'
 b=a[-1];closed=b[0]+5*MIN
 if not 0<=now-closed<=120000:return 'stale alert'
 d=1 if b[4]>b[1] else -1;move=d*(b[4]/b[1]-1);ratio=b[5]/statistics.median(x[5] for x in a[-13:-1]);major=symbol in ('BTCUSDT','ETHUSDT')
 if move<(.01 if major else .02) or ratio<2:return 'not eligible'
 key=f'{symbol}:{closed}'
 old=read()
 if any(x.get('id')==key for x in old):return 'already exists'
 settled={x['id'] for x in old if x['kind']=='settled'}
 if any(x['kind']=='plan' and x['symbol']==symbol and x['id'] not in settled for x in old):return 'prior plan pending'
 now=server_now();entry_after=((now+MIN-1)//MIN)*MIN + MIN # one full minute publication buffer
 obj={'kind':'plan','id':key,'symbol':symbol,'bar_closed_ms':closed,'issued_ms':now,'entry_after_ms':entry_after,'direction':d,'reference':b[4],'origin':b[1],'volume_ratio':ratio,'move':move,'stop_move':STOP,'target_move':TARGET,'cost':COST,'mode':'fixed_v1_sampled'}
 append(obj);return obj

def result(a,j,d):
 entry=a[j][1];sl=entry*(1-d*STOP);tp=entry*(1+d*TARGET)
 for k in range(j,j+15):
  _,o,h,l,c,v=a[k];s=l<=sl if d>0 else h>=sl;t=h>=tp if d>0 else l<=tp
  if s and t:return {'status':'ambiguous','entry':entry,'entry_ms':a[j][0],'exit_ms':a[k][0]}
  if s:exit_price=min(o,sl) if d>0 else max(o,sl);reason='SL'
  elif t:exit_price=tp;reason='TP'
  elif k==j+14:exit_price=c;reason='TIME'
  else:continue
  return {'status':reason,'entry':entry,'entry_ms':a[j][0],'exit':exit_price,'exit_ms':a[k][0],'net_r':(d*(exit_price/entry-1)-COST)/R}

def settle():
 log=read();done={x['id'] for x in log if x['kind']=='settled'};now=server_now();outputs=[]
 for p in log:
  if p['kind']!='plan' or p['id'] in done:continue
  start=p['entry_after_ms'];end=start+18*MIN
  if now<end:continue
  raw=get('/fapi/v1/klines',{'symbol':p['symbol'],'interval':'1m','startTime':start,'endTime':end-1,'limit':18});a=sorted(as_bar(x) for x in raw)
  if len(a)!=18 or [x[0] for x in a]!=[start+i*MIN for i in range(18)]:continue
  d=p['direction'];ref=p['reference'];origin=p['origin'];j=None
  for k in range(3):
   x=a[k];touch=x[3]<=ref if d>0 else x[2]>=ref;hold=d*(x[4]-ref)>=0
   if d*(x[4]-origin)<0:break
   if touch and hold:
    if 0<=d*(a[k+1][1]/ref-1)<=.0035:j=k+1
    break
  obj={'kind':'settled','id':p['id'],'symbol':p['symbol'],'settled_ms':now,'immediate':result(a,0,d),'retest':result(a,j,d) if j is not None else {'status':'no_entry'}};append(obj);outputs.append(obj)
 return outputs
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('symbols',nargs='*');args=p.parse_args();print(json.dumps({'settled':settle(),'new':[open_plan(s) for s in args.symbols]},ensure_ascii=False))

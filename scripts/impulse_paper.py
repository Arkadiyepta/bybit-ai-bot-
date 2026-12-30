"""Historical exploratory screening, no real orders; all entries after observed bar close."""
import argparse, concurrent.futures as cf, json, statistics, urllib.request, urllib.parse, datetime, time
BASE='https://fapi.binance.com'
FEE=.0005; SLIP=.0002; COST=2*(FEE+SLIP); HORIZON=15

def get(path,params={}):
 return json.load(urllib.request.urlopen(BASE+path+('?' + urllib.parse.urlencode(params) if params else ''),timeout=14))
def universe():
 info=get('/fapi/v1/exchangeInfo');allowed={x['symbol'] for x in info['symbols'] if x['status']=='TRADING' and x['quoteAsset']=='USDT' and x['contractType']=='PERPETUAL'}
 return [x['symbol'] for x in sorted(get('/fapi/v1/ticker/24hr'),key=lambda x:float(x['quoteVolume']),reverse=True) if x['symbol'] in allowed][:30]
def fetch(symbol,start,end):
 a=get('/fapi/v1/klines',{'symbol':symbol,'interval':'1m','startTime':start-60*60000,'endTime':end-1,'limit':1000})
 a=[(int(x[0]),*[float(y) for y in x[1:5]],float(x[7])) for x in a];a.sort()
 if len(a)!=(end-start)//60000+60 or any(a[i+1][0]-a[i][0]!=60000 for i in range(len(a)-1)) or a[0][0]!=start-60*60000 or a[-1][0]!=end-60000:raise ValueError('incomplete bars')
 return a

def direction(x):return 1 if x>0 else -1

def candidate(a,i,symbol,mode):
 # Bar i has just closed. All reference blocks strictly earlier.
 major=symbol in ('BTCUSDT','ETHUSDT');n=5 if mode=='base5' else 1
 if i < max(12*n+n,16):return None
 ref=a[i-n+1][1];close=a[i][4];move=close/ref-1
 threshold=(.01 if major else .02) if mode=='base5' else (.004 if major else .008)
 if abs(move)<threshold:return None
 v=sum(x[5] for x in a[i-n+1:i+1]);past=[sum(x[5] for x in a[i-n+1-(j+1)*n:i-n+1-j*n]) for j in range(12)];baseline=statistics.median(past)
 if baseline<=0 or v<2*baseline:return None
 d=direction(move); body=abs(a[i][4]-a[i][1]);span=a[i][2]-a[i][3]
 if mode=='early_retest' and (abs(move)>2.0*threshold or not span or body/span<.55):return None
 return d,ref,close

def execute(a,i,signal,mode,end):
 d,ref,c=signal
 # Retest: next 3 closed minutes, pull back then close at/through signal close; do not chase >0.35% above breakout.
 j=i+1
 if mode=='early_retest':
  j=None
  for k in range(i+1,min(i+4,len(a)-1)):
   x=a[k];touch=(x[3]<=c if d==1 else x[2]>=c);hold=(d*(x[4]-c)>=0)
   if d*(x[4]-ref)<0:return None
   if touch and hold:j=k+1;break
  if j is None:return None
 if j+HORIZON>len(a) or a[j+HORIZON-1][0]>=end:return None
 entry=a[j][1];
 if mode=='early_retest' and not (0<=d*(entry/c-1)<=.0035):return None
 # 1R = 0.75% modelled stop move plus roundtrip costs; TP distance achieves 2R net after costs.
 stop_move=.0075;r=stop_move+COST;target_move=2*r+COST;stop=entry*(1-d*stop_move);target=entry*(1+d*target_move)
 for k in range(j,j+HORIZON):
  _,o,h,l,close,v=a[k]; hit_stop=l<=stop if d==1 else h>=stop; hit_target=h>=target if d==1 else l<=target
  if hit_stop and hit_target:return {'outcome':'ambiguous','end':k,'entry':entry,'exit':None,'r':None}
  if hit_stop:exit_price=min(o,stop) if d==1 else max(o,stop);out='SL'
  elif hit_target:exit_price=target;out='TP'
  elif k==j+HORIZON-1:exit_price=close;out='TIME'
  else:continue
  return {'outcome':out,'end':k,'entry':entry,'exit':exit_price,'r':(d*(exit_price/entry-1)-COST)/r}

def run(a,symbol,start,end,mode):
 events=[];blocked=-1
 for i in range(60,len(a)-1):
  if a[i][0]<start or a[i][0]>=end or i<=blocked:continue
  signal=candidate(a,i,symbol,mode)
  if not signal:continue
  trade=execute(a,i,signal,mode,end)
  if trade is None:continue
  blocked=trade['end'];events.append({'symbol':symbol,'signal_ms':a[i][0]+60000,'direction':'LONG' if signal[0]>0 else 'SHORT',**trade})
 return events

def summarize(events):
 scored=[x for x in events if x['r'] is not None];w=sum(x['r']>0 for x in scored);return {'trades':len(events),'scored':len(scored),'win':w,'winrate':round(100*w/len(scored),2) if scored else None,'mean_r':round(statistics.mean(x['r'] for x in scored),4) if scored else None,'sum_r':round(sum(x['r'] for x in scored),4),'tp':sum(x['outcome']=='TP' for x in events),'sl':sum(x['outcome']=='SL' for x in events),'time':sum(x['outcome']=='TIME' for x in events),'ambiguous':len(events)-len(scored)}

def main():
 # Two chronological, non-overlapping 12-hour windows. Universe selected NOW, not correctly historical: exploratory selection bias.
 windows=[('dev','2026-12-28T00:00:00+00:00','2026-12-28T12:00:00+00:00'),('holdout','2026-12-29T00:00:00+00:00','2026-12-29T12:00:00+00:00')]
 syms=universe();report={'universe':syms,'warning':'current liquid universe; backtest exploratory, not live calls; fixed rules; no funding or liquidation; one-minute OHLC may not establish fill order','cost_per_side_pct':.07,'windows':{}}
 for name,s,e in windows:
  start=int(datetime.datetime.fromisoformat(s).timestamp()*1000);end=int(datetime.datetime.fromisoformat(e).timestamp()*1000);out={m:[] for m in ['base5','early1','early_retest']};errors={}
  def work(symbol):
   a=fetch(symbol,start,end);return {m:run(a,symbol,start,end,m) for m in out}
  with cf.ThreadPoolExecutor(max_workers=8) as pool:
   jobs={pool.submit(work,symbol):symbol for symbol in syms}
   for f in cf.as_completed(jobs):
    try:
     for m,v in f.result().items():out[m].extend(v)
    except Exception as x:errors[jobs[f]]=type(x).__name__
  report['windows'][name]={'start':s,'end':e,'symbols_processed':len(syms)-len(errors),'errors':errors,'results':{m:summarize(v) for m,v in out.items()},'events':out}
  print(name,report['windows'][name]['symbols_processed'],report['windows'][name]['results'],flush=True)
 with open('impulse-paper-report.json','w') as f:json.dump(report,f,indent=2)
if __name__=='__main__':main()

(() => {
  'use strict';
  const by = id => document.getElementById('h-' + id);
  const source = 'https://raw.githubusercontent.com/Arkadiyepta/bybit-ai-bot-/bingx-data/hourly.json';
  const coins = ['BTC', 'ETH', 'ZEC', 'SOL'];
  const start = Date.parse('2026-12-29T02:00:00+03:00');
  const end = Date.parse('2026-12-29T09:00:00+03:00');
  const h = 3600000;
  const hours = Array.from({length: (end-start)/h}, (_,i) => start+i*h);
  const key = (symbol,t) => symbol+'-'+t;
  const format = opts => new Intl.DateTimeFormat('ru-RU',{timeZone:'Europe/Moscow',hourCycle:'h23',...opts});
  const time = format({hour:'2-digit',minute:'2-digit'}), stamp = format({hour:'2-digit',minute:'2-digit',second:'2-digit'});
  const date = format({day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});
  const timeLabel = t => time.format(t)+'–'+time.format(t+h);
  const hourId = t => time.format(t).slice(0,2);
  const fmt = (n,k=2) => Number.isFinite(n) ? n.toLocaleString('ru-RU',{maximumFractionDigits:k}) : '—';
  const rate = (a,b) => b ? fmt(100*a/b,1)+'%' : '—';
  const signed = n => (n>0?'+':'')+fmt(n*100,3)+'%';
  const make = (tag,text,cls) => {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };
  const cell = (tr,tag,text,cls) => {
    const el=make(tag,text,cls); tr.append(el); return el;
  };
  const table = (labels,rows) => {
    const el=make('table',null,'h-table'), head=el.createTHead().insertRow();
    labels.forEach(label => cell(head,'th',label));
    const body=el.createTBody();
    for (const row of rows) {
      const tr=body.insertRow();
      row.forEach((value,i)=>cell(tr,i?'td':'th',value));
    }
    return el;
  };
  let journal, chosen=null, asset='BTC', last=0;
  const call = (coin,t) => journal.calls[key(coin,t)];
  const result = (coin,t) => journal.results[key(coin,t)];
  const underTest = t => coins.filter(coin=>call(coin,t));
  const settled = t => coins.filter(coin=>result(coin,t));
  const hits = t => settled(t).filter(coin=>result(coin,t).hit).length;
  function verify(j) {
    if(j?.venue!=='BingX'||j.model!=='h1-ridge-1'||j.version!==1||j.start!==start||j.end!==end||
       j.step!==h||!j.calls||!j.results||!j.summary?.groups?.all||!Number.isSafeInteger(j.updatedAt))
      throw Error('Wrong journal');
    for (const [k,p] of Object.entries(j.calls)) {
      if(!coins.includes(p.coin)||!hours.includes(p.start)||key(p.coin,p.start)!==k||
        !['LONG','SHORT'].includes(p.direction)||!Number.isSafeInteger(p.issuedAt)||
        !(p.asOf===p.start-h&&p.asOf<=p.issuedAt&&p.issuedAt<p.start-90000)||
        p.stats?.n!==336||p.stats.end!==p.asOf||!p.features||!p.contribution)
        throw Error('Invalid forecast');
    }
    for (const [k,r] of Object.entries(j.results)) {
      const p=j.calls[k];
      const side=r.open<r.close?'LONG':r.open>r.close?'SHORT':'FLAT';
      if(!p||r.coin!==p.coin||r.start!==p.start||!(r.checkedAt>=p.start+h+5000)||
         ![r.open,r.high,r.low,r.close].every(n=>Number.isFinite(n)&&n>0)||
         r.verified15m!==4||r.actual!==side||r.hit!==(side===p.direction)) throw Error('Invalid result');
    }
    const a=j.summary.groups.all;
    if(a.issued!==Object.keys(j.calls).length||a.scored!==Object.keys(j.results).length||
       a.hits!==Object.values(j.results).filter(r=>r.hit).length) throw Error('Invalid totals');
    if(journal && (j.updatedAt<journal.updatedAt ||
       ['calls','results'].some(group=>Object.keys(journal[group]).some(k=>
       JSON.stringify(j[group][k])!==JSON.stringify(journal[group][k]))))) throw Error('Older journal');
    return j;
  }
  function defaultHour(now) {
    const issued=hours.filter(t=>underTest(t).length);
    return issued.at(-1) ?? hours.find(t=>t>=now) ?? hours.at(-1);
  }
  function note(t, now) {
    if(t>now) return underTest(t).length?'До открытия':'Ожидаем расчёт';
    if(t+h>now) return 'Свеча открыта';
    const n=settled(t).length;
    if(n===4) return 'Верно '+hits(t)+' из 4';
    return underTest(t).length>n?'Сверяем цены':'Записано '+n+' из 4';
  }
  function sourceLink(coin,t) {
    const a=make('a','Свеча на BingX ↗');
    a.href='https://open-api.bingx.com/openApi/swap/v3/quote/klines?'+new URLSearchParams({
      symbol:coin+'-USDT',interval:'1h',startTime:t,endTime:t+h-1,limit:1});
    a.rel='noopener noreferrer'; a.target='_blank'; return a;
  }
  function explanation(t) {
    const el=by('explain'), p=call(asset,t), r=result(asset,t);
    el.replaceChildren();
    by('coins').querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed',String(b.textContent===asset)));
    if(!p) {el.append(make('p','За этот час пока нет зафиксированного прогноза.'));return;}
    const f=p.features, s=p.stats, c=p.context;
    const dl=make('dl');
    const line=(label,value)=>dl.append(make('dt',label),make('dd',value));
    const flags={breakHigh:'Пробой вверх',breakLow:'Пробой вниз',sweepHigh:'Свип максимума',
      sweepLow:'Свип минимума',both:'Выход в обе стороны',range:'В диапазоне'};
    const factors={balance:'баланс прошлых свечей',trend:'разница EMA',rsi:'RSI',body:'тело свечи',
      volume:'относительный объём',momentum:'динамика за 6 ч',structure:'структура цены'};
    const main=Object.entries(p.contribution).filter(([,n])=>n*(p.direction==='LONG'?1:-1)>0)
      .sort((a,b)=>Math.abs(b[1])-Math.abs(a[1])).slice(0,2).map(([k])=>factors[k]);
    el.append(make('p',asset+' · '+p.direction+' на '+timeLabel(t)+' МСК. Запись в '+stamp.format(p.issuedAt)+'.'));
    if(main.length) el.append(make('p','Главные факторы прогноза — '+main.join(' и ')+'.'));
    line('Закрытие в '+time.format(p.asOf),fmt(f.close,4)+' USDT');
    line('EMA 20 / 50',fmt(f.ema20,3)+' / '+fmt(f.ema50,3));
    line('RSI 14',fmt(f.rsi,1));
    line('Изменение за 6 ч',signed(f.change6h));
    line('Объём к среднему',fmt(f.relativeVolume)+'× за 24 ч');
    line('Диапазон за 16 ч',fmt(f.priorLow,4)+' – '+fmt(f.priorHigh,4));
    line('Структура',flags[f.pattern]||'—');
    line('Правило EMA / RSI',p.previousRule);
    line('История до замера',s.correct+' из '+s.n+' · '+rate(s.correct,s.n));
    if(r) {
      line('Открытие → закрытие',fmt(r.open,4)+' → '+fmt(r.close,4));
      line('Мин. / макс.',fmt(r.low,4)+' / '+fmt(r.high,4));
      line('Сверено в '+stamp.format(r.checkedAt),'1 ч и 4 × 15 мин');
    }
    el.append(dl);
    if(c?.coinglass?.openInterestUsd || c?.oiBingx || c?.fundingBingx) {
      const units=new Intl.NumberFormat('ru-RU',{notation:'compact',maximumFractionDigits:2});
      const readings=[];
      if(c.coinglass?.openInterestUsd) readings.push('OI CoinGlass '+units.format(c.coinglass.openInterestUsd)+' USD в '+date.format(c.coinglass.time));
      if(c.oiBingx) readings.push('OI BingX '+units.format(c.oiBingx.usdt)+' USDT в '+time.format(c.oiBingx.time));
      if(c.fundingBingx) readings.push('фандинг BingX '+fmt(100*c.fundingBingx.rate,5)+'% в '+date.format(c.fundingBingx.time));
      el.append(make('p','Дополнительные данные на момент расчёта. '+readings.join(', ')+'. В формулу они не входят.'));
    }
    const anchor=make('p');anchor.append(r?'Факт · ':'Последняя входная свеча · ',sourceLink(asset,r?t:p.asOf-h));el.append(anchor);
  }
  function track() {
    const g=journal.summary.groups, a=g.all, holder=by('summary'), log=by('log');
    holder.replaceChildren(table(['Группа','Верно','Мимо','Доля'],[...coins,'LONG','SHORT'].map(k=>{
      const v=g[k];return [k,v.hits,v.scored-v.hits,rate(v.hits,v.scored)];
    })));
    if(a.scored) holder.append(make('p','На тех же '+a.scored+' свечах постоянный LONG дал бы '+a.up+' попаданий, SHORT — '+a.down+'. Без изменения цены — '+a.flat+'.'));
    holder.append(make('p',a.originalN?'На '+a.originalN+' свечах, где старое правило дало направление, новая модель угадала '+a.pairedHits+', прежняя — '+a.originalHits+'.':'Сравнение с EMA / RSI появится, когда проверим первые общие прогнозы.'));
    if (a.scored) {
      const pairs=Object.entries(journal.results).map(([k,r])=>[journal.calls[k],r]);
      const aligned=pairs.filter(([p])=>p.direction===p.previousRule);
      const opposed=pairs.filter(([p])=>p.previousRule!=='WAIT' && p.direction!==p.previousRule);
      const quiet=pairs.filter(([p])=>p.previousRule==='WAIT');
      const buckets=[['Согласие',aligned],['Спор',opposed],['WAIT',quiet]];
      holder.append(make('p','Ошибки при согласии и расхождении с EMA / RSI'),
        table(['Сигналы','Верно','Мимо','Доля'],buckets.map(([label,rows])=>{
          const correct=rows.filter(([,r])=>r.hit).length;
          return [label,correct,rows.length-correct,rate(correct,rows.length)];
        })));
    }
    const open=new Set([...log.querySelectorAll('details[open]')].map(e=>e.dataset.start));
    log.replaceChildren();
    for(const t of hours) {
      if(!underTest(t).length) continue;
      const item=make('details',null,'h-logline');item.dataset.start=String(t);item.open=open.has(String(t));
      item.append(make('summary',timeLabel(t)+' · '+note(t,Date.now())));
      for(const coin of coins) {
        const p=call(coin,t),r=result(coin,t);
        const row=make('p');
        row.append(make('b',coin+' '+(p?.direction||'—')+'  '));
        if(p) row.append('запись '+stamp.format(p.issuedAt));
        if(r) {
          row.append(make('br'),fmt(r.open,4)+' → '+fmt(r.close,4)+' · '+(r.hit?'верно':'мимо')+' · ',sourceLink(coin,t));
        }
        item.append(row);
      }
      log.append(item);
    }
  }
  function retrospective() {
    const box=by('validation');
    const t=hours.find(t=>underTest(t).length===4);
    if(t==null){box.replaceChildren(make('p','Для сравнения нужен первый полный набор из четырёх прогнозов.'));return;}
    const group=coins.map(k=>call(k,t).stats);
    const total=k=>group.reduce((a,s)=>a+s[k],0);
    const n=total('n'), paired=total('originalN'), correct=total('correct');
    box.replaceChildren(make('p',date.format(group[0].start)+' — '+date.format(group[0].end)+' МСК. До старта проверки. Каждый прогноз рассчитан только по более ранним свечам.'),
      table(['Монета','Верно','Доля','Все LONG'],group.map((s,i)=>[coins[i],s.correct+'/'+s.n,rate(s.correct,s.n),rate(s.up,s.n)])),
      make('p','Модель угадала '+correct+' из '+n+' ('+rate(correct,n)+'). Постоянный LONG дал бы '+rate(total('up'),n)+', SHORT — '+rate(total('down'),n)+'.'),
      make('p','На '+paired+' свечах с сигналом EMA / RSI модель угадала '+total('pairedHits')+', прежнее правило — '+total('originalHits')+'. Случаи WAIT исключены только из этого сравнения.'),
      make('p',correct<=Math.max(total('up'),total('down'))?'На этой выборке модель уступает простому выбору одного направления. Преимущество не подтверждено.':'Результат на истории не гарантирует точность следующих прогнозов.','h-weak'));
  }
  function render() {
    if(!journal) return;
    const now=Date.now(), t=chosen??defaultHour(now), total=journal.summary.groups.all;
    by('content').hidden=false;
    by('hours').querySelectorAll('button').forEach((btn,i)=>{
      const u=hours[i];
      btn.dataset.state=settled(u).length===4?'done':underTest(u).length?'published':'future';
      btn.setAttribute('aria-pressed',String(u===t));
      btn.setAttribute('aria-label',timeLabel(u)+', '+note(u,now));
    });
    by('window').textContent=timeLabel(t);
    by('stage').textContent=note(t,now);
    const historyMode=now<t+h && settled(t).length===0;
    by('column').textContent=historyMode?'За 14 дн.':'Свеча';
    by('body').replaceChildren();
    for(const coin of coins) {
      const p=call(coin,t),r=result(coin,t),tr=by('body').insertRow();
      cell(tr,'th',coin).scope='row';
      const side=cell(tr,'td');
      side.append(make('span',p?.direction||'—',!p?'muted':'h-side '+(p.direction==='LONG'?'green':'red')));
      const archive=p&&historyMode?rate(p.stats.correct,p.stats.n):'—';
      cell(tr,'td',r?signed(r.close/r.open-1):archive,!r?'muted':r.actual==='LONG'?'green':r.actual==='SHORT'?'red':'muted');
      const status=!p?(now>=t?'Пропуск':'Расчёт позже'):now<t?'До старта':now<t+h?'Открыта':'Сверка';
      cell(tr,'td',r?(r.hit?'Верно':'Мимо'):status,!r?'muted':r.hit?'green':'red');
    }
    const times=underTest(t).map(k=>call(k,t).issuedAt);
    by('stamp').textContent=times.length?'Данные свечей до '+time.format(t-h)+' · '+(new Set(times).size===1?'Запись в '+stamp.format(times[0]):'Время записи по монетам в журнале'):'Для выбранного часа нет записей.';
    const local=underTest(t).map(k=>call(k,t).stats);
    const sum=k=>local.reduce((a,s)=>a+s[k],0);
    const n=sum('n');
    by('evidence').hidden=!n;
    by('evidence').textContent=historyMode ?
      'На истории за 14 дней угадано '+rate(sum('correct'),n)+'. Постоянный LONG дал бы '+rate(sum('up'),n)+'. Проценты не оценивают шанс отдельной сделки.' :
      'В колонке «Свеча» показано изменение цены за выбранный час.';
    by('issued').textContent=total.issued+'/'+(hours.length*coins.length);
    by('scored').textContent=total.scored;
    by('hits').textContent=total.hits;
    by('rate').textContent=rate(total.hits,total.scored);
    const missing=hours.filter(u=>now>=u).reduce((a,u)=>a+4-underTest(u).length,0);
    const due=hours.filter(u=>now>=u+h+5000).reduce((a,u)=>a+underTest(u).length-settled(u).length,0);
    const notice=[];
    if(missing)notice.push('Без опубликованного прогноза — '+missing+'.');
    if(due)notice.push('Ещё не сверено — '+due+'.');
    if(now>=end+5000&&journal.summary.phase==='complete')notice.push('Проверка завершена. Все 28 прогнозов сверены.');
    by('gaps').textContent=notice.join(' ');by('gaps').hidden=!notice.length;
    explanation(t);track();retrospective();
  }
  function select(holder, text, listener) {
    const button=make('button',text);button.type='button';
    button.addEventListener('click',listener);holder.append(button);
  }
  for(const t of hours) select(by('hours'),hourId(t),()=>{chosen=t;render();});
  for(const coin of coins)select(by('coins'),coin,()=>{asset=coin;explanation(chosen??defaultHour(Date.now()));});
  async function load() {
    if(by('refresh').disabled) return;
    by('refresh').disabled=true;last=Date.now();
    const ctrl=new AbortController(), timer=setTimeout(()=>ctrl.abort(),16000);
    try {
      const response=await fetch(source+'?m='+Math.floor(last/60000),{cache:'no-store',signal:ctrl.signal});
      if(!response.ok) throw Error('HTTP '+response.status);
      journal=verify(await response.json());
      render();by('state').hidden=true;
    } catch {
      by('state').textContent=journal?'Не удалось обновить журнал. Последняя запись за '+date.format(journal.updatedAt)+' МСК.':'Журнал временно недоступен. Нажми «Обновить», чтобы повторить запрос.';
      by('state').hidden=false;
    } finally {clearTimeout(timer);by('refresh').disabled=false;}
  }
  by('refresh').addEventListener('click',load);
  const poll=()=>{if(!document.hidden && Date.now()-last>=55000 && journal?.summary?.phase!=='complete')load();};
  document.addEventListener('visibilitychange',poll);
  setInterval(poll,60000);
  load();
})();

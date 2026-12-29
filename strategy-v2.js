(() => {
  'use strict';
  const base='https://raw.githubusercontent.com/Arkadiyepta/bybit-ai-bot-/bingx-data/';
  const $=id=>document.getElementById(id);
  const coins=['BTC','ETH','ZEC','SOL'];
  const date=new Intl.DateTimeFormat('ru-RU',{timeZone:'Europe/Moscow',day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  const fmt=(n,d=4)=>Number.isFinite(n)?Number(n.toFixed(d)).toLocaleString('ru-RU',{maximumFractionDigits:d}):'—';
  const pct=n=>Number.isFinite(n)?(n>0?'+':'')+fmt(n,4)+'%':'—';
  const why={trend:'Не согласованы тренд и моментум',ema_rsi:'EMA/RSI не подтверждают',correlation_missing:'Нет корреляции',btc_conflict:'Конфликт с трендом BTC',structure:'Противоположная структура',volume:'Низкий объём BingX',flow_missing:'Нет потока Binance',flow_invalid:'Неверные данные потока',flow:'Нет подтверждения агрессивного оборота',cost:'Недостаточный чистый R/R',coinglass_missing:'Нет свежих данных CoinGlass',oi_missing:'Нет OI Binance',funding_missing:'Нет фандинга BingX',book_missing:'Нет свежего стакана',book:'Спред/дисбаланс стакана',funding_crowded:'Перегрузка фандинга',oi_falling:'Сокращение OI',calendar_missing:'Пробел макрокалендаря',macro:'Значимое макрособытие',data_missing:'Недоступны свечи'};
  const exitWhy={time:'Конец часа',target:'TP',stop:'SL',stopGap:'SL с гэпом',both:'Неоднозначный порядок',filters:'Фильтры',noConfirmation:'Нет подтверждения M5',chase:'Цена ушла от уровня',cost:'Недостаточный R/R'};
  let journal=null;
  function line(parent,label,value,cls='') {
    const row=document.createElement('div');row.className='h-row';
    const a=document.createElement('span'),b=document.createElement('strong');
    a.textContent=label;b.textContent=value;b.className=cls;row.append(a,b);parent.append(row);
  }
  function render() {
    const target=Number($('v2-hour').value),container=$('v2-plans');container.replaceChildren();
    for(const c of coins) {
      const p=journal.calls[c+'-'+target],r=journal.results[c+'-'+target];
      const card=document.createElement('div');card.className='card';card.style.marginTop='9px';card.style.padding='12px';
      const active=target>Date.now()&&p&&p.issuedAt<target;
      line(card,c,p?(p.direction==='WAIT'?'ВНЕ РЫНКА':(active?'Условный ':'')+p.direction):'Нет записанного плана',p?.direction==='LONG'?'green':p?.direction==='SHORT'?'red':'amber');
      if(!p){container.append(card);continue;}
      line(card,'Записано',date.format(p.issuedAt)+' МСК');
      if(p.reasons?.length) {
        const note=document.createElement('p');note.className='bingx-note';note.textContent=p.reasons.map(x=>why[x]||x).join(' · ');card.append(note);
      }
      if(p.direction!=='WAIT'&&p.reference) {
        line(card,'Ориентир до часа',fmt(p.reference.entry));
        line(card,'Пример SL / TP',fmt(p.reference.stop)+' / '+fmt(p.reference.target));
        line(card,'Чистый R/R',fmt(p.reference.netRR,2));
        line(card,'Условие','Закрытие M5 за 3 предыдущими свечами');
      }
      if(p.marketEvidence) {
        const ev=p.marketEvidence, cg=ev.coinglass;
        const details=document.createElement('details');details.className='method';
        const s=document.createElement('summary');s.textContent='Данные рынка до прогноза';details.append(s);
        line(details,'Тренд BTC / корреляция',p.btcTrend+' / '+fmt(p.correlation,2));
        line(details,'Агрессивные покупки Binance',Number.isFinite(p.takerBuyShare)?fmt(p.takerBuyShare*100,1)+'%':'—');
        line(details,'OI CoinGlass, USD',fmt(cg?.openInterestUsd,0));
        line(details,'Ликвидации LONG / SHORT за 24ч',cg?fmt(cg.liquidatedLongUsd,0)+' / '+fmt(cg.liquidatedShortUsd,0)+' $':'—');
        line(details,'OI Binance за 1ч',ev.oiBinance?pct(ev.oiBinance.change1h*100):'—');
        line(details,'Фандинг CoinGlass / BingX',cg&&ev.fundingBingx?pct(cg.weightedFunding*100)+' / '+pct(ev.fundingBingx.rate*100):'—');
        line(details,'Стакан BingX, спред',ev.book?fmt(ev.book.spreadBps,2)+' б.п.':'—');
        if(ev.macro?.failed?.length||ev.macro?.newsFailed?.length) {
          const note=document.createElement('p');note.className='bingx-note';note.textContent='Пробелы источников: '+[...(ev.macro.failed||[]),...(ev.macro.newsFailed||[])].join(', ');details.append(note);
        }
        for(const item of [...(ev.macro?.events||[]),...(ev.macro?.headlines||[]),...(ev.crypto||[])]) {
          try {
            const url=new URL(item.url);if(url.protocol!=='https:')continue;
            const a=document.createElement('a');a.href=url.href;a.target='_blank';a.rel='noopener noreferrer';
            a.textContent=date.format(item.time||item.published)+' МСК · '+item.source+' · '+item.title;const pp=document.createElement('p');pp.className='bingx-note';pp.append(a);details.append(pp);
          } catch {}
        }
        card.append(details);
      }
      if(r) {
        line(card,'Факт H1',r.actual+' · '+fmt(r.open)+' → '+fmt(r.close),r.hit===true?'green':r.hit===false?'red':'');
        const pos=r.position;
        if(pos.entry!=null)line(card,'Вход',date.format(pos.entryTime)+' · '+fmt(pos.entry));
        if(pos.exit!=null)line(card,'Выход',date.format(pos.exitTime)+' · '+fmt(pos.exit));
        line(card,'Итог симуляции', (exitWhy[pos.reason]||pos.reason)+(Number.isFinite(pos.net)?' · '+pct(pos.net*100):''),pos.net>0?'green':pos.net<0?'red':'');
      }else if(target+3600000<=Date.now())line(card,'Сверка','Пока нет подтверждённых данных','amber');
      container.append(card);
    }
    const s=journal.summary;
    $('v2-stats').textContent='Записано '+s.issued+' · сверено '+s.verified+' · направления '+s.hits+'/'+s.directional+' · вне рынка '+s.wait+' · входов '+s.closed+' · средний итог на план '+pct(s.meanPerPlanPct)+' · всегда LONG/SHORT '+(s.alwaysLong??0)+'/'+(s.alwaysShort??0)+' из '+s.verified+' · пропуски '+s.missing+' · ожидают сверки '+s.pending+'.';
  }
  async function load() {
    try {
      const res=await fetch(base+'strategy-v2.json?ts='+Date.now(),{cache:'no-store',signal:AbortSignal.timeout(12000)});
      if(!res.ok)throw Error('HTTP '+res.status);
      const data=await res.json();
      if(data.version!=='trend-confirm-v2.0'||!data.calls||!data.results||!data.summary||!Number.isFinite(data.updatedAt))throw Error('invalid');
      journal=data;
      const select=$('v2-hour'),previous=select.value;
      const times=[...new Set(Object.values(data.calls).map(p=>p.start))].sort((a,b)=>a-b);
      select.replaceChildren();
      for(const t of times){const opt=document.createElement('option');opt.value=t;opt.textContent=date.format(t)+' МСК';select.append(opt);}
      select.disabled=!times.length;select.value=times.includes(Number(previous))?previous:String(times.at(-1));
      const now=Date.now(),next=(Math.floor(now/3600000)+1)*3600000;
      const current=coins.every(c=>data.calls[c+'-'+next]);
      $('v2-status').textContent='Обновлено '+date.format(data.updatedAt)+' МСК. '+(now>=data.end?'Срок эксперимента завершён.':current?'Планы следующего часа записаны.':'Следующий полный час пока без опубликованных планов.')+(now-data.updatedAt>45*60000?' Данные устарели.':'');
      if(times.length)render();else $('v2-plans').replaceChildren();
    }catch(e){$('v2-status').textContent='Журнал пока недоступен. Не используйте устаревшие сигналы.';$('v2-plans').replaceChildren();$('v2-hour').disabled=true;}
  }
  async function history() {
    try {
      const r=await fetch('./tests/strategy-v2-history.json?v=18');if(!r.ok)throw Error();
      const f=(await r.json()).full;
      $('v2-history').textContent='10–20 декабря UTC: '+f.hours+' наблюдений · '+f.signals+' направленных планов · '+f.closed+' расчётных входов · '+f.wins+' прибыльных. Среднее на сопоставимый план '+pct(f.meanPerPlanPct)+'. Старый лимит с теми же издержками '+pct(f.ridgeLimitPct)+'. Выборка исполнений мала.';
    }catch{$('v2-history').textContent='Исторический отчёт недоступен.';}
  }
  $('v2-refresh').addEventListener('click',load);$('v2-hour').addEventListener('change',render);
  load();history();setInterval(load,120000);
})();

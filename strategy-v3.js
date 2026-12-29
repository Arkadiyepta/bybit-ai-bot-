(() => {
  'use strict';
  const base='https://raw.githubusercontent.com/Arkadiyepta/bybit-ai-bot-/bingx-data/';
  const $=id=>document.getElementById(id);
  const coins=['BTC','ETH','ZEC','SOL'];
  const date=new Intl.DateTimeFormat('ru-RU',{timeZone:'Europe/Moscow',day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  const fmt=(n,d=4)=>Number.isFinite(n)?Number(n.toFixed(d)).toLocaleString('ru-RU',{maximumFractionDigits:d}):'—';
  const pct=n=>Number.isFinite(n)?(n>0?'+':'')+fmt(n,4)+'%':'—';
  const reason={weak_score:'Слабая оценка направления',weak_skill:'Недостаточная точность последовательной исторической проверки (96 свечей)',volume:'Низкий объём',btc_conflict:'Конфликт с движением BTC',flow_conflict:'Противоположный поток/частичная свеча',cost:'Недостаточный чистый R/R',coinglass_missing:'Нет свежих данных CoinGlass',oi_missing:'Нет OI Binance',funding_missing:'Нет фандинга BingX',book_missing:'Нет свежего стакана',book:'Спред/дисбаланс стакана',funding_crowded:'Перегрузка фандинга',oi_falling:'Сокращение OI',calendar_missing:'Пробел макрокалендаря',macro:'Значимое макрособытие',live_data_invalid:'Некорректные данные'};
  const outcome={filters:'Пропущен',pending_confirmation:'Ожидаем пробой и ретест',pending_entry:'Ретест подтверждён, ожидание минуты',active:'Открыта учебная позиция',time:'Конец часа',target:'TP',stop:'SL',stopGap:'SL с гэпом',both:'Неоднозначный порядок',noConfirmation:'Нет подтверждения',invalidated_before_entry:'Уровень стопа достигнут до входа',retest_failed:'Ретест не удержан',chase:'Цена ушла за пределы зоны',cost:'Недостаточный R/R'};
  let journal;
  function line(parent,label,value,cls='') {
    const row=document.createElement('div');row.className='h-row';
    const a=document.createElement('span'),b=document.createElement('strong');
    a.textContent=label;b.textContent=value;b.className=cls;row.append(a,b);parent.append(row);
  }
  function position(card,label,p) {
    if(!p)return;
    line(card,label,outcome[p.reason]||p.reason,p.net>0?'green':p.net<0?'red':'amber');
    if(p.entry!=null)line(card,'Вход',date.format(p.entryTime)+' · '+fmt(p.entry));
    if(p.exit!=null)line(card,'Выход',date.format(p.exitTime)+' · '+fmt(p.exit));
    if(Number.isFinite(p.net)&&p.status==='closed')line(card,'После издержек',pct(100*p.net),p.net>0?'green':'red');
  }
  function render() {
    const t=Number($('v3-hour').value),container=$('v3-plans');container.replaceChildren();
    for(const c of coins) {
      const k=c+'-'+t,p=journal.calls[k],r=journal.results[k],progress=journal.progress?.[k];
      const card=document.createElement('div');card.className='card';card.style.marginTop='9px';card.style.padding='12px';
      line(card,c,p?p.forecast:'Не опубликован',p?.forecast==='LONG'?'green':p?.forecast==='SHORT'?'red':'amber');
      if(!p){container.append(card);continue;}
      line(card,'Учебный допуск',p.direction==='WAIT'?'ВНЕ РЫНКА':'Условный '+p.direction,p.direction==='WAIT'?'amber':'green');
      line(card,'Зафиксировано',date.format(p.issuedAt)+' МСК');
      line(card,'Историческая проверка 96',p.skill.hits+'/'+p.skill.n+' · лучший простой: '+Math.max(p.skill.alwaysLong,p.skill.alwaysShort),p.skill.passGate?'green':'amber');
      if(p.reasons?.length){const note=document.createElement('p');note.className='bingx-note';note.textContent=p.reasons.map(x=>reason[x]||x).join(' · ');card.append(note);}
      if(p.reference){
        line(card,'Условный вход',fmt(p.reference.trigger)+' — '+fmt(p.reference.entryLimit));
        line(card,'SL / TP',fmt(p.reference.stop)+' / '+fmt(p.reference.target));
      }
      if(p.marketEvidence){
        const e=p.marketEvidence,det=document.createElement('details'),sum=document.createElement('summary');det.className='method';sum.textContent='Данные до прогноза';det.append(sum);
        line(det,'CoinGlass OI',fmt(e.coinglass?.openInterestUsd,0)+' $');
        line(det,'Ликвидации LONG / SHORT 24ч',fmt(e.coinglass?.liquidatedLongUsd,0)+' / '+fmt(e.coinglass?.liquidatedShortUsd,0)+' $');
        line(det,'Binance OI 1ч',Number.isFinite(e.oiBinance?.change1h)?pct(e.oiBinance.change1h*100):'—');
        line(det,'Агрессивные покупки',pct(p.takerBuyShare*100));
        line(det,'Фандинг BingX',Number.isFinite(e.fundingBingx?.rate)?pct(e.fundingBingx.rate*100):'—');
        for(const item of [...(e.macro?.events||[]),...(e.macro?.headlines||[]),...(e.crypto||[])]){
          try{const u=new URL(item.url);if(u.protocol!=='https:')continue;const a=document.createElement('a');a.href=u.href;a.target='_blank';a.rel='noopener noreferrer';a.textContent=date.format(item.time||item.published)+' МСК · '+item.source+' · '+item.title;const pp=document.createElement('p');pp.className='bingx-note';pp.append(a);det.append(pp);}catch{}
        }
        card.append(det);
      }
      if(r){line(card,'Факт H1',r.actual+' · '+fmt(r.open)+' → '+fmt(r.close),r.hit?'green':'red');position(card,'Проверенный план',r.position);
        if(r.shadowPosition?.status==='closed'&&r.position.status==='skip')position(card,'Гипотетически без фильтра качества и живых данных',r.shadowPosition);
      }else if(progress){line(card,'Промежуточные данные',date.format(progress.observedThrough)+' МСК');position(card,'Предварительно',progress);}
      else if(t+3600000<=Date.now())line(card,'Сверка','Пока нет подтверждённых данных','amber');
      container.append(card);
    }
    const s=journal.summary.all;
    $('v3-stats').textContent='Опубликовано '+s.issued+' · сверено '+s.verified+' · попадания направления '+s.hits+'/'+s.directional+' · всегда LONG/SHORT '+s.alwaysLong+'/'+s.alwaysShort+' · допущено '+s.eligible+' · входов '+s.closed+' · среднее на план '+pct(s.meanPerPlanPct)+' · без живых фильтров '+pct(s.shadowMeanPerPlanPct)+' · пропуски '+s.missing+' · ожидают сверки '+s.pending+'.';
  }
  async function load(){
    try{const res=await fetch(base+'strategy-v3.json?ts='+Date.now(),{cache:'no-store',signal:AbortSignal.timeout(12000)});if(!res.ok)throw Error();
      const d=await res.json();if(d.version!=='h1-retest-v3.1'||!d.summary?.all)throw Error();journal=d;
      const select=$('v3-hour'),previous=select.value;
      const times=[...new Set(Object.values(d.calls).map(p=>p.start))].sort((a,b)=>a-b);
      select.replaceChildren();for(const t of times){const opt=document.createElement('option');opt.value=t;opt.textContent=date.format(t)+' МСК';select.append(opt);}
      select.disabled=!times.length;select.value=times.includes(Number(previous))?previous:String(times.at(-1));
      const now=Date.now(),next=(Math.floor(now/3600000)+1)*3600000;
      $('v3-status').textContent='Обновлено '+date.format(d.updatedAt)+' МСК. '+(now>=d.end?'Срок теста завершён.':coins.every(c=>d.calls[c+'-'+next])?'Четыре прогноза следующего часа записаны.':'Следующий час ещё не полностью записан.')+(now-d.updatedAt>45*60000?' Данные устарели.':'');
      if(times.length)render();else $('v3-plans').replaceChildren();
    }catch{$('v3-status').textContent='Журнал недоступен. Старые сигналы не используются.';$('v3-plans').replaceChildren();$('v3-hour').disabled=true;}
  }
  async function history(){try{const r=await fetch('./tests/strategy-v3-history.json?v=19');if(!r.ok)throw Error();const f=(await r.json()).full;
    $('v3-history').textContent='2–10 декабря UTC · '+f.n+' часов · направление '+f.hits+'/'+f.forecastN+' · v2 '+pct(f.oldMeanPerPlanPct)+' · v3 без фильтра результатов '+pct(f.shadowMeanPerPlanPct)+' · v3.1 с фильтром '+pct(f.meanPerPlanPct)+' на план. Число входов '+f.closed+'. Повторная проверка фильтра на той же выборке исследовательская.';}catch{$('v3-history').textContent='Отчёт недоступен.';}}
  $('v3-refresh').addEventListener('click',load);$('v3-hour').addEventListener('change',render);load();history();setInterval(load,120000);
})();

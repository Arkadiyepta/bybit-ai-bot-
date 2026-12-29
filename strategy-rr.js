(() => {
  'use strict';
  const base='https://raw.githubusercontent.com/Arkadiyepta/bybit-ai-bot-/bingx-data/strategy-rr.json';
  const $=id=>document.getElementById(id);
  const coins=['BTC','ETH','ZEC','SOL'];
  const date=new Intl.DateTimeFormat('ru-RU',{timeZone:'Europe/Moscow',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  const fmt=(n,d=4)=>Number.isFinite(n)?Number(n.toFixed(d)).toLocaleString('ru-RU',{maximumFractionDigits:d}):'—';
  const signed=n=>Number.isFinite(n)?(n>0?'+':'')+fmt(n,2):'—';
  const why={filters:'Вне рынка',target:'TP',stop:'SL',stopGap:'SL с гэпом',time:'Конец часа',both:'Неоднозначный порядок',noConfirmation:'Нет подтверждения',invalidated_before_entry:'Стоп до входа',retest_failed:'Ретест не удержан',chase:'Цена ушла за пределы зоны',cost:'Недостаточный R/R',rr_below_2:'R/R менее 2',wide_stop:'Стоп слишком широк',uncertain_prior:'Предыдущий результат неизвестен',gap_liquidation_unknown:'Возможна ликвидация, итог неизвестен',depleted:'Доля исчерпана'};
  let journal;
  function line(parent,label,value,cls=''){
    const row=document.createElement('div');row.className='h-row';
    const a=document.createElement('span'),b=document.createElement('strong');a.textContent=label;b.textContent=value;b.className=cls;row.append(a,b);parent.append(row);
  }
  function render(){
    const t=Number($('rr-hour').value),container=$('rr-plans');container.replaceChildren();
    for(const c of coins){
      const k=c+'-'+t,p=journal.calls[k],r=journal.results[k];
      const card=document.createElement('div');card.className='card';card.style.marginTop='9px';card.style.padding='12px';
      line(card,c,p?p.forecast:'Ждём публикацию',p?.forecast==='LONG'?'green':p?.forecast==='SHORT'?'red':'amber');
      if(!p){container.append(card);continue;}
      line(card,'Опубликовано',date.format(p.issuedAt)+' МСК');
      if(p.reference){
        line(card,'Возможный вход',fmt(p.reference.trigger)+' — '+fmt(p.reference.entryLimit));
        line(card,'SL / TP',fmt(p.reference.stop)+' / '+fmt(p.reference.target));
        line(card,'Чистый R/R (худший вход)',fmt(p.reference.worstNetRR,3));
      }
      for(const [key,label] of [['filtered','Основной'],['research','Исследовательский']]){
        const v=r?.[key],side=p[key];
        line(card,label,side==='WAIT'?'ВНЕ РЫНКА':side,side==='WAIT'?'amber':side==='LONG'?'green':'red');
        if(!v){line(card,'Итог',t+3600000<=Date.now()?'Ожидает сверки':'Час ещё не закрыт');continue;}
        line(card,'Итог',why[v.reason]||v.reason||v.status);
        if(Number.isFinite(v.entry)){
          line(card,'Вход',date.format(v.entryTime)+' · '+fmt(v.entry));
          line(card,'Маржа / риск',fmt(v.margin,2)+' / '+fmt(v.riskUsd,2)+' USDT');
        }
        if(Number.isFinite(v.exit))line(card,'Выход',date.format(v.exitTime)+' · '+fmt(v.exit));
        if(v.status==='closed')line(card,'Чистый P&L / R',signed(v.netUsd)+' USDT / '+signed(v.realizedR)+'R',v.netUsd>0?'green':v.netUsd<0?'red':'');
      }
      container.append(card);
    }
    const stats=$('rr-stats');stats.replaceChildren();
    for(const [k,label] of [['filtered','Основной счёт'],['research','Исследовательский счёт (без допуска)']]){
      const s=journal.summary[k],card=document.createElement('div');card.className='card';card.style.marginBottom='9px';card.style.padding='12px';
      line(card,label,s.balance===null?'Баланс неопределён':fmt(s.balance,2)+' USDT');
      line(card,'Подтверждённый P&L',signed(s.confirmedNet)+' USDT',s.confirmedNet>0?'green':s.confirmedNet<0?'red':'');
      line(card,'Входов / прибыльных / TP',s.trades+' / '+s.wins+' / '+s.targets);
      line(card,'Сверено / опубликовано',s.verified+' / '+s.published);
      line(card,'Нет входа / пропуск / неопределённые',s.noEntry+' / '+(s.skips+s.missing)+' / '+(s.ambiguous+s.blocked));
      stats.append(card);
    }
  }
  async function load(){
    try{
      const res=await fetch(base+'?ts='+Date.now(),{cache:'no-store',signal:AbortSignal.timeout(12000)});if(!res.ok)throw Error();
      const d=await res.json();if(d.version!=='rr2-100-10x-v1'||!d.summary?.filtered)throw Error();
      journal=d;const select=$('rr-hour'),old=Number(select.value);select.replaceChildren();
      for(let t=d.start;t<d.end;t+=3600000){const o=document.createElement('option');o.value=t;o.textContent=date.format(t)+'–'+date.format(t+3600000);select.append(o);}
      select.value=String(old>=d.start&&old<d.end?old:Math.max(d.start,Math.min(d.end-3600000,(Math.floor(Date.now()/3600000)+1)*3600000)));
      $('rr-status').textContent='Обновлено '+date.format(d.updatedAt)+' МСК. '+(Date.now()>=d.end?'Окно прогнозов завершено.':'Планы записываются заранее.');
      render();
    }catch{$('rr-status').textContent='Журнал 2R пока недоступен. Не считаем отсутствующие данные сделками.';}
  }
  $('rr-refresh').addEventListener('click',load);$('rr-hour').addEventListener('change',()=>{if(journal)render();});load();setInterval(load,120000);
})();

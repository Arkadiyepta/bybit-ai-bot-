(() => {
  'use strict';
  const base='https://raw.githubusercontent.com/Arkadiyepta/bybit-ai-bot-/bingx-data/events.json';
  const id=name=>document.getElementById('events-'+name);
  const h=3600000, start=Date.parse('2026-12-29T02:00:00+03:00'), end=start+7*h;
  const format=opts=>new Intl.DateTimeFormat('ru-RU',{timeZone:'Europe/Moscow',hourCycle:'h23',hour:'2-digit',minute:'2-digit',...opts});
  const short=format({}), date=format({day:'2-digit',month:'2-digit'});
  const allowed=new Set(['www.federalreserve.gov','www.bls.gov','www.bea.gov','apps.bea.gov','www.boj.or.jp',
    'www.ecb.europa.eu','www.cbr.ru','news.un.org','www.bbc.com','www.bbc.co.uk','www.cnbc.com','www.ft.com',
    'www.aljazeera.com','www.coindesk.com','coindesk.com','cointelegraph.com','t.me','github.com']);
  const make=(tag,s,cls)=>{
    const node=document.createElement(tag);
    if(s!=null)node.textContent=s;
    if(cls)node.className=cls;
    return node;
  };
  const safeUrl=s=>{
    try {
      const url=new URL(s);
      return url.protocol==='https:'&&allowed.has(url.host)&&!url.username&&!url.password?url.href:null;
    } catch {return null;}
  };
  function anchor(item) {
    const a=make('a',item.title);
    a.href=safeUrl(item.url);a.target='_blank';a.rel='noopener noreferrer';
    return a;
  }
  let archive=null,t=start,issued=[],mode='hour',busy=false,failed=false,limit=6;
  function verify(d) {
    if(d?.version!==1||d.start!==start||d.end!==end||!Number.isSafeInteger(d.updatedAt)||
       d.updatedAt>Date.now()+90000||d.updatedAt<(archive?.updatedAt||0)||
       !Array.isArray(d.calendar)||!Array.isArray(d.stories)||!Array.isArray(d.checks)||
       !Array.isArray(d.checks.at(-1)?.failed)||d.checks.at(-1).at!==d.updatedAt)
      throw Error('Invalid timeline');
    for(const n of [...d.stories,...d.calendar]){
      if(!Number.isSafeInteger(n.firstSeen)||n.firstSeen>d.updatedAt||!safeUrl(n.url)||!n.title||!n.source)
        throw Error('Invalid news record');
    }
    if(d.stories.some(x=>!Number.isSafeInteger(x.published)||x.published>x.firstSeen||x.published>=end)||
       d.calendar.some(x=>!Number.isSafeInteger(x.scheduled)))throw Error('Missing publication times');
    return d;
  }
  function timing(x) {
    if(x.firstSeen>=t+h)return 'Найдена после закрытия';
    if(x.firstSeen>=t)return 'Найдена в течение часа';
    if(!issued.length)return 'До открытия';
    if(x.firstSeen<Math.min(...issued))return 'До прогноза';
    if(x.firstSeen<Math.max(...issued))return 'Во время расчёта';
    return 'После прогноза, до открытия';
  }
  function newsRow(x) {
    const row=make('li');
    const topic=x.kind==='crypto'?(x.coins||[]).join(' · '):x.topic;
    const label=mode==='hour'&&x.published>=t?'Вышла в эту свечу':topic;
    row.append(make('strong',label+' · '+x.source),anchor(x),
      make('span','Публикация '+date.format(x.published)+' · в журнале с '+date.format(x.firstSeen)));
    if(mode==='hour')row.append(make('span',timing(x)));
    return row;
  }
  function scheduleRow(x,now) {
    const row=make('li');
    const inside=x.scheduled>=t&&x.scheduled<t+h;
    const state=x.retired?'Изменено в календаре':now<x.scheduled?'Запланировано':'Время по календарю';
    row.append(make('strong',date.format(x.scheduled)+' · '+x.source+(inside?' · этот час':'')),anchor(x),
      make('span',state+' · в журнале с '+date.format(x.firstSeen)));
    if(x.retired)row.append(make('span','Прежняя запись, обновление '+date.format(x.retired)+'.'));
    if(x.source==='Банк Японии'&&x.original?.startsWith('Average Contract Interest Rates')){
      const notice=archive.stories.find(n=>n.kind==='official'&&n.source.startsWith('Банк Японии')&&
        n.title.startsWith('Average Contract Interest Rates')&&Math.abs(n.published-x.scheduled)<12*h);
      if(notice)row.append(make('span','Время публикации по ленте '+date.format(notice.published)+
        ' · в журнале с '+date.format(notice.firstSeen)),anchor({...notice,title:'Открыть публикацию'}));
      else if(now>=x.scheduled)row.append(make('span','Публикация пока не подтверждена в ленте.'));
    }
    return row;
  }
  function render() {
    const status=id('state'),summary=id('hint'),list=id('list'),more=id('more'),lead=id('lead');
    if(!archive){
      summary.textContent=failed?'нет данных':'загрузка';
      status.textContent=failed?'Не удалось получить журнал. Повторим при обновлении.':'Проверяем источники…';
      return;
    }
    const now=Date.now(), check=archive.checks.at(-1), stale=now-archive.updatedAt>45*60000&&archive.updatedAt<end;
    const calendar=archive.calendar.slice().sort((a,b)=>a.scheduled-b.scheduled);
    const inside=calendar.filter(x=>!x.retired&&x.scheduled>=t&&x.scheduled<t+h);
    const visible=archive.stories.filter(x=>x.published<t+h&&x.published>=t-12*h&&x.firstSeen<=now+90000)
      .sort((a,b)=>b.published-a.published);
    const during=visible.filter(x=>x.published>=t);
    const heading=short.format(t)+'–'+short.format(t+h);
    summary.textContent=inside.length?short.format(inside[0].scheduled)+' · '+inside[0].source:
      during.length?'за час · '+during.length:'';
    status.textContent=(failed?'Сбой обновления. ':stale?'Сводка устарела. ':'')+
      'Опрос '+date.format(check.at)+' МСК · источники '+(check.sources-check.failed.length)+' из '+check.sources+
      (check.failed.length?'. Недоступны '+check.failed.join(', ')+'.':'.')+
      (check.cryptoSnapshot?'':' Нет свежей подборки криптоновостей.');
    const alert=id('alert');
    alert.hidden=!inside.length&&!during.length;
    alert.textContent=inside.map(x=>'По календарю в '+short.format(x.scheduled)+' МСК · '+x.source+' · '+x.title+'.').join(' ')+
      (during.length?' Публикаций за '+heading+' в ленте — '+during.length+'.':'');
    for(const b of id('tabs').children)b.setAttribute('aria-pressed',String(b.dataset.news===mode));
    list.replaceChildren();
    let rows=[];
    if(mode==='calendar'){
      lead.textContent='Выбранные события по календарям. Время МСК. Наступление указанного времени не подтверждает выход данных.';
      rows=calendar;
    } else if(mode==='hour'){
      lead.textContent=heading+' МСК. Сначала публикации за этот час, затем новости за предыдущие 12 часов. Отметки показывают, когда сканер впервые увидел заголовок.';
      rows=visible;
    } else {
      lead.textContent='Сообщения за период наблюдения. Даты и время указаны по Москве.';
      rows=archive.stories.filter(x=>x.kind===mode).sort((a,b)=>b.published-a.published);
    }
    for(const x of rows.slice(0,limit))list.append(mode==='calendar'?scheduleRow(x,now):newsRow(x));
    if(!rows.length)list.append(make('li','В загруженных источниках записей для этой вкладки нет.'));
    more.hidden=rows.length<=limit;
    more.textContent='Показать ещё · '+Math.max(0,rows.length-limit);
  }
  async function load() {
    if(busy)return;
    busy=true;
    const ac=new AbortController(),timer=setTimeout(()=>ac.abort(),15000);
    try {
      const response=await fetch(base+'?m='+Math.floor(Date.now()/60000),{cache:'no-store',signal:ac.signal});
      if(!response.ok)throw Error('Unavailable');
      archive=verify(await response.json());failed=false;
    }catch{failed=true;}
    finally{clearTimeout(timer);busy=false;render();}
  }
  window.addEventListener('scanner-hour',e=>{
    if(t!==e.detail.t)limit=6;
    t=e.detail.t;issued=e.detail.issued;render();
  });
  for(const btn of id('tabs').children)btn.addEventListener('click',()=>{
    mode=btn.dataset.news;limit=6;render();
  });
  id('more').addEventListener('click',()=>{limit+=8;render();});
  document.getElementById('h-refresh').addEventListener('click',load);
  const refresh=()=>{if(!document.hidden&&(!archive||archive.updatedAt<end))load();};
  document.addEventListener('visibilitychange',refresh);
  setInterval(refresh,120000);
  load();
})();

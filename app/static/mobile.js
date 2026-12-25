
'use strict';
const mobile=()=>matchMedia('(max-width:900px)').matches||S?.user?.role==='salesperson';
const nowDay=()=>new Date(Date.now()+19800000).toISOString().slice(0,10);
const currentMonth=()=>nowDay().slice(0,7);
const lastDay=m=>new Date(Date.UTC(+m.slice(0,4),+m.slice(5),0)).toISOString().slice(0,10);
const plusDays=(day,n)=>new Date(Date.parse(day)+86400000*n).toISOString().slice(0,10);
const dateLabel=d=>new Date(d+'T12:00:00').toLocaleDateString('en-GB',{day:'numeric',month:'short',year:'numeric'});
const monthLabel=m=>new Date(m+'-01T12:00:00').toLocaleDateString('en-GB',{month:'long',year:'numeric'});
const mb=(key,text)=>`<button type="button" class="btn" data-do="${esc(key)}">${esc(text)}</button>`;
const metric=(label,value)=>`<div class="ledger"><span>${esc(label)}</span><b>${esc(value)}</b></div>`;
const cash58=n=>n==null?'—':money(n);
const icons58={overview:'M3 10L12 3L21 10V21H3Z',collections:'M2 7L12 2L22 7L12 12Z M2 12L12 17L22 12 M2 17L12 22L22 17',sales:'M4 21V13 M12 21V7 M20 21V2',meetings:'M3 5H21V21H3Z M3 10H21 M8 2V7 M16 2V7',more:'M3 12H6 M10 12H14 M18 12H21',team:'M8 11A4 4 0 1 0 8 3A4 4 0 1 0 8 11 M1 21Q8 5 15 21 M16 5Q22 8 16 12 M16 14Q22 15 23 21',alerts:'M3 18L6 15V9A6 6 0 0 1 18 9V15L21 18Z M10 21H14'};
let officer='',tab58='Outstanding',filter58='',branch58='',q58='',days58=120,uid58,epoch58=0;
function go58(k){page=k;render();window.scrollTo(0,0)}
function install58(){
 modal('Install the app',`<h3>iPhone</h3><p>Open the secure app address in Safari. Choose Share, Add to Home Screen, then Add.</p><h3>Android</h3><p>Open the secure address in Chrome. Choose Install app or Add to Home screen from the menu.</p><p>Open the installed app before signing in for the first time.</p>`)
}
function more58(){
 modal('More',`<h3>${esc(S.user.name)}</h3><p>${esc(roleName(S.user.role))} · ${esc(S.user.username)}</p><div class="moreLinks">${workspaceNav().map(([id,icon,title])=>mb(id,title)).join('')}${mb('password','Change password')}${mb('pending','Pending submissions & storage')}${mb('install','Install app')}${mb('logout','Log out')}<small>Dhanlaxmi · V58</small></div>`);
 $('.moreLinks').onclick=e=>{
   const k=e.target.dataset.do;if(!k)return;$('#modal').close();
   if(k==='password')changePassword();else if(k==='pending'){if($('.pendingButton'))$('.pendingButton').click();else toast('Secure storage unavailable.')}else if(k==='logout')logout();else if(k==='install')install58();else go58(k)
 }
}
function shell58(){
 ++epoch58;
 if(uid58!==S.user.id){uid58=S.user.id;branch58=officer=q58=filter58='';tab58='Outstanding';tallyMonth=currentMonth()}
 const role=S.user.role;
 const fourth=role==='salesperson'?['meetings','Activities']:role==='manager'?['team','Team']:role==='accounts'?['accounting','Accounts']:['alerts','Alerts'];
 const items=[['overview','Home'],['collections','Collections'],['sales','Sales'],fourth,['more','More']];
 const active=items.some(([id])=>id===page)?page:'more';
 $('.topbar').insertAdjacentHTML('afterbegin',`<div class="byline"><img src="/icon.png" alt="Dhanlaxmi"><span>${esc(S.user.name)}<small>${esc(roleName(role))}</small></span></div>`);
 $('.layout').insertAdjacentHTML('beforeend',`<nav class="dock">${items.map(([id,name])=>`<button data-to="${id}" ${active===id?'aria-current="page"':''}><svg viewBox="0 0 24 24" width="23" height="23" fill="none" stroke="currentColor" stroke-width="1.6"><path d="${icons58[id]||icons58.collections}"/></svg>${name}</button>`).join('')}</nav>`);
 $('.dock').onclick=e=>{const k=e.target.closest('button')?.dataset.to;if(!k)return;if(k==='alerts'){$('.bell54').dataset.alerts='yes';return $('.bell54').click()}if(k==='more')return more58();if(k==='collections'){officer=branch58=q58=filter58='';tab58='Outstanding'}go58(k)};
 document.body.classList.toggle('compact',mobile());
 if(!mobile())return false;
 if(page==='overview'||page==='collections'||page==='team'&&role==='manager'){report58();return true}
 if(page==='sales'){sales58();return true}
 return false
}
function wheel58(input){
 const d=document.createElement('dialog');d.className='dateWheel';
 const start=input.min||currentMonth()+'-01',end=lastDay(p4Next(currentMonth()));
 const dates=[];for(let day=start;day<=end&&dates.length<64;day=plusDays(day,1))dates.push(day);
 if(!dates.length)return toast('No selectable dates.');
 d.innerHTML=`<header>${mb('cancel','Cancel')}<strong>Payment date</strong>${mb('done','Done')}</header><div class="roll">${dates.map((day,i)=>`<button data-n="${i}">${new Date(day+'T12:00:00').toLocaleDateString('en-GB',{weekday:'short'})}, ${dateLabel(day)}</button>`).join('')}</div>`;
 document.body.append(d);d.onclose=()=>d.remove();d.showModal();
 const r=d.querySelector('.roll'),index=()=>Math.max(0,Math.min(dates.length-1,Math.round(r.scrollTop/48)));
 r.onscroll=()=>Array.from(r.children).forEach((el,i)=>el.classList.toggle('picked',i===index()));
 r.scrollTop=Math.max(0,dates.indexOf(input.value||nowDay()))*48;r.onscroll();
 d.onclick=e=>{if(e.target.dataset.n!=null)r.scrollTop=+e.target.dataset.n*48;
  if(e.target.dataset.do==='done'){input.value=dates[index()];input.dispatchEvent(new Event('change',{bubbles:true}));d.close()}
  if(e.target.dataset.do==='cancel')d.close()};
}
document.addEventListener('click',e=>{
 const i=e.target.closest('input[data-schedule-date],[data-revise] input[type=date],input[data-wheel]');
 if(i){e.preventDefault();wheel58(i)}
});
const sync58=t=>t.company?.last_success?new Date(t.company.last_success).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'numeric',month:'short',hour:'numeric',minute:'2-digit'}):'Awaiting first sync';


async function report58(){
 const root=$('#page'),token=++epoch58,m=tallyMonth,here=page,user=S,home=here==='overview',team=here==='team',role=S.user.role;
 const alive=()=>root.isConnected&&epoch58===token&&S===user&&page===here;
 const full=()=>{root.onclick=null;epoch58++;return team?teamView():home?companyOverview():collections()};
 root.innerHTML='<p>Loading saved figures…</p>';
 try{
 const t=await api('/api/tally?month='+encodeURIComponent(m)+'&view=summary');if(!alive())return;
 const all=t.dealers.filter(d=>d.active),nodes=t.hierarchy?.nodes||[],byName=new Map(nodes.map(n=>[n.name,n])),byId=new Map(nodes.map(n=>[n.id,n]));
 const path=d=>{let n=byName.get(d.parent);const a=[d.parent];while(n?.parent&&a.length<20){n=byId.get(n.parent);if(n)a.unshift(n.name)}return a};
 const grants=(t.group_access?.grants||[]).filter(g=>g.effective&&S.users.some(u=>u.role==='salesperson'&&u.id===g.user_id));
 const owners=new Map(all.map(d=>{
  const ancestry=path(d);
  const matches=grants.filter(g=>ancestry.includes(g.group_name));
  return [d.guid,matches.length?matches.map(g=>g.user_id):[d.salesperson_id]];
 }));
 const scope=()=>home||team?all:all.filter(d=>(!officer||owners.get(d.guid).includes(+officer))&&(!branch58||path(d).includes(branch58)));
 const bal=d=>t.current_party_balances?.[d.guid]?.balance??d.balance??0;
 const target=d=>t.collection_targets?.[d.guid]||0;
 const paid=d=>(t.collection_source||t.daily_through)?t.party_collections?.[d.guid]?.net_collections||0:null;
 const total=(a,f)=>a.reduce((n,d)=>n+(f(d)||0),0);
 const rate=a=>recoveryRate(total(a,paid),total(a,target),t.achievement_ready);
 const breakdown=(a,detail=false)=>{
  if(!t.collection_source&&!t.daily_through)return '';
  const b=collectionSplit(a,t.party_collections);
  const lines=metric('Planned collection',cash58(b.planned))+metric('Unplanned collection',cash58(b.unplanned))+
   (b.review_count?metric('Timing review',cash58(b.timing_review)):'')+
   metric('Planned achievement',b.review_count?'Pending review':recoveryRate(b.planned,total(a,target),t.achievement_ready));
  return detail?lines:'<details class="dealer"><summary>Collection breakdown</summary>'+lines+'</details>';
 };
 const edit=new Set([...(t.planning?.approval_party_ids||[]),...(t.planning?.draft_party_ids||[])]);
 let plans=[],scoreLoaded=false,limit=30,ages,err='',expanded='',mark='',season='',entries;
 const old=d=>ages?.get(d.guid)?.range_amounts?.at(-1)??(days58===120&&t.party_ageing?.status==='ready'?t.party_ageing.parties?.[d.guid]?.priority120??0:null);
 const match=d=>plans.filter(x=>x.party===d.guid&&x.left>0);
 const due=x=>x.due===nowDay(),soon=x=>x.due>nowDay()&&x.due<=plusDays(nowDay(),7);
 function card(d){
  const a=match(d),index=all.indexOf(d),goal=target(d),net=paid(d);
  const can=t.planning?.state!=='closed'&&t.planning?.can_plan&&edit.has(d.guid)&&[currentMonth(),p4Next(currentMonth())].includes(m);
  return `<details class="dealer" data-dealer="${index}" ${expanded===d.guid?'open':''}><summary><strong>${esc(d.name)}</strong><small>${esc(d.parent)}</small>${metric('Outstanding',cash58(bal(d)))}${metric('Over '+days58+' days',cash58(old(d)))}${metric('Target',cash58(goal))}${metric('Collected',cash58(net))}${net!==null&&goal?metric('Pending',cash58(Math.max(0,goal-net))):''}${a.map(x=>`<small class="${x.missed?'miss':'up'}">${esc(x.status)} · ${cash58(x.left)} · ${dateLabel(x.due)}</small>`).join('')}</summary>${breakdown([d],true)}${metric('Opening remaining',cash58(ages?.get(d.guid)?.opening_debit_remaining))}${scheduleDates(t,d.guid)}<div class="actions">${can?mb('target:'+index,goal?'Revise target':'Set target'):''}${mb('age:'+index,'Bill-wise ageing')}${mb('tx:'+index,'Transactions')}${a.filter(x=>x.missed&&role==='salesperson').map(x=>mb('revise:'+plans.indexOf(x),'Revise '+dateLabel(x.due))).join('')}</div></details>`
 }
 function update(){
  const cards=root.querySelector('#cards');if(!cards||!alive())return;
  const oldest=d=>(ages?.get(d.guid)?.bills||[]).reduce((k,v)=>Math.max(k,v.days||0),0);
  const rows=scope().filter(d=>(d.name+' '+d.parent).toLowerCase().includes(q58.toLowerCase())).filter(d=>{
   if(filter58==='Missed')return match(d).some(x=>x.missed);
   if(filter58==='Due today')return match(d).some(due);
   if(filter58==='Upcoming')return match(d).some(soon);
   if(filter58==='Unplanned collection')return !!t.party_collections?.[d.guid]?.unplanned;
   if(filter58==='Timing review')return !!t.party_collections?.[d.guid]?.review_count;
   if(filter58==='No target')return !target(d);
   if(filter58==='Over selected days')return old(d)>0;
   return tab58==='Outstanding'?bal(d)!==0:tab58==='Received'?paid(d)!==null&&paid(d)!==0:tab58==='Follow-ups'?match(d).length:true
  });
  if(filter58==='Highest outstanding')rows.sort((a,b)=>bal(b)-bal(a));
  if(filter58==='Oldest first')rows.sort((a,b)=>oldest(b)-oldest(a));
  cards.innerHTML=rows.slice(0,limit).map(card).join('')+(rows.length>limit?mb('more','Show more'):!rows.length?`<p>${!scoreLoaded&&tab58==='Follow-ups'?'Commitments unavailable or loading.':'No matching records.'}</p>`:'');
  cards.querySelectorAll('details').forEach(el=>el.ontoggle=()=>{if(el.open)expanded=all[+el.dataset.dealer].guid;else if(expanded===all[+el.dataset.dealer].guid)expanded=''})
 }
 function extras(){
  if(!alive())return;
  const box=$('#due58');if(!box)return;
  const waiting=plans.filter(x=>x.left),today=waiting.filter(due);
  box.innerHTML=scoreLoaded?`<h2>Follow-ups</h2><div class="follow58">${[['Missed',waiting.filter(x=>x.missed)],['Due today',today],['Upcoming',waiting.filter(soon)]].map(([label,x])=>`<button data-do="due:${label}"><strong>${new Set(x.map(a=>a.party)).size}</strong>${label==='Upcoming'?'Next 7 days':label}</button>`).join('')}</div>${today.length?'<h2>Due today</h2>'+[...new Set(today.map(x=>x.party))].slice(0,5).map(id=>metric(today.find(x=>x.party===id).name,cash58(total(today.filter(x=>x.party===id),x=>x.left)))).join('')+mb('due:Due today','View all'):''}`:role==='accounts'?'':'<p>Checking commitments…</p>';
  if($('#mark58'))$('#mark58').textContent=mark||'↗';$('#season58').textContent=season||'↗'
 }
 function draw(){
  if(!alive())return;
  const rows=scope(),label=team?'My team':home?role==='admin'?'Company overview':'Home':'Collections';
  const groups=[...new Set(all.flatMap(path).filter(Boolean))].sort();
  const a=rate(rows);
  const hqs=visibleBranchRoots(t).map(g=>g.name).join(', ');
  if(hqs&&role==='salesperson')$('.byline small').textContent=hqs;
  const stateGroups=[...new Set(all.map(d=>path(d).find(x=>x&&x!==t.hierarchy?.root)).filter(Boolean))];
  root.innerHTML=`<section class="mobileReport"><h1>${label}</h1><label class="monthPick">Month<input type="month" value="${esc(m)}" max="${p4Next(currentMonth())}"></label><small>Last sync · ${esc(sync58(t))}</small>
  ${!home&&!team?`<select id="branch"><option value="">All assigned groups</option>${groups.map(g=>`<option ${branch58===g?'selected':''}>${esc(g)}</option>`).join('')}</select>${officer?mb('clear',person(+officer)+' ×'):''}`:''}
  <div class="hero58"><div class="sprout"></div><small>${esc(monthLabel(m))} collection</small><strong>${cash58((t.collection_source||t.daily_through)?total(rows,paid):null)}</strong><p>${a} · Target ${cash58(total(rows,target))}</p>${a.endsWith('%')?`<progress max="100" value="${Math.max(0,parseFloat(a)||0)}"></progress>`:''}</div>${breakdown(rows)}
  ${metric('Current outstanding',cash58(total(rows,d=>Math.max(0,bal(d)))))}<button class="ageChoice" data-do="days">Over ${days58} days ⌄ <b>${rows.length&&rows.every(d=>old(d)!=null)?cash58(total(rows,old)):'Review ageing'}</b></button><small>${esc(err)}</small>
  ${home&&role==='admin'?'<h2>Group collections</h2>'+stateGroups.map((name,i)=>mb('group:'+i,name+' · '+cash58((t.collection_source||t.daily_through)?total(all.filter(d=>path(d).includes(name)),paid):null))).join(''):''}
  ${team||home&&role==='admin'?`<h2>Team collections</h2>${[...new Set(rows.flatMap(d=>owners.get(d.guid)).filter(Boolean))].map(id=>{const r=rows.filter(d=>owners.get(d.guid).includes(id));return mb('officer:'+id,person(id)+' · '+cash58((t.collection_source||t.daily_through)?total(r,paid):null)+' · '+rate(r))}).join('')||'<p>No assigned officers</p>'}`:''}
  ${home?'<div id="due58"></div><button class="cover58" data-do="sales"><i class="wheat"></i>Seasonal sales <span id="season58">↗</span></button>'+(role==='accounts'?'':`<button class="cover58" data-do="performance"><i class="medal"></i>${role==='salesperson'?'My performance':'Team performance'} <span id="mark58">↗</span></button>`):team?'':`<div class="tabs58">${['Outstanding','Targets','Follow-ups','Received'].map(k=>`<button class="${tab58===k?'active':''}" data-do="tab:${k}">${k}</button>`).join('')}</div><input type="search" placeholder="Search dealers" id="find58" value="${esc(q58)}"><select id="filter58">${['All','Highest outstanding','Oldest first','Missed','Due today','Upcoming','No target','Unplanned collection','Timing review','Over selected days'].map(k=>`<option ${filter58===k?'selected':''}>${k}</option>`).join('')}</select><div id="cards"></div>`}
  ${mb('full','Detailed reports')}</section>`;
  root.querySelector('input[type=month]').onchange=e=>{if(e.target.value){tallyMonth=e.target.value;report58()}};
  if($('#branch'))$('#branch').onchange=e=>{branch58=e.target.value;draw()};
  if($('#find58'))$('#find58').oninput=e=>{q58=e.target.value;limit=30;update()};
  if($('#filter58'))$('#filter58').onchange=e=>{filter58=e.target.value;update();if(['Oldest first','Over selected days'].includes(filter58))loadAge()};
  root.querySelectorAll('[data-do^="group:"]').forEach(b=>b.onclick=()=>{branch58=stateGroups[+b.dataset.do.split(':')[1]];officer=q58=filter58='';tab58='Targets';go58('collections')});
  update();extras()
 }
 async function loadAge(d){
  try{
   if(!ages){
    const day=nowDay(),ranges=invoiceRangesFromLimits([days58]);
    const r=await api('/api/tally/invoice-ageing?'+new URLSearchParams({as_of:day,report_start:ageingFY(day)+'-04-01',day_limits:String(days58),ranges:JSON.stringify(ranges)}));
    if(!alive())return;
    ages=new Map(r.parties.map(x=>[x.guid,x]));ages.report=r;err='';draw()
   }
   if(d){const x=ages.get(d.guid);if(x)invoiceColumnDetail(x,ages.report);else toast('No verified ageing for this dealer.')}
  }catch(e){err=e.message;draw();toast(e.message)}
 }
 root.onclick=async e=>{
  const action=e.target.closest('[data-do]')?.dataset.do;if(!action||!alive())return;
  const [key,id]=action.split(':'),d=all[+id];
  if(key==='full')return full();
  if(key==='clear'){officer='';draw()}
  if(key==='tab'){tab58=id;filter58='';limit=30;draw()}
  if(key==='more'){limit+=30;update()}
  if(key==='days'){
   const cap=Math.max(1,(Date.parse(nowDay())-Date.parse(ageingFY(nowDay())+'-04-01'))/86400000+1);
   const n=Number(prompt('Age in days',days58));if(Number.isInteger(n)&&n>0){days58=Math.min(n,cap);ages=null;await loadAge()}
  }
  if(key==='officer'||key==='due'){officer=key==='officer'?id:'';tab58=officer?'Targets':'Follow-ups';filter58=officer?'':id;q58=branch58='';go58('collections')}
  if(['sales','performance'].includes(key))go58(key);
  if(key==='target')openDatedTarget(t,d,report58);
  if(key==='age')await loadAge(d);
  if(key==='tx'){
   try{entries??=(await api('/api/tally?month='+m)).entries;if(alive())modal('Collection transactions · '+esc(d.name),entries.filter(x=>x.ledger_guid===d.guid).map(x=>metric(x.date+' · '+x.kind+' '+x.number,cash58(x.amount))).join('')||'<p>No saved receipts for this month.</p>')}catch(ex){toast(ex.message)}
  }
  if(key==='revise'){
   const x=plans[+id];modal('Revise payment date',`<h3>${esc(x.name)}</h3>${metric('Original commitment',cash58(x.amount))}${metric('Remaining',cash58(x.left))}<label>New date<input type="date" data-wheel min="${nowDay()}" max="${lastDay(p4Next(currentMonth()))}" value="${nowDay()}"></label><p class="error"></p>${mb('save','Save revised date')}`);
   $('#modal [data-do=save]').onclick=async ev=>{ev.target.disabled=true;try{await api('/api/performance',{...x,op:'date',due:$('#modal input').value});$('#modal').close();report58()}catch(ex){$('#modal .error').textContent=ex.message;ev.target.disabled=false}}
  }
 };
 draw();
 if(role!=='accounts'&&!team){
   api('/api/performance?mode=month&month='+m).then(r=>{if(!alive())return;plans=r.scores.flatMap(x=>x.plans);scoreLoaded=true;extras();update()}).catch(e=>{if(alive()){if($('#due58'))$('#due58').textContent='Commitments unavailable: '+e.message;else toast(e.message)}})
 }
 if(home){
  if(role==='salesperson')api('/api/performance?mode=annual&month='+m).then(r=>{mark=r.scores[0]?.total!=null?r.scores[0].total+' / '+(r.policy?.marks?.reduce((a,b)=>a+b,0)||100):'Pending verification';extras()}).catch(()=>{});
  api('/api/seasonal?view=dashboard').then(r=>{const a=r.rows.filter(x=>x.target>0&&x.status==='ready');if(a.length&&a.length===r.rows.filter(x=>x.target>0).length)season=percent(pct(total(a,x=>Number(x.net)),total(a,x=>Number(x.target))));extras()}).catch(()=>{})
 }
 }catch(e){if(alive()){root.innerHTML=`<p>${esc(e.message)}</p>${mb('retry','Retry')}${mb('detail','Detailed reports')}`;root.onclick=ev=>{if(ev.target.dataset.do==='retry')report58();if(ev.target.dataset.do==='detail')full()}}}
}


async function sales58(start='',end=''){
 const root=$('#page'),epoch=++epoch58;root.innerHTML='<p>Loading seasonal sales…</p>';
 try{
  const r=await api('/api/seasonal'+(start?'?'+new URLSearchParams({start,end}):''));
  if(epoch!==epoch58||!root.isConnected)return;
  seasonStart=r.start;seasonEnd=r.end;
  const periods=[...new Set([...(r.target_periods||[]).map(t=>t.start+'|'+t.end),r.start+'|'+r.end])].sort();
  const pos=periods.indexOf(r.start+'|'+r.end),products=new Map(r.products.map(p=>[p.id,p]));
  let returns=false;
  function draw(){
   const crops=new Map();
   for(const x of r.rows){
     const key=products.get(x.product)?.crop||'Other';
     if(!crops.has(key))crops.set(key,new Map());
     const group=crops.get(key);if(!group.has(x.product))group.set(x.product,[]);group.get(x.product).push(x);
   }
   function summary(name,rows){
    const sum=k=>rows.reduce((a,x)=>a+Number(x[k]||0),0);
    const values=returns?[sum('supply'),sum('returns')]:[sum('target'),sum('net')];
    const rate=rows.every(x=>!x.status||x.status==='ready')&&r.source_id?percent(pct(values[1],values[0])):'N/A';
    return `<div class="cropRow"><b>${esc(name)}</b><span>${!r.source_id&&returns?'—':packetNumber(values[0])}</span><span>${r.source_id?packetNumber(values[1]):'—'}</span><b>${rate}</b></div>`
   }
   const detail=[...crops].map(([name,items])=>`<details class="crop"><summary>${summary(name,[...items.values()].flat())}</summary>${[...items.values()].map(rows=>`<details><summary>${summary(rows[0].product_name,rows)}</summary><small>Dealer · Net packets · Returns</small>${rows.flatMap(x=>x.dealers||[]).map(d=>metric(d.name,packetNumber(d.net)+' · '+packetNumber(d.returns))).join('')||'<p>No dealer entries.</p>'}</details>`).join('')}</details>`).join('');
   root.innerHTML=`<h1>Seasonal sales</h1><select id="seasons">${periods.map((s,i)=>`<option value="${i}" ${i===pos?'selected':''}>${s.split('|').map(dateLabel).join(' – ')}</option>`).join('')}</select>
   <div class="seasonBtns">${mb('prev','‹ Previous')}${mb('next','Next ›')}${mb('up','Upcoming')}</div>
   <div class="tabs58"><button data-do="sales" class="${!returns?'active':''}">Sales</button><button data-do="return" class="${returns?'active':''}">Returns</button></div>
   <div class="cover58"><i class="wheat"></i>${returns?'Sales returns':'Crop achievement'}</div>
   <small>Packets · Expand crop and product for details</small><div class="cropRow"><b>Crop</b>${returns?'<b>Supply</b><b>Return</b><b>Rate</b>':'<b>Target</b><b>Net sale</b><b>Achieved</b>'}</div>${detail||'<p>No mapped products for this period.</p>'}${mb('full','Detailed reports & settings')}`;
   const open=i=>{if(!periods[i])return toast('No saved season for this selection.');sales58(...periods[i].split('|'))};
   $('#seasons').onchange=e=>open(+e.target.value);
   root.onclick=e=>{
    const k=e.target.dataset.do;
    if(k==='full'){root.onclick=null;seasonalView()}
    if(k==='return'||k==='sales'){returns=k==='return';draw()}
    if(k==='prev'||k==='next'||k==='up')open(k==='prev'?pos-1:k==='next'?pos+1:periods.findIndex(p=>p.slice(0,10)>nowDay()))
   }
  }
  draw()
 }catch(e){if(root.isConnected&&epoch===epoch58){root.innerHTML=`<p>${esc(e.message)}</p>${mb('full','Detailed reports')}`;root.onclick=()=>{root.onclick=null;seasonalView()}}}
}
function camera58(f){
 const box=f.querySelector('#meetingPhoto'),v=box.querySelector('video'),preview=box.querySelector('img'),b=box.querySelector('button');
 let stream;
 function stop(){stream?.getTracks().forEach(t=>t.stop());stream=null;v.srcObject=null;v.hidden=true}
 const dialog=$('#modal');
 dialog.addEventListener('close',stop,{once:true});
 f.elements.kind.addEventListener('change',stop);
 b.onclick=async()=>{
  try{
   if(!stream){
    if(!navigator.mediaDevices?.getUserMedia)throw Error('Open the app over HTTPS and allow camera access.');
    b.disabled=true;stream=await navigator.mediaDevices.getUserMedia({video:{facingMode:{ideal:'environment'},width:{ideal:1440}},audio:false});
    if(!f.isConnected||!dialog.open||box.hidden){stop();return}
    f.photoBlob=null;v.hidden=false;preview.hidden=true;v.srcObject=stream;await v.play();b.textContent='Take photo';return
   }
   if(!v.videoWidth)return;
   const c=document.createElement('canvas'),scale=Math.min(1,1200/Math.max(v.videoWidth,v.videoHeight));c.width=v.videoWidth*scale;c.height=v.videoHeight*scale;
   c.getContext('2d').drawImage(v,0,0,c.width,c.height);stop();
   preview.src=c.toDataURL('image/jpeg',.88);preview.hidden=false;
   b.disabled=true;f.photoBlob=new Promise(ok=>c.toBlob(ok,'image/jpeg',.88));await f.photoBlob;b.textContent='Retake';f.querySelector('.error').textContent=''
  }catch(e){stop();b.textContent='Open camera';f.querySelector('.error').textContent=e.message}finally{b.disabled=false}
 }
}



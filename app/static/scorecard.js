'use strict';
function scorePhotoForm(f){
 const e=f.elements;
 f.querySelector('.form-grid').insertAdjacentHTML('afterend','<section id="meetingPhoto"><video muted playsinline hidden></video><img alt="Meeting preview" hidden><button type="button" class="btn">Open camera</button></section>');
 camera58(f);
 const toggle=()=>{
  const farmer=e.kind.value==='farmer_meeting';
  for(const k of ['dealer_guid','next_action','next_date']){
   e[k].closest('label').hidden=farmer;e[k].disabled=farmer&&k!=='event_time';
  }
  f.querySelector('#meetingPhoto').hidden=!farmer;
  e.outcome.closest('label').firstChild.textContent=farmer?'Product name':'Outcome';
  f.querySelectorAll('.detail-text').forEach(x=>x.hidden=farmer);
 };
 e.kind.addEventListener('change',toggle);toggle();
}
async function scorePhoto(f){
 const file=await f.photoBlob;
 if(!file)throw Error('Take a meeting photo first.');
 const img=await createImageBitmap(file),c=document.createElement('canvas'),scale=Math.min(1,1000/Math.max(img.width,img.height));
 c.width=img.width*scale;c.height=img.height*scale;
 const ctx=c.getContext('2d');ctx.drawImage(img,0,0,c.width,c.height);img.close();

 ctx.fillStyle='#102637';ctx.fillRect(0,c.height-42,c.width,42);ctx.fillStyle='white';ctx.font='16px sans-serif';
 ctx.fillText([f.elements.date.value,f.elements.location.value,f.elements.outcome.value].join('  ·  '),10,c.height-15,c.width-20);
 for(const quality of [.72,.60,.48,.35]){
   const photo=c.toDataURL('image/jpeg',quality);
   if(photo.length<=750000)return {photo,participants:Number(f.elements.participants.value)};
 }
 throw Error('Photo too large. Retake it before saving.');
}
let scoreSeq=0,scoreNext=null,scoreTimer;
const scoreFmt=x=>x==null?'N/A':qty(x);
const scoreMoney=x=>'₹'+qty(x/100);
const scoreNames=['Collection quality','Sales achievement','Sales return control','Farmer activities'];
function scoreSettings(r){
 const p=r.policy;
 const input=(label,key,v)=>`<label>${esc(label)}<input required type="number" min="0" step="any" name="${key}" value="${v}"></label>`;
 return disclosure('Admin · Performance settings',`<form id="scoreConfig"><h3>Marks out of 100</h3><div class="form-grid">${scoreNames.map((n,i)=>input(n,'m'+i,p.marks[i])).join('')}</div>
 <h3>Collection periods and annual credit</h3><div class="form-grid">${p.days.map((v,i)=>input(['Due by day','Second limit','Third limit'][i],'d'+i,v)).join('')}
 ${p.credit.map((v,i)=>input(['On time %','Second period %','Third period %','Later %','Opening %'][i],'c'+i,v)).join('')}</div>
 <h3>Returns and targets</h3><label>Inclusive upper % = marks, one per line<textarea name="slabs" rows="4">${p.slabs.map(x=>x.join(' = ')).join('\n')}</textarea></label>
 ${input('Above final limit','above',p.above)}
 <label>Highlight any return in red for these crops<input name="red" value="${esc(p.red.join(', '))}"></label>
 <label><input type="checkbox" name="cap" ${p.capProduct?'checked':''}> Cap each product at its target before combining sales</label>
 <h3>Commitment follow-up</h3><div class="form-grid">${input('Remind days before','reminder',p.reminder)}${input('Highlight days overdue','escalate',p.escalate)}${input('Highlight after revisions','repeats',p.repeats)}</div>
 <button class="btn primary">Preview changes</button></form>
 ${disclosure('Previous settings',r.history.map(h=>`<p>Revision ${h.rev} · ${esc(h.at)} · User ${h.actor}</p><code>${esc(h.value)}</code>`).join(''))}`);
}
function scoreBindConfig(r,q){
 const f=$('#scoreConfig');if(!f)return;
 f.onsubmit=async ev=>{
  ev.preventDefault();
  try{
   const a=new FormData(f),num=k=>Number(a.get(k)),arr=(k,n)=>Array.from({length:n},(_,i)=>num(k+i));
   const policy={marks:arr('m',4),days:arr('d',3),credit:arr('c',5),slabs:a.get('slabs').trim().split(/\n/).map(row=>row.split('=').map(x=>x.trim()?Number(x):NaN)),above:num('above'),red:a.get('red').split(',').map(x=>x.trim()).filter(Boolean),capProduct:a.has('cap'),reminder:num('reminder'),escalate:num('escalate'),repeats:num('repeats')};
   const data={rev:r.rev,policy},preview=await api('/api/performance',{...data,op:'preview',query:q});
   modal('Review scoring changes',`<p>Preview for ${esc(r.start)} through ${esc(r.stop)}. Saving applies these rules to every officer and every period.</p>
   ${table(['Officer','Before','After'],preview.scores.map(x=>`<tr><td>${esc(x.name)}</td><td>${r.scores.find(y=>y.id===x.id)?.marks.map(scoreFmt).join(' / ')}</td><td>${x.marks.map(scoreFmt).join(' / ')}</td></tr>`))}
   <p>Collection / Sales / Returns / Activities</p><button id="scoreApply" class="btn primary">Apply to all periods</button>`);
   $('#scoreApply').onclick=async()=>{try{await api('/api/performance',{...data,op:'settings'});$('#modal').close();scoreView(q)}catch(e){toast(e.message)}};
  }catch(e){toast(e.message)}
 };
}
function scoreCard(x,r,idx){
 const season=r.mode!=='month',monthly=r.mode!=='season',admin=S.user.role==='admin';
 const parts=x.marks.map((m,i)=>((i===0||i===3)?monthly:season)?`<div><small>${scoreNames[i]}</small><strong>${scoreFmt(m)} / ${r.policy.marks[i]}</strong></div>`:'').join('');
 const plans=x.plans.length?disclosure('Payment follow-up · '+x.plans.filter(a=>a.missed).length+' need a date',table(['Dealer','Original','Due','Revisions','Commitment','Balance','Status'],x.plans.map((a,j)=>`<tr><td>${esc(a.name)}</td><td>${a.original}</td><td>${a.due}</td><td>${a.revision}</td><td>${scoreMoney(a.amount)}</td><td>${scoreMoney(a.left)}</td><td class="${a.alert||a.missed?'scoreWarn':''}">${a.status}${a.missed&&S.user.role==='salesperson'?`<form data-revise="${idx},${j}"><input type="date" required min="${fieldToday()}" max="${lastDay(p4Next(currentMonth()))}"><button class="btn">Revise date</button></form>`:''}</td></tr>`)),x.plans.some(a=>a.missed)):'';
 const sums=k=>x.details.reduce((t,d)=>t+d[k],0);
 const bills=monthly?disclosure('Collections through '+x.through+' · '+scoreMoney(sums(2))+' weighted / '+scoreMoney(sums(1))+' eligible',
 (x.missing.length?disclosure('N/A · verify '+x.missing.length+' dealer records',x.missing.map(esc).join('<br>')):'')+
 x.details.map(([name,n,w,detail])=>disclosure(name+' · '+scoreMoney(w)+' / '+scoreMoney(n),table(['Bill','Date','Due','Eligible','Unpaid','Recovery · credit'],detail.map(([ref,b,d,amt,left,list])=>`<tr><td>${esc(ref)}</td><td>${b}</td><td>${d}</td><td>${scoreMoney(amt)}</td><td>${scoreMoney(left)}</td><td>${list.map(([day,v,c])=>day+' · '+scoreMoney(v)+' × '+c+'%').join('<br>')}</td></tr>`)))).join('')):'';
 const prod=season?disclosure('Product details · overall return '+(x.pct==null?'N/A':qty(x.pct)+'%'),`<p>Use original billing ₹ per packet. Missing rates or unresolved data can prevent scoring.</p>`+table(['HQ / season','Product','Rate ₹','Target','Supply','IPT net','Return','Net','Achievement','Return %','Marks'],x.products.map((a,j)=>`<tr><td>${esc(a.group)}<br>${a.start} – ${a.end}</td><td>${esc(a.name)}${a.ready?'':' · Review'}</td><td>${admin?`<input type="number" min="0" step="any" class="scoreRate" data-rate="${idx},${j}" value="${a.rate||''}">`:scoreFmt(a.rate)}</td><td>${qty(a.target)}</td><td>${qty(a.supply)}</td><td>${qty(a.ipt_in-a.ipt_out)}</td><td>${qty(a.returns)}</td><td>${qty(a.net)}</td><td>${a.target?qty(100*a.net/a.target)+'%':'N/A'}</td><td class="${a.red?'scoreWarn':''}">${a.pct==null?'N/A':qty(a.pct)+'%'}</td><td>${scoreFmt(a.points)}</td></tr>`))+(admin?'<button class="btn" data-rates>Save changed rates</button>':'')):'';
 const acts=monthly?disclosure('Farmer meetings · '+x.done+' / '+(x.target||'No target'),x.activities.map(([id,d,v,n])=>`<button class="btn" data-proof="${id}">${d} · ${esc(v)} · ${esc(n)}</button>`).join('')):'';
 return panel(esc(x.name),'',`<div class="panel-body">${mobile()&&r.mode==='annual'?'<div class="cover58"><i class="medal"></i>Annual score<span>'+(x.total==null?'N/A · Pending verification':scoreFmt(x.total)+' / '+r.policy.marks.reduce((a,b)=>a+b,0))+'</span></div>':''}<p>${x.groups.map(esc).join(' · ')}</p><div class="scoreGrid">${parts}${r.mode==='annual'&&!mobile()?`<div><small>Annual total</small><strong>${scoreFmt(x.total)} / ${r.policy.marks.reduce((a,b)=>a+b,0)}</strong></div>`:''}</div>${plans+(S.user.role==='salesperson'?prod:bills+prod+acts)}</div>`);
}

async function scoreView(q={}){
 if(scoreNext){q=scoreNext;scoreNext=null}
 clearInterval(scoreTimer);
 const seq=++scoreSeq;
 $('#page').innerHTML='<div class="loading">Calculating from saved records…</div>';
 try{
  const r=await api('/api/performance?'+new URLSearchParams(q));
  if(seq!==scoreSeq||page!=='performance')return;
  q={month:r.month,mode:r.mode,season:r.chosen[0]?.join('|')||''};
  const options=[['month','Monthly'],['season','Season'],['annual','Annual']].map(([k,n])=>`<option value="${k}" ${r.mode===k?'selected':''}>${n}</option>`).join('');
  $('#page').innerHTML=heading(S.user.role==='salesperson'?'My performance':'Performance','')+`<form id="scoreQuery" class="toolbar"><select name="mode">${options}</select>
  <label>Month in financial year<input type="month" name="month" value="${r.month}"></label>
  <label>Season<select name="season"><option value="">Latest</option>${r.periods.map(a=>`<option value="${a.join('|')}" ${q.season===a.join('|')?'selected':''}>${a.join(' – ')}</option>`).join('')}</select></label>
  <button class="btn primary">Show results</button></form>
  <p class="notice">Provisional · ${r.start} to ${r.stop} · Current assignments · Rules v${r.rev}. N/A means no eligible amount, no target or incomplete evidence.</p>
  ${r.errors.map(esc).join('<br>')}
  ${r.hierarchy.length?disclosure('Return percentage by group',table(['Group path','Return by value','Flagged crop returned'],r.hierarchy.map(([label,pct,red])=>`<tr><td>${esc(label)}</td><td>${pct==null?'N/A':qty(pct)+'%'}</td><td class="scoreWarn">${red?'Yes':''}</td></tr>`))):''}
  ${S.user.role==='admin'?scoreSettings(r):''}
  ${r.mode==='season'&&!r.chosen.length?'No seasonal target periods available.':''}
  ${r.scores.length?r.scores.map((x,i)=>scoreCard(x,r,i)).join(''):empty('No assigned sales groups available.')}`;
  if(mobile()){
    const f=$('#scoreQuery');
    f.insertAdjacentHTML('beforebegin','<div id="switchScore" class="seasonBtns">'+mb('prev','‹ Previous')+mb('next','Next ›')+'</div>');
    $('#switchScore').onclick=e=>{
      const k=e.target.dataset.do;if(!k)return;
      const n=k==='next'?1:-1;
      if(r.mode==='season'){
        const menu=f.elements.season;
        if(menu.selectedIndex+n<1||menu.selectedIndex+n>=menu.options.length)return toast('No other saved season.');
        menu.selectedIndex+=n;
      }else f.elements.month.stepUp(n*(r.mode==='annual'?12:1));
      f.requestSubmit()
    };
    f.elements.mode.onchange=()=>f.requestSubmit();
  }
  $('#scoreQuery').onsubmit=e=>{e.preventDefault();scoreView(Object.fromEntries(new FormData(e.target)))};
  scoreBindConfig(r,q);
  scoreTimer=setInterval(async()=>{
   if(seq!==scoreSeq||page!=='performance'||!S){clearInterval(scoreTimer);return}
   if(document.hidden||$('#modal').open||document.activeElement?.matches('input,select,textarea'))return;
   try{
    const v=await api('/api/performance?version=1');
    if(page==='performance'&&seq===scoreSeq&&v.rev!==r.rev)scoreView(q);
   }catch(e){clearInterval(scoreTimer)}
  },60000);
  document.querySelectorAll('[data-proof]').forEach(b=>b.onclick=()=>fieldHistory('activity',Number(b.dataset.proof)));
  document.querySelectorAll('[data-revise]').forEach(f=>f.onsubmit=async e=>{
   e.preventDefault();const [i,j]=f.dataset.revise.split(','),x=r.scores[i].plans[j];
   try{await api('/api/performance',{...x,op:'date',due:f.querySelector('input').value});scoreView(q)}catch(err){toast(err.message)}
  });
  document.querySelectorAll('[data-rates]').forEach(b=>b.onclick=async()=>{
   const rates=[];
   document.querySelectorAll('[data-rate]').forEach(el=>{
    const [i,j]=el.dataset.rate.split(','),{hq,product,start,end,rate}=r.scores[i].products[j];
    if(Number(el.value)!==(rate||0))rates.push({hq,product,start,end,rate:Number(el.value)});
   });
   if(!rates.length)return toast('No rates changed.');
   try{await api('/api/performance',{op:'rates',rev:r.rev,rates});scoreView(q)}catch(e){toast(e.message)}
  });
 }catch(e){if(page==='performance'&&seq===scoreSeq)$('#page').innerHTML=empty(esc(e.message))}
}

'use strict';
let seasonStart='',seasonEnd='',seasonReport=null,seasonHQ='',seasonTimer=null;
const seasonMoney=x=>'₹'+new Intl.NumberFormat('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2}).format(Number(x)/100);
const packetNumber=x=>x===null||x===undefined?'—':new Intl.NumberFormat('en-IN',{maximumFractionDigits:6}).format(Number(x));
function seasonDates(){
  const d=new Date(),day=new Date(d.getTime()+330*60000).toISOString().slice(0,10),year=Number(day.slice(0,4))-(day.slice(5,7)<'04'?1:0);
  return {start:year+'-04-01',end:day};
}
async function seasonalView(){
  const defaults=seasonDates();
  if(!seasonStart||!seasonEnd){try{const initial=await api('/api/seasonal');seasonStart=initial.start;seasonEnd=initial.end;}catch(e){seasonStart=defaults.start;seasonEnd=defaults.end;}}
  if(page!=='sales')return;
  $('#page').innerHTML=heading('Seasonal sales','HQ product targets and achievement · packets only')+`<section class="panel panel-body"><div class="form-grid"><label>Timeline begins<input id="season-start" type="date" value="${esc(seasonStart)}"></label><label>Timeline ends<input id="season-end" type="date" value="${esc(seasonEnd)}"></label></div><div id="season-progress" role="status"></div></section><div id="season-content">Loading saved data…</div>`;
  const changed=async()=>{seasonStart=$('#season-start').value;seasonEnd=$('#season-end').value;await seasonLoad();};
  $('#season-start').onchange=changed;$('#season-end').onchange=changed;
  await seasonLoad();
}
async function seasonLoad(poll=false){
  if(page!=='sales')return;
  if(seasonTimer){clearTimeout(seasonTimer);seasonTimer=null;}
  try{
    const requestedStart=seasonStart,requestedEnd=seasonEnd;
    const query=new URLSearchParams({start:requestedStart,end:requestedEnd});let r=null;
    if(poll&&seasonReport?._result_version&&seasonReport.start===requestedStart&&seasonReport.end===requestedEnd){
      const version=await api('/api/performance/version?domain=seasonal&'+query);
      if(version.result_version===seasonReport._result_version)r=seasonReport;
    }
    if(!r){r=await api('/api/seasonal?'+query);
      if(page!=='sales'||seasonStart!==requestedStart||seasonEnd!==requestedEnd)return;seasonReport=r;seasonDraw(r);
    }
    const status=await api('/api/tally/status');if(page!=='sales')return;
    const run=status.last_run;
    if($('#season-read'))$('#season-read').disabled=run?.status==='running';
    if(S.user.role==='admin')$('#season-progress').textContent=run?'Latest export: '+run.status+' · '+run.detail:'';
    if(run?.status==='running'&&S.user.role==='admin'){
      $('#season-progress').innerHTML+=` <button class="btn" id="season-stop">Stop read</button>`;
      $('#season-stop').onclick=async()=>{try{const result=await api('/api/tally/cancel',{run_id:run.id});toast(result.message);}catch(e){toast(e.message);}};
    }
    seasonTimer=setTimeout(()=>{if(page==='sales'&&S)seasonLoad(true);},run?.status==='running'?2000:30000);seasonTimer?.unref?.();
  }catch(e){if(page==='sales')$('#season-content').innerHTML=`<div class="notice warn">${esc(e.message)}</div>`;}
}
function seasonDraw(r){
  if(seasonHQ&&!r.hqs.some(h=>h.id===seasonHQ))seasonHQ='';
  const admin=S.user.role==='admin';
  $('#season-content').innerHTML=(admin?`<div class="notice">${esc(r.message)}${r.excluded_bulk?.length?'<details><summary>Excluded bulk seed ('+r.excluded_bulk.length+' labels)</summary>'+r.excluded_bulk.map(x=>esc(x.item)+' / '+esc(x.unit)+' / '+Number(x.lines)+' lines').join('<br>')+'</details>':''}${r.saved?'<br>Inventory coverage '+esc(r.coverage_from||r.start)+' to '+esc(r.coverage_to||r.end):''}</div>`:'')+
    `<div class="toolbar">${r.hqs.length>1?`<label>HQ <select id="season-hq"><option value="">All allocated HQs</option>${r.hqs.map(h=>`<option value="${esc(h.id)}" ${seasonHQ===h.id?'selected':''}>${esc(h.name)}</option>`).join('')}</select></label>`:''}${r.can_read&&admin?'<button class="btn" id="season-read">Sync inventory</button>':''}${r.can_target?'<button class="btn" id="season-target">Set product target</button>':''}</div>${seasonTargetPeriods(r)}<div id="season-totals"></div><div id="season-grid"></div>`+
    (r.can_manage?`<details class="season-maintenance"><summary>Product setup & stock review</summary>${r.can_create_product?'<div class="toolbar"><button class="btn" id="season-bulk">Suggest products from saved items</button><button class="btn" id="season-product">Add product / packet size</button></div><div id="season-bulk-review"></div>':''}`+
    (r.can_create_product?seasonMappingPanel(r)+seasonProductsPanel(r)+seasonInvestigationPanel(r):'')+
    (r.issues.length?panel('Stock evidence needing review','Affected HQ achievement is held until reviewed. Showing up to 200 items; total '+(r.issue_count??r.issues.length)+'. Monetary credit notes without inventory are excluded.',r.issues.map((v,i)=>`<details class="panel-body"><summary>${esc(v.date)} ${esc(v.number)} · ${esc(v.message)}</summary>${v.can_review?`<p>${esc(v.narration||'No narration')}</p>${table(['Ledger','Debit (+) / credit (−) · INR'],v.ledgers.map(l=>`<tr><td>${esc(l.name)}</td><td>${seasonMoney(l.amount)}</td></tr>`))}${table(['Stock item','Billed source quantity','Source unit'],v.items.map(l=>`<tr><td>${esc(l.name)}</td><td>${esc(l.qty)}</td><td>${esc(l.unit)}</td></tr>`))}<button class="btn" data-season-review="${i}">Review classification</button>`:'<p>Accounts review required. Other dealer evidence is restricted.</p>'}</details>`).join('')):'')+ '</details>':'');
  if($('#season-hq'))$('#season-hq').onchange=e=>{seasonHQ=e.target.value;seasonDraw(r);};seasonGrid(r);
  if($('#season-product'))$('#season-product').onclick=seasonProductForm;
  if($('#season-bulk'))$('#season-bulk').onclick=()=>seasonBulkReview(r);
  if($('#season-target'))$('#season-target').onclick=()=>seasonTargetForm(r);
  document.querySelectorAll('[data-season-period]').forEach(button=>button.onclick=async()=>{const t=r.target_periods[Number(button.dataset.seasonPeriod)];seasonStart=t.start;seasonEnd=t.end;seasonHQ=t.hq;await seasonalView();});
  if(S.office_only)$('#season-read')?.remove();
  if($('#season-read'))$('#season-read').onclick=async e=>{
    // Always use current visible controls, not a stale previously loaded timeline.
    const a=$('#season-start').value,b=$('#season-end').value;
    modal('Read inventory evidence',`<p>Read the available inventory for timeline ${esc(a)} to ${esc(b)} from the configured local Tally company? This saves inventory evidence for app calculations. A future season end is allowed; the read stops at today or the authorised coverage end, whichever is earlier.</p><p class="detail-text">Keep the correct Tally company open. On the first read, copy any exact error before retrying. The new inventory query needs live acceptance.</p><button id="season-confirm-read" class="btn primary">Start one export-only read</button>`);
    $('#season-confirm-read').onclick=async event=>{event.target.disabled=true;try{const result=await api('/api/seasonal',{operation:'read',start:a,end:b});seasonStart=a;seasonEnd=b;$('#modal').close();toast(result.message);await seasonLoad();}catch(err){event.target.disabled=false;toast(err.message);}};
  };
  document.querySelectorAll('[data-season-map]').forEach(b=>b.onclick=()=>seasonMappingForm(r,r.unmapped[Number(b.dataset.seasonMap)]));
  document.querySelectorAll('[data-season-editmap]').forEach(b=>b.onclick=()=>{const m=r.mappings[Number(b.dataset.seasonEditmap)];seasonMappingForm(r,{item:m.item,unit:m.unit},m);});
  document.querySelectorAll('[data-season-unmap]').forEach(b=>b.onclick=()=>seasonUnmapForm(r,r.mappings[Number(b.dataset.seasonUnmap)]));
  document.querySelectorAll('[data-season-lifecycle]').forEach(b=>b.onclick=()=>seasonProductAction(r,r.products[Number(b.dataset.seasonLifecycle)],b.dataset.operation));
  if($('#season-investigate-form'))$('#season-investigate-form').onsubmit=async e=>{
    e.preventDefault();const b=e.submitter;b.disabled=true;
    try{const result=await api('/api/seasonal/investigation?'+new URLSearchParams({start:r.start,end:r.end,search:$('#season-investigate-search').value}));$('#season-investigate-results').innerHTML=seasonInvestigationRows(result);}
    catch(err){$('#season-investigate-results').textContent=err.message;}finally{b.disabled=false;}
  };
  document.querySelectorAll('[data-season-review]').forEach(b=>b.onclick=()=>seasonReviewForm(r,r.issues[Number(b.dataset.seasonReview)]));
  document.querySelectorAll('[data-season-edittarget]').forEach(b=>b.onclick=()=>seasonTargetForm(r,r.rows[Number(b.dataset.seasonEdittarget)]));
}
// A mapped subtotal can be shown provisionally; final acceptance stays server-controlled.
function seasonGroups(r,hq=seasonHQ){
  const groups=new Map(),saved=Boolean(r.source_id);
  for(const x of r.rows.filter(x=>!hq||x.hq===hq)){
    if(!groups.has(x.product))groups.set(x.product,{name:x.product_name,packing:x.packing_kg,target:0,net:0,known:saved,ready:true,hasTarget:false,plannedNet:0,partial:false,reasons:new Set()});
    const g=groups.get(x.product);g.net+=Number(x.net);g.target+=Number(x.target||0);g.hasTarget||=x.target!==null;
    for(const reason of x.review_reasons||[])g.reasons.add(reason);
    g.ready&&=x.status==='ready';g.partial||=x.status==='partial_scope';if(Number(x.target)>0)g.plannedNet+=Number(x.net);
  }
  for(const p of r.products||[])if(!groups.has(p.id))groups.set(p.id,{name:p.name,packing:p.packing,target:0,net:0,plannedNet:0,hasTarget:false,known:saved&&!(r.issue_count||r.unmapped_count||r.unallocated_parties),ready:saved&&!(r.issue_count||r.unmapped_count||r.unallocated_parties),partial:r.hqs.filter(h=>!hq||h.id===hq).some(h=>h.complete===false)});
  return [...groups.values()];
}
function seasonRate(g){return g.known&&!g.partial&&g.target>0?packetNumber(g.plannedNet*100/g.target)+'%':'—';}
function seasonGrid(r){
  const all=seasonGroups(r),saved=Boolean(r.source_id),target=all.reduce((n,x)=>n+x.target,0),net=all.reduce((n,x)=>n+(x.known?x.net:0),0),planned=all.filter(x=>x.target>0),plannedNet=planned.reduce((n,x)=>n+x.plannedNet,0);
  const complete=saved&&all.every(x=>x.known&&x.ready&&!x.partial),plannedKnown=planned.length>0&&planned.every(x=>x.known&&!x.partial)&&!all.some(x=>x.partial),plannedReady=plannedKnown&&planned.every(x=>x.ready);
  const badge=label=>'<span class="minor season-result-note">'+label+'</span>';
  $('#season-totals').innerHTML=`<div class="stats season-summary">${stat('Target',packetNumber(target),'Packets')}${stat('Net sold',saved?packetNumber(net)+(complete?'':badge('Provisional · mapped packets only')):'—','Packets')}${stat('Achievement',plannedKnown?packetNumber(plannedNet*100/target)+'%'+(plannedReady?'':badge('Provisional · stock review pending')):'—','Targeted HQ / products only')}</div>`;
  $('#season-grid').innerHTML=panel('Product achievement','Packets',table(['Product','Target','Net sold','Achievement'],all.map(g=>{
    const status=!saved?'Awaiting sync':g.partial?'Partial HQ access':!g.known?'Unresolved stock items':!g.ready?'Pending review':'';
    const provisional=g.known&&!g.ready&&!g.partial&&g.target>0;
    const reasons=g.reasons?.size?'<details><summary>Review hold</summary>'+[...g.reasons].map(esc).join('<br>')+'</details>':'';
    return `<tr><td>${esc(g.name)}${g.packing?'<span class="minor">'+esc(g.packing)+' kg packet</span>':''}${status?'<span class="pill warn">'+status+'</span>':''}${reasons}</td><td>${g.hasTarget?packetNumber(g.target):'—'}</td><td>${g.known?packetNumber(g.net):'—'}</td><td>${seasonRate(g)}${provisional?badge('Provisional · stock review pending'):''}</td></tr>`;
  })));
}

function seasonTargetPeriods(r){
  const periods=(r.target_periods||[]).map((t,i)=>({...t,index:i})).filter(t=>!seasonHQ||t.hq===seasonHQ);
  const message='Targets belong to their saved timeline. Changing report dates never deletes, copies or prorates them.';
  if(!periods.length)return `<p class="detail-text">No saved target timeline available for this HQ. ${message}</p>`;
  return `<details class="panel panel-body"><summary>Saved target timelines (${periods.length})</summary><p>${message} Select Open to view a saved timeline; its sales still require matching inventory coverage.</p>${table(['HQ','Timeline','Products','Target packets',''],periods.map(t=>`<tr><td>${esc(t.hq_name)}</td><td>${esc(t.start)} to ${esc(t.end)}</td><td>${t.products}</td><td>${packetNumber(t.packets)}</td><td><button class="btn" data-season-period="${t.index}">Open</button></td></tr>`))}</details>`;
}

function seasonMappingPanel(r){
  return panel('Product / packet mapping','Map each exact source stock item and unit once. Other source units are converted to packets.',table(['Source item','Source unit','Action'],r.unmapped.map((m,i)=>`<tr><td>${esc(m.item)}</td><td>${esc(m.unit)}</td><td><button class="btn" data-season-map="${i}">Map / check conversion</button></td></tr>`))+`<details class="panel-body"><summary>Saved mappings (${r.mappings.length})</summary>${table(['Item','Unit','Product','Conversion','Action'],r.mappings.map((m,i)=>`<tr><td>${esc(m.item)}</td><td>${esc(m.unit)}</td><td>${esc(r.products.find(p=>p.id===m.product)?.name||'')}</td><td>${esc(m.mode)}${m.mode==='factor'?' × '+esc(m.factor):''}</td><td><button class="btn" data-season-editmap="${i}">Remap</button> <button class="btn" data-season-unmap="${i}">Remove mapping</button></td></tr>`))}</details><details class="panel-body"><summary>Mapping change history (latest 100)</summary>${table(['When','Item / unit','Revision','Before → after'],(r.mapping_history||[]).map(h=>`<tr><td>${esc(h.at)}</td><td>${esc(h.item)} / ${esc(h.unit)}</td><td>${h.revision}</td><td>${h.before_product??'Unmapped'} → ${h.after_product??'Unmapped'}</td></tr>`))}</details>`);
}
function seasonProductsPanel(r){
  return panel('Products','Archive keeps targets and results. Delete is available only for an unused product with no linked history.',table(['Product','Packet kg','State','Dependencies','Action'],r.products.map((p,i)=>{
    if(p.packet_only)return '';
    const deps=p.dependencies||{},linked=Object.values(deps).some(n=>n>0);
    return `<tr><td>${esc(p.name)}</td><td>${esc(p.packing)}</td><td>${p.archived?'Archived':'Active'}</td><td>${Object.entries(deps).map(([k,v])=>esc(k)+': '+v).join(' · ')}</td><td><button class="btn" data-season-lifecycle="${i}" data-operation="${p.archived?'restore_product':'archive_product'}">${p.archived?'Restore':'Archive'}</button> <button class="btn" data-season-lifecycle="${i}" data-operation="delete_product" ${linked?'disabled':''}>Delete unused</button></td></tr>`;
  })));
}
function seasonProductAction(r,p,operation){
  seasonForm(operation==='delete_product'?'Delete unused product':operation==='archive_product'?'Archive product':'Restore product',`<p>${esc(p.name)} · ${esc(p.packing)} kg/packet</p><p>${operation==='delete_product'?'This removes this unused product. The server checks mappings, targets and history again before deleting.':operation==='archive_product'?'Existing targets, saved sales and history stay available. This product will be excluded from new target selection.':'This product becomes available for new targets and mapping.'}</p>`,d=>({operation,product:p.id,revision:p.product_revision||0}));
}
function seasonUnmapForm(r,m){
  seasonForm('Remove exact source mapping',`<p>${esc(m.item)} · ${esc(m.unit)}</p><p>Detach this item and unit from its product? Targets, product identity, saved source and history stay intact. Sales from this item will need mapping again.</p>`,d=>({operation:'unmap',item:m.item,unit:m.unit,revision:m.revision}));
}
function seasonInvestigationRows(r){
  return `<p>${r.source_id?'Saved coverage '+esc(r.coverage_from)+' to '+esc(r.coverage_to):'No complete saved coverage for this timeline.'} · ${r.diagnostic_count||0} matching stock lines; showing up to 500. Narrow the search to inspect a missing item. Vouchers without stock appear under stock review.</p><p>${Object.entries(r.diagnostic_summary||{}).map(([k,v])=>esc(k)+': '+v).join(' · ')}</p>`+table(['Voucher / date','Source item / unit','Billed / actual / printed','Mapping / packets','Dealer / HQ','Result'],(r.diagnostics||[]).map(d=>`<tr><td>${esc(d.number)}<br>${esc(d.date)}</td><td>${esc(d.item)}<br>${esc(d.unit)}</td><td>${esc(d.qty)} / ${esc(d.actual??'Unknown')}<br>${esc(d.printed)}</td><td>${d.product?'Product #'+d.product+' · '+esc(d.mode)+' × '+esc(d.factor):'Unmapped'}<br>${esc(d.packets??'—')} packets</td><td>${d.dealers.map(p=>esc(p.name)+' / '+esc(p.hq_name)).join('<br>')}</td><td>${esc(d.reason)}</td></tr>`));
}
function seasonInvestigationPanel(r){
  return panel('Investigate missing sales','Search exact saved item, unit, voucher, dealer, HQ or result. Uses saved evidence only.',`<form id="season-investigate-form" class="toolbar"><label>Search<input id="season-investigate-search" maxlength="150" placeholder="Product / dealer / HQ"></label><button class="btn" type="submit">Inspect saved sales</button></form><div id="season-investigate-results">${seasonInvestigationRows(r)}</div>`);
}
function seasonBulkReview(r){
  if(seasonTimer){clearTimeout(seasonTimer);seasonTimer=null;}
  const suggestions=r.setup_suggestions||[];
  const row=(s,i)=>`<section class="season-suggestion" data-setup-row="${i}"><label><input type="checkbox" data-setup-check ${s.held?'disabled':''} ${s.ready?'checked':''}> <strong>${esc(s.item)}</strong></label><p class="minor">${Number(s.lines||0)} affected lines | Source unit: ${esc(s.unit)} · ${s.single_bag?'1 bag = 1 packet':s.mode==='packet'?'1 source packet = 1 packet':s.mode==='kg'?'Kilograms converted to packets using packet weight':s.mode==='g'?'Grams converted to packets using packet weight':'Conversion needs confirmation'}</p><p>${esc(s.note)}</p><div class="form-grid"><label>App product<select data-setup-product><option value="0">Create / reuse product below</option>${seasonProductOptions(r,s.product)}</select></label><label>Product name<input data-setup-name value="${esc(s.name)}" maxlength="150"></label><label>Crop<input data-setup-crop value="${esc(s.crop)}" maxlength="150"></label><label>One packet weight (kg)<input data-setup-packing type="number" min="0.000001" step="0.000001" value="${esc(s.packing)}"></label>${s.mode==='factor'?`<label>Confirmed packets per ${esc(s.unit)}<input data-setup-factor type="number" min="0.000001" step="0.000001" value="${s.single_bag?1:''}" ${s.single_bag?'readonly':''}></label>`:''}</div></section>`;
  $('#season-bulk-review').innerHTML=panel('Review suggested products','Uses saved Tally items. All targets and results stay in packets. Existing mappings are preserved. Up to 500 unmapped items per review.',suggestions.length?`<form id="season-bulk-form"><p>${suggestions.filter(s=>s.ready).length} of ${suggestions.length} suggestions selected, covering ${suggestions.filter(s=>s.ready).reduce((n,s)=>n+s.lines,0)} lines. Sorted by affected lines. Review code matches and packet sizes. Approved bags count as one packet each. Check any other bag conversion. Review the names and packet weights before saving. Select other rows only after completing their missing details.</p><div class="toolbar"><button type="button" class="btn" id="season-select-ready">Select clear suggestions</button><button type="button" class="btn" id="season-packets">Select ready packets and approved bags</button><button type="button" class="btn" id="season-select-none">Clear selection</button></div>${suggestions.map(row).join('')}<p class="error" id="season-bulk-error" role="alert"></p><div class="toolbar"><button class="btn primary" type="submit">Save selected products & mappings</button><button type="button" class="btn" id="season-bulk-close">Close review</button></div></form>`:'<p>No unmapped source items available for this timeline. Existing mappings are preserved.</p><button type="button" class="btn" id="season-bulk-close">Close review</button>');
  const cards=[...document.querySelectorAll('[data-setup-row]')];
  for(const card of cards){
    const select=card.querySelector('[data-setup-product]');
    select.value=String(suggestions[Number(card.dataset.setupRow)].product);
    const changed=()=>{for(const attr of ['name','crop','packing'])card.querySelector('[data-setup-'+attr+']').disabled=Number(select.value)>0;};
    select.onchange=changed;changed();
  }
  $('#season-bulk-close').onclick=()=>seasonLoad();
  if(!suggestions.length)return;
  $('#season-select-ready').onclick=()=>cards.forEach(card=>card.querySelector('[data-setup-check]').checked=suggestions[Number(card.dataset.setupRow)].ready);
  $('#season-packets').onclick=()=>cards.forEach(card=>{const s=suggestions[Number(card.dataset.setupRow)];card.querySelector('[data-setup-check]').checked=s.ready&&(s.mode==='packet'||s.single_bag);});
  $('#season-select-none').onclick=()=>cards.forEach(card=>card.querySelector('[data-setup-check]').checked=false);
  $('#season-bulk-form').onsubmit=async e=>{
    e.preventDefault();const button=e.submitter;button.disabled=true;
    try{
      const entries=cards.filter(card=>card.querySelector('[data-setup-check]').checked).map(card=>{
        const s=suggestions[Number(card.dataset.setupRow)],value=attr=>card.querySelector('[data-setup-'+attr+']').value;
        return {item:s.item,unit:s.unit,revision:s.revision||0,product:Number(value('product')),name:value('name'),crop:value('crop'),packing:value('packing'),mode:s.mode,factor:s.mode==='factor'?value('factor'):'1'};
      });
      if(!entries.length)throw Error('Select at least one source item.');
      const result=await api('/api/seasonal',{operation:'bulk_setup',start:r.start,end:r.end,source_id:r.source_id,entries});
      toast(result.message);await seasonLoad();
    }catch(err){$('#season-bulk-error').textContent=err.message;}finally{button.disabled=false;}
  };
}
function seasonForm(title,content,make){
  modal(title,`<form id="season-form">${content}<input type="hidden" name="reason" value=""><p class="error"></p><button class="btn primary">Save</button></form>`);
  $('#season-form').onsubmit=async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;try{const values=Object.fromEntries(new FormData(e.target));const result=await api('/api/seasonal',make(values));$('#modal').close();toast(result.message);await seasonLoad();}catch(err){e.target.querySelector('.error').textContent=err.message;}finally{b.disabled=false;}};
}
function seasonProductOptions(r,id,includeArchived=false){return r.products.filter(p=>!p.packet_only&&(includeArchived||!p.archived||p.id===id)).map(p=>`<option value="${p.id}" ${p.id===id?'selected':''}>${esc(p.name)} · ${esc(p.crop)} · ${esc(p.packing)} kg/packet</option>`).join('');}
function seasonProductForm(){
  seasonForm('Product and fixed packet size',`<label>Product name<input name="name" required maxlength="150"></label><label>Crop<input name="crop" required maxlength="150"></label><label>Weight of one packet in kg<input name="packing" type="number" step="0.000001" min="0.000001" required></label><p class="detail-text">Used only for conversion. All targets and dashboard quantities remain packets. Add separate products for different packet sizes.</p>`,d=>({...d,operation:'product'}));
}
function seasonTargetForm(r,row){
  const allowed=r.hqs.filter(h=>h.can_target);
  if(!allowed.length||!r.products.length)return toast('Add company products and obtain HQ group authority first.');
  if(seasonTimer){clearTimeout(seasonTimer);seasonTimer=null;}
  let snapshot=r,busy=null,closed=false,dirty=false;
  const candidateHQ=row?.hq||seasonHQ,initialHQ=allowed.some(h=>h.id===candidateHQ)?candidateHQ:allowed[0].id;
  const targetProducts=r.products.filter(p=>!p.packet_only&&(!p.archived||r.rows.some(x=>x.hq===initialHQ&&x.product===p.id&&x.target!==null)));
  if(!targetProducts.length)return toast('No active products available for a new target in this HQ.');
  const initialProduct=row?.product||targetProducts[0].id;
  modal('HQ product target',`<form id="season-target-form"><p>${esc(r.start)} to ${esc(r.end)} · packets</p><label>HQ<select id="season-target-hq">${allowed.map(h=>`<option value="${esc(h.id)}" ${h.id===initialHQ?'selected':''}>${esc(h.path.join(' / '))}</option>`).join('')}</select></label><label>Product<select id="season-target-product">${seasonProductOptions({...r,products:targetProducts},initialProduct,true)}</select></label><label>Target packets<input id="season-target-packets" type="number" min="0" step="0.000001" required></label><p>Changes save automatically when you finish editing the target. Earlier revisions stay in history.</p><p id="season-target-status" role="status"></p><p class="error" id="season-target-error" role="alert"></p><div class="toolbar"><button class="btn primary" type="submit">Save target</button><button class="btn" type="button" id="season-target-done">Done</button></div></form>`);
  const h=$('#season-target-hq'),product=$('#season-target-product'),input=$('#season-target-packets'),status=$('#season-target-status'),error=$('#season-target-error'),form=$('#season-target-form');
  // Explicit values support both native browser selects and the DOM harness.
  h.value=initialHQ;product.value=String(initialProduct);
  const current=()=>snapshot.rows.find(x=>x.hq===h.value&&x.product===Number(product.value));
  function loadTarget(){dirty=false;const x=current();input.value=x?.target??'';status.textContent=x?.target!==null&&x?.target!==undefined?'Saved target · revision '+x.revision:'No target saved for this HQ / product.';error.textContent='';}
  const controls=()=>[h,product,input,...form.querySelectorAll('button')];
  async function save(){
    if(busy)return busy;
    if(input.value===''){if(dirty||current()?.target!==null&&current()?.target!==undefined){error.textContent='Enter a target; use 0 to save a zero target.';return false;}return true;}
    if(!input.checkValidity()){error.textContent='Enter a non-negative packet target with at most six decimals.';return false;}
    const old=current(),packets=input.value,hq=h.value,pid=Number(product.value);
    if(old?.target!==null&&old?.target!==undefined&&String(old.target)===packets){dirty=false;status.textContent='Saved · revision '+old.revision;return true;}
    error.textContent='';status.textContent='Saving target…';controls().forEach(c=>c.disabled=true);
    busy=(async()=>{
      try{
        const result=await api('/api/seasonal',{operation:'target',start:r.start,end:r.end,hq,product:pid,packets,revision:old?.revision||0});
        const saved=result.saved_target;
        if(!saved)throw Error('Save response is incomplete. Reopen the target editor to check the saved revision.');
        const x=snapshot.rows.find(x=>x.hq===hq&&x.product===pid);
        if(x)Object.assign(x,{target:saved.packets,revision:saved.revision});
        else snapshot.rows.push({hq,product:pid,target:saved.packets,revision:saved.revision});
        dirty=false;status.textContent='Saved · revision '+saved.revision;
        try{
          const fresh=await api('/api/seasonal?'+new URLSearchParams({start:r.start,end:r.end}));snapshot=fresh;
          if(!closed&&page==='sales'&&seasonStart===r.start&&seasonEnd===r.end){seasonReport=fresh;seasonDraw(fresh);}
        }catch(e){status.textContent='Target saved. Dashboard refresh failed: '+e.message;}
        return true;
      }catch(e){status.textContent='Not saved';error.textContent=e.message;return false;}
      finally{controls().forEach(c=>c.disabled=false);busy=null;}
    })();
    return busy;
  }
  h.onchange=()=>{
    const eligible=r.products.filter(p=>!p.packet_only&&(!p.archived||snapshot.rows.some(x=>x.hq===h.value&&x.product===p.id&&x.target!==null))),selected=eligible.some(p=>p.id===Number(product.value))?Number(product.value):eligible[0]?.id;
    product.innerHTML=seasonProductOptions({...r,products:eligible},selected,true);product.value=selected===undefined?'':String(selected);loadTarget();
  };product.onchange=loadTarget;input.onchange=()=>{dirty=true;return save();};
  input.oninput=()=>{dirty=true;status.textContent='Unsaved change · finish editing to save';error.textContent='';};
  form.onsubmit=e=>{e.preventDefault();return save();};
  async function finish(e){if(e)e.preventDefault();if(await save()){closed=true;$('#modal').close();if(page==='sales')await seasonLoad();}}
  $('#season-target-done').onclick=finish;$('#close-modal').onclick=finish;
  $('#modal').oncancel=e=>{e.preventDefault();finish();};
  $('#modal').onclose=()=>{$('#modal').oncancel=null;$('#modal').onclose=null;};
  loadTarget();
}

function seasonMappingForm(r,item,existing){
  existing=existing||r.mappings.find(m=>m.item===item.item.toLowerCase().trim().replace(/\s+/g,' ')&&m.unit===item.unit.toLowerCase().trim().replace(/\s+/g,' '));
  if(!r.products.length)return toast('Add the product and packet size first, then map the source item.');
  const unit=item.unit.toLowerCase().trim(),defaultMode=existing?.mode||(['packet','packets','pkt','pkts'].includes(unit)?'packet':['kg','kgs','kilogram','kilograms'].includes(unit)?'kg':['g','gm','gms','gram','grams'].includes(unit)?'g':'factor');
  seasonForm('Map stock item to packets',`<p>${esc(item.item)} · source unit ${esc(item.unit)}</p><label>App product<select name="product">${seasonProductOptions(r,existing?.product)}</select></label><label>Source quantity represents<select name="mode">${[['packet','Packets (1 source unit = 1 packet)'],['kg','Kilograms → divide by packet weight'],['g','Grams → divide by packet weight'],['factor','Other source unit → fixed packets per unit']].map(([v,t])=>`<option value="${v}" ${defaultMode===v?'selected':''}>${t}</option>`).join('')}</select></label><label>Packets per source unit (Other only)<input name="factor" type="number" min="0.000001" step="0.000001" value="${esc(existing?.factor||'')}"></label>`,d=>({...d,operation:'mapping',item:item.item,unit:item.unit,product:Number(d.product),revision:existing?.revision??item.revision??r.mapping_versions?.find(m=>m.item===item.item.toLowerCase().trim().replace(/\s+/g,' ')&&m.unit===item.unit.toLowerCase().trim().replace(/\s+/g,' '))?.revision??0}));
}
function seasonReviewForm(r,v){
  seasonForm('Review exact stock voucher',`<p>${esc(v.date)} · ${esc(v.number)} · ${esc(v.message)}</p><label>Classification<select name="decision"><option value="ipt">IPT · two equal/opposite dealer ledger legs</option><option value="sale">Supply to one dealer</option><option value="return">Sales return from one dealer</option><option value="exclude">Exclude from stock achievement</option></select></label><p class="detail-text">Only the exact saved voucher fingerprint is approved. Changed source evidence needs a new review. Quantities are never entered or invented here.</p>`,d=>({...d,operation:'review',start:r.start,end:r.end,source_id:r.source_id,voucher:v.voucher,fingerprint:v.fingerprint}));
}

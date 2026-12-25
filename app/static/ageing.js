/* FY is fixed at 1 April. Age bins never change monthly financial targets. */
let ageingSelection=null,ageingTimer=null,ageingRequest=0;
function ageMoney(n){return '₹'+new Intl.NumberFormat('en-IN',{maximumFractionDigits:2}).format((n||0)/100);}
function ageingToday(){return new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Kolkata',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());}
function ageingFY(day){return Number(day.slice(0,4))-(day.slice(5,7)<'04'?1:0);}
function ageingPeriod(fy,day,today=ageingToday()){
  fy=Number(fy);const start=fy+'-04-01',end=(fy+1)+'-03-31';
  if(!Number.isInteger(fy)||fy<1900||fy>2098||!/^\d{4}-\d{2}-\d{2}$/.test(day)||day<start||day>end||day>today)throw Error('Choose an as-at date inside the selected April–March financial year, up to today.');
  return {fy,start,end,max:end<today?end:today,as_of:day};
}
function ageingLabels(cuts){return cuts.map((n,i)=>(i?cuts[i-1]+1:0)+'–'+n+' days').concat((cuts.at(-1)+1)+'+ days');}
function ageingSort(rows){return [...rows].sort((a,b)=>Number(b.priority120>0)-Number(a.priority120>0)||b.balance-a.balance||a.name.localeCompare(b.name)||a.guid.localeCompare(b.guid));}
async function legacyAgeingView(){
  if(SCREEN_PREVIEW){$('#page').innerHTML=heading('Outstanding ageing','Sign in to view real financial-year pending bills.');return;}
  const requestId=++ageingRequest;
  clearTimeout(ageingTimer);
  $('#page').innerHTML=heading('Outstanding ageing','Loading saved financial-year evidence…');
  try{
    const t=await api('/api/tally?month='+encodeURIComponent(tallyMonth));if(page!=='ageing'||requestId!==ageingRequest)return;
    const today=ageingToday(),defaultDay=t.current_balance_date&&t.current_balance_date<=today?t.current_balance_date:today;
    if(!ageingSelection)ageingSelection={fy:ageingFY(defaultDay),as_of:defaultDay,basis:'bill',cuts:[30,60,120,180]};
    const selected={...ageingSelection,cuts:[...ageingSelection.cuts]},p=ageingPeriod(selected.fy,selected.as_of,today);
    const query=new URLSearchParams({fy:selected.fy,as_of:selected.as_of,basis:selected.basis,cuts:selected.cuts.join(',')});
    const report=await api('/api/tally/ageing?'+query);if(page!=='ageing'||requestId!==ageingRequest)return;
    const all=Object.values(report.parties||{}),visible=all.filter(r=>r.balance!==0),debit=all.filter(r=>r.balance>0),known=debit.filter(r=>r.status==='ready'),review=debit.filter(r=>r.status!=='ready'),labels=ageingLabels(selected.cuts);
    const thisFY=ageingFY(today),firstFY=Math.min(selected.fy,thisFY-5),years=Array.from({length:thisFY-firstFY+1},(_,i)=>thisFY-i);
    const controls=`<form id="ageing-form" class="toolbar"><label>Financial year<select name="fy" id="ageing-fy">${years.map(y=>`<option value="${y}" ${y===selected.fy?'selected':''}>${y}–${String(y+1).slice(-2)}</option>`).join('')}</select></label><label>Period begins<input id="ageing-start" value="1 April ${selected.fy}" readonly aria-label="Period begins on 1 April"></label><label>As at<input id="ageing-date" name="as_of" type="date" min="${p.start}" max="${p.max}" value="${p.as_of}" required></label><label>Age from<select name="basis"><option value="bill" ${selected.basis==='bill'?'selected':''}>Bill date</option><option value="due" ${selected.basis==='due'?'selected':''}>Due date</option></select></label><label>Day boundaries<input name="cuts" value="${selected.cuts.join(', ')}" required aria-label="Day boundaries"></label><button class="btn">Show saved data</button></form>`;
    $('#page').innerHTML=heading('Outstanding ageing','Financial year starts on 1 April. Earlier unpaid bills keep their original dates.')+controls+
      `<div class="notice">${esc(report.message)}${report.saved_at?'<br>Saved '+esc(report.saved_at)+' UTC':''}<br>Selected FY: ${esc(p.start)} to ${esc(p.end)} · Balances as at ${esc(p.as_of)}. The FY start does not discard earlier unpaid bills. Monthly targets, net collections and achievement stay in Collections.</div>`+
      `<div class="toolbar">${report.can_read?`<button id="ageing-read" class="btn primary" ${t.last_run?.status==='running'?'disabled':''}>Read FY ageing from Tally</button>${S.user.role==='admin'?`<button id="ageing-stop" class="btn" ${t.last_run?.status==='running'?'':'disabled'}>Stop read</button>`:''}`:''}<button id="ageing-refresh" class="btn">Refresh saved result / progress</button><button id="ageing-collections" class="btn">Monthly collections</button></div><p id="ageing-progress" class="detail-text">${esc(t.last_run?.detail||'No active read. Date and range changes use saved data; they do not contact Tally.')}</p>`+
      `<div class="stats">${stat('Party outstanding',report.status==='ready'?ageMoney(debit.reduce((s,r)=>s+r.balance,0)):'—',report.status==='ready'?'Saved balance as at '+p.as_of:'No snapshot for this date')}${stat('Verified over 120 days',report.status==='ready'?ageMoney(known.reduce((s,r)=>s+r.priority120,0)):'—',known.filter(r=>r.priority120>0).length+' parties · strictly older than 120 days')}${stat('Earlier FY unpaid bills',report.status==='ready'?ageMoney(known.reduce((s,r)=>s+r.older_fy,0)):'—','Original bill dates preserved')}${stat('Parties needing review',report.status==='ready'?String(review.length):'—','Unknown dates, unallocated credits or bill/balance differences')}</div>`+
      `<div class="toolbar"><input class="search" id="ageing-search" placeholder="Search party or group…" aria-label="Search ageing parties"><label>Age range<select id="ageing-range"><option value="all">All nonzero parties</option><option value="old">Verified over 120 days</option>${labels.map((label,i)=>`<option value="b${i}">${esc(label)}</option>`).join('')}<option value="review">Needs review</option><option value="notdue">Not due</option></select></label><button class="btn" id="ageing-grouped">Expandable groups</button><button class="btn" id="ageing-flat">Priority list</button></div><p class="detail-text">Zero balances hidden. Verified 120+ parties first, then outstanding descending. Amounts needing review are displayed separately and do not gain verified ageing priority. No bank-clearance claim.</p><div id="ageing-list"></div>`;
    let grouped=true,limit=100;const openGroups=new Map(),groupLimits=new Map();
    function rowsForDisplay(rows){return rows.map(r=>`<tr><td><button class="link-btn" data-ageing-party="${esc(r.guid)}">${esc(r.name)}</button><span class="minor">${esc(r.parent)}</span></td><td>${r.balance<0?ageMoney(-r.balance)+' Cr / advance':ageMoney(r.balance)}</td>${r.buckets.map(v=>`<td>${ageMoney(v)}</td>`).join('')}<td>${ageMoney(r.not_due)}</td><td>${r.status==='ready'?'<span class="pill success">Matched</span>':`<span class="pill warn">Needs review</span><span class="minor">Unallocated difference ${ageMoney(r.unallocated)} · Undated ${ageMoney(r.unknown)} · Credits ${ageMoney(r.credit)}</span>`}</td></tr>`);}
    function draw(){
      const q=$('#ageing-search').value.toLowerCase(),range=$('#ageing-range').value;
      const matches=ageingSort(visible.filter(r=>(r.name+' '+r.parent).toLowerCase().includes(q)&&(range==='all'||range==='old'&&r.priority120>0||range==='review'&&r.status!=='ready'||range==='notdue'&&r.not_due>0||/^b\d$/.test(range)&&r.buckets[Number(range.slice(1))]>0)));
      const headers=['Party','Outstanding',...labels,'Not due','Evidence'];
      let body='',treeRootId='';
      if(grouped&&typeof collectionBuildTree==='function'){
        const asDealers=matches.map(r=>({...r,active:1})),byId=Object.fromEntries(matches.map(r=>[r.guid,r]));
        const tree=collectionBuildTree({...t,collection_targets:{},party_collections:{}},asDealers,d=>d.balance,()=>true,d=>byId[d.guid]?.priority120||0);
        treeRootId=tree.id;
        function branch(n){
          if(!n.members.length)return '';const key=n.id,open=q||openGroups.get(key)||n===tree,old=n.members.reduce((s,d)=>s+(byId[d.guid]?.priority120||0),0),cap=groupLimits.get(key)||100;
          const content=open?n.children.map(branch).join('')+(n.direct.length?table(headers,rowsForDisplay(n.direct.slice(0,cap).map(d=>byId[d.guid])))+(n.direct.length>cap?`<button class="btn" data-ageing-more-group="${esc(key)}">Show next 100</button>`:''):''):'';
          return `<details class="collection-group" data-ageing-group="${esc(key)}" ${open?'open':''}><summary><strong>${esc(n.name)}</strong><span class="minor">Outstanding ${ageMoney(n.outstanding)} · Verified over 120 days ${ageMoney(old)} · ${n.members.length} parties</span></summary><div class="collection-group-body">${content}</div></details>`;
        }
        body=branch(tree);
      }else body=table(headers,rowsForDisplay(matches.slice(0,limit)))+(matches.length>limit?'<button class="btn" id="ageing-more">Show next 100</button>':'');
      $('#ageing-list').innerHTML=`<p>${matches.length} nonzero parties · ${all.length-visible.length} zero balances hidden</p>`+(body||empty('No parties match this range.'));
      $('#ageing-grouped').disabled=grouped;$('#ageing-flat').disabled=!grouped;
      document.querySelectorAll('[data-ageing-group]').forEach(el=>el.ontoggle=()=>{const prior=!!q||openGroups.get(el.dataset.ageingGroup)||el.dataset.ageingGroup===treeRootId;if(prior===el.open)return;openGroups.set(el.dataset.ageingGroup,el.open);draw();});
      document.querySelectorAll('[data-ageing-more-group]').forEach(b=>b.onclick=()=>{const key=b.dataset.ageingMoreGroup;groupLimits.set(key,(groupLimits.get(key)||100)+100);draw();});
      if($('#ageing-more'))$('#ageing-more').onclick=()=>{limit+=100;draw();};
      document.querySelectorAll('[data-ageing-party]').forEach(b=>b.onclick=()=>{
        const r=report.parties[b.dataset.ageingParty];modal('Pending bills · '+esc(r.name),`<p>As at ${esc(p.as_of)} · ${selected.basis==='bill'?'Bill-date':'Due-date'} ageing. Amounts are pending balances, not monthly receipts.</p>`+table(['Bill reference','Original bill date','Due date','Age (days)','Pending'],r.bills.map(b=>`<tr><td>${esc(b.name)}</td><td>${esc(b.billdate||'Unknown')}</td><td>${esc(b.duedate||'Unknown')}</td><td>${b.days===undefined||b.days===null?'Unknown':b.days<0?'Not due':b.days}</td><td>${ageMoney(b.amount)}</td></tr>`))+`<p>Ledger/bill difference: ${ageMoney(r.unallocated)}. Undated: ${ageMoney(r.unknown)}. Credits: ${ageMoney(r.credit)}. ${r.status==='ready'?'Bill totals match the saved party balance.':'Resolve in accounting; the app makes no Tally changes.'}</p>`);
      });
    }
    function selectionFromForm(){
      const f=$('#ageing-form').elements,fy=Number(f.fy.value),day=f.as_of.value;ageingPeriod(fy,day);
      const cuts=f.cuts.value.split(',').map(v=>v.trim()).map(v=>/^\d+$/.test(v)?Number(v):NaN);
      if(cuts.length<1||cuts.length>8||cuts.some((v,i)=>!Number.isInteger(v)||v<1||v>3650||(i&&v<=cuts[i-1])))throw Error('Use 1–8 increasing whole-day boundaries, such as 30, 60, 120, 180.');
      return {fy,as_of:day,basis:f.basis.value,cuts};
    }
    $('#ageing-form').onsubmit=e=>{e.preventDefault();try{ageingSelection=selectionFromForm();legacyAgeingView();}catch(err){toast(err.message);}};
    $('#ageing-fy').onchange=e=>{const fy=Number(e.target.value),last=(fy+1)+'-03-31',input=$('#ageing-date');input.min=fy+'-04-01';input.max=last<today?last:today;input.value=input.max;$('#ageing-start').value='1 April '+fy;};
    $('#ageing-grouped').onclick=()=>{grouped=true;draw();};$('#ageing-flat').onclick=()=>{grouped=false;draw();};$('#ageing-search').oninput=draw;$('#ageing-range').onchange=draw;
    $('#ageing-refresh').onclick=legacyAgeingView;$('#ageing-collections').onclick=()=>{page='collections';render();};
    if(report.can_read){$('#ageing-read').onclick=async e=>{e.target.disabled=true;try{const chosen=selectionFromForm();ageingSelection=chosen;const out=await api('/api/tally/ageing',{fy:chosen.fy,as_of:chosen.as_of});toast(out.message);legacyAgeingView();}catch(err){toast(err.message);e.target.disabled=false;}};if($('#ageing-stop')&&S.user.role==='admin')$('#ageing-stop').onclick=async()=>{try{toast((await api('/api/tally/cancel',{run_id:t.last_run?.id})).message);legacyAgeingView();}catch(err){toast(err.message);}};}
    draw();
    if(t.last_run?.status==='running')ageingTimer=setTimeout(()=>{if(page==='ageing')legacyAgeingView();},2000);
  }catch(err){if(page==='ageing'&&requestId===ageingRequest)$('#page').innerHTML=heading('Outstanding ageing','Saved data retained.')+`<div class="notice">${esc(err.message)}</div>`;}
}

/* Invoice reconstruction reads saved evidence only. Inclusive custom day limits. */
function legacyInvoiceAgeingControls(t){
 const cut=ageingToday();
 return `<form id="invoice-age-filter" class="toolbar"><label>Ageing as at<input name="as_of" type="date" value="${esc(cut)}" max="${ageingToday()}" required></label><label>Minimum days (inclusive)<input name="min_days" type="number" min="0" max="100000" step="1" value="0" required></label><label>Maximum days (inclusive)<input name="max_days" type="number" min="0" max="100000" step="1" placeholder="No maximum"></label><label>Show<select name="mode"><option value="all">All dealers</option><option value="matching">Supported amount in range</option><option value="review">Unknown / needs review</option></select></label><button class="btn">Apply saved ageing</button><button class="btn" type="button" id="invoice-age-clear">Clear ageing filter</button></form><p id="invoice-age-message" class="detail-text">Original invoice dates · use minimum 201 for older than 200 days. No Tally read on filtering. Unknown openings and credits are separate.</p>`;
}
function invoiceAgeingDetail(r){
 if(!r)return;
 if(r.outstanding==null){modal('Invoice ageing · '+esc(r.name),'<p>'+esc(r.evidence_message||'Invoice/settlement evidence is unavailable.')+'</p><p>Total outstanding at selected date: '+invoiceAmount(r.total_outstanding,true)+'.</p><p>No saved controlled ageing report for '+esc(r.as_of||'this date')+'. Status: '+esc(r.status)+'. Missing evidence is not a zero balance.</p><p>Saved coverage: '+esc(r.coverage_start||'unavailable')+' to '+esc(r.coverage_end||'unavailable')+'. Available report dates: '+esc((r.available_dates||[]).join(', ')||'none')+'.</p>');return;}
 modal('Invoice ageing · '+esc(r.name),`<p>As at ${esc(r.as_of||'unavailable')} · ${esc(r.status)}${r.saved_at?' · Saved '+esc(r.saved_at):''}</p><p>Ledger control ${r.control==null?'Unavailable':ageMoney(r.control)} · Reconstructed ${r.outstanding==null?'Unavailable':ageMoney(r.outstanding)} · Range ${r.range_amount==null?'Needs review':ageMoney(r.range_amount)}</p><p>Unknown dates ${ageMoney(r.unknown)} · Unapplied credits ${ageMoney(r.unapplied_credit)} · Provisional gross in range ${ageMoney(r.gross_range_amount)}</p>`+table(['Reference','Original bill date','Age days','Unpaid'],(r.bills||[]).map(b=>`<tr><td>${esc(b.reference)}</td><td>${esc(b.bill_date||'Unknown')}</td><td>${b.days==null?'Unknown':esc(b.days)}</td><td>${ageMoney(b.remaining)}</td></tr>`))+`<p>${esc((r.notes||[]).join(' '))}</p><p>Coverage ${esc(r.coverage_start||'unavailable')} to ${esc(r.coverage_end||'unavailable')}. Opening composition, live reversal ageing and company-wide completeness remain unqualified. Amount agreement alone does not establish invoice allocation.</p>`);
}
function legacyBindInvoiceAgeing(t,redraw){
 let current=null,request=0;
 const form=$('#invoice-age-filter');
 const state={match:()=>true,cell:()=> '—',bind:()=>{}};
 if(!form)return state;
 state.match=d=>{if(!current)return true;if(!current.has(d.guid))return false;const r=current.get(d.guid),mode=form.elements.mode.value;return mode==='all'||mode==='matching'&&r?.range_amount>0||mode==='review'&&r?.status!=='supported';};
 state.cell=d=>{if(!current)return '—';const r=current.get(d.guid);if(!r)return 'Not synced';if(r.outstanding==null)return `<button class="link-btn" data-invoice-age="${esc(d.guid)}">${r.status==='no_control_for_date'?'No control at this date':r.status==='outside_coverage'?'Outside saved coverage':'Not synced'}</button>`;return `<button class="link-btn" data-invoice-age="${esc(d.guid)}">${r.range_amount==null?'Needs review':ageMoney(r.range_amount)}</button><span class="minor">${r.outstanding==null?'Not synced':'As-at balance '+ageMoney(r.outstanding)} · ${esc(r.status)}</span>`;};
 state.bind=()=>document.querySelectorAll('[data-invoice-age]').forEach(b=>b.onclick=()=>invoiceAgeingDetail(current?.get(b.dataset.invoiceAge)));
 form.onsubmit=async e=>{e.preventDefault();const token=++request,button=e.submitter;if(button)button.disabled=true;current=null;redraw();
  try{const f=form.elements,lo=Number(f.min_days.value),hi=f.max_days.value===''?null:Number(f.max_days.value);if(!Number.isInteger(lo)||lo<0||hi!==null&&(!Number.isInteger(hi)||hi<lo))throw Error('Enter an inclusive whole-day range; maximum must be at least minimum.');
   const q=new URLSearchParams({as_of:f.as_of.value,min_days:String(lo),max_days:hi===null?'':String(hi)});const report=await api('/api/tally/invoice-ageing?'+q);
   if(token!==request||page!=='dealers'||$('#invoice-age-filter')!==form)return;current=new Map(report.parties.map(r=>[r.guid,r]));$('#invoice-age-message').textContent=report.message+' As at '+report.as_of+' · Range '+report.min_days+' to '+(report.max_days??'unlimited')+' days (inclusive).' ;redraw();
  }catch(err){if(token===request&&$('#invoice-age-filter')===form){current=null;redraw();$('#invoice-age-message').textContent=err.message+' No previous ageing result is being displayed.';}}finally{if(button)button.disabled=false;}};
 $('#invoice-age-clear').onclick=()=>{request++;current=null;form.elements.mode.value='all';$('#invoice-age-message').textContent='Ageing filter cleared. All saved dealers shown.';redraw();};
 for(const key of ['as_of','min_days','max_days'])form.elements[key].oninput=()=>{request++;current=null;redraw();$('#invoice-age-message').textContent='Selection changed. Click Apply saved ageing to calculate this date and range.';};
 form.elements.mode.onchange=redraw;
 return state;
}
function ageingQueueText(job){
 if(!job)return 'Ready to import invoice history for every active saved dealer.';
 return `${job.status} · ${job.saved} of ${job.total} imported · ${job.pending} pending · ${job.failed} failed · As at ${job.end}. ${job.detail}${job.reader_message?' '+job.reader_message:''}`;
}
function ageingQueuePanel(t,cfg,running){
 const job=t.ageing_queue,canResume=job&&job.status!=='running'&&job.pending>0&&job.status!=='budget';
 return panel('Ageing history for all dealers','Automatic bounded batches · Admin only',`<div class="panel-body"><p>Import original invoice dates and payment allocations for all active dealers. Saved evidence appears in ageing as each dealer finishes. Opening amounts without original dates stay undated.</p><p>Coverage: ${esc(cfg.from_date||'Setup required')} to ${esc(job?.status==='running'?job.end:cfg.to_date||'Setup required')}. The first import verifies the full baseline. Updates verify saved voucher identities and read details from the earliest changed month. Recent complete saved baselines can be revalidated without a full reimport. Stop and Resume preserve completed dealers.</p><p id="ageing-queue-progress" role="status">${esc(ageingQueueText(job))}</p><button class="btn primary" id="ageing-all-start" ${running||!cfg.json7_verified?'disabled':''}>Update ageing for all dealers</button><button class="btn" id="ageing-all-full" ${running||!cfg.json7_verified?'disabled':''}>Full ageing verification</button>${canResume?`<button class="btn" id="ageing-all-resume" ${running?'disabled':''}>Resume remaining dealers</button>`:''}${job?.failed&&job.status!=='running'?`<button class="btn" id="ageing-all-retry" ${running?'disabled':''}>Retry failed sources after review</button>`:''}${job?.status==='running'?'<button class="btn" id="ageing-all-stop">Stop after current request</button>':''}${job?.failures?.length?`<details><summary>Source failures (${job.failed})</summary>${job.failures.map(f=>`<p>${esc(f.name)} · ${esc(f.detail)}${f.run?` <a href="/api/tally/invoice-ageing-evidence?run_id=${encodeURIComponent(f.run)}">Download exact evidence</a>`:''}</p>`).join('')}</details>`:''}<p>Imported history does not certify undated opening bills or ambiguous cheque-reversal links. Failed parties keep their previous accepted figures. Normal updates reuse verified history, with a full verification on the first update after seven days. The shared company optimisation is paused after an office timeout; the existing incremental reader remains active. Full ageing verification rereads all details. Existing imports retain their original reader mode; Resume continues their saved cut-off. Collections and stock retain their existing full refresh.</p></div>`);
}
function bindAgeingQueue(t,action){
 if($('#ageing-all-start'))$('#ageing-all-start').onclick=e=>action('/api/tally/ageing-queue',{operation:'start'},e.target);
 if($('#ageing-all-full'))$('#ageing-all-full').onclick=e=>action('/api/tally/ageing-queue',{operation:'verify_full'},e.target);
 for(const [id,operation] of [['ageing-all-resume','resume'],['ageing-all-retry','retry_failed'],['ageing-all-stop','stop']]){
  if($('#'+id))$('#'+id).onclick=e=>action('/api/tally/ageing-queue',{operation,job_id:t.ageing_queue.id},e.target);
 }
}

function rawStagingPanel(t,running){
 const rows=t.raw_staging?.captures||[],labels={ageing:'Invoice ageing',collections:'Collections',directory:'Dealers',inventory:'Stock'};
 return panel('Saved exports','Admin · local processing',`<div class="panel-body"><p>Exports are saved before parsing. Complete captures can be processed again without contacting Tally. Incomplete captures remain separate from accepted figures. New or changed Tally entries need a later sync.</p>${rows.length?table(['Data','As at','State','Action'],rows.map(r=>{let scope={};try{scope=JSON.parse(r.scope);}catch(e){}return `<tr><td>${esc(labels[r.module]||r.module)}</td><td>${esc(scope.to_date||'')}</td><td>${esc(r.status)}<details><summary>Details</summary>${esc(r.detail)}</details></td><td>${r.complete&&['captured','failed'].includes(r.status)?`<button class="btn raw-process" data-capture="${Number(r.id)}" ${running?'disabled':''}>Process saved exports</button>`:r.complete?'Saved':'Capture incomplete'}</td></tr>`;})):'<p>No raw captures saved yet. The next normal sync saves them automatically.</p>'}</div>`);
}
function bindRawStaging(action){
 document.querySelectorAll('.raw-process').forEach(button=>button.onclick=()=>action('/api/tally/process-saved-exports',{capture_id:Number(button.dataset.capture)},button));
}

function invoiceSyncPanel(t,cfg,running){
 return panel('Invoice ageing sync','Admin Export-only batches. Saved collections, approvals and targets are independent.',`<form id="invoice-sync-form" class="panel-body"><div class="form-grid"><label>Coverage start (month start)<input type="date" name="start" value="${esc(cfg.from_date||'')}" required></label><label>As at<input type="date" name="end" value="${esc(cfg.to_date||'')}" max="${ageingToday()}" required></label><label>Find debtor<input id="invoice-sync-search" type="search" placeholder="Search name or HQ"></label><label>Debtors in this batch<select name="parties" multiple size="6" required>${t.dealers.filter(d=>d.active).map(d=>`<option value="${esc(d.guid)}">${esc(d.name)} · ${esc(d.parent)}</option>`).join('')}</select></label></div><p>Hold Ctrl to select several debtors. Maximum 100 Export requests per batch, including company checks; eight months permits three debtors. Each month stops below 51 vouchers. No automatic retries or all-company completeness claim.</p><p class="error"></p><button class="btn primary" ${running?'disabled':''}>Sync selected invoice ageing</button>${t.last_run?.detail?.startsWith('Invoice ageing failed:')?`<p><a href="/api/tally/invoice-ageing-evidence?run_id=${encodeURIComponent(t.last_run.id)}">Download exact failure evidence</a></p>`:''}</form>`);
}
function bindInvoiceSync(action){
 const f=$('#invoice-sync-form');if(!f)return;
 $('#invoice-sync-search').oninput=e=>{const q=e.target.value.toLowerCase();Array.from(f.elements.parties.options).forEach(o=>o.hidden=!o.textContent.toLowerCase().includes(q));};
 f.onsubmit=e=>{e.preventDefault();const parties=Array.from(f.elements.parties.selectedOptions).map(o=>o.value);action('/api/tally/invoice-ageing',{start:f.elements.start.value,end:f.elements.end.value,parties},e.submitter);};
}

function refreshHistoryPanel(){
 return panel('Refresh history & recovery evidence','Per-module activation status. Failed reads keep the previous accepted source.',`<div class="panel-body"><button class="btn" type="button" id="refresh-history-load">Show saved refresh history</button><div id="refresh-history-rows"></div></div>`);
}
function bindRefreshHistory(){
 const button=$('#refresh-history-load');if(!button)return;
 button.onclick=async()=>{button.disabled=true;const target=$('#refresh-history-rows'),actor=S?.user?.id;try{const report=await api('/api/tally/refresh-history');if(target!==$('#refresh-history-rows')||actor!==S?.user?.id)return;target.innerHTML='<p>'+esc(report.message)+'</p>'+table(['Module / period','Status','Saved','Evidence'],report.stages.map(r=>`<tr><td>${esc(r.module)}<br>${esc(r.start)} to ${esc(r.end)}</td><td>${esc(r.status)}<span class="minor">${esc(r.detail)}</span></td><td>${esc(r.finished||r.at)}</td><td><a href="/api/tally/refresh-history?stage=${encodeURIComponent(r.id)}">Download before / candidate evidence</a></td></tr>`));}catch(error){if(target===$('#refresh-history-rows')&&actor===S?.user?.id)target.textContent=error.message;}finally{button.disabled=false;}};
}
function sharedSyncPanel(t,cfg,running){
 const job=t.shared_sync;
 return latestSyncPanel(t,cfg,running)+disclosure('Advanced period sync',panel('Shared data sync','One Admin action saves data for the app. Screens and date filters then use the saved database.',`<div class="panel-body"><p id="shared-sync-progress" role="status">${esc(job?job.status+' · '+job.detail:'Choose the period you need. Existing saved coverage is reused by default.')}</p>${t.inventory_failure_run?`<p><a href="/api/tally/inventory-evidence?run_id=${encodeURIComponent(t.inventory_failure_run)}">Download inventory failure evidence</a></p>`:''}${job?`<details><summary>Completed stages (${job.completed.length})</summary>${job.completed.map(s=>`<p>${esc(s.stage)} · ${esc(s.message)}</p>`).join('')}</details>`:''}<form id="shared-sync-form"><div class="form-grid"><label>Period begins<input type="date" name="start" value="${esc(cfg.from_date||'')}" required></label><label>Period ends<input type="date" name="end" value="${esc(cfg.to_date||'')}" required></label><label><input type="checkbox" name="collections" checked> Monthly collections</label><label><input type="checkbox" name="inventory" checked> Seasonal inventory quantities</label><label>Optional invoice ageing debtors<select name="parties" multiple size="4">${t.dealers.filter(d=>d.active).map(d=>`<option value="${esc(d.guid)}">${esc(d.name)}</option>`).join('')}</select></label><label>Sync mode<select name="mode"><option value="missing">Fill missing coverage — reuse saved data</option><option value="refresh">Refresh selected period — include Tally corrections</option></select></label></div><p>Collections use the calendar months touched by this period, within authorised coverage. Inventory uses the selected dates. Optional ageing starts from the authorised opening date and keeps its small-party request limit. A refresh rereads selected periods to pick up corrections; it does not claim a verified changes-only feed.</p><p class="error"></p><button class="btn primary" ${running?'disabled':''}>Sync required data</button>${job?.status==='running'?'<button class="btn" type="button" id="shared-sync-stop">Stop shared sync</button>':''}</form></div>`));
}
function latestSyncPanel(t,cfg,running){
 const job=t.shared_sync,coverage=job?.completed?.find(s=>s.coverage?.party_count!==undefined)?.coverage;
 const steps=job?.completed||[];
 const reviews=steps.filter(s=>['retry','coverage','provisional','review','error'].includes(s.calculation_status));
 const intake=steps.filter(s=>s.stage==='Company voucher changes').pop()?.coverage;
 const audit=steps.find(s=>s.stage==='Receipt classification audit')?.coverage;
 const completed49=steps.filter(s=>s.calculation_status!=='interrupted');
 const months49=new Set(completed49.filter(s=>s.stage.startsWith('collections ')).map(s=>s.stage)).size;
 const stock49=new Set(completed49.filter(s=>s.stage.startsWith('stock ')).map(s=>s.stage)).size;
 const report=job?.plan?.mode==='latest' ? `<p><b>Run ${esc(job.id)}</b> · Voucher intake ${esc(intake?.vouchers??'pending')} · Stock batches saved ${steps.filter(s=>s.stage.startsWith('stock ')).length} · Ageing tasks returned ${steps.filter(s=>s.stage.startsWith('ageing ')).length}</p>
 ${intake?.group_baseline!==undefined?`<p>Collection months processed: ${months49} · Stock periods processed: ${stock49}. ${intake.group_baseline&&intake.stock_baseline?'Group and stock checks available.':'Some master checks unavailable. Wider verification may be needed.'}</p>`:''}
 <details><summary>Automatic handling and coverage (${reviews.length})</summary>${reviews.map(s=>`<p>${esc(s.stage)} · ${esc(s.message)}</p>`).join('')}</details>
 ${audit?`<details><summary>Receipt classification changes (${audit.count})</summary>${audit.changes.map(r=>`<p>${esc(r.date)} · ${esc(r.number)} · ${esc(r.before)} → ${esc(r.after)} · ₹${(r.paise/100).toLocaleString('en-IN')} · ${esc(r.guid)}</p>`).join('')}</details>`:''}` : '';
 return panel('Sync latest data','Refresh saved data through the current India accounting date.',`<div class="panel-body">${report}<p>Automatic backup is off during testing.</p>${S.user.role==='admin'&&job?.finished?'<p><a class="btn" href="/api/tally/latest-report">Download latest sync report</a></p>':''}<p>Check changed vouchers and resume pending work. Saved targets, mappings, approvals, history and closed months are retained.</p><p>Opening baseline: ${esc(cfg.from_date||'Setup required')} · Today in India: ${esc(ageingToday())}. The cut-off is fixed when this run starts.</p>${t.collection_batch_run?`<p><a href="/api/tally/collection-batch?run_id=${encodeURIComponent(t.collection_batch_run)}">Download history batch evidence (run ${esc(t.collection_batch_run)})</a></p>`:''}${t.money_failure_run?`<p><a href="/api/tally/money-evidence?run_id=${encodeURIComponent(t.money_failure_run)}">Download collection failure evidence (run ${esc(t.money_failure_run)})</a></p>`:''}<p id="latest-sync-progress" role="status">${esc(job?job.status+' · '+job.detail:'Ready to sync.')}</p>${job?.status==='running'?'<button class="btn" id="latest-sync-stop" type="button">Stop after current request</button>':''}<button class="btn primary" id="sync-latest-data" ${running||!cfg.json7_verified?'disabled':''}>Sync latest data</button>${job?.plan?.mode==='latest'?`<details><summary>Completed stages (${job.completed.length})</summary>${job.completed.map(s=>`<p>${esc(s.stage)} · ${esc(s.message)}</p>`).join('')}</details>`:''}<p>Includes the all-dealer invoice-history queue. Ageing remains subject to available ledger evidence; broader invoice-source qualification for opening composition and ambiguous reversal links remains separate.</p>${job?.plan?.mode==='latest'?`<p>Requested through ${esc(job.plan.end)} · ${esc(job.status)}${job.finished?' · Finished '+esc(new Date(job.finished).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'}))+' IST':''}</p>`:''}${coverage?`<p>Invoice-ageing columns reconciled: ${coverage.reconciled_columns} / ${coverage.party_count} debtors. Missing or review: ${coverage.unavailable_or_review}. All-party opening and settlement coverage: unqualified.</p><p>Inventory coverage: ${coverage.inventory_covered?'saved':'incomplete'} · Stock review: ${coverage.inventory_review_count} · Unmapped items: ${coverage.inventory_unmapped_count}.</p>`:''}</div>`);
}
function bindSharedSync(t,action){
 bindRefreshHistory();
 if(t.shared_sync?.status==='running'&&$('#latest-sync-stop'))$('#latest-sync-stop').onclick=e=>action('/api/tally/shared-stop',{job_id:t.shared_sync.id},e.target);
 if($('#sync-latest-data'))$('#sync-latest-data').onclick=e=>action('/api/tally/shared-sync',{mode:'latest'},e.target);
 const form=$('#shared-sync-form');if(!form)return;
 form.onsubmit=e=>{e.preventDefault();const f=form.elements;action('/api/tally/shared-sync',{start:f.start.value,end:f.end.value,collections:f.collections.checked,inventory:f.inventory.checked,refresh:f.mode.value==='refresh',parties:Array.from(f.parties.selectedOptions).map(o=>o.value)},e.submitter);};
 if(t.shared_sync?.status==='running'&&$('#shared-sync-stop'))$('#shared-sync-stop').onclick=e=>action('/api/tally/shared-stop',{job_id:t.shared_sync.id},e.target);
}

/* Custom original-invoice report. The legacy pending-bill view above is not the normal page. */
const invoiceDefaultRanges=()=>[{label:'0–30 days',min_days:0,max_days:30},{label:'31–60 days',min_days:31,max_days:60},{label:'61–90 days',min_days:61,max_days:90},{label:'91+ days',min_days:91,max_days:null}];
function invoiceDefaultSelection(t={}){
 const cut=ageingToday();
 return {as_of:cut,report_start:ageingFY(cut)+'-04-01',ranges:invoiceDefaultRanges(),mode:'all'};
}
function invoiceDirectoryFreshness(t){
 const cut=ageingToday(),balance=t.current_balance_date||t.company?.balance_date;
 const saved=t.company?.last_success;
 const stamp=saved?new Date(saved).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'})+' IST':'Unavailable';
 return `<p class="notice" id="directory-freshness">Report defaults to today in India: ${esc(cut)}. Last sync: ${esc(stamp)}. Saved balance date: ${esc(balance||'Unavailable')}. ${!balance||balance<cut?'Stale data — sync required for today.':t.stale?'Sync status needs review; inspect saved coverage.':'Balance date is current; invoice coverage is checked separately.'} Ageing uses each party's saved invoice coverage; an older source is not a verified balance for today.</p>`;
}
function invoiceReportFreshness(report){
 const parties=report.parties||[],missing=parties.filter(r=>!r.coverage_end||r.coverage_end<report.as_of).length;
 const dates=[...new Set(parties.map(r=>r.coverage_end).filter(Boolean))].sort();
 return `Saved invoice coverage ends: ${dates.length?dates[0]+(dates.length>1?' to '+dates.at(-1):''):'unavailable'}. ${missing?'Stale / missing coverage for '+missing+' of '+parties.length+' parties.':'Coverage reaches the report date; evidence/control status remains separate.'}`;
}
function invoiceRangeInputs(ranges){
 return ranges.map((r,i)=>`<div class="form-grid invoice-range"><label>Column ${i+1} name<input name="range_label_${i}" maxlength="40" value="${esc(r.label)}" required></label><label>From day (inclusive)<input name="range_min_${i}" type="number" min="0" max="100000" step="1" value="${r.min_days}" required></label><label>To day (inclusive)<input name="range_max_${i}" type="number" min="0" max="100000" step="1" value="${r.max_days??''}" placeholder="No upper limit"></label></div>`).join('');
}
function invoiceDayLimits(value){
 const parts=String(value).split(',').map(x=>x.trim());
 if(parts.length<1||parts.length>12||parts.some((x,i)=>!/^\d+$/.test(x)||Number(x)>100000||i&&Number(x)<=Number(parts[i-1])))throw Error('Enter 1–12 increasing whole day limits, such as 60,150.');
 return parts.map(Number);
}
function invoiceRangesFromLimits(limits){
 const ranges=limits.map((n,i)=>({label:(i?limits[i-1]+1:0)+'–'+n+' days',min_days:i?limits[i-1]+1:0,max_days:n}));
 const last=limits.at(-1);
 if(last<100000)ranges.push({label:'Over '+last+' days',min_days:last+1,max_days:null});
 return ranges;
}
function invoiceLimitsForSelection(selected){return selected.day_limits||[...new Set((selected.ranges||[]).filter(r=>r.max_days!==null).map(r=>r.max_days))].sort((a,b)=>a-b).slice(0,12);}
function invoiceAgeingControls(t={},selected=invoiceDefaultSelection(t)){
 const limits=invoiceLimitsForSelection(selected),value=(limits.length?limits:[30,60,90]).join(', ');
 return `<form id="invoice-age-filter" class="panel panel-body"><div class="form-grid"><label>Opening baseline (before this day's entries)<input name="report_start" type="date" value="${esc(selected.report_start)}" required></label><label>Ageing as at<input name="as_of" type="date" value="${esc(selected.as_of)}" max="${ageingToday()}" required></label><label>Custom days<input name="day_limits" value="${esc(value)}" placeholder="60, 150" maxlength="512" required></label><label>Show<select name="mode"><option value="all" ${selected.mode==='all'?'selected':''}>All dealers</option><option value="matching" ${selected.mode==='matching'?'selected':''}>Dated amount in selected ranges</option><option value="review" ${selected.mode==='review'?'selected':''}>Unknown / needs review</option></select></label></div><p id="invoice-range-preview">${invoiceRangesFromLimits(invoiceDayLimits(value)).map(r=>esc(r.label)).join(' · ')}</p><p>Unreferenced receipts, sales returns and credit notes reduce the opening first, then the oldest bills. Net older debt shows the possible amount after credits, assuming they offset this dealer only. Each threshold is cumulative. Do not add thresholds together. Original allocations are preserved. Enter day limits: 60 gives 0–60; 60,150 gives 0–60 and 61–150. Amounts older than your last day appear under Outside ranges.</p><div class="toolbar"><button class="btn primary" type="submit">Apply saved ageing</button><button class="btn" type="button" id="invoice-age-clear">Clear displayed ageing</button></div></form><p id="invoice-age-message" class="detail-text" role="status">Opening and ageing need saved invoice/settlement ledgers. A dated dealer balance can show total outstanding only at its exact saved date. Filtering does not read Tally.</p>`;
}

function invoiceValidateRanges(ranges){
 if(!Array.isArray(ranges)||ranges.length<1||ranges.length>12)throw Error('Choose 1–12 ageing ranges.');
 const labels=new Set();
 for(const r of ranges){
  const label=r.label.trim();if(!label||label.length>40||/[\x00-\x1f]/.test(label)||labels.has(label.toLowerCase()))throw Error('Use distinct readable column names, up to 40 characters.');labels.add(label.toLowerCase());r.label=label;
  if(!Number.isInteger(r.min_days)||r.min_days<0||r.min_days>100000||r.max_days!==null&&(!Number.isInteger(r.max_days)||r.max_days<r.min_days||r.max_days>100000))throw Error('Enter inclusive whole-day ranges; each maximum must be at least its minimum.');
 }
 const sorted=[...ranges].sort((a,b)=>a.min_days-b.min_days);
 for(let i=1;i<sorted.length;i++)if(sorted[i-1].max_days===null||sorted[i].min_days<=sorted[i-1].max_days)throw Error('Ageing ranges overlap. Endpoints are inclusive.');
 return ranges;
}
function invoiceAmount(value,signed=false){return value==null?'—':signed&&value<0?ageMoney(-value)+' Cr':ageMoney(value);}
function invoiceReportHeaders(ranges){return ['Opening balance','Total outstanding',...ranges.map(r=>esc(r.label)),'Outside ranges','Opening outside ranges','Other undated','Unapplied credits','Review difference','Net older debt (bounds)','Evidence'];}
function invoiceReportCells(r,ranges){
 if(!r)return invoiceReportHeaders(ranges).map(()=>'<td>—</td>').join('');
 const unavailable=r.outstanding==null,provisional=r.status!=='supported';
 const evidence=r.collection_basis==='payment_only_debit'?'Payment-only debit, excluded from sales ageing':r.allocation_policy?.applied?'Opening / oldest first: '+invoiceAmount(r.allocation_policy.applied):r.pre_activity_gap?'Zero opening before first activity':r.collection_basis==='fy_opening_in_range'?'FY opening included, original dates unknown':r.collection_basis==='no_net_debit'?'No net debit at cutoff':r.collection_basis==='bounded'?'Net bounds only, allocation pending':unavailable?(r.status==='outside_coverage'?'Outside saved coverage':r.status==='no_control_for_date'?'No control at this date':r.status==='refresh_required'?'Refresh required':'Invoice evidence not loaded'):provisional?'Needs review · columns provisional':'Supported by saved evidence';
 const fields=[invoiceAmount(r.opening_balance,true),r.total_outstanding==null?(r.reconstructed_outstanding==null?'—':invoiceAmount(r.reconstructed_outstanding,true)+'<span class="minor">Provisional · no control</span>'):invoiceAmount(r.total_outstanding,true),
  ...ranges.map((_,i)=>invoiceAmount(r.range_amounts?.[i])+(i===r.opening_range_index?'<span class="minor">Includes opening '+invoiceAmount(r.opening_debit_remaining)+'</span>':'')+(provisional&&!unavailable&&r.range_amounts?.[i]!=null?'<span class="minor">Provisional</span>':'')),invoiceAmount(r.outside_ranges),invoiceAmount(r.opening_separate),invoiceAmount(r.other_undated??r.unknown),invoiceAmount(r.unapplied_credit),invoiceAmount(r.review_difference),
   (r.old_debt_bounds||[]).map(b=>'<div>Over '+Number(b.over)+' days: '+invoiceAmount(b.minimum)+(b.minimum===b.maximum?'':' to '+invoiceAmount(b.maximum))+'</div>').join('')||'-'];
 return fields.map(v=>'<td class="num">'+v+'</td>').join('')+`<td><button class="link-btn" data-invoice-age="${esc(r.guid)}">${esc(evidence)}</button>${r.opening_balance==null?'<span class="minor">Opening baseline unavailable</span>':''}</td>`;
}
function bindInvoiceAgeing(t,redraw,options={}){
 const form=$('#invoice-age-filter');
 // Preserve old callers of the single-range API during cumulative upgrades.
 if(form?.elements.min_days&&!form.elements.range_count)return legacyBindInvoiceAgeing(t,redraw);
 const expectedPage=options.page||page;
 let current=null,request=0,edited=false,revision=options.preference?.revision||0,renderedCount=Number(form?.elements.range_count?.value||4),reportedRanges=options.preference?.selection.ranges||invoiceDefaultRanges();
 const state={report:null,match:()=>true,cell:()=> '—',bind:()=>{},headers:()=>invoiceReportHeaders(reportedRanges),cells:d=>invoiceReportCells(current?.get(d.guid),reportedRanges)};
 if(!form?.elements?.range_count&&!form?.elements?.day_limits)return state;
 const live=()=>page===expectedPage&&$('#invoice-age-filter')===form;
 function reset(message){request++;current=null;state.report=null;$('#invoice-age-message').textContent=message;redraw();}
 const changed=()=>{edited=true;reset('Selection changed. Click Apply saved ageing to calculate this date and these columns.');if(form.elements.day_limits){try{$('#invoice-range-preview').textContent=invoiceRangesFromLimits(invoiceDayLimits(form.elements.day_limits.value)).map(r=>r.label).join(' · ');}catch(error){$('#invoice-range-preview').textContent=error.message;}}};
 function readRanges(){
  if(form.elements.day_limits)return invoiceRangesFromLimits(invoiceDayLimits(form.elements.day_limits.value));
  const f=form.elements,integer=v=>/^\d+$/.test(v)?Number(v):NaN;
  return Array.from({length:renderedCount},(_,i)=>({label:f['range_label_'+i].value,min_days:integer(f['range_min_'+i].value),max_days:f['range_max_'+i].value===''?null:integer(f['range_max_'+i].value)}));
 }
 function bindRanges(){if(form.elements.day_limits){form.elements.day_limits.oninput=changed;return;}for(let i=0;i<renderedCount;i++)for(const kind of ['label','min','max']){const field=form.elements['range_'+kind+'_'+i];if(field)field.oninput=changed;}}
 function loadSelection(selection){
  const f=form.elements;f.as_of.value=!edited?ageingToday():selection.as_of;f.report_start.value=selection.report_start;f.mode.value=selection.mode;
  if(f.day_limits){const values=invoiceLimitsForSelection(selection);f.day_limits.value=(values.length?values:[30,60,90]).join(', ');reportedRanges=invoiceRangesFromLimits(invoiceDayLimits(f.day_limits.value));$('#invoice-range-preview').textContent=reportedRanges.map(r=>r.label).join(' · ');bindRanges();return;}
  f.range_count.value=String(selection.ranges.length);
  renderedCount=selection.ranges.length;reportedRanges=selection.ranges;$('#invoice-range-inputs').innerHTML=invoiceRangeInputs(selection.ranges);bindRanges();
 }
 state.match=d=>{if(!current)return true;if(!current.has(d.guid))return false;const r=current.get(d.guid),mode=form.elements.mode.value;return mode==='all'||mode==='matching'&&(r.range_amounts||[]).some(x=>x>0)||mode==='review'&&!r.empty_matched&&r.status!=='supported';};
 state.cell=d=>{const r=current?.get(d.guid);return r?invoiceAmount(r.range_amounts?.[0]):'—';};
 state.bind=()=>document.querySelectorAll('[data-invoice-age]').forEach(b=>b.onclick=()=>{const r=current?.get(b.dataset.invoiceAge);if(r)invoiceColumnDetail(r,state.report);});
 async function apply(save=true){
  const token=++request;current=null;state.report=null;redraw();
  try{
   const f=form.elements,ranges=f.day_limits?readRanges():invoiceValidateRanges(readRanges()),selection={as_of:f.as_of.value,report_start:f.report_start.value,ranges,mode:f.mode.value};
   if(!selection.as_of||!selection.report_start||selection.report_start>selection.as_of||selection.as_of>ageingToday())throw Error('Choose a report date up to today and an opening baseline on or before it.');
   if(f.day_limits){
    const end=new Date(selection.as_of+'T00:00:00Z');
    const fy=Date.UTC(end.getUTCFullYear()-(end.getUTCMonth()<3?1:0),3,1);
    const cap=1+(end.getTime()-Math.max(fy,Date.parse(selection.report_start)))/86400000;
    selection.day_limits=[...new Set(invoiceDayLimits(f.day_limits.value).map(n=>Math.min(n,cap)))];
    f.day_limits.value=selection.day_limits.join(', ');
    ranges.splice(0,ranges.length,...invoiceRangesFromLimits(selection.day_limits));
    $('#invoice-range-preview').textContent=ranges.map(r=>r.label).join(' / ');
   }
   if(!f.day_limits&&Number(f.range_count.value)!==renderedCount)throw Error('Finish changing the number of columns first.');
   const query=new URLSearchParams({as_of:selection.as_of,report_start:selection.report_start,ranges:JSON.stringify(ranges),...(selection.day_limits?{day_limits:selection.day_limits.join(',')}:{})});
   const report=await api('/api/tally/invoice-ageing?'+query);
   if(token!==request||!live())return;
   let savedMessage='';
   if(save){try{const pref=await api('/api/invoice-ageing/preferences',{...selection,revision});revision=pref.revision;savedMessage=' Layout saved for your account.';}catch(error){savedMessage=' Layout was not saved: '+error.message;}}
   if(token!==request||!live())return;
   current=new Map(report.parties.map(r=>[r.guid,r]));reportedRanges=report.ranges;state.report=report;
   $('#invoice-age-message').textContent=report.message+' As at '+report.as_of+'. Opening baseline '+report.report_start+'. '+invoiceReportFreshness(report)+savedMessage;redraw();
  }catch(error){if(token===request&&live()){current=null;state.report=null;$('#invoice-age-message').textContent=error.message+' No previous ageing result is being displayed.';redraw();}}
 }
 const ready=options.preference?Promise.resolve():api('/api/invoice-ageing/preferences').then(pref=>{if(live()){revision=pref.revision;if(!edited)loadSelection(pref.selection);}}).catch(error=>{if(live())$('#invoice-age-message').textContent='Saved layout unavailable: '+error.message;});
 form.onsubmit=async e=>{e.preventDefault();edited=true;const button=e.submitter;if(button)button.disabled=true;try{await ready;if(live())await apply(true);}finally{if(button)button.disabled=false;}};
 if(form.elements.range_count){form.elements.range_count.oninput=changed;
 form.elements.range_count.onchange=()=>{
  const count=Number(form.elements.range_count.value);if(!Number.isInteger(count)||count<1||count>12){reset('Choose 1–12 ageing columns.');return;}
  let ranges=readRanges().slice(0,count);
  while(ranges.length<count){const previous=ranges.at(-1);if(previous?.max_days===null){previous.max_days=previous.min_days+29;if(previous.label===previous.min_days+'+ days')previous.label=previous.min_days+'–'+previous.max_days+' days';}const lo=previous?previous.max_days+1:0;ranges.push({label:lo+'–'+(lo+29)+' days',min_days:lo,max_days:lo+29});}
  renderedCount=count;$('#invoice-range-inputs').innerHTML=invoiceRangeInputs(ranges);bindRanges();changed();
 };
 }
 for(const name of ['as_of','report_start'])form.elements[name].oninput=changed;
 form.elements.mode.onchange=()=>{edited=true;redraw();};bindRanges();
 $('#invoice-age-clear').onclick=()=>{form.elements.mode.value='all';reset('Displayed ageing cleared. Saved layout and source evidence are retained.');};
 let calendarDay=ageingToday();
 const dailyTimer=setInterval(()=>{
  if(!live()){clearInterval(dailyTimer);return;}
  const today=ageingToday(),field=form.elements.as_of;
  if(today===calendarDay)return;
  field.max=today;
  if(field.value===calendarDay&&state.report?.as_of===calendarDay){
   field.value=today;
   apply(false);
  }
  calendarDay=today;
 },60000);
 state.ready=ready.then(()=>{if(live()&&(!edited||options.preference))return apply(false);});
 return state;
}
function invoiceColumnDetail(r,report){
 const columns=report?.ranges||[];
 if(r.outstanding==null)return invoiceAgeingDetail(r);
 const rangeRows=columns.map((c,i)=>`<tr><td>${esc(c.label)} (${c.min_days}–${c.max_days??'unlimited'} days)</td><td>${invoiceAmount(r.range_amounts?.[i])}</td></tr>`);
 modal('Invoice ageing · '+esc(r.name),`<p>${r.pre_activity_gap?'Zero opening with no saved activity before the missing close. Historical statements remain unverified.':''}</p>${r.allocation_policy?.applied?'<p>App allocation only. Explicit references preserved. Opening first, then oldest bills.</p>'+r.allocation_policy.links.map(x=>'<div>'+esc(x.date)+' / '+esc(x.category||'Receipt')+' '+esc(x.receipt)+' to '+esc(x.bill)+' / '+invoiceAmount(x.amount)+'</div>').join(''):''}<p>Bill age on ${esc(r.as_of)} · Financial evidence through ${esc(r.financial_as_of||r.coverage_end||r.as_of)} · ${esc(r.status)}. Opening baseline before ${esc(r.opening_date)} entries: ${invoiceAmount(r.opening_balance,true)}. Opening debit remaining ${invoiceAmount(r.opening_debit_remaining)} · Opening credit within unapplied credits ${invoiceAmount(r.opening_credit_remaining)}. ${r.opening_min_days!=null?'Carried forward for at least '+r.opening_min_days+' days. '+(r.opening_range_index==null?'Shown separately.':'Included in '+esc(columns[r.opening_range_index].label)+'.'):''}</p><p>Control ${invoiceAmount(r.total_outstanding,true)} · Reconstructed ${invoiceAmount(r.outstanding,true)} · Difference ${invoiceAmount(r.review_difference)}</p>`+table(['Column','Unpaid amount'],rangeRows)+`<p>Outside selected ranges ${invoiceAmount(r.outside_ranges)} · Opening outside ranges ${invoiceAmount(r.opening_separate)} · Other undated ${invoiceAmount(r.other_undated??r.unknown)} · Unapplied credits ${invoiceAmount(r.unapplied_credit)}. Columns + outside + separate opening + other undated − credits = reconstructed balance. Difference = reconstructed − control.</p>`+table(['Reference','Original invoice date','Age days','Unpaid','Column'],(r.bills||[]).map(b=>`<tr><td>${esc(b.reference)}</td><td>${esc(b.bill_date||'Unknown')}</td><td>${b.id==='opening'&&r.opening_min_days!=null?'≥ '+r.opening_min_days:b.days??'Unknown'}</td><td>${invoiceAmount(b.remaining)}</td><td>${b.days==null&&b.range_index==null?'Undated':b.range_index==null?'Outside ranges':esc(columns[b.range_index]?.label||'')}</td></tr>`))+`<p>${esc((r.notes||[]).join(' '))}</p><p>Saved coverage ${esc(r.coverage_start)} to ${esc(r.coverage_end)}. Available controlled reports are limited to saved source dates. Unknown openings, unresolved settlements and unqualified live reversal links stay under review.</p>`);
}
async function ageingView(){
 if(SCREEN_PREVIEW){$('#page').innerHTML=heading('Invoice ageing','Sign in to view saved debtor evidence.');return;}
 const token=++ageingRequest;clearTimeout(ageingTimer);
 $('#page').innerHTML=heading('Invoice ageing','Loading your saved ageing layout…');
 try{
  const pref=await api('/api/invoice-ageing/preferences');if(page!=='ageing'||token!==ageingRequest)return;
  $('#page').innerHTML=heading('Invoice ageing','Party outstanding by original invoice date · saved evidence only')+invoiceAgeingControls({},pref.selection)+`<div id="invoice-age-summary"></div><div class="toolbar"><label>Search party / HQ<input id="invoice-report-search" type="search"></label><label><input id="invoice-report-hidezero" type="checkbox" checked> Hide confirmed zero rows</label><button class="btn" id="invoice-report-group">Group by HQ</button></div><div id="ageing-list"></div>`;
  let grouped=false,limit=100,state=null;
  const draw=()=>{
   if(!state)return;
   const report=state.report;if(!report){$('#invoice-age-summary').innerHTML='';$('#ageing-list').innerHTML=empty('Apply saved ageing to show this date and these columns.');return;}
   const all=report.parties,q=$('#invoice-report-search').value.toLowerCase(),hide=$('#invoice-report-hidezero').checked;
   const rows=all.filter(r=>state.match(r)&&(r.name+' '+r.parent).toLowerCase().includes(q)&&(!hide||(!r.empty_matched&&r.status!=='supported')||r.total_outstanding!==0||r.unknown||r.unapplied_credit||(r.range_amounts||[]).some(x=>x>0)))
    .sort((a,b)=>Number(b.status==='supported'&&(b.bills||[]).some(x=>x.days>120))-Number(a.status==='supported'&&(a.bills||[]).some(x=>x.days>120))||(b.total_outstanding??b.outstanding??-Infinity)-(a.total_outstanding??a.outstanding??-Infinity)||a.name.localeCompare(b.name));
   const available=all.filter(r=>r.outstanding!=null),controlled=all.filter(r=>r.total_outstanding!=null);
   $('#invoice-age-summary').innerHTML=`<p>${available.length} of ${all.length} authorised parties have reconstructed evidence at ${esc(report.as_of)}; ${controlled.length} have an independent control. ${all.filter(r=>r.status!=='supported'&&!r.empty_matched).length} need active review. ${all.filter(r=>r.empty_matched).length} have matched zero balances with historical gaps. Missing evidence is never zero. Displayed amounts use the selected cut-off, not the latest directory balance.</p>`;
   const render=items=>table(['Party / HQ',...state.headers()],items.map(r=>`<tr><td>${esc(r.name)}<span class="minor">${esc(r.parent)}</span></td>${state.cells(r)}</tr>`));
   if(grouped){const groups=new Map();for(const row of rows){if(!groups.has(row.parent))groups.set(row.parent,[]);groups.get(row.parent).push(row);}$('#ageing-list').innerHTML=[...groups].map(([hq,items])=>`<details class="collection-group"><summary>${esc(hq)} · ${items.length} parties</summary><div data-age-body></div>${items.length>limit?'<p>More parties available. Use Show next 100 or narrow the search.</p>':''}</details>`).join('');}
   else $('#ageing-list').innerHTML=render(rows.slice(0,limit));
   if(rows.length>limit)$('#ageing-list').innerHTML+='<button class="btn" id="invoice-report-more">Show next 100</button>';
   if(grouped){
    const byHQ=new Map();
    for(const row of rows){if(!byHQ.has(row.parent))byHQ.set(row.parent,[]);byHQ.get(row.parent).push(row);}
    const lists=[...byHQ.values()];
    document.querySelectorAll('#ageing-list details.collection-group').forEach((group,i)=>{
     group.ontoggle=()=>{
      const body=group.querySelector('[data-age-body]');
      if(!group.open){body.replaceChildren();return;}
      body.innerHTML=render(lists[i].slice(0,limit));state.bind();
     };
    });
   }
   if($('#invoice-report-more'))$('#invoice-report-more').onclick=()=>{limit+=100;draw();};
   state.bind();
  };
  state=bindInvoiceAgeing({},draw,{page:'ageing',preference:pref});
  $('#invoice-report-search').oninput=()=>{limit=100;draw();};$('#invoice-report-hidezero').onchange=draw;
  $('#invoice-report-group').onclick=()=>{grouped=!grouped;$('#invoice-report-group').textContent=grouped?'Show party list':'Group by HQ';draw();};
  await state.ready;
 }catch(error){if(page==='ageing'&&token===ageingRequest)$('#page').innerHTML=heading('Invoice ageing','Saved evidence retained.')+`<p class="notice">${esc(error.message)}</p>`;}
}

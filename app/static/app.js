'use strict';
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money = n => '₹' + new Intl.NumberFormat('en-IN',{maximumFractionDigits:0}).format((n||0)/100);
const qty = n => new Intl.NumberFormat('en-IN',{maximumFractionDigits:2}).format(n);
const pct = (actual,target) => target>0 ? Math.round(actual/target*1000)/10 : null;
const percent = n => n===null ? '—' : n+'%';
const recoveryRate=(amount,goal,ready)=>!ready?'Pending validation':goal>0?(Math.round(amount/goal*10000)/100)+'%':'No target';
function collectionSplit(rows,parties){
 const out={planned:0,unplanned:0,timing_review:0,review_count:0};
 for(const d of rows)for(const k in out)out[k]+=parties?.[d.guid]?.[k]||0;
 return out;
}
function splitStats(s,goal,ready){
 return stat('Planned collection',money(s.planned),'Planned achievement · '+(s.review_count?'Pending timing review':recoveryRate(s.planned,goal,ready)))+
 stat('Unplanned collection',money(s.unplanned),'Received without a target in place')+
 (s.review_count?stat('Timing review',money(s.timing_review),'Included in net collection'):'');
}
const collectionAchievement=(actual,target,ready)=>ready?(target>0?percent(pct(actual,target)):'No target'):'Pending validation';
const collectionCoverage=t=>t.daily_through?'Provisional through '+t.daily_through+' · Unmatched payments excluded. Net may change if a cheque return is confirmed.':t.planning?.state==='closed'?'Frozen accepted full month '+t.month:t.achievement_period?'Accepted collections through '+t.achievement_period.coverage_to+(t.achievement_period.full_month?' · full month':' · month to date / partial coverage'):'Accepted saved collections';
const sum = (rows,key) => rows.reduce((a,r)=>a+(r[key]||0),0);
const roleName = r => ({admin:'Company administrator',manager:'State head',accounts:'Accounts reviewer',salesperson:'Salesperson'}[r]||r);
let S=null, page='overview', month='2026-11', search='', tab='users';
const SCREEN_PREVIEW=false;
async function api(path, body){
  const options=body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':S?.csrf||''},body:JSON.stringify(body)};
  const writing=body!==undefined;
  if(navigator.onLine===false)throw new Error(writing?'Offline. Nothing was sent. Reconnect before saving.':'Offline. Reconnect to load current figures.');
  let res,data;
  try {
    res=await fetch(path,options);
    data=await res.json();
  } catch {
    throw new Error(writing?'No confirmation received. Check the saved record before trying again.':'Unable to load data. Check your connection and retry.');
  }
  if(!res.ok){if(res.status===401 && path!='/api/login'){S=null;login();}throw Object.assign(new Error(data.error||'Request failed.'),{rejected:res.status>=400 && res.status<500});}return data;
}
function toast(message){$('#toast').textContent=message;$('#toast').style.display='block';setTimeout(()=>$('#toast').style.display='none',4000);}
const person = id => (S.users||[]).find(u=>u.id===id)?.name || 'Unassigned';
const territory = id => S.territories.find(t=>t.id===id);
const dealer = id => S.dealers.find(d=>d.id===id);
const progress=(a,t)=>{const p=pct(a,t);return `<div class="progress"><progress max="100" value="${Math.min(100,Math.max(0,p||0))}" aria-label="Achievement ${percent(p)}"></progress><span class="progress-text">${percent(p)}</span></div>`;};
function signedPaise(text){const m=/^(-?)([0-9]+)(?:\.([0-9]{1,2}))?$/.exec(text);if(!m)throw Error('Enter a valid amount.');const n=Number(m[2])*100+Number((m[3]||'').padEnd(2,'0'));if(!Number.isSafeInteger(n))throw Error('Amount is too large.');return (m[1]?-1:1)*n;}
function stat(title,value,note,featured=false){note=S?.user?.role==='admin'?note:'';return `<div class="stat ${featured?'featured':''}"><div class="stat-title">${title}</div><div class="stat-value">${value}</div><div class="stat-note">${note}</div></div>`;}
const panel=(title,subtitle,body,action='')=>`<section class="panel"><div class="panel-head"><div><h2>${title}</h2>${subtitle&&S?.user?.role==='admin'?`<p class="subtext">${subtitle}</p>`:''}</div>${action}</div>${body}</section>`;
const disclosure=(title,body,open=false)=>`<details class="workspace-detail" ${open?'open':''}><summary>${esc(title)}</summary>${body}</details>`;
const empty=message=>`<div class="empty">${message}</div>`;
const table=(heads,rows)=>`<div class="table-wrap"><table><thead><tr>${heads.map(h=>`<th>${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table>${!rows.length?empty('No records in your authorised view for this selection.'):''}</div>`;
function heading(title,subtitle,action=''){return `<div class="page-heading"><div><p class="eyebrow">Dhanlaxmi · Internal workspace</p><h1>${title}</h1><p class="subtext">${S?.user?.role==='admin'?subtitle:''}</p></div>${action}</div>`;}
function banner(){return '';}
function workspaceNav(){
  const role=S.user.role;
  return [['overview','◫','Dashboard'],['collections','↗','Collections'],['sales','▥','Seasonal sales'],...(role==='accounts'?[]:[['performance','% ',role==='salesperson'?'My performance':'Performance']]),['meetings','◎','Field activities'],['dealers','▤','Dealer directory'],
    ...(['admin','manager'].includes(role)?[['team','♙',role==='admin'?'Users & team':'My team']]:[]),
    ...(['admin','manager'].includes(role)?[['access','♙','Access & assignments']]:[]),
    ...(['admin','accounts'].includes(role)?[['accounting','≡','Accounts review']]:[]),
    ...(role==='admin'?[['tally','⇄',S.office_only?'Sync status':'Tally sync'],['audit','◷','Change history']]:[])];
}

function login(message=''){
  $('#modal')?.close();
  $('#modal-content').replaceChildren();

  $('#app').innerHTML=`<div class="login-shell"><section class="login-story"><div><div class="brand"><span class="brand-mark">↗</span>Dhanlaxmi</div><div class="company">Dhanlaxmi · Internal management</div></div><div><p class="eyebrow">One team. Clear commitments.</p><h1>Keep every target<br>in sight.</h1><p>A focused workspace for seasonal sales, dealer collections and meaningful field activity.</p><div class="story-lines"><div>01<br>Seasonal sales</div><div>02<br>Monthly collections</div><div>03<br>Field meetings</div></div></div><footer class="login-foot">Internal sales and collection management</footer></section><section class="login-main"><div class="brand58"></div><h1>Welcome back</h1><div class="seed58"></div><p class="subtext">Use the account issued by your administrator.</p><form id="login-form"><div class="field"><label for="username">Username</label><input id="username" name="username" autocomplete="username" required maxlength="80" placeholder="e.g. admin"></div><div class="field"><label for="password">Password</label><input id="password" name="password" type="password" autocomplete="current-password" required maxlength="128"></div><p class="error" id="login-error">${esc(message)}</p><button class="btn primary" type="submit">Sign in →</button></form><p class="login-foot">First run: open <strong>data/FIRST_RUN_CREDENTIALS.txt</strong> in the extracted application folder. Each account has a unique initial password.</p><div class="notice warn">Company targets, collections and field activities. Only the administrator connects to Tally; all users view saved data within their permissions.</div></section></div>`;
  $('#login-form').insertAdjacentHTML('beforeend','<button class="btn" id="installer" type="button">Install the app</button>');
  $('#installer').onclick=install58;
  $('#login-form').onsubmit=async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;try{await api('/api/login',Object.fromEntries(new FormData(e.target)));await load();}catch(err){$('#login-error').textContent=err.message;}finally{b.disabled=false;}};
}
function passwordScreen(){
  $('#app').innerHTML=`<div class="login-shell"><section class="login-story"><div class="brand"><span class="brand-mark">↗</span>Dhanlaxmi</div><div><h1>Make this<br>account yours.</h1><p>Replace the initial password before opening company information.</p></div></section><section class="login-main"><p class="eyebrow">Account security</p><h1>Change initial password</h1><p class="subtext">${esc(S.user.name)} · ${esc(roleName(S.user.role))}</p><form id="password-form"><div class="field"><label>Current initial password<input name="current" type="password" autocomplete="current-password" required></label></div><div class="field"><label>New password<input name="password" type="password" autocomplete="new-password" minlength="12" maxlength="128" required></label><small>Use at least 12 characters.</small></div><div class="field"><label>Confirm new password<input name="confirm" type="password" autocomplete="new-password" required></label></div><p class="error" id="password-error"></p><button class="btn primary">Save password</button></form><button id="logout" class="btn ghost">Sign out</button></section></div>`;
  $('#password-form').onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));if(d.password!==d.confirm){$('#password-error').textContent='Passwords do not match.';return;}try{await api('/api/password',d);S=null;login('Password changed. Sign in using your new password.');}catch(err){$('#password-error').textContent=err.message;}};
  $('#logout').onclick=logout;
}
async function load(){S=await api('/api/workspace-state');if(S.must_change)return passwordScreen();render();}
async function logout(){
  try{await api('/api/logout',{});}
  catch(err){
    if(S)toast('Sign-out not confirmed. Reconnect and try again.');
    return;
  }
  S=null;login('Signed out.');
}
let sessionBusy=false;
async function verifySession(){
  if(!S || S.must_change || sessionBusy || navigator.onLine===false || document.hidden)return;
  const current=S;
  sessionBusy=true;
  try{
    const res=await fetch('/api/session-check',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':current.csrf},body:'{}'});
    if(current===S && [401,403].includes(res.status)){
      S=null;login('Session ended. Please sign in again.');
    }
  }catch{/* A connection failure must not discard pending work. */}
  finally{sessionBusy=false;}
}
document.addEventListener('visibilitychange',verifySession);
window.addEventListener('online',verifySession);
window.addEventListener('pageshow',verifySession);
setInterval(verifySession,60000);
function render(){
  const admin=S.user.role==='admin';
  const nav=workspaceNav();
  if(!nav.some(n=>n[0]===page))page='overview';
  const labels=Object.fromEntries(nav.map(n=>[n[0],n[2]]));
  const navGroup=id=>['access','team'].includes(id)?'TEAM & ACCESS':['accounting'].includes(id)?'ACCOUNTS REVIEW':['tally','audit'].includes(id)?'ADMINISTRATION':'WORKSPACE';
  let lastGroup='';
  const navigation=nav.map(([id,icon,label])=>{const group=navGroup(id),title=group!==lastGroup?`<div class="nav-label">${group}</div>`:'';lastGroup=group;return `${title}<button data-page="${id}" class="${page===id?'active':''}"><span class="nav-icon">${icon}</span>${label}</button>`;}).join('');
  $('#app').innerHTML=`<div class="layout"><aside class="sidebar"><div class="brand"><span class="brand-mark">↗</span>Dhanlaxmi</div><div class="company">Dhanlaxmi Crop Science</div><nav class="nav" aria-label="Workspace navigation">${navigation}</nav><div class="sidebar-foot"><details class="account-settings"><summary>⚙ Settings</summary><div class="user-block"><span class="avatar">${esc(S.user.name.split(' ').map(x=>x[0]).slice(0,2).join(''))}</span><div><div class="user-name">${esc(S.user.name)}</div><div class="user-role">${esc(roleName(S.user.role))}</div></div><button id="account-password" class="btn ghost" title="Change password">Password</button><button id="logout" class="btn">Sign out</button></div></details>${admin?'<div class="connection"><span class="dot"></span>Saved company workspace</div><div>Tally access · Export-only</div><div class="footer-note">NATIVE7-INVENTORY-13-2026-12-05</div>':''}</div></aside><main class="main"><header class="topbar"><button class="btn mobile-menu" id="menu" aria-label="Toggle navigation" aria-expanded="false">☰</button><div class="breadcrumb">Workspace / <strong>${esc(labels[page]|| (page==='setup'?'Tally readiness':'Change history'))}</strong></div></header><div class="content ${admin?'':'focused-workspace'}">${banner()}<div id="page"></div></div></main></div>`;
  mountBell();
  document.querySelectorAll('[data-page]').forEach(b=>b.onclick=()=>{page=b.dataset.page;search='';render();});
  $('#logout').onclick=logout;
  $('#account-password').onclick=changePassword;
  $('#menu').onclick=()=>{const open=$('.sidebar').classList.toggle('open');$('#menu').setAttribute('aria-expanded',open);};
  const view={overview,collections,ageing:()=>ageingView(),sales:salesView,performance:scoreView,meetings:meetingsView,dealers:dealersView,team:teamView,audit:auditView,tally:tallyView,accounting:tallyView,access:()=>directoryView(true)}[page]||overview;
  if(!shell58())view();
  if($('#month'))$('#month').onchange=async e=>{month=e.target.value;try{await load();}catch(err){toast(err.message);}};
}
function overview(){return companyOverview();}
async function collections(){
  $('#page').innerHTML=heading('Monthly collections','Loading approved plans and accepted collections…');
  try{
    const t=await api('/api/tally?month='+encodeURIComponent(tallyMonth)+'&view=summary');if(page!=='collections')return;
    const ready=t.achievement_ready,targets=t.collection_targets||{},parties=t.party_collections||{},fresh=t.collection_fresh_targets||targets,carried=t.collection_carried_targets||{},details=t.target_details||{},plan=t.planning||{state:'open',drafts:[],can_plan:t.can_set_targets},closed=plan.state==='closed';
    const balanceOf=d=>t.current_party_balances?.[d.guid]?.balance??d.balance??0;
    const agePriority=d=>t.party_ageing?.status==='ready'?(t.party_ageing.parties?.[d.guid]?.priority120||0):0;
    const isCurrentActive=d=>t.current_party_balances?.[d.guid]?.active??true;
    const active=t.dealers.filter(d=>d.active),planned=active.filter(d=>(targets[d.guid]||0)>0),target=planned.reduce((n,d)=>n+targets[d.guid],0),actual=active.reduce((n,d)=>n+(parties[d.guid]?.net_collections||0),0);

    const draftBy=new Map((plan.drafts||[]).map(d=>[d.ledger_guid,d])),isDraft=S.user.role==='salesperson',editableIds=new Set(plan.approval_party_ids||plan.draft_party_ids?[...(plan.approval_party_ids||[]),...(plan.draft_party_ids||[])]:active.map(d=>d.guid));let offset=0,grouped=false,lastGroupSearch='';
    const nodes=t.hierarchy?.nodes||[],byName=new Map(nodes.map(n=>[n.name,n])),byId=new Map(nodes.map(n=>[n.id,n]));
    const isUnder=(name,group)=>{if(name===group)return true;const seen=new Set();let n=byName.get(name);while(n&&!seen.has(n.id)){if(n.name===group)return true;seen.add(n.id);n=byId.get(n.parent);}return false;};
    const displayRoots=visibleBranchRoots(t),rootNames=new Set(displayRoots.map(n=>n.name));
    const path=name=>{const seen=new Set(),names=[];let n=byName.get(name);while(n&&!seen.has(n.id)){seen.add(n.id);names.unshift(n.name);if(rootNames.has(n.name))break;n=byId.get(n.parent);}return names.length?names.join(' / '):name;};
    $('#page').innerHTML=heading('Monthly collections','Targets, net collections and achievement.',`<label>Collection month <input type="month" id="collections-month" value="${esc(tallyMonth)}"></label>`)+
      (S.user.role==='admin'?`<div class="notice"><strong>${closed?'Closed month · frozen achievement':'Open month · planning enabled'}</strong><br>${closed?'Closed '+esc(plan.closed_at||'')+' · '+esc(plan.closed_note||''):t.collection_source?'Last Tally sync: '+esc(t.collection_source.synced_at):'No source synced for this month yet.'}<br>${t.daily_through?'Daily figures update automatically.':ready?'Accepted net collections are available for the displayed coverage.':'Achievement awaits validated collection calculation/review. Previous accepted figures are displayed.'} ${t.collection_source?.calculation_status==='closed_revision'?'New source corrections are held. Administrator must reopen this month before applying them.':''} Fresh targets and approved carry-forward are separate. Carried amounts retain their original month.</div>`:(!ready||closed?`<div class="status-line">${closed?'Closed month':!t.collection_source?'Awaiting collection sync':'Collections pending review'}</div>`:''))+
      `<p class="status-line">${ready?esc(collectionCoverage(t)):'Collection calculation requires validation; previous accepted figures remain displayed.'}</p><div id="collection-summary"><div class="stats">${stat('Outstanding',money(active.reduce((n,d)=>n+(isCurrentActive(d)?Math.max(0,balanceOf(d)):0),0)),'Debit balances as at '+(t.current_balance_date||t.company?.balance_date||'saved date'))}${stat('Monthly target',money(target),money(active.reduce((n,d)=>n+(fresh[d.guid]||0),0))+' fresh + '+money(active.reduce((n,d)=>n+(carried[d.guid]||0),0))+' carried')}${stat('Net collection this month',money(actual),ready?collectionCoverage(t):'Previous accepted figures')}${stat('Overall achievement',recoveryRate(actual,target,ready),'All net collections')}${splitStats(collectionSplit(active,parties),target,ready)}</div></div>`+
      `${S.user.role==='admin'?'<button class="btn" id="apply-confirmed">Apply 13 confirmed vouchers</button>':''}<div id="collection-calculation-result" role="status" aria-live="polite"></div><div class="toolbar">${['admin','accounts'].includes(S.user.role)?`<button class="btn" id="collections-recalculate" ${!t.collection_source||t.last_run?.status==='running'?'disabled':''}>Recalculate saved data</button>`:''}${plan.can_plan&&['admin','manager'].includes(S.user.role)?'<button class="btn" id="target-template">Download target template</button><button class="btn primary" id="bulk-targets">Bulk plan / import CSV</button>':''}${S.user.role==='manager'&&t.group_access?.group_ids?.length?'<button class="btn" id="collection-hq-access">Allocate HQ groups to team</button>':''}${plan.can_close?'<button class="btn" id="close-collection-month">Close month</button>':''}${plan.can_reopen?'<button class="btn" id="reopen-collection-month">Reopen month</button>':''}</div>`+
      `<div class="toolbar"><input class="search" id="collection-search" placeholder="Search party or state / HQ…" aria-label="Search actual parties"><label>State / HQ${S.user.role==='admin'?' (Ctrl-click for multiple)':''}<select id="collection-group" ${S.user.role==='admin'?'multiple size="5"':''}><option value="">All authorised groups</option>${[...new Set([...nodes.filter(n=>visibleBranchNodes(t).has(n.id)).map(n=>n.name),...active.map(d=>d.parent)])].sort((a,b)=>path(a).localeCompare(path(b))).map(n=>`<option value="${esc(n)}">${esc(path(n))}</option>`).join('')}</select></label></div><div id="collection-list-count"></div><div id="live-collection-table"></div><div class="toolbar"><button class="btn" id="collection-prev">Previous 100</button><button class="btn" id="collection-next">Next 100</button></div><div id="collection-plan-review"></div><div id="collection-schedule-review"></div><div id="collection-plan-history"></div><div id="phase4-panel"></div>`+
      (typeof b2bPanel==='function'?b2bPanel(t):'')+
      (['admin','accounts'].includes(S.user.role)?paymentPurposeReviews(t,n=>'₹'+new Intl.NumberFormat('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2}).format((n||0)/100)):'');
    const selectedBranches=()=>Array.from($('#collection-group').selectedOptions,o=>o.value).filter(Boolean);
    const inBranches=(d,branches)=>!branches.length||branches.some(g=>isUnder(d.parent,g));
    const matching=()=>{const q=($('#collection-search').value||'').toLowerCase(),group=selectedBranches();return active.filter(d=>inBranches(d,group)&&(d.name+' '+path(d.parent)).toLowerCase().includes(q));};
    const filtered=()=>matching().filter(d=>isCurrentActive(d)&&balanceOf(d)!==0).sort((a,b)=>balanceOf(b)-balanceOf(a)||a.name.localeCompare(b.name)||String(a.guid).localeCompare(String(b.guid)));
    async function postPlan(body){const out=await api('/api/tally/collection-plan',{month:tallyMonth,...body});toast(out.message);await collections();}
    const revisions=guid=>({expected_revision:details[guid]?.revision||(fresh[guid]===undefined?0:1),expected_draft_revision:draftBy.get(guid)?.revision||0});
    const csvCell=v=>{let s=String(v??'');if(/^[=+@\-]/.test(s))s="'"+s;return '"'+s.replace(/"/g,'""')+'"';};
    function template(rows,suggestion=null){return '\ufeff'+[['Party ID','Party','Target (INR)','Approved revision','Draft revision'],...rows.map(d=>{const rev=revisions(d.guid),draft=draftBy.get(d.guid);const val=suggestion===null?(draft&&['draft','submitted'].includes(draft.status)?draft.amount:fresh[d.guid]):suggestion(d);return [d.guid,d.name,val===undefined?'':(val/100).toFixed(2),rev.expected_revision,rev.expected_draft_revision];})].map(r=>r.map(csvCell).join(',')).join('\r\n');}
    const draw=()=>{
      const selectedGroup=selectedBranches(),summaryParties=active.filter(d=>inBranches(d,selectedGroup)),summaryPlanned=summaryParties.filter(d=>(targets[d.guid]||0)>0);
      const sum=(rows,value)=>rows.reduce((n,d)=>n+value(d),0),summaryTarget=sum(summaryPlanned,d=>targets[d.guid]),summaryActual=sum(summaryParties,d=>parties[d.guid]?.net_collections||0);
      $('#collection-summary').innerHTML=`<p class="minor">${selectedGroup.length?'Selected groups: '+selectedGroup.map(g=>esc(path(g))).join(', '):'All authorised groups'} · includes hidden zero-balance parties; party search and paging do not change these totals.</p><div class="stats">${stat('Outstanding',money(sum(summaryParties,d=>isCurrentActive(d)?Math.max(0,balanceOf(d)):0)),'Debit balances as at '+(t.current_balance_date||t.company?.balance_date||'saved date'))}${stat('Monthly target',money(summaryTarget),money(sum(summaryParties,d=>fresh[d.guid]||0))+' fresh + '+money(sum(summaryParties,d=>carried[d.guid]||0))+' carried')}${stat('Gross receipts',money(sum(summaryParties,d=>parties[d.guid]?.gross_receipts||0)),'Before returns')}${stat('Cheque returns',money(sum(summaryParties,d=>parties[d.guid]?.returned_amount||0)),'Deducted once')}${stat('Net collection this month',money(summaryActual),ready?collectionCoverage(t):'Previous accepted figures')}${stat('Overall achievement',recoveryRate(summaryActual,summaryTarget,ready),'All net collections')}${splitStats(collectionSplit(summaryParties,parties),summaryTarget,ready)}</div>`;
      const rows=filtered(),matched=matching(),zero=matched.filter(d=>isCurrentActive(d)&&balanceOf(d)===0).length,inactive=matched.filter(d=>!isCurrentActive(d)).length;if(offset>=rows.length)offset=0;
      if(S.user.role==='admin')$('#collection-list-count').textContent=`${rows.length} nonzero-balance parties · ${zero} zero-balance parties hidden${inactive?' · '+inactive+' inactive historical parties excluded from the operating list':''}. Monthly targets and collections of hidden parties remain in all group and dashboard totals.`;
      $('#collection-prev').disabled=grouped||offset===0;$('#collection-next').disabled=grouped||offset+100>=rows.length;

      const headers=['Party','Outstanding','Monthly target','Net collection','Achievement','Actions'];
      const renderRows=partiesToShow=>partiesToShow.map(d=>{
        const v=parties[d.guid]||{},goal=targets[d.guid],draft=draftBy.get(d.guid),owner=details[d.guid],balance=balanceOf(d);
        return `<tr><td>${esc(d.name)}${agePriority(d)>0?'<span class="minor">Verified over 120 days: '+money(agePriority(d))+'</span>':''}<span class="minor">${esc(path(d.parent))}</span><span class="minor">${closed?'Owner at close':'Owner'}: ${esc(person(d.salesperson_id))}</span></td><td>${balance<0?money(-balance)+' Cr / advance':money(balance)}</td><td>${goal===undefined?'Not set':money(goal)}${carried[d.guid]?'<span class="minor">Fresh '+money(fresh[d.guid]||0)+' + carried '+money(carried[d.guid])+'</span><span class="minor">Original month(s): '+esc([...new Set((t.carry_components?.[d.guid]||[]).map(r=>r.origin_month))].join(', '))+'</span>':''}${draft?'<span class="minor">'+esc(draft.status)+' '+money(draft.amount)+'</span>':''}${goal===undefined?'':'<span class="minor">Active</span>'}${scheduleDates(t,d.guid)}</td><td>${money(v.net_collections)}<span class="minor">Planned ${money(v.planned||0)} · Unplanned ${money(v.unplanned||0)}</span>${v.review_count?'<span class="minor">Timing review '+money(v.timing_review)+'</span>':''}</td><td>${collectionAchievement(v.net_collections||0,goal||0,ready)}</td><td><details class="party-actions"><summary>Actions</summary>${plan.can_plan&&editableIds.has(d.guid)?`<button class="btn" data-live-target="${esc(d.guid)}">${goal===undefined?'Set target':'Change target'}</button>`:''}<button class="btn" data-party-followup="${esc(d.guid)}">Promise / follow-up</button><button class="btn" data-party-carry="${esc(d.guid)}">Carry review</button></details></td></tr>`;
      });
      if(grouped&&typeof collectionBuildTree==='function'){
        const query=($('#collection-search').value||'').toLowerCase(),tree=collectionBuildTree(t,matched,balanceOf,isCurrentActive,agePriority),scope=String(S.user.id)+'|'+String(t.company?.guid||'company');
        $('#live-collection-table').innerHTML=collectionGroupMarkup(tree,t,headers,renderRows,balanceOf,scope,!!query&&query!==lastGroupSearch,isCurrentActive);lastGroupSearch=query;
        document.querySelectorAll('[data-collection-group]').forEach(el=>el.ontoggle=()=>{const key=el.dataset.collectionGroup,prior=collectionOpenGroups.has(key)?collectionOpenGroups.get(key):el.dataset.groupDefault==='open';if(prior===el.open)return;collectionOpenGroups.set(key,el.open);draw();});
        document.querySelectorAll('[data-more-collection-group]').forEach(b=>b.onclick=()=>{const key=b.dataset.moreCollectionGroup;collectionGroupLimits.set(key,(collectionGroupLimits.get(key)||100)+100);draw();});
      }else $('#live-collection-table').innerHTML=table(headers,renderRows(rows.slice(offset,offset+100)));
      if(typeof bindPhase4PartyButtons==='function')bindPhase4PartyButtons(t);
      document.querySelectorAll('[data-live-target]').forEach(b=>b.onclick=()=>{
        const guid=b.dataset.liveTarget,d=active.find(x=>x.guid===guid);
        openDatedTarget(t,d,()=>collections());
      });
    };
    $('#collection-search').oninput=()=>{offset=0;draw();};$('#collection-group').onchange=e=>{const box=e.target;if(box.multiple&&box.options[0].selected){for(const opt of box.options)opt.selected=false;}offset=0;draw();};$('#collection-prev').onclick=()=>{offset=Math.max(0,offset-100);draw();};$('#collection-next').onclick=()=>{offset+=100;draw();};draw();
    $('#collections-month').onchange=e=>{tallyMonth=e.target.value;collections();};
    if($('#apply-confirmed'))$('#apply-confirmed').onclick=async e=>{
      const actor=S.user.id,button=e.currentTarget,box=$('#collection-calculation-result'),results=[];
      button.disabled=true;box.className='notice';
      for(const month of ['2026-04','2026-06','2026-07','2026-08','2026-09']){
        if(S?.user?.id!==actor||page!=='collections')break;
        box.textContent='Calculating saved data for '+month+' ... '+results.join(' | ');
        try{
          const out=await api('/api/tally/calculate-saved',{month});
          results.push(month+' '+out.calculation_status);
        }catch(error){results.push(month+' '+error.message);}
      }
      if(page==='collections'&&S?.user?.id===actor){
        try{await collections();}finally{const b=$('#collection-calculation-result');if(b){b.className='notice';b.textContent=results.join(' | ');}}
      }
    };
    if(['admin','accounts'].includes(S.user.role))$('#collections-recalculate').onclick=async e=>{
      const selected=tallyMonth,actor=S.user.id;const show=(message)=>{if(page==='collections'&&tallyMonth===selected&&S?.user?.id===actor){const box=$('#collection-calculation-result');if(box){box.className='notice';box.textContent=message;}}};
      e.target.disabled=true;show('Calculating saved collection evidence. No Tally request is being sent.');
      try{const out=await api('/api/tally/calculate-saved',{month:selected});if(page!=='collections'||tallyMonth!==selected||S?.user?.id!==actor)return;await collections();show(out.message);}
      catch(err){show(err.message);e.target.disabled=false;}
    };
    if(plan.can_plan&&['admin','manager'].includes(S.user.role)){
      $('#target-template').onclick=()=>{const blob=new Blob([template(filtered().filter(d=>editableIds.has(d.guid)))],{type:'text/csv;charset=utf-8'}),link=document.createElement('a');link.href=URL.createObjectURL(blob);link.download='Collection_Targets_'+tallyMonth+'.csv';link.click();URL.revokeObjectURL(link.href);};
      $('#bulk-targets').onclick=()=>{
        const rows=filtered().filter(d=>editableIds.has(d.guid));modal('Bulk collection plan',`<form id="bulk-plan-form"><p>${rows.length} parties in the current search/group filter. ${isDraft?'Imported amounts become drafts for your state head.':'Imported amounts become approved targets within your authority; no administrator approval is needed.'} Blank amounts are skipped. Preserve the identity and revision columns.</p><div class="toolbar"><label>Suggested % of positive balance<input name="percent" value="100" inputmode="decimal"></label><button type="button" class="btn" id="suggest-plan">Preview suggested amounts</button><input type="file" id="target-csv-file" accept=".csv,text/csv" aria-label="Choose target CSV"></div><label>CSV preview / paste<textarea name="csv" rows="12" required></textarea></label>${rows.some(d=>(carried[d.guid]||0)>0)?'<label><input type="checkbox" name="fresh_check" required> Imported amounts are fresh targets, separate from existing carry-forward.</label>':''}<input type="hidden" name="note" value=""><p class="detail-text">Suggestions use saved balances as at ${esc(t.company?.balance_date||'the configured balance date')}. Review the amounts before saving. No automatic carry-forward or target redistribution.</p><p class="error"></p><button class="btn primary">${isDraft?'Save draft plans':'Approve imported targets'}</button></form>`);
        const form=$('#bulk-plan-form');form.elements.csv.value=template(rows);
        $('#suggest-plan').onclick=()=>{try{const bps=signedPaise(form.elements.percent.value.trim());if(bps<0||bps>10000)throw Error('Choose 0–100%, with at most two decimals.');form.elements.csv.value=template(rows,d=>{const balance=Math.max(0,d.balance-(carried[d.guid]||0));return Math.floor(balance/10000)*bps+Math.round((balance%10000)*bps/10000);});}catch(err){form.querySelector('.error').textContent=err.message;}};
        $('#target-csv-file').onchange=async e=>{const file=e.target.files[0];if(file){if(file.size>1024*1024){form.querySelector('.error').textContent='Use a CSV under 1 MiB.';return;}form.elements.csv.value=await file.text();}};
        form.onsubmit=async e=>{e.preventDefault();e.submitter.disabled=true;try{const out=await api('/api/tally/collection-plan',{month:tallyMonth,operation:'import',note:form.elements.note.value,fresh_only_confirmed:!!form.elements.fresh_check?.checked,csv:form.elements.csv.value});$('#modal').close();toast(out.message);await collections();}catch(err){form.querySelector('.error').textContent=err.message;}finally{e.submitter.disabled=false;}};
      };
    }
    if(['admin','manager','salesperson'].includes(S.user.role)){
      const pending=(plan.drafts||[]).filter(d=>['draft','submitted'].includes(d.status));
      $('#collection-plan-review').innerHTML=(pending.length?panel('Plan review','Drafts do not affect achievement until approved. Current approved targets remain in force.',`<div class="panel-body">${table(['Select','Party','Proposed target','Submitted by / reviewer','Status','Plan note'],pending.map(d=>`<tr><td><input type="checkbox" data-plan-select="${esc(d.ledger_guid)}"></td><td>${esc(t.dealers.find(x=>x.guid===d.ledger_guid)?.name||d.ledger_guid)}</td><td>${money(d.amount)}</td><td>${esc(d.author_name||person(d.actor))}<span class="minor">State head: ${esc(d.reviewer_name||'Assigned state head')}</span></td><td>${esc(d.status)}</td><td>${esc(d.note)}</td></tr>`))}${!closed&&(isDraft?plan.can_submit!==false:plan.can_approve!==false)?`<input type="hidden" id="plan-action-note" value=""><div class="toolbar">${isDraft?'<button class="btn" data-plan-action="submit">Submit to state head</button><button class="btn" data-plan-action="withdraw">Withdraw submitted plans</button>':'<button class="btn primary" data-plan-action="approve">Approve team targets</button><button class="btn" data-plan-action="reject">Reject selected plans</button>'}</div>`:''}</div>`):'');
      document.querySelectorAll('[data-plan-action]').forEach(b=>b.onclick=async()=>{b.disabled=true;try{const ids=Array.from(document.querySelectorAll('[data-plan-select]:checked')).map(x=>x.dataset.planSelect),items=ids.map(guid=>({ledger_guid:guid,revision:draftBy.get(guid).revision}));await postPlan({operation:b.dataset.planAction,note:$('#plan-action-note')?.value||'',items});}catch(err){toast(err.message);b.disabled=false;}});
      const hist=plan.history||[],value=text=>{try{const row=JSON.parse(text);return row?.target??row?.amount??null;}catch{return null;}};
      if(['admin','manager'].includes(S.user.role))$('#collection-plan-history').innerHTML=panel('Target change history','Latest 100 changes in your authorised parties. Approved owner attribution is recorded at approval; later assignments do not rewrite it.',table(['When','Party','Action','Before','After','Reason'],hist.map(h=>{const before=value(h.before_value),after=value(h.after_value);return `<tr><td>${esc(h.at)}</td><td>${esc(h.ledger_guid===null?'Month':(t.dealers.find(d=>d.guid===h.ledger_guid)?.name||'Authorised party'))}</td><td>${esc(h.action.replace(/_/g,' '))}</td><td>${before===null?historicSchedule(h.before_value):money(before)}</td><td>${after===null?historicSchedule(h.after_value):money(after)}</td><td>${esc(h.note)}</td></tr>`;})));
    }
    function monthControl(op){modal(op==='close'?'Close collection month':'Reopen collection month',`<form id="month-control-form"><p>${esc(tallyMonth)} · ${planned.length} targeted parties · approved target ${money(target)} · accepted net collections ${money(actual)}.</p><p>${op==='close'?'Freezes approved plans and accepted results. Later corrections will be held for review.':'Keeps the previous closed snapshot in history. Recalculate saved data to review held corrections; targets can then be revised with reasons.'}</p><input type="hidden" name="note" value=""><p class="error"></p><button class="btn primary">${op==='close'?'Close this month':'Reopen this month'}</button></form>`);const form=$('#month-control-form');form.onsubmit=async e=>{e.preventDefault();e.submitter.disabled=true;try{const out=await api('/api/tally/collection-month',{month:tallyMonth,operation:op,note:form.elements.note.value,expected_token:plan.token});$('#modal').close();toast(out.message);await collections();}catch(err){form.querySelector('.error').textContent=err.message;}finally{e.submitter.disabled=false;}};}
    if(S.user.role==='manager'&&t.group_access?.group_ids?.length)$('#collection-hq-access').onclick=()=>{page='access';render();};
    if(plan.can_close)$('#close-collection-month').onclick=()=>monthControl('close');if(plan.can_reopen)$('#reopen-collection-month').onclick=()=>monthControl('reopen');
    if(typeof bindB2B==='function')bindB2B(t,collections);
    if(['admin','accounts'].includes(S.user.role))bindPaymentPurposeReviews(t,collections);
    bindScheduleReview(t,collections);
    if(S.user.role!=='accounts'){
      const b=document.createElement('button');b.className='btn';b.textContent='Payment follow-up and revised dates';
      b.onclick=()=>{page='performance';scoreNext={month:t.month,mode:'month'};render()};$('#page').prepend(b);
    }
    if(typeof renderPhase4==='function')renderPhase4(t);
  }catch(err){if(page==='collections')$('#page').innerHTML=heading('Monthly collections','Unable to load saved collections.')+empty(esc(err.message));}
}
function salesView(){return seasonalView();}
function meetingsView(){return fieldActivitiesView();}
function dealersView(){return directoryView();}
function modal(title,body){
  $('#modal').oncancel=null;$('#modal').onclose=null;
  if(S?.user&&S.user.role!=='admin')body=body.replace(/<p class="detail-text">[\s\S]*?<\/p>/g,'');
  $('#modal-content').innerHTML=`<div class="modal-head"><h2>${title}</h2><button class="btn ghost" id="close-modal" aria-label="Close dialog">✕</button></div><div class="modal-body">${body}</div>`;
  $('#close-modal').onclick=()=>$('#modal').close();$('#modal').showModal();
}
const field=(label,name,value='',type='text',extra='')=>`<div class="field"><label for="f-${name}">${label}</label><input id="f-${name}" name="${name}" type="${type}" value="${esc(value)}" ${extra}></div>`;
const options=(rows,current,label=r=>r.name)=>rows.map(r=>`<option value="${r.id}" ${String(r.id)===String(current)?'selected':''}>${esc(label(r))}</option>`).join('');
async function submitForm(form,path,transform=d=>d){
  form.onsubmit=async e=>{e.preventDefault();const button=e.submitter;button.disabled=true;const error=form.querySelector('.error');error.textContent='';try{const result=await api(path,transform(Object.fromEntries(new FormData(form))));$('#modal').close();toast(result.message);await load();}catch(err){error.textContent=err.message;}finally{button.disabled=false;}};
}
function teamView(){
  const admin=S.user.role==='admin';
  $('#page').innerHTML=heading(admin?'Users & team':'My team','Manage accounts and reporting relationships.',admin?'<button class="btn primary" id="add-user">+ Add team member</button>':'')+'<div id="team-content"></div>';
  if(admin)$('#add-user').onclick=()=>userForm();
  $('#team-content').innerHTML=panel('Team members','Group assignments are maintained in Access & assignments.',table(['Name / username','Role','Reports to','Status',...(admin?['Actions']:[])],S.users.map(u=>`<tr><td class="name">${esc(u.name)}<span class="minor">${esc(u.username)}</span></td><td>${esc(roleName(u.role))}</td><td>${u.manager_id?esc(person(u.manager_id)):'—'}</td><td><span class="pill ${u.active?'':'neutral'}">${u.active?'Active':'Inactive'}</span></td>${admin?`<td><button class="btn" data-user="${u.id}">Edit</button> <button class="btn ghost" data-reset="${u.id}">Reset password</button>${u.id===S.user.id?'':' <button class="btn pendingButton" data-revoke="'+u.id+'">Revoke access</button>'}</td>`:''}</tr>`)));
  document.querySelectorAll('[data-revoke]').forEach(btn=>btn.onclick=async()=>{
    const id=Number(btn.dataset.revoke);
    if(!confirm('End all sessions and release the phone registration for '+person(id)+'? They can sign in again with their password.'))return;
    btn.disabled=true;
    try{toast((await api('/api/reset-device',{id})).message);}
    catch(err){toast(err.message);}
    finally{btn.disabled=false;}
  });
  document.querySelectorAll('[data-user]').forEach(b=>b.onclick=()=>userForm(Number(b.dataset.user)));document.querySelectorAll('[data-reset]').forEach(b=>b.onclick=()=>resetForm(Number(b.dataset.reset)));
}
function userForm(id=0){const u=S.users.find(x=>x.id===id)||{name:'',username:'',role:'salesperson',active:1};modal(id?'Edit team member':'Add team member',`<form id="user-form"><input name="id" type="hidden" value="${id}"><div class="form-grid">${field('Full name','name',u.name,'text','required maxlength="150"')}${field('Username','username',u.username,'text','required maxlength="80" autocomplete="off"')}<div class="field"><label for="f-role">Role</label><select id="f-role" name="role">${['salesperson','manager','accounts','admin'].map(r=>`<option value="${r}" ${u.role===r?'selected':''}>${roleName(r)}</option>`).join('')}</select></div><div class="field"><label for="f-manager_id">Reports to (salespeople only)</label><select id="f-manager_id" name="manager_id"><option value="">Not assigned yet</option>${options(S.users.filter(x=>x.role==='manager'&&x.active),u.manager_id)}</select></div><div class="field"><label for="f-active">Account status</label><select id="f-active" name="active"><option value="true" ${u.active?'selected':''}>Active</option><option value="false" ${!u.active?'selected':''}>Inactive</option></select></div>${!id?field('Initial password','password','','password','required minlength="12" maxlength="128" autocomplete="new-password"'):''}</div><p class="detail-text">New and reset accounts must change their password. Account changes revoke current sessions. Reassign dealers or team members before deactivating their owner.</p><p class="error"></p><div class="form-actions"><button class="btn primary">Save team member</button></div></form>`);submitForm($('#user-form'),'/api/users',d=>({...d,active:d.active==='true'}));}
function resetForm(id){modal('Reset password',`<form id="reset-form"><p class="detail-text">Set an initial password for ${esc(person(id))}. All their sessions will end, and a password change will be required.</p><input type="hidden" name="id" value="${id}">${field('New initial password','password','','password','required minlength="12" maxlength="128" autocomplete="new-password"')}<p class="error"></p><div class="form-actions"><button class="btn primary">Reset password</button></div></form>`);submitForm($('#reset-form'),'/api/reset-password');}
function changePassword(){modal('Change password',`<form id="change-form">${field('Current password','current','','password','required autocomplete="current-password"')}${field('New password','password','','password','required minlength="12" maxlength="128" autocomplete="new-password"')}<p class="error"></p><div class="form-actions"><button class="btn primary">Save and sign out</button></div></form>`);$('#change-form').onsubmit=async e=>{e.preventDefault();try{await api('/api/password',Object.fromEntries(new FormData(e.target)));$('#modal').close();S=null;login('Password changed. Please sign in again.');}catch(err){$('#change-form .error').textContent=err.message;}};}
async function auditView(){
  $('#page').innerHTML=heading('Change history','Foundation changes and assignment ownership are traceable.')+panel('Recent events','Latest 100 events · UTC timestamps',empty('Loading change history…'));
  try{const d=await api('/api/audit');if(page!=='audit')return;$('#page').innerHTML=heading('Change history','Foundation changes and assignment ownership are traceable.')+panel('Recent events','Passwords and credentials are never included.',table(['Time (UTC)','Performed by','Action','Details'],d.events.map(a=>`<tr><td>${esc(a.at.slice(0,19).replace('T',' '))}</td><td>${esc(a.actor_name||'System')}</td><td>${esc(a.action.replaceAll('_',' '))}</td><td>${esc(a.detail)}</td></tr>`)));}catch(err){toast(err.message);}
}
async function openWorkspace(){
  try { await load(); }
  catch(err){
    if(S || document.querySelector('#login-form')) return toast(err.message);
    $('#app').innerHTML='<main class="loading"><p></p><button type="button">Try again</button></main>';
    $('#app p').textContent=err.message;
    $('#app button').onclick=e=>{e.currentTarget.disabled=true;openWorkspace();};
  }
}
function showNetworkStatus(){
  let notice=document.querySelector('#offline-notice');
  if(!notice){
    notice=document.createElement('div');
    notice.id='offline-notice';
    notice.setAttribute('role','status');
    notice.textContent='Offline · Displayed figures may be outdated. Reconnect to save.';
    document.body.prepend(notice);
  }
  notice.hidden=navigator.onLine!==false;
}
window.addEventListener('offline',showNetworkStatus);
window.addEventListener('online',showNetworkStatus);
showNetworkStatus();
openWorkspace();

// Live exports stay separate from all Phase 1 fictional plans and figures.
let tallyMonth=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Kolkata',year:'numeric',month:'2-digit'}).format(new Date());
let tallyPollTimer=null;
let tallyGeneration=0;
async function tallyRefreshFallback(error,tallyPage,acceptedMessage,actor){
 let status=null;
 if(S?.user?.role==='admin'&&tallyPage==='tally'){
  try{status=await api('/api/tally/status');}catch(progressError){}
 }
 if(page!==tallyPage||S?.user?.id!==actor)return;
 const job=status?.ageing_queue;
 $('#page').innerHTML=heading('Tally connector','Saved view could not refresh')+
  (acceptedMessage?`<p class="notice">${esc(acceptedMessage)} The action was accepted; this message concerns the screen refresh.</p>`:'')+
  empty(esc(error.message))+(job?`<p id="ageing-fallback-progress" role="status">${esc(ageingQueueText(job))}</p>`:'')+
  '<button class="btn" id="tally-refresh-view">Refresh saved screen</button>'+
  (job?.status==='running'?'<button class="btn" id="tally-fallback-stop">Stop existing ageing import</button>':'');
 $('#tally-refresh-view').onclick=()=>tallyView();
 if(job?.status==='running')$('#tally-fallback-stop').onclick=async e=>{
  e.target.disabled=true;
  try{await api('/api/tally/ageing-queue',{operation:'stop',job_id:job.id});await tallyRefreshFallback(error,tallyPage,acceptedMessage,actor);}
  catch(stopError){toast(stopError.message);e.target.disabled=false;}
 };
}

async function tallyView(acceptedMessage=''){
  if(typeof acceptedMessage!=='string')acceptedMessage='';
  const tallyActor=S?.user?.id;
  const tallyPage=page;
  const generation=++tallyGeneration;
  if(!['admin','accounts'].includes(S.user.role)||(tallyPage==='tally'&&S.user.role!=='admin')){page='overview';return render();}
  if(tallyPollTimer){clearTimeout(tallyPollTimer);tallyPollTimer=null;}
  $('#page').innerHTML=heading('Tally connector','Loading last known export…');
  try {
    const t=await api('/api/tally?month='+encodeURIComponent(tallyMonth));
    if(generation!==tallyGeneration||page!==tallyPage||S?.user?.id!==tallyActor)return;
    const admin=S.user.role==='admin'&&tallyPage==='tally',review=['admin','accounts'].includes(S.user.role),cfg=t.settings||{},running=t.raw_staging?.processing||t.last_run?.status==='running'||t.shared_sync?.status==='running'||t.ageing_queue?.status==='running';
    const fm=n=>'₹'+new Intl.NumberFormat('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2}).format((n||0)/100);
    const nform=(label,key,value,type='text',extra='')=>field(label,key,value,type,extra);
    $('#page').innerHTML=heading(admin?(S.office_only?'Sync status':'Tally sync'):'Accounts review','Dealer balances and cash/bank receipts. Credit notes and sales returns are not collections.',`<label>Receipt month <input type="month" id="tally-month" value="${esc(tallyMonth)}"></label>`)+
    (acceptedMessage?`<div class="notice" role="status">${esc(acceptedMessage)}</div>`:'')+
    (S.user.role==='admin'?`<div class="notice">${esc(t.message)}<br><strong>${t.company?'Last success: '+esc(t.company.last_success)+' UTC':'No successful export yet.'}</strong> · ${t.stale?'Stale / unavailable':'Recent snapshot'}${t.last_run?' · Last attempt: '+esc(t.last_run.status):''}<br>${t.company?'Balances as at '+esc(t.company.balance_date||t.company.coverage_to||'unknown')+'. ':''}${t.receipt_period?'Receipt coverage: '+esc(t.receipt_period.coverage_from)+' to '+esc(t.receipt_period.coverage_to)+'. Saved '+esc(t.receipt_period.last_success||'unknown')+' UTC. ':'No accepted receipt snapshot for this month. '}${t.month_complete?'Full selected month covered.':'Partial/unsynced month; do not treat as full-month achievement.'}</div>`:'')+
    (S.user.role==='admin'?`<div id="tally-job-progress" class="notice" role="status">${esc(t.last_run?.detail||'No read job started. Automatic sync is paused.')}</div>`:'')+
    (admin?S.office_only?'<p class="notice">Manual sync · Office connector only</p>'+refreshHistoryPanel():sharedSyncPanel(t,cfg,running)+ageingQueuePanel(t,cfg,running)+refreshHistoryPanel():'')+
    (admin&&!S.office_only?disclosure('Connection settings & individual sync controls',panel('Connection setup','Runs on the same computer as Tally, including inside its RDP/cloud desktop. Configuration saves do not contact Tally.',`<form id="connector-form" class="panel-body"><div class="form-grid">${nform('Exact loaded Tally company','company',cfg.company,'text','required')}${nform('Local Tally HTTP port','port',cfg.port||9000,'number','required min="1024" max="65535"')}${nform('Coverage start','from_date',cfg.from_date,'date','required')}${nform('Coverage end / balance date','to_date',cfg.to_date,'date','required')}${nform('Dealer group (include subgroups)','dealer_group',cfg.dealer_group||'Sundry Debtors','text','required')}${nform('Tally product and release','version',cfg.version,'text','required')}${nform('Where Tally runs / authorised PC','location',cfg.location,'text','required')}${nform('Financial years and split-company details','financial_years',cfg.financial_years,'text','required')}${nform('Bill-wise tracking (yes/no/unknown)','bill_wise',cfg.bill_wise,'text','required')}${nform('Receipt counting policy','receipt_policy',cfg.receipt_policy,'text','required')}<div class="field"><label>Automatic sync while app is open<select name="interval_minutes"><option value="0">Off — manual stages only</option></select></label></div></div><label><input type="checkbox" name="setup_confirmed" ${cfg.setup_confirmed?'checked':''}> Office/accounts has confirmed these details and authorised export-only access to this local company.</label><p class="detail-text">Do not enter passwords. No remote Tally port or public URL is supported. Save invalidates verification. Check the company, then read dealer balances and compare with Tally. Receipt sync reads only the selected calendar month within configured coverage. The ten-dealer preview is optional and never replaces saved data. No automatic retries or XML fallback. Sync latest advances the read horizon to today in India; the last accepted balance date remains separately displayed.</p><p class="error"></p><div class="form-actions"><button class="btn primary" ${running?'disabled':''}>Save configuration</button><button type="button" class="btn" id="verify-company" ${!cfg.setup_confirmed||running?'disabled':''}>1. Check native JSON connection</button><button type="button" class="btn" id="preview-dealers" ${!cfg.json7_verified||running?'disabled':''}>Preview 10 dealers</button><button type="button" class="btn" id="sync-dealers" ${!cfg.json7_verified||running?'disabled':''}>2. Read dealer balances</button><button type="button" class="btn" id="sync-tally" ${!t.receipts_enabled||!cfg.json7_verified||running?'disabled':''}>${t.receipts_enabled?'3. Sync selected month':'Receipt sync paused'}</button><button type="button" class="btn" id="stop-tally" ${!running?'disabled':''}>Stop after current request</button></div></form>`),!cfg.json7_verified):'')+
    (admin&&!S.office_only?disclosure('Advanced invoice-source qualification',invoiceSyncPanel(t,cfg,running)):'')+
    `<div class="stats">${stat('Debit balances',fm(t.totals.debit),'At configured balance date')}${stat('Credit balances',fm(t.totals.credit),'Credit position at the balance date')}${stat('Gross party receipts',fm(t.totals.gross_receipts??t.totals.receipts),'Cash/bank incoming ledger movements')}${stat('Cheque returns',fm(t.totals.returned_amount??0),'Return accounting date · earlier receipts linked')}${stat('Net dealer collections',fm(t.totals.receipts),'Gross receipts less confirmed cheque reversals · advances included')}${stat('Receipt review lines',String(t.entries.filter(r=>r.category==='adjustment').length),'Excluded from collection until reviewed')}</div>`+
    (review?panel('App collection calculation','Calculate from saved Tally data. This action sends no requests to Tally.',`<div class="panel-body"><p>${esc(t.collection_source?.detail||'Sync this month once to save its source data.')}</p><button class="btn" id="recalculate-saved" ${!t.collection_source||running?'disabled':''}>Recalculate saved data</button></div>`):'')+
    (t.payment_reviews?.length?disclosure('Payment exclusions and history',paymentPurposeReviews(t,fm)):'')+
    panel('Dealer access and ownership','Manage saved State/HQ branches outside connector setup.',`<div class="panel-body">${t.dealers.filter(l=>l.active).length} active dealers. Open Dealer directory to browse saved parties; administrators and State Heads allocate groups in Access & assignments.</div>`)+
    (t.receipt_summary?panel('Receipt source comparison','Whole-company voucher amounts and dealer collections have different scopes.',`<div class="panel-body"><p>${t.receipt_summary.voucher_count} source Receipt vouchers · ${t.receipt_summary.entry_count} ledger lines · Voucher total ${fm(t.receipt_summary.voucher_amount)}.</p><p>Gross dealer receipts ${fm(t.receipt_summary.gross_dealer_receipts??t.receipt_summary.dealer_receipts)} · Confirmed reversals ${t.receipt_summary.reversal_count??0}, amount ${fm(t.receipt_summary.reversal_amount??0)} · Net dealer collections ${fm(t.receipt_summary.dealer_receipts)} · Outside-dealer vouchers ${t.receipt_summary.outside_scope_vouchers}, amount ${fm(t.receipt_summary.outside_scope_amount)} · ${t.receipt_summary.review_lines} dealer lines needing review.</p></div>`):'')+
    disclosure('Monthly receipt evidence',panel('Monthly receipt evidence and review items','Receipts count once. Matched cheque returns reduce collections on their return accounting date, including earlier-month originals. Other dealer Payments require purpose review before applying the snapshot. Credit notes and sales returns do not count as collections. Bank clearance is not certified. Old saved months need a new read to check reversals.',table(['Date','Voucher / type','Dealer','Classification','Signed amount','Bill references'],t.entries.map(r=>`<tr><td>${esc(r.date)}</td><td>${esc(r.number)} / ${esc(r.kind)}<br><small>${esc(r.voucher_guid)}</small></td><td>${esc(t.dealers.find(l=>l.guid===r.ledger_guid)?.name||'')}</td><td>${esc(r.category==='reversal'?'Cheque return':r.category)}${r.receipt_reference?`<span class="minor">Receipt ${esc(r.receipt_reference.number)} · ${esc(r.receipt_reference.date)}</span>`:''}</td><td class="num">${fm(r.amount)}</td><td>${esc(r.bill_evidence==='not_requested'?'Not read · voucher counted once':r.bills.map(b=>b.type+': '+b.name+' ('+fm(b.amount)+')').join('; ')||'Unallocated / unknown')}</td></tr>`))))+

    (review?panel('Compare with Tally','Compare debit/credit at the balance date and net dealer collections (receipts less confirmed reversals) at the displayed coverage dates. Whole-company Receipt Register totals may include creditors or other ledgers. Enter totals separately; mismatches are retained.',`<form id="reconcile-form" class="panel-body"><label>Comparison scope<select name="ledger_guid"><option value="">All exported dealers</option>${t.dealers.filter(l=>l.active).map(l=>`<option value="${esc(l.guid)}">${esc(l.name)}</option>`).join('')}</select></label><div class="form-grid">${['debit','credit','receipts',...(t.receipt_policy==='legacy'?['refunds']:[])].map(k=>nform('Tally '+k+' total (₹)','expected_'+k,'','text','required inputmode="decimal" pattern="'+(k==='receipts'?'-?':'')+'[0-9]+(\\.[0-9]{1,2})?"')).join('')}${t.receipt_policy==='legacy'?'':'<input type="hidden" name="expected_refunds" value="0">'}<input type="hidden" name="note" value=""></div><p class="error"></p><button class="btn primary" ${!t.receipt_period?'disabled':''}>Save comparison</button></form>`)+disclosure('Reconciliation history',panel('Reconciliation history','Comparisons refer to the snapshot at their recorded time; later corrections require a new comparison.',table(['Month','Result','Time (UTC)','Review note'],(t.reconciliation||[]).map(r=>`<tr><td>${esc(r.month)}</td><td>${r.matched?'Totals matched':'Difference'}</td><td>${esc(r.at)}</td><td>${esc(r.note)}</td></tr>`))))+disclosure('Sync history',panel('Sync history','Failures retain the last known snapshot.',table(['Started (UTC)','Status','Details'],(t.runs||[]).map(r=>`<tr><td>${esc(r.at)}</td><td>${esc(r.status)}</td><td>${esc(r.detail)}</td></tr>`))))+disclosure('Accounting revisions',panel('Accounting revisions','Latest 100 changes. Includes old and new voucher evidence, cancellation and removal. Closed months retain frozen results until explicitly reopened.',table(['Change','Identity','Before','After'],(t.changes||[]).map(r=>`<tr><td>${esc(r.kind)}</td><td>${esc(r.identity)}</td><td><details><summary>Previous</summary><pre>${esc(r.before_value)}</pre></details></td><td><details><summary>Current</summary><pre>${esc(r.after_value)}</pre></details></td></tr>`)))):'');
    $('#tally-month').onchange=e=>{tallyMonth=e.target.value;tallyView();};
    async function action(path,body,button){if(button)button.disabled=true;try{const r=await api(path,body);toast(r.message);await tallyView(r.message||'Action accepted.');}catch(err){toast(err.message);}finally{if(button)button.disabled=false;}}

    if(typeof b2bPanel==='function')$('#page').insertAdjacentHTML('beforeend',b2bPanel(t));
    if(typeof bindB2B==='function')bindB2B(t,tallyView);
    if(admin&&!S.office_only&&typeof rawStagingPanel==='function'){$('#page').insertAdjacentHTML('beforeend',rawStagingPanel(t,running));bindRawStaging(action);}
    bindPaymentPurposeReviews(t);
    if(review)$('#recalculate-saved').onclick=e=>action('/api/tally/calculate-saved',{month:tallyMonth},e.target);
    if(admin&&S.office_only)bindRefreshHistory();
    if(admin&&!S.office_only){
      bindSharedSync(t,action);
      bindInvoiceSync(action);
      $('#connector-form').onsubmit=e=>{e.preventDefault();const f=Object.fromEntries(new FormData(e.target));f.port=Number(f.port);f.interval_minutes=Number(f.interval_minutes);f.setup_confirmed=e.target.elements.setup_confirmed.checked;action('/api/tally/config',f,e.submitter);};
      $('#verify-company').onclick=e=>action('/api/tally/verify',{},e.target);
      $('#preview-dealers').onclick=e=>action('/api/tally/preview',{},e.target);
      bindAgeingQueue(t,action);
      $('#sync-dealers').onclick=e=>action('/api/tally/dealers',{},e.target);
      $('#sync-tally').onclick=e=>action('/api/tally/sync',{month:tallyMonth},e.target);
      $('#stop-tally').onclick=e=>action('/api/tally/cancel',{run_id:t.last_run?.id},e.target);

    }
    if(running){
      const watchedRun=t.last_run?.id;
      const current=()=>generation===tallyGeneration&&page===tallyPage&&S?.user?.id===tallyActor;
      async function poll(){
        if(!current())return;
        try{
          const status=await api('/api/tally/status?progress=1');
          if(!current())return;
          if($('#tally-job-progress'))$('#tally-job-progress').textContent=status.last_run?.detail||'Reading status…';
          if($('#latest-sync-progress')&&status.shared_sync)$('#latest-sync-progress').textContent=status.shared_sync.status+' · '+status.shared_sync.detail;
          if($('#shared-sync-progress')&&status.shared_sync)$('#shared-sync-progress').textContent=status.shared_sync.status+' · '+status.shared_sync.detail;
          if(status.ageing_queue&&$('#ageing-queue-progress'))$('#ageing-queue-progress').textContent=ageingQueueText(status.ageing_queue);
          if(!status.raw_staging?.processing&&status.ageing_queue?.status!=='running'&&status.shared_sync?.status!=='running'&&(status.last_run?.id!==watchedRun||status.last_run?.status!=='running')){await tallyView();return;}
        }catch(err){if($('#tally-job-progress'))$('#tally-job-progress').textContent='Unable to refresh local progress: '+err.message;}
        if(current())tallyPollTimer=setTimeout(poll,document.hidden?15000:5000);
      }
      tallyPollTimer=setTimeout(poll,1500);
    }
    if(review)$('#reconcile-form').onsubmit=e=>{e.preventDefault();const d=Object.fromEntries(new FormData(e.target));for(const k of ['debit','credit','receipts','refunds']){d['expected_'+k]=signedPaise(d['expected_'+k]);}action('/api/tally/reconcile',{...d,month:tallyMonth},e.submitter);};
  }catch(err){await tallyRefreshFallback(err,tallyPage,acceptedMessage,tallyActor);}
}

function paymentBatchForm(t,fm){
  if(t.planning?.state==='closed')return '<p>Month closed. Payment decisions are read-only until the administrator reopens it.</p>';
  const rows=t.payment_reviews||[],pending=rows.filter(r=>r.decision!=='production_purchase'&&r.exception_type!=='cheque_return_unresolved');
  if(!pending.length)return `<p>${rows.some(r=>r.exception_type==='cheque_return_unresolved')?'A cheque return still needs an original receipt link. Use Recalculate saved data after an app update or review. If the saved evidence is insufficient, inspect the exception before requesting another Tally sync. Previous accepted figures remain provisional.':t.last_run?.status==='review'?'All staged payments have a recorded purpose. Use Recalculate saved data to refresh collections.':'All staged payment purposes are recorded.'}</p>`;
  return `<form id="payment-batch-form"><div class="toolbar"><button type="button" class="btn" id="payment-select-all">Select all pending</button><button type="button" class="btn" id="payment-clear-all">Clear selection</button><span id="payment-selected-count" role="status">Selected 0 of ${pending.length} pending</span></div>${table(['Select','Date / Payment','Ledger lines','Debit / credit totals','Dealer debits','Review'],rows.map(r=>`<tr><td>${r.exception_type==='cheque_return_unresolved'?'Receipt link needed':r.decision==='production_purchase'?'Recorded':`<input type="checkbox" data-payment-select="${esc(r.fingerprint)}" aria-label="Select Payment ${esc(r.voucher.number)} dated ${esc(r.voucher.date)}">`}</td><td>${esc(r.voucher.date)}<br>Payment ${esc(r.voucher.number)}<span class="minor">${esc(r.voucher.narration||'Empty narration')}</span></td><td>${r.voucher.entry_evidence.map(e=>`<span class="minor">${esc(e.ledger_name)} · ${e.amount<0?'Dr':e.amount>0?'Cr':'Zero'} ${fm(Math.abs(e.amount))}${e.dealer?' · Dealer':e.cash_bank?' · Bank/cash':''}</span>`).join('')}</td><td>Dr ${fm(r.debit_total)}<br>Cr ${fm(r.credit_total)}</td><td>${fm(r.dealer_debits)}</td><td>${r.decision==='production_purchase'?'Production/purchase recorded':'Pending'}</td></tr>`))}<div class="field"><input type="hidden" name="note" value=""></div><p><label><input type="checkbox" name="confirmed" required> I checked all selected vouchers and confirm each entire voucher is seed purchase / production expenditure.</label></p><p class="error"></p><button class="btn primary">Record selected as production/purchase</button></form>`;
}

function paymentPurposeReviews(t,fm){
  const rows=t.payment_reviews||[];if(!rows.length)return '';
  return panel('Payment purpose review','Accounts/admin review applies to this exact voucher evidence only. Saved financial totals stay unchanged until app calculation succeeds. After reviewing, click Recalculate saved data.',`<div class="panel-body">${paymentBatchForm(t,fm)}<details><summary>Individual review details and withdrawals</summary>${rows.map(r=>`<details><summary>${esc(r.voucher.date)} · Payment ${esc(r.voucher.number)} · ${r.decision==='production_purchase'?'Production/purchase recorded':'Needs review'}</summary><p>Ledger debit total ${fm(r.debit_total)} · Ledger credit total ${fm(r.credit_total)} · Dealer debits ${fm(r.dealer_debits)}</p><p>Sourced header amount ${fm(r.voucher.source_amount)} · Narration: ${esc(r.voucher.narration||'Empty')}</p>${table(['Ledger','Scope','Side','Amount'],r.voucher.entry_evidence.map(e=>`<tr><td>${esc(e.ledger_name)}</td><td>${e.cash_bank?'Cash/bank':e.dealer?'Dealer':'Outside dealer root'}</td><td>${e.amount<0?'Dr':e.amount>0?'Cr':'Zero'}</td><td>${fm(Math.abs(e.amount))}</td></tr>`))}${r.approval_basis?`<p>${esc(r.approval_basis)}</p>`:''}${r.note?`<p>Review: ${esc(r.note)} · ${esc(r.actor)} · ${esc(r.at)}</p>`:''}${t.planning?.state==='closed'?'<p>Closed month · review decisions retained.</p>':r.exception_type==='cheque_return_unresolved'?'<p>Original receipt link is unresolved. This is held as a cheque-return exception.</p>':`<button class="btn" data-payment-review="${esc(r.fingerprint)}">${r.decision==='production_purchase'?'Withdraw classification':'Review payment purpose'}</button>`}</details>`).join('')}</details><p class="detail-text">Production expenditure does not reduce dealer collections. Genuine receipts from the same party remain eligible. The daily dashboard excludes unmatched payments automatically.</p></div>`);
}

function bindPaymentPurposeReviews(t,refresh=tallyView){
  if(t.planning?.state==='closed')return;
  const form=$('#payment-batch-form');
  if((t.payment_reviews||[]).some(r=>r.decision!=='production_purchase'&&r.exception_type!=='cheque_return_unresolved')&&form){
    const boxes=()=>Array.from(document.querySelectorAll('[data-payment-select]'));
    const update=()=>{form.elements.confirmed.checked=false;$('#payment-selected-count').textContent='Selected '+boxes().filter(b=>b.checked).length+' of '+boxes().length+' pending';};
    $('#payment-select-all').onclick=()=>{boxes().forEach(b=>b.checked=true);update();};
    $('#payment-clear-all').onclick=()=>{boxes().forEach(b=>b.checked=false);update();};
    boxes().forEach(box=>box.onchange=update);
    form.onsubmit=async event=>{event.preventDefault();const submit=event.submitter;submit.disabled=true;
      try{
        const selected=boxes().filter(b=>b.checked),eligible=new Map((t.payment_reviews||[]).filter(r=>r.decision!=='production_purchase'&&r.exception_type!=='cheque_return_unresolved').map(r=>[r.fingerprint,r]));
        if(!selected.length)throw Error('Select at least one confirmed production/purchase payment.');
        if(!event.target.elements.confirmed.checked)throw Error('Confirm the entire purpose of all selected vouchers.');
        const items=selected.map(b=>{const r=eligible.get(b.dataset.paymentSelect);if(!r)throw Error('Review list changed; reload it.');return {voucher_guid:r.voucher_guid,fingerprint:r.fingerprint};});
        const result=await api('/api/tally/payment-review-batch',{month:t.month||tallyMonth,items,decision:'production_purchase',note:event.target.elements.note.value});
        toast(result.message);await refresh();
      }catch(error){event.target.querySelector('.error').textContent=error.message;}finally{submit.disabled=false;}
    };
  }
  document.querySelectorAll('[data-payment-review]').forEach(button=>button.onclick=()=>{
    const r=(t.payment_reviews||[]).find(x=>x.fingerprint===button.dataset.paymentReview);if(!r)return;
    if(r.exception_type==='cheque_return_unresolved'){toast('The original receipt needs reconciliation; this cheque return is not production expenditure.');return;}
    const withdrawing=r.decision==='production_purchase';
    modal(withdrawing?'Withdraw payment classification':'Review this payment',`<p>${esc(r.voucher.date)} · Payment ${esc(r.voucher.number)}</p><form id="payment-purpose-form"><p>${withdrawing?'This will require another review before the next financial snapshot can be accepted.':'Exclude this entire voucher from collections as seed purchase / production expenditure. This creates no party-wide or group-wide exclusion.'}</p><div class="field"><input type="hidden" name="note" value=""></div>${withdrawing?'':'<p><label><input type="checkbox" name="confirmed" required> I checked the ledger lines and confirm this entire voucher is seed purchase / production expenditure.</label></p>'}<p class="error"></p><button class="btn primary">${withdrawing?'Record withdrawal':'Record production/purchase purpose'}</button></form>`);
    $('#payment-purpose-form').onsubmit=async event=>{event.preventDefault();const submit=event.submitter;submit.disabled=true;
      try{if(!withdrawing&&!event.target.elements.confirmed.checked)throw Error('Confirm the entire voucher purpose.');
        const result=await api('/api/tally/payment-review',{month:t.month||tallyMonth,voucher_guid:r.voucher_guid,fingerprint:r.fingerprint,decision:withdrawing?'withdraw':'production_purchase',note:event.target.elements.note.value});
        $('#modal').close();toast(result.message);await refresh();
      }catch(error){event.target.querySelector('.error').textContent=error.message;}finally{submit.disabled=false;}
    };
  });
}

function tallyDirectory(t,admin,fm,action,showAccess=true){
  const nodes=t.hierarchy?.nodes||[],byId=new Map(nodes.map(n=>[n.id,n])),byName=new Map(nodes.map(n=>[n.name,n]));
  const kids=new Map();for(const n of nodes){if(!kids.has(n.parent))kids.set(n.parent,[]);kids.get(n.parent).push(n);}
  const roots=visibleBranchRoots(t),rootIds=new Set(roots.map(n=>n.id));
  let selected=roots.length===1?roots[0].id:null,limit=100;
  function path(name){const names=[],seen=new Set();let n=byName.get(name);while(n&&!seen.has(n.id)){seen.add(n.id);names.unshift(n.name);if(rootIds.has(n.id))break;n=byId.get(n.parent);}return names.length?names.join(' / '):name;}
  const received=new Map();for(const r of (t.entries||[])){if(['receipt','reversal'].includes(r.category))received.set(r.ledger_guid,(received.get(r.ledger_guid)||0)+r.amount);}
  const permissions=t.group_access||{},grantable=new Set(permissions.group_ids||[]);
  function branch(n){return `<details ${rootIds.has(n.id)?'open':''}><summary><button class="link-btn tally-group" data-tally-group="${esc(n.id)}">${esc(n.name)}</button>${showAccess&&permissions.can_grant&&grantable.has(n.id)?` <button class="btn" data-grant-group="${esc(n.id)}">Assign group</button>`:''}<span class="minor">${S?.user?.role==='admin'?n.count+' dealers · Debit '+fm(n.debit)+' · Credit '+fm(n.credit)+' · Net collections '+((t.daily_through||t.receipt_period)?fm(n.receipts||0):'Not synced'):n.count+' dealers'}</span></summary><div class="tally-children">${(kids.get(n.id)||[]).map(branch).join('')}</div></details>`;}
  $('#tally-directory').innerHTML=`<div class="toolbar"><input id="tally-party-search" class="search" aria-label="Search exported dealer or group path" placeholder="Search dealer or group path…"><label><input type="checkbox" id="tally-show-removed"> Include removed dealers</label></div>${page==='dealers'?invoiceDirectoryFreshness(t)+invoiceAgeingControls(t):''}<div class="tally-directory-layout"><aside class="tally-tree" aria-label="Tally group hierarchy">${nodes.length?roots.map(branch).join(''):`<p>${esc(t.hierarchy_message||(t.hierarchy?'No active dealers in your authorised view. ${esc(collectionCoverage(t))}':'Ask the administrator to sync dealer balances to load the verified group hierarchy.'))}</p>`}</aside><div class="tally-group-results"><p id="tally-group-summary" role="status"></p><div id="tally-party-table"></div></div></div>${showAccess?`<section class="group-access-panel"><h3>Group viewing access</h3><p class="detail-text">${permissions.managed?'Your company data view follows granted groups. Dealer ownership does not add access.':'Existing party ownership applies until group access is assigned to a user.'} Assigning a group includes its current and future subgroups and parties. Managers delegate only inside their permitted branches.</p>${table(['User','Group','Access','Action'],(permissions.grants||[]).map(g=>`<tr><td>${esc(g.user_name)}</td><td>${esc(g.group_name)}</td><td>${g.effective?'Active':'Suspended / outside authority'}</td><td>${g.can_revoke?`<button class="btn" data-revoke-grant="${g.id}">Revoke access</button>`:''}</td></tr>`))}</section>`:''}`;
  const invoiceAge=page==='dealers'?bindInvoiceAgeing(t,draw):null;
  function inBranch(l){if(!selected||byId.get(selected)?.parent===null)return true;let n=byName.get(l.parent),seen=new Set();while(n&&!seen.has(n.id)){if(n.id===selected)return true;seen.add(n.id);n=byId.get(n.parent);}return false;}
  function draw(){
    const query=($('#tally-party-search').value||'').trim().toLocaleLowerCase(),removed=$('#tally-show-removed').checked;
    const rows=t.dealers.filter(l=>(l.active||removed)&&(!invoiceAge||invoiceAge.match(l))&&inBranch(l)&&(!query||(l.name+' '+path(l.parent||'')).toLocaleLowerCase().includes(query))).sort((a,b)=>a.name.localeCompare(b.name));
    const chosen=byId.get(selected);
    $('#tally-group-summary').textContent=(chosen?path(chosen.name):'All exported dealers')+' · '+Math.min(limit,rows.length)+' of '+rows.length+' shown'+(chosen?' · '+chosen.direct_count+' active dealers directly in this group':'');
    document.querySelectorAll('[data-tally-group]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.tallyGroup===selected)));
    $('#tally-party-table').innerHTML=table(['Dealer / Tally group path','Status','Debit','Credit','Net collections',...(invoiceAge?invoiceAge.headers():[]),'App owner'],rows.slice(0,limit).map(l=>`<tr><td>${esc(l.name)}<span class="minor">${esc(path(l.parent||''))}</span>${S?.user?.role==='admin'?'<small>'+esc(l.guid)+'</small>':''}</td><td>${l.active?'Active':'Removed / no longer exported'}</td><td class="num">${fm(Math.max(0,l.balance))}</td><td class="num">${fm(Math.max(0,-l.balance))}</td><td class="num">${(t.daily_through||t.receipt_period)?fm(t.party_collections?.[l.guid]?.net_collections??received.get(l.guid)??0):'Not synced'}${t.party_collections?.[l.guid]?`<span class="minor">Gross ${fm(t.party_collections[l.guid].gross_receipts)} · Returned ${fm(t.party_collections[l.guid].returned_amount)}</span>`:''}</td>${invoiceAge?invoiceAge.cells(l):''}<td>${admin?`<select aria-label="Owner for ${esc(l.name)}" data-live-owner="${esc(l.guid)}"><option value="">Unassigned</option>${(t.assignable_users||[]).map(u=>`<option value="${u.id}" ${u.id===l.salesperson_id?'selected':''}>${esc(u.name)}</option>`).join('')}</select>`:(l.salesperson_id?'Assigned':'Unassigned')}</td></tr>`))+(rows.length>limit?'<button class="btn" id="tally-more">Show next 100 dealers</button>':'');
    if($('#tally-more'))$('#tally-more').onclick=()=>{limit+=100;draw();};
    invoiceAge?.bind();
    if(admin)document.querySelectorAll('[data-live-owner]').forEach(el=>el.onchange=()=>action('/api/tally/assign',{ledger_guid:el.dataset.liveOwner,salesperson_id:el.value?Number(el.value):null},el));
  }
  document.querySelectorAll('[data-tally-group]').forEach(b=>b.onclick=()=>{selected=b.dataset.tallyGroup;limit=100;draw();});
  document.querySelectorAll('[data-grant-group]').forEach(b=>b.onclick=()=>{
    const group=byId.get(b.dataset.grantGroup);if(!group)return;
    modal('Assign entire group',`<p>${esc(path(group.name))}</p><p class="detail-text">The selected user will see all parties and subgroups in this branch, including future additions. Their company data access will follow group grants instead of party ownership. Existing owner records remain saved.</p>${(permissions.users||[]).length?'':'<p>Ask the administrator to create an active salesperson under your team before delegating access.</p>'}<form id="group-grant-form"><div class="field"><label>User<select name="user_id" required><option value="">Choose user</option>${(permissions.users||[]).map(u=>`<option value="${u.id}">${esc(u.name)} · ${esc(roleName(u.role))}</option>`).join('')}</select></label></div><p class="error"></p><button class="btn primary" ${(permissions.users||[]).length?'':'disabled'}>Assign entire group</button></form>`);
    $('#group-grant-form').onsubmit=async e=>{e.preventDefault();const button=e.submitter;button.disabled=true;try{const r=await api('/api/tally/group-access',{group_id:group.id,user_id:Number(e.target.elements.user_id.value)});$('#modal').close();toast(r.message);await (page==='access'?directoryView(true):tallyView());}catch(err){e.target.querySelector('.error').textContent=err.message;}finally{button.disabled=false;}};
  });
  document.querySelectorAll('[data-revoke-grant]').forEach(b=>b.onclick=()=>action('/api/tally/group-revoke',{grant_id:Number(b.dataset.revokeGrant)},b));
  $('#tally-party-search').oninput=()=>{limit=100;draw();};$('#tally-show-removed').onchange=()=>{limit=100;draw();};draw();
}

let workspaceRequest=0;
async function directoryView(allocation=false){
  const current=allocation?'access':'dealers',request=++workspaceRequest;
  if(allocation&&!['admin','manager'].includes(S.user.role))return;
  $('#page').innerHTML=heading(allocation?'Access & assignments':'Dealer directory',allocation?'Allocate State, region or HQ branches to your team. Existing and future dealers follow the saved group grants.':'Search saved dealers and their State/HQ branches.',`<label>Collection month <input type="month" id="directory-month" value="${esc(tallyMonth)}"></label>`)+
    `<div class="notice admin-prose">This screen uses the latest saved dealer directory. Only the administrator syncs Tally. ${allocation?'Group allocation controls viewing access; individual owner assignment is maintained separately.':'Collections, balances and visibility follow saved data and current permissions.'}</div><div id="directory-content">Loading saved directory…</div>`;
  $('#directory-month').onchange=e=>{tallyMonth=e.target.value;directoryView(allocation);};
  try{
    const t=await api('/api/tally?month='+encodeURIComponent(tallyMonth)+'&view=summary');
    if(page!==current||request!==workspaceRequest||!S)return;
    $('#directory-content').innerHTML=panel(allocation?'State / HQ allocation':'Saved dealer groups',`${t.dealers.filter(d=>d.active).length} active dealers in your authorised view. ${esc(collectionCoverage(t))}`, '<div id="tally-directory" class="panel-body"></div>');
    const action=async(path,body,button)=>{if(button)button.disabled=true;try{const r=await api(path,body);toast(r.message);if(page===current)await directoryView(allocation);}catch(e){toast(e.message);}finally{if(button)button.disabled=false;}};
    tallyDirectory(t,allocation&&S.user.role==='admin',money,action,allocation);
  }catch(e){if(page===current&&request===workspaceRequest)$('#directory-content').innerHTML=empty(esc(e.message));}
}
function dashboardSeasonAchievement(x,saved){
  if(!saved||x.status==='not_synced'||x.status==='partial_scope'||!(Number(x.target)>0))return '—';
  if(x.status==='ready'&&x.achievement!==null&&x.achievement!==undefined)return esc(new Intl.NumberFormat('en-IN',{maximumFractionDigits:6}).format(Number(x.achievement)))+'%';
  if(x.status==='review')return esc(new Intl.NumberFormat('en-IN',{maximumFractionDigits:6}).format(Number(x.net)*100/Number(x.target)))+'%<span class="minor season-result-note">Provisional · stock review pending</span>';
  return '—';
}
async function companyOverview(){
  const request=++workspaceRequest,selected=tallyMonth;
  $('#page').innerHTML=heading(monthLabel(selected)+' collection','Collections, seasonal product sales and field activities from saved company records.',`<label>Collection / activity month <input type="month" id="dashboard-month" value="${esc(selected)}"></label>`)+
    '<div class="toolbar"><button class="btn" id="dashboard-refresh">Refresh saved results</button></div><div id="dashboard-collections">Loading collections…</div><div id="dashboard-sales">Loading seasonal sales…</div><div id="dashboard-field">Loading field activities…</div>';
  $('#dashboard-month').onchange=e=>{tallyMonth=e.target.value;companyOverview();};$('#dashboard-refresh').onclick=companyOverview;
  const current=()=>S&&page==='overview'&&request===workspaceRequest;
  async function section(id,title,url,draw){try{const r=await api(url);if(current())$('#'+id).innerHTML=draw(r);}catch(e){if(current())$('#'+id).innerHTML=panel(title,'Saved results unavailable',empty(esc(e.message)));}}
  await Promise.all([
    section('dashboard-collections','Collections','/api/tally?month='+encodeURIComponent(selected)+'&view=dashboard',t=>{
      const syncLine=document.createElement('small');syncLine.textContent='Last sync · '+sync58(t);$('#page').prepend(syncLine);
      let summary=t.dashboard;
      if(!summary){const active=t.dealers.filter(d=>d.active),targets=t.collection_targets||{},parties=t.party_collections||{},planned=active.filter(d=>targets[d.guid]>0);
        summary={...collectionSplit(active,parties),gross:active.reduce((n,d)=>n+(parties[d.guid]?.gross_receipts||0),0),returns:active.reduce((n,d)=>n+(parties[d.guid]?.returned_amount||0),0),target:planned.reduce((n,d)=>n+targets[d.guid],0),actual:active.reduce((n,d)=>n+(parties[d.guid]?.net_collections||0),0)};
      }
      const {target,actual}=summary;
      return panel('Monthly collections',esc(selected)+' · '+(t.planning?.state==='closed'?'Closed month · frozen results':'Current saved results'),`<div class="panel-body"><p class="status-line">${t.planning?.state==='closed'?'Closed month':t.achievement_ready?esc(collectionCoverage(t)):'Collections pending review'}</p><p class="admin-prose">${t.collection_source?'Source saved '+esc(t.collection_source.synced_at||''):'No saved collection source for this month.'}</p><div class="stats">${stat('Approved target',money(target),'Fresh target + approved carry-forward')}${stat('Gross receipts',t.collection_source&&summary.gross!=null?money(summary.gross):'-','Before returns')}${stat('Cheque returns',t.collection_source&&summary.returns!=null?money(summary.returns):'-','Deducted once')}${stat('Net collections',t.collection_source?money(actual):'Awaiting sync',t.achievement_ready?collectionCoverage(t):'Provisional / awaiting full-month review')}${stat('Overall achievement',recoveryRate(actual,target,t.achievement_ready),'All net collections')}${splitStats(summary,target,t.achievement_ready)}</div><button class="btn" data-dashboard-open="collections">Open collections</button></div>`)+(typeof b2bSummary==='function'?b2bSummary(t):'');
    }),
    section('dashboard-sales','Seasonal sales','/api/seasonal'+(typeof seasonStart!=='undefined'&&seasonStart&&seasonEnd?'?'+new URLSearchParams({start:seasonStart,end:seasonEnd})+'&':'?')+'view=dashboard',r=>panel('Seasonal product sales',esc(r.start)+' to '+esc(r.end)+' · packets only',`<div class="panel-body">${S.user.role==='admin'?'<p>'+esc(r.message)+'</p>':''}<p>${r.source_id?'Inventory coverage '+esc(r.coverage_from||r.start)+' to '+esc(r.coverage_to||r.end):'Awaiting inventory sync for this timeline.'} Choose another timeline in Seasonal sales.</p>${table(['HQ / product','Target packets','Net sold packets','Achievement','Status'],r.rows.slice(0,50).map(x=>`<tr><td>${esc(r.hqs.find(h=>h.id===x.hq)?.name||'HQ')} / ${esc(x.product_name)}</td><td>${esc(x.target??'—')}</td><td>${r.source_id?esc(x.net):'—'}</td><td>${dashboardSeasonAchievement(x,Boolean(r.source_id))}</td><td>${esc({ready:'Ready',not_synced:'Awaiting inventory sync',review:'Needs review',partial_scope:'Partial HQ access'}[x.status]||x.status)}</td></tr>`))}${r.rows.length>50?'<p>Showing 50 of '+r.rows.length+' HQ / product rows. Open Seasonal sales for the full view.</p>':''}<button class="btn" data-dashboard-open="sales">Open seasonal sales</button></div>`)),
    section('dashboard-field','Field activities','/api/field-activities?month='+encodeURIComponent(selected)+'&view=dashboard',r=>panel('Field activities',esc(selected)+' · approved events only',`<div class="panel-body"><div class="stats">${stat('Planned activities',qty(r.summary.target),'Targets remain separate by person, HQ and type')}${stat('Approved events',qty(r.summary.approved),'Attendance does not multiply completion')}${stat('Awaiting review',qty(r.summary.submitted),'Farmer submissions count in Performance')}</div><button class="btn" data-dashboard-open="meetings">Open field activities</button></div>`))
  ]);
  if(current())document.querySelectorAll('[data-dashboard-open]').forEach(b=>b.onclick=()=>{page=b.dataset.dashboardOpen;if(page==='meetings')fieldMonth=selected;render();});
}

function visibleBranchRoots(t){
  const nodes=t.hierarchy?.nodes||[],byId=new Map(nodes.map(n=>[n.id,n])),kids=n=>nodes.filter(c=>c.parent===n.id);
  const top=nodes.filter(n=>!byId.has(n.parent));
  if(!S||['admin','accounts'].includes(S.user.role))return top;
  const direct=new Set((t.dealers||[]).filter(d=>d.active).map(d=>d.parent));
  const grants=(t.group_access?.grants||[]).filter(g=>g.effective&&g.user_id===S.user.id).map(g=>byId.get(g.group_id)).filter(Boolean);
  if(grants.length){const ids=new Set(grants.map(g=>g.id));return grants.filter(g=>{let p=byId.get(g.parent),seen=new Set();while(p&&!seen.has(p.id)){if(ids.has(p.id))return false;seen.add(p.id);p=byId.get(p.parent);}return true;});}
  // Legacy owner-scoped views: strip only a common chain with no direct visible parties.
  return top.map(root=>{let n=root,seen=new Set();while(!seen.has(n.id)){seen.add(n.id);const children=kids(n);if(direct.has(n.name)||children.length!==1)break;n=children[0];}return n;});
}
function visibleBranchNodes(t){
  const nodes=t.hierarchy?.nodes||[],visible=new Set();function add(n){if(visible.has(n.id))return;visible.add(n.id);nodes.filter(c=>c.parent===n.id).forEach(add);}visibleBranchRoots(t).forEach(add);return visible;
}
function scheduleDates(t,guid){
  const s=t.collection_schedules?.[guid];if(!s)return '';
  return (s.aligned?s.approved.map(x=>`<span class="minor">${esc(x.date)} · ${money(x.amount)}</span>`).join(''):'<span class="minor">Dates need revision</span>')+(s.status==='submitted'?'<span class="pill warn">Change awaiting approval</span>':'');
}
function openDatedTarget(t,d,reload){
  const s=t.collection_schedules?.[d.guid],target=t.target_details?.[d.guid],month=t.month||tallyMonth;
  if(s?.status==='submitted')return toast('A change is awaiting approval. Withdraw it before editing.');
  let entries=(s?.approved?.length?s.approved:[{date:'',amount:t.collection_fresh_targets?.[d.guid]??target?.target??0}]).map(x=>({...x}));
  if(![currentMonth(),p4Next(currentMonth())].includes(month))return toast('Select this month or next month.');
  modal('Collection target · '+esc(d.name),`<form id="dated-target-form"><div id="dated-target-lines"></div><button class="btn" type="button" id="dated-target-add">Add collection date</button>${(t.collection_carried_targets?.[d.guid]||0)>0?'<label><input type="checkbox" name="fresh_only" required> Additional to the carried target</label>':''}<p>${S.user.role==='salesperson'?(target||!t.planning?.initial_window?'Changes take effect immediately.':'First target is active immediately.'):''}</p><p class="error"></p><button class="btn primary">Save target</button></form>`);
  const form=$('#dated-target-form');
  const read=()=>Array.from(form.querySelectorAll('[data-schedule-row]')).map(el=>({date:el.querySelector('[data-schedule-date]').value,amount:signedPaise(el.querySelector('[data-schedule-amount]').value.trim())}));
  function draw(){
    $('#dated-target-lines').innerHTML=entries.map((x,i)=>`<div class="schedule-row" data-schedule-row><label>Collection date<input data-schedule-date type="date" min="${month}-01" max="${lastDay(p4Next(currentMonth()))}" value="${esc(x.date)}" required></label><label>Amount (₹)<input data-schedule-amount inputmode="decimal" value="${(x.amount/100).toFixed(2)}" required></label><button type="button" class="btn" data-schedule-remove="${i}">Remove</button></div>`).join('');
    form.querySelectorAll('[data-schedule-remove]').forEach(b=>b.onclick=()=>{try{entries=read();entries.splice(Number(b.dataset.scheduleRemove),1);draw();}catch(e){form.querySelector('.error').textContent=e.message;}});
  }
  draw();$('#dated-target-add').onclick=()=>{try{entries=read();entries.push({date:'',amount:0});draw();}catch(e){form.querySelector('.error').textContent=e.message;}};
  form.onsubmit=async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;try{const out=await Pending.save('/api/tally/collection-plan',{operation:'schedule-save',month,ledger_guid:d.guid,revision:s?.revision||0,target_revision:target?.revision||0,lines:read(),fresh_only_confirmed:!!form.elements.fresh_only?.checked},d.name);$('#modal').close();toast(out.message);if(!out.pending)await reload();}catch(err){form.querySelector('.error').textContent=err.message;}finally{b.disabled=false;}};
}
function bindScheduleReview(t,reload){
  const pending=Object.values(t.collection_schedules||{}).filter(s=>s.status==='submitted'),manager=['admin','manager'].includes(S.user.role),closed=t.planning?.state==='closed';
  const box=$('#collection-schedule-review');if(!box)return;
  box.innerHTML=pending.length?panel('Target changes','',table(['Dealer','Proposed dates / amounts','Total','Action'],pending.map((s,i)=>`<tr><td>${esc(t.dealers.find(d=>d.guid===s.ledger_guid)?.name||'Dealer')}</td><td>${s.proposed.map(x=>esc(x.date)+' · '+money(x.amount)).join('<br>')}</td><td>${money(s.proposed.reduce((n,x)=>n+x.amount,0))}</td><td>${!closed?(manager&& (S.user.role==='admin'||s.reviewer_id===S.user.id)?`<button class="btn primary" data-schedule-action="approve" data-schedule-index="${i}">Approve</button><button class="btn" data-schedule-action="reject" data-schedule-index="${i}">Reject</button>`:s.actor===S.user.id?`<button class="btn" data-schedule-action="withdraw" data-schedule-index="${i}">Withdraw change</button>`:'Awaiting State Head'):''}</td></tr>`))):'';
  document.querySelectorAll('[data-schedule-action]').forEach(b=>b.onclick=async()=>{const s=pending[Number(b.dataset.scheduleIndex)];b.disabled=true;try{const out=await api('/api/tally/collection-plan',{operation:'schedule-'+b.dataset.scheduleAction,month:t.month||tallyMonth,ledger_guid:s.ledger_guid,revision:s.revision,target_revision:t.target_details?.[s.ledger_guid]?.revision||0});toast(out.message);await reload();}catch(e){toast(e.message);b.disabled=false;}});
}

function historicSchedule(raw){
  try{const r=JSON.parse(raw);if(!r)return '—';let lines=r.status==='submitted'?r.proposed:r.approved;if(typeof lines==='string')lines=JSON.parse(lines);return Array.isArray(lines)?lines.map(x=>esc(x.date)+' · '+money(x.amount)).join('<br>')||'No dated target':'—';}catch{return '—';}
}
function mountBell(){
  const bar=$('.topbar'), button=document.createElement('button'), panel=document.createElement('dialog');
  button.className='btn bell54';button.title='Transaction notifications';
  button.textContent='🔔';button.setAttribute('aria-label','Transaction notifications');
  panel.className='inbox54';bar.append(button,panel);Pending.mount(bar);
  let tab=0,before=0,seq=0,items=[];
  async function refresh(open=false){
    if(!button.isConnected||!S?.user)return;
    const token=++seq;
    try{
      const data=await api('/api/inbox?alerts='+tab+'&before='+(before||''));
      if(token!==seq||!button.isConnected)return;
      button.innerHTML='<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="'+icons58.alerts+'"></path></svg> '+Number(data.count);
      button.setAttribute('aria-label',data.count+' unread notifications');
      if(!open&&!panel.open)return;
      items=data.items;
      panel.innerHTML='<div class="bellhead"><strong>Notifications</strong><button class="btn" data-close>Close</button></div>'+
        '<div class="bellnav"><button class="btn" aria-pressed="'+(!tab)+'" data-tab="0">Transactions</button>'+
        '<button class="btn" data-reminders>Reminders</button><button class="btn" data-allread>Mark all as read</button>'+
        (data.management?'<button class="btn" aria-pressed="'+!!tab+'" data-tab="1">Accounting Alert Centre</button>':'')+'</div>'+
        (data.items.map(x=>'<article data-event="'+x.id+'" tabindex="0" class="'+(x.seen?'seen':'new')+'"><small>Sync '+x.job+(x.alert?' · Check '+x.alert:'')+'</small><h3>'+esc(x.title)+'</h3><p>'+esc(x.body)+'</p>'+
          (x.alert?'<label><input type="checkbox" data-solve="'+x.id+'"> Issue Solved</label>':x.seen?'Read':'<button class="btn" data-read="'+x.id+'">Mark as read</button>')+'</article>').join('')||'<p>No entries to show.</p>')+
        (before?'<button class="btn" data-page54="0">Newest</button>':'')+
        (data.more?'<button class="btn" data-page54="'+data.items.at(-1).id+'">Older</button>':'');
      if(open&&!panel.open)panel.showModal();
    }catch(e){if(open)toast(e.message);}
  }
  button.onclick=()=>{before=0;tab=button.dataset.alerts==='yes'?1:0;delete button.dataset.alerts;refresh(true)};
  panel.onkeydown=e=>{if(e.key==='Enter'&&e.target.dataset.event)e.target.click()};
  panel.onclick=async e=>{
    const record=e.target.closest('article[data-event]');
    if(record&&!e.target.closest('button,label,input')){
      const item=items.find(x=>String(x.id)===record.dataset.event);
      if(!item||item.alert)return;
      panel.close();
      modal(esc(item.title),'<p>'+esc(item.body)+'</p><small>Saved transaction · Sync '+esc(item.job)+'</small>');
      if(!item.seen)try{await api('/api/inbox',{id:item.id});refresh()}catch(err){toast(err.message)}
      return;
    }
    const d=e.target.dataset;
    if(d.close!==undefined)return panel.close();
    if(d.reminders!==undefined){panel.close();officer=branch58=q58=filter58='';tab58='Follow-ups';go58('collections');return}
    if(d.allread!==undefined){
      e.target.disabled=true;
      try{await api('/api/inbox',{markAll:true})}catch(err){toast(err.message)}
      return refresh()
    }
    if(d.tab!==undefined){tab=+d.tab;before=0;panel.scrollTop=0;}
    else if(d.page54!==undefined){before=+d.page54;panel.scrollTop=0;}
    else if(d.solve){
      e.target.disabled=true;
      try{await api('/api/inbox',{id:+d.solve,solved:true});}
      catch(err){e.target.checked=false;e.target.disabled=false;toast(err.message);return;}
    }
    else if(d.read){try{await api('/api/inbox',{id:+d.read});}catch(err){toast(err.message);return;}}
    else return;
    refresh();
  };
  button.poll=()=>refresh();
  refresh();
}
setInterval(()=>{if(navigator.onLine!==false && !document.hidden)document.querySelector('.bell54')?.poll()},60000);
if('serviceWorker' in navigator && globalThis.isSecureContext){
 navigator.serviceWorker.register('/sw.js').then(()=>navigator.serviceWorker.ready).then(reg=>{
   const clean=()=>reg.active?.postMessage('clean');
   clean();setInterval(clean,86400000);
 }).catch(()=>console.warn('Offline shell unavailable.'));
}
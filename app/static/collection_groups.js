/* Presentation model: totals use authorised members, zero filtering hides rows only. */
const collectionOpenGroups=new Map(),collectionGroupLimits=new Map();
function collectionOrder(rows,balance,priority=()=>0){return [...rows].sort((a,b)=>Number(priority(b)>0)-Number(priority(a)>0)||balance(b)-balance(a)||String(a.name).localeCompare(String(b.name))||String(a.guid).localeCompare(String(b.guid)));}
function collectionBuildTree(t,members,balance,isActive=()=>true,priority=()=>0){
  const byId=new Map(),byName=new Map();
  for(const n of t.hierarchy?.nodes||[]){const node={id:n.id,name:n.name,parent:n.parent,children:[],direct:[],members:[]};byId.set(n.id,node);byName.set(n.name,node);}
  const roots=[...byId.values()].filter(n=>!byId.has(n.parent));let root=roots.length===1?roots[0]:{id:'collection-root',name:'All authorised groups',parent:null,children:[],direct:[],members:[]};
  if(roots.length!==1){byId.set(root.id,root);for(const n of roots)n.parent=root.id;}
  for(const n of byId.values())if(n!==root&&byId.has(n.parent))byId.get(n.parent).children.push(n);
  for(const d of members){let n=byName.get(d.parent);if(!n){n={id:'parent:'+String(d.parent||''),name:d.parent||'Ungrouped',parent:root.id,children:[],direct:[],members:[]};byName.set(d.parent,n);byId.set(n.id,n);root.children.push(n);}n.direct.push(d);}
  const seen=new Set();
  function collect(n){if(seen.has(n.id))return [];seen.add(n.id);n.members=[...n.direct];for(const c of n.children)n.members.push(...collect(c));n.children=n.children.filter(c=>c.hasActivity);n.outstanding=n.members.reduce((sum,d)=>sum+(isActive(d)?Math.max(0,balance(d)):0),0);n.direct=collectionOrder(n.direct.filter(d=>isActive(d)&&balance(d)!==0),balance,priority);n.hasActivity=!!n.direct.length||!!n.children.length||n.members.some(d=>(t.collection_targets?.[d.guid]||0)!==0||(t.party_collections?.[d.guid]?.net_collections||0)!==0);n.oldPriority=n.members.some(d=>isActive(d)&&priority(d)>0);n.children.sort((a,b)=>Number(b.oldPriority)-Number(a.oldPriority)||b.outstanding-a.outstanding||a.name.localeCompare(b.name));return n.members;}
  collect(root);return root;
}
function collectionGroupMarkup(root,t,headers,renderRows,balance,scope,expand=false,isActive=()=>true){
  const targets=t.collection_targets||{},parties=t.party_collections||{};
  function branch(n,isRoot=false){
    const key=scope+'|'+n.id;if(expand)collectionOpenGroups.set(key,true);const open=collectionOpenGroups.has(key)?collectionOpenGroups.get(key):isRoot;
    const goal=n.members.reduce((s,d)=>s+(targets[d.guid]||0),0),net=n.members.reduce((s,d)=>s+(parties[d.guid]?.net_collections||0),0),plannedNet=n.members.reduce((s,d)=>s+((targets[d.guid]||0)>0?(parties[d.guid]?.net_collections||0):0),0),zero=n.members.filter(d=>isActive(d)&&balance(d)===0).length,inactive=n.members.filter(d=>!isActive(d)).length;
    const figures=`Outstanding ${money(n.outstanding)} · Target ${money(goal)} · Net collection ${money(net)} · Achievement ${recoveryRate(net,goal,t.achievement_ready)} · Unplanned ${money(collectionSplit(n.members,parties).unplanned)}`;
    let body='';
    if(open){const limit=collectionGroupLimits.get(key)||100;body=n.children.map(c=>branch(c)).join('');if(n.direct.length)body+=table(headers,renderRows(n.direct.slice(0,limit)))+(n.direct.length>limit?`<button class="btn" data-more-collection-group="${esc(key)}">Show next 100 of ${n.direct.length} parties</button>`:'');else if(!n.children.length)body+='<p class="detail-text">No active nonzero-balance parties. Monthly totals retain the historical target scope.</p>';}
    return `<details class="collection-group" data-collection-group="${esc(key)}" data-group-default="${isRoot?'open':'closed'}" ${open?'open':''}><summary><strong>${esc(n.name)}</strong><span class="minor">${esc(figures)}</span><span class="minor">${n.members.length-zero-inactive} nonzero parties${zero?' · '+zero+' zero-balance parties hidden':''}${inactive?' · '+inactive+' inactive historical parties':''}</span></summary><div class="collection-group-body">${body}</div></details>`;
  }
  return branch(root,true);
}

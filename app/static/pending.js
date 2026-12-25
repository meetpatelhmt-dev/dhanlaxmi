'use strict';
// Only a successful application response or explicit discard removes a draft.
const Pending=(()=>{
 const dbName='dhanlaxmi-pending-v1', cap=65000000;
 let database,button;
 const active=new Set();
 const bytes=new TextEncoder();
 const hex=b=>Array.from(new Uint8Array(b),v=>v.toString(16).padStart(2,'0')).join('');
 const hash=async b=>hex(await crypto.subtle.digest('SHA-256',b));
 async function identity(user){
   const raw=Uint8Array.from(user.draftKey.match(/../g),v=>parseInt(v,16));
   return {prefix:await hash(raw),key:await crypto.subtle.importKey('raw',raw,'AES-GCM',false,['encrypt','decrypt'])};
 }
 function open(){
   if(database)return Promise.resolve(database);
   return new Promise((ok,no)=>{
     const req=indexedDB.open(dbName,1);
     req.onupgradeneeded=()=>req.result.createObjectStore('items',{keyPath:'id'});
     req.onsuccess=()=>{database=req.result;database.onversionchange=()=>{database.close();database=null};ok(database)};
     req.onerror=()=>no(req.error);
   });
 }
 async function transact(mode,action){
   const db=await open();
   return new Promise((ok,no)=>{
     const tx=db.transaction('items',mode),store=tx.objectStore('items');
     let result;
     tx.oncomplete=()=>ok(result);
     tx.onabort=()=>no(tx.error||Error('Pending storage full or item already queued.'));
     action(store,v=>{result=v},tx);
   });
 }
 const keys=prefix=>transact('readonly',(s,set)=>{const q=s.getAllKeys(IDBKeyRange.bound(prefix,prefix+'~'));q.onsuccess=()=>set(q.result)});
 async function read(id,key){
   const row=await transact('readonly',(s,set)=>{const q=s.get(id);q.onsuccess=()=>set(q.result)});
   const raw=await crypto.subtle.decrypt({name:'AES-GCM',iv:row.iv,additionalData:bytes.encode(id)},key,row.data);
   return JSON.parse(new TextDecoder().decode(raw));
 }
 async function put(user,path,body,label){
   const {key,prefix}=await identity(user);
   const target=body.operation==='schedule-save';
   const unique=target?[body.month,body.ledger_guid]:[body.token];
   const id=prefix+await hash(bytes.encode(JSON.stringify(unique)));
   const iv=crypto.getRandomValues(new Uint8Array(12));
   const payload=bytes.encode(JSON.stringify({path,body,label}));
   const data=await crypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:bytes.encode(id)},key,payload);
   const usage=await navigator.storage?.estimate?.();
   if(usage && usage.usage+data.byteLength>150000000)throw Error('Device storage limit reached. Submit pending items first.');
   await transact('readwrite',(s,set,tx)=>{
     let total=data.byteLength+512,count=0;
     const cursor=s.openCursor();
     cursor.onsuccess=()=>{
       const c=cursor.result;
       if(!c){s.add({id,iv,data});return}
       total+=c.value.data.byteLength+512;
       if(total>cap||++count>=150||c.key===id){tx.abort();return}
       c.continue();
     };
   });
   return id;
 }
 const remove=id=>transact('readwrite',s=>s.delete(id));
 function current(user){if(!user||user!==S)throw Error('Session changed. Reopen Pending.')}
 async function refresh(){
   const user=S,el=button;
   if(!el||!user?.draftKey)return;
   try{
     const ids=await keys((await identity(user)).prefix);
     if(user===S&&el===button)el.textContent='Pending ('+ids.length+')';
   }catch{if(el===button)el.textContent='Storage unavailable'}
 }
 async function send(user,id,path,body){
   current(user);
   if(active.has(id))throw Error('Already sending.');
   active.add(id);
   try{
     const result=await api(path,body);
     await remove(id);
     return result;
   }finally{active.delete(id);refresh()}
 }
 async function save(path,body,label){
   const user=S;
   if(!globalThis.isSecureContext||!user?.draftKey||!globalThis.indexedDB){
     if(!navigator.onLine)throw Error('Offline saving unavailable. Keep this form open.');
     return api(path,body);
   }
   let id;
   try{id=await put(user,path,body,label)}
   catch(e){throw Error('Nothing sent. Check Pending for a previous draft or free device storage. Keep this form open.')}
   current(user);
   if(navigator.onLine!==false){
     try{return await send(user,id,path,body)}
     catch(e){
       if(e.rejected){await remove(id);refresh();throw e}
     }
   }
   refresh();
   return {pending:true,message:'Saved on this device. Check Pending before retrying.'};
 }
 async function show(){
   const user=S;
   try{
     const {key,prefix}=await identity(user),ids=await keys(prefix);
     current(user);
     modal('Pending submissions & storage','<p>Check the saved record before retrying an interrupted request.</p><div id="pending-list"></div>');
     const list=$('#pending-list');
     const estimate=await navigator.storage?.estimate?.();
     current(user);
     if(estimate)list.insertAdjacentHTML('beforebegin','<p>Estimated storage · '+(estimate.usage/1000000).toFixed(1)+' MB</p>');
     if(!ids.length)list.textContent='No pending submissions.';
     if(globalThis.caches){
       const clear=document.createElement('button');
       clear.textContent='Clear app cache';clear.className='btn primary';
       clear.onclick=async()=>{
         for(const name of await caches.keys())if(name.startsWith('dhanlaxmi-shell-'))await caches.delete(name);
         toast('Cleared downloaded interface. Pending items kept. Reconnect before reloading.');
       };
       list.after(clear);
     }
     for(const id of ids){
       const {path,body,label}=await read(id,key);
       current(user);
       if(!list.isConnected)return;
       const row=document.createElement('section');
       const target=body.operation==='schedule-save';
       const summary=target?body.lines.map(r=>r.date+' · '+money(r.amount)).join(' / '):body.date+' · '+body.kind+' · '+body.outcome;
       row.innerHTML='<strong>'+esc(label)+'</strong><p>'+esc(summary)+'</p><button class="btn primary">Retry</button> <button class="btn">Discard</button><p role="status"></p>';
       if(body.photo){const image=document.createElement('img');image.width=110;image.src=body.photo;image.alt='Pending meeting';row.prepend(image)}
       list.append(row);
       const [retry,discard]=row.querySelectorAll('button');
       async function run(drop){
         if(active.has(id)||!confirm(drop?'Discard this unsent item permanently?':'Checked the saved record? Send this item now?'))return;
         retry.disabled=discard.disabled=true;
         try{
           current(user);
           if(drop)await remove(id);
           else await send(user,id,path,body);
           row.remove();refresh();
           if(!list.children.length)list.textContent='No pending submissions.';
           toast(drop?'Discarded.':'Saved. Reopen the report to refresh.');
         }catch(e){row.querySelector('[role=status]').textContent=e.message}
         finally{retry.disabled=discard.disabled=false}
       }
       retry.onclick=()=>run(false);discard.onclick=()=>run(true);
     }
   }catch{toast('Cannot open pending items. Check storage and sign in again.')}
 }
 function mount(bar){
   if(!globalThis.isSecureContext||!S?.draftKey)return;
   button=document.createElement('button');button.className='btn pendingButton';button.textContent='Pending';button.onclick=show;
   bar.append(button);refresh();
 }
 return {mount,save};
})();

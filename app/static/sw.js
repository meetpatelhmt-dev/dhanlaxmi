'use strict';
// Cache only the immutable list of public shell files, never authenticated responses.
const prefix='dhanlaxmi-shell-', version=prefix+'60a';
const assets=['/mobile.js','/mobile.css','/app.webmanifest','/icon.png','/icon512.png','/field.png','/access.png','/','/app.js','/pending.js','/collection_groups.js','/phase4.js','/ageing.js','/seasonal.js','/field_activities.js','/b2b.js','/scorecard.js','/style.css'];
const ageLimit=7*24*60*60*1000;
async function clean(){
 for(const name of await caches.keys()){
   if(name.startsWith(prefix)&&name!==version)await caches.delete(name);
 }
 const cache=await caches.open(version);
 for(const req of await cache.keys()){
   const res=await cache.match(req);
   const date=Date.parse(res?.headers.get('Date'));
   if(!assets.includes(new URL(req.url).pathname)||!Number.isFinite(date)||Date.now()-date>ageLimit)await cache.delete(req);
 }
}
self.addEventListener('install',event=>event.waitUntil((async()=>{
 const cache=await caches.open(version);
 await cache.addAll(assets.map(path=>new Request(path,{credentials:'omit'})));
})()));
self.addEventListener('activate',event=>event.waitUntil(clean()));
self.addEventListener('message',event=>{
 if(event.data==='clean')event.waitUntil(clean());
});
self.addEventListener('fetch',event=>{
 const url=new URL(event.request.url);
 if(event.request.method!=='GET'||url.origin!==location.origin||url.search||!assets.includes(url.pathname))return;
 event.respondWith((async()=>{
   let response;
   try{response=await fetch(event.request)}
   catch(e){
     const cached=await caches.match(event.request,{cacheName:version});
     if(cached)return cached;
     throw e;
   }
   if(response.ok&&!response.redirected&&response.headers.get('Cache-Control')?.includes('public')){
     try{const cache=await caches.open(version);await cache.put(event.request,response.clone())}catch{}
   }
   return response;
 })());
});

"""Shared, bounded voucher census. Metadata only; never a financial source.

Two complete disjoint-range walks agree under unchanged company identity/counters.
Every response is committed before parsing. Party readers still reconcile
their own opening/closing and qualify this index against the independent
ledger-scoped reader before trusting it for reuse. No date-only cursor.
"""
import json
import xml.etree.ElementTree as ET
from datetime import datetime,timedelta
import ageing_export_transport as transport
from native_ageing_source import document,one
from tally_errors import ConnectorError

PROTOCOL='SC-COMPANY-AGE-INDEX-1'
# Office evidence 18-Nov: first Company control timed out without a response.
# Simulators do not qualify a native query. Keep routine live use disabled until
# an independently reviewed native source contract establishes compatibility.
# Completed pre-existing captures may still be replayed offline.
NATIVE_QUALIFIED=False
MAX_REQUESTS=100
MAX_BYTES=64*1024*1024
SCHEMA='''CREATE TABLE IF NOT EXISTS ageing_company_indexes(
 id INTEGER PRIMARY KEY,company TEXT NOT NULL,root TEXT NOT NULL,job INTEGER NOT NULL,
 actor INTEGER NOT NULL,at TEXT NOT NULL,start TEXT NOT NULL,end TEXT NOT NULL,
 status TEXT NOT NULL,scope TEXT NOT NULL,requests INTEGER NOT NULL DEFAULT 0,
 bytes INTEGER NOT NULL DEFAULT 0,payload TEXT,digest TEXT,detail TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS ageing_company_index_jobs(job INTEGER PRIMARY KEY,disabled INTEGER NOT NULL,detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ageing_company_index_raw(
 capture INTEGER NOT NULL,seq INTEGER NOT NULL,request BLOB NOT NULL,response BLOB,
 request_digest TEXT NOT NULL,response_digest TEXT,PRIMARY KEY(capture,seq));'''

class Unsupported(ConnectorError):pass

def sha(value):return __import__('raw_staging').sha(value)
def scope(cfg):return __import__('ageing_incremental').scope(cfg)

def segments(slices):
    result=[]
    for start,end in slices:
        current=datetime.fromisoformat(start).date();stop=datetime.fromisoformat(end).date()
        while current<=stop:
            last=min(stop,current+timedelta(days=6));result.append((current.isoformat(),last.isoformat()));current=last+timedelta(days=1)
    return result

def request(cfg,start,end,bounds=None):
    root=ET.fromstring(transport.request(cfg['company'],'','vouchers',start,end))
    root.find('./HEADER/ID').text=PROTOCOL
    c=root.find('.//COLLECTION');c.set('NAME',PROTOCOL);c.remove(c.find('CHILDOF'))
    if bounds is None:
        c.find('TYPE').text='Company';c.find('MAX').text='2'
        c.find('FETCH').text='Name,GUID,BooksFrom,AltMstId,AltVchId'
        ET.SubElement(c,'FILTER').text='SCCompanyScope'
        ET.SubElement(root.find('.//TDLMESSAGE'),'SYSTEM',TYPE='Formulae',NAME='SCCompanyScope').text='$$IsEqual:$Name:##SVCurrentCompany'
    else:
        low,high=bounds
        if any(type(n) is not int for n in bounds) or not 1<=low<=high<2**63:raise ConnectorError('Invalid company index range.')
        c.find('TYPE').text='Voucher'
        c.find('FETCH').text='GUID,MasterID,AlterID,Date,IsCancelled,IsOptional,IsPostDated,IsDeleted,AllLedgerEntries.LedgerName'
        ET.SubElement(c,'FILTER').text='SCCompanyCursor'
        # SORT can run after MAX in Tally. Split disjoint identity ranges;
        # completeness never depends on which 51 records arrive first.
        ET.SubElement(root.find('.//TDLMESSAGE'),'SYSTEM',TYPE='Formulae',NAME='SCCompanyCursor').text=f'($MasterID >= {low}) AND ($MasterID <= {high})'
    return ET.tostring(root,encoding='utf-8',xml_declaration=True)

def state(raw,cfg):
    try:
        rows=document(raw).findall('./BODY/DATA/COLLECTION/COMPANY')
        if len(rows)!=1:raise Unsupported('Company change index: company control count is unsupported.')
        c=rows[0];guid=one(c,'GUID');name=c.get('NAME') or one(c,'NAME')
        if (guid,name)!=(cfg['verified_guid'],cfg['company']):raise ConnectorError('Company change index: company identity changed.')
        values=[one(c,t) for t in ('BOOKSFROM','ALTMSTID','ALTVCHID')]
        if any(not v.isdigit() for v in values) or any(int(v)>=2**63 for v in values[1:]):raise Unsupported('Company change index: invalid company counters.')
        datetime.strptime(values[0],'%Y%m%d')
        return [guid,name,*values]
    except Unsupported:raise
    except (ConnectorError,ValueError,ET.ParseError) as error:
        if 'company identity changed' in str(error):raise
        raise Unsupported('Company change index: unsupported control shape; ledger reader retained.') from error

def page(raw,start,end,bounds):
    try:
        collections=document(raw).findall('./BODY/DATA/COLLECTION')
        if len(collections)!=1:raise Unsupported('Company change index: collection count is unsupported.')
        vs=collections[0].findall('VOUCHER')
        if len(vs)>51:raise Unsupported('Company change index: voucher bound was not respected.')
        rows=[];seen=set();masters=set();low,high=bounds
        for v in vs:
            guid=one(v,'GUID');revision=one(v,'ALTERID');master=one(v,'MASTERID')
            stamp=datetime.strptime(one(v,'DATE'),'%Y%m%d').date().isoformat()
            if not revision.isdigit() or not master.isdigit() or not low<=int(master)<=high or int(master) in masters or guid in seen or not start<=stamp<=end:
                raise Unsupported('Company change index: order/identity/date contract unsupported.')
            flags=[one(v,f) for f in ('ISCANCELLED','ISOPTIONAL','ISPOSTDATED','ISDELETED')]
            if any(f not in ('Yes','No') for f in flags):raise Unsupported('Company change index: invalid flag.')
            legs=v.findall('ALLLEDGERENTRIES.LIST')
            names=sorted(set(one(e,'LEDGERNAME') for e in legs))
            if not names and flags==['No']*4:raise Unsupported('Company change index: active voucher has no ledger membership.')
            if any(e.find('AMOUNT') is not None or e.find('BILLALLOCATIONS.LIST') is not None for e in legs):
                raise Unsupported('Company change index: detail returned instead of compact metadata.')
            rows.append([guid,revision,master,stamp,*flags,names]);masters.add(int(master));seen.add(guid)
        return rows
    except Unsupported:raise
    except (ConnectorError,ValueError,ET.ParseError) as error:raise Unsupported('Company change index: unsupported metadata; ledger reader retained.') from error

def prepare(connector,user,cfg,job,slices,check,reserve):
    """No financial activation. Failures retain raw evidence and existing sources."""
    if not NATIVE_QUALIFIED:raise Unsupported('Shared company export is paused pending native qualification; no request sent.')
    ids=[];expected=None
    for start,end in segments(slices):
        check();reserve(MAX_REQUESTS)
        with connector.store.db() as db:
            __import__('ageing_integration').authority(db,user,True)
            capture=db.execute("INSERT INTO ageing_company_indexes(company,root,job,actor,at,start,end,status,scope) VALUES(?,?,?,?,?,?,?,'capturing',?)",
                (cfg['verified_guid'],cfg['dealer_group'],job,user['id'],__import__('raw_staging').stamp(),start,end,json.dumps(scope(cfg),sort_keys=True))).lastrowid
        count=0;size=0
        def fetch(payload):
            nonlocal count,size
            check()
            if count>=MAX_REQUESTS or size+len(payload)>MAX_BYTES:raise Unsupported('Company change index: finite monthly budget reached; ledger reader retained.')
            with connector.store.db() as db:
                db.execute('PRAGMA synchronous=FULL')
                db.execute('INSERT INTO ageing_company_index_raw(capture,seq,request,request_digest) VALUES(?,?,?,?)',(capture,count,payload,sha(payload)))
            response=transport.fetch(cfg['port'],payload)
            size+=len(payload)+len(response)
            if size>MAX_BYTES:raise Unsupported('Company change index: raw byte budget reached.')
            with connector.store.db() as db:
                db.execute('PRAGMA synchronous=FULL')
                db.execute('UPDATE ageing_company_index_raw SET response=?,response_digest=? WHERE capture=? AND seq=?',(response,sha(response),capture,count))
                db.execute('UPDATE ageing_company_indexes SET requests=?,bytes=? WHERE id=?',(count+1,size,capture))
            count+=1;return response
        def walk():
            rows=[];pending=[(1,2**63-1)];guids=set()
            while pending:
                low,high=pending.pop();batch=page(fetch(request(cfg,start,end,(low,high))),start,end,(low,high))
                if len(batch)==51:
                    pivot=sorted(int(r[2]) for r in batch)[25]
                    if not low<=pivot<high:raise Unsupported('Company change index range cannot be split.')
                    pending.extend([(pivot+1,high),(low,pivot)]);continue
                for row in batch:
                    if row[0] in guids:raise Unsupported('Company change index: duplicate GUID across pages.')
                    guids.add(row[0]);rows.append(row)
            return sorted(rows)
        try:
            before=state(fetch(request(cfg,start,end)),cfg)
            if expected is not None and before!=expected:raise ConnectorError('Company change index changed during capture; no financial data applied.')
            first=walk();second=walk();after=state(fetch(request(cfg,start,end)),cfg)
            if first!=second or before!=after:raise ConnectorError('Company change index changed during capture; no financial data applied.')
            expected=before
            with connector.store.db() as db:
                manifest=[list(r) for r in db.execute('SELECT seq,request_digest,response_digest FROM ageing_company_index_raw WHERE capture=? ORDER BY seq',(capture,))]
                value=dict(protocol=PROTOCOL,scope=scope(cfg),start=start,end=end,state=before,rows=first,manifest=manifest)
                db.execute("UPDATE ageing_company_indexes SET status='complete',payload=?,digest=?,detail='Repeated bounded metadata census; party qualification still required' WHERE id=?",(json.dumps(value,sort_keys=True),sha(value),capture))
            ids.append(capture)
        except Exception as error:
            with connector.store.db() as db:db.execute("UPDATE ageing_company_indexes SET status='failed',detail=? WHERE id=?",(str(error)[:1800],capture))
            raise
    return ids

def load(connector,cfg,ids,slices):
    chunks=segments(slices)
    if not isinstance(ids,list) or len(ids)!=len(chunks) or any(type(i) is not int or i<=0 for i in ids):raise ConnectorError('Invalid shared company index references.')
    active=getattr(connector,'ageing_queue_active',None)
    cached=active.get('company_index_bundle') if active and not __import__('raw_staging').offline() else None
    if cached and cached['ids']==ids and cached['slices']==slices and cached['values'][0]['scope']==scope(cfg):
        # The app only appends immutable completed metadata. During this one
        # exclusive queue dispatch, avoid rehashing its entire raw year per party.
        with connector.store.db() as db:
            current=[tuple(db.execute('SELECT digest,status FROM ageing_company_indexes WHERE id=?',(i,)).fetchone() or ()) for i in ids]
        if current!=cached['heads']:raise ConnectorError('Shared company index changed during dispatch.')
        return cached
    values=[];expected=None;all_guids=set();all_masters=set();heads=[]
    with connector.store.db() as db:
        for ident,(start,end) in zip(ids,chunks):
            row=db.execute('SELECT * FROM ageing_company_indexes WHERE id=?',(ident,)).fetchone()
            if not row or row['status']!='complete' or (row['company'],row['root'],row['start'],row['end'])!=(cfg['verified_guid'],cfg['dealer_group'],start,end):raise ConnectorError('Shared company index scope is unavailable.')
            value=json.loads(row['payload'])
            if sha(value)!=row['digest'] or value['protocol']!=PROTOCOL or value['scope']!=scope(cfg):raise ConnectorError('Shared company index integrity failed.')
            raw=db.execute('SELECT * FROM ageing_company_index_raw WHERE capture=? ORDER BY seq',(ident,)).fetchall()
            manifest=[]
            for r in raw:
                if r['response'] is None or sha(r['request'])!=r['request_digest'] or sha(r['response'])!=r['response_digest']:raise ConnectorError('Shared company raw evidence integrity failed.')
                manifest.append([r['seq'],r['request_digest'],r['response_digest']])
            if manifest!=value['manifest']:raise ConnectorError('Shared company raw manifest integrity failed.')
            if expected is not None and value['state']!=expected:raise ConnectorError('Shared company index changed between months.')
            for record in value['rows']:
                if record[0] in all_guids or int(record[2]) in all_masters:raise ConnectorError('Shared company index duplicate across dates.')
                all_guids.add(record[0]);all_masters.add(int(record[2]))
            expected=value['state'];values.append(value)
            heads.append((row['digest'],row['status']))
    by_name={}
    for value in values:
        for row in value['rows']:
            position=next(i for i,(start,end) in enumerate(slices) if start<=row[3]<=end)
            for name in row[8]:by_name.setdefault(name,[[] for _ in slices])[position].append(row[:8])
    for monthly in by_name.values():
        for rows in monthly:rows.sort()
    bundle=dict(ids=ids,digest=sha(values),values=values,state=expected,slices=slices,heads=heads,by_name=by_name)
    if active and not __import__('raw_staging').offline():active['company_index_bundle']=bundle
    return bundle

def indexes(bundle,name):
    return bundle['by_name'].get(name,[[] for _ in bundle['slices']])

def guard(bundle,cfg,fetch,start,end):
    response,_=fetch('company-index-control',start,end,request(cfg,start,end))
    if state(response,cfg)!=bundle['state']:raise ConnectorError('Company change index changed; stop and Resume to prepare a fresh index. Accepted parties retained.')

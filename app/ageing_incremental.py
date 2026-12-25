"""Bounded history-index verification and reuse of immutable ageing periods.

No transaction-date cursor, no Tally writes and no inferred deletion tombstones.
Two complete month indexes discover membership/revision/date changes, including
deletions and backdated/moved records. New index shapes qualify against full
details before reuse. Periodic full reads remain mandatory.
"""
from compact_storage import pack
import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from tally_errors import ConnectorError
from native_ageing_source import document, one, control
import ageing_export_transport as transport

PROTOCOL='SC-AGEING-INDEX-1'
FULL_INTERVAL=timedelta(days=7)
MAX_PROOF_BYTES=8*1024*1024
SCHEMA='''CREATE TABLE IF NOT EXISTS ageing_incremental_checks(
 id INTEGER PRIMARY KEY,company TEXT NOT NULL,root TEXT NOT NULL,party TEXT NOT NULL,
 source_id INTEGER NOT NULL,source_digest TEXT NOT NULL,at TEXT NOT NULL,
 full_verified_at TEXT NOT NULL,supported INTEGER NOT NULL,payload TEXT NOT NULL,digest TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ageing_incremental_latest ON ageing_incremental_checks(company,root,party,id);'''


class IndexShapeError(ConnectorError):
    """A complete full reader is available for an unsupported compact format."""


def now():return __import__('raw_staging').clock()


def scope(cfg):return {k:cfg.get(k) for k in ('verified_guid','company','port','dealer_group','from_date')}


def index_request(company,party,start,end):
    # Retain the already used ledger-scoped collection, date/static variables
    # and sentinel limit. Only the collection name and fetch list differ.
    root=ET.fromstring(transport.request(company,party,'vouchers',start,end))
    root.find('./HEADER/ID').text='SC_Age_Index_v1'
    collection=root.find('.//TDLMESSAGE/COLLECTION');collection.set('NAME','SC_Age_Index_v1')
    collection.find('FETCH').text='GUID,MasterID,AlterID,Date,IsCancelled,IsOptional,IsPostDated,IsDeleted'
    return transport.serialize(root)


def index(raw,start,end):
    try:
        root=document(raw)
        collections=root.findall('./BODY/DATA/COLLECTION')
        if len(collections)!=1:raise IndexShapeError('Ageing index: missing/duplicate collection.')
        vouchers=collections[0].findall('VOUCHER')
        if len(vouchers)>=51:raise IndexShapeError('Ageing index: finite voucher sentinel reached.')
        seen=set();rows=[]
        for voucher in vouchers:
            if voucher.findall('ALLLEDGERENTRIES.LIST') or voucher.findall('ALLINVENTORYENTRIES.LIST'):
                raise IndexShapeError('Ageing index: full detail returned instead of compact metadata.')
            guid=one(voucher,'GUID');revision=one(voucher,'ALTERID');master=one(voucher,'MASTERID')
            stamp=datetime.strptime(one(voucher,'DATE'),'%Y%m%d').date().isoformat()
            if guid in seen or not revision.isdigit() or not master.isdigit() or not start<=stamp<=end:
                raise IndexShapeError('Ageing index: duplicate/invalid identity or period.')
            seen.add(guid)
            flags=[one(voucher,f) for f in ('ISCANCELLED','ISOPTIONAL','ISPOSTDATED','ISDELETED')]
            if any(f not in ('Yes','No') for f in flags):raise IndexShapeError('Ageing index: unknown flag.')
            rows.append([guid,revision,master,stamp,*flags])
        return sorted(rows)
    except IndexShapeError:raise
    except (ConnectorError,ValueError,ET.ParseError) as error:
        raise IndexShapeError('Ageing index: unsupported response; full details required.') from error


def period_index(period):
    return sorted([[e['guid'],e['revision'],e['master_id'],e['date'],'No','No','No','No'] for e in period['events']])


def baseline(connector,cfg,party,start,end):
    import ageing_integration as age
    with connector.store.db() as db:
        row=db.execute('SELECT * FROM debtor_ageing_sources WHERE company=? AND root=? AND party=? ORDER BY id DESC LIMIT 1',
                       (cfg['verified_guid'],cfg['dealer_group'],party['guid'])).fetchone()
        if not row:return None,None
        row=dict(row);payload=json.loads(row['payload'])
        if age.digest(payload)!=row['digest']:raise ConnectorError('Ageing incremental baseline integrity failed; no read sent.')
        if row['start']!=start or row['end']>end:return row,None
        # Do not choose an older compatible source over a newer incompatible one.
        checkpoint=db.execute('SELECT * FROM ageing_incremental_checks WHERE company=? AND root=? AND party=? ORDER BY id DESC LIMIT 1',
                              (cfg['verified_guid'],cfg['dealer_group'],party['guid'])).fetchone()
        # A rejected existing checkpoint is a changed/incompatible scope, not
        # evidence of a legacy reader that never had checkpoints.
        row['_legacy_uncheckpointed']=checkpoint is None
        proof=None
        if checkpoint:
            checkpoint=dict(checkpoint);candidate=json.loads(checkpoint['payload'])
            if age.digest(candidate)!=checkpoint['digest']:raise ConnectorError('Ageing incremental checkpoint integrity failed; no read sent.')
            if checkpoint['source_id']==row['id'] and checkpoint['source_digest']==row['digest'] and candidate.get('protocol')==PROTOCOL and candidate.get('scope')==scope(cfg) and candidate.get('party_name')==party['name']:
                proof=checkpoint
        return row,proof


def saved_periods(row,party):
    """Revalidate the exact stored raw contract; never infer periods from balances."""
    import ageing_integration as age
    from native_ageing_source import decode
    payload=json.loads(row['payload']);raw=payload.get('raw',[])
    if len(raw)%4 or not raw:return [],[]
    periods=[]
    try:
        for offset in range(0,len(raw),4):
            before,first,repeat,after=raw[offset:offset+4]
            s,e=before['start'],before['end']
            if [x['kind'] for x in (before,first,repeat,after)]!=['ledger','vouchers','vouchers','ledger']:
                return [],[]
            if any((x['party'],x['start'],x['end'])!=(party['guid'],s,e) for x in (before,first,repeat,after)):return [],[]
            a=decode(*[x['response'].encode() for x in (before,first,after)],party['guid'],party['name'],s,e)
            b=decode(*[x['response'].encode() for x in (before,repeat,after)],party['guid'],party['name'],s,e)
            if a!=b:raise ConnectorError('Saved ageing repeats differ.')
            a.update(start=s,end=e);periods.append(a)
        normal=age.normalize(payload['evidence']['company'],party['guid'],periods)
        if normal['evidence']!=payload['evidence']:
            legacy=age.normalize(payload['evidence']['company'],party['guid'],periods,legacy=True)
            if legacy['evidence']!=payload['evidence']:return [],[]
    except (KeyError,TypeError,ValueError,ConnectorError):
        # Legacy/incompatible source stays preserved. It cannot authorise reuse.
        return [],[]
    return periods,raw


def read(connector,cfg,party,slices,fetch,full_period,check,force_full=False,company_index=None,*,reuse_verified_months=False):
    """Return raw monthly evidence plus a source-bound verification proof.

    fetch(kind,s,e,payload=None) records every request in the enclosing failure
    capture and enforces its request/byte/cancellation caps. full_period retains
    the original four-export reader. No database mutation occurs here.
    """
    start,end=slices[0][0],slices[-1][1]
    old,checkpoint=baseline(connector,cfg,party,start,end)
    periods,raw=[],[]
    if old and old['start']==start and old['end']<=end:
        cached=json.loads(checkpoint['payload']).get('periods') if checkpoint else None
        payload=json.loads(old['payload'])
        if cached is not None:
            import ageing_integration as age
            if not isinstance(cached,list) or age.digest(cached)!=payload['evidence']['source_version']:
                raise ConnectorError('Ageing incremental period checkpoint integrity failed; no read sent.')
            periods=cached;raw=payload['raw']
        else:periods,raw=saved_periods(old,party)
    old_by_start={p['start']:p for p in periods}
    instant=now();qualified=False;full_at=instant
    if checkpoint:
        full_at=datetime.fromisoformat(checkpoint['full_verified_at'])
        qualified=bool(checkpoint['supported']) and instant-FULL_INTERVAL<full_at<=instant
    elif old and old.get('_legacy_uncheckpointed') and periods and all(p['closing'] is not None for p in periods):
        # A recent legacy four-export baseline was re-decoded and normalized by
        # saved_periods() above. Both current ledger indexes and controls still
        # verify every reused prefix, so a completed old
        # queue need not be discarded merely because it predates checkpoints.
        full_at=datetime.fromisoformat(old['saved_at'])
        qualified=instant-FULL_INTERVAL<full_at<=instant
    # Missing/expired/unqualified baselines always reread full detail. An
    # unsupported index remembered for this exact source uses full reads only.
    disabled=bool(checkpoint and not checkpoint['supported'])
    proof_raw=[]
    shared=__import__('ageing_company_index') if company_index else None
    shared_qualified=bool(shared and checkpoint and json.loads(checkpoint['payload']).get('company_index_protocol')==shared.PROTOCOL)
    prior_state=json.loads(checkpoint['payload']).get('company_index_state') if shared_qualified else None
    if prior_state and (prior_state[:3]!=company_index['state'][:3] or prior_state[3]!=company_index['state'][3] or int(company_index['state'][4])<int(prior_state[4])):
        # Master/opening changes, restore/counter rollback or origin changes
        # require a complete party verification, never a backward cursor merge.
        qualified=False;shared_qualified=False
    if shared:shared.guard(company_index,cfg,fetch,start,end)
    def request(kind,s,e,compact=False):
        payload=index_request(cfg['company'],party['name'],s,e) if compact else None
        response,item=fetch('index' if compact else kind,s,e,payload)
        proof_raw.append(item);return response
    def proof(supported,reused,refreshed,reason):
        import ageing_integration as age
        value=dict(protocol=PROTOCOL,scope=scope(cfg),party_name=party['name'],baseline_id=old['id'] if old else None,baseline_digest=old['digest'] if old else None,
                   coverage_start=start,coverage_end=end,checked_at=instant.isoformat(),full_verified_at=(instant if not reused else full_at).isoformat(),
                   supported=supported,reused_periods=reused,refreshed_periods=refreshed,reason=reason,exports=proof_raw,periods=fresh)
        if shared:value.update(company_index_protocol=shared.PROTOCOL,company_index_ids=company_index['ids'],company_index_digest=company_index['digest'],company_index_state=company_index['state'])
        if len(age.encoded(value).encode())>MAX_PROOF_BYTES:raise ConnectorError('Ageing incremental proof exceeds finite limit; no source applied.')
        return value
    if disabled:
        fresh=[];sources=[]
        for s,e in slices:
            p,r=full_period(s,e);fresh.append(p);sources.extend(r)
        if shared:shared.guard(company_index,cfg,fetch,start,end)
        return fresh,sources,proof(False,0,len(slices),'Compact format not qualified for this source; used full reader.')
    before=request('ledger',start,end)
    opening,closing=control(before,party['guid'],party['name'])
    first=[]
    try:
        if shared:
            first=shared.indexes(company_index,party['name'])
            if not shared_qualified:
                for i,(s,e) in enumerate(slices):
                    if index(request('index',s,e,True),s,e)!=first[i]:raise ConnectorError('Shared company/ledger index disagreement; previous source retained.')
        else:
            for s,e in slices:first.append(index(request('index',s,e,True),s,e))
    except IndexShapeError:
        # No full detail has been read yet. One bounded full fallback, not a
        # larger-query retry or a loop of speculative requests.
        fresh=[];sources=[]
        for s,e in slices:
            p,r=full_period(s,e);fresh.append(p);sources.extend(r)
        after=request('ledger',start,end)
        if control(after,party['guid'],party['name'])!=(opening,closing):raise ConnectorError('Ageing index fallback controls changed; previous source retained.')
        if shared:shared.guard(company_index,cfg,fetch,start,end)
        return fresh,sources,proof(False,0,len(slices),'Compact response unsupported; full reader retained.')
    can_reuse=qualified and not force_full and closing is not None and bool(periods) and periods[0]['opening']==opening
    earliest=len(slices) if can_reuse else 0
    for i,((s,e),rows) in enumerate(zip(slices,first)):
        prior=old_by_start.get(s)
        if not prior or prior['end']!=e or period_index(prior)!=rows:earliest=min(earliest,i)
    fresh=[];sources=[];reused=0
    for i,(s,e) in enumerate(slices):
        check()
        prior=old_by_start.get(s)
        previous=opening if not fresh else fresh[-1]['closing']
        can_reuse_after_edit=(reuse_verified_months and can_reuse and not shared and len(raw)==len(periods)*4
                              and prior is not None and prior['end']==e and prior['closing'] is not None
                              and prior['opening']==previous and period_index(prior)==first[i])
        if i<earliest or can_reuse_after_edit:
            fresh.append(prior);sources.extend(raw[i*4:i*4+4]);reused+=1
        else:
            p,r=full_period(s,e)
            if period_index(p)!=first[i]:raise ConnectorError('Ageing index/details changed during read; no source applied.')
            fresh.append(p);sources.extend(r)
    if not shared or not shared_qualified:
        for i,(s,e) in enumerate(slices):
            if index(request('index',s,e,True),s,e)!=first[i]:raise ConnectorError('Ageing index changed during read; no source applied.')
    after=request('ledger',start,end)
    if control(after,party['guid'],party['name'])!=(opening,closing):raise ConnectorError('Ageing index closing controls changed; no source applied.')
    if fresh[0]['opening']!=opening or closing is not None and fresh[-1]['closing']!=closing:
        raise ConnectorError('Ageing incremental reconciliation failed; full verification required, previous source retained.')
    if shared:shared.guard(company_index,cfg,fetch,start,end)
    return fresh,sources,proof(True,reused,len(slices)-reused,'Verified complete index; unchanged months reused.' if reused else 'Full details paired with compact indexes.')


def validate_baseline(db,cfg,party,value):
    # Hold the caller's activation transaction: source and checkpoint advance
    # together. An independently refreshed baseline invalidates this preparation.
    if value['scope']!=scope(cfg) or value['party_name']!=party['name']:raise ConnectorError('Ageing incremental scope changed before activation.')
    prior=db.execute('SELECT id,digest FROM debtor_ageing_sources WHERE company=? AND root=? AND party=? ORDER BY id DESC LIMIT 1',
                     (cfg['verified_guid'],cfg['dealer_group'],party['guid'])).fetchone()
    if (prior['id'] if prior else None)!=value['baseline_id'] or (prior['digest'] if prior else None)!=value['baseline_digest']:
        raise ConnectorError('Ageing incremental baseline changed before activation.')


def commit(db,cfg,party,value,source_digest):
    import ageing_integration as age
    current=db.execute('SELECT id,digest FROM debtor_ageing_sources WHERE company=? AND root=? AND party=? ORDER BY id DESC LIMIT 1',
                       (cfg['verified_guid'],cfg['dealer_group'],party['guid'])).fetchone()
    if not current or current['digest']!=source_digest:raise ConnectorError('Ageing incremental source activation mismatch.')
    db.execute("""CREATE TABLE IF NOT EXISTS sc16_months(
        company TEXT,root TEXT,party TEXT,month TEXT,source INTEGER,period_digest TEXT,
        opening INTEGER,closing INTEGER,PRIMARY KEY(company,root,party,month))""")
    for period in value.get('periods') or []:
        db.execute("""INSERT OR REPLACE INTO sc16_months VALUES(?,?,?,?,?,?,?,?)""",
                   (cfg['verified_guid'],cfg['dealer_group'],party['guid'],period['start'][:7],
                    current['id'],age.digest(period),period['opening'],period['closing']))
    db.execute('INSERT INTO ageing_incremental_checks(company,root,party,source_id,source_digest,at,full_verified_at,supported,payload,digest) VALUES(?,?,?,?,?,?,?,?,?,?)',
               (cfg['verified_guid'],cfg['dealer_group'],party['guid'],current['id'],current['digest'],value['checked_at'],value['full_verified_at'],int(value['supported']),pack(age.encoded(value)),age.digest(value)))

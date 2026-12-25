"""Rebuild the affected dealer from saved voucher allocations and changed details."""
import json
import xml.etree.ElementTree as ET
from datetime import date, timedelta

import ageing_export_transport as transport
import ageing_incremental as inc
import ageing_integration as age
from native_ageing_source import control, decode_events, document, require
from tally_errors import ConnectorError


def detail_request(company, party, start, end, rows):
    ids = [int(row[2]) for row in rows]
    require(0 < len(ids) <= 50 and all(0 < n < 2**63 for n in ids), 'invalid voucher selection')
    root = ET.fromstring(transport.request(company, party, 'vouchers', start, end))
    collection = root.find('.//TDLMESSAGE/COLLECTION')
    ET.SubElement(collection, 'FILTER').text = 'SCChangedMasters'
    formula = ET.SubElement(root.find('.//TDLMESSAGE'), 'SYSTEM', TYPE='Formulae', NAME='SCChangedMasters')
    formula.text = ' OR '.join(f'($MasterID = {n})' for n in ids)
    return transport.serialize(root)


def checkpoint_rows(connector,cfg,party,proof,periods,marker):
    from company_changes import scope_key
    boundary=json.loads(proof['payload']).get('company_marker') if proof else None
    if not boundary or not marker or boundary['masters']!=marker['masters']:
        return None
    low,high=boundary['vouchers'],marker['vouchers']
    if high<low:return None
    with connector.store.db() as db:
        intake=db.execute('SELECT vouchers,masters FROM company_change_intake WHERE scope=?',(scope_key(cfg),)).fetchone()
        if tuple(intake or ())!=(high,marker['masters']):return None
        changes=[json.loads(r[0]) for r in db.execute('SELECT payload FROM company_change_rows WHERE scope=? AND revision>? AND revision<=? ORDER BY revision',(scope_key(cfg),low,high))]
    if len(changes)!=high-low or any(r.get('membership_status') or r.get('membership_issues') for r in changes):
        return None
    rows={r[0]:r for p in periods for r in inc.period_index(p)}
    for r in changes:
        key=r['guid']
        rows.pop(key,None)
        stamp=r['date']
        day=stamp[:4]+'-'+stamp[4:6]+'-'+stamp[6:]
        if party['name'] in r['ledger_names'] and periods[0]['start']<=day<=periods[-1]['end']:
            rows[key]=[key,str(r['alterid']),str(r['masterid']),day,*[r['flags'][f] for f in ('ISCANCELLED','ISOPTIONAL','ISPOSTDATED','ISDELETED')]]
    return list(rows.values())


def read(connector, cfg, party, slices, fetch, check,marker=None):
    start, end = slices[0][0], slices[-1][1]
    old, proof = inc.baseline(connector, cfg, party, start, end)
    periods = []
    rebuilt = False
    if old:
        require(old['start'] == start and old['end'] <= end, 'saved ageing coverage differs')
        periods = json.loads(proof['payload']).get('periods') if proof else None
        if periods is None:
            periods, _ = inc.saved_periods(old, party)
        if not periods or age.digest(periods) != json.loads(old['payload'])['evidence']['source_version']:
            # The old source digest was checked by baseline(). Its bill-level
            # proof is unusable, so do not reuse ANY of its allocations.
            # Rebuild only this dealer from current indexed voucher details
            # and monthly controls. save() still checks historical continuity
            # and presence/revision of all previously accepted vouchers.
            periods = []
            proof = None
            rebuilt = True
    if old and periods:
        with connector.store.db() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sc16_months'").fetchone():
                stamps = dict(db.execute("""SELECT month,period_digest FROM sc16_months
                    WHERE company=? AND root=? AND party=? AND source=?""",
                    (cfg['verified_guid'],cfg['dealer_group'],party['guid'],old['id'])))
                for period in periods:
                    stamp = stamps.get(period['start'][:7])
                    if stamp:
                        require(stamp == age.digest(period),'monthly checkpoint integrity mismatch')
    previous = {p['start']:p for p in periods}
    saved = {event['guid']:event for p in periods for event in p['events']}
    pid, name = party['guid'], party['name']
    def index(a,b):
        raw,_ = fetch('index',a,b,inc.index_request(cfg['company'],name,a,b))
        coll = document(raw).findall('./BODY/DATA/COLLECTION')
        require(len(coll)==1 and all(v.tag=='VOUCHER' for v in coll[0]),'unexpected voucher index')
        if len(coll[0]) >= 51:
            first,last = date.fromisoformat(a),date.fromisoformat(b)
            require(first < last,'one dealer day exceeds the compact index limit')
            middle = first + (last-first)//2
            return index(a,middle.isoformat()) + index((middle+timedelta(days=1)).isoformat(),b)
        # Some releases include empty nested lists in a metadata export.
        # Parse the requested header fields with the same strict identity checks.
        for voucher in coll[0]:
            for extra in list(voucher):
                if extra.tag in ('ALLLEDGERENTRIES.LIST','ALLINVENTORYENTRIES.LIST') and not len(extra) and not (extra.text or '').strip():
                    voucher.remove(extra)
        root=ET.Element('ENVELOPE')
        header=ET.SubElement(root,'HEADER')
        ET.SubElement(header,'STATUS').text='1'
        data=ET.SubElement(ET.SubElement(root,'BODY'),'DATA')
        data.append(coll[0])
        parsed=inc.index(ET.tostring(root,encoding='utf-8'),a,b)
        require(all(r[0].startswith(cfg['verified_guid']+'-') for r in parsed),'voucher belongs to a different company')
        return parsed
    rows=None
    indexed=False
    if marker:
        from company_changes import scope_key
        import company_identity
        with connector.store.db() as db:
            key=scope_key(cfg)
            exists=db.execute("SELECT 1 FROM sqlite_master WHERE name='sync_identity_head'").fetchone()
            head=db.execute('SELECT vouchers,masters,horizon FROM sync_identity_head WHERE scope=?',(key,)).fetchone() if exists else None
            if tuple(head or ())==(marker['vouchers'],marker['masters'],end) and start==cfg['from_date']:
                rows=[[r['guid'],str(r['alterid']),str(r['masterid']),company_identity.day(r),
                       *[r['flags'][f] for f in company_identity.wire.FLAGS]]
                      for r in company_identity.indexed_rows(db,key,name)]
                indexed=True
    if rows is None:
        rows=checkpoint_rows(connector,cfg,party,proof,periods,marker) if periods else None
    anchored=rows is not None
    if not anchored:
        rows=index(start,end)
    elif not indexed and periods[-1]['end']<end:
        rows.extend(index((date.fromisoformat(periods[-1]['end'])+timedelta(days=1)).isoformat(),end))
    require(len({r[0] for r in rows})==len(rows) and len({r[2] for r in rows})==len(rows),'duplicate dealer voucher identity')
    scoped_removals=[]
    fresh, captured = [], []
    reused = fetched = 0
    use_guid = False
    live_name = name
    for a,b in slices:
        check()
        prior = previous.get(a)
        selected = [r for r in rows if a<=r[3]<=b]
        active = []
        for row in selected:
            require(all(flag in ('Yes','No') for flag in row[4:]),'unknown lifecycle')
            require(row[6]=='No','post-dated voucher needs effective-date verification')
            if row[4:] == ['No']*4:
                active.append(row)
        previous_close=(fresh[-1].get('calculated_closing',fresh[-1]['closing']) if fresh else None)
        if anchored and prior and (not indexed or proof and (json.loads(proof['payload']).get('company_marker') or {}).get('masters')==marker['masters']) and prior['end']==b and inc.period_index(prior)==sorted(active) and (not fresh or prior['opening']==previous_close):
            fresh.append(prior)
            reused+=1
            continue
        if not use_guid:
            ledger,item = fetch('ledger',a,b)
            try:
                opening,closing = control(ledger,pid,name)
                mode = document(ledger).findtext('./BODY/DATA/TALLYMESSAGE/LEDGER/ISBILLWISEON')
            except ConnectorError as error:
                if not str(error).startswith('Ageing source: saved ledger name is unavailable'):
                    raise
                use_guid = True
        if use_guid:
            try:
                reply,_ = fetch('ledger_guid',a,b,guid_request(cfg['company'],pid,a,b))
                (opening,closing),mode,live_name = exact_ledger(reply,pid,name)
            except ConnectorError as error:
                raise ConnectorError('Ageing source: automatic GUID retry pending. '+str(error)) from error
        events, changed = [], []
        for row in active:
            event = saved.get(row[0])
            if event:
                require(int(row[1])>=int(event['revision']) and row[2]==event['master_id'],'voucher identity or revision regressed')
            if event and [event['revision'],event['master_id'],event['date']]==row[1:4]:
                require(mode=='No' or not any(x['id'].startswith('non-billwise:') for x in event['allocations']),'bill-wise setting changed; review required')
                events.append(event)
            else:
                changed.append(row)
        for i in range(0,len(changed),50):
            batch=changed[i:i+50]
            raw,item=fetch('changed_vouchers',a,b,detail_request(cfg['company'],live_name,a,b,batch))
            decoded=decode_events(raw,live_name,a,b,mode=='No')
            require(inc.period_index({'events':decoded})==sorted(batch),'detail differs from requested voucher revisions')
            events.extend(decoded)
            fetched+=len(decoded)
        events.sort(key=lambda e:(e['date'],int(e['master_id'])))
        value = opening+sum(event['amount'] for event in events)
        require(closing is None or closing==value,'merged allocations differ from ledger closing')
        period=dict(party_id=pid,start=a,end=b,opening=opening,closing=closing,events=events,
                    status='missing_closing_control' if closing is None else 'reconciled_period',ageing_qualified=False)
        if closing is None:
            period['calculated_closing']=value
        if prior and prior['end']==b and not changed and inc.period_index(prior)==sorted(active):
            reused+=1
        fresh.append(period)
    active_ids={e['guid'] for period in fresh for e in period['events']}
    missing=saved.keys()-active_ids
    for posting in sorted({saved[k]['date'] for k in missing}):
        period=next(p for p in fresh if p['start']<=posting<=p['end'])
        require(period['closing'] is not None,'missing voucher without a reconciled closing; previous source retained')
        day_rows=index(posting,posting)
        require(sorted(day_rows)==sorted(r for r in rows if r[3]==posting),'membership changed during removal verification')
        scoped_removals.extend(k for k in missing if saved[k]['date']==posting)
    # Re-fetch all participants in a conflicting bill before deciding whether
    # the conflict is still present. Never infer an allocation from an amount.
    keys = {}
    for period in fresh:
        for event in period['events']:
            for part in event['allocations']:
                if part['kind'] != 'On Account':
                    keys.setdefault(part['id'],set()).add((part['name'],part['date']))
    conflicts = {key for key, values in keys.items() if len(values)>1}
    if conflicts - age.distinct_bill_origins(fresh):
        for period in fresh:
            selected = [event for event in period['events']
                        if any(part['id'] in conflicts for part in event['allocations'])]
            for offset in range(0,len(selected),50):
                batch = selected[offset:offset+50]
                ids = inc.period_index({'events':batch})
                a,b = period['start'],period['end']
                reply,_ = fetch('bill_recheck',a,b,detail_request(cfg['company'],live_name,a,b,ids))
                fresh_events = decode_events(reply,live_name,a,b,False)
                require(inc.period_index({'events':fresh_events})==sorted(ids),'bill recheck membership changed')
                by_id = {event['guid']:event for event in fresh_events}
                for event in batch:
                    require(by_id[event['guid']]['amount']==event['amount'],'bill recheck amount changed')
                    event.update(by_id[event['guid']])
                fetched += len(batch)
    age.normalize(cfg['verified_guid'],pid,fresh)
    stamp=inc.now().isoformat()
    result=dict(protocol=inc.PROTOCOL,scope=inc.scope(cfg),party_name=name,baseline_id=old['id'] if old else None,
                baseline_digest=old['digest'] if old else None,coverage_start=start,coverage_end=end,
                checked_at=stamp,full_verified_at=stamp,supported=True,reused_periods=reused,
                refreshed_periods=len(fresh)-reused,company_marker=marker,scoped_removals=sorted(scoped_removals),changed_details=fetched,periods=fresh,exports=[],
                rebuilt_unverified_baseline=rebuilt,
                reason='Dealer source rebuilt from current voucher details and controls.' if rebuilt else 'Saved voucher allocations merged with indexed revisions.')
    require(len(age.encoded(result).encode())<=inc.MAX_PROOF_BYTES,'voucher proof exceeds size limit')
    return fresh,captured,result


def guid_request(company, pid, start, end):
    import re
    require(re.fullmatch(r'[0-9a-fA-F-]{36}-[0-9a-fA-F]{8}', pid), 'invalid ledger GUID')
    root = ET.fromstring(transport.request(company, '', 'vouchers', start, end))
    root.find('./HEADER/ID').text = 'SCExactLedger'
    message = root.find('.//TDLMESSAGE')
    message.remove(message.find('COLLECTION'))
    collection = ET.SubElement(message,'COLLECTION',NAME='SCExactLedger')
    ET.SubElement(collection,'TYPE').text = 'Ledger'
    ET.SubElement(collection,'MAX').text = '2'
    ET.SubElement(collection,'FETCH').text = 'Name,GUID,OpeningBalance,ClosingBalance,IsBillWiseOn'
    ET.SubElement(collection,'FILTER').text = 'SCExactGuid'
    ET.SubElement(message,'SYSTEM',TYPE='Formulae',NAME='SCExactGuid').text = f'$GUID = "{pid}"'
    return transport.serialize(root)


def exact_ledger(raw, pid, name):
    import unicodedata
    def normalize(text):
        return ' '.join(unicodedata.normalize('NFC',text).split())
    doc = document(raw)
    collections = doc.findall('./BODY/DATA/COLLECTION')
    require(len(collections)==1 and len(collections[0])==1, 'GUID lookup ambiguous')
    ledger = collections[0][0]
    require(ledger.tag=='LEDGER' and len(ledger.findall('GUID'))==1 and
            ledger.findtext('GUID')==pid, 'GUID lookup mismatch')
    actual = ledger.get('NAME') or ledger.findtext('NAME') or ''
    require(actual and normalize(actual)==normalize(name), 'GUID lookup name changed')
    wrapper = ET.Element('ENVELOPE')
    ET.SubElement(ET.SubElement(wrapper,'HEADER'),'STATUS').text = '1'
    message = ET.SubElement(ET.SubElement(ET.SubElement(wrapper,'BODY'),'DATA'),'TALLYMESSAGE')
    ledger.set('NAME',actual)
    message.append(ledger)
    encoded = transport.serialize(wrapper)
    return control(encoded,pid,actual), ledger.findtext('ISBILLWISEON'), actual

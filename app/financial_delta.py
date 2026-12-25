"""Compare voucher revisions within a module before requesting financial lines."""
import json

from tally_errors import ConnectorError


def ensure(ok, message):
    if not ok:
        raise ConnectorError('Incremental sync: '+message)


def request(kind, cfg, api):
    if kind=='HistoryRevisionIndex':
        headers,data=api.build_request('HistoryCensus',cfg)
        body=json.loads(data.decode('utf-8-sig'))
        source=next(d for d in body['tdlmessage'][0]['definitions'] if d['metadata']['name'].endswith('Source'))
        source['attributes']=[a for a in source['attributes'] if not {'Fetch','Max','Native Method'} & a.keys()]+[{'Max':'101'},{'Fetch':'GUID,MasterID,AlterID,Date'},{'Native Method':'GUID,MasterID,AlterID,Date'}]
        body['fetch_List']=['GUID','MasterID','AlterID','Date']
        body['tdlmessage']=[dict(definitions=[source])]
        return dict(headers,id=source['metadata']['name'],type='Collection'),b'\xef\xbb\xbf'+json.dumps(body,ensure_ascii=False).encode()
    stock = kind == 'SeasonRevisionIndex'
    base = 'SeasonCensus' if stock else 'MoneyCensus'
    headers, data = api.build_request(base, cfg)
    body = json.loads(data.decode('utf-8-sig'))
    defs = body['tdlmessage'][0]['definitions']
    source = next(d for d in defs if d['metadata']['name'].endswith('Source'))
    children = next(a['Collection'] for a in source['attributes'] if 'Collection' in a).split(',')
    families = [d for d in defs if d['metadata']['name'] in children]
    for d in families:
        attrs = d['attributes']
        d['attributes'] = [a for a in attrs if not ('Fetch' in a or 'Native Method' in a or 'Compute' in a or 'Max' in a)]
        d['attributes'] += [{'Fetch':'GUID,AlterID,MasterID,Date'},{'Max':'5001'}]
    name = source['metadata']['name']+'RevisionIndex'
    fields = ['GUID','AlterID','MasterID','Date']
    union = api.definition(name,'Collection',[{'Collection':','.join(children)},{'Native Method':','.join(fields)},{'Max':'5001'}])
    body['fetch_List']=fields
    body['tdlmessage']=[{'definitions':families+[union]}]
    return dict(headers,type='Collection',id=name),b'\xef\xbb\xbf'+json.dumps(body,ensure_ascii=False).encode()


def index(reader,kind,cfg):
    import tally_reports as api
    data=reader.fetch(kind,cfg)
    if kind=='SeasonCompactIndex':
        import seasonal_tally as stock
        stock.envelope(data,kind,cfg,api)
        rows=[api.record(row,{'guid','alterid','masterid','date'},'stock voucher index')
              for row in stock.rows(data,'sc7vouchers')]
    else:
        rows=data.get('collection')
    ensure(isinstance(rows,list) and len(rows)<5001,'revision list missing or truncated')
    result={}
    masters=set()
    for row in rows:
        key=api.scalar(row,'guid',True)
        revision=int(api.scalar(row,'alterid',True))
        master=int(api.scalar(row,'masterid',True))
        ensure(key.startswith(cfg['verified_guid']+'-') and key not in result and master not in masters and master>0 and revision>0,'invalid or duplicate voucher identity')
        from tally_party_history import date_aliases
        if not result: aliases=date_aliases(cfg,api)
        day=aliases.get(api.scalar(row,'date',True))
        ensure(day is not None,'unrecognised voucher posting date')
        result[key]=(revision,master,day)
        masters.add(master)
    return result


def merge(rows,saved,revision_key,fetch):
    merged={}
    dirty=[]
    for key,record in rows.items():
        revision,master=record[:2]
        old=saved.get(key)
        if old:
            prior=int(old[revision_key])
            ensure(prior<=revision,'voucher revision moved backwards')
            if prior==revision:
                merged[key]=old
                continue
        dirty.append(key)
    for i in range(0,len(dirty),50):
        keys=dirty[i:i+50]
        details=fetch([rows[k][1] for k in keys])
        ensure(set(details)==set(keys) and all(int(v[revision_key])==rows[k][0] for k,v in details.items()),'detail identities or revisions differ from the selected vouchers')
        merged.update(details)
    return merged,len(dirty)


def by_posting_day(rows,scope,read):
    by_id={r[1]:(key,r[2]) for key,r in rows.items()}
    cache={}
    def fetch(ids):
        wanted=[by_id[i] for i in ids]
        for day in sorted({day for _,day in wanted}):
            if day not in cache:
                records=read(dict(scope,from_date=day,to_date=day))
                expected={k:r[0] for k,r in rows.items() if r[2]==day}
                actual={k:int(v.get('alter_id',v.get('alterid'))) for k,v in records.items()}
                ensure(actual==expected,'posting-day detail and indexed revisions disagree')
                cache[day]=records
        return {k:cache[day][k] for k,day in wanted}
    return fetch


def stock(reader,cfg,saved,verify_dependencies=False,*,weekly_index=False,compact_index=False):
    import seasonal_tally as st
    import tally_reports as api
    start,end=cfg['from_date'],cfg['to_date']
    spans=st.week_chunks(start,end) if weekly_index else [(start,end)]
    rows={}
    master_ids=set()
    eligible={}
    index_kind='SeasonCompactIndex' if compact_index else 'SeasonRevisionIndex'
    for first,last in spans:
        span=dict(cfg,from_date=first,to_date=last)
        indexed=index(reader,index_kind,span)
        owners=st.census(reader.fetch('SeasonCensus',span),span,api,require_lines=False)['vouchers']
        ensure(indexed.keys()==owners.keys(),f'stock membership census differs for {first} through {last}')
        ids={row[1] for row in indexed.values()}
        ensure(not (rows.keys() & indexed.keys() or master_ids & ids),'duplicate stock identity across date ranges')
        rows.update(indexed)
        master_ids.update(ids)
        if verify_dependencies and saved and (indexed or not weekly_index):
            candidates={key:saved[key] for key in indexed if key in saved}
            if candidates or not weekly_index:
                eligible.update(reusable_stock(reader,span,candidates,owners))
    if verify_dependencies and saved:
        saved=eligible
    def detail(scope):
        counts=st.census(reader.fetch('SeasonCensus',scope),scope,api,require_lines=False)
        counts['ledgers']=st.line_counts(reader.fetch('SeasonLedgerCensus',scope),counts['vouchers'],api,ledger=True,defer_empty=True)
        counts['items']=st.line_counts(reader.fetch('SeasonItemCensus',scope),counts['vouchers'],api)
        return st.parse(reader.fetch('SeasonReport',scope),scope,counts,api)
    return merge(rows,saved,'alterid',by_posting_day(rows,cfg,detail))


def referenced_roles(reader,cfg,records,roles,dealers):
    names={line['ledger_name'] for v in records.values() for line in v['entry_evidence']
           if line['ledger_guid'] not in dealers and line['ledger_guid'] not in roles}
    names=sorted(n for n in names if n and not any(c in n for c in ('"',chr(13),chr(10),chr(0))))
    import tally_reports as api
    for i in range(0,len(names),24):
        batch=names[i:i+24]
        reply=reader.fetch('MoneyLedgerRoles',dict(cfg,_named_roles=batch))
        ensure(set(reply)=={'r'+str(j) for j in range(len(batch))},'named ledger response incomplete')
        for j,name in enumerate(batch):
            row=reply['r'+str(j)]
            if isinstance(row,list):
                ensure(len(row)==1,'duplicate ledger role')
                row=row[0]
            key=api.scalar(row,'guid')
            if key:
                roles[key]=(api.scalar(row,'name',True),api.yesno(api.scalar(row,'dealer',True),'dealer'),api.yesno(api.scalar(row,'cash',True),'cash'))
    return roles


def collections(reader,cfg,baseline,current,previous,report,store):
    import tally_reports as api
    import tally_ledger_reconcile as money
    from app_collections import leg,reference,normalize_history,same_source
    a,b=cfg['_receipt_from'],cfg['_receipt_to']
    ensure(a==baseline['coverage_from'] and b>=baseline['coverage_to'],'collection period does not extend the saved source')
    directory=reader.masters(cfg['verified_guid'])
    dealers=directory['ledgers']
    scope=dict(cfg,from_date=a,to_date=b)
    old=baseline['source_evidence']
    if a==baseline['coverage_from'] and b==baseline['coverage_to'] and all(previous[k]==current[k] for k in ('masters','vouchers')):
        directory.pop('ledger_signature',None)
        report['read_path']='saved_month_unchanged_checkpoint'
        return dict(directory,source_evidence=old,mode='receipts',coverage_from=a,coverage_to=b)
    history_eligible=old['histories']
    eligible=old['monthly']
    if previous['masters']!=current['masters']:
        with store.db() as db:
            roles=saved_roles(db,cfg,current)
        referenced_roles(reader,scope,dict(history_eligible,**eligible),roles,dealers)
        eligible=reuse_by_role(eligible,roles,dealers)
        history_eligible=reuse_by_role(history_eligible,roles,dealers)
    monthly={}
    slices=[]
    count=0
    scan_scope=scope
    if previous['masters']==current['masters'] and previous['vouchers']==current['vouchers'] and b>baseline['coverage_to']:
        from datetime import date,timedelta
        monthly.update(old['monthly'])
        slices.extend(old['source_slices'])
        scan_scope=dict(scope,from_date=(date.fromisoformat(baseline['coverage_to'])+timedelta(days=1)).isoformat())
    master_only=(previous['vouchers']==current['vouchers'] and b==baseline['coverage_to'])
    if master_only:
        monthly.update(eligible)
        for k,v in list(monthly.items()):
            if v['family']!='receipt':
                monthly[k]=dict(v,dealer_context={line['ledger_guid']:{f:dealers[line['ledger_guid']][f] for f in ('name','parent')} for line in v['rows']})
        slices.extend(old['source_slices'])
        plans=[]
        if set(monthly)!=set(old['monthly']):
            # Resolve live MasterIDs only for slices containing changed ledger roles.
            for item in old['source_slices']:
                keys={k for k,v in old['monthly'].items() if item['start']<=v['date']<=item['end']}
                if keys-monthly.keys():
                    plans.append((dict(scope,from_date=item['start'],to_date=item['end']),len(keys)))
                    for k in keys:monthly.pop(k,None)
                    slices.remove(item)
    else:
        plans=money.plan_slices(reader,scan_scope,api)
    for part,n in plans:
        rows=index(reader,'MoneyRevisionIndex',part)
        if master_only:
            expected={k:int(v['alter_id']) for k,v in old['monthly'].items() if part['from_date']<=v['date']<=part['to_date']}
            ensure(expected=={k:r[0] for k,r in rows.items()},'saved voucher membership differs under unchanged revision')
        ensure(len(rows)==n and not monthly.keys() & rows.keys(),'money membership census differs')
        def detail(selected):
            _,records,_=money.read_month(reader,selected,dealers,api,known_count=sum(r[2]==selected['from_date'] for r in rows.values()),repeat=False)
            for v in records.values():
                if v['family']!='receipt':
                    v['dealer_context']={line['ledger_guid']:{k:dealers[line['ledger_guid']][k] for k in ('name','parent')} for line in v['rows']}
            return records
        records,changed=merge(rows,eligible,'alter_id',by_posting_day(rows,part,detail))
        count+=changed
        for k,v in list(records.items()):
            if v['family']!='receipt':
                records[k]=dict(v,dealer_context={line['ledger_guid']:{f:dealers[line['ledger_guid']][f] for f in ('name','parent')} for line in v['rows']})
        monthly.update(records)
        slices.append(dict(start=part['from_date'],end=part['to_date'],voucher_count=n,line_count=sum(len(v['entry_evidence']) for v in records.values())))
    # Cheque presentment histories have separate coverage before the month.
    parties={leg(v,-1)[0] for v in monthly.values() if leg(v,-1) and reference(v,True)}
    def gather(history_reader, group):
        histories={}
        for pid in sorted(group):
            party=dealers[pid]
            history_scope=dict(scope,from_date=cfg['from_date'],_party_guid=pid,_party_name=party['name'])
            rows=index(history_reader,'HistoryRevisionIndex',history_scope)
            import tally_receipts as receipts
            counts=receipts.voucher_entry_counts(history_reader.fetch('HistoryVoucherEntryCensus',history_scope),api)
            ensure(set(rows)==set(counts) and len(rows)<=money.history.MAX_VOUCHERS,'cheque-history membership differs')
            def history_detail(selected):
                return money.history.read(history_reader,selected,party,api)
            found,_=merge(rows,history_eligible,'alter_id',by_posting_day(rows,history_scope,history_detail))
            for k,v in found.items():
                ensure(k not in monthly or same_source(monthly[k],v),'cheque history disagrees with the collections register')
                ensure(k not in histories or same_source(histories[k],v),'cheque histories disagree')
                histories[k]=normalize_history(v,monthly.get(k))
        return histories
    old_parties={leg(v,-1)[0] for v in old['monthly'].values() if leg(v,-1) and reference(v,True)}
    if parties==old_parties and b==baseline['coverage_to'] and current['vouchers']==previous['vouchers'] and history_eligible.keys()==old['histories'].keys():
        histories=old['histories']
    elif parties and hasattr(reader,'run_history_batch'):
        histories=reader.run_history_batch(gather,parties,scope,2)
    else:
        histories=gather(reader,parties)
    directory.pop('ledger_signature',None)
    report['read_path']=(f'saved_month_master_check_{count}_voucher_details' if master_only else f'voucher_merge_{count}_changed_details')
    evidence=dict(old,monthly=monthly,histories=histories,source_slices=slices,history_party_count=len(parties),money_entry_count=sum(x['line_count'] for x in slices))
    return dict(directory,source_evidence=evidence,mode='receipts',coverage_from=a,coverage_to=b)


def role_request(cfg,api):
    name='SCMoneyLedgerRoles'
    group=api.tdl_literal(cfg['dealer_group'])
    batch=cfg['_named_roles']
    ensure(0<len(batch)<=24,'invalid ledger lookup batch')
    control=name+'Control'
    defs=[api.definition(control,'Collection',[{'List':'"SCOne"'}])]
    parts=[]
    for i,ledger in enumerate(batch):
        n=api.tdl_literal(ledger)
        part=name+str(i)
        parts.append(part)
        defs+=api.part(part,'r'+str(i),control,dict(guid='$GUID:Ledger:'+n,name='$Name:Ledger:'+n,
            dealer=api.flag('$$IsLedOfGrp:'+n+':'+group),
            cash=api.flag('$$IsCashLedger:'+n+' OR $$IsLedOfGrp:'+n+':$$GroupBank OR $$IsLedOfGrp:'+n+':$$GroupBankOD')))
    defs.extend([api.definition(name,'Report',[{'Form':name+'Form'},{'Plain JSON':'Yes'},{'Export Empty Fields':'Yes'}]),
                 api.definition(name+'Form','Form',[{'Parts':','.join(parts)}])])
    body=dict(static_variables=[dict(name='svExportFormat',value='jsonex'),dict(name='svCurrentCompany',value=cfg['company'])],tdlmessage=[dict(definitions=defs)])
    return {'Content-Type':'application/json;charset=utf-8','version':'1','tallyrequest':'Export','type':'Data','id':name,'Connection':'close'},b'\xef\xbb\xbf'+json.dumps(body,ensure_ascii=False).encode()


def saved_roles(db,cfg,current):
    import actual_refresh
    roles={}
    rows=db.execute("""SELECT s.payload,t.digest FROM collection_sources s JOIN actual_refresh_stages t
        ON t.run_id=s.run_id AND t.module='collections' AND t.company=s.company
        WHERE t.root=? AND s.company=? AND s.run_id IN
        (SELECT max(run_id) FROM collection_sources WHERE company=? AND json_extract(scope,'$.dealer_group')=?
        GROUP BY month) AND json_extract(s.payload,'$.collection_source_boundary.masters')=?""",
        (cfg['dealer_group'],cfg['verified_guid'],cfg['verified_guid'],cfg['dealer_group'],current['masters']))
    for blob,digest in rows:
        snapshot=json.loads(blob)
        ensure(actual_refresh.digest(actual_refresh.encoded(snapshot))==digest,'saved ledger evidence integrity failed')
        marker=snapshot['collection_source_boundary']
        if marker['guid']!=current['guid'] or marker['name']!=current['name'] or marker['vouchers']>current['vouchers']:continue
        for bucket in ('monthly','histories'):
            for voucher in snapshot['source_evidence'][bucket].values():
                for line in voucher['entry_evidence']:
                    key=line['ledger_guid']
                    role=(line['ledger_name'],line['dealer'],line['cash_bank'])
                    if key in roles and roles[key]!=role:roles[key]=None
                    else:roles[key]=role
    return roles


def reuse_by_role(saved,roles,dealers):
    def verified(line):
        key=line['ledger_guid']
        if key in dealers:
            return line['dealer'] and not line['cash_bank'] and line['ledger_name']==dealers[key]['name']
        return not line['dealer'] and roles.get(key)==(line['ledger_name'],False,line['cash_bank'])
    return {k:v for k,v in saved.items() if v['entry_evidence'] and all(verified(line) for line in v['entry_evidence'])}


def stock_dependency_request(cfg,api):
    headers,raw=api.build_request('SeasonReport',cfg)
    body=json.loads(raw.decode('utf-8-sig'))
    defs=body['tdlmessage'][0]['definitions']
    for d in defs:
        typ,name=d['metadata']['type'],d['metadata']['name']
        attrs=d['attributes']
        if typ=='Collection':
            for attr in attrs:
                if 'Fetch' in attr:
                    attr['Fetch']=','.join(f for f in attr['Fetch'].split(',') if not any(x in f for x in ('Amount','Qty')))
        if typ=='Line':
            fields=next((x for x in attrs if 'Fields' in x),None)
            if fields:
                cols=fields['Fields'].split(',')
                keep=('guid','name','unit') if name.endswith(('LedgersLine','ItemsLine')) else ('guid','party','kind','number','family') if name.endswith('VouchersLine') else ()
                if keep:
                    prefix=name[:-4]
                    fields['Fields']=','.join(col for col in cols if col[len(prefix):] in keep)
    return headers,b'\xef\xbb\xbf'+json.dumps(body,ensure_ascii=False).encode()


def reusable_stock(reader,scope,saved,owners):
    import seasonal_tally as st
    import tally_reports as api
    data=reader.fetch('SeasonDependencies',scope)
    st.envelope(data,'SeasonReport',scope,api)
    signatures={}
    for raw in st.rows(data,'sc7vouchers'):
        r=api.record(raw,{'guid','party','kind','number','family'},'stock master references')
        key=r.pop('guid')
        ensure(key not in signatures,'duplicate stock dependency owner')
        signatures[key]=(r,[],[])
    ensure(set(signatures)==set(owners),'stock dependency owner list incomplete')
    for tag in ('ledgers','items'):
        for raw in st.rows(data,'sc7'+tag):
            fields={'guid','name','unit'} if tag=='items' else {'guid','name'}
            r=api.record(raw,fields,'stock master dependency')
            ensure(r['guid'] in signatures,'orphan stock dependency')
            ref=signatures[r['guid']]
            if tag=='items':ref[2].append((r['name'],r['unit']))
            else:ref[1].append(r['name'])
    return {k:v for k,v in saved.items() if k in signatures and signatures[k]==(
        {f:v[f] for f in ('party','kind','number','family')},[r['name'] for r in v['ledgers']],[(r['name'],r['unit']) for r in v['items']])}

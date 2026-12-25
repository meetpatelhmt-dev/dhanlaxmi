"""Qualified native receipt-only extraction. No storage, payments, bills or inventory."""
import json
from datetime import date,timedelta
MAX_VOUCHERS=500
MAX_ENTRIES=2000
FIELDS={'guid','alterid','date','kind','number','cancelled','optional','postdated','deleted','amount','amountzero','amountdr','entrycount'}

def request(kind,cfg,api,family='receipt'):
    try:
        start=date.fromisoformat(cfg['from_date']);end=date.fromisoformat(cfg['to_date'])
        if start>end or start.strftime('%Y-%m')!=end.strftime('%Y-%m') or (end-start).days>30:raise ValueError()
    except (ValueError,KeyError,TypeError):raise api.ConnectorError('Receipt scope must be within one calendar month.')
    # Reuse proven definitions without relaxing the production one-day guard.
    if family not in ('receipt','payment'):raise api.ConnectorError('Unsupported collection family.')
    headers,raw=api.build_request('ReceiptEntries' if family=='receipt' else 'PaymentEntries',dict(cfg,to_date=cfg['from_date']))
    body=json.loads(raw.decode('utf-8-sig'));defs=body['tdlmessage'][0]['definitions']
    for variable in body['static_variables']:
        if variable['name']=='svToDate':variable['value']=cfg['to_date'].replace('-','')
    for definition in defs:
        if definition['metadata']['type']=='Field' and definition['metadata']['name'].endswith('Metatodate'):
            for attr in definition['attributes']:
                if 'Set As' in attr:attr['Set As']=api.tdl_literal(cfg['to_date'])
    source=next(d for d in defs if d['metadata']['type']=='Collection' and d['metadata']['name'].endswith('Source'))
    for a in source['attributes']:
        if 'Max' in a:a['Max']=str(MAX_VOUCHERS+1)
        # Retain bounded ledger detail for the entry walk.
        if 'Fetch' in a and kind in ('ReceiptCensus','EntryCensus'):a['Fetch']='GUID'
    for d in defs:
        if d['metadata']['type']=='Collection' and d['metadata']['name'].endswith('Entries'):
            for a in d['attributes']:
                if 'Max' in a:a['Max']=str(MAX_ENTRIES+1)
    if kind=='ReceiptCensus':
        attrs=[a for a in source['attributes'] if 'Fetch' not in a]+[{'Fetch':'GUID'},{'Native Method':'GUID'}]
        source['attributes']=attrs;name=source['metadata']['name'];summary=name+'Census'
        body['fetch_List']=['GUID']
        body['tdlmessage']=[{'definitions':[source,api.definition(summary,'Collection',[
            {'Source Collection':name},{'By':'sc7bucket : "all"'},
            {'Aggr Compute':'sc7count : Sum : 1'},{'Native Method':'sc7bucket,sc7count'}])]}]
        headers=dict(headers,type='Collection',id=summary)
    elif kind=='EntryCensus':
        name=source['metadata']['name'];walk=name+'EntryCensus';summary=walk+'Summary'
        source['attributes']=[a for a in source['attributes'] if 'Fetch' not in a]+[{'Fetch':'AllLedgerEntries.LedgerName'}]
        body['fetch_List']=['LedgerName']
        body['tdlmessage']=[{'definitions':[source,
            api.definition(walk,'Collection',[{'Source Collection':name},{'Walk':'AllLedgerEntries'},
                {'Fetch':'LedgerName'},{'Keep Source':'().'},{'Max':str(MAX_ENTRIES+1)}]),
            api.definition(summary,'Collection',[{'Source Collection':walk},{'By':'sc7bucket : "all"'},
                {'Aggr Compute':'sc7count : Sum : 1'},{'Native Method':'sc7bucket,sc7count'}])]}]
        headers=dict(headers,type='Collection',id=summary)
    elif kind=='VoucherEntryCensus':
        name=source['metadata']['name'];summary=name+'PerVoucher';var=name+'OwnerGuid'
        source['attributes']=[a for a in source['attributes'] if 'Fetch' not in a]+[{'Fetch':'GUID,AllLedgerEntries.LedgerName'}]
        body['fetch_List']=['sc7voucher','sc7count']
        body['tdlmessage']=[{'definitions':[source,
            api.definition(summary,'Collection',[{'Source Collection':name},
                {'Source Var':var+' : String : $GUID'},{'Walk':'AllLedgerEntries'},
                {'By':'sc7voucher : ##'+var},{'Aggr Compute':'sc7count : Sum : 1'},
                {'Native Method':'sc7voucher,sc7count'},{'Keep Source':'().'},{'Max':str(MAX_VOUCHERS+1)}])]}]
        headers=dict(headers,type='Collection',id=summary)
    elif kind=='ReceiptReport':
        pass
        # Extend voucher header fields; retain the separately bounded ledger walk.
        for attr in source['attributes']:
            if 'Fetch' in attr:attr['Fetch']+=',Amount'
        line=next(d for d in defs if d['metadata']['type']=='Line' and d['metadata']['name'].endswith('RowsLine'))
        prefix=line['metadata']['name'][:-4]
        columns={'amount':'If $Amount = 0 Then "0.00" Else $$String:$Amount',
            'amountzero':api.flag('$Amount = 0'),'amountdr':api.flag('$$IsDr:$Amount')}
        if cfg.get('_reversal_evidence'):
            for attr in source['attributes']:
                if 'Fetch' in attr:attr['Fetch']+=',Narration'
            columns['narration']='$Narration'
        for attr in line['attributes']:
            if 'Fields' in attr:attr['Fields']+=','+','.join(prefix+k for k in columns)
        defs+=api.fields(prefix,columns)
    else:raise api.ConnectorError('Unsupported receipt diagnostic request.')
    return headers,b'\xef\xbb\xbf'+json.dumps(body,ensure_ascii=False,separators=(',',':')).encode()


def census(data,api,limit=MAX_VOUCHERS):
    rows=data.get('collection')
    if not isinstance(rows,list) or len(rows)!=1 or not isinstance(rows[0],dict):
        raise api.ConnectorError('Receipt census is empty or incomplete; zero-activity periods need separate qualification. Saved data retained.')
    if api.scalar(rows[0],'sc7bucket',True)!='all':raise api.ConnectorError('Receipt census marker mismatch.')
    return api.integer(api.scalar(rows[0],'sc7count',True),limit,'independent receipt/entry count',1)


def matches_day(raw,expected):
    # Owner evidence: 2026-11-05 is exported as "5-Nov-26".
    # Compare exact renderings of the requested full-year date. Do not use a
    # locale-dependent parser, numeric date-order guess or two-digit-year pivot.
    chosen=date.fromisoformat(expected)
    months=('Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec')
    tally=str(chosen.day)+'-'+months[chosen.month-1]+'-'+str(chosen.year%100).zfill(2)
    return raw in (expected,expected.replace('-',''),tally)


def period_date(raw,cfg):
    current=date.fromisoformat(cfg['from_date']);end=date.fromisoformat(cfg['to_date'])
    if not 0<=(end-current).days<=30 or current.strftime('%Y-%m')!=end.strftime('%Y-%m'):raise ValueError('One calendar month required.')
    while current<=end:
        iso=current.isoformat()
        if matches_day(raw,iso):return iso
        current+=timedelta(days=1)
    raise ValueError('Voucher outside confirmed period or unsupported date format.')


def manifest(data,cfg,count,api):
    expected={'sc7meta','sc7end','sc7vouchers','sc7entries'}
    if set(data)!=expected:
        raise api.ConnectorError('Receipt header envelope mismatch. REPORT-SHAPE '+json.dumps(api.schema_shape(data,expected),sort_keys=True))
    meta=api.one(data['sc7meta'],api.META_FIELDS,'Receipt metadata')
    values=dict(protocol='SC7REPORT1',companyguid=cfg['verified_guid'],groupname=cfg['dealer_group'],
        scope='PaymentEntries' if cfg.get('_family')=='payment' else 'ReceiptEntries',fromdate=cfg['from_date'],todate=cfg['to_date'])
    if any(meta[k]!=v for k,v in values.items()):raise api.ConnectorError('Receipt company/group/date/protocol mismatch.')
    if api.one(data['sc7end'],{'complete'},'Receipt completion')['complete']!='SC7END1':raise api.ConnectorError('Receipt completion missing.')
    embedded=api.integer(meta['count'],5000,'embedded receipt count')
    rows=data['sc7vouchers']
    if not isinstance(rows,list) or len(rows)!=count:
        raise api.ConnectorError('Receipt count mismatch: expected='+str(count)+', returned='+(str(len(rows)) if isinstance(rows,list) else 'not-an-array')+', embedded='+str(embedded)+'.')
    result={}
    rows=[api.record(row,FIELDS|({'narration'} if cfg.get('_reversal_evidence') else set()),'Receipt header') for row in rows]
    for row in rows:
        guid=row['guid']
        if not guid.strip() or guid in result:raise api.ConnectorError('Missing/duplicate receipt GUID.')
        api.integer(row['alterid'],2147483647,'receipt AlterID')
        try:period_date(row['date'],cfg)
        except ValueError:
            raise api.ConnectorError('Receipt date is outside the selected period or has an unsupported format; no data applied.')
        if not row['kind'].strip() or not row['number'].startswith('v:'):raise api.ConnectorError('Receipt type/number marker missing.')
        flags=[api.yesno(row[key],key) for key in ('cancelled','optional','postdated','deleted')]
        if any(flags):raise api.ConnectorError('Flagged '+('Payment' if cfg.get('_family')=='payment' else 'Receipt')+' vouchers need separate qualification. Last accepted data retained; review cancellation/optional/postdated/deleted status in Tally.')
        api.integer(row['entrycount'],MAX_ENTRIES,'voucher ledger entry count',1)
        api.validate_balance(dict(balance=row['amount'],balancezero=row['amountzero'],balancedr=row['amountdr']))
        result[guid]=row
    return result,embedded


def voucher_entry_counts(data,api):
    rows=data.get('collection')
    if not isinstance(rows,list) or not 1<=len(rows)<=MAX_VOUCHERS:
        raise api.ConnectorError('Per-voucher entry census missing, empty or over limit.')
    result={}
    for row in rows:
        if not isinstance(row,dict):raise api.ConnectorError('Per-voucher census row is not an object.')
        guid=api.scalar(row,'sc7voucher',True)
        if not guid or guid in result:raise api.ConnectorError('Missing/duplicate per-voucher census GUID.')
        result[guid]=api.integer(api.scalar(row,'sc7count',True),MAX_ENTRIES,'per-voucher independent entry count',1)
    if sum(result.values())>MAX_ENTRIES:raise api.ConnectorError('Per-voucher entry census exceeds total limit.')
    return result


def details(data,cfg,count,entrycount,dealers,api,per_voucher=None):
    headers,embedded=manifest(data,cfg,count,api)
    if per_voucher is None or set(per_voucher)!=set(headers) or any(type(n) is not int or not 1<=n<=MAX_ENTRIES for n in per_voucher.values()) or sum(per_voucher.values())!=entrycount:
        raise api.ConnectorError('Independent per-voucher entry census disagrees with voucher identities/global entry census.')
    entries=data['sc7entries']
    if not isinstance(entries,list) or len(entries)!=entrycount or len(entries)>MAX_ENTRIES:
        raise api.ConnectorError('Ledger detail rows disagree with independent entry census.')
    entries=[api.record(r,api.ENTRY_FIELDS,'Receipt ledger line') for r in entries]
    linked={key:0 for key in headers}
    for row in entries:
        if row['voucherguid'] not in linked:raise api.ConnectorError('Orphan receipt ledger line.')
        linked[row['voucherguid']]+=1
    if linked!=per_voucher:raise api.ConnectorError('Returned ledger lines disagree with independent PER-VOUCHER counts.')
    # Preserve original headers, including their evidenced non-authoritative
    # entrycount field. The pure accounting helper receives a separate copy
    # using the independently gathered census, never counts inferred from rows.
    normalized=[dict(h,date=period_date(h['date'],cfg),entrycount=str(per_voucher[key])) for key,h in headers.items()]
    directory={key:dict(row,dealer=True,cash=False) for key,row in dealers.items()}
    vouchers,_=api.collection_vouchers(normalized,entries,'PaymentEntries' if cfg.get('_family')=='payment' else 'ReceiptEntries',directory,cfg['from_date'],cfg['to_date'])
    if cfg.get('_reversal_evidence'):
        for key,v in vouchers.items():
            h=headers[key];v['narration']=h['narration']
            v['source_amount']=abs(api.validate_balance(dict(balance=h['amount'],balancezero=h['amountzero'],balancedr=h['amountdr'])))
    signature=sorted(tuple(r[k] for k in sorted(api.ENTRY_FIELDS)) for r in entries)
    return headers,vouchers,signature,embedded



def read(reader,cfg,dealers,api):
    before=census(reader.fetch('ReceiptCensus',cfg),api)
    linecount=census(reader.fetch('EntryCensus',cfg),api,MAX_ENTRIES)
    per_voucher=voucher_entry_counts(reader.fetch('VoucherEntryCensus',cfg),api)
    if len(per_voucher)!=before or sum(per_voucher.values())!=linecount:
        raise api.ConnectorError('Independent receipt and ledger censuses disagree; no data applied.')
    headers,vouchers,signature,_=details(reader.fetch('ReceiptReport',cfg),cfg,before,linecount,dealers,api,per_voucher)
    repeated,_,s2,_=details(reader.fetch('ReceiptReport',cfg),cfg,before,linecount,dealers,api,per_voucher)
    if headers!=repeated or signature!=s2:raise api.ConnectorError('Receipt identities/revisions/amounts/ledger attribution changed; no data applied.')
    if voucher_entry_counts(reader.fetch('VoucherEntryCensus',cfg),api)!=per_voucher or census(reader.fetch('EntryCensus',cfg),api,MAX_ENTRIES)!=linecount or census(reader.fetch('ReceiptCensus',cfg),api)!=before:
        raise api.ConnectorError('Receipt source counts changed during read; no data applied.')
    amount=sum(abs(api.validate_balance(dict(balance=h['amount'],balancezero=h['amountzero'],balancedr=h['amountdr']))) for h in headers.values())
    outside=[key for key,v in vouchers.items() if not v['rows']]
    outside_amount=sum(abs(api.validate_balance(dict(balance=headers[key]['amount'],balancezero=headers[key]['amountzero'],balancedr=headers[key]['amountdr']))) for key in outside)
    summary=dict(voucher_count=before,entry_count=linecount,voucher_amount=amount,
        dealer_receipts=sum(r['amount'] for v in vouchers.values() for r in v['rows'] if r['category']=='receipt'),
        outside_scope_vouchers=len(outside),outside_scope_amount=outside_amount,
        review_lines=sum(r['category']=='adjustment' for v in vouchers.values() for r in v['rows']),
        coverage_from=cfg['from_date'],coverage_to=cfg['to_date'])
    return vouchers,summary

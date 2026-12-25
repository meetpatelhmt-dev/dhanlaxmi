"""Indexed, bounded party ledger history. No storage or application initialization."""
import copy
import json
from datetime import date,timedelta
MAX_VOUCHERS=100
MAX_LINES=1000
KIND_MAP={'HistoryCensus':'ReceiptCensus','HistoryEntryCensus':'EntryCensus','HistoryVoucherEntryCensus':'VoucherEntryCensus','HistoryReport':'ReceiptReport'}
KINDS=tuple(KIND_MAP)

def request(kind,cfg,api):
    start=date.fromisoformat(cfg['from_date']);end=date.fromisoformat(cfg['to_date'])
    if kind not in KINDS or not cfg.get('_party_guid') or not cfg.get('_party_name') or not 0<=(end-start).days<=365:raise api.ConnectorError('Only bounded selected-party history review is permitted.')
    # Reuse the live-qualified ledger subtype / source-variable entry walk.
    headers,raw=api.build_request(KIND_MAP[kind],dict(cfg,to_date=cfg['from_date'],_reversal_evidence=True))
    body=json.loads(raw.decode('utf-8-sig'));defs=body['tdlmessage'][0]['definitions']
    for v in body['static_variables']:
        if v['name']=='svToDate':v['value']=cfg['to_date'].replace('-','')
    source=next(d for d in defs if d['metadata']['type']=='Collection' and d['metadata']['name'].endswith('Source'))
    source['attributes']=[a for a in source['attributes'] if 'Belongs To' not in a]
    for a in source['attributes']:
        if 'Type' in a:a['Type']='Vouchers : Ledger'
        if 'Child Of' in a:a['Child Of']=api.tdl_literal(cfg['_party_name'])
    for d in defs:
        for a in d['attributes']:
            if 'Max' in a:a['Max']=str(MAX_LINES+1 if any('Walk' in b for b in d['attributes']) and kind!='HistoryVoucherEntryCensus' else MAX_VOUCHERS+1)
        if d['metadata']['type']=='Field':
            for a in d['attributes']:
                if 'Set As' in a and d['metadata']['name'].endswith('Metatodate'):a['Set As']=api.tdl_literal(cfg['to_date'])
                if 'Set As' in a and d['metadata']['name'].endswith('Metascope'):a['Set As']='"PartyReturnHistory"'
    if kind=='HistoryReport':
        line=next(d for d in defs if d['metadata']['type']=='Line' and d['metadata']['name'].endswith('MetaLine'))
        prefix=line['metadata']['name'][:-4]
        columns=dict(ledgerguid='$GUID:Ledger:'+api.tdl_literal(cfg['_party_name']),ledgername='$Name:Ledger:'+api.tdl_literal(cfg['_party_name']))
        next(a for a in line['attributes'] if 'Fields' in a)['Fields']+=','+','.join(prefix+k for k in columns)
        defs+=api.fields(prefix,columns)
    return headers,b'\xef\xbb\xbf'+json.dumps(body,ensure_ascii=False,separators=(',',':')).encode()


def date_aliases(cfg,api):
    start=date.fromisoformat(cfg['from_date']);end=date.fromisoformat(cfg['to_date'])
    if not 0<=(end-start).days<=365:raise api.ConnectorError('Party-history date scope exceeds one year.')
    months=('Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec');out={}
    while start<=end:
        iso=start.isoformat()
        for raw in (iso,iso.replace('-',''),str(start.day)+'-'+months[start.month-1]+'-'+str(start.year%100).zfill(2)):out[raw]=iso
        start+=timedelta(days=1)
    return out


def parse(data,cfg,count,linecount,counts,api):
    import tally_receipts as receipts
    if set(data)!={'sc7meta','sc7end','sc7vouchers','sc7entries'}:raise api.ConnectorError('Party-history envelope mismatch.')
    meta=api.one(data['sc7meta'],api.META_FIELDS|{'ledgerguid','ledgername'},'Party metadata')
    expected=dict(protocol='SC7REPORT1',companyguid=cfg['verified_guid'],groupname=cfg['dealer_group'],scope='PartyReturnHistory',fromdate=cfg['from_date'],todate=cfg['to_date'],ledgerguid=cfg['_party_guid'],ledgername=cfg['_party_name'])
    if any(meta[k]!=v for k,v in expected.items()):raise api.ConnectorError('Live party/company/root/date identity differs from selected history.')
    if api.one(data['sc7end'],{'complete'},'History completion')['complete']!='SC7END1':raise api.ConnectorError('Party-history completion missing.')
    api.integer(meta['count'],10000,'embedded non-authoritative count')
    if not isinstance(data['sc7vouchers'],list) or len(data['sc7vouchers'])!=count or set(counts)==set():raise api.ConnectorError('Party voucher count/census mismatch.')
    aliases=date_aliases(cfg,api);headers={}
    for raw in data['sc7vouchers']:
        h=api.record(raw,receipts.FIELDS|{'narration'},'Party header');key=h['guid']
        if not key or key in headers or h['date'] not in aliases or not h['kind'] or not h['number'].startswith('v:'):raise api.ConnectorError('Duplicate/missing party voucher identity, date or type.')
        flags={k:api.yesno(h[k],k) for k in ('cancelled','optional','postdated','deleted')}
        api.integer(h['entrycount'],MAX_LINES,'non-authoritative header entry count')
        source_amount=api.validate_balance(dict(balance=h['amount'],balancezero=h['amountzero'],balancedr=h['amountdr']))
        headers[key]=dict(guid=key,date=aliases[h['date']],kind=h['kind'],number=h['number'][2:],alter_id=str(api.integer(h['alterid'],2147483647,'AlterID')),narration=h['narration'],inactive=any(flags.values()),source_flags=flags,source_amount=abs(source_amount),entry_evidence=[])
    if set(headers)!=set(counts) or sum(counts.values())!=linecount:raise api.ConnectorError('Independent voucher entry counts/identities disagree.')
    if not isinstance(data['sc7entries'],list) or len(data['sc7entries'])!=linecount:raise api.ConnectorError('Independent ledger count mismatch.')
    identity={};names={}
    for raw in data['sc7entries']:
        r=api.record(raw,api.ENTRY_FIELDS,'History ledger');key=r['voucherguid']
        if key not in headers or not r['ledgerguid'] or not r['ledgername']:raise api.ConnectorError('Missing/orphan party ledger identity.')
        dealer=api.yesno(r['dealer'],'dealer');bank=api.yesno(r['cash'],'cash')
        value=api.validate_balance(dict(balance=r['amount'],balancezero=r['amountzero'],balancedr=r['amountdr']))
        ident=(r['ledgername'],dealer,bank)
        if r['ledgerguid'] in identity and identity[r['ledgerguid']]!=ident or r['ledgername'] in names and names[r['ledgername']]!=r['ledgerguid']:raise api.ConnectorError('Ledger identity or flags changed within history.')
        if dealer and bank:raise api.ConnectorError('Ambiguous dealer/bank identity.')
        identity[r['ledgerguid']]=ident;names[r['ledgername']]=r['ledgerguid']
        headers[key]['entry_evidence'].append(dict(ledger_guid=r['ledgerguid'],ledger_name=r['ledgername'],amount=value,dealer=dealer,cash_bank=bank))
    for key,v in headers.items():
        if len(v['entry_evidence'])!=counts[key] or sum(x['amount'] for x in v['entry_evidence'])!=0:raise api.ConnectorError('History voucher count or balancing failed.')
        if not any(x['ledger_guid']==cfg['_party_guid'] and x['ledger_name']==cfg['_party_name'] for x in v['entry_evidence']):raise api.ConnectorError('Voucher lacks the exact selected party identity.')
        v['entry_evidence']=sorted(v['entry_evidence'],key=lambda x:json.dumps(x,sort_keys=True))
    return headers


def read(reader,cfg,party,api):
    import tally_receipts as receipts
    scope=dict(cfg,_party_guid=party['guid'],_party_name=party['name'])
    count=receipts.census(reader.fetch('HistoryCensus',scope),api,MAX_VOUCHERS)
    lines=receipts.census(reader.fetch('HistoryEntryCensus',scope),api,MAX_LINES)
    counts=receipts.voucher_entry_counts(reader.fetch('HistoryVoucherEntryCensus',scope),api)
    if len(counts)!=count or sum(counts.values())!=lines:raise api.ConnectorError('Party-history independent counts disagree.')
    first=parse(reader.fetch('HistoryReport',scope),scope,count,lines,counts,api)
    second=parse(reader.fetch('HistoryReport',scope),scope,count,lines,counts,api)
    if first!=second:raise api.ConnectorError('Party history changed during reconciliation; no data applied.')
    if receipts.voucher_entry_counts(reader.fetch('HistoryVoucherEntryCensus',scope),api)!=counts or receipts.census(reader.fetch('HistoryEntryCensus',scope),api,MAX_LINES)!=lines or receipts.census(reader.fetch('HistoryCensus',scope),api,MAX_VOUCHERS)!=count:
        raise api.ConnectorError('Party-history counts changed during reconciliation; no data applied.')
    return first


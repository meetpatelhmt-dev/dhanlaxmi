"""Party collection reconciliation from bounded money ledger movements and history.

Receipt/Payment/Journal/Contra families are indexed and united for one month.
Non-cash sales/CNs/returns affect the independently read closing balances, never
collections. Earlier histories are automatic and limited to cheque-return parties.
"""
import copy
import json
import re
from collections import Counter,defaultdict
from datetime import datetime,date,timedelta
import tally_receipts as receipts
import tally_reversals as old
import tally_party_history as history

FEED='party-ledger-v3'
MAX_VOUCHERS=2000
MAX_LINES=8000
MAX_HISTORY_PARTIES=8
MAX_SLICE_VOUCHERS=500
MAX_SLICES=6
KINDS={'MoneyCensus':'ReceiptCensus','MoneyEntryCensus':'EntryCensus',
       'MoneyVoucherEntryCensus':'VoucherEntryCensus','MoneyReport':'ReceiptReport'}
FAMILIES={'receipt':'$$VchTypeReceipt','payment':'$$VchTypePayment','journal':'$$VchTypeJournal','contra':'$$VchTypeContra'}


def request(kind,cfg,api):
    headers,raw=receipts.request(KINDS[kind],dict(cfg,_reversal_evidence=True),api)
    body=json.loads(raw.decode('utf-8-sig'));defs=body['tdlmessage'][0]['definitions']
    source=next(d for d in defs if d['metadata']['type']=='Collection' and d['metadata']['name'].endswith('Source'))
    children=[]
    for family,root in FAMILIES.items():
        name=source['metadata']['name']+family.title();attrs=copy.deepcopy(source['attributes'])
        for attr in attrs:
            if 'Child Of' in attr:attr['Child Of']=root
            if 'Max' in attr:attr['Max']='501'
        attrs+=[{'Compute':'sc7family : '+api.tdl_literal(family)}]
        children.append(api.definition(name,'Collection',attrs))
    source['attributes']=[{'Collection':','.join(d['metadata']['name'] for d in children)}, {'Max':str(MAX_VOUCHERS+1)}]
    defs.extend(children)
    for d in defs:
        if d['metadata']['type']=='Collection' and d['metadata']['name'].endswith('Entries'):
            for attr in d['attributes']:
                if 'Max' in attr:attr['Max']=str(MAX_LINES+1)
        if d['metadata']['type']=='Field' and d['metadata']['name'].endswith('Metascope'):
            next(a for a in d['attributes'] if 'Set As' in a)['Set As']='"MoneyEntries"'
    if kind=='MoneyReport':
        line=next(d for d in defs if d['metadata']['type']=='Line' and d['metadata']['name'].endswith('RowsLine'))
        prefix=line['metadata']['name'][:-4]
        next(a for a in line['attributes'] if 'Fields' in a)['Fields']+=','+prefix+'family'
        defs+=api.fields(prefix,{'family':'$sc7family'})
    return headers,b'\xef\xbb\xbf'+json.dumps(body,ensure_ascii=False,separators=(',',':')).encode()


def census(data,api,limit):
    rows=data.get('collection')
    if not isinstance(rows,list) or len(rows)!=1 or api.scalar(rows[0],'sc7bucket',True)!='all':raise api.ConnectorError('Independent money-ledger census missing; empty summaries are not guessed as zero.')
    return api.integer(api.scalar(rows[0],'sc7count',True),limit,'money-ledger count',0)


def per_counts(data,api):
    rows=data.get('collection');out={}
    if not isinstance(rows,list) or not 0<=len(rows)<=MAX_VOUCHERS:raise api.ConnectorError('Money per-voucher census missing/over limit.')
    for row in rows:
        key=api.scalar(row,'sc7voucher',True)
        if key in out:raise api.ConnectorError('Duplicate independent voucher identity.')
        out[key]=api.integer(api.scalar(row,'sc7count',True),MAX_LINES,'independent line count',1)
    if sum(out.values())>MAX_LINES:raise api.ConnectorError('Money ledger line limit exceeded.')
    return out


def parse(data,cfg,count,lines,counts,dealers,api):
    if set(data)!={'sc7meta','sc7end','sc7vouchers','sc7entries'}:raise api.ConnectorError('Money-ledger envelope mismatch.')
    meta=api.one(data['sc7meta'],api.META_FIELDS,'Money metadata')
    expected=dict(protocol='SC7REPORT1',companyguid=cfg['verified_guid'],groupname=cfg['dealer_group'],scope='MoneyEntries',fromdate=cfg['from_date'],todate=cfg['to_date'])
    if any(meta[k]!=v for k,v in expected.items()):raise api.ConnectorError('Money-ledger company/root/date mismatch.')
    if api.one(data['sc7end'],{'complete'},'Money completion')['complete']!='SC7END1':raise api.ConnectorError('Money-ledger completion missing.')
    if not isinstance(data['sc7vouchers'],list) or len(data['sc7vouchers'])!=count:raise api.ConnectorError('Money-ledger independent count mismatch.')
    headers={};cancelled_empty={}
    for row in data['sc7vouchers']:
        h=api.record(row,receipts.FIELDS|{'narration','family'},'Money header');key=h['guid']
        if not key or key in headers or h['family'] not in FAMILIES:raise api.ConnectorError('Money-ledger identity/family missing or ambiguous.')
        dt=receipts.period_date(h['date'],cfg)
        flags={k:api.yesno(h[k],k) for k in ('cancelled','optional','postdated','deleted')}
        if any(flags.values()) and (flags!=dict(cancelled=True,optional=False,postdated=False,deleted=False) or key in counts):
            diagnostic=dict(voucher=key,date=dt,number=h['number'],kind=h['kind'],family=h['family'],alterid=h['alterid'],flags=flags)
            raise api.ConnectorError('Flagged money vouchers require separate review; saved financial data retained. MONEY-FLAGS '+json.dumps(diagnostic,ensure_ascii=False,sort_keys=True))
        api.integer(h['alterid'],2147483647,'AlterID');api.integer(h['entrycount'],MAX_LINES,'non-authoritative header count')
        api.validate_balance(dict(balance=h['amount'],balancezero=h['amountzero'],balancedr=h['amountdr']))
        if not h['kind'] or not h['number'].startswith('v:'):raise api.ConnectorError('Money voucher type/number missing.')
        headers[key]=h
        if flags['cancelled']:cancelled_empty[key]=h
    families=Counter(h['family'] for h in headers.values())
    if any(n>500 for n in families.values()):raise api.ConnectorError('One money family exceeds 500 vouchers; truncated data is not accepted.')
    # The independent ledger walk omits an empty cancelled child collection.
    # Its report can emit one explicit blank zero placeholder (failure93).
    # Do not infer a missing active count or remove a real monetary line.
    if set(headers)-set(cancelled_empty)!=set(counts) or set(cancelled_empty)&set(counts) or sum(counts.values())!=lines:
        raise api.ConnectorError('Money per-voucher census identities/counts disagree; cancelled-empty owners must be independently absent.')
    if not isinstance(data['sc7entries'],list):raise api.ConnectorError('Money independent entry census mismatch.')
    entries=[api.record(r,api.ENTRY_FIELDS,'Money ledger line') for r in data['sc7entries']]
    excluded={};real_entries=[]
    for key,h in cancelled_empty.items():
        placeholders=[e for e in entries if e['voucherguid']==key]
        zero=api.validate_balance(dict(balance=h['amount'],balancezero=h['amountzero'],balancedr=h['amountdr']))
        if zero!=0 or len(placeholders)>1:raise api.ConnectorError('Cancelled money voucher is not the qualified empty zero shape; separate review required.')
        for e in placeholders:
            value=api.validate_balance(dict(balance=e['amount'],balancezero=e['amountzero'],balancedr=e['amountdr']))
            if e['ledgerguid']!='' or e['ledgername']!='' or value!=0 or api.yesno(e['dealer'],'entry dealer') or api.yesno(e['cash'],'entry cash/bank'):
                raise api.ConnectorError('Cancelled money voucher contains real or ambiguous ledger detail; separate review required.')
        excluded[key]=dict(guid=key,date=receipts.period_date(h['date'],cfg),kind=h['kind'],number=h['number'][2:],alter_id=h['alterid'],inactive=True,rows=[],family=h['family'],bill_evidence='not_requested',source_flags=dict(cancelled=True,optional=False,postdated=False,deleted=False),cash_bank_net=0,dealer_net=0,entry_evidence=[],narration=h['narration'],source_amount=0,
            source_cancelled_empty=dict(header=copy.deepcopy(h),placeholder_entries=copy.deepcopy(placeholders),independent_owner_census='absent',reason='Explicitly cancelled zero header; no independently counted ledger lines.'))
    real_entries=[e for e in entries if e['voucherguid'] not in cancelled_empty]
    if len(real_entries)!=lines:raise api.ConnectorError('Money independent entry census mismatch.')
    entries=real_entries
    result={};directory={k:dict(v,dealer=True,cash=False) for k,v in dealers.items()}
    # The existing helper validates every identity, signed amount and balancing
    # before economic classifications are assigned. Header Amount is evidence,
    # not the voucher or party total of a multi-party transaction.
    for family in FAMILIES:
        keys={k for k,h in headers.items() if h['family']==family and k not in cancelled_empty}
        hs=[dict(h,date=receipts.period_date(h['date'],cfg),entrycount=str(counts[k])) for k,h in headers.items() if k in keys]
        es=[r for r in entries if r['voucherguid'] in keys]
        vs,_=api.collection_vouchers(hs,es,'ReceiptEntries' if family=='receipt' else 'PaymentEntries',directory,cfg['from_date'],cfg['to_date'])
        for key,v in vs.items():
            h=headers[key];v.update(family=family,narration=h['narration'],source_amount=abs(api.validate_balance(dict(balance=h['amount'],balancezero=h['amountzero'],balancedr=h['amountdr']))))
            for r in v['rows']:r.pop('category',None)
        result.update(vs)
    if len(entries)!=sum(len(v['entry_evidence']) for v in result.values()):raise api.ConnectorError('Orphan money ledger entries.')
    result.update(excluded)
    return headers,result


def plan_slices(reader,cfg,api):
    """Split using only small independent counts, before the large owner report.

    A parent census can hit native family sentinels; it is planning evidence,
    never a completeness control for the assembled month. Each accepted leaf
    is below every family sentinel and independently validated afterwards.
    """
    out=[]
    def visit(scope):
        if len(out)>=MAX_SLICES:raise api.ConnectorError('Money month needs more than six bounded date slices; no detail source applied.')
        n=census(reader.fetch('MoneyCensus',scope),api,MAX_VOUCHERS+1)
        if n<=MAX_SLICE_VOUCHERS:
            out.append((scope,n));return
        a=date.fromisoformat(scope['from_date']);b=date.fromisoformat(scope['to_date'])
        if a==b:raise api.ConnectorError('One money day exceeds 500 vouchers; smaller validated source contract required. No larger request started.')
        mid=a+timedelta(days=(b-a).days//2)
        visit(dict(scope,to_date=mid.isoformat()));visit(dict(scope,from_date=(mid+timedelta(days=1)).isoformat()))
    visit(dict(cfg))
    if getattr(reader,'request_count',0)+11*len(out)+5>api.MAX_REQUESTS:
        raise api.ConnectorError('Money date slices cannot fit repeated controls and directory checks within 100 requests; no detail source applied.')
    return out

def read_month(reader,cfg,dealers,api,known_count=None,*,repeat=True):
    n=census(reader.fetch('MoneyCensus',cfg),api,MAX_VOUCHERS) if known_count is None else known_count
    lines=census(reader.fetch('MoneyEntryCensus',cfg),api,MAX_LINES)
    counts=per_counts(reader.fetch('MoneyVoucherEntryCensus',cfg),api)
    h,vs=parse(reader.fetch('MoneyReport',cfg),cfg,n,lines,counts,dealers,api)
    if repeat:
        recheck_month(reader,cfg,dealers,api,h,vs,counts)
    return h,vs,counts


def recheck_month(reader,cfg,dealers,api,headers,vouchers,counts):
    lines=sum(counts.values())
    repeated_headers,repeated_vouchers=parse(reader.fetch('MoneyReport',cfg),cfg,len(headers),lines,counts,dealers,api)
    if headers!=repeated_headers or vouchers!=repeated_vouchers:
        raise api.ConnectorError('Money ledger revisions/amounts changed during read.')
    if per_counts(reader.fetch('MoneyVoucherEntryCensus',cfg),api)!=counts or census(reader.fetch('MoneyEntryCensus',cfg),api,MAX_LINES)!=lines or census(reader.fetch('MoneyCensus',cfg),api,MAX_VOUCHERS)!=len(headers):
        raise api.ConnectorError('Money ledger counts changed during read.')


from app_collections import reference,leg,normalize_history,same_source,pair_history


def read_evidence(reader,cfg,dealers,api,*,saved_evidence=None):
    plan=plan_slices(reader,cfg,api);headers={};monthly={};counts={};slices=[]
    for scope,n in plan:
        h,vs,cs=read_month(reader,scope,dealers,api,known_count=n,repeat=saved_evidence is None)
        if set(headers)&set(h):raise api.ConnectorError('Duplicate money identity across date slices; no month applied.')
        headers.update(h);monthly.update(vs);counts.update(cs)
        if len(headers)>MAX_VOUCHERS or sum(counts.values())>MAX_LINES:raise api.ConnectorError('Combined money month exceeds existing voucher/line limits; no source applied.')
        slices.append((scope,h,vs,cs))
    for v in monthly.values():
        if v['family']!='receipt':v['dealer_context']={r['ledger_guid']:dict(name=dealers[r['ledger_guid']]['name'],parent=dealers[r['ledger_guid']]['parent']) for r in v['rows']}
    histories={};history_parties={}
    for v in monthly.values():
        legs=leg(v,-1)
        if legs and reference(v,True):history_parties[legs[0]]=dealers[legs[0]]
    def gather(history_reader,group):
        found_histories={};history_start=reader.cfg['from_date']
        for guid in group:
            party=history_parties[guid]
            scope=dict(cfg,from_date=history_start,to_date=cfg['to_date'])
            found=history.read(history_reader,scope,party,api)
            for key,v in found.items():
                if key in monthly and not same_source(v,monthly[key]):raise api.ConnectorError('Monthly and party-history evidence disagree; no data applied.')
                normalized=normalize_history(v,monthly.get(key))
                if key in found_histories and not same_source(found_histories[key],normalized):raise api.ConnectorError('Shared party-history identity disagrees.')
                found_histories[key]=normalized
        return found_histories
    run_batch=getattr(reader,'run_history_batch',None)
    if history_parties and callable(run_batch):
        histories=run_batch(gather,history_parties,cfg,4*len(slices)+5)
    else:
        if getattr(reader,'request_count',0)+8*len(history_parties)+4*len(slices)+5>api.MAX_REQUESTS:
            raise api.ConnectorError('Money slices and required cheque history exceed 100 requests; previous saved source retained, no partial month applied.')
        histories=gather(reader,sorted(history_parties))
    evidence=dict(version=1,monthly=monthly,histories=histories,history_party_count=len(history_parties),money_entry_count=sum(counts.values()),
        source_slices=[dict(start=sc['from_date'],end=sc['to_date'],voucher_count=len(h),line_count=sum(cs.values())) for sc,h,vs,cs in slices])
    # A verified checkpoint supplies the independent comparison only if every
    # current voucher, required history, identity, amount and count matches.
    # The caller still brackets the read with company and directory checks.
    if saved_evidence is not None and evidence==saved_evidence:
        return saved_evidence
    # If live evidence differs at the same counters, make the same number of
    # complete reads as the standard path before replacing the checkpoint.
    for _ in range(1 if saved_evidence is None else 2):
        for scope,original_headers,original_vouchers,original_counts in slices:
            compare={k:{a:b for a,b in v.items() if a!='dealer_context'} for k,v in original_vouchers.items()}
            recheck_month(reader,scope,dealers,api,original_headers,compare,original_counts)
    return evidence



def read(reader,cfg,dealers,api):
    # Compatibility entry point for earlier callers; production sync saves evidence.
    from app_collections import calculate
    return calculate(read_evidence(reader,cfg,dealers,api),cfg)

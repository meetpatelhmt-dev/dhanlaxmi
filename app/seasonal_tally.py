"""Bounded native JSON inventory evidence. Export only; no financial apply."""
import calendar
import hashlib
import json
import re
import secrets
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from tally_errors import ConnectorError

MAX_VOUCHERS=5000
MAX_LINES=20000
DENSE_MONTH_VOUCHERS=256
PARTITION_PROTOCOL='dense-week-v1'
FAMILIES={'sale':'$$VchTypeSales','credit':'"Credit Note"','debit':'"Debit Note"','journal':'$$VchTypeJournal'}

def timeline(start,end):
    try:a=date.fromisoformat(start);b=date.fromisoformat(end)
    except (ValueError,TypeError):raise ConnectorError('Choose valid timeline start and end dates.')
    if a>b or (b-a).days>366:raise ConnectorError('Choose an inclusive timeline of at most 367 days.')
    return start,end

def chunks(start,end):
    timeline(start,end);a=date.fromisoformat(start);b=date.fromisoformat(end);out=[]
    while a<=b:
        last=min(b,date(a.year,a.month,calendar.monthrange(a.year,a.month)[1]))
        out.append((a.isoformat(),last.isoformat()));a=last+timedelta(days=1)
    return out

def number(value,positive=False):
    if not isinstance(value,str) or len(value)>40:raise ConnectorError('Invalid packet quantity or conversion.')
    try:n=Decimal(value)
    except InvalidOperation:raise ConnectorError('Invalid decimal quantity.')
    if not n.is_finite() or abs(n)>Decimal('1000000000000') or n!=n.quantize(Decimal('.000001')) or (positive and n<=0):raise ConnectorError('Quantity must be finite, bounded and have at most six decimal places.')
    return n

def billed_from_printed(printed,unit):
    # Accept only the observed explicit single-unit representation; no compound
    # units, grouping guesses, exponents or conversion from the product name.
    if not isinstance(printed,str) or not isinstance(unit,str) or not unit.strip():raise ConnectorError('Printed billed quantity needs an explicit stock unit.')
    token=r'[+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?'
    match=re.fullmatch('('+token+r')\s+(.+)',printed.strip())
    if not match or match[2]!=unit.strip():raise ConnectorError('Printed billed quantity is ambiguous or its unit differs from the stock unit.')
    return number(match[1].replace(',',''))

def stock_quantities(row):
    out=dict(row)
    if row['qty']=='':
        out['qty']=str(billed_from_printed(row['printed'],row['unit']))
        out['qty_source']='printed_billed';out['qty_raw']=row['qty']
    else:out['qty']=str(number(row['qty']))
    # Blank ActualQty is missing evidence, never a zero or a copy of BilledQty.
    if row['actual']=='':out['actual']=None;out['actual_source']='not_exported';out['actual_raw']=''
    else:out['actual']=str(number(row['actual']))
    return out

def request(kind,cfg,api):
    if kind in ('SeasonLedgerCensus','SeasonItemCensus'):return count_request(kind,cfg,api)
    if kind not in ('SeasonCensus','SeasonReport','SeasonCompactIndex'):raise ConnectorError('Unknown inventory export.')
    a,b=timeline(cfg['from_date'],cfg['to_date'])
    from bill_ageing import today
    if b>today().isoformat():raise ConnectorError('Inventory requests cannot read future dates.')
    if a[:7]!=b[:7]:raise ConnectorError('Inventory export requires one bounded calendar-month slice.')
    prefix='SC7Stock'+__import__('raw_staging').nonce(4);defs=[];children=[]
    for family,root in FAMILIES.items():
        name=prefix+family;children.append(name)
        defs.append(api.definition(name,'Collection',[{'Type':'Vouchers : VoucherType'},{'Child Of':root},{'Belongs To':'Yes'},{'Max':str(MAX_VOUCHERS+1)},
            {'Fetch':'GUID,AlterID,Date,VoucherTypeName,VoucherNumber,PartyLedgerName,Narration,IsCancelled,IsOptional,IsPostDated,IsDeleted,AllLedgerEntries.LedgerName,AllLedgerEntries.Amount,AllInventoryEntries.StockItemName,AllInventoryEntries.BilledQty,AllInventoryEntries.ActualQty'},
            {'Compute':'sc7family : '+api.tdl_literal(family)}]))
    source=prefix+'Source';defs.append(api.definition(source,'Collection',[{'Collection':','.join(children)},{'Max':str(MAX_VOUCHERS+1)}]))
    # Capture owner GUID before walking, as in the qualified ledger reader.
    walks={}
    for label,walk,fetch in [('ledgers','AllLedgerEntries','LedgerName,Amount'),('items','AllInventoryEntries','StockItemName,BilledQty,ActualQty')]:
        name=prefix+label;walks[label]=name;var=name+'Owner'
        defs.append(api.definition(name,'Collection',[{'Source Collection':source},{'Source Var':var+' : String : $GUID'},
            {'Walk':walk},{'Compute':'sc7voucher : ##'+var},{'Fetch':fetch},{'Keep Source':'().'},{'Max':str(MAX_LINES+1)}]))
    control=prefix+'Control';defs.append(api.definition(control,'Collection',[{'List':'"SC7StockEnvelope"'}]))
    parts=[prefix+'Meta'];defs+=api.part(parts[0],'sc7meta',control,dict(protocol='"SC7STOCK1"',scope=api.tdl_literal(kind),companyguid='$GUID:Company:##SVCurrentCompany',groupname=api.tdl_literal(cfg['dealer_group']),fromdate=api.tdl_literal(a),todate=api.tdl_literal(b)))
    if kind=='SeasonCensus':
        for label,src,expr in [('vouchers',source,'$GUID')]:
            name=prefix+label+'Counts';defs.append(api.definition(name,'Collection',[{'Source Collection':source},{'By':'sc7voucher : $GUID'},{'Aggr Compute':'sc7count : Sum : 1'},{'Native Method':'sc7voucher,sc7count'},{'Max':str(MAX_VOUCHERS+1)}]))
            part=prefix+label+'Part';parts.append(part);defs+=api.part(part,'sc7'+label,name,dict(guid='$sc7voucher',count=api.num('$sc7count')))
    elif kind=='SeasonCompactIndex':
        for definition in defs:
            for attr in definition['attributes']:
                if 'Fetch' in attr:
                    attr['Fetch']='GUID,AlterID,MasterID,Date'
        defs=[definition for definition in defs if definition['metadata']['name'] not in walks.values()]
        parts.append(prefix+'Index')
        defs+=api.part(parts[-1],'sc7vouchers',source,dict(guid='$GUID',alterid=api.num('$AlterID'),
            masterid=api.num('$MasterID'),date='$$String:$Date:UniversalDate'))
    else:
        cols=dict(guid='$GUID',alterid=api.num('$AlterID'),date='$$String:$Date:UniversalDate',kind='$VoucherTypeName',number='$VoucherNumber',party='$PartyLedgerName',narration='$Narration',family='$sc7family',cancelled=api.flag('$IsCancelled'),optional=api.flag('$IsOptional'),postdated=api.flag('$IsPostDated'),deleted=api.flag('$IsDeleted'))
        parts.append(prefix+'Vouchers');defs+=api.part(parts[-1],'sc7vouchers',source,cols)
        parts.append(prefix+'Ledgers');defs+=api.part(parts[-1],'sc7ledgers',walks['ledgers'],dict(guid='$sc7voucher',name='$LedgerName',balance='If $Amount = 0 Then "0.00" Else $$String:$Amount',balancezero=api.flag('$Amount = 0'),balancedr=api.flag('$$IsDr:$Amount')))
        parts.append(prefix+'Items');defs+=api.part(parts[-1],'sc7items',walks['items'],dict(guid='$sc7voucher',name='$StockItemName',unit='$BaseUnits:StockItem:$StockItemName',qty='If $BilledQty = 0 Then "0" Else $$String:$$Number:$BilledQty',actual='If $ActualQty = 0 Then "0" Else $$String:$$Number:$ActualQty',printed='$$String:$BilledQty'))
    if kind=='SeasonReport':parts=[prefix+'Ledgers',prefix+'Items',prefix+'Meta',prefix+'Vouchers']
    parts.append(prefix+'End');defs+=api.part(parts[-1],'sc7end',control,{'complete':'"SC7STOCKEND1"'})
    defs += [api.definition(prefix,'Report',[{'Form':prefix+'Form'},{'Plain JSON':'Yes'},{'Export Empty Fields':'Yes'}]),api.definition(prefix+'Form','Form',[{'Parts':','.join(parts)}])]
    body={'static_variables':[{'name':'svCurrentCompany','value':cfg['company']},{'name':'svExportFormat','value':'jsonex'},{'name':'svFromDate','type':'Date','value':a.replace('-','')},{'name':'svToDate','type':'Date','value':b.replace('-','')}],'tdlmessage':[{'definitions':defs}]}
    return {'Content-Type':'application/json;charset=utf-8','version':'1','tallyrequest':'Export','type':'Data','id':prefix,'Connection':'close'},b'\xef\xbb\xbf'+json.dumps(body,ensure_ascii=False,separators=(',',':')).encode()

def rows(data,tag):
    r=data.get(tag,[])
    if isinstance(r,dict):r=[r]
    if not isinstance(r,list):raise ConnectorError('Inventory row container is invalid: '+tag)
    return r

def envelope(data,kind,cfg,api):
    tags={'sc7meta','sc7end','sc7vouchers','sc7ledgers','sc7items'}
    if not isinstance(data,dict) or set(data)-tags or not {'sc7meta','sc7end'}<=set(data):raise ConnectorError('Inventory envelope mismatch. REPORT-SHAPE '+json.dumps(api.schema_shape(data,tags),sort_keys=True)+'. No sales evidence applied.')
    meta=api.one(data['sc7meta'],{'protocol','scope','companyguid','groupname','fromdate','todate'},'Inventory metadata')
    expect=dict(protocol='SC7STOCK1',scope=kind,companyguid=cfg['verified_guid'],groupname=cfg['dealer_group'],fromdate=cfg['from_date'],todate=cfg['to_date'])
    if meta!=expect or api.one(data['sc7end'],{'complete'},'Inventory completion')['complete']!='SC7STOCKEND1':raise ConnectorError('Inventory company, scope, timeline or completion mismatch.')

def census(data,cfg,api,require_lines=True):
    envelope(data,'SeasonCensus',cfg,api);out={}
    for tag,cap in [('vouchers',MAX_VOUCHERS),('ledgers',MAX_LINES),('items',MAX_LINES)]:
        result={}
        for row in rows(data,'sc7'+tag):
            r=api.record(row,{'guid','count'},'Inventory census');key=r['guid'];n=api.integer(r['count'],cap,'inventory count',1)
            if not key or key in result:raise ConnectorError('Duplicate/empty inventory census identity.')
            result[key]=n
        if len(result)>MAX_VOUCHERS or sum(result.values())>cap:raise ConnectorError('Inventory census limit exceeded.')
        out[tag]=result
    if require_lines and out['vouchers'] and not out['ledgers']:raise ConnectorError('Independent inventory ledger census is missing for nonempty voucher evidence; no source applied.')
    if any(n!=1 for n in out['vouchers'].values()) or set(out['ledgers'])-set(out['vouchers']) or set(out['items'])-set(out['vouchers']):raise ConnectorError('Inventory census ownership mismatch.')
    return out

def parse(data,cfg,counts,api):
    envelope(data,'SeasonReport',cfg,api);vouchers={};actual={k:{} for k in counts}
    for raw in rows(data,'sc7vouchers'):
        r=api.record(raw,{'guid','alterid','date','kind','number','party','narration','family','cancelled','optional','postdated','deleted'},'Stock voucher');key=r['guid']
        if not key or key in vouchers or key not in counts['vouchers'] or r['family'] not in FAMILIES:raise ConnectorError('Inventory voucher identity/family mismatch.')
        from tally_receipts import period_date
        try:r['date']=period_date(r['date'],cfg)
        except ValueError:raise ConnectorError('Inventory voucher date is outside the confirmed timeline or invalid.')
        api.integer(r['alterid'],2147483647,'inventory AlterID')
        for f in ('cancelled','optional','postdated','deleted'):r[f]=api.yesno(r[f],f)
        r['ledgers']=[];r['items']=[];vouchers[key]=r;actual['vouchers'][key]=1
    for tag,fields in [('ledgers',{'guid','name','balance','balancezero','balancedr'}),('items',{'guid','name','unit','qty','actual','printed'})]:
        for raw in rows(data,'sc7'+tag):
            r=api.record(raw,fields,'Stock '+tag);key=r['guid']
            if key not in vouchers:raise ConnectorError('Orphan inventory detail.')
            actual[tag][key]=actual[tag].get(key,0)+1
            if not r['name']:raise ConnectorError('Unnamed inventory/ledger detail.')
            if tag=='ledgers':r['amount']=str(-api.validate_balance(r))
            else:
                try:r=stock_quantities(r)
                except ConnectorError as error:
                    context=dict(voucher=key,date=vouchers[key]['date'],number=vouchers[key]['number'],item=raw.get('name'),unit=raw.get('unit'),qty=raw.get('qty'),actual=raw.get('actual'),printed=raw.get('printed'))
                    raise ConnectorError(str(error)+' STOCK-QUANTITY '+json.dumps(context,ensure_ascii=False,sort_keys=True)) from error
            vouchers[key][tag].append(r)
    # An empty Walk has no aggregate row. Permit absent ledger owners only
    # after the independently exported voucher header proves cancellation
    # and both detail collections are empty. Never infer zero for active bills.
    for key in set(vouchers)-set(counts['ledgers']):
        v=vouchers[key]
        if not v['cancelled'] or v['ledgers'] or v['items'] or key in counts['items']:
            raise ConnectorError('Independent inventory ledger counts missing for an active or nonempty voucher.')
    if actual!=counts:
        summary={k:dict(expected=sum(counts[k].values()),returned=sum(actual[k].values()),distribution_matches=actual[k]==counts[k]) for k in counts}
        raise ConnectorError('Inventory rows disagree with independent counts. COUNT-CHECK '+json.dumps(summary,sort_keys=True)+'. No sales evidence applied.')
    for r in vouchers.values():
        if sum(Decimal(l['amount']) for l in r['ledgers'])!=0:raise ConnectorError('Inventory voucher ledger debits/credits do not balance.')
        r['fingerprint']=hashlib.sha256(json.dumps(r,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return vouchers

def week_chunks(start,end):
    out=[]
    for first,last in chunks(start,end):
        a=date.fromisoformat(first);b=date.fromisoformat(last)
        while a<=b:
            stop=min(b,a+timedelta(days=6));out.append((a.isoformat(),stop.isoformat()));a=stop+timedelta(days=1)
    return out

def read(reader,start,end,*,saved_vouchers=None):
    import tally_reports as api
    pieces=chunks(start,end)
    partition=getattr(reader,'inventory_partition','legacy')
    if partition not in ('legacy',PARTITION_PROTOCOL):raise ConnectorError('Unknown saved inventory partition plan; no live fallback.')
    control_requests=2 if saved_vouchers is not None else 0
    if reader.request_count+20+5*len(pieces)+control_requests>api.MAX_REQUESTS:raise ConnectorError('Season exceeds the bounded export request budget.')
    if saved_vouchers is not None and len(pieces)!=1:raise ConnectorError('Saved inventory verification requires one bounded calendar month.')
    if saved_vouchers is not None:
        from comparison_control import probe
        opening_control=probe(reader,reader.cfg)
    before=reader.masters(reader.cfg['verified_guid']);vouchers={}
    for position,(a,b) in enumerate(pieces):
        scope=dict(from_date=a,to_date=b);cfg=dict(reader.cfg,**scope)
        counts=census(reader.fetch('SeasonCensus',scope),cfg,api,require_lines=False)
        # Plan smaller reads from the successful census BEFORE an expensive
        # count/detail request. Never retry a failed request with a new shape.
        spans=week_chunks(a,b) if partition==PARTITION_PROTOCOL and len(counts['vouchers'])>DENSE_MONTH_VOUCHERS else [(a,b)]
        split=spans!=[(a,b)]
        needed=(5*len(spans) if split else 4)+5*(len(pieces)-position-1)+20+control_requests
        if reader.request_count+needed>api.MAX_REQUESTS:raise ConnectorError('Dense inventory partition exceeds the existing export budget. Previous source retained; choose a smaller timeline.')
        month={};pending_repeats=[];month_lines={'ledgers':0,'items':0}
        for s,e in spans:
            part_scope=dict(from_date=s,to_date=e);part_cfg=dict(reader.cfg,**part_scope)
            sub=census(reader.fetch('SeasonCensus',part_scope),part_cfg,api,require_lines=False) if split else counts
            sub['ledgers']=line_counts(reader.fetch('SeasonLedgerCensus',part_scope),sub['vouchers'],api,ledger=True,defer_empty=True)
            sub['items']=line_counts(reader.fetch('SeasonItemCensus',part_scope),sub['vouchers'],api)
            for kind in month_lines:
                month_lines[kind]+=sum(sub[kind].values())
                if month_lines[kind]>MAX_LINES:raise ConnectorError('Inventory partitions exceed the unchanged monthly line limit. No source applied.')
            first=parse(reader.fetch('SeasonReport',part_scope),part_cfg,sub,api)
            if split or saved_vouchers is not None:
                # Read all first details before repeating any. Every retained
                # voucher's repeat interval then spans a common point in time.
                pending_repeats.append((part_scope,part_cfg,sub,first))
            else:
                second=parse(reader.fetch('SeasonReport',part_scope),part_cfg,sub,api)
                if first!=second:raise ConnectorError('Inventory changed between repeated reads. Previous saved source retained.')
            if month.keys()&first.keys():raise ConnectorError('Duplicate inventory voucher across partition slices.')
            month.update(first)
        unchanged=saved_vouchers is not None and month==saved_vouchers
        for part_scope,part_cfg,sub,first in (() if unchanged else pending_repeats):
            second=parse(reader.fetch('SeasonReport',part_scope),part_cfg,sub,api)
            if first!=second:raise ConnectorError('Inventory changed between repeated partition reads. Previous saved source retained.')
        if set(month)!=set(counts['vouchers']):raise ConnectorError('Inventory partition membership differs from the complete monthly census. No source applied.')
        if vouchers.keys()&month.keys():raise ConnectorError('Duplicate inventory voucher across timeline slices.')
        vouchers.update(month)
        if sum(len(v['items'])+len(v['ledgers']) for v in vouchers.values())>100000:raise ConnectorError('Season detail line limit exceeded.')
        if len(vouchers)>25000:raise ConnectorError('Season voucher limit exceeded.')
    after=reader.masters(reader.cfg['verified_guid'])
    if before['ledger_signature']!=after['ledger_signature'] or before['groups']!=after['groups']:raise ConnectorError('Dealer directory changed during inventory read.')
    if saved_vouchers is not None:
        if probe(reader,reader.cfg)!=opening_control:raise ConnectorError('Company changed during inventory verification. Previous source retained.')
        reader.inventory_read_path='verified_unchanged_month' if unchanged else 'full_month_verification'
    return dict(protocol='SC7STOCK1',vouchers=vouchers,groups=before['groups'],dealer_signature=before['ledger_signature'])


def count_request(kind,cfg,api):
    # Exact direct-collection transport and owner-walk pattern used by the
    # working VoucherEntryCensus. No report Parts/Fields participate.
    headers,raw=request('SeasonCensus',cfg,api)
    body=json.loads(raw.decode('utf-8-sig'));defs=body['tdlmessage'][0]['definitions']
    source=next(d for d in defs if d['metadata']['type']=='Collection' and d['metadata']['name'].endswith('Source'))
    children=next(a['Collection'] for a in source['attributes'] if 'Collection' in a).split(',')
    retained=[d for d in defs if d['metadata']['name'] in children]+[source]
    minimal='GUID,AllLedgerEntries.LedgerName' if kind=='SeasonLedgerCensus' else 'GUID,AllInventoryEntries.StockItemName'
    for child in retained[:-1]:
        # Match the minimal fetch in the working VoucherEntryCensus. Never
        # inherit amount, narration, quantities, or the opposite stock walk.
        child['attributes']=[a for a in child['attributes'] if 'Fetch' not in a and 'Compute' not in a]+[{'Fetch':minimal}]
    name=source['metadata']['name']+('LedgerCensus' if kind=='SeasonLedgerCensus' else 'ItemCensus');owner=name+'Owner'
    walk='AllLedgerEntries' if kind=='SeasonLedgerCensus' else 'AllInventoryEntries'
    retained.append(api.definition(name,'Collection',[{'Source Collection':source['metadata']['name']},{'Source Var':owner+' : String : $GUID'},{'Walk':walk},{'By':'sc7voucher : ##'+owner},{'Aggr Compute':'sc7count : Sum : 1'},{'Native Method':'sc7voucher,sc7count'},{'Keep Source':'().'},{'Max':str(MAX_VOUCHERS+1)}]))
    body['fetch_List']=['sc7voucher','sc7count'];body['tdlmessage']=[{'definitions':retained}]
    return dict(headers,type='Collection',id=name),b'\xef\xbb\xbf'+json.dumps(body,ensure_ascii=False,separators=(',',':')).encode()

def line_counts(data,vouchers,api,ledger=False,defer_empty=False):
    entries=data.get('collection')
    if not isinstance(entries,list) or len(entries)>MAX_VOUCHERS:raise ConnectorError('Independent inventory collection census missing or over limit.')
    out={}
    for row in entries:
        guid=api.scalar(row,'sc7voucher',True);n=api.integer(api.scalar(row,'sc7count',True),MAX_LINES,'independent stock line count',1)
        if guid not in vouchers or guid in out:raise ConnectorError('Independent inventory census has duplicate or unknown voucher ownership.')
        out[guid]=n
    if sum(out.values())>MAX_LINES:raise ConnectorError('Independent inventory line count limit exceeded.')
    if ledger and not defer_empty and set(out)!=set(vouchers):raise ConnectorError('Independent inventory ledger counts do not cover every voucher.')
    return out

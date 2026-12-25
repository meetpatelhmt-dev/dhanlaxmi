"""Read-only native JSON reports: scoped dealer masters and monthly collections.

No general Filter, Sort, import, action, function definition or old batch reader.
"""
import json
import re
import secrets
import time
from datetime import date,timedelta,datetime,timezone
from tally_errors import ConnectorError
from tally_report_preview import (Reader as PreviewReader,build_request as preview_request,
    definition,tdl_literal,validate_balance,REPORT_FIELDS,safe_row_shape,scalar)

def india_day():return datetime.now(timezone(timedelta(hours=5,minutes=30))).date()

BUILD='NATIVE7-FIELD-ACTIVITIES-1-2026-11-11'
MAX_DEALERS=10000
MAX_INDEX_VOUCHERS=5000
MAX_DAY_VOUCHERS=1000
MAX_DAY_ENTRIES=20000
MAX_BYTES=4*1024*1024
MAX_REQUESTS=100
PAUSE_SECONDS=.15
FAMILIES={'ReceiptIndex':'receipt','PaymentIndex':'payment','ReceiptEntries':'receipt','PaymentEntries':'payment'}
VOUCHER_FIELDS={'guid','alterid','date','kind','number','cancelled','optional','postdated','deleted','entrycount'}
ENTRY_FIELDS={'voucherguid','ledgerguid','ledgername','amount','amountzero','amountdr','dealer','cash'}
META_FIELDS={'protocol','companyguid','groupname','scope','fromdate','todate','count'}
DEALER_TAGS={'guid':'g','name':'n','parent':'p','balance':'b','balancezero':'z','balancedr':'d','masterid':'m','alterid':'a'}

def flag(expression):return 'If '+expression+' Then "yes" Else "no"'
def num(expression):return 'If '+expression+' = 0 Then "0" Else $$String:'+expression

def fields(prefix,columns,tags=None):
    tags=tags or {}
    return [definition(prefix+key,'Field',[{'Type':'String'},{'Width':'80'},
        {'Set As':expression},{'JSON Tag':tdl_literal(tags.get(key,key))}]) for key,expression in columns.items()]

def part(prefix,tag,source,columns,tags=None):
    attributes=[{'Lines':prefix+'Line'},{'JSON Tag as Desc Name':'No'}]
    if source:attributes += [{'Repeat':prefix+'Line : '+source},{'Scroll':'Vertical'}]
    return [definition(prefix,'Part',attributes),
        definition(prefix+'Line','Line',[{'Fields':','.join(prefix+key for key in columns)},
                                       {'JSON Tag':tdl_literal(tag)}]),*fields(prefix,columns,tags)]

def build_request(kind,cfg):
    import financial_delta
    import sys
    if kind=='VoucherMasterDependencies':
        import voucher_master_dependencies
        return voucher_master_dependencies.request(cfg,sys.modules[__name__])
    if kind=='MoneyLedgerRoles':return financial_delta.role_request(cfg,sys.modules[__name__])
    if kind=='SeasonDependencies':return financial_delta.stock_dependency_request(cfg,sys.modules[__name__])
    if kind in ('HistoryRevisionIndex','MoneyRevisionIndex','SeasonRevisionIndex'):
        return financial_delta.request(kind,cfg,sys.modules[__name__])
    if kind in ('SeasonCensus','SeasonReport','SeasonCompactIndex','SeasonLedgerCensus','SeasonItemCensus'):
        import seasonal_tally,sys
        return seasonal_tally.request(kind,cfg,sys.modules[__name__])
    if kind in ('Company','DealerPreview'):return preview_request(kind,cfg)
    if kind in ('BillCensus','BillReport'):
        import bill_ageing,sys
        return bill_ageing.request(kind,cfg,sys.modules[__name__])
    if kind in ('MoneyCensus','MoneyEntryCensus','MoneyVoucherEntryCensus','MoneyReport'):
        import tally_ledger_reconcile,sys
        return tally_ledger_reconcile.request(kind,cfg,sys.modules[__name__])
    if kind in ('HistoryCensus','HistoryEntryCensus','HistoryVoucherEntryCensus','HistoryReport'):
        import tally_party_history,sys
        return tally_party_history.request(kind,cfg,sys.modules[__name__])
    if kind in ('PaymentCensus','PaymentEntryCensus','PaymentVoucherEntryCensus','PaymentReport'):
        import tally_reversals,sys
        return tally_reversals.request(kind,cfg,sys.modules[__name__])
    if kind in ('ReceiptCensus','EntryCensus','VoucherEntryCensus','ReceiptReport'):
        import tally_receipts,sys
        return tally_receipts.request(kind,cfg,sys.modules[__name__])
    if kind in ('Groups','GroupCensus'):
        import tally_hierarchy, sys
        return tally_hierarchy.group_request(kind,cfg,sys.modules[__name__])
    if kind=='DealerCensus':
        # Same request shape as the owner's successful 3058-row diagnostic.
        # Reuse dealer scope/dates/cap; do not import the old paginated reader.
        headers,raw=build_request('Dealers',cfg)
        body=json.loads(raw.decode('utf-8-sig'))
        source_def=next(d for d in body['tdlmessage'][0]['definitions']
            if d['metadata']['type']=='Collection' and d['metadata']['name'].endswith('Source'))
        source=source_def['metadata']['name'];summary=source+'Census'
        attrs=[a for a in source_def['attributes'] if 'Fetch' not in a]
        attrs += [{'Fetch':'Parent'},{'Native Method':'Parent'}]
        body['fetch_List']=['Parent']
        body['tdlmessage']=[{'definitions':[
            definition(source,'Collection',attrs),
            definition(summary,'Collection',[{'Source Collection':source},
                {'By':'sc7bucket : "all"'},{'Aggr Compute':'sc7count : Sum : 1'},
                {'Native Method':'sc7bucket,sc7count'}])]}]
        headers=dict(headers,type='Collection',id=summary)
        return headers,b'\xef\xbb\xbf'+json.dumps(body,ensure_ascii=False,separators=(',',':')).encode()
    if kind!='Dealers' and kind not in FAMILIES:raise ConnectorError('Unknown read-only report; no request sent.')
    try:
        start=date.fromisoformat(cfg['from_date']);end=date.fromisoformat(cfg['to_date'])
        if start>end:raise ValueError()
    except (KeyError,ValueError,TypeError):raise ConnectorError('Invalid report dates; no request sent.')
    if not isinstance(cfg.get('company'),str) or not cfg['company']:raise ConnectorError('Selected company required.')
    group=tdl_literal(cfg.get('dealer_group'))
    if kind in FAMILIES and ((end-start).days>30 or start.strftime('%Y-%m')!=end.strftime('%Y-%m')):
        raise ConnectorError('Receipt reports must stay inside one calendar month.')
    if kind.endswith('Entries') and start!=end:raise ConnectorError('Receipt detail reports require a single day.')
    prefix='SC7Sync'+__import__('raw_staging').nonce(4);source=prefix+'Source';control=prefix+'Control'
    family=FAMILIES.get(kind,'dealers');detail=kind.endswith('Entries')
    cap=MAX_DEALERS if kind=='Dealers' else MAX_DAY_VOUCHERS if detail else MAX_INDEX_VOUCHERS
    columns={};definitions=[]
    if kind=='Dealers':
        fetch='Name,GUID,Parent,ClosingBalance,MasterID,AlterID'
        attributes=[{'Type':'Ledger'},{'Child Of':group},{'Belongs To':'Yes'},{'Max':str(cap+1)},{'Fetch':fetch}]
        columns={'guid':'$GUID','name':'$Name','parent':'$Parent',
            'balance':'If $ClosingBalance = 0 Then "0.00" Else $$String:$ClosingBalance',
            'balancezero':flag('$ClosingBalance = 0'),'balancedr':flag('$$IsDr:$ClosingBalance'),
            'masterid':'$$String:$MasterID','alterid':num('$AlterID')}
    else:
        fetch='GUID,AlterID,Date,VoucherTypeName,VoucherNumber,IsCancelled,IsOptional,IsPostDated,IsDeleted'
        # Entrycount is needed even for the index, to detect missing detail
        # rows (including a receipt with no ledger rows). No inventory is read.
        fetch+=',AllLedgerEntries.LedgerName'
        if detail:fetch+=',AllLedgerEntries.Amount'
        attributes=[{'Type':'Vouchers : VoucherType'},
            {'Child Of':'$$VchTypeReceipt' if family=='receipt' else '$$VchTypePayment'},
            {'Belongs To':'Yes'},{'Max':str(cap+1)},{'Fetch':fetch}]
        columns={'guid':'$GUID','alterid':num('$AlterID'),'date':'$$String:$Date:UniversalDate',
            'kind':'$VoucherTypeName','number':'"v:" + $VoucherNumber',
            'cancelled':flag('$IsCancelled'),'optional':flag('$IsOptional'),
            'postdated':flag('$IsPostDated'),'deleted':flag('$IsDeleted'),
            'entrycount':num('$$NumItems:AllLedgerEntries')}
    definitions.append(definition(source,'Collection',attributes))
    # JSON export omitted the original non-repeating metadata/footer parts on
    # the owner's Tally. Associate both with one fixed, data-free collection.
    # This keeps the proven repeated/scrollable export pattern and still emits
    # controls when the accounting source is empty. Never repeat over dealers.
    definitions.append(definition(control,'Collection',[{'List':'"SC7Envelope"'}]))
    metadata={'protocol':'"SC7REPORT1"','companyguid':'$GUID:Company:##SVCurrentCompany',
        'groupname':'$Name:Group:'+group,'scope':tdl_literal(kind),
        'fromdate':tdl_literal(start.isoformat()),'todate':tdl_literal(end.isoformat()),
        'count':num('$$NumItems:'+source)}
    parts=[prefix+'Meta',prefix+'Rows']
    definitions += part(parts[0],'sc7meta',control,metadata)
    definitions += part(parts[1],'sc7rows' if kind=='Dealers' else 'sc7vouchers',source,columns,DEALER_TAGS if kind=='Dealers' else None)
    if detail:
        # Capture the owning voucher GUID before Walk changes object context.
        # Resolve lookup methods during collection gathering, not repeatedly
        # from the exported report fields.
        entrysource=prefix+'Entries'
        guidvar=prefix+'VoucherGuid'
        definitions.append(definition(entrysource,'Collection',[
            {'Source Collection':source},{'Walk':'AllLedgerEntries'},
            {'Source Var':guidvar+' : String : $GUID'},
            {'Fetch':'LedgerName,Amount'},
            {'Compute':'sc7voucherguid : ##'+guidvar},
            {'Compute':'sc7ledgerguid : $GUID:Ledger:$LedgerName'},
            {'Compute':'sc7dealer : $$IsLedOfGrp:$LedgerName:'+group},
            {'Compute':'sc7cash : $$IsCashLedger:$LedgerName OR $$IsLedOfGrp:$LedgerName:$$GroupBank OR $$IsLedOfGrp:$LedgerName:$$GroupBankOD'},
            {'Keep Source':'().'},{'Max':str(MAX_DAY_ENTRIES+1)}]))
        entrycols={'voucherguid':'$sc7voucherguid','ledgerguid':'$sc7ledgerguid',
            'ledgername':'$LedgerName',
            'amount':'If $Amount = 0 Then "0.00" Else $$String:$Amount',
            'amountzero':flag('$Amount = 0'),'amountdr':flag('$$IsDr:$Amount'),
            'dealer':flag('$sc7dealer'),'cash':flag('$sc7cash')}
        # Gather the entry walk first: Keep Source can then retain its scoped
        # voucher source for the metadata/count and voucher-header parts.
        entrypart=prefix+'EntryRows';parts.insert(0,entrypart)
        definitions += part(entrypart,'sc7entries',entrysource,entrycols)
    parts.append(prefix+'End')
    definitions += part(parts[-1],'sc7end',control,{'complete':'"SC7END1"'})
    definitions += [definition(prefix,'Report',[{'Form':prefix+'Form'},{'Plain JSON':'Yes'},{'Export Empty Fields':'Yes'}]),
                    definition(prefix+'Form','Form',[{'Parts':','.join(parts)}])]
    body={'static_variables':[{'name':'svExportFormat','value':'jsonex'},
        {'name':'svCurrentCompany','value':cfg['company']},
        {'name':'svFromDate','type':'Date','value':start.strftime('%Y%m%d')},
        {'name':'svToDate','type':'Date','value':end.strftime('%Y%m%d')}],
        'tdlmessage':[{'definitions':definitions}]}
    headers={'Content-Type':'application/json;charset=utf-8','version':'1','tallyrequest':'Export',
             'type':'Data','id':prefix,'Connection':'close'}
    return headers,b'\xef\xbb\xbf'+json.dumps(body,ensure_ascii=False,separators=(',',':')).encode()

def schema_shape(value,expected):
    if not isinstance(value,dict):return {'type':type(value).__name__}
    normalized={key.casefold():val for key,val in value.items()}
    known={key:({'type':'array','count':len(val)} if isinstance(val,list) else
                {'type':'object','count':len(val),'has_value':'value' in val} if isinstance(val,dict) else
                {'type':type(val).__name__}) for key,val in normalized.items() if key in expected}
    generated=set()
    for key in normalized:
        match=re.fullmatch(r'sc7sync[a-f0-9]{8}(?:meta|rows|entryrows|end)([a-z]+)',key)
        if match and match.group(1) in expected:generated.add(match.group(1))
    return {'type':'object','field_count':len(value),'known':known,'missing':sorted(expected-set(normalized)),
            'generated_labels':sorted(generated),'other_label_count':len(set(normalized)-expected)}

def record(value,expected,label):
    if not isinstance(value,dict):raise ConnectorError(label+' is not a report object; no data applied.')
    normalized={key.casefold():val for key,val in value.items()}
    if len(normalized)!=len(value) or set(normalized)!=expected or any(type(v) is not str for v in normalized.values()):
        # Labels and types only; never include actual financial values.
        raise ConnectorError(label+' report layout mismatch. REPORT-SHAPE '+json.dumps(schema_shape(value,expected),sort_keys=True,separators=(',',':'))+'. No data applied.')
    return normalized

def one(value,expected,label):
    # Non-repeated report lines normally produce an object. A singleton array
    # is the only other supported representation; never search nested JSON.
    if isinstance(value,list) and len(value)==1:value=value[0]
    return record(value,expected,label)

def integer(value,high,label,low=0):
    if not re.fullmatch('[0-9]+',value) or not low<=int(value)<=high:
        raise ConnectorError('Invalid '+label+' in report; no data applied.')
    return int(value)

def yesno(value,label):
    if value.casefold() not in ('yes','no'):raise ConnectorError('Invalid '+label+' flag; no data applied.')
    return value.casefold()=='yes'

def report_rows(data,kind,cfg,expected_guid,*,dealer_count=None):
    rowkey='sc7rows' if kind=='Dealers' else 'sc7vouchers'
    detail=kind.endswith('Entries');allowed={'sc7meta','sc7end',rowkey}
    if detail:allowed.add('sc7entries')
    if set(data)-allowed or not {'sc7meta','sc7end'}<=set(data):
        raise ConnectorError(kind+' report envelope mismatch. REPORT-SHAPE '+json.dumps(schema_shape(data,allowed),sort_keys=True,separators=(',',':'))+'. No data applied.')
    meta=one(data['sc7meta'],META_FIELDS,'Scope metadata')
    end=one(data['sc7end'],{'complete'},'Completion marker')
    expected_meta=dict(protocol='SC7REPORT1',companyguid=expected_guid,groupname=cfg['dealer_group'],
        scope=kind,fromdate=cfg['from_date'],todate=cfg['to_date'])
    failed=[key for key,value in expected_meta.items() if meta[key]!=value]
    if end['complete']!='SC7END1':failed.append('completion')
    if failed:
        raise ConnectorError('Report scope/completion check failed: '+','.join(failed)+'. No data applied.')
    cap=MAX_DEALERS if kind=='Dealers' else MAX_DAY_VOUCHERS if detail else MAX_INDEX_VOUCHERS
    embedded_count=integer(meta['count'],cap,kind+' embedded count')
    count=embedded_count
    if dealer_count is not None:
        if kind!='Dealers' or type(dealer_count) is not int or not 1<=dealer_count<=MAX_DEALERS:
            raise ConnectorError('Invalid independent dealer count; no data applied.')
        # Owner evidence: embedded count=1, independent scoped census=3058,
        # rows=3058. Keep metadata intact; independent census is authoritative.
        count=dealer_count
    rows=data.get(rowkey,[])
    if not isinstance(rows,list) or len(rows)!=count:
        actual=str(len(rows)) if isinstance(rows,list) else 'not-an-array'
        raise ConnectorError(kind+' count mismatch: expected='+str(count)+', returned='+actual+
            ', embedded='+str(embedded_count)+'; no data applied.')
    expected=REPORT_FIELDS if kind=='Dealers' else VOUCHER_FIELDS
    normalized=[]
    for row in rows:
        if kind=='Dealers' and isinstance(row,dict) and {k.casefold() for k in row}==set(DEALER_TAGS.values()):
            short=record(row,set(DEALER_TAGS.values()),'Compact dealer row')
            row={key:short[tag] for key,tag in DEALER_TAGS.items()}
        normalized.append(record(row,expected,kind+' row'))
    rows=normalized
    entries=data.get('sc7entries',[]) if detail else []
    if not isinstance(entries,list) or len(entries)>MAX_DAY_ENTRIES:
        raise ConnectorError('Receipt entry count limit/structure rejected; no data applied.')
    entries=[record(row,ENTRY_FIELDS,'Receipt entry') for row in entries]
    return rows,entries

def dealer_census(data):
    rows=data.get('collection')
    if not isinstance(rows,list) or len(rows)!=1 or not isinstance(rows[0],dict):
        raise ConnectorError('Dealer census must contain one summary object. Empty or incomplete results cannot replace saved dealers.')
    row=rows[0]
    if scalar(row,'sc7bucket',True)!='all':
        raise ConnectorError('Dealer census bucket mismatch; no data applied.')
    count=integer(scalar(row,'sc7count',True),MAX_DEALERS,'independent dealer count')
    if count==0:
        raise ConnectorError('Empty dealer scope needs separate verification; saved dealers retained.')
    return count

def dealers_from(rows):
    result={};names=set();masters=set()
    for row in rows:
        row=record(row,REPORT_FIELDS,'Dealer row')
        for key in ('guid','name','parent'):
            if not row[key].strip():raise ConnectorError('Missing dealer identity field; no data applied.')
        master=integer(row['masterid'],2147483647,'ledger MasterID',1)
        integer(row['alterid'],2147483647,'ledger AlterID')
        if row['guid'] in result or row['name'] in names or master in masters:
            raise ConnectorError('Duplicate dealer identity; no data applied.')
        result[row['guid']]=dict(guid=row['guid'],name=row['name'],parent=row['parent'],
            balance=-validate_balance(row),dealer=True,cash=False)
        names.add(row['name']);masters.add(master)
    return result

def voucher_manifest(rows,start,end):
    result={}
    for row in rows:
        guid=row['guid']
        if not guid.strip() or guid in result:raise ConnectorError('Missing/duplicate voucher GUID; no data applied.')
        integer(row['alterid'],2147483647,'voucher AlterID')
        dt=row['date']
        if re.fullmatch('[0-9]{8}',dt):dt=dt[:4]+'-'+dt[4:6]+'-'+dt[6:]
        try:dt=date.fromisoformat(dt).isoformat()
        except ValueError:raise ConnectorError('Unsupported report voucher date; no data applied.')
        if not start<=dt<=end:raise ConnectorError('Voucher outside requested date scope; no data applied.')
        if not row['kind'].strip() or not row['number'].startswith('v:'):
            raise ConnectorError('Missing voucher type/number marker; no data applied.')
        flags=tuple(yesno(row[key],key) for key in ('cancelled','optional','postdated','deleted'))
        count=integer(row['entrycount'],MAX_DAY_ENTRIES,'voucher ledger-entry count')
        result[guid]=(row['alterid'],dt,row['kind'],row['number'],*flags,count)
    return result

def collection_vouchers(rows,entries,kind,dealers,start,end):
    manifests=voucher_manifest(rows,start,end);grouped={guid:[] for guid in manifests}
    names={};identities={}
    for entry in entries:
        if entry['voucherguid'] not in grouped:raise ConnectorError('Orphan receipt entry; no data applied.')
        guid=entry['ledgerguid'];name=entry['ledgername']
        if not guid.strip() or not name.strip():raise ConnectorError('Missing receipt ledger identity; no data applied.')
        dealer=yesno(entry['dealer'],'entry dealer');cash=yesno(entry['cash'],'entry cash/bank')
        if dealer and cash:raise ConnectorError('Ambiguous dealer/cash ledger; no data applied.')
        if (guid in dealers)!=dealer or (dealer and dealers[guid]['name']!=name):
            raise ConnectorError('Receipt dealer directory changed or scope disagrees; refresh dealer balances before retrying.')
        if name in names and names[name]!=guid:raise ConnectorError('Ambiguous receipt ledger names; no data applied.')
        identity=(name,dealer,cash)
        if guid in identities and identities[guid]!=identity:raise ConnectorError('Receipt ledger identity changed during day; no data applied.')
        names[name]=guid;identities[guid]=identity
        value=validate_balance({'balance':entry['amount'],'balancezero':entry['amountzero'],'balancedr':entry['amountdr']})
        grouped[entry['voucherguid']].append((guid,value,dealer,cash))
    result={};family=FAMILIES[kind]
    for guid,signature in manifests.items():
        alter,dt,vtype,number,cancelled,optional,postdated,deleted,count=signature
        lines=grouped[guid];inactive=cancelled or optional or postdated or deleted
        if len(lines)!=count:raise ConnectorError('Voucher detail rows do not match entry count; no data applied.')
        if not inactive and (not lines or sum(v for g,v,d,c in lines)!=0):
            raise ConnectorError('Missing/unbalanced active receipt voucher; no data applied.')
        cash=sum(v for g,v,d,c in lines if c);dealer_values=[v for g,v,d,c in lines if d]
        dealer_net=sum(dealer_values)
        # Mixed dealer debit/credit transfers must not inflate gross receipts.
        receipt=(family=='receipt' and cash<0 and dealer_net==-cash and all(v>=0 for v in dealer_values))
        refund=(family=='payment' and cash>0 and dealer_net==-cash and all(v<=0 for v in dealer_values))
        evidence=[]
        for ledger,value,isdealer,iscash in lines:
            if not isdealer:continue
            category='excluded' if inactive else 'receipt' if receipt and value>0 else 'refund' if refund and value<0 else 'adjustment'
            evidence.append(dict(ledger_guid=ledger,amount=value,category=category,bills=[],bill_evidence='not_requested'))
        result[guid]=dict(guid=guid,date=dt,kind=vtype,number=number[2:],
            alter_id=alter,inactive=inactive,rows=evidence,family=family,bill_evidence='not_requested',
            source_flags=dict(cancelled=cancelled,optional=optional,postdated=postdated,deleted=deleted),
            cash_bank_net=cash,dealer_net=dealer_net,
            entry_evidence=[dict(ledger_guid=g,ledger_name=identities[g][0],amount=v,dealer=d,cash_bank=c) for g,v,d,c in lines])
    return result,manifests

class Reader(PreviewReader):
    preview_only=False
    report_sync=True
    receipts_enabled=True
    receipt_only=True
    reversals_enabled=True
    def __init__(self,cfg):
        super().__init__(cfg);self.request_count=0;self.last_request=0
    def make_request(self,kind,cfg):
        receipt_kinds=('ReceiptCensus','EntryCensus','VoucherEntryCensus','ReceiptReport','PaymentCensus','PaymentEntryCensus','PaymentVoucherEntryCensus','PaymentReport','MoneyCensus','MoneyEntryCensus','MoneyVoucherEntryCensus','MoneyReport','HistoryCensus','HistoryEntryCensus','HistoryVoucherEntryCensus','HistoryReport')
        if kind in receipt_kinds and not self.receipts_enabled:raise ConnectorError('Receipt sync is paused; no request sent.')
        if kind not in ('VoucherMasterDependencies','MoneyLedgerRoles','SeasonDependencies','HistoryRevisionIndex','MoneyRevisionIndex','SeasonRevisionIndex','Company','DealerPreview','DealerCensus','Dealers','GroupCensus','Groups','BillCensus','BillReport','SeasonCensus','SeasonReport','SeasonCompactIndex','SeasonLedgerCensus','SeasonItemCensus')+receipt_kinds:
            raise ConnectorError('Only bounded dealer, Receipt and Payment evidence exports are permitted; direct transaction and index requests are disabled.')
        limit=getattr(self,'request_limit',MAX_REQUESTS)
        if self.request_count>=limit:raise ConnectorError(f'Read-job request limit {limit} reached on {kind}; no data applied.')
        self.request_count+=1
        delay=PAUSE_SECONDS-(time.monotonic()-self.last_request)
        if delay>0 and not __import__('raw_staging').offline():time.sleep(delay)
        self.last_request=time.monotonic();self.checkpoint()
        return build_request(kind,cfg)
    def response_limit(self,kind):
        if kind in ('VoucherMasterDependencies','MoneyLedgerRoles','SeasonDependencies'):return 8*1024*1024
        if kind in ('HistoryRevisionIndex','MoneyRevisionIndex','SeasonRevisionIndex','SeasonCompactIndex'):return 4*1024*1024
        if kind=='SeasonReport':return 8*1024*1024
        # failure68: the minimal typed count rows are ~834 bytes each in
        # Tally's formatted UTF-16 response. 2,928 rows exceed 2 MiB.
        # Permit the existing 5,000-owner contract, still with a hard cap.
        if kind in ('SeasonLedgerCensus','SeasonItemCensus'):return 8*1024*1024
        if kind=='SeasonCensus':return 2*1024*1024
        if kind=='BillReport':return 8*1024*1024
        if kind=='BillCensus':return 65536
        if kind=='MoneyReport':return 8*1024*1024
        if kind in ('MoneyVoucherEntryCensus','HistoryVoucherEntryCensus'):return 512*1024
        if kind in ('MoneyCensus','MoneyEntryCensus','HistoryCensus','HistoryEntryCensus'):return 65536
        if kind=='HistoryReport':return 1024*1024
        if kind=='PaymentVoucherEntryCensus':return 256*1024
        if kind in ('PaymentCensus','PaymentEntryCensus'):return 65536
        if kind=='PaymentReport':return 2*1024*1024
        if kind=='VoucherEntryCensus':return 256*1024
        if kind in ('ReceiptCensus','EntryCensus'):return 65536
        if kind=='ReceiptReport':return 2*1024*1024
        if kind in ('DealerCensus','GroupCensus'):return 65536
        if kind=='Groups':return 2*1024*1024
        return super().response_limit(kind) if kind in ('Company','DealerPreview') else MAX_BYTES
    def description(self,kind,cfg):
        if kind in ('Company','DealerPreview'):return super().description(kind,cfg)
        return 'Read-only report: '+kind+' · '+cfg['from_date']+' to '+cfg['to_date']
    def report(self,kind,scope=None,*,dealer_count=None):
        if kind=='Dealers' and dealer_count is None:
            raise ConnectorError('Independent dealer census required before reading balances.')
        cfg=dict(self.cfg,**(scope or {}))
        return report_rows(self.fetch(kind,scope),kind,cfg,self.cfg['verified_guid'],dealer_count=dealer_count)
    def preview(self,guid):
        result=super().preview(guid)
        result['message']=result['message'].replace('full and receipt sync remain paused.','use Read dealer balances for the complete directory.')
        return result
    def masters(self,guid):
        import raw_staging, sync_diagnostics
        active = raw_staging.ACTIVE.get()
        trace = sync_diagnostics.ACTIVE.get()
        if not (trace and isinstance(active,raw_staging.Session) and getattr(active,'boundary',None)
                and active.module in ('inventory','collections') and active.plan.get('voucher_merge')):
            return self._verified_directory(guid)
        key = (guid,active.boundary,raw_staging.encoded(raw_staging.scope(self.cfg)))
        active.directory_key = key
        active.directory_trace = trace
        active.directory_previous = trace.directory_cache.get(key)
        active.directory_tokens = []
        active.directory_responses = []
        try:
            result = self._verified_directory(guid)
            trace.directory_cache = {key:(active.directory_tokens,active.directory_responses)}
            return result
        finally:
            active.directory_key = None

    def _verified_directory(self,guid):
        if self.company()!=guid:raise ConnectorError('Company changed before dealer read; stopped.')
        import tally_hierarchy as tree, sys
        api=sys.modules[__name__]
        group_count=tree.group_count(self.fetch('GroupCensus'),api)
        groups=tree.group_rows(self.fetch('Groups'),self.cfg,group_count,api)
        before=dealer_census(self.fetch('DealerCensus'))
        rows,_=self.report('Dealers',dealer_count=before);ledgers=dealers_from(rows)
        # Counts alone miss a replacement/rename/revision at constant row count.
        # Repeat the proven report, without new TDL or per-page scans.
        repeated,_=self.report('Dealers',dealer_count=before)
        dealers_from(repeated)
        if {r['guid']:r for r in rows}!={r['guid']:r for r in repeated}:
            raise ConnectorError('Dealer identities, revisions or balances changed during read; no data applied. Retry once Tally is idle.')
        if tree.group_rows(self.fetch('Groups'),self.cfg,group_count,api)!=groups:
            raise ConnectorError('Group identities, parents or revisions changed; no data applied.')
        if tree.group_count(self.fetch('GroupCensus'),api)!=group_count:
            raise ConnectorError('Group census changed; no data applied.')
        tree.hierarchy(groups,ledgers,self.cfg['dealer_group'],ConnectorError)
        after=dealer_census(self.fetch('DealerCensus'))
        if after!=before:
            raise ConnectorError('Dealer census changed during read: before='+str(before)+', after='+str(after)+'; no data applied.')
        if self.company()!=guid:raise ConnectorError('Company changed during dealer read; no data applied.')
        return dict(ledger_signature={r['guid']:r for r in rows},ledgers=ledgers,groups=groups,group_root=self.cfg['dealer_group'],vouchers={},mode='dealers',balance_to=self.cfg['to_date'])
    def snapshot(self,guid):return self._snapshot(guid,True)
    def legacy_snapshot(self,guid):return self._snapshot(guid,False)
    def verify_saved_month(self,guid,evidence):
        return self._snapshot(guid,True,saved_evidence=evidence)
    def _snapshot(self,guid,ledger,*,saved_evidence=None):
        if not self.receipts_enabled:raise ConnectorError('Receipt sync is paused; no request sent.')
        start=self.cfg.get('_receipt_from');end=self.cfg.get('_receipt_to')
        try:
            first=date.fromisoformat(start);last=date.fromisoformat(end)
            if first>last or first.strftime('%Y-%m')!=last.strftime('%Y-%m') or (last-first).days>30:raise ValueError()
            if not date.fromisoformat(self.cfg['from_date'])<=first<=last<=date.fromisoformat(self.cfg['to_date']) or last>india_day():raise ValueError()
        except (ValueError,TypeError,KeyError):raise ConnectorError('One selected receipt month within configured coverage is required; no broad transaction scan allowed.')
        import tally_hierarchy as tree,sys
        if ledger:import tally_ledger_reconcile as receipts
        else:import tally_reversals as receipts
        api=sys.modules[__name__]
        snapshot=self.masters(guid)
        scope=dict(self.cfg,from_date=start,to_date=end)
        evidence=receipts.read_evidence(self,scope,snapshot['ledgers'],api,saved_evidence=saved_evidence) if ledger else None
        if not ledger:vouchers,summary=receipts.read(self,scope,snapshot['ledgers'],api)
        # Recheck the directory after receipts to reject concurrent moves,
        # revisions or balance changes; all financial tables commit together.
        if tree.group_count(self.fetch('GroupCensus'),api)!=len(snapshot['groups']):raise ConnectorError('Group census changed during receipt read.')
        if tree.group_rows(self.fetch('Groups'),self.cfg,len(snapshot['groups']),api)!=snapshot['groups']:raise ConnectorError('Group paths/revisions changed during receipt read.')
        after=dealer_census(self.fetch('DealerCensus'))
        if after!=len(snapshot['ledgers']):raise ConnectorError('Dealer census changed during receipt read.')
        rows,_=self.report('Dealers',dealer_count=after);dealers_from(rows)
        if {r['guid']:r for r in rows}!=snapshot['ledger_signature']:raise ConnectorError('Dealer identities, paths, revisions or balances changed during receipt read.')
        if self.company()!=guid:raise ConnectorError('Company changed during receipt read.')
        snapshot.pop('ledger_signature',None)
        if ledger:
            snapshot.update(source_evidence=evidence,mode='receipts',coverage_from=start,coverage_to=end)
            return snapshot
        snapshot['payment_review_items']=summary.pop('_payment_review_items',[])
        snapshot.update(vouchers=vouchers,mode='receipts',receipt_feed=receipts.FEED,receipt_summary=summary,coverage_from=start,coverage_to=end)
        return snapshot

"""Company verification and report preview only. No financial snapshot exporter."""
import http.client
import base64
import json
import re
import secrets
import time
from datetime import date
from decimal import Decimal
from tally_errors import ConnectorError
BUILD='NATIVE7-REPORT-BALANCE-1-2026-11-07'
PREVIEW_ROWS=10
MAX_BYTES=256*1024
READ_SECONDS=10
def unique_object(pairs):
    out={}
    for k,v in pairs:
        if k in out:raise ConnectorError('Duplicate JSON keys; ambiguous response was rejected.')
        out[k]=v
    return out

def decode_document(raw,max_bytes=MAX_BYTES):
    if len(raw)>max_bytes:
        raise ConnectorError('Native JSON response exceeds the 256 KiB preview limit; nothing applied.')
    try:
        if raw.startswith((b'\xff\xfe',b'\xfe\xff')):return raw.decode('utf-16')
        if raw[:2]==b'{\x00':return raw.decode('utf-16-le')
        if raw[:2]==b'\x00{':return raw.decode('utf-16-be')
        return raw.decode('utf-8-sig')
    except UnicodeError:
        raise ConnectorError('Invalid native JSON text encoding; nothing applied.')

def scalar(row,key,required=False):
    matches=[value for name,value in row.items() if name.casefold()==key.casefold()]
    if len(matches)>1:raise ConnectorError('Ambiguous native field casing: '+key)
    value=matches[0] if matches else None
    if isinstance(value,dict):
        if 'value' not in value:raise ConnectorError('Missing native value wrapper: '+key)
        value=value['value']
    if value is None or value=='':
        if required:raise ConnectorError('Required native method missing: '+key+'; no data applied.')
        return ''
    if isinstance(value,(list,dict)):raise ConnectorError('Unsupported native scalar: '+key)
    if isinstance(value,bool):return 'Yes' if value else 'No'
    return str(value).strip()

def company_identity(row,expected=None):
    # Accept only explicit identity methods, never names or newly generated IDs.
    candidates=[scalar(row,'guid'),scalar(row,'sc7companyguid')]
    metadata=row.get('metadata')
    if isinstance(metadata,dict):candidates.append(scalar(metadata,'guid'))
    candidates={value for value in candidates if value}
    if len(candidates)>1:raise ConnectorError('Conflicting native company identity methods; verification refused.')
    if not candidates:
        def keys(mapping):
            return ','.join(sorted(k for k in mapping if isinstance(k,str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,60}',k))[:20]) or '(none)'
        raise ConnectorError('Native company GUID was not returned. Row field names: '+keys(row)+'. Metadata field names: '+keys(metadata if isinstance(metadata,dict) else {})+'. No identity was guessed or saved.')
    value=next(iter(candidates))
    if expected and value!=expected:
        raise ConnectorError('Native company GUID differs from the previously verified company; verification refused.')
    return value

def tdl_literal(value):
    if not isinstance(value,str) or not value or any(c in value for c in ('"','\r','\n','\x00')):
        raise ConnectorError('The selected dealer group cannot be represented safely; no request sent.')
    return '"'+value+'"'

def definition(name,kind,attributes):
    return {'metadata':{'name':name,'type':kind},'attributes':attributes}

def build_request(kind,cfg):
    if kind not in ('Company','DealerPreview'):
        raise ConnectorError('Bulk and receipt requests are disabled in the report-preview build.')
    if not isinstance(cfg.get('company'),str) or not cfg['company']:raise ConnectorError('Selected company required.')
    variables=[{'name':'svExportFormat','value':'jsonex'},{'name':'svCurrentCompany','value':cfg['company']}]
    if kind=='Company':
        name='SC7CompanyIdentity';typ='Collection'
        body={'static_variables':variables,'fetch_List':['Name','GUID','SC7CompanyGUID'],
              'tdlmessage':[{'definitions':[definition(name,'Collection',[
                  {'Type':'Company'},{'Fetch':'Name,GUID,SC7CompanyGUID'},{'Native Method':'Name,GUID,SC7CompanyGUID'},
                  {'Compute':'SC7CompanyGUID : $GUID'}])]}]}
    else:
        try:
            start=date.fromisoformat(cfg['from_date']);end=date.fromisoformat(cfg['to_date'])
            if start>end:raise ValueError()
        except (ValueError,KeyError,TypeError):raise ConnectorError('Valid preview dates required.')
        variables += [{'name':'svFromDate','type':'Date','value':start.strftime('%Y%m%d')},
                      {'name':'svToDate','type':'Date','value':end.strftime('%Y%m%d')}]
        name='SC7Preview'+__import__('raw_staging').nonce(4);typ='Data';source=name+'Source';part=name+'Part';line=name+'Row';form=name+'Form'
        columns={'guid':'$GUID','name':'$Name','parent':'$Parent',
                 'balance':'If $ClosingBalance = 0 Then "0.00" Else $$String:$ClosingBalance',
                 'balancezero':'If $ClosingBalance = 0 Then "yes" Else "no"',
                 'balancedr':'If $$IsDr:$ClosingBalance Then "yes" Else "no"',
                 'masterid':'$$String:$MasterID','alterid':'$$String:$AlterID'}
        definitions=[
            definition(source,'Collection',[{'Type':'Ledger'},{'Child Of':tdl_literal(cfg.get('dealer_group'))},
                {'Belongs To':'Yes'},{'Max':str(PREVIEW_ROWS)},{'Fetch':'Name,GUID,Parent,ClosingBalance,MasterID,AlterID'}]),
            definition(name,'Report',[{'Form':form},{'Plain JSON':'Yes'},{'Export Empty Fields':'Yes'}]),
            definition(form,'Form',[{'Parts':part}]),
            definition(part,'Part',[{'Lines':line},{'Repeat':line+' : '+source},{'Scroll':'Vertical'},{'JSON Tag as Desc Name':'No'}]),
            definition(line,'Line',[{'Fields':','.join(name+k for k in columns)},{'JSON Tag':'"sc7rows"'}])]
        # Export Empty Fields does not cover zero-width fields. Give every
        # report field explicit width and make the zero/side fields nonempty.
        definitions += [definition(name+k,'Field',[{'Type':'String'},{'Width':'80'},{'Set As':expr},{'JSON Tag':'"'+k+'"'}]) for k,expr in columns.items()]
        body={'static_variables':variables,'tdlmessage':[{'definitions':definitions}]}
    headers={'Content-Type':'application/json;charset=utf-8','version':'1','tallyrequest':'Export','type':typ,'id':name,'Connection':'close'}
    return headers,b'\xef\xbb\xbf'+json.dumps(body,ensure_ascii=False,separators=(',',':')).encode()

def parse_document(raw,max_bytes=MAX_BYTES):
    try:
        result=json.loads(decode_document(raw,max_bytes),parse_float=Decimal,object_pairs_hook=unique_object,
                          parse_constant=lambda _:(_ for _ in ()).throw(ConnectorError('Non-finite JSON value.')))
    except ValueError:raise ConnectorError('Incomplete/invalid native report JSON; no data applied.')
    if not isinstance(result,dict) or type(result.get('status')) not in (int,str) or result['status'] not in (1,'1') or not isinstance(result.get('data'),dict):
        raise ConnectorError('Tally did not return a successful native report; no data applied.')
    return result['data']

REPORT_FIELDS={'guid','name','parent','balance','balancezero','balancedr','masterid','alterid'}

def safe_row_shape(row):
    """Fixed schema labels/types only. No raw keys or accounting values."""
    if not isinstance(row,dict):return {'row_type':type(row).__name__}
    labels={};other=0
    def shape(value):
        if isinstance(value,list):return {'type':'array','count':len(value),'item_types':sorted({type(v).__name__ for v in value})}
        if isinstance(value,dict):return {'type':'object','has_value_key':'value' in value,'field_count':len(value)}
        return {'type':type(value).__name__}
    for key,value in row.items():
        label=key.casefold()
        generated=re.fullmatch(r'sc7preview[a-f0-9]{8}(guid|name|parent|balance|balancezero|balancedr|masterid|alterid)',label)
        if generated:label='generated_'+generated.group(1)
        if label in REPORT_FIELDS|{'metadata','value','type','fields','field'} or generated:
            labels.setdefault(label,[]).append(shape(value))
        else:other+=1
    return {'row_type':'object','field_count':len(row),'recognized_labels_and_types':labels,'other_label_count':other}

def shape_error(message,row):
    return ConnectorError(message+' SHAPE1 '+json.dumps(safe_row_shape(row),sort_keys=True,separators=(',',':'))+'. No data applied.')

def validate_balance(row):
    from tally_connector import amount
    raw=scalar(row,'balance',True)
    value=amount(raw)
    zero=scalar(row,'balancezero',True).casefold()
    debit=scalar(row,'balancedr',True).casefold()
    if zero not in ('yes','no') or debit not in ('yes','no'):
        raise ConnectorError('Invalid explicit balance flags; no data applied.')
    if (zero=='yes')!=(value==0):
        raise ConnectorError('Balance contradicts the explicit zero flag; no data applied.')
    # Unsigned display text uses the independently exported side. If the text
    # has a sign or Dr/Cr suffix, it must agree with that side.
    directional=bool(re.search(r'(Dr|Cr)\s*$',raw,re.I) or raw.lstrip().startswith(('-','+')))
    if value and directional and (value<0)!=(debit=='yes'):
        raise ConnectorError('Balance sign contradicts debit/credit flag; no data applied.')
    return -abs(value) if debit=='yes' else abs(value)

def preview_rows(data):
    if set(data)!={'sc7rows'} or not isinstance(data['sc7rows'],list):
        raise ConnectorError('Unexpected report layout; no data applied. Share this message, not raw accounting output.')
    rows=data['sc7rows']
    if not 1<=len(rows)<=PREVIEW_ROWS:raise ConnectorError('Preview row count outside 1-10; no data applied.')
    guids=set();names=set();masterids=set()
    for row in rows:
        if not isinstance(row,dict):raise shape_error('Preview row is not an object.',row)
        # Native field labels already accept case-insensitive lookup. Apply
        # that same rule here, while rejecting ambiguous duplicate casing.
        normalized={key.casefold():value for key,value in row.items()}
        if len(normalized)!=len(row) or set(normalized)!=REPORT_FIELDS:
            raise shape_error('Preview report fields missing/unexpected.',row)
        row=normalized
        # These are plain report fields, never native object wrappers.
        if any(type(v) is not str for v in row.values()):raise shape_error('Unexpected report field type.',row)
        guid=scalar(row,'guid',True);name=scalar(row,'name',True);scalar(row,'parent',True)
        validate_balance(row)
        for key in ('masterid','alterid'):
            value=scalar(row,key,True)
            if not re.fullmatch('[0-9]+',value) or int(value)>2147483647 or (key=='masterid' and int(value)==0):
                raise ConnectorError('Invalid preview identity/revision; no data applied.')
        masterid=scalar(row,'masterid',True)
        if guid in guids or name in names or masterid in masterids:raise ConnectorError('Duplicate preview identities; no data applied.')
        guids.add(guid);names.add(name);masterids.add(masterid)
    return len(rows)

class Reader:
    preview_only=True
    def __init__(self,cfg):
        self.cfg=dict(cfg);self.progress=lambda message:None;self.cancelled=lambda:False
    def checkpoint(self):
        if self.cancelled():raise ConnectorError('Stopped at a request boundary; no data applied.')
    def make_request(self,kind,cfg):return build_request(kind,cfg)
    def response_limit(self,kind):return MAX_BYTES
    def description(self,kind,cfg):
        return 'Company identity check' if kind=='Company' else 'Reading at most 10 dealers; no snapshot will be applied'
    def fetch(self,kind,scope=None):
        self.checkpoint();cfg=dict(self.cfg,**(scope or {}));headers,body=self.make_request(kind,cfg);limit=self.response_limit(kind)
        self.progress(self.description(kind,cfg))
        raw=__import__('raw_staging').exchange('json:'+kind,self.cfg['port'],headers,body,limit,lambda:__import__('office_link').report(cfg,kind,headers,body,limit,lambda:self._fetch_raw(kind,headers,body,limit)))
        self.checkpoint();return parse_document(raw,limit)
    def _fetch_raw(self,kind,headers,body,limit):
        if [v for k,v in headers.items() if k.lower()=='tallyrequest']!=['Export']:
            raise ConnectorError('Only Tally export reports are allowed.')
        conn=http.client.HTTPConnection('127.0.0.1',self.cfg['port'],timeout=5);response=None;phase='connecting'
        try:
            __import__('sync_diagnostics').connect(conn, self.checkpoint);transport=conn.sock;transport.settimeout(READ_SECONDS)
            phase='response headers';conn.request('POST','/',body,headers);response=conn.getresponse()
            if response.status!=200:raise ConnectorError('Native preview HTTP '+str(response.status)+'; stopped without retry.')
            raw=bytearray();deadline=time.monotonic()+READ_SECONDS;phase='response body'
            unframed=response.length is None and not response.chunked
            while True:
                remaining=deadline-time.monotonic()
                if remaining<=0:raise TimeoutError()
                transport.settimeout(remaining)
                chunk=response.read1(min(16384,limit+1-len(raw)))
                if not chunk:
                    if response.length not in (None,0):raise http.client.IncompleteRead(bytes(raw), response.length)
                    break
                raw.extend(chunk)
                if len(raw)>limit:
                    # Diagnostic only: retain at most64KiB of the rejected raw
                    # response. Never parse/apply it or raise the read limit.
                    sample=bytes(raw[:65536])
                    self.oversized_response=dict(kind=kind,limit_bytes=limit,received_bytes=len(raw),prefix_bytes=len(sample),response_prefix_base64=base64.b64encode(sample).decode('ascii'),content_type=response.getheader('Content-Type'),content_encoding=response.getheader('Content-Encoding'),request_headers=headers,request_body=body.decode('utf-8-sig'))
                    raise ConnectorError(kind+' response exceeds '+str(limit)+' bytes; stopped without larger retry.')
                if response.length==0:break
                if unframed:
                    try:json.loads(decode_document(bytes(raw),limit))
                    except (ValueError,ConnectorError):pass
                    else:break
            return bytes(raw)
        except (OSError,http.client.HTTPException) as error:
            code=getattr(error,'winerror',None) or getattr(error,'errno',None)
            # Preserve the exact failed request for offline review even when
            # no response body/headers were received. Never retry it here.
            self.oversized_response=dict(kind=kind,phase=phase,error_type=type(error).__name__,os_code=code,
                timeout_seconds=READ_SECONDS,request_headers=headers,request_body=body.decode('utf-8-sig'),
                response_received=response is not None)
            raise ConnectorError(kind+' failed while '+phase+' ('+type(error).__name__+', OS '+str(code)+'); read stopped.') from error
        finally:
            if response is not None:response.close()
            conn.close()
            __import__('sync_diagnostics').finished()
    def company(self):
        rows=self.fetch('Company').get('collection')
        if not isinstance(rows,list):raise ConnectorError('Invalid company collection.')
        matches=[]
        for row in rows:
            if not isinstance(row,dict):raise ConnectorError('Invalid company row.')
            meta=row.get('metadata',{})
            if not isinstance(meta,dict) or str(meta.get('type','')).casefold()!='company':
                raise ConnectorError('Unexpected company object type; verification stopped.')
            name=meta.get('name')
            if (name or scalar(row,'name'))==self.cfg['company']:matches.append(row)
        if len(matches)!=1:raise ConnectorError('Exact selected company not uniquely found.')
        return company_identity(matches[0],self.cfg.get('verified_guid'))
    def preview(self,guid):
        if self.company()!=guid:raise ConnectorError('Company changed; preview stopped.')
        started=time.monotonic();data=self.fetch('DealerPreview');count=preview_rows(data);elapsed=round(time.monotonic()-started,2)
        values=[validate_balance(row) for row in data['sc7rows']]
        zero=sum(value==0 for value in values);debit=sum(value<0 for value in values);credit=sum(value>0 for value in values)
        if self.company()!=guid:raise ConnectorError('Company changed during preview; no data applied.')
        return {'mode':'preview','count':count,'elapsed_seconds':elapsed,
                'message':'Report preview received '+str(count)+' dealer rows in '+str(elapsed)+'s: '+str(zero)+' zero, '+str(debit)+' debit, '+str(credit)+' credit. Identity and explicit balance formats validated. No financial snapshot applied; full and receipt sync remain paused.'}
    def masters(self,guid):
        raise ConnectorError('Full dealer sync is paused after Tally freezes. Use the 10-dealer report preview only.')
    def snapshot(self,guid):
        raise ConnectorError('Receipt sync is paused while the report reader is qualified. Saved receipts are retained.')

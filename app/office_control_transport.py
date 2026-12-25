"""Office-proven bounded Tally Export transport for the collections pilot."""
from datetime import datetime, timezone
import hashlib
import http.client
import sync_diagnostics
import io
import json
from pathlib import Path
import re
import time
import xml.etree.ElementTree as ET

BUILD = 'SC-COUNTER-DELTA-PROBE-1-2026-11-24'
MAX_REQUESTS = 8
LIMIT = 2 * 1024 * 1024
READ_SECONDS = 35  # exact allowlisted Company control only
CONNECT_SECONDS = 5
SHADOW_ENABLED = False
PRODUCTION_ACTIVATION = False
EXPECTED_GUID = '1ce5c26c-322d-475d-a0e6-3c5346324003'
FIELDS = 'GUID,MasterID,AlterID,Date,VoucherTypeName,VoucherNumber,IsCancelled,IsOptional,IsPostDated,IsDeleted,AllLedgerEntries.LedgerName'
FLAGS = ('ISCANCELLED', 'ISOPTIONAL', 'ISPOSTDATED', 'ISDELETED')

class Anomaly(ValueError): pass
class ExchangeFailure(Anomaly):
    def __init__(self, error, body, wire, info):
        super().__init__(str(error)); self.body=body; self.wire=wire; self.info=info

def stamp(): return datetime.now(timezone.utc).isoformat()
def sha(raw): return hashlib.sha256(raw).hexdigest()
def encoded(obj): return json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')
def check(ok, reason):
    if not ok: raise Anomaly(reason)
def uint(value):
    check(isinstance(value, str) and re.fullmatch(r'[0-9]{1,19}',value.strip()), 'Missing/invalid native counter')
    result=int(value.strip()); check(result < 2**63, 'Native counter out of range'); return result

def decode(raw):
    if raw.startswith((b'\xff\xfe',b'\xfe\xff')): return raw.decode('utf-16')
    if raw[:2] in (b'{\x00',b'<\x00'): return raw.decode('utf-16-le')
    if raw[:2] in (b'\x00{',b'\x00<'): return raw.decode('utf-16-be')
    return raw.decode('utf-8-sig')

def unique(pairs):
    result={}
    for k,v in pairs:
        check(k not in result, 'Duplicate JSON key'); result[k]=v
    return result

def scalar(row,key):
    vals=[v for k,v in row.items() if k.casefold()==key.casefold()]
    check(len(vals)==1, 'Missing/duplicate native field: '+key)
    value=vals[0]
    check(isinstance(value,dict) and set(value).issuperset({'type','value'}), 'Invalid native scalar wrapper: '+key)
    check(isinstance(value['value'],str), 'Non-string native scalar: '+key)
    return value['value']

def control_request(cfg):
    fields=['Name','GUID','SC7CompanyGUID','AltMstId','AltVchId']
    body={'static_variables':[{'name':'svExportFormat','value':'jsonex'},{'name':'svCurrentCompany','value':cfg['company']}],
          'fetch_List':fields,'tdlmessage':[{'definitions':[{'metadata':{'name':'SC7CompanyControl','type':'Collection'},'attributes':[
              {'Type':'Company'},{'Fetch':','.join(fields)},{'Native Method':','.join(fields)},{'Compute':'SC7CompanyGUID : $GUID'}]}]}]}
    headers={'Content-Type':'application/json;charset=utf-8','version':'1','tallyrequest':'Export','type':'Collection','id':'SC7CompanyControl','Connection':'close'}
    return headers,b'\xef\xbb\xbf'+json.dumps(body,ensure_ascii=False,separators=(',',':')).encode('utf-8')

EXTRA = 'Narration,Reference,AllLedgerEntries.Amount,AllLedgerEntries.BankAllocations.InstrumentNumber,AllLedgerEntries.BankAllocations.TransactionType,AllLedgerEntries.BillAllocations.Name,AllLedgerEntries.BillAllocations.BillType,AllInventoryEntries.StockItemName,AllInventoryEntries.BilledQty,AllInventoryEntries.Rate'
def delta_request(cfg,low,high,financial=True):
    check(type(low) is int and type(high) is int and 0<=low<high<2**63, 'Invalid revision window')
    check(high-low <= 50, 'Revision page exceeds the fixed width')
    root=ET.Element('ENVELOPE');h=ET.SubElement(root,'HEADER')
    for k,v in [('VERSION','1'),('TALLYREQUEST','Export'),('TYPE','Collection'),('ID','SCCounterDelta')]:ET.SubElement(h,k).text=v
    desc=ET.SubElement(ET.SubElement(root,'BODY'),'DESC');sv=ET.SubElement(desc,'STATICVARIABLES')
    for k,v in [('SVCURRENTCOMPANY',cfg['company']),('SVEXPORTFORMAT','$$SysName:XML')]:ET.SubElement(sv,k).text=v
    message=ET.SubElement(ET.SubElement(desc,'TDL'),'TDLMESSAGE');c=ET.SubElement(message,'COLLECTION',NAME='SCCounterDelta')
    for k,v in [('TYPE','Voucher'),('MAX','51'),('INCLUDEDELETED','Yes'),('FILTER','SCCounterBound')]:ET.SubElement(c,k).text=v
    for field in (FIELDS+(','+EXTRA if financial else '')).split(','):
        ET.SubElement(c, 'NATIVEMETHOD').text = field
    ET.SubElement(message,'SYSTEM',TYPE='Formulae',NAME='SCCounterBound').text=f'($AlterID > {low}) AND ($AlterID <= {high})'
    raw=ET.tostring(root,encoding='utf-8',xml_declaration=True).replace(b'\r',b'&#13;')
    return {'Content-Type':'text/xml; charset=utf-8','Connection':'close'},raw

def membership_request(cfg, start, end, low, high):
    check(0 <= low < high < 2**63, 'Invalid membership AlterID window')
    first, last = (datetime.strptime(value, '%Y%m%d').date() for value in (start, end))
    check(start == first.strftime('%Y%m%d') and end == last.strftime('%Y%m%d')
          and 0 <= (last-first).days <= 6, 'Invalid membership date window')
    headers, template = delta_request(cfg, 0, 1,financial=False)
    root = ET.fromstring(template)
    root.find('./HEADER/ID').text = 'SCCompanyMembership'
    root.find('.//COLLECTION').set('NAME', 'SCCompanyMembership')
    variables = root.find('.//STATICVARIABLES')
    for tag, value in [('SVFROMDATE', start), ('SVTODATE', end)]:
        ET.SubElement(variables, tag, TYPE='Date').text = value
    root.find('.//SYSTEM').text = f'($AlterID > {low}) AND ($AlterID <= {high})'
    return headers, ET.tostring(root, encoding='utf-8', xml_declaration=True)


def controls(raw,cfg):
    doc=json.loads(decode(raw),object_pairs_hook=unique,parse_constant=lambda _: (_ for _ in ()).throw(Anomaly('Nonfinite JSON')))
    check(doc.get('status')=='1','Missing/unsuccessful JSON export status')
    rows=doc.get('data',{}).get('collection');check(isinstance(rows,list) and len(rows)==1,'Company must be a single object')
    row=rows[0];check(scalar(row,'name')==cfg['company'],'Company name mismatch')
    check(scalar(row,'guid')==cfg['guid']==scalar(row,'sc7companyguid'),'Company GUID mismatch')
    return {'guid':cfg['guid'],'name':cfg['company'],'masters':uint(scalar(row,'altmstid')),'vouchers':uint(scalar(row,'altvchid'))}

def one(node,key,exact=False):
    xs=node.findall(key);check(len(xs)==1 and len(xs[0])==0 and xs[0].text is not None,'Missing/duplicate/scalar XML field '+key)
    value=xs[0].text if exact else xs[0].text.strip();check(bool(value),'Empty XML field '+key);return value

class ExportStatusError(Anomaly):
    def __init__(self, root):
        super().__init__('Missing/unsuccessful XML export status')
        nodes = root.findall('./HEADER/STATUS')
        status = (nodes[0].text or '').strip() if len(nodes) == 1 else ''
        self.export_metadata = dict(
            xml_status=status if re.fullmatch(r'-?[0-9]{1,8}', status) else None,
            xml_status_shape=('missing' if not nodes else 'duplicate' if len(nodes) > 1
                              else 'empty' if not status else 'present'),
            xml_envelope=root.tag == 'ENVELOPE',
            xml_collection_count=len(root.findall('./BODY/DATA/COLLECTION')),
        )


def delta(raw,low,high,require_names=True,retain_unresolved=False,details=None):
    text=decode(raw);check('<!DOCTYPE' not in text.upper() and '<!ENTITY' not in text.upper(),'DTD/entities refused')
    # Metadata has no optional stock placeholder: do not clean invalid identity/name bytes.
    # Same narrow namespace declaration used by the pinned XML decoder; raw bytes stay unchanged.
    if re.search(r'</?UDF:',text) and 'xmlns:UDF=' not in text:
        text=text.replace('<ENVELOPE>','<ENVELOPE xmlns:UDF="urn:tally:udf">',1)
    # Remove only exact nonfinancial inventory placeholders observed in office capture.
    # Other invalid references, including those in names/identities, still fail XML parsing.
    text=re.sub(r'(<(?:INDENTNO|ORDERNO|TRACKINGNUMBER) TYPE="String">)&#4; Not Applicable(</(?:INDENTNO|ORDERNO|TRACKINGNUMBER)>)', r'\1Not Applicable\2', text)
    root=ET.fromstring(text)
    errors=[(n.text or '') for n in root.iter() if n.tag.upper() in ('ERROR','LINEERROR','ERRORMSG')]
    check(not errors,'Tally error: '+'; '.join(errors))
    if root.findtext('./HEADER/STATUS') != '1':
        raise ExportStatusError(root)
    cols=root.findall('./BODY/DATA/COLLECTION');check(len(cols)==1,'Missing/duplicate collection')
    check(all(n.tag=='VOUCHER' for n in cols[0]),'Unexpected collection object')
    vouchers=cols[0].findall('VOUCHER');check(len(vouchers)<=51,'Record limit not respected')
    rows=[];guids=set();masters=set()
    for v in vouchers:
        guid=one(v,'GUID');master=uint(one(v,'MASTERID'));alter=uint(one(v,'ALTERID'))
        check(guid not in guids and master not in masters and master>0,'Duplicate/invalid voucher identity');guids.add(guid);masters.add(master)
        check(low<alter<=high,'Voucher outside requested AlterID window')
        if details is not None:
            details[guid,alter]=__import__('inbox').extract(v)
        day=one(v,'DATE');datetime.strptime(day,'%Y%m%d')
        flags={k:one(v,k) for k in FLAGS};check(all(x in ('Yes','No') for x in flags.values()),'Unknown voucher flag')
        legs=v.findall('ALLLEDGERENTRIES.LIST')
        empty_block=(len(legs)==1 and not legs[0].attrib and not len(legs[0])
                     and not (legs[0].text or '').strip())
        kind=one(v,'VOUCHERTYPENAME')
        names=[];membership_issues=[]
        for index,leg in enumerate(legs):
            fields=leg.findall('LEDGERNAME')
            if len(fields)==1 and not len(fields[0]) and fields[0].text and fields[0].text.strip():
                names.append(fields[0].text)
            else:
                membership_issues.append(dict(leg_index=index,issue='missing_empty_duplicate_or_nested_name'))
        known_empty=empty_block and (flags['ISCANCELLED']=='Yes' or kind=='Stock Journal')
        if not retain_unresolved:
            if known_empty:membership_issues=[]
            check(not membership_issues,'Missing/duplicate/scalar XML field LEDGERNAME')
            check(not require_names or names or flags['ISDELETED']=='Yes' or known_empty,'Ledger names missing from delta')
        # Unknown name shape is retained only in the metadata capture candidate.
        # It never qualifies a changed-party list or authorizes financial publication.
        if retain_unresolved and require_names and not legs:
            membership_issues.append(dict(issue='ledger_collection_absent'))
        number_nodes=v.findall('VOUCHERNUMBER')
        if retain_unresolved and (not number_nodes or len(number_nodes)==1 and not len(number_nodes[0]) and not (number_nodes[0].text or '').strip()):
            number=None
        else:number=one(v,'VOUCHERNUMBER')
        rows.append({'guid':guid,'masterid':master,'alterid':alter,'date':day,'kind':kind,'number':number,
                     'flags':flags,'ledger_names':names})
        if flags['ISCANCELLED']=='Yes':rows[-1]['membership_status']='prior_membership_required'
        elif known_empty:rows[-1]['membership_status']='stock_journal_membership_unresolved'
        elif retain_unresolved and require_names and membership_issues:rows[-1]['membership_status']='ledger_membership_unresolved'
        if retain_unresolved:
            rows[-1]['membership_issues']=membership_issues
            if number is None:rows[-1]['metadata_issues']=['voucher_number_absent_or_blank']
            if flags['ISDELETED']=='Yes':rows[-1]['membership_status']='verified_deletion_and_prior_membership_required'
    return rows

def assert_export(cfg,headers,body):
    # Exact reconstruction: no arbitrary payload can reach the socket.
    if headers.get('tallyrequest')=='Export':
        check((headers,body)==control_request(cfg),'Modified/non-allowlisted Company request refused')
    else:
        doc=ET.fromstring(body);expression=doc.findtext('.//SYSTEM') or ''
        if doc.findtext('./HEADER/ID') == 'SCCompanyMembership':
            match = re.fullmatch(r'\(\$AlterID > ([0-9]+)\) AND \(\$AlterID <= ([0-9]+)\)', expression)
            check(match is not None, 'Non-allowlisted membership predicate')
            variables = doc.find('.//STATICVARIABLES')
            check(variables is not None, 'Membership dates missing')
            dates = [one(variables, name) for name in ('SVFROMDATE', 'SVTODATE')]
            expected = membership_request(cfg, *dates, *map(int, match.groups()))
            check((headers, body) == expected, 'Modified/non-Export membership request refused')
            return
        match=re.fullmatch(r'\(\$AlterID > ([0-9]+)\) AND \(\$AlterID <= ([0-9]+)\)',expression)
        check(match is not None,'Non-allowlisted delta predicate')
        check((headers,body)==delta_request(cfg,*map(int,match.groups())),'Modified/non-Export request refused')

class WireReader(io.RawIOBase):
    """Observe actual recv, including bytes consumed by HTTP header parsing."""
    def __init__(self,sock,info,wire,deadline):super().__init__();self.sock=sock;self.socket_io=sock.makefile('rb',buffering=0);self.info=info;self.wire=wire;self.deadline=deadline
    def close(self):
        try:self.socket_io.close()
        finally:super().close()
    def readable(self):return True
    def readinto(self,b):
        remaining=self.deadline-time.perf_counter();check(remaining>0,'Read deadline exceeded')
        self.sock.settimeout(remaining);n=self.socket_io.readinto(b)
        now=time.perf_counter()
        if n:
            if self.info.get('_first_wire') is None:self.info['_first_wire']=now
            left=LIMIT+65536-len(self.wire);self.wire.extend(memoryview(b)[:min(left,n)])
            self.info['wire_truncated']=n>left
            check(n<=left,'Wire capture/header cap exceeded')
        check(now<=self.deadline,'Read deadline exceeded')
        return n

class ObservedSocket:
    def __init__(self,sock,info,wire,deadline):self.sock=sock;self.info=info;self.wire=wire;self.deadline=deadline
    def makefile(self,mode):return io.BufferedReader(WireReader(self.sock,self.info,self.wire,self.deadline))
    def __getattr__(self,name):return getattr(self.sock,name)

def fetch(cfg,headers,body):
    assert_export(cfg,headers,body)
    read_seconds = READ_SECONDS if headers.get('tallyrequest') == 'Export' else 60
    start=time.perf_counter();raw=bytearray();wire=bytearray();response=None
    info={'started_utc':stamp(),'phase':'connect','complete':False,'connect_seconds':None,'first_byte_seconds':None,
          'headers_seconds':None,'first_body_seconds':None,'full_body_seconds':None,'_first_wire':None}
    conn=http.client.HTTPConnection('127.0.0.1',cfg['port'],timeout=CONNECT_SECONDS)
    sent=None
    try:
        sync_diagnostics.connect(conn);info['connect_seconds']=time.perf_counter()-start;info['phase']='send'
        conn.sock.settimeout(read_seconds);conn.request('POST','/',body,headers);sent=time.perf_counter()
        conn.sock=ObservedSocket(conn.sock,info,wire,sent+read_seconds);info['phase']='headers'
        response=conn.getresponse();info['headers_seconds']=time.perf_counter()-sent
        info.update(http_status=response.status,response_headers=response.getheaders())
        check(response.getheader('Content-Encoding') in (None,'','identity'),'Unexpected content encoding')
        check(response.length is None or response.length<=LIMIT,'Declared response exceeds 2 MiB')
        check(response.length is not None or response.chunked or response.will_close,'Ambiguous response framing')
        info['phase']='body'
        while True:
            check(time.perf_counter()-sent<read_seconds,'Read deadline exceeded')
            chunk=response.read1(min(16384,LIMIT+1-len(raw)))
            if not chunk:
                check(response.length in (None,0),'Incomplete response body');break
            if info['first_body_seconds'] is None:info['first_body_seconds']=time.perf_counter()-sent
            raw.extend(chunk);check(len(raw)<=LIMIT,'Response exceeds 2 MiB')
            if response.length==0:break
        info['full_body_seconds']=time.perf_counter()-sent;info['complete']=True
        check(response.status==200,'Tally HTTP status '+str(response.status))
        return bytes(raw),bytes(wire),info
    except (Exception,KeyboardInterrupt) as error:
        info.update(error_type=type(error).__name__,error=str(error) or 'Operator stopped')
        raise ExchangeFailure(error,bytes(raw),bytes(wire),info) from error
    finally:
        if info['_first_wire'] is not None and sent is not None:info['first_byte_seconds']=max(0,info['_first_wire']-sent)
        info.pop('_first_wire',None);info['elapsed_seconds']=time.perf_counter()-start;info['finished_utc']=stamp();info['response_bytes']=len(raw)
        if response is not None:response.close()
        conn.close()
        __import__('sync_diagnostics').finished()

def validate_cfg(cfg):
    check(isinstance(cfg['company'],str) and cfg['company'] and not any(ord(c)<32 for c in cfg['company']),'Exact company name required')
    check(isinstance(cfg['guid'],str) and re.fullmatch(r'[0-9a-fA-F-]{36}',cfg['guid']),'Expected company GUID required')
    check(type(cfg['port']) is int and 1024<=cfg['port']<=65535,'Invalid local port')
    return cfg

def protect_output(output,app_folder=None):
    path=Path(output).resolve();check(not any('recovery' in x.casefold() or x in ('20261120_050530_b793e66d','20261118_061525') for x in path.parts),'Results cannot be in recovery folders')
    if app_folder:
        app=Path(app_folder).resolve();check(path!=app and app not in path.parents,'Results must be outside the active installation')
    for parent in (path,*path.parents):
        check(not (parent/'CURRENT_INSTALLATION.json').is_file() and not (parent/'data'/'review.sqlite3').is_file(),'Results cannot be inside an app installation')
    return path


"""One-party evidence capture. Export only; SQLite opened read-only. No app imports."""
import datetime, hashlib, http.client, json, pathlib, sqlite3, sys, time, zipfile
import xml.etree.ElementTree as ET
import re

START='20260401'; END='20260430'; LIMIT=2*1024*1024

def node(parent,tag,text=None,**attrs):
 e=ET.SubElement(parent,tag,attrs)
 if text is not None:e.text=text
 return e

def serialize(root):
 # XML parsers normalize literal CR/CRLF in text. Character references retain
 # the exact saved identity; never strip, collapse or substitute ledger names.
 return ET.tostring(root,encoding='utf-8',xml_declaration=True).replace(b'\r',b'&#13;')

def request(company,party,kind,start=None,end=None):
 start=(start or START).replace("-", "");end=(end or END).replace("-", "")
 root=ET.Element('ENVELOPE');h=node(root,'HEADER')
 for k,v in [('VERSION','1'),('TALLYREQUEST','Export'),('TYPE','Object' if kind=='ledger' else 'Collection')]:node(h,k,v)
 if kind=='ledger':node(h,'SUBTYPE','Ledger')
 node(h,'ID',party if kind=='ledger' else 'SC_Age_Qualification',**({'TYPE':'Name'} if kind=='ledger' else {}))
 desc=node(node(root,'BODY'),'DESC');sv=node(desc,'STATICVARIABLES')
 for k,v in [('SVCURRENTCOMPANY',company),('SVEXPORTFORMAT','$$SysName:XML'),('SVFROMDATE',start),('SVTODATE',end),('SVCURRENTDATE',end)]:node(sv,k,v,**({'TYPE':'Date'} if k in ('SVFROMDATE','SVTODATE','SVCURRENTDATE') else {}))
 if kind=='ledger':
  fetch=node(desc,'FETCHLIST')
  for field in ['Name','GUID','Parent','OpeningBalance','ClosingBalance','IsBillWiseOn']:node(fetch,'FETCH',field)
 else:
  c=node(node(node(desc,'TDL'),'TDLMESSAGE'),'COLLECTION',NAME='SC_Age_Qualification')
  node(c,'TYPE','Vouchers : Ledger');node(c,'CHILDOF','"'+party.replace('\\','\\\\').replace('"','\\"')+'"');node(c,'MAX','51')
  node(c,'FETCH','GUID,MasterID,AlterID,Date,VoucherTypeName,VoucherNumber,PartyLedgerName,IsCancelled,IsOptional,IsPostDated,AllLedgerEntries.LedgerName,AllLedgerEntries.Amount,AllLedgerEntries.IsDeemedPositive,AllLedgerEntries.BillAllocations.*')
 return serialize(root)

def ageing_xml_bytes(raw):
    """Decode a standalone legacy nonbreaking space without changing valid UTF-8."""
    try:
        raw.decode('utf-8-sig')
        return raw
    except UnicodeDecodeError:
        text = raw.decode('utf-8-sig', errors='surrogateescape')
        repaired = text.replace('\udca0', '\u00a0')
        try:
            return repaired.encode('utf-8')
        except UnicodeEncodeError as error:
            from tally_errors import ConnectorError
            raise ConnectorError('Ageing source: unsupported response encoding. Original export retained.') from error


def parse_response(raw):
 # Tally emits XML1.0-invalid char4 only in these optional stock placeholders.
 # Preserve original bytes in output. Never strip characters from money/identity.
 if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():raise ValueError('Unsupported XML declaration')
 text=raw.decode('utf-8-sig')
 for tag in ('INDENTNO','ORDERNO','TRACKINGNUMBER'):
  text=re.sub(r'(<'+tag+r'(?: TYPE="String")?>)&#4;( Not Applicable</'+tag+r'>)',r'\1[TALLY-CHAR-4]\2',text)
 if '&#4;' in text:raise ValueError('Unexpected control character location; raw evidence retained')
 if re.search(r'</?UDF:',text) and 'xmlns:UDF=' not in text:
  text=text.replace('<ENVELOPE>','<ENVELOPE xmlns:UDF="urn:tally:udf">',1)
 return ET.fromstring(text)


def fetch(port,payload):
 return __import__('office_link').ageing(payload,LIMIT,lambda: local_fetch(port,payload))

def local_fetch(port,payload):
 # Only internally generated export envelopes may reach transport.
 root=ET.fromstring(payload)
 if root.findtext('./HEADER/TALLYREQUEST')!='Export':raise ValueError('Non-export request refused')
 conn=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
 try:
  __import__('sync_diagnostics').connect(conn);conn.sock.settimeout(15);sock=conn.sock
  conn.request('POST','/',payload,{'Content-Type':'text/xml; charset=utf-8','Connection':'close'})
  response=conn.getresponse()
  if response.status!=200:raise ValueError('Tally HTTP status '+str(response.status))
  chunks=[];size=0;deadline=time.monotonic()+15
  while True:
   left=deadline-time.monotonic()
   if left<=0:raise TimeoutError('Response exceeded 15 seconds')
   sock.settimeout(left);chunk=response.read1(min(16384,LIMIT+1-size))
   if not chunk:break
   chunks.append(chunk);size+=len(chunk)
   if size>LIMIT:raise ValueError('Response exceeded 2 MiB; stopped, no retry')
  return b''.join(chunks)
 finally:
  conn.close()
  __import__('sync_diagnostics').finished()

def config(folder):
 db=pathlib.Path(folder).resolve()/'data'/'review.sqlite3'
 with sqlite3.connect(db.as_uri()+'?mode=ro',uri=True) as conn:
  row=conn.execute('SELECT value FROM tally_settings WHERE id=1').fetchone()
  if not row:raise ValueError('Saved connector settings missing')
  cfg=json.loads(row[0]);guid=cfg.get('verified_guid');port=cfg.get('port')
  if not guid or type(port) is not int or not 1024<=port<=65535:raise ValueError('Verified saved company/port required')
  parties=conn.execute('SELECT guid,name FROM tally_ledgers WHERE company=? AND dealer=1 AND active=1',(guid,)).fetchall()
  matches=[p for p in parties if 'ashapura' in p[1].casefold() and 'chuda' in p[1].casefold()]
  if len(matches)!=1:raise ValueError('Expected exactly one saved Ashapura / Chuda debtor; found '+str(len(matches)))
 return cfg,matches[0]

def main():
 folder=sys.argv[1] if len(sys.argv)==2 else input('Existing app folder: ').strip().strip('"')
 out=pathlib.Path(__file__).resolve().parent/('Ageing_Result_'+datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.zip')
 summary={'status':'not_started','period':'2026-04-01 to 2026-04-30','purpose':'field qualification only; not an accepted ageing source','requests':0}
 with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
  try:
   cfg,(party_id,party)=config(folder)
   summary.update(company=cfg['company'],expected_company_guid=cfg['verified_guid'],party=party,expected_party_guid=party_id)
   print('Reading:',party,'| April 2026 only | Export-only')
   for label,kind in [('ledger_before','ledger'),('vouchers','vouchers'),('ledger_after','ledger')]:
    payload=request(cfg['company'],party,kind);z.writestr(label+'_request.xml',payload)
    summary['requests']+=1;raw=fetch(cfg['port'],payload);z.writestr(label+'_response.xml',raw)
    summary[label+'_sha256']=hashlib.sha256(raw).hexdigest()
    if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():raise ValueError('Unsupported XML declarations; raw evidence retained')
    doc=parse_response(raw)
    errors=[e.text for e in doc.iter() if e.tag.upper() in ('LINEERROR','ERROR')]
    if errors:raise ValueError('Tally returned an error; see captured response')
    if kind=='ledger':
     guids=[e.text for e in doc.iter() if e.tag.upper()=='GUID']
     if party_id not in guids:raise ValueError('Ledger GUID absent or mismatched; stop before voucher export')
    else:
     vouchers=doc.findall('./BODY/DATA/COLLECTION/VOUCHER');summary['voucher_rows']=len(vouchers)
     dates=[v.findtext('DATE','') for v in vouchers]
     summary['returned_dates']=sorted(set(dates))
     if not vouchers or any(not START<=stamp<=END or len(stamp)!=8 for stamp in dates):raise ValueError('Requested April period not respected; captured evidence retained, no acceptance')
     if any(not any(e.findtext('LEDGERNAME')==party for e in v.findall('ALLLEDGERENTRIES.LIST')) for v in vouchers):raise ValueError('Voucher outside selected party')
     summary['bill_allocation_rows']=sum(e.tag.upper()=='BILLALLOCATIONS.LIST' for e in doc.iter())
     if len(vouchers)>=51:raise ValueError('Voucher cap reached; completeness not established')
   summary['status']='captured_for_review'
   summary['ledger_raw_unchanged']=summary['ledger_before_sha256']==summary['ledger_after_sha256']
  except Exception as e:
   summary['status']='stopped';summary['error']=str(e);print('Stopped:',e)
  z.writestr('SUMMARY.json',json.dumps(summary,indent=2))
 print('Send this file back:',out)
 print('No application data or Tally records were changed. Do not rerun to fix an error; send the result.')
 return 0 if summary['status']=='captured_for_review' else 1

if __name__=='__main__':sys.exit(main())

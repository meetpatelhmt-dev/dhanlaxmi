"""Strict offline validation of the live-qualified one-party XML shape."""
from decimal import Decimal
from datetime import datetime
from ageing_export_transport import parse_response
from tally_errors import ConnectorError

def require(ok,message):
 if not ok:raise ConnectorError('Ageing source: '+message)
def one(e,k):
 xs=e.findall(k);require(len(xs)==1 and xs[0].text is not None,'missing/duplicate '+k);return xs[0].text.strip()
def closing_value(ledger):
 xs=ledger.findall('CLOSINGBALANCE')
 require(len(xs)==1,'missing/duplicate CLOSINGBALANCE')
 field=xs[0];require(field.get('TYPE')=='Amount' and not len(field),'invalid CLOSINGBALANCE shape')
 value=(field.text or '').strip()
 return -money(value) if value else None
def money(s):
 v=Decimal(s)*100;require(v.is_finite() and v==v.to_integral_value() and abs(v)<9e15,'invalid paise');return int(v)
def document(raw):
 r=parse_response(raw)
 errors=[(e.text or '').strip() for e in r.iter() if e.tag.upper() in ('LINEERROR','ERROR','ERRORMSG')]
 if any('Could not find Ledger:' in e for e in errors):
  raise ConnectorError('Ageing source: saved ledger name is unavailable in Tally. Refresh the saved dealer directory, verify the same ledger GUID/name and retry this party. Previous evidence retained. '+next(e for e in errors if 'Could not find Ledger:' in e)[:240])
 require(not errors,'Tally error: '+'; '.join(errors)[:300]);require(r.findtext('./HEADER/STATUS')=='1','unsuccessful export');return r
def identity(e,k):
 xs=e.findall(k);require(len(xs)==1 and xs[0].text is not None and not len(xs[0]),'missing/duplicate identity '+k)
 return xs[0].text

def control(raw,pid,name):
 xs=document(raw).findall('./BODY/DATA/TALLYMESSAGE/LEDGER');require(len(xs)==1,'ledger count');l=xs[0]
 require(l.get('NAME')==name and one(l,'GUID')==pid,'ledger identity mismatch')
 return -money(one(l,'OPENINGBALANCE')),closing_value(l)
def decode(before,raw,after,pid,name,start,end):
 opening,closing=control(before,pid,name);require((opening,closing)==control(after,pid,name),'controls changed')
 # Only an explicitly non-bill-wise ledger permits unreferenced movements.
 ledgers=[document(x).find('./BODY/DATA/TALLYMESSAGE/LEDGER') for x in (before,after)]
 non_billwise=all(len(l.findall('ISBILLWISEON'))==1 and l.findtext('ISBILLWISEON')=='No' for l in ledgers)
 require([l.findtext('ISBILLWISEON') for l in ledgers][0]==[l.findtext('ISBILLWISEON') for l in ledgers][1],'bill-wise setting changed')
 events=decode_events(raw,name,start,end,non_billwise)
 movement=sum(e['amount'] for e in events)
 if closing is not None:require(opening+movement==closing,'ledger reconciliation failed')
 result=dict(party_id=pid,opening=opening,closing=closing,events=events,status='reconciled_period' if closing is not None else 'missing_closing_control',ageing_qualified=False)
 if closing is None:result['calculated_closing']=opening+movement
 return result

def decode_events(raw,name,start,end,non_billwise):
 collections=document(raw).findall('./BODY/DATA/COLLECTION')
 require(len(collections)==1 and all(v.tag=='VOUCHER' for v in collections[0]),'invalid voucher collection')
 vs=list(collections[0]);require(len(vs)<51,'cap reached')
 seen=set();events=[];movement=0;refs={}
 for v in vs:
  guid=one(v,'GUID');require(guid not in seen,'duplicate voucher');seen.add(guid)
  stamp=datetime.strptime(one(v,'DATE'),'%Y%m%d').date().isoformat();require(start<=stamp<=end,'outside period')
  for flag in ('ISCANCELLED','ISOPTIONAL','ISPOSTDATED','ISDELETED'):require(one(v,flag)=='No','inactive/unknown voucher needs review')
  revision=one(v,'ALTERID');require(revision.isdigit(),'invalid revision')
  legs=v.findall('ALLLEDGERENTRIES.LIST');require(legs and sum(money(one(e,'AMOUNT')) for e in legs)==0,'voucher imbalance')
  selected=[(i,e) for i,e in enumerate(legs) if identity(e,'LEDGERNAME')==name];require(len(selected)==1,'ambiguous party leg')
  index,e=selected[0];value=-money(one(e,'AMOUNT'));movement+=value;alloc=[]
  for ai,b in enumerate(e.findall('BILLALLOCATIONS.LIST')):
   if not len(b):continue
   kind=one(b,'BILLTYPE')
   require(kind in ('New Ref','Agst Ref','On Account','Advance'),'unsupported bill type')
   if kind=='On Account' and not b.findall('BILLID') and not b.findall('BILLDATE'):
    names=b.findall('NAME')
    require(len(names)==1 and not len(names[0]) and not (names[0].text or '').strip(),'invalid unreferenced On Account name')
    # A source-edge identity, never a bill identity or an invented bill date.
    bid=f'on-account:{guid}:{index}:{ai}';ref='On Account';origin=None
   else:
    bid=one(b,'BILLID');ref=one(b,'NAME');origin=datetime.strptime(one(b,'BILLDATE'),'%Y%m%d').date().isoformat()
    require(bid not in refs or refs[bid]==(ref,origin),'conflicting bill identity');refs[bid]=(ref,origin)
   alloc.append(dict(id=bid,name=ref,date=origin,kind=kind,amount=-money(one(b,'AMOUNT'))))
  if not alloc and non_billwise and value:
   alloc=[dict(id=f'non-billwise:{guid}:{index}',name='Unreferenced non-bill-wise movement',date=None,kind='On Account',amount=value)]
  require(sum(a['amount'] for a in alloc)==value,'allocation imbalance')
  events.append(dict(guid=guid,revision=revision,date=stamp,number=one(v,'VOUCHERNUMBER'),master_id=one(v,'MASTERID'),voucher_type=one(v,'VOUCHERTYPENAME'),invoice=v.findtext('ISINVOICE')=='Yes',line_index=index,amount=value,allocations=alloc))
 return events

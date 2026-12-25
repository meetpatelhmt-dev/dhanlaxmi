"""Custom invoice residual columns. Pure exact-paise projection; no allocation policy."""
import json
from datetime import timedelta
from debtor_ageing import bounds,day
from tally_errors import ConnectorError

DEFAULT_RANGES=[dict(label='0–30 days',min_days=0,max_days=30),dict(label='31–60 days',min_days=31,max_days=60),dict(label='61–90 days',min_days=61,max_days=90),dict(label='91+ days',min_days=91,max_days=None)]
MAX_RANGES=12

def ranges(value=None):
 if value is None:return [dict(r) for r in DEFAULT_RANGES]
 if isinstance(value,str):
  if len(value.encode())>8192:raise ConnectorError('Ageing range settings are too large.')
  try:value=json.loads(value)
  except (TypeError,ValueError):raise ConnectorError('Enter valid ageing ranges.')
 if not isinstance(value,list) or not 1<=len(value)<=MAX_RANGES:raise ConnectorError('Choose 1–12 ageing ranges.')
 out=[];labels=set()
 for row in value:
  if not isinstance(row,dict) or set(row)!={'label','min_days','max_days'}:raise ConnectorError('Each ageing range needs a label, minimum and maximum.')
  label=row['label']
  if not isinstance(label,str) or not label.strip() or len(label)>40 or any(ord(c)<32 for c in label):raise ConnectorError('Range labels must contain 1–40 readable characters.')
  label=label.strip();identity=label.casefold()
  if identity in labels:raise ConnectorError('Use a different label for each ageing range.')
  labels.add(identity);lo,hi=bounds(row['min_days'],row['max_days'])
  out.append(dict(label=label,min_days=lo,max_days=hi))
 previous=None
 for row in sorted(out,key=lambda r:r['min_days']):
  if previous is not None and (previous['max_days'] is None or row['min_days']<=previous['max_days']):raise ConnectorError('Ageing ranges overlap. Endpoints are inclusive.')
  previous=row
 return out

def opening(evidence,start):
 """Opening is immediately before start-date movements, never a second residual."""
 if start==evidence['coverage_start']:return evidence['opening_balance'],'source_opening'
 previous=(day(start)-timedelta(days=1)).isoformat()
 if evidence['coverage_start']<start<=evidence['coverage_end'] and previous in evidence['controls']:return evidence['controls'][previous],'dated_control'
 return None,'unavailable'

def opening_projection(evidence, result, columns):
    """Only a lower bound is known for a consolidated FY opening."""
    first = evidence['coverage_start']
    debit = sum(b['remaining'] for b in result['bills']
                if b['id'] == 'opening' and b['bill_date'] is None)
    credit = sum(c['remaining_paise'] for c in result.get('credit_sources', [])
                 if c['id'] == 'opening')
    minimum = None
    index = None
    if debit and first.endswith('-04-01'):
        minimum = (day(result['as_of']) - day(first)).days + 1
        if not result['unapplied_credit'] and result.get('difference') == 0:
            index = next((i for i, column in enumerate(columns)
                          if column['max_days'] is None and column['min_days'] <= minimum), None)
    return dict(opening_debit_remaining=debit, opening_credit_remaining=credit,
                opening_min_days=minimum, opening_range_index=index,
                opening_separate=debit if index is None else 0,
                other_undated=result['unknown']-debit)


def collection_limits(row, columns, start):
 # Separately report FY classifications and gross-to-net bounds.
 result=dict(collection_basis='review',old_debt_bounds=[])
 if (row.get('coverage_start')!=start or not start.endswith('-04-01') or
     row.get('difference')!=0 or row.get('control') is None or
     set(row.get('issues',[]))-{'unallocated_credits','unknown_bill_dates'}):
  return result
 credits=row['unapplied_credit']
 net=max(0,row['control']-row.get('maintenance_paise',0))
 if row.get('payment_only_debit')==net and net and not credits and row['other_undated']==net:
  result['collection_basis']='payment_only_debit'
  result['old_debt_bounds']=[dict(over=c['max_days'],minimum=0,maximum=0) for c in columns if c['max_days'] is not None]
  return result
 if not net:
  result['collection_basis']='no_net_debit'
 elif not credits and not row['unknown']:
  result['collection_basis']='dated'
 elif not credits and row['other_undated']==row.get('maintenance_paise',0) and row['opening_range_index'] is not None:
  result['collection_basis']='fy_opening_in_range'
 else:
  result['collection_basis']='bounded'
 for c in columns:
  limit=c['max_days']
  if limit is None:continue
  old=sum(b['remaining'] for b in row['bills'] if b['days'] is not None and b['days']>limit)
  uncertain=row['unknown']-row.get('maintenance_paise',0)
  if (row['opening_min_days'] or 0)>limit:
   old+=row['opening_debit_remaining']
   uncertain-=row['opening_debit_remaining']
  low=max(0,old-credits)
  high=min(net,old+uncertain)
  if not 0<=low<=high<=net:raise ConnectorError('Ageing bounds disagree with control.')
  result['old_debt_bounds'].append(dict(over=limit,minimum=low,maximum=high))
 return result


def project(evidence,result,columns,start):
 values=[0]*len(columns);outside=0;dated=0;bills=[]
 for b in result['bills']:
  b=dict(b);index=None
  if b['days'] is not None:
   dated+=b['remaining']
   for i,r in enumerate(columns):
    if r['min_days']<=b['days'] and (r['max_days'] is None or b['days']<=r['max_days']):index=i;break
   if index is None:outside+=b['remaining']
   else:values[index]+=b['remaining']
  b['range_index']=index;bills.append(b)
 projection = opening_projection(evidence,result,columns)
 opening_index = projection['opening_range_index']
 if opening_index is not None:
  values[opening_index] += projection['opening_debit_remaining']
  for bill in bills:
   if bill['id']=='opening' and bill['bill_date'] is None:
    bill['range_index']=opening_index
 reconstructed=(sum(values)+outside+projection['opening_separate']
                +projection['other_undated']-result['unapplied_credit'])
 if reconstructed!=result['outstanding']:raise ConnectorError('Ageing column conservation failed.')
 baseline,status=opening(evidence,start)
 return dict(**projection,range_amounts=values,supported_range_amounts=values if result['status']=='supported' else None,outside_ranges=outside,dated_remaining=dated,
  opening_balance=baseline,opening_status=status,opening_date=start,total_outstanding=result['control'],reconstructed_outstanding=reconstructed,
  review_difference=result['difference'],column_reconciled=result['difference']==0 if result['difference'] is not None else None,bills=bills)

def day_limits(value):
 if isinstance(value,str):
  if len(value)>512:raise ConnectorError('Enter at most 12 day limits.')
  parts=value.split(',')
  if any(not p.strip().isdigit() for p in parts):raise ConnectorError('Enter whole day limits separated by commas, such as 60,150.')
  value=[int(p.strip()) for p in parts]
 if not isinstance(value,list) or not 1<=len(value)<=MAX_RANGES or any(type(v) is not int or not 0<=v<=100000 or i and v<=value[i-1] for i,v in enumerate(value)):raise ConnectorError('Use 1–12 strictly increasing whole day limits, such as 60,150.')
 return list(value)

def capped_limits(value,cut,baseline):
 dt=day(cut)
 first=max(day(baseline),dt.replace(year=dt.year-int(dt.month<4),month=4,day=1))
 if first>dt:raise ConnectorError('Invalid ageing baseline.')
 return list(dict.fromkeys(min(n,(dt-first).days+1) for n in day_limits(value)))

def from_limits(value):
 limits=day_limits(value)
 selected = [dict(label=str(0 if i==0 else limits[i-1]+1)+'–'+str(v)+' days',min_days=0 if i==0 else limits[i-1]+1,max_days=v) for i,v in enumerate(limits)]
 if limits[-1] < 100000:
  selected.append(dict(label=f'Over {limits[-1]} days', min_days=limits[-1]+1, max_days=None))
 return selected

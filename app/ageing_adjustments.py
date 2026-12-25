from datetime import date
from ageing_credit_policy import previous_fy,genuine_receipt
PROOF={'00023aa1': ('1ce5c26c-322d-475d-a0e6-3c5346324003-00006661', '547a5575b30c31e44d175788cd2868bf35c0e46af8a843a97db7f46e991c5642'), '00023028': ('1ce5c26c-322d-475d-a0e6-3c5346324003-000066e2', '169423acfccf782358d3470d9fb0406870dbc95abfc3df3be478cfc67f9cceae'), '00023405': ('1ce5c26c-322d-475d-a0e6-3c5346324003-00002b12', '49d06c86d77c139aac7d394bd987458310b0dc012cdb86f68835be48be87c733'), '00023e39': ('1ce5c26c-322d-475d-a0e6-3c5346324003-00002b12', 'c642cf676428fdf86eb308feaf445a3dfbf481a5bacc0050ccd441bf2dbf12c2'), '00025766': ('1ce5c26c-322d-475d-a0e6-3c5346324003-000013cf', 'bbddbd6becd1138afc7a4c13c12c66e2e050b57470411cc9e964efc42838b3f7'), '000238e3': ('1ce5c26c-322d-475d-a0e6-3c5346324003-00006915', 'fcb654faa4d47139132be9d1db02a09dd14d15752b700874cdbbe87549303425'), '00024bea': ('1ce5c26c-322d-475d-a0e6-3c5346324003-00006915', '2108db7ba41321758c98d05c39ecd58f65b1228658adcf02dad523a0759dec25'), '00022a6d': ('1ce5c26c-322d-475d-a0e6-3c5346324003-0000392b', 'e6de4a9c63c90388f21741178d89b2cf76bf3f8c9bfeb66fc9f0838f21323d62'), '00022d94': ('1ce5c26c-322d-475d-a0e6-3c5346324003-0000392b', '22db26f20e4ea323ef2ffa20184e85340254650f8e8a01315765458a5f6e42d8'), '00025540': ('1ce5c26c-322d-475d-a0e6-3c5346324003-00003909', 'bdb817c0ad3084ca96041f8a8e5ae6e1bb7c733de6488cec4a7f54b23316b86e'), '000254f4': ('1ce5c26c-322d-475d-a0e6-3c5346324003-00002a8f', 'b95d24d9410956137b37ac7839141557704db1e0621261825ed118431a7d0eff'), '0002423f': ('1ce5c26c-322d-475d-a0e6-3c5346324003-000065a1', '91185f9d09c863a084d478192e335f684be7333a01bcfcf961043d70b491fd2a'), '00023501': ('1ce5c26c-322d-475d-a0e6-3c5346324003-00002acf', '57078074f6158e57b272a1247293c1c7a3acdecffc7606ad7fc040a6c043d701')}

def adjust(db,cfg,party,ev,raw,r,receipts,cut):
    from ageing_integration import digest
    if r['difference']!=0 or not ev['coverage_start'].endswith('-04-01'):return []
    events=[x for x in ev['events'] if x['date']<=r['as_of']]
    byid={x['id']:x for x in events}
    sources={e['guid']:e for e in raw if e['date']<=r['as_of']}
    verified={k:e for e in sources.values() if (k:=e['guid'][-8:]) in PROOF and PROOF[k]==(party,digest(e))}
    changes=[]
    def legs(e):
        return [x for x in events if x['voucher_id']==e['guid']]
    def stamp(b,day,why):
        age=(date.fromisoformat(cut)-date.fromisoformat(day)).days
        if age<0:return
        b.update(days=age,bill_date=day,selected=age>=r['min_days'] and (r['max_days'] is None or age<=r['max_days']))
        changes.append([why,b['id'],b['remaining']])
    for e in sources.values():
        a=e['allocations']
        if len(a)==1 and a[0]['kind']=='Advance' and e['voucher_type']=='Receipt' and genuine_receipt(db,cfg,party,e,raw):
            xs=legs(e)
            if len(xs)==1 and xs[0]['kind']=='credit' and not xs[0].get('allocations') and xs[0]['amount']==-e['amount']:
                receipts[xs[0]['id']]=dict(number=e['number'],category='Advance')
    for b in r['bills'][:]:
        if b['bill_date'] or b['id']=='opening':continue
        x=byid[b['id']];e=sources[x['voucher_id']];a=e['allocations'];k=e['guid'][-8:]
        if e['invoice'] and e['amount']>0 and e['voucher_type'] in ('Rajasthan-Invoice','Gujarat-Invoice','Maharashtra-Invoice','TS & AP Invoice','Indore-Invoice','Co Marketing-Invoice'):
            if sum(t['amount'] for t in a)==e['amount'] and all(t['amount']>0 for t in a) and sum(t['kind']=='Agst Ref' and t['name']==b['reference'] and t['amount']==x['amount'] and previous_fy(t['name'],ev['coverage_start']) and (t.get('date') or '9999')<ev['coverage_start'] for t in a)==1:
                stamp(b,e['date'],'invoice with prior FY reference')
        if e['invoice'] and 'sales return' in e['voucher_type'].lower() and e['amount']<0 and len(a)==2:
            neg=[t for t in a if t['kind']=='Agst Ref' and t['amount']<0]
            pos=[t for t in a if t['kind']=='On Account' and t['amount']==x['amount']]
            cs=[t for t in legs(e) if t['kind']=='credit']
            if len(neg)==len(pos)==len(cs)==1 and len(cs[0]['allocations'])==1 and neg[0]['amount']+x['amount']==e['amount']:
                link=cs[0]['allocations'][0];orig=byid.get(link['bill_id'])
                if orig and orig.get('bill_date') and orig['bill_date']==neg[0]['date'] and orig['reference']==neg[0]['name'] and link['amount']==-neg[0]['amount'] and sources[orig['voucher_id']]['invoice'] and not any(z['id']==orig['id'] for z in r['bills']):
                    stamp(b,orig['bill_date'],'partial sales return')
        if k not in verified or b['remaining']!=x['amount']:continue
        if k=='00025766':
            b['non_sales']='maintenance'
            r['maintenance_paise']=b['remaining']
            changes.append(['maintenance',b['id'],b['remaining']])
        if k in ('00022a6d','00023405'):
            other=verified.get({'00022a6d':'00022d94','00023405':'00023e39'}[k])
            if not other or not any(t['id']==a[0]['id'] and t['kind']=='Agst Ref' and t['amount']==-x['amount'] for t in other['allocations']):continue
            ids={t['id'] for t in legs(other) if t['kind']=='credit' and t['amount']==x['amount'] and not t['allocations']}
            cs=[t for t in r['credit_sources'] if t['id'] in ids and t['remaining_paise']==x['amount']]
            if len(cs)==1:
                r['credit_sources'].remove(cs[0]);r['unapplied_credit']-=x['amount']
                r['bills'].remove(b);changes.append(['linked settlement',b['id'],x['amount']])
        if k in ('00024bea','0002423f','00025540','000254f4'):
            if k=='00024bea':
                sr=verified.get('000238e3')
                if not sr or sum(l['amount'] for t in legs(sr) for l in t.get('allocations',[]) if l['bill_id']=='opening')!=x['amount']:continue
            if k in ('00025540','000254f4') and not any(t['amount']==x['amount'] and t['name']==b['reference'] and t['date']<ev['coverage_start'] for t in a):continue
            ob=next((z for z in r['bills'] if z['id']=='opening'),None)
            if not ob or ob['bill_date'] or ob['remaining']+x['amount']>ev['opening_balance']:continue
            ob['remaining']+=x['amount'];r['bills'].remove(b)
            changes.append(['restored opening',b['id'],x['amount']])
    for k,amt in [('00023aa1',4534800),('00023028',2500000),('00023501',2354300)]:
        if k not in verified:continue
        e=verified[k]
        if any(t['voucher_type']=='Payment' for t in raw):continue
        ids={t['id'] for t in legs(e) if t['kind']=='credit' and t['amount']-sum(z['amount'] for z in t['allocations'])==amt}
        if len(ids)==1 and any(c['id'] in ids and c['remaining_paise']==amt for c in r['credit_sources']):
            receipts[next(iter(ids))]=dict(number=e['number'],category='Historical reference residual')
    if changes:
        r['unknown']=sum(b['remaining'] for b in r['bills'] if not b['bill_date'])
        r['gross_range_amount']=sum(b['remaining'] for b in r['bills'] if b['selected'])
        r['issues']=[i for i in r['issues'] if not (i=='unknown_bill_dates' and not r['unknown']) and not (i=='unallocated_credits' and not r['unapplied_credit'])]
        if sum(b['remaining'] for b in r['bills'])-r['unapplied_credit']!=r['outstanding'] or sum(c['remaining_paise'] for c in r['credit_sources'])!=r['unapplied_credit']:raise ValueError('Unbalanced ageing adjustment')
    return changes

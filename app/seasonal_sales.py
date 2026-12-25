"""Company-local HQ packet targets and saved inventory dashboard.

CN-derived rules: exact name/unit/packing mappings; supply + IPT in - IPT out
- returns. No CN schemes, receipts, bill ageing or Tally writes here.
"""
from compact_storage import pack
import saved_inventory
import hashlib
import json
import re
import threading
import time
from decimal import Decimal
from tally_errors import ConnectorError
from tally_access import Access
import seasonal_tally as stock
import seasonal_setup as setup

SCHEMA='''
CREATE TABLE IF NOT EXISTS season_product_state(company TEXT NOT NULL,product INTEGER NOT NULL,archived INTEGER NOT NULL,revision INTEGER NOT NULL,PRIMARY KEY(company,product));
CREATE TABLE IF NOT EXISTS season_mapping_versions(company TEXT NOT NULL,item TEXT NOT NULL,unit TEXT NOT NULL,revision INTEGER NOT NULL,PRIMARY KEY(company,item,unit));
CREATE TABLE IF NOT EXISTS season_mapping_history(id INTEGER PRIMARY KEY,company TEXT NOT NULL,item TEXT NOT NULL,unit TEXT NOT NULL,revision INTEGER NOT NULL,before_product INTEGER,after_product INTEGER,detail TEXT NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS season_product_history(id INTEGER PRIMARY KEY,company TEXT NOT NULL,product INTEGER NOT NULL,detail TEXT NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS season_failures(run INTEGER PRIMARY KEY,company TEXT NOT NULL,root TEXT NOT NULL,detail TEXT NOT NULL,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS season_products(id INTEGER PRIMARY KEY,company TEXT NOT NULL,name TEXT NOT NULL,crop TEXT NOT NULL,packing TEXT NOT NULL,UNIQUE(company,name,packing));
CREATE TABLE IF NOT EXISTS season_mappings(company TEXT NOT NULL,item TEXT NOT NULL,unit TEXT NOT NULL,product INTEGER NOT NULL,mode TEXT NOT NULL,factor TEXT NOT NULL,revision INTEGER NOT NULL,PRIMARY KEY(company,item,unit));
CREATE TABLE IF NOT EXISTS season_targets(company TEXT NOT NULL,start TEXT NOT NULL,end TEXT NOT NULL,hq TEXT NOT NULL,product INTEGER NOT NULL,packets TEXT NOT NULL,revision INTEGER NOT NULL,PRIMARY KEY(company,start,end,hq,product));
CREATE TABLE IF NOT EXISTS season_sources(id INTEGER PRIMARY KEY,company TEXT NOT NULL,root TEXT NOT NULL,start TEXT NOT NULL,end TEXT NOT NULL,saved TEXT NOT NULL,actor INTEGER NOT NULL,payload TEXT NOT NULL,digest TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS season_source_lookup ON season_sources(company,root,start,end,id);
CREATE TABLE IF NOT EXISTS season_reviews(company TEXT NOT NULL,voucher TEXT NOT NULL,fingerprint TEXT NOT NULL,decision TEXT NOT NULL,reason TEXT NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL,PRIMARY KEY(company,voucher,fingerprint));
'''

def key(s):return ' '.join(s.casefold().split())
def text(value,label,limit=150,required=True):
    if not isinstance(value,str) or required and not value.strip() or len(value)>limit:raise ConnectorError('Enter '+label+'.')
    return value.strip()
def integer(v,label):
    if type(v) is not int or v<0:raise ConnectorError('Invalid '+label+'.')
    return v
def stamp():
    from tally_connector import now
    return now()
def authority(db,user):
    r=db.execute('SELECT id,active,role,must_change FROM users WHERE id=?',(user['id'],)).fetchone()
    if not r or not r['active'] or r['must_change'] or r['role']!=user['role']:raise ConnectorError('Sign in again to refresh your authority.')
def context(db,cfg,user):
    people={r['id']:dict(r) for r in db.execute('SELECT id,name,role,manager_id,active FROM users')}
    access=Access(db,cfg,people)
    dealers={r['guid']:dict(r) for r in db.execute('SELECT * FROM tally_ledgers WHERE company=? AND active=1',(cfg.get('verified_guid',''),))}
    visible={k:v for k,v in dealers.items() if access.visible(user,v)}
    # Only leaf branches are selectable HQ target units: no overlapping totals.
    parents={g['parent'] for g in access.groups.values()}
    hqs={access.ids[g['name']]:dict(id=access.ids[g['name']],name=g['name'],path=list(access.paths[g['name']])) for g in access.groups.values() if g['name'] not in parents and g['name'] in access.paths and g['name']!=access.root}
    party_hq={k:access.ids.get(d['parent']) for k,d in dealers.items()}
    # A dealer posted directly under a parent belongs to a separate reporting row.
    # Never roll child HQs into that row or make the parent a new target.
    for gid,d in dealers.items():
        parent=d['parent']
        hid=access.ids.get(parent)
        if not hid or hid in hqs or not d.get('dealer',1):continue
        if parent not in parents and parent!=access.root:continue
        direct='direct:'+hid
        party_hq[gid]=direct
        if gid in visible:
            hqs[direct]=dict(id=direct,name=parent+' (direct dealers)',path=list(access.paths[parent])+['Direct dealers'],direct=True)
    manageable=access.manageable(user)
    out={};by_hq={}
    for party,hid in party_hq.items():by_hq.setdefault(hid,set()).add(party)
    for hid,h in hqs.items():
        all_ids=by_hq.get(hid,set());ids=all_ids&visible.keys()
        if not ids and not (hid in manageable and user['role'] in ('admin','manager')):continue
        out[hid]=dict(h,complete=all_ids<=visible.keys(),can_target=not h.get('direct') and hid in manageable and user['role'] in ('admin','manager'),dealer_count=len(ids))
    return access,dealers,visible,out,party_hq

def latest(db,cfg,start,end):
    from saved_inventory import source
    return source(db,cfg,start,end)

def conversion(mapping,product,qty):
    q=abs(stock.number(str(qty)));mode=mapping['mode'];weight=stock.number(product['packing'],True)
    result=q if mode=='packet' else q/weight if mode=='kg' else q/(weight*1000) if mode=='g' else q*stock.number(mapping['factor'],True)
    return stock.number(str(result))

def mapping_values(item,unit,product,mode,factor):
    if setup.bulk_seed(item,unit):raise ConnectorError('Bulk kg stock is excluded from seasonal packets.')
    if setup.single_bag(item,unit) and (mode!='factor' or stock.number(factor,True)!=1):
        raise ConnectorError('One labelled bag must equal one packet.')
    if key(item) in setup.HELD:raise ConnectorError(setup.HELD[key(item)])
    pack=setup.confirmed_pack(item,unit)
    if pack:
        name,crop,size=pack
        if not setup.pack_match(product,pack):
            raise ConnectorError('Check confirmed product, category and packet weight: '+name+' / '+crop+' / '+size+' kg.')
    found=setup.weights(item)
    if len(found)>1:raise ConnectorError('Multiple printed packet weights need unambiguous product identity.')
    if found and next(iter(found))!=Decimal(product['packing']):raise ConnectorError('Printed packet weight conflicts with the selected product.')
    if mode not in ('packet','kg','g','factor'):raise ConnectorError('Choose the source unit conversion.')
    required=setup.source_mode(unit)
    if required=='factor' and mode!='factor':raise ConnectorError('Confirm packets per source unit; no bag conversion is assumed.')
    if required!='factor' and mode!=required:raise ConnectorError('Source unit requires the '+required+' conversion; do not treat weight as packets.')
    return str(stock.number(factor,True)) if mode=='factor' else '1'

def product_dependencies(db,company,pid):
    return dict(mappings=db.execute('SELECT count(*) FROM season_mappings WHERE company=? AND product=?',(company,pid)).fetchone()[0],
        targets=db.execute('SELECT count(*) FROM season_targets WHERE company=? AND product=?',(company,pid)).fetchone()[0],
        mapping_history=db.execute('SELECT count(*) FROM season_mapping_history WHERE company=? AND (before_product=? OR after_product=?)',(company,pid,pid)).fetchone()[0],
        product_history=db.execute('SELECT count(*) FROM season_product_history WHERE company=? AND product=?',(company,pid)).fetchone()[0],
        audit_history=sum(1 for r in db.execute("SELECT detail FROM audit WHERE action LIKE 'season_%' AND action!='season_product'") if audit_product(r['detail'],company,pid)))

def audit_product(raw,company,pid):
    try:d=json.loads(raw)
    except (ValueError,TypeError):return True # Unknown history blocks deletion conservatively.
    if d.get('company')!=company:return False
    return d.get('product')==pid or any(m.get('product')==pid for m in d.get('mappings',[]) if isinstance(m,dict))

def mapping_revision(db,company,item,unit,old=None):
    row=db.execute('SELECT revision FROM season_mapping_versions WHERE company=? AND item=? AND unit=?',(company,item,unit)).fetchone()
    return max(row['revision'] if row else 0,old['revision'] if old else 0)

def record_mapping(db,company,item,unit,revision,before,after,user):
    db.execute('INSERT OR REPLACE INTO season_mapping_versions VALUES(?,?,?,?)',(company,item,unit,revision))
    db.execute('INSERT INTO season_mapping_history(company,item,unit,revision,before_product,after_product,detail,actor,at) VALUES(?,?,?,?,?,?,?,?,?)',
        (company,item,unit,revision,before['product'] if before else None,after['product'] if after else None,json.dumps(dict(before=dict(before) if before else None,after=after)),user['id'],stamp()))


def promotion_credit(v,dealers,parties):
    if v['family']!='journal' or v['items'] or len(parties)!=1:return False
    memo=v['narration'].strip()
    if not re.match(r'^CN\s+GIVEN\s+TO\s+DEALER\b',memo,re.I):return False
    if re.search(r'\b(IPT|STOCK|MATERIAL|SENT|RECEIVED|TRANSFER|INTER[ -]?PARTY)\b',memo,re.I):return False
    party=dealers[next(iter(parties))]['name']
    lines=[l for l in v['ledgers'] if Decimal(l['amount'])]
    return (len(lines)==2 and any(l['name']==party and Decimal(l['amount'])<0 for l in lines)
            and any(l['name'].strip().lower()=='sales promotion exp' and Decimal(l['amount'])>0 for l in lines)
            and sum(Decimal(l['amount']) for l in lines)==0)

def transfer_text(v):
    return bool(re.search(r'\bIPT\b|INTER[ -]?PARTY|(?:RECEIVED|GIVEN|SENT|DISPATCHED)\s+(?:FROM|TO)',v['narration'],re.I))

def invoiced_transfer(v,dealers,by_name,parties):
    # A narration can name a different dealer. Only the posted dealer counts.
    if len(parties)!=1 or v['family'] not in ('sale','credit'):return None
    dealer=next(iter(parties))
    name=dealers[dealer]['name']
    if v['party'] and v['party']!=name:return None
    if len(dealers)!=len(by_name) and sum(d['name']==name for d in dealers.values())!=1:return None
    dealer_amount=Decimal(0)
    sales=[]
    for line in v['ledgers']:
        amount=Decimal(line['amount'])
        if not amount:continue
        if line['name']==name:dealer_amount+=amount
        elif re.search(r'-\s*sales\s*$',line['name'],re.I):sales.append(amount)
        else:return None
    direction=1 if v['family']=='sale' else -1
    if (dealer_amount*direction<=0 or not sales or any(n*direction>=0 for n in sales)
        or dealer_amount+sum(sales)!=0):return None
    return dealer,('sale' if direction==1 else 'return')


def classify(v,dealers,review=None,by_name=None):
    """Return one or two dealer legs, each with one product quantity set."""
    if by_name is None:by_name={d['name']:k for k,d in dealers.items()}
    parties={by_name[l['name']] for l in v['ledgers'] if l['name'] in by_name}
    party=by_name.get(v['party']);parties|={party} if party else set()
    if any(v[f] for f in ('cancelled','optional','postdated','deleted')):return [],None,parties
    if not parties:return [],None,set()
    marker=transfer_text(v)
    if review and review['decision']=='exclude':return [],None,parties
    if not v['items']:
        if not review and (v['family']=='credit' or promotion_credit(v,dealers,parties)):return [],None,parties
        return [],('IPT has no itemised quantity; source detail is needed.' if marker else 'Sale has no itemised quantity; source detail is needed.' if v['family']=='sale' else None),parties
    if not review and marker:
        posted=invoiced_transfer(v,dealers,by_name,parties)
        if posted:return [posted],None,parties
    if not review and marker and len(by_name)==len(dealers) and re.search(r'\bIPT\b|INTER[ -]?PARTY',v['narration'],re.I) and len(parties)==2:
        # Require a two-sided transfer, no third-party ledger, explicit transfer text
        # and matching item quantities. Ambiguous entries still require review.
        legs=[l for l in v['ledgers'] if Decimal(l['amount'])!=0]
        if len(legs)==2 and all(by_name.get(l['name']) in parties for l in legs) and len({l['name'] for l in legs})==2 and sum(Decimal(l['amount']) for l in legs)==0:
            from collections import Counter
            def side(sign):
                return Counter((key(i['name']),key(i['unit']),abs(Decimal(str(i['qty'])))) for i in v['items'] if Decimal(str(i['qty']))*sign>0)
            if side(1) and side(1)==side(-1) and not re.search(r'cancel|revers|\bnot\b|\bno\b|non[ -]?(?:ipt|inter)|refund',v['narration'],re.I):
                review={'decision':'ipt'}
    if review and review['decision']=='ipt':
        sums={k:sum(Decimal(l['amount']) for l in v['ledgers'] if by_name.get(l['name'])==k) for k in parties}
        positive=[k for k,n in sums.items() if n>0];negative=[k for k,n in sums.items() if n<0]
        if len(parties)!=2 or len(positive)!=1 or len(negative)!=1 or sum(sums.values())!=0:return [],'IPT needs exactly two equal and opposite dealer ledger legs.',parties
        # CN convention: receiving dealer debit -> IPT in; giving dealer credit -> IPT out.
        return [(positive[0],'ipt_in'),(negative[0],'ipt_out')],None,parties
    decision=review['decision'] if review else None
    if marker and not review:return [],'Confirm IPT classification from the ledger evidence.',parties
    if decision in ('sale','return'):
        if len(parties)!=1:return [],'Sales/return attribution needs exactly one dealer.',parties
        return [(next(iter(parties)),decision)],None,parties
    if len(parties)==1 and party and v['family'] in ('sale','credit') and not marker:
        debit=sum(Decimal(l['amount']) for l in v['ledgers'] if by_name.get(l['name'])==party)
        if (v['family']=='sale' and debit<=0) or (v['family']=='credit' and debit>=0):return [],'Dealer debit/credit direction needs stock classification review.',parties
        return [(party,'sale' if v['family']=='sale' else 'return')],None,parties
    return [],'Review itemised journal/debit note or ambiguous dealer attribution.',parties

def calculate(db,cfg,user,start,end,diagnostic_filter="",*,preview_packets=None):
    authority(db,user);_,dealers,visible,hqs,party_hq=context(db,cfg,user);company=cfg.get('verified_guid','')
    products={r['id']:dict(r) for r in db.execute('SELECT p.*,COALESCE(s.archived,0) archived,COALESCE(s.revision,0) product_revision FROM season_products p LEFT JOIN season_product_state s ON s.company=p.company AND s.product=p.id WHERE p.company=?',(company,))}
    if user['role']=='admin':
        for pid,p in products.items():p['dependencies']=product_dependencies(db,company,pid)
    mappings={(r['item'],r['unit']):dict(r) for r in db.execute('SELECT * FROM season_mappings WHERE company=?',(company,))}
    if preview_packets is not None:
        if user['role']!='admin':raise ConnectorError('Admin packet preview only.')
        synthetic=-1
        for candidate in preview_packets:
            if not candidate['ready'] or not (candidate['mode']=='packet' or candidate.get('single_bag')):continue
            identity=(key(candidate['item']),key(candidate['unit']))
            if identity in mappings:continue
            pid=candidate['product']
            if not pid:
                pid=synthetic
                synthetic-=1
                products[pid]=dict(id=pid,name=candidate['name'] if setup.confirmed_pack(candidate['item'],candidate['unit']) else candidate['item'],packing=candidate['packing'],crop=candidate['crop'],archived=0)
            if pid not in products or products[pid]['archived']:continue
            mappings[identity]=dict(product=pid,revision=0,mode=candidate['mode'],factor='1',item=identity[0],unit=identity[1])
    # Owner wants direct packet counts while the weight of this exact item is unknown.
    # A reserved display-only product never changes saved product IDs or targets.
    packet_only_id=-64039
    packet_only_label='hy.okra 64d39 dv'
    targets=[dict(r) for r in db.execute('SELECT * FROM season_targets WHERE company=? AND start=? AND end=?',(company,start,end))]
    source=latest(db,cfg,start,end);payload=json.loads(source['payload']) if source else {};vouchers=payload.get('vouchers',{})
    reviews={(r['voucher'],r['fingerprint']):dict(r) for r in db.execute('SELECT * FROM season_reviews WHERE company=?',(company,))}
    mapping_versions={(r['item'],r['unit']):r['revision'] for r in db.execute('SELECT * FROM season_mapping_versions WHERE company=?',(company,))}
    diagnostics=[];diagnostic_count=0;diagnostic_summary={}
    def trace(v,reason,parties,items=None,packets=None):
        nonlocal diagnostic_count
        if user['role']!='admin':return
        for line,item in enumerate(v['items'] if items is None else items):
            haystack=' '.join([item['name'],item['unit'],v['number'],v['guid'],reason,*[dealers[p]['name']+' '+hqs.get(party_hq.get(p),{}).get('name','Unallocated') for p in parties]])
            if key(diagnostic_filter) not in key(haystack):continue
            diagnostic_count+=1;diagnostic_summary[reason]=diagnostic_summary.get(reason,0)+1
            if len(diagnostics)>=500:continue
            m=mappings.get((key(item['name']),key(item['unit'])))
            diagnostics.append(dict(voucher=v['guid'],date=v['date'],number=v['number'],item=item['name'],unit=item['unit'],qty=item['qty'],actual=item.get('actual'),printed=item['printed'],product=m['product'] if m else None,mode=m['mode'] if m else None,factor=m['factor'] if m else None,packets=str(packets) if packets is not None else None,reason=reason,dealers=[dict(name=dealers[p]['name'],hq=party_hq.get(p),hq_name=hqs.get(party_hq.get(p),{}).get('name','Unallocated')) for p in sorted(parties)]))
    issue_counts = {}
    stats={};issues=[];unmapped={};affected=set();catalog=set();unallocated=set();review_reasons={}
    def issue(v,message,parties):
        authorised=parties&visible.keys()
        if not authorised:return
        for p in authorised:
            if party_hq[p] in hqs:
                affected.add(party_hq[p]);review_reasons.setdefault(party_hq[p],set()).add(message)
        # Never disclose the other dealer's ledger/name/item evidence to partial viewers.
        can_review=user['role'] in ('admin','accounts')
        issue_counts[message] = issue_counts.get(message,0) + 1
        # Keep classification decisions visible even when thousands of unmapped lines come first.
        if len(issues)>=200:
            if message.startswith('Map product'):return
            replace=next((i for i in range(len(issues)-1,-1,-1) if issues[i]['message'].startswith('Map product')),None)
            if replace is None:return
            issues.pop(replace)
        issues.append(dict(voucher=v['guid'] if can_review else '',fingerprint=v['fingerprint'] if can_review else '',date=v['date'],number=v['number'] if can_review else '',message=message,
            ledgers=v['ledgers'] if can_review else [],items=v['items'] if can_review else [],narration=v['narration'] if can_review else '',can_review=can_review))
    by_name={d['name']:k for k,d in dealers.items()}
    packet_only_lines=0
    packet_only_mappings={}

    excluded_bulk={}
    transfer_checks={}
    from collections import Counter
    skipped_weight=Counter()
    july_pack=[]
    transfer_counts=Counter()
    for v in vouchers.values():
        if v['items'] and not any(v[f] for f in ('deleted','cancelled','optional','postdated')):
            keep=[]
            for item in v['items']:
                if user['role']=='admin' and v['date']=='2026-07-27' and key(item['name'])=='okra kalyani -2121 100gm':
                    july_pack.append(dict(party=v.get('party'),number=v['number'],date=v['date'],qty=item['qty'],unit=item['unit'],family=v['family']))
                if (key(item['name'])==packet_only_label and setup.source_mode(item['unit'])=='packet'):
                    identity=(key(item['name']),key(item['unit']))
                    # Honour an existing real mapping, if any, rather than double count it.
                    if identity not in mappings:
                        products.setdefault(packet_only_id,dict(id=packet_only_id,name='Hy. Okra 64D39 DV (weight pending)',packing='',crop='Okra',archived=0,packet_only=True))
                        packet_only_mappings[identity]=dict(product=packet_only_id,mode='packet',factor='1',revision=0)
                    keep.append(item)
                    continue
                if key(item['name']) in setup.HELD:
                    if user['role']=='admin':
                        skipped_weight[item['name']]+=1
                        trace(v,'Skipped by owner pending packet weight',set(),[item])
                    continue
                if not setup.bulk_seed(item['name'],item['unit']):
                    keep.append(item)
                    continue
                if user['role']=='admin':
                    identity=(key(item['name']),key(item['unit']))
                    rec=excluded_bulk.setdefault(identity,dict(item=item['name'],unit=item['unit'],lines=0))
                    rec['lines']+=1
                    trace(v,'Excluded bulk seed billed by weight',set(),[item])
            if not keep:continue
            if len(keep)!=len(v['items']):v=dict(v,items=keep)
        review=reviews.get((v['guid'],v['fingerprint']));legs,error,parties=classify(v,dealers,review,by_name)
        if user['role']=='admin' and transfer_text(v) and parties and not any(v[f] for f in ('cancelled','optional','postdated','deleted')):
            outcome=('manual' if review else 'review' if error else 'money_only_credit' if not v['items'] and (v['family']=='credit' or promotion_credit(v,dealers,parties)) else 'two_dealer_ipt' if len(legs)==2 else legs[0][1] if legs else 'excluded')
            transfer_counts[outcome]+=1
            if len(transfer_checks)<500:
                transfer_checks[v['guid']]=dict(number=v['number'],date=v['date'],family=v['family'],outcome=outcome,party=v['party'],reason=error)
        if error:issue(v,error,parties);trace(v,error,parties);continue
        if not any(p in visible for p,_ in legs):
            trace(v,'Excluded: cancelled / optional / postdated / deleted' if any(v[f] for f in ('cancelled','optional','postdated','deleted')) else 'Excluded by saved classification' if review and review['decision']=='exclude' else 'No current dealer attribution',parties)
            continue
        items=v['items']
        signs={stock.number(i['qty']).compare(0) for i in items if stock.number(i['qty'])!=0}
        if len(signs)>1:
            if {k for _,k in legs}!={'ipt_in','ipt_out'}:
                issue(v,'Mixed stock quantity directions need corrected itemised source evidence.',parties);trace(v,'Mixed stock quantity directions need corrected itemised source evidence.',parties);continue
            from collections import Counter
            identity=lambda i:(key(i['name']),key(i['unit']),str(abs(stock.number(i['qty']))),str(abs(stock.number(i['actual']))) if i.get('actual') is not None else 'unknown')
            incoming=Counter(identity(i) for i in items if stock.number(i['qty'])>0)
            outgoing=Counter(identity(i) for i in items if stock.number(i['qty'])<0)
            if incoming!=outgoing:
                issue(v,'IPT stock sides do not match item, unit and quantity.',parties);trace(v,'IPT stock sides do not match item, unit and quantity.',parties);continue
            items=[i for i in items if stock.number(i['qty'])>0]
        for item in items:
            identity=(key(item['name']),key(item['unit']));mapping=mappings.get(identity) or packet_only_mappings.get(identity);product=products.get(mapping['product']) if mapping else None
            try:
                if not product:raise ConnectorError('Map product and source unit before calculating packets.')
                # Billed quantity is the sales basis; actual-only stock lines need review.
                printed=item['printed'].strip()
                if printed and (not re.fullmatch(r'[-+]?[0-9,]+(?:\.[0-9]+)?\s+[^0-9=]+',printed) or key(re.sub(r'^[-+]?[0-9,]+(?:\.[0-9]+)?\s+','',printed))!=key(item['unit'])):
                    raise ConnectorError('Compound or inconsistent printed stock unit needs review.')
                qty=stock.number(item['qty'])
                if qty==0 and item.get('actual') is None:raise ConnectorError('Actual quantity is unavailable on a zero-billed stock line; review before accepting zero.')
                if qty==0 and stock.number(item['actual'])!=0:raise ConnectorError('Actual quantity exists without billed quantity; confirm itemised source treatment.')
                if product.get('packet_only'):
                    packets=abs(qty)
                else:
                    mapping_values(item['name'],item['unit'],product,mapping['mode'],mapping['factor'])
                    packets=conversion(mapping,product,qty)
            except ConnectorError as e:
                issue(v,str(e),parties);trace(v,str(e),parties,[item])
                if user['role'] in ('admin','accounts'):
                    unmapped[identity]=dict(mapped_name=product['name'] if product else None,mapped_kg=product['packing'] if product else None,mapped_crop=product['crop'] if product else None,lines=1+unmapped.get(identity,{}).get('lines',0),item=item['name'],unit=item['unit'],printed=item['printed'],product_id=product['id'] if product else None,revision=max(mapping_versions.get(identity,0),mapping['revision'] if mapping else 0))
                continue
            if product.get('packet_only') and user['role']=='admin':packet_only_lines+=1
            trace(v,'Included' if all(party_hq.get(p) in hqs for p,_ in legs) else 'No verified reporting group for dealer',parties,[item],packets)
            for party,kind in legs:
                if party not in visible:continue
                hid=party_hq.get(party)
                if hid not in hqs:unallocated.add(party);continue
                pid=product['id'];catalog.add(pid);k=(hid,pid)
                row=stats.setdefault(k,dict(hq=hid,product=pid,supply=Decimal(0),returns=Decimal(0),ipt_in=Decimal(0),ipt_out=Decimal(0),dealers={}))
                field={'sale':'supply','return':'returns','ipt_in':'ipt_in','ipt_out':'ipt_out'}[kind];row[field]+=packets
                d=row['dealers'].setdefault(party,dict(guid=party,name=visible[party]['name'],supply=Decimal(0),returns=Decimal(0),ipt_in=Decimal(0),ipt_out=Decimal(0)));d[field]+=packets
    for target in targets:
        hid=target['hq'];pid=target['product']
        if hid not in hqs:continue
        catalog.add(pid);row=stats.setdefault((hid,pid),dict(hq=hid,product=pid,supply=Decimal(0),returns=Decimal(0),ipt_in=Decimal(0),ipt_out=Decimal(0),dealers={}))
        row.update(target=target['packets'] if hqs[hid]['complete'] else None,revision=target['revision'])
    rows_out=[]
    for (hid,pid),r in sorted(stats.items(),key=lambda kv:(hqs[kv[0][0]]['name'].casefold(),products[kv[0][1]]['name'].casefold())):
        for d in [r,*r['dealers'].values()]:
            d['net']=d['supply']+d['ipt_in']-d['ipt_out']-d['returns']
            for field in ('supply','returns','ipt_in','ipt_out','net'):d[field]=str(d[field])
        r['dealers']=list(r['dealers'].values());r['target']=r.get('target');r['revision']=r.get('revision',0)
        r['status']='not_synced' if not source else 'review' if hid in affected else 'partial_scope' if not hqs[hid]['complete'] else 'ready'
        r['review_reasons']=sorted(review_reasons.get(hid,()))
        target=Decimal(r['target']) if r['target'] is not None else 0
        r['achievement']=str(Decimal(r['net'])*100/target) if target>0 and r['status']=='ready' else None
        r['remaining']=str(max(0,target-Decimal(r['net']))) if r['status']=='ready' and r['target'] is not None else None
        r['product_name']=products[pid]['name'];r['packing_kg']=products[pid]['packing'];r['packet_only']=bool(products[pid].get('packet_only'));rows_out.append(r)
    wide=user['role'] in ('admin','accounts')
    targeted_products={r['product'] for r in rows_out if r['target'] is not None}
    product_list=[p for pid,p in products.items() if not p.get('packet_only') or pid in catalog] if user['role']=='admin' else [p for pid,p in products.items() if pid in targeted_products or (pid in catalog or user['role']=='manager' and any(h['can_target'] for h in hqs.values()) and not p['archived']) and (any(m['product']==pid for m in mappings.values()) or p.get('packet_only') and pid in catalog)]
    target_periods={}
    for t in db.execute('SELECT start,end,hq,product,packets FROM season_targets WHERE company=? ORDER BY start,end,hq,product',(company,)):
        if t['hq'] not in hqs or not hqs[t['hq']]['complete']:continue
        period=target_periods.setdefault((t['start'],t['end'],t['hq']),dict(start=t['start'],end=t['end'],hq=t['hq'],hq_name=hqs[t['hq']]['name'],products=0,packets=Decimal(0)))
        period['products']+=1;period['packets']+=Decimal(t['packets'])
    target_periods=[dict(t,packets=str(t['packets'])) for t in target_periods.values()]
    return dict(packet_only_lines=packet_only_lines,july_pack=july_pack,skipped_weight=dict(skipped_weight),direct_groups=[dict(name=h['name'],dealers=h['dealer_count']) for h in hqs.values() if h.get('direct')] if user['role']=='admin' else [],transfer_counts=dict(transfer_counts),transfer_checks=list(transfer_checks.values()),excluded_bulk=list(excluded_bulk.values()),target_periods=target_periods,start=start,end=end,unit='packet',source_id=source['id'] if source else None,saved=source['saved'] if source else None,coverage_from=payload.get('coverage_from',start) if source else None,coverage_to=payload.get('coverage_to',end) if source else None,
        can_read=user['role']=='admin',can_manage=wide,can_create_product=user['role']=='admin',can_map=user['role']=='admin',can_target=user['role'] in ('admin','manager'),
        hqs=list(hqs.values()),products=product_list,rows=rows_out,issue_count=sum(issue_counts.values()),issue_counts=issue_counts,issues=issues[:200],unmapped_count=len(unmapped),unmapped=list(unmapped.values())[:500],unallocated_parties=len(unallocated),
        unallocated_groups=[dict(name=visible[g]['name'],parent=visible[g].get('parent')) for g in sorted(unallocated)] if user['role']=='admin' else [],
        unallocated_names=[visible[g]['name'] for g in sorted(unallocated)] if user['role']=='admin' else [],
        message='Saved inventory evidence. Packet totals need review where flagged; grouping follows current HQ assignments.' if source else 'Sales are unavailable for this timeline: complete matching inventory coverage is missing or the dealer hierarchy changed. Saved targets are retained separately. Choose a saved target timeline below; dates only read saved app data. Admin can refresh the required inventory periods with Advanced period sync.',
        diagnostics=diagnostics,diagnostic_count=diagnostic_count,diagnostic_summary=diagnostic_summary,mapping_versions=[dict(item=i,unit=u,revision=r) for (i,u),r in mapping_versions.items()] if user['role']=='admin' else [],
        mapping_history=[dict(r) for r in db.execute('SELECT * FROM season_mapping_history WHERE company=? ORDER BY id DESC LIMIT 100',(company,))] if user['role']=='admin' else [],
        mappings=list(mappings.values()) if user['role']=='admin' else [],
        setup_suggestions=setup.suggestions(list(unmapped.values())[:500],[p for p in products.values() if not p['archived'] and not p.get('packet_only')],list(mappings.values())) if user['role']=='admin' else [])

def view(connector,user,start,end):
    connector.guard(user)
    with connector.store.db() as db:
        cfg=connector.settings(db)
        if not start and not end:
            from bill_ageing import today
            end=min(cfg.get('to_date') or today().isoformat(),today().isoformat())
            year=int(end[:4])-(end[5:7]<'04')
            start=max(str(year)+'-04-01',cfg.get('from_date') or str(year)+'-04-01')
        stock.timeline(start,end)
        return calculate(db,cfg,user,start,end)

def investigate(connector,user,start,end,search=''):
    connector.guard(user,True)
    if user['role']!='admin':raise ConnectorError('Only Admin investigates company product mappings.')
    stock.timeline(start,end);search=text(search,'search',150,required=False)
    with connector.store.db() as db:
        db.execute('BEGIN');authority(db,user)
        report=calculate(db,connector.settings(db),user,start,end,search)
        return {k:report[k] for k in ('diagnostics','diagnostic_count','diagnostic_summary','source_id','coverage_from','coverage_to','unallocated_parties','issue_count')}


def mutate(connector,user,data):
    connector.guard(user);op=data.get('operation')
    if op=='read':return start_read(connector,user,data)
    if op in ('product','mapping','bulk_setup','unmap','archive_product','restore_product','delete_product') and user['role']!='admin':raise ConnectorError('Only Admin maintains products and mappings.')
    if user['role'] not in ('admin','accounts','manager'):raise ConnectorError('Accounts or State Head authority required.')
    if not connector.lock.acquire(False):raise ConnectorError('Wait for the current Tally operation to finish.')
    try:
        with connector.store.db() as db:
            db.execute('BEGIN IMMEDIATE');authority(db,user);cfg=connector.settings(db);company=cfg.get('verified_guid')
            if not company:raise ConnectorError('Verify the company and sync dealer groups first.')
            reason=text(data.get('reason',''),'a reason',1000,required=False)
            if op=='product':
                if user['role']!='admin':raise ConnectorError('Only Admin maintains products.')
                name=text(data.get('name'),'product name');crop=text(data.get('crop'),'crop');packing=str(stock.number(data.get('packing'),True))
                if db.execute('SELECT 1 FROM season_products WHERE company=? AND lower(name)=lower(?) AND CAST(packing AS REAL)=CAST(? AS REAL)',(company,name,packing)).fetchone():raise ConnectorError('This product and packet weight already exist.')
                pid=db.execute('INSERT INTO season_products(id,company,name,crop,packing) VALUES((SELECT MAX(n)+1 FROM (SELECT COALESCE(MAX(id),0) n FROM season_products UNION ALL SELECT COALESCE(MAX(product),0) n FROM season_product_history)),?,?,?,?)',(company,name,crop,packing)).lastrowid
                detail=dict(product=pid,name=name,crop=crop,packing=packing)
            elif op=='mapping':
                if user['role']!='admin':raise ConnectorError('Only Admin maintains mappings.')
                item=key(text(data.get('item'),'source product'));unit=key(text(data.get('unit'),'source unit',50));pid=integer(data.get('product'),'product')
                product=db.execute('SELECT * FROM season_products WHERE company=? AND id=?',(company,pid)).fetchone()
                if not product:raise ConnectorError('Choose a company product.')
                if db.execute('SELECT 1 FROM season_product_state WHERE company=? AND product=? AND archived=1',(company,pid)).fetchone():raise ConnectorError('Restore the archived product before mapping it.')
                mode=data.get('mode');factor=data.get('factor','1')
                factor=mapping_values(item,unit,product,mode,factor)
                old=db.execute('SELECT * FROM season_mappings WHERE company=? AND item=? AND unit=?',(company,item,unit)).fetchone()
                expected=integer(data.get('revision',0),'mapping revision')
                if expected!=mapping_revision(db,company,item,unit,old):raise ConnectorError('Mapping changed. Refresh before saving.')
                revision=expected+1
                db.execute('INSERT OR REPLACE INTO season_mappings VALUES(?,?,?,?,?,?,?)',(company,item,unit,pid,mode,factor,revision))
                detail=dict(item=item,unit=unit,product=pid,mode=mode,factor=factor,revision=revision)
                record_mapping(db,company,item,unit,revision,old,detail,user)
            elif op=='bulk_setup':
                if user['role']!='admin':raise ConnectorError('Only Admin maintains mappings.')
                a,b=stock.timeline(data.get('start'),data.get('end'))
                report=calculate(db,cfg,user,a,b)
                if not report['source_id'] or data.get('source_id')!=report['source_id']:raise ConnectorError('Saved inventory changed. Refresh product review.')
                entries=data.get('entries')
                if not isinstance(entries,list) or not 1<=len(entries)<=500:raise ConnectorError('Select between 1 and 500 source items.')
                allowed={(key(i['item']),key(i['unit'])) for i in report['setup_suggestions']};seen=set();saved=[]
                for entry in entries:
                    if not isinstance(entry,dict):raise ConnectorError('Invalid product review row.')
                    item=key(text(entry.get('item'),'source product'));unit=key(text(entry.get('unit'),'source unit',50));identity=(item,unit)
                    if identity in seen or identity not in allowed:raise ConnectorError('Source item is already mapped, changed or unavailable. Refresh product review.')
                    seen.add(identity)
                    if integer(entry.get('revision',0),'mapping revision')!=mapping_revision(db,company,item,unit):raise ConnectorError('Mapping changed. Refresh product review.')
                    pid=integer(entry.get('product',0),'product')
                    if pid:
                        product=db.execute('SELECT * FROM season_products WHERE company=? AND id=?',(company,pid)).fetchone()
                        if not product:raise ConnectorError('Choose a company product.')
                    else:
                        name=text(entry.get('name'),'product name');crop=text(entry.get('crop'),'crop');packing=str(stock.number(entry.get('packing'),True))
                        product=next((p for p in db.execute('SELECT * FROM season_products WHERE company=?',(company,)) if key(p['name'])==key(name) and Decimal(p['packing'])==Decimal(packing)),None)
                        if product:pid=product['id']
                        else:
                            pid=db.execute('INSERT INTO season_products(id,company,name,crop,packing) VALUES((SELECT MAX(n)+1 FROM (SELECT COALESCE(MAX(id),0) n FROM season_products UNION ALL SELECT COALESCE(MAX(product),0) n FROM season_product_history)),?,?,?,?)',(company,name,crop,packing)).lastrowid
                            product=dict(packing=packing,name=name,crop=crop)
                    mode=entry.get('mode');factor=mapping_values(item,unit,product,mode,entry.get('factor',''))
                    if setup.source_mode(unit)=='factor' and mode!='factor':raise ConnectorError('Confirm packets per source unit; no bag conversion is assumed.')
                    if db.execute('SELECT 1 FROM season_product_state WHERE company=? AND product=? AND archived=1',(company,pid)).fetchone():raise ConnectorError('Restore the archived product before mapping it.')
                    revision=mapping_revision(db,company,item,unit)+1
                    db.execute('INSERT INTO season_mappings VALUES(?,?,?,?,?,?,?)',(company,item,unit,pid,mode,factor,revision))
                    after=dict(item=item,unit=unit,product=pid,mode=mode,factor=factor,revision=revision)
                    record_mapping(db,company,item,unit,revision,None,after,user)
                    saved.append(after)
                detail=dict(start=a,end=b,source=report['source_id'],count=len(saved),mappings=saved)
            elif op=='unmap':
                item=key(text(data.get('item'),'source product'));unit=key(text(data.get('unit'),'source unit',50))
                old=db.execute('SELECT * FROM season_mappings WHERE company=? AND item=? AND unit=?',(company,item,unit)).fetchone()
                expected=integer(data.get('revision'),'mapping revision')
                if not old or expected!=mapping_revision(db,company,item,unit,old):raise ConnectorError('Mapping changed. Refresh before removing.')
                db.execute('DELETE FROM season_mappings WHERE company=? AND item=? AND unit=?',(company,item,unit))
                record_mapping(db,company,item,unit,expected+1,old,None,user)
                detail=dict(previous=dict(old),item=item,unit=unit,product=old['product'],revision=expected+1)
            elif op in ('archive_product','restore_product','delete_product'):
                pid=integer(data.get('product'),'product')
                product=db.execute('SELECT * FROM season_products WHERE company=? AND id=?',(company,pid)).fetchone()
                if not product:raise ConnectorError('Choose a company product.')
                state=db.execute('SELECT * FROM season_product_state WHERE company=? AND product=?',(company,pid)).fetchone()
                expected=integer(data.get('revision',0),'product revision')
                if expected!=(state['revision'] if state else 0):raise ConnectorError('Product changed. Refresh before saving.')
                deps=product_dependencies(db,company,pid)
                detail=dict(product=pid,previous=dict(product),dependencies=deps,revision=expected+1)
                if op=='delete_product':
                    if any(deps.values()):raise ConnectorError('Product has mappings, targets or history. Archive it to preserve linked records.')
                    db.execute('DELETE FROM season_products WHERE company=? AND id=?',(company,pid))
                    db.execute('DELETE FROM season_product_state WHERE company=? AND product=?',(company,pid))
                else:
                    archived=int(op=='archive_product')
                    db.execute('INSERT OR REPLACE INTO season_product_state VALUES(?,?,?,?)',(company,pid,archived,expected+1))
                    detail['archived']=archived
                db.execute('INSERT INTO season_product_history(company,product,detail,actor,at) VALUES(?,?,?,?,?)',(company,pid,json.dumps(detail),user['id'],stamp()))
            elif op=='target':
                if user['role'] not in ('admin','manager'):raise ConnectorError('State Head or administrator approves HQ targets.')
                a,b=stock.timeline(data.get('start'),data.get('end'));_,_,_,hqs,_=context(db,cfg,user);hid=data.get('hq');pid=integer(data.get('product'),'product')
                if hid not in hqs or not hqs[hid]['can_target']:raise ConnectorError('HQ is outside your managed branch.')
                if not db.execute('SELECT 1 FROM season_products WHERE company=? AND id=?',(company,pid)).fetchone():raise ConnectorError('Choose a company product.')
                packets=stock.number(data.get('packets'))
                if packets<0:raise ConnectorError('Target packets cannot be negative.')
                old=db.execute('SELECT * FROM season_targets WHERE company=? AND start=? AND end=? AND hq=? AND product=?',(company,a,b,hid,pid)).fetchone()
                if not old and db.execute('SELECT 1 FROM season_product_state WHERE company=? AND product=? AND archived=1',(company,pid)).fetchone():raise ConnectorError('Archived products are unavailable for new targets.')
                expected=integer(data.get('revision',0),'target revision')
                if expected!=(old['revision'] if old else 0):raise ConnectorError('Target changed. Refresh before revising.')
                db.execute('INSERT OR REPLACE INTO season_targets VALUES(?,?,?,?,?,?,?)',(company,a,b,hid,pid,str(packets),expected+1))
                detail=dict(start=a,end=b,hq=hid,product=pid,packets=str(packets),revision=expected+1,previous=dict(old) if old else None)
            elif op=='review':
                if user['role'] not in ('admin','accounts'):raise ConnectorError('Accounts or administrator reviews stock evidence.')
                a,b=stock.timeline(data.get('start'),data.get('end'));source=latest(db,cfg,a,b)
                if not source or data.get('source_id')!=source['id']:raise ConnectorError('Saved source changed. Refresh review.')
                v=json.loads(source['payload'])['vouchers'].get(data.get('voucher'))
                if not v or data.get('fingerprint')!=v['fingerprint']:raise ConnectorError('Voucher changed. Review the current evidence.')
                decision=data.get('decision')
                if decision not in ('sale','return','ipt','exclude'):raise ConnectorError('Choose a supported stock classification.')
                if decision!='exclude':
                    _,dealers,_,_,_=context(db,cfg,user);legs,error,_=classify(v,dealers,dict(decision=decision))
                    if error or not legs:raise ConnectorError(error or 'No itemised dealer stock evidence for this decision.')
                db.execute('INSERT OR REPLACE INTO season_reviews VALUES(?,?,?,?,?,?,?)',(company,v['guid'],v['fingerprint'],decision,reason,user['id'],stamp()))
                detail=dict(voucher=v['guid'],fingerprint=v['fingerprint'],decision=decision,source=source['id'])
            else:raise ConnectorError('Unknown seasonal-sales action.')
            connector.store.audit(db,user['id'],'season_'+op,dict(company=company,reason=reason,**detail))
        return dict(message='Saved. Seasonal dashboard recalculates from saved evidence; no Tally read needed.', **({'saved_target':detail} if op=='target' else {}))
    finally:connector.lock.release()

def start_read(connector,user,data,asynchronous=True,*,verify_saved=False):
    connector.guard(user,True)
    if user['role']!='admin':raise ConnectorError('Only the company administrator starts inventory exports.')
    a,b=stock.timeline(data.get('start'),data.get('end'))
    if time.monotonic()<connector.cooldown_until and not __import__('raw_staging').offline():raise ConnectorError('Wait for connector cooldown before another manual read.')
    if not connector.lock.acquire(False):raise ConnectorError('A Tally operation is already running.')
    try:
        with connector.store.db() as db:
            authority(db,user);cfg=connector.ready(db)
            from bill_ageing import today
            read_end=min(b,cfg['to_date'],today().isoformat())
            if not cfg.get('json7_verified') or not cfg['from_date']<=a<=read_end:raise ConnectorError('Verify Native7 and choose a timeline starting within authorised available connector coverage.')
            if len(stock.chunks(a,read_end))*5+20>100:raise ConnectorError('Timeline exceeds export budget.')
            run=db.execute("INSERT INTO tally_runs(at,company,status,detail) VALUES(?,?,'running','Queued inventory evidence export')",(stamp(),cfg['verified_guid'])).lastrowid
        connector.cancel_event.clear();connector.current_run=run
    except Exception:connector.lock.release();raise
    def progress(message):
        with connector.store.db() as db:db.execute("UPDATE tally_runs SET detail=? WHERE id=? AND status='running'",(message,run))
    def work():
        captured=[];capture_size=0;reader=None;refresh_stage=None;journal=None;directory_mismatch=None
        try:
            raw_module=__import__('raw_staging')
            # Old complete captures keep their exact monthly request/token
            # sequence; new captures record their partition strategy explicitly.
            plan=raw_module.ACTIVE.get().plan if raw_module.offline() else dict(data=dict(start=a,end=b),inventory_partition=stock.PARTITION_PROTOCOL)
            partition=plan.get('inventory_partition','legacy')
            if partition not in ('legacy',stock.PARTITION_PROTOCOL):raise ConnectorError('Unknown saved inventory partition plan; no live fallback.')
            saved_vouchers=None
            if plan.get('inventory_baseline') or verify_saved and not raw_module.offline() and a[:7]==read_end[:7]:
                with connector.store.db() as db:
                    row=db.execute('''SELECT id,start,end,payload,digest FROM season_sources
                        WHERE company=? AND root=? AND start<=? AND end>=? ORDER BY id DESC LIMIT 1''',
                        (cfg['verified_guid'],cfg['dealer_group'],read_end,a)).fetchone()
                if row and (row['start'],row['end'])==(a,b):
                    if hashlib.sha256(row['payload'].encode()).hexdigest()!=row['digest']:
                        raise ConnectorError('Saved inventory source integrity failed; previous source retained.')
                    saved=json.loads(row['payload'])
                    if (saved.get('coverage_from'),saved.get('coverage_to'))==(a,read_end):
                        if saved.get('protocol')=='SC7STOCK1' and isinstance(saved.get('vouchers'),dict):
                            saved_vouchers=saved['vouchers']
                            reference={'id':row['id'],'digest':row['digest']}
                if raw_module.offline():
                    if saved_vouchers is None or reference!=plan['inventory_baseline']:
                        raise ConnectorError('Saved inventory baseline changed; previous source retained.')
                elif saved_vouchers is not None:
                    plan['inventory_baseline']=reference
            if verify_saved and not raw_module.offline():
                plan['voucher_merge']=True
                plan['weekly_voucher_index']=True
                plan['compact_voucher_index']=True
            journal=raw_module.begin(connector,user,'inventory',cfg,plan,run)
            reader=connector.reader_factory(cfg);reader.oversized_response=None;reader.progress=progress;reader.cancelled=connector.cancel_event.is_set
            reader.inventory_partition=partition
            reader.inventory_read_path='full_month_verification'
            original_fetch=reader.fetch
            def capture_fetch(kind,*args,**kwargs):
                nonlocal capture_size
                result=original_fetch(kind,*args,**kwargs)
                if kind in ('SeasonCensus','SeasonReport','SeasonLedgerCensus','SeasonItemCensus'):
                    item=dict(kind=kind,scope=args[0] if args else kwargs,reply=result)
                    encoded_reply=json.dumps(item,ensure_ascii=False)
                    if capture_size+len(encoded_reply.encode())>32*1024*1024:raise ConnectorError('Inventory evidence capture exceeded 32 MiB; stopped without applying a source.')
                    capture_size+=len(encoded_reply.encode());captured.append(json.loads(encoded_reply))
                return result
            reader.fetch=capture_fetch
            import_options={'saved_vouchers':saved_vouchers} if saved_vouchers is not None else {}
            if plan.get('voucher_merge'):
                from comparison_control import probe
                from financial_delta import stock as merge_stock
                marker=probe(reader,cfg)
                directory=reader.masters(cfg['verified_guid'])
                combined={}
                changed=0
                for lo,hi in stock.chunks(a,read_end):
                    with connector.store.db() as db:
                        baseline,verify_dependencies=saved_inventory.voucher_baseline(db,cfg,lo,hi,marker['masters'])
                    records,n=merge_stock(reader,dict(cfg,from_date=lo,to_date=hi),baseline,verify_dependencies,
                                          weekly_index=plan.get('weekly_voucher_index',False),
                                          compact_index=plan.get('compact_voucher_index',False))
                    if combined.keys() & records.keys():
                        raise ConnectorError('Duplicate inventory voucher across partitions.')
                    combined.update(records)
                    changed+=n
                if probe(reader,cfg)!=marker:
                    raise ConnectorError('Company changed during inventory merge. Previous results retained.')
                payload=dict(protocol='SC7STOCK1',vouchers=combined,groups=directory['groups'],dealer_signature=directory['ledger_signature'],masters=marker['masters'])
                reader.inventory_read_path=f'voucher_merge_{changed}_changed_or_unverified_details'
            else:
                payload=stock.read(reader,a,read_end,**import_options)
            payload=dict(payload,coverage_from=a,coverage_to=read_end,timeline_start=a,timeline_end=b);reader.checkpoint();encoded=json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':'));at=stamp()
            result=dict(message='Inventory evidence saved. Review product mappings and stock exceptions in Seasonal sales.',run_id=run,read_path=reader.inventory_read_path)
            reader.checkpoint();journal.seal()
            if len(encoded.encode())>32*1024*1024:raise ConnectorError('Season source exceeds 32 MiB. Choose a smaller timeline.')
            import actual_refresh as refresh
            refresh_stage=refresh.prepare(connector,user,'inventory',cfg,a,read_end,payload,run)
            with connector.store.db() as db:
                db.execute('BEGIN IMMEDIATE');payload=refresh.candidate(connector,db,user,cfg,refresh_stage)
                authority(db,user)
                if any(connector.settings(db).get(k)!=cfg.get(k) for k in ('verified_guid','company','port','dealer_group','from_date','to_date')):raise ConnectorError('Inventory configuration changed; no source applied.')
                saved_parties={r['guid']:(r['name'],r['parent']) for r in db.execute('SELECT guid,name,parent FROM tally_ledgers WHERE company=? AND active=1',(cfg['verified_guid'],))}
                live_parties={k:(v['name'],v['parent']) for k,v in payload['dealer_signature'].items()}
                saved_groups={r['guid']:(r['name'],r['parent']) for r in db.execute('SELECT guid,name,parent FROM tally_groups WHERE company=? AND active=1',(cfg['verified_guid'],))}
                live_groups={k:(v['name'],v['parent']) for k,v in payload['groups'].items()}
                if saved_parties!=live_parties or saved_groups!=live_groups:
                    def delta(saved,live):
                        keys=[k for k in sorted(saved.keys()|live.keys()) if saved.get(k)!=live.get(k)]
                        return dict(saved_count=len(saved),live_count=len(live),difference_count=len(keys),examples=[dict(guid=k,saved=saved.get(k),captured=live.get(k)) for k in keys[:20]])
                    directory_mismatch=dict(dealers=delta(saved_parties,live_parties),groups=delta(saved_groups,live_groups))
                    raise ConnectorError('Dealer directory identity changed. Sync dealer balances/groups before reading inventory. Exact differences are retained in failure evidence; previous source retained.')
                db.execute('INSERT INTO season_sources(company,root,start,end,saved,actor,payload,digest) VALUES(?,?,?,?,?,?,?,?)',(cfg['verified_guid'],cfg['dealer_group'],a,b,at,user['id'],pack(encoded),hashlib.sha256(encoded.encode()).hexdigest()))
                refresh.index_inventory(db);refresh.finish(db,refresh_stage,'ready','Inventory source validated and activated; mapping/classification review may remain.')
                db.execute("UPDATE tally_runs SET status='inventory',finished=?,detail='Inventory evidence saved; open Seasonal sales for mappings and review.' WHERE id=?",(at,run))
                connector.store.audit(db,user['id'],'season_source_saved',dict(run=run,start=a,end=b,vouchers=len(payload['vouchers'])))
                journal.accept(db,result)
            return result
        except Exception as e:
            if journal:journal.fail(e)
            __import__('actual_refresh').fail(connector,refresh_stage,e)
            connector.cooldown_until=time.monotonic()+60
            detail=str(e) if isinstance(e,ConnectorError) else 'Inventory read failed safely ('+type(e).__name__+'). Previous source retained.'
            with connector.store.db() as db:
                db.execute('INSERT INTO season_failures VALUES(?,?,?,?,?)',(run,cfg['verified_guid'],cfg['dealer_group'],detail,json.dumps(dict(start=a,end=read_end,exports=captured,transport_failure=getattr(reader,'oversized_response',None),directory_mismatch=directory_mismatch),ensure_ascii=False)))
                db.execute('UPDATE tally_runs SET status=?,finished=?,detail=? WHERE id=?',('stopped' if connector.cancel_event.is_set() else 'failed',stamp(),detail,run))
            if not asynchronous:raise ConnectorError(detail) from e
        finally:
            if journal:journal.close()
            connector.current_run=None;connector.lock.release()
            __import__('performance_cache').schedule_warm(connector)
    if not asynchronous:return work()
    threading.Thread(target=work,daemon=True,name='inventory-export').start()
    return dict(message='Inventory read started. Refresh saved result/progress to check completion.',run_id=run)


def failure(connector,user,run_id):
    connector.guard(user,True)
    with connector.store.db() as db:
        authority(db,user);cfg=connector.settings(db)
        try:run=int(run_id)
        except (TypeError,ValueError):raise ConnectorError('Choose an inventory failure run.')
        row=db.execute('SELECT * FROM season_failures WHERE run=? AND company=? AND root=?',(run,cfg.get('verified_guid',''),cfg['dealer_group'])).fetchone()
        if not row:raise ConnectorError('No captured inventory evidence exists for this run. This capture is available after a read with the updated build.')
        return dict(run=run,detail=row['detail'],evidence=json.loads(row['payload']))

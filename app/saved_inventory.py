"""Reuse immutable inventory sources by covered posting date, with latest corrections."""
import hashlib,json
from datetime import date,timedelta
from tally_errors import ConnectorError

def source(db,cfg,start,end):
    from bill_ageing import today
    stop=min(end,cfg.get('to_date') or end,today().isoformat())
    if start>stop:return None
    days=[];d=date.fromisoformat(start)
    while d.isoformat()<=stop:days.append(d.isoformat());d+=timedelta(days=1)
    import actual_refresh
    actual_refresh.index_inventory(db)
    latest_identity={r['voucher']:r['source_id'] for r in db.execute('SELECT voucher,source_id FROM season_identity_latest WHERE company=? AND root=?',(cfg.get('verified_guid',''),cfg['dealer_group']))}
    owners={};payloads={};records={}
    rows=db.execute('SELECT * FROM season_sources WHERE company=? AND root=? AND start<=? AND end>=? ORDER BY id DESC',(cfg.get('verified_guid',''),cfg['dealer_group'],stop,start))
    for record in rows:
        row=dict(record);p=json.loads(row['payload']);a=p.get('coverage_from',row['start']);b=p.get('coverage_to',row['end'])
        selected=[day for day in days if day not in owners and a<=day<=b]
        if not selected:continue
        records[row['id']]={'saved':row['saved']}
        payloads[row['id']]=p
        for day in selected:owners[day]=row['id']
        if len(owners)==len(days):break
    if len(owners)!=len(days):return None
    # Renamed/moved masters must not silently erase stock attribution.
    saved_parties={r['guid']:(r['name'],r['parent']) for r in db.execute('SELECT guid,name,parent FROM tally_ledgers WHERE company=? AND active=1',(cfg.get('verified_guid',''),))}
    saved_groups={r['guid']:(r['name'],r['parent']) for r in db.execute('SELECT guid,name,parent FROM tally_groups WHERE company=? AND active=1',(cfg.get('verified_guid',''),))}
    vouchers={};versions={}
    for sid,p in payloads.items():
        if 'dealer_signature' in p and {k:(v['name'],v['parent']) for k,v in p['dealer_signature'].items()}!=saved_parties:return None
        if 'groups' in p and {k:(v['name'],v['parent']) for k,v in p['groups'].items()}!=saved_groups:return None
        for guid,v in p.get('vouchers',{}).items():
            if owners.get(v['date'])!=sid or latest_identity.get(guid,sid)>sid:continue
            if sid>versions.get(guid,-1):vouchers[guid]=v;versions[guid]=sid
    if len(vouchers)>25000 or sum(len(v['ledgers'])+len(v['items']) for v in vouchers.values())>100000:raise ConnectorError('Saved inventory selection exceeds the supported detail limit. Select a smaller timeline.')
    ids=sorted(records);token=ids[0] if len(ids)==1 else 'saved:'+hashlib.sha256(json.dumps(sorted(owners.items())).encode()).hexdigest()
    return dict(id=token,start=start,end=end,saved=max(r['saved'] for r in records.values()),payload=json.dumps(dict(vouchers=vouchers,coverage_from=start,coverage_to=stop,source_ids=ids)))

def missing(db,cfg,start,end):
    """Missing dates, latest revision wins; no Tally read and no voucher inference."""
    parties={r['guid']:(r['name'],r['parent']) for r in db.execute('SELECT guid,name,parent FROM tally_ledgers WHERE company=? AND active=1',(cfg.get('verified_guid',''),))}
    groups={r['guid']:(r['name'],r['parent']) for r in db.execute('SELECT guid,name,parent FROM tally_groups WHERE company=? AND active=1',(cfg.get('verified_guid',''),))}
    seen=set();covered=set()
    required = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    for row in db.execute('SELECT * FROM season_sources WHERE company=? AND root=? AND start<=? AND end>=? ORDER BY id DESC',(cfg.get('verified_guid',''),cfg['dealer_group'],end,start)):
        p=json.loads(row['payload']);a=max(start,p.get('coverage_from',row['start']));b=min(end,p.get('coverage_to',row['end']))
        valid=('dealer_signature' not in p or {k:(v['name'],v['parent']) for k,v in p['dealer_signature'].items()}==parties) and ('groups' not in p or {k:(v['name'],v['parent']) for k,v in p['groups'].items()}==groups)
        d=date.fromisoformat(a)
        while d.isoformat()<=b:
            stamp=d.isoformat()
            if stamp not in seen:
                seen.add(stamp)
                if valid:covered.add(stamp)
            d+=timedelta(days=1)
        if len(seen) == required:
            break
    ranges=[];d=date.fromisoformat(start)
    while d.isoformat()<=end:
        stamp=d.isoformat()
        if stamp not in covered:
            if ranges and ranges[-1][1]==(d-timedelta(days=1)).isoformat() and ranges[-1][0][:7]==stamp[:7]:ranges[-1]=(ranges[-1][0],stamp)
            else:ranges.append((stamp,stamp))
        d+=timedelta(days=1)
    return ranges

def voucher_baseline(db,cfg,start,end,masters):
    """Only the newest covering source per posting day may supply a voucher."""
    seen=set()
    vouchers={}
    dependencies=False
    required = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    for row in db.execute("SELECT start,end,digest,payload FROM season_sources WHERE company=? AND root=? AND start<=? AND end>=? ORDER BY id DESC",(cfg['verified_guid'],cfg['dealer_group'],end,start)):
        if hashlib.sha256(row['payload'].encode()).hexdigest()!=row['digest']:
            raise ConnectorError('Saved inventory integrity failed.')
        p=json.loads(row['payload'])
        lo=max(start,p['coverage_from'])
        hi=min(end,p['coverage_to'])
        days=set()
        day=date.fromisoformat(lo)
        while day.isoformat()<=hi:
            days.add(day.isoformat())
            day+=timedelta(days=1)
        selected=days-seen
        if selected:
            dependencies |= p.get('masters')!=masters
            vouchers.update({k:v for k,v in p['vouchers'].items() if v['date'] in selected})
        seen.update(days)
        if len(seen) == required:
            break
    return vouchers,dependencies

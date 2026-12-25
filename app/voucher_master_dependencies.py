"""Read and verify the master fields referenced by the company voucher index."""
import json

from tally_errors import ConnectorError
import sync_diagnostics

LIMITS = {'ledgers': 10000, 'types': 1000}
SCHEMA = """CREATE TABLE IF NOT EXISTS sync_voucher_master_proof(
    scope TEXT PRIMARY KEY, masters INTEGER NOT NULL, payload TEXT NOT NULL, digest TEXT NOT NULL);"""


def request(cfg, api):
    scope=cfg.get('_v49_census','base')
    name,first,second={
        'base':('SCVoucherMasterDependencies','Ledger','VoucherType'),
        'groups':('SCGroupProof49','Group','VoucherType'),
        'stock':('SCStockProof49','StockItem','Unit')
    }[scope]
    control = name + 'Control'
    defs = [api.definition(control, 'Collection', [{'List': '"SC7Envelope"'}])]
    meta = {'company': '$GUID:Company:##SVCurrentCompany'}
    parts = [name + 'Meta']
    for tag, kind in (('ledgers', first), ('types', second)):
        source = name + tag + 'Source'
        fields = {'name': '$Name', 'guid': '$GUID', 'revision': api.num('$AlterID')}
        defs.append(api.definition(source, 'Collection', [
            {'Type': kind}, {'Max': str(LIMITS[tag] + 1)}, {'Fetch': 'Name,GUID,AlterID'}]))
        # Independently enumerate identities using a second bounded collection.
        census = name + tag + 'Census'
        defs.append(api.definition(census, 'Collection', [
            {'Type': kind}, {'Max': str(LIMITS[tag]+1)}, {'Fetch':'GUID'}]))
        parts.append(name + tag + 'Ids')
        defs.extend(api.part(parts[-1], tag+'ids', census, {'identity':'$GUID'}))
        parts.append(name + tag)
        defs.extend(api.part(parts[-1], tag, source, fields))
    defs.extend(api.part(parts[0], 'meta', control, meta))
    parts.append(name + 'End')
    defs.extend(api.part(parts[-1], 'end', control, {'complete': '"SCVM3"'}))
    defs.extend([
        api.definition(name, 'Report', [{'Form': name + 'Form'}, {'Plain JSON': 'Yes'},
                                        {'Export Empty Fields': 'Yes'}]),
        api.definition(name + 'Form', 'Form', [{'Parts': ','.join(parts)}]),
    ])
    body = dict(static_variables=[
        dict(name='svExportFormat', value='jsonex'),
        dict(name='svCurrentCompany', value=cfg['company']),
    ], tdlmessage=[dict(definitions=defs)])
    headers = {'Content-Type': 'application/json;charset=utf-8', 'version': '1',
               'tallyrequest': 'Export', 'type': 'Data', 'id': name, 'Connection': 'close'}
    return headers, b'\xef\xbb\xbf' + json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode()


def parse(data, cfg, revision):
    import tally_reports as api

    normalized = {key.casefold(): value for key, value in data.items()}
    if 'ledgersids' in normalized or 'typesids' in normalized:
        expected = {'meta','end','ledgers','types','ledgersids','typesids'}
        if len(normalized) != len(data) or set(normalized) != expected:
            raise ConnectorError('Incomplete master identity census.')
        if api.one(normalized['end'], {'complete'}, 'Footer')['complete'] != 'SCVM3':
            raise ConnectorError('Master census footer mismatch.')
        company = api.one(normalized['meta'], {'company'}, 'Company')['company']
        counts = {'company':company}
        identities = {}
        for tag, cap in LIMITS.items():
            records = normalized[tag+'ids']
            if isinstance(records,dict):
                records = [records]
            if not isinstance(records,list) or not 1 <= len(records) <= cap:
                raise ConnectorError('Invalid master census size.')
            ids = {api.record(r, {'identity'}, 'Master census')['identity'] for r in records}
            if len(ids) != len(records):
                raise ConnectorError('Duplicate master census identity.')
            identities[tag] = ids
            counts[tag] = str(len(ids))
        result = parse(dict(meta=counts, end={'complete':'SCVM1'},
                            ledgers=normalized['ledgers'], types=normalized['types']), cfg, revision)
        for tag in LIMITS:
            if {item[0] for item in result[tag].values()} != identities[tag]:
                raise ConnectorError('Master identity census disagrees with report.')
        return result
    if len(normalized) != len(data) or set(normalized) not in ({'meta', 'ledgers', 'types', 'end'},
            {'meta', 'ledgers', 'types', 'end', 'ledgerscount', 'typescount'}):
        raise ConnectorError('Voucher master proof missing its data or controls.')
    data = normalized
    raw_meta = data['meta']
    if isinstance(raw_meta, list) and len(raw_meta)==1:
        raw_meta = raw_meta[0]
    end = api.one(data['end'], {'complete'}, 'Voucher master proof footer')
    if end['complete'] == 'SCVM2':
        if not {'ledgerscount','typescount'} <= data.keys():
            raise ConnectorError('Grouped master counts are missing.')
        meta = api.one(data['meta'], {'company'}, 'Voucher master proof')
        for tag in LIMITS:
            meta[tag] = api.one(data[tag+'count'], {'count'}, 'Grouped master count')['count']
    elif isinstance(raw_meta, dict) and {k.casefold() for k in raw_meta} == {'company','ledgerscount','typescount'}:
        fields = api.record(raw_meta, {'company','ledgerscount','typescount'}, 'Voucher master proof')
        meta = dict(company=fields['company'], ledgers=fields['ledgerscount'], types=fields['typescount'])
    else:
        meta = api.one(raw_meta, {'company', 'ledgers', 'types'}, 'Voucher master proof')
    if meta['company'] != cfg['verified_guid']:
        raise ConnectorError('Voucher master proof belongs to a different company.')
    if end['complete'] not in ('SCVM1','SCVM2'):
        raise ConnectorError('Voucher master proof footer is invalid.')
    result = {}
    for tag, cap in LIMITS.items():
        count = api.integer(meta[tag], cap, 'voucher master count', low=1)
        rows = data[tag]
        if count == 1 and isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list) or count != len(rows):
            actual = len(rows) if isinstance(rows, list) else type(rows).__name__
            raise ConnectorError(f'Voucher master {tag} count mismatch. Expected {count}, received {actual}.')
        names, guids = set(), set()
        by_name = {}
        for row in rows:
            row = api.record(row, {'name', 'guid', 'revision'}, 'Voucher master')
            guid, name = row['guid'], row['name']
            alterid = api.integer(row['revision'], revision, 'voucher master revision')
            if (not guid.startswith(cfg['verified_guid'] + '-') or not name.strip()
                    or guid.casefold() in guids or name.casefold() in names):
                raise ConnectorError('Voucher master proof has a missing or ambiguous identity.')
            guids.add(guid.casefold())
            names.add(name.casefold())
            by_name[name] = [guid, alterid]
        result[tag] = by_name
    return result


def collect(cfg, revision):
    from tally_reports import Reader

    with sync_diagnostics.request('json:VoucherMasterDependencies') as trace:
        data = Reader(cfg).fetch('VoucherMasterDependencies')
        trace['phase'] = 'json_validation'
        try:
            result = parse(data, cfg, revision)
        except ConnectorError as error:
            trace['layout'] = {str(k)[:60]:len(v) if isinstance(v,list) else type(v).__name__
                               for k,v in list(data.items())[:16]}
            trace['validation_error'] = str(error).split(' REPORT-SHAPE')[0][:180]
            raise
        trace['rows'] = sum(map(len, result.values()))
    return result


def saved(db, key, masters):
    from actual_refresh import digest

    row = db.execute('SELECT payload,digest FROM sync_voucher_master_proof WHERE scope=? AND masters=?',
                     (key, masters)).fetchone()
    if row and digest(row[0]) == row[1]:
        return json.loads(row[0])
    return None


def save(db, key, masters, proof):
    from actual_refresh import digest, encoded

    raw = encoded(proof)
    db.execute('INSERT OR REPLACE INTO sync_voucher_master_proof VALUES(?,?,?,?)',
               (key, masters, raw, digest(raw)))


def dependencies(rows):
    ledgers, types = set(), set()
    for row in rows.values():
        types.add(row['kind'])
        ledgers.update(row['ledger_names'])
    return ledgers, types


def covers(rows, proof):
    if proof is None:
        return False
    ledgers, types = dependencies(rows)
    return ledgers <= proof['ledgers'].keys() and types <= proof['types'].keys()


def compare(rows, previous, current):
    if not covers(rows, previous):
        return 'master_dependency_baseline_missing'
    ledgers, types = dependencies(rows)
    # Amounts and classifications are outside this proof. Those still use the
    # live directory and each module's reader after the voucher intake commits.
    if any(previous['ledgers'][n][0] != current['ledgers'].get(n, [None])[0] for n in ledgers):
        return 'referenced_ledger_identity_changed'
    if any(previous['types'][n] != current['types'].get(n) for n in types):
        return 'referenced_voucher_type_changed'
    return 'verified_voucher_master_dependencies'


def change_counts(previous, current):
    if previous is None or current is None:
        return None
    counts = {}
    for kind in LIMITS:
        before = {guid: (name, revision) for name, (guid, revision) in previous[kind].items()}
        after = {guid: (name, revision) for name, (guid, revision) in current[kind].items()}
        shared = before.keys() & after.keys()
        counts[kind] = dict(added=len(after.keys() - before.keys()),
                            removed=len(before.keys() - after.keys()),
                            renamed=sum(before[g][0] != after[g][0] for g in shared),
                            altered=sum(before[g] != after[g] for g in shared))
    return counts

def enrich(cfg,revision,proof,check):
    """Same bounded Export schema, different master collections. Persist hashes only."""
    from actual_refresh import digest,encoded
    result=dict(proof)
    for scope in ('groups','stock'):
        check()
        try:
            data=collect(dict(cfg,_v49_census=scope),revision)
            if scope=='groups' and data['types']!=proof['types']:continue
            if scope=='groups' and data['ledgers']==proof['ledgers']:continue
            if scope=='stock' and data['ledgers']==proof['ledgers']:continue
            result[scope+'_v49']=digest(encoded(data))
        except ConnectorError as exc:
            if sync_diagnostics.interrupted_transport(exc) or 'failed while connecting' in str(exc):raise
            # A rejected optional export cannot grant reuse.
    return result

def reusable_modules(old,new):
    if not old or not new:return False,False
    same=all(old.get(k) and old[k]==new.get(k) for k in ('ledgers','types','groups_v49'))
    money=bool(same)
    return money, bool(money and old.get('stock_v49') and old['stock_v49']==new.get('stock_v49'))

def ledger_revision_days(previous, current, first, last, before, after):
    """Return posting dates only when every master revision is a known ledger edit."""
    if not previous or not current or last <= first:
        return None
    if any(not previous.get(k) or previous[k]!=current.get(k)
           for k in ('groups_v49','stock_v49','types')):
        return None
    old, new = previous['ledgers'], current['ledgers']
    if old.keys()!=new.keys() or any(old[n][0]!=new[n][0] for n in old):
        return None
    changed={n for n in old if old[n]!=new[n]}
    if len(changed)!=last-first or sorted(new[n][1] for n in changed)!=list(range(first+1,last+1)):
        return None
    from company_identity import day
    days=set()
    for rows in (before,after):
        for row in rows.values():
            names=row['ledger_names']
            # An incomplete ledger list cannot prove its posting day unaffected.
            # Verify the whole day and collection month in either index.
            if (row.get('membership_issues') or row.get('membership_status')
                    or not names or not changed.isdisjoint(names)):
                days.add(day(row))
    return sorted(days)

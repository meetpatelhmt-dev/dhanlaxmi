"""November-style monthly collection checkpoint for isolated Admin Sync."""
from datetime import date
import json

import actual_refresh as refresh
from tally_errors import ConnectorError


SCHEMA = '''CREATE TABLE IF NOT EXISTS collection_sync_checkpoints(
    company TEXT NOT NULL, root TEXT NOT NULL, month TEXT NOT NULL,
    source_run INTEGER NOT NULL REFERENCES collection_sources(run_id),
    boundary TEXT NOT NULL, publication_sha256 TEXT NOT NULL,
    PRIMARY KEY(company,root,month)
)'''


def read(db, cfg, month):
    row = db.execute(
        'SELECT source_run,boundary FROM collection_sync_checkpoints '
        'WHERE company=? AND root=? AND month=?',
        (cfg['verified_guid'], cfg['dealer_group'], month)).fetchone()
    return None if row is None else (row[0], json.loads(row[1]))


def control(value, cfg):
    if (not isinstance(value, dict) or set(value) != {'guid', 'name', 'vouchers', 'masters'}
            or value['guid'] != cfg['verified_guid'] or value['name'] != cfg['company']
            or any(type(value[key]) is not int or not 0 <= value[key] < 2**63
                   for key in ('vouchers', 'masters'))):
        raise ConnectorError('Invalid Tally company controls for the collection checkpoint.')
    return dict(value)


def revalidate(reader, cfg, predecessor, probe, read_collections=None):
    """Bracket the independently censused full read and its repeated master checks."""
    first = control(probe(reader, cfg), cfg)
    if predecessor is not None:
        prior = predecessor[1]
        if any(first[k] < prior[k] for k in ('masters', 'vouchers')):
            raise ConnectorError('Tally counters regressed. Previous collection checkpoint retained.')
    snapshot = (read_collections(reader, cfg, first) if read_collections is not None
                else reader.snapshot(cfg['verified_guid']))
    if first != control(probe(reader, cfg), cfg):
        raise ConnectorError('Tally changed during collection validation. Previous checkpoint retained.')
    for bucket in ('monthly', 'histories'):
        for row in snapshot['source_evidence'][bucket].values():
            revision = str(row.get('alter_id', ''))
            if not revision.isascii() or not revision.isdigit() or int(revision) > first['vouchers']:
                raise ConnectorError('Collection source contains a voucher outside the verified checkpoint.')
    first['as_at'] = date.fromisoformat(snapshot['coverage_to']).isoformat()
    if predecessor is not None and first['as_at'] < predecessor[1]['as_at']:
        raise ConnectorError('Collection checkpoint coverage regressed.')
    return snapshot, first


def publish(db, cfg, month, run, expected, boundary):
    if not db.in_transaction or read(db, cfg, month) != expected:
        raise ConnectorError('The collection checkpoint was superseded.')
    publication = db.execute(
        'SELECT p.actual_sha256 FROM collection_publications p '
        'JOIN collection_actual_heads h ON h.version=p.version '
        'JOIN collection_sources s ON s.run_id=p.source_run '
        'WHERE s.run_id=? AND s.company=? AND s.month=? AND s.calculation_status=?',
        (run, cfg['verified_guid'], month, 'ready')).fetchone()
    if publication is None:
        raise ConnectorError('The current collection actuals were not accepted.')
    db.execute('''INSERT INTO collection_sync_checkpoints VALUES(?,?,?,?,?,?)
        ON CONFLICT(company,root,month) DO UPDATE SET
            source_run=excluded.source_run, boundary=excluded.boundary,
            publication_sha256=excluded.publication_sha256''',
        (cfg['verified_guid'], cfg['dealer_group'], month, run,
         refresh.encoded(boundary), publication[0]))


class SupersededCheckpoint(ConnectorError):
    pass


def restored_source(db, cfg, month):
    """Resolve the published month and verify its stored evidence after restart."""
    row = db.execute("""
        SELECT c.source_run,c.boundary,c.publication_sha256,s.payload,s.scope,
               p.source_sha256,p.scope_sha256,p.actual_sha256,v.payload
        FROM collection_sync_checkpoints c
        JOIN collection_sources s ON s.run_id=c.source_run AND s.company=c.company
          AND s.month=c.month AND s.calculation_status='ready'
        JOIN collection_publications p ON p.source_run=s.run_id
        JOIN collection_actual_heads h ON h.company=c.company AND h.month=c.month AND h.version=p.version
        JOIN collection_actual_versions v ON v.id=h.version AND v.run_id=s.run_id AND v.root=c.root
        WHERE c.company=? AND c.root=? AND c.month=?
    """, (cfg['verified_guid'], cfg['dealer_group'], month)).fetchone()
    if row is None:
        if read(db, cfg, month) is not None:
            raise SupersededCheckpoint('Saved collection checkpoint has no current publication.')
        return None
    run, boundary, proof, payload, scope, source_hash, scope_hash, actual_hash, actual = row
    if (refresh.digest(payload) != source_hash or refresh.digest(scope) != scope_hash
            or refresh.digest(actual) != actual_hash or proof != actual_hash):
        raise ConnectorError('Saved collection checkpoint or publication digest differs.')
    snapshot, scope, boundary = json.loads(payload), json.loads(scope), json.loads(boundary)
    if (scope['verified_guid'] != cfg['verified_guid'] or scope['company'] != cfg['company']
            or scope['dealer_group'] != cfg['dealer_group']
            or scope['from_date'] != snapshot['coverage_from']
            or scope['to_date'] != snapshot['coverage_to'] or scope['to_date'] != boundary['as_at']):
        raise ConnectorError('Stored collection scope differs from its checkpoint.')
    # Batch audit records belong to the original read, not financial voucher evidence.
    snapshot['source_evidence'].pop('read_batches', None)
    return run, boundary, snapshot


def verified_month(db,cfg,month):
    """Restore verified source independently of payment-purpose decisions."""
    import raw_staging
    import comparison_control
    row=db.execute("""SELECT s.run_id,s.payload,s.scope,t.digest FROM collection_sources s
        LEFT JOIN actual_refresh_stages t ON t.run_id=s.run_id AND t.module='collections'
        AND t.company=s.company AND t.root=? WHERE s.company=? AND s.month=?
        AND json_extract(s.scope,'$.dealer_group')=? ORDER BY s.run_id DESC,t.id DESC LIMIT 1""",
        (cfg['dealer_group'],cfg['verified_guid'],month,cfg['dealer_group'])).fetchone()
    if row:
        run,blob,scope,expected=row
        snapshot=json.loads(blob)
        scope=json.loads(scope)
        if expected and refresh.digest(refresh.encoded(snapshot))!=expected:
            raise ConnectorError('Saved collection source differs from the staged read.')
        if expected and scope['company']==cfg['company'] and scope['verified_guid']==cfg['verified_guid'] and (scope['from_date'],scope['to_date'])==(snapshot['coverage_from'],snapshot['coverage_to']):
            boundary=snapshot.get('collection_source_boundary')
            if boundary is None:
                cap=db.execute("""SELECT * FROM raw_export_captures WHERE run=? AND module='collections'
                    AND company=? AND root=? AND complete=1 AND status='processed' ORDER BY id DESC LIMIT 1""",
                    (run,cfg['verified_guid'],cfg['dealer_group'])).fetchone()
                if cap and json.loads(cap['plan']).get('checkpoint_trial'):
                    metadata=[tuple(r) for r in db.execute('SELECT seq,request_digest,response_digest,status FROM raw_export_responses WHERE capture=? ORDER BY seq',(cap['id'],))]
                    if raw_staging.seal_digest(cap,metadata)!=cap['seal_digest']:
                        raise ConnectorError('Saved collection capture seal differs.')
                    controls=[]
                    for raw,digest in db.execute("SELECT response,response_digest FROM raw_export_responses WHERE capture=? AND kind='json:CompanyRevisionControls' ORDER BY seq",(cap['id'],)):
                        if raw_staging.sha(raw)!=digest:raise ConnectorError('Saved company control integrity failed.')
                        controls.append(comparison_control.controls(raw,cfg))
                    if len(controls)>=2 and all(v==controls[0] for v in controls):
                        boundary={k:controls[0][k] for k in ('guid','name','vouchers','masters')}
                        boundary['as_at']=scope['to_date']
            if boundary and boundary['as_at']==scope['to_date']:
                control({k:v for k,v in boundary.items() if k!='as_at'},cfg)
                snapshot['source_evidence'].pop('read_batches',None)
                return run,boundary,snapshot
    return restored_source(db,cfg,month)

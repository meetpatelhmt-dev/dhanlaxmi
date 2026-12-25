"""Read-only checkpoint callbacks for an opt-in Admin Sync trial."""
import incremental_check
import office_control_transport as native
import raw_staging
from tally_errors import ConnectorError


def exchange(kind, cfg, headers, body):
    scoped = native.validate_cfg(dict(cfg, guid=cfg['verified_guid']))

    def fetch():
        try:
            return __import__('office_link').control(scoped,headers,body,lambda:native.fetch(scoped, headers, body)[0])
        except native.ExchangeFailure as error:
            raise ConnectorError(f"{kind} export failed during {error.info['phase']}: {error}") from error

    return raw_staging.exchange(kind, scoped['port'], headers, body, native.LIMIT, fetch)


def probe(_reader, cfg):
    active=raw_staging.ACTIVE.get()
    if active and active.plan.get('voucher_merge'):
        from comparison_control import probe as company_probe
        marker=company_probe(_reader,cfg)
        return {k:marker[k] for k in ('guid','name','vouchers','masters')}
    headers, body = native.control_request(cfg)
    return native.controls(exchange('json:CompanyRevisionControls', cfg, headers, body),
                           dict(cfg, guid=cfg['verified_guid']))


def read(store, *, verify_unchanged=False):
    report = {}
    reader_callback = incremental_check.restart_reader(
        store, exchange, report, verify_unchanged=verify_unchanged)

    def collect(reader, cfg, current):
        import collection_checkpoint
        journal = raw_staging.ACTIVE.get()
        if journal and journal.plan.get('voucher_merge'):
            with store.db() as db:
                saved = collection_checkpoint.verified_month(db,cfg,cfg['_receipt_from'][:7])
            if saved:
                if any(current[k]<saved[1][k] for k in ('masters','vouchers')):raise ConnectorError('Tally counters regressed against the saved source.')
                try:
                    snapshot = __import__('financial_delta').collections(reader,cfg,saved[2],current,saved[1],report,store)
                except Exception as exc:
                    raise ConnectorError(f"Collections saved run {saved[0]}, coverage {saved[2]['coverage_from']} to {saved[2]['coverage_to']}, saved counters {saved[1]['vouchers']}/{saved[1]['masters']}, current {current['vouchers']}/{current['masters']}: {exc}") from exc
            else:
                try:
                    snapshot = reader_callback(reader,cfg,current)
                except Exception as exc:
                    raise ConnectorError(f"Collections has no restored monthly source for {cfg['_receipt_from']}: {exc}") from exc
        else:
            snapshot = reader_callback(reader,cfg,current)
        reader.collection_read_path = report['read_path']
        reader.progress('Collections read: ' + reader.collection_read_path.replace('_', ' '))
        return snapshot

    return collect

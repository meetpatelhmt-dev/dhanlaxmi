"""Bounded metadata for diagnosing Admin Sync latest without raw accounting data."""
import http.client
from tally_errors import ConnectorError
from sync_load import Load
import sqlite3
import time
from collections import Counter, deque
from contextlib import contextmanager
from contextvars import ContextVar

ACTIVE = ContextVar('sync_diagnostics', default=None)


class Trace:
    def __init__(self):
        self.load = Load()
        self.stage = None
        self.step = None
        self.sequence = 0
        self.counts = Counter()
        self.recent = deque(maxlen=20)
        self.failures = deque(maxlen=12)
        self.attempts = deque(maxlen=30)
        self.last_observed = None
        self.before = None
        self.directory_cache = {}
        self.directory_hits = 0
        self.connection_retries = 0
        self.boundary_recoveries = 0

    def report(self, after):
        changes = None
        if self.before and 'collections' in self.before and 'collections' in after:
            prior = {r['month']: r for r in self.before['collections']}
            current = {r['month']: r for r in after['collections']}
            changes = [dict(month=m, before=prior.get(m), after=current.get(m))
                       for m in sorted(prior.keys() | current.keys()) if prior.get(m) != current.get(m)]
        return dict(boundary_recoveries=self.boundary_recoveries, performance=self.load.report(), directory_exports_reused=self.directory_hits, collection_checkpoint_changes=changes, version=2, connection_retries=self.connection_retries, last_step=self.step, request_counts=dict(self.counts),
                    recent_requests=list(self.recent), request_failures=list(self.failures),
                    recent_stage_attempts=list(self.attempts),
                    last_observed_tally_revision=self.last_observed,
                    saved_before=self.before, saved_after=after)


def connect(connection, check=None):
    """Retry only the socket handshake during Admin Sync, before sending data."""
    trace = ACTIVE.get()
    if trace is None:
        return connection.connect()
    trace.load.before(check)
    for delay in (0, 2, 5, 10):
        if delay:
            if check:
                check()
            time.sleep(delay)
            if check:
                check()
            trace.connection_retries += 1
        try:
            return connection.connect()
        except (ConnectionRefusedError, TimeoutError, ConnectionResetError):
            connection.close()
            if delay == 10 or trace.connection_retries >= 6:
                raise


def finished():
    trace = ACTIVE.get()
    if trace is not None:
        trace.load.finish(trace.stage)


def interrupted_transport(error):
    seen = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, (ConnectionError, TimeoutError, http.client.IncompleteRead)):
            return True
        seen.add(id(error))
        if isinstance(error,ConnectorError) and 'json:CompanyRevisionControls export failed during headers: timed out' in str(error):
            return True
        if isinstance(error,Exception) and 'failed while response headers (TimeoutError,' in str(error):
            return True
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return False


def point(step):
    trace = ACTIVE.get()
    if trace is not None:
        trace.step = step


def observed(vouchers, masters):
    trace = ACTIVE.get()
    if trace is not None:
        trace.last_observed = dict(vouchers=vouchers, masters=masters)


@contextmanager
def stage(label):
    trace = ACTIVE.get()
    if trace is None:
        yield
        return
    trace.load.sample(label)
    trace.stage, trace.step = label, None
    started = time.monotonic()
    record = dict(stage=label, outcome='returned')
    try:
        yield
    except Exception as error:
        record.update(outcome='raised', error_type=type(error).__name__)
        raise
    finally:
        record.update(step=trace.step, seconds=round(time.monotonic()-started, 3))
        trace.attempts.append(record)
        trace.stage, trace.step = None, None


@contextmanager
def request(export, **scope):
    trace = ACTIVE.get()
    if trace is None:
        yield {}
        return
    trace.sequence += 1
    record = dict(sequence=trace.sequence, export=export, stage=trace.stage,
                  step=trace.step, phase='transport',
                  preceding_tally_revision=trace.last_observed, **scope)
    started = time.monotonic()
    outcome = 'ok'
    try:
        yield record
    except Exception as error:
        outcome = 'failed'
        record['error_type'] = type(error).__name__
        cause = error.__cause__
        if record['phase'] == 'transport' and hasattr(cause, 'info'):
            for key in ('phase', 'error_type', 'http_status', 'response_bytes'):
                if key in cause.info:
                    record[key] = cause.info[key]
        record.update(getattr(error, 'export_metadata', {}))
        raise
    finally:
        record.update(outcome=outcome, seconds=round(time.monotonic()-started, 3))
        trace.recent.append(record)
        trace.counts[f'{export}/{outcome}'] += 1
        if outcome == 'failed':
            trace.failures.append(record)


def saved_state(connector, cfg):
    from company_changes import scope_key

    try:
        with connector.store.db() as db:
            db.execute('BEGIN')
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            scope = scope_key(cfg)
            result = {}
            if 'company_change_intake' in tables:
                row = db.execute('SELECT vouchers,masters,horizon FROM company_change_intake WHERE scope=?', (scope,)).fetchone()
                result['voucher_intake'] = dict(row) if row else None
            if 'company_change_work' in tables:
                result['queued_work'] = dict(db.execute(
                    'SELECT module,count(*) FROM company_change_work WHERE scope=? GROUP BY module', (scope,)))
            if 'sync_census_week' in tables:
                result['saved_voucher_weeks'] = db.execute(
                    'SELECT count(*) FROM sync_census_week WHERE scope=?', (scope,)).fetchone()[0]
            if 'collection_sync_checkpoints' in tables:
                result['collections'] = [dict(r) for r in db.execute(
                    """SELECT month,source_run,json_extract(boundary,'$.vouchers') AS vouchers,
                       json_extract(boundary,'$.masters') AS masters
                       FROM collection_sync_checkpoints WHERE company=? AND root=? ORDER BY month""",
                    (cfg['verified_guid'], cfg['dealer_group']))]
            return result
    except sqlite3.Error as error:
        return dict(unavailable=type(error).__name__)

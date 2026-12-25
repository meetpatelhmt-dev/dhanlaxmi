"""Bounded, exact-company selection for the Stock and Ageing comparison."""
import json
import sync_diagnostics

from collections_admin_trial import exchange
import office_control_transport as native
from tally_errors import ConnectorError
from tally_report_preview import company_identity, scalar


class CompanyControlError(ConnectorError):
    """The shared company control cannot safely support a comparison."""

    def __init__(self,message,diagnostics=None):
        super().__init__(message)
        self.diagnostics=diagnostics or {}


def controls(raw,cfg):
    try:
        document = json.loads(native.decode(raw), object_pairs_hook=native.unique)
        data = document.get('data') if isinstance(document,dict) else None
        if not isinstance(data,dict) or document.get('status')!='1':
            raise CompanyControlError('Tally company control returned no successful data envelope.')
        rows = data.get('collection')
        if isinstance(rows,dict):
            rows = [rows]
        if not isinstance(rows,list) or not rows or not all(isinstance(r,dict) for r in rows):
            raise CompanyControlError('Tally company control returned no usable company rows.')
        if len(rows)>32:
            raise CompanyControlError('Tally company control exceeded the bounded company row limit.')
        matches=[]
        for row in rows:
            metadata = row.get('metadata')
            if metadata is not None and (not isinstance(metadata,dict) or
                'type' in metadata and str(metadata['type']).casefold()!='company'):
                raise CompanyControlError('Unexpected object type in Tally company control.')
            name = scalar(row,'name')
            metadata_name = metadata.get('name') if metadata else None
            if name and metadata_name and name!=metadata_name:
                raise CompanyControlError('Tally company name fields disagree.')
            if (name or metadata_name)==cfg['company']:
                matches.append(row)
        if len(matches)!=1:
            raise CompanyControlError(f'Verified company must appear exactly once in the Tally control ({len(matches)} exact matches in {len(rows)} rows).')
        row=matches[0]
        guid=company_identity(row,cfg['verified_guid'])
        # Tally may have differently named company copies sharing an identity.
        # The exact-name selection above must be unique; the selected row must
        # also carry its own verified identity. Other rows supply no counters.
        metadata=row.get('metadata') or {}
        if guid not in (scalar(row,'guid'),scalar(metadata,'guid')):
            raise CompanyControlError('Selected company row lacks its own verified native GUID.')
        direct_matches=1
        computed_matches=0
        for other in rows:
            if other is row:
                continue
            metadata=other.get('metadata') or {}
            direct_matches+=guid in (scalar(other,'guid'),scalar(metadata,'guid'))
            computed_matches+=guid==scalar(other,'sc7companyguid')
        return {'guid':guid,'name':cfg['company'],'masters':native.uint(native.scalar(row,'altmstid')),
                'vouchers':native.uint(native.scalar(row,'altvchid')),
                'company_rows':len(rows),'native_guid_matches':direct_matches,
                'computed_guid_matches_on_other_rows':computed_matches}
    except CompanyControlError:
        raise
    except (ValueError,AttributeError,TypeError) as error:
        raise CompanyControlError('Tally company control could not be verified: '+str(error)) from error


def probe(reader,cfg):
    headers,body=native.control_request(cfg)
    try:
        check=getattr(reader,'checkpoint',None)
        if check:check()
        with sync_diagnostics.request('json:CompanyRevisionControls') as record:
            raw = exchange('json:CompanyRevisionControls', cfg, headers, body)
            record.update(phase='json_validation', response_bytes=len(raw))
            marker = controls(raw, cfg)
            import raw_staging
            active = raw_staging.ACTIVE.get()
            if isinstance(active, raw_staging.Session):
                active.boundary = (marker['vouchers'],marker['masters'])
        if check:check()
        return marker
    except CompanyControlError:
        raise
    except (OSError,ValueError) as error:
        raise CompanyControlError('Tally company control failed: '+str(error)) from error

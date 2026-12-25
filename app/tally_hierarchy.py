"""Bounded read-only group reports and verified parent paths. No network or storage side effects."""
import json
MAX_GROUPS=5000
GROUP_FIELDS={"guid","name","parent","masterid","alterid"}
TAGS={"guid":"g","name":"n","parent":"p","masterid":"m","alterid":"a"}

def visible_tree(groups, dealers, root, wide=False, extra_names=()):
    """Aggregate only authorised active dealers; expose no hidden sibling groups."""
    from tally_errors import ConnectorError
    active={l['guid']:l for l in dealers if l['active']}
    paths,_,_=hierarchy(groups,active,root,ConnectorError)
    by_name={g['name']:g for g in groups.values()}
    wanted=set(paths) if wide else set()
    for l in active.values():wanted.update(paths[l['parent']])
    for name in extra_names:
        if name in paths:wanted.update(paths[name])
    nodes={name:dict(id=('group:'+by_name[name]['guid']) if name in by_name else 'root',
        name=name,parent_name=None if name==root else by_name[name]['parent'],
        count=0,direct_count=0,debit=0,credit=0) for name in wanted}
    for l in active.values():
        nodes[l['parent']]['direct_count']+=1
        for name in paths[l['parent']]:
            n=nodes[name];n['count']+=1;n['debit']+=max(0,l['balance']);n['credit']+=max(0,-l['balance'])
    return [dict(n,parent=nodes[n['parent_name']]['id'] if n['parent_name'] is not None else None)
            for n in sorted(nodes.values(),key=lambda n:(len(paths[n['name']]),n['name'].casefold()))]

def group_request(kind, cfg, api):
    """Reuse the proven envelope, scoping and native JSON transport."""
    headers, raw = api.build_request('Dealers', cfg)
    body = json.loads(raw.decode('utf-8-sig'))
    defs = body['tdlmessage'][0]['definitions']
    source_def = next(d for d in defs if d['metadata']['type'] == 'Collection'
                      and d['metadata']['name'].endswith('Source'))
    source = source_def['metadata']['name']
    source_def['attributes'] = [
        {'Type': 'Group'}, {'Child Of': api.tdl_literal(cfg['dealer_group'])},
        {'Belongs To': 'Yes'}, {'Max': str(MAX_GROUPS + 1)},
        {'Fetch': 'Name,GUID,Parent,MasterID,AlterID'}]
    if kind == 'GroupCensus':
        source_def['attributes'][-1] = {'Fetch': 'Parent'}
        source_def['attributes'].append({'Native Method': 'Parent'})
        summary = source + 'Census'
        body['fetch_List'] = ['Parent']
        body['tdlmessage'] = [{'definitions': [source_def,
            api.definition(summary, 'Collection', [
                {'Source Collection': source}, {'By': 'sc7bucket : "all"'},
                {'Aggr Compute': 'sc7count : Sum : 1'},
                {'Native Method': 'sc7bucket,sc7count'}])]}]
        headers = dict(headers, type='Collection', id=summary)
    elif kind == 'Groups':
        # Remove balance fields altogether: groups request identity only.
        defs[:] = [d for d in defs if not (d['metadata']['type'] == 'Field'
            and any(d['metadata']['name'].endswith('Rows' + key)
                    for key in ('balance', 'balancezero', 'balancedr')))]
        for d in defs:
            if d['metadata']['type'] == 'Line' and d['metadata']['name'].endswith('RowsLine'):
                prefix = d['metadata']['name'][:-4]
                for attr in d['attributes']:
                    if 'Fields' in attr:
                        attr['Fields'] = ','.join(prefix + key for key in TAGS)
            if d['metadata']['type'] == 'Field' and d['metadata']['name'].endswith('Metascope'):
                for attr in d['attributes']:
                    if 'Set As' in attr:
                        attr['Set As'] = '"Groups"'
    else:
        raise api.ConnectorError('Unsupported group review request.')
    return headers, b'\xef\xbb\xbf' + json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode()


def group_count(data, api):
    rows = data.get('collection')
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise api.ConnectorError('Group census requires one summary; empty group scope remains unqualified.')
    if api.scalar(rows[0], 'sc7bucket', True) != 'all':
        raise api.ConnectorError('Group census marker mismatch.')
    return api.integer(api.scalar(rows[0], 'sc7count', True), MAX_GROUPS, 'group census', 1)


def group_rows(data, cfg, count, api):
    if set(data) != {'sc7meta', 'sc7end', 'sc7rows'}:
        raise api.ConnectorError('Group report layout mismatch. REPORT-SHAPE ' +
            json.dumps(api.schema_shape(data, {'sc7meta', 'sc7end', 'sc7rows'}), sort_keys=True))
    meta = api.one(data['sc7meta'], api.META_FIELDS, 'Group metadata')
    expected = dict(protocol='SC7REPORT1', companyguid=cfg['verified_guid'],
        groupname=cfg['dealer_group'], scope='Groups', fromdate=cfg['from_date'], todate=cfg['to_date'])
    if any(meta[key] != value for key, value in expected.items()):
        raise api.ConnectorError('Group company/root/date/protocol mismatch.')
    if api.one(data['sc7end'], {'complete'}, 'Group completion')['complete'] != 'SC7END1':
        raise api.ConnectorError('Group completion marker mismatch.')
    api.integer(meta['count'], MAX_GROUPS, 'embedded group count')
    rows = data['sc7rows']
    if not isinstance(rows, list) or len(rows) != count:
        raise api.ConnectorError('Group rows disagree with independent group count.')
    groups = {}; names = set(); masters = set()
    for row in rows:
        if isinstance(row, dict) and {k.casefold() for k in row} == set(TAGS.values()):
            short = api.record(row, set(TAGS.values()), 'Compact group')
            row = {key: short[tag] for key, tag in TAGS.items()}
        row = api.record(row, GROUP_FIELDS, 'Group')
        if any(not row[key].strip() for key in ('guid', 'name', 'parent')):
            raise api.ConnectorError('Group identity/parent missing.')
        master = api.integer(row['masterid'], 2147483647, 'group MasterID', 1)
        api.integer(row['alterid'], 2147483647, 'group AlterID')
        if row['guid'] in groups or row['name'] in names or master in masters:
            raise api.ConnectorError('Duplicate group identity.')
        groups[row['guid']] = row
        names.add(row['name']); masters.add(master)
    return groups


def hierarchy(groups, dealers, root, error):
    """Exact source names, arbitrary depth; never infer state/HQ from names."""
    by_name = {row['name']: row for row in groups.values()}
    # Live evidence: the Group collection may include its selected root.
    # Keep it in census/repeat comparisons; treat it as the anchor only if
    # its own parent is outside the returned branch. Never drop other rows.
    root_row = by_name.pop(root, None)
    if root_row and (root_row['parent'] == root or root_row['parent'] in by_name):
        raise error('Root parent points into its own branch; hierarchy rejected.')
    paths = {root: (root,)}
    for name in by_name:
        chain = []; visiting = set(); cursor = name
        while cursor not in paths:
            if cursor in visiting:
                raise error('Cycle in group parent links; hierarchy rejected.')
            if cursor not in by_name:
                raise error('Group parent outside requested hierarchy or missing from report.')
            visiting.add(cursor); chain.append(cursor)
            cursor = by_name[cursor]['parent']
        path = paths[cursor]
        for child in reversed(chain):
            path = path + (child,); paths[child] = path
    outside = sum(row['parent'] not in paths for row in dealers.values())
    if outside:
        raise error(str(outside) + ' dealer parent(s) do not reach the configured root; scope needs review.')
    direct = {name: 0 for name in paths}
    totals = {name: 0 for name in paths}
    for row in dealers.values():
        direct[row['parent']] += 1
        for ancestor in paths[row['parent']]:
            totals[ancestor] += 1
    return paths, direct, totals



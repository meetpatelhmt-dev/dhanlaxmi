"""App-only branch grants, checked against current saved identities on every view."""
from tally_errors import ConnectorError
from tally_hierarchy import hierarchy

SCHEMA='''
CREATE TABLE IF NOT EXISTS tally_access_users(company TEXT, user_id INTEGER, PRIMARY KEY(company,user_id));
CREATE TABLE IF NOT EXISTS tally_group_grants(id INTEGER PRIMARY KEY, company TEXT NOT NULL, root TEXT NOT NULL, group_id TEXT NOT NULL, user_id INTEGER NOT NULL, granted_by INTEGER NOT NULL, parent_grant INTEGER, active INTEGER NOT NULL, at TEXT NOT NULL);
'''

class Access:
    def __init__(self,db,cfg,people):
        self.people=people;self.company=cfg.get('verified_guid','');self.root=cfg['dealer_group']
        self.managed={r[0] for r in db.execute('SELECT user_id FROM tally_access_users WHERE company=?',(self.company,))}
        self.grants={r['id']:dict(r) for r in db.execute('SELECT * FROM tally_group_grants WHERE company=?',(self.company,))}
        self.groups={r['guid']:dict(r) for r in db.execute('SELECT * FROM tally_groups WHERE company=? AND active=1',(self.company,))}
        self.paths={};self.ids={};self.chains={};self.valid={}
        tree=db.execute('SELECT * FROM tally_hierarchies WHERE company=?',(self.company,)).fetchone()
        if tree and tree['root']==self.root:
            try:self.paths,_,_=hierarchy(self.groups,{},self.root,ConnectorError)
            except ConnectorError:return
            by_name={g['name']:g for g in self.groups.values()}
            self.ids={name:'group:'+by_name[name]['guid'] if name in by_name else 'root' for name in self.paths}
            self.chains={self.ids[name]:tuple(self.ids[p] for p in path) for name,path in self.paths.items()}

    def effective(self,key,seen=None):
        if key in self.valid:return self.valid[key]
        seen=set() if seen is None else set(seen)
        if key in seen:return False
        seen.add(key);g=self.grants.get(key)
        if not g:return False
        recipient=self.people.get(g['user_id']);actor=self.people.get(g['granted_by'])
        ok=bool(g['active'] and g['root']==self.root and g['group_id'] in self.chains and
            recipient and recipient['active'] and recipient['role'] in ('manager','salesperson') and
            actor and actor['active'])
        if ok and g['parent_grant'] is None:
            ok=actor['role']=='admin'
        elif ok:
            parent=self.grants.get(g['parent_grant'])
            ok=bool(parent and actor['role']=='manager' and recipient['role']=='salesperson' and
                recipient['manager_id']==actor['id'] and parent['user_id']==actor['id'] and
                parent['group_id'] in self.chains[g['group_id']] and self.effective(parent['id'],seen))
        self.valid[key]=ok
        return ok

    def covering(self,uid,group_id):
        return [g for key,g in self.grants.items() if g['user_id']==uid and self.effective(key) and
                g['group_id'] in self.chains.get(group_id,())]

    def visible(self,user,ledger):
        if user['role'] in ('admin','accounts'):return True
        if user['id'] in self.managed:
            # No owner fallback after group access is enabled or revoked.
            return bool(ledger['active'] and self.covering(user['id'],self.ids.get(ledger['parent'])))
        owner=self.people.get(ledger['salesperson_id'])
        return bool(owner and owner['active'] and
            (owner['id']==user['id'] if user['role']=='salesperson' else
             owner['manager_id']==user['id'] and owner['id'] not in self.managed))

    def manageable(self,user):
        if user['role']=='admin':return set(self.chains)
        if user['role']=='manager':return {key for key in self.chains if self.covering(user['id'],key)}
        return set()

    def summary(self,user):
        role=user['role'];allowed=self.manageable(user)
        recipients=[p for p in self.people.values() if p['active'] and
            (p['role'] in ('manager','salesperson') if role=='admin' else
             role=='manager' and p['role']=='salesperson' and p['manager_id']==user['id'])]
        rows=[]
        names={v:k for k,v in self.ids.items()}
        for g in self.grants.values():
            if not g['active']:continue
            if role!='admin' and not (g['user_id']==user['id'] or role=='manager' and g['granted_by']==user['id']):continue
            rows.append(dict(id=g['id'],group_id=g['group_id'],group_name=names.get(g['group_id'],'Unavailable group'),
                user_id=g['user_id'],user_name=self.people.get(g['user_id'],{}).get('name','Unavailable user'),
                granted_by=g['granted_by'],effective=self.effective(g['id']),
                can_revoke=role=='admin' or role=='manager' and g['granted_by']==user['id']))
        return dict(managed=user['id'] in self.managed,can_grant=role in ('admin','manager'),
                    group_ids=sorted(allowed),users=recipients if role in ('admin','manager') else [],grants=rows)

def save_grant(connector,user,data,revoke=False):
    connector.guard(user)
    if user['role'] not in ('admin','manager'):raise ConnectorError('Administrator or authorised manager required.')
    # Serialise config/sync and permissions; DB write lock serialises grants.
    if not connector.lock.acquire(False):raise ConnectorError('Wait for the Tally operation to finish.')
    try:
        with connector.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            cfg=connector.settings(db)
            people={r['id']:dict(r) for r in db.execute('SELECT id,name,role,manager_id,active FROM users')}
            actor=people.get(user['id'])
            if not actor or not actor['active'] or actor['role']!=user['role']:raise ConnectorError('User authority changed; sign in again.')
            access=Access(db,cfg,people)
            if revoke:
                key=data.get('grant_id');g=access.grants.get(key) if type(key) is int else None
                if not g or not g['active'] or (user['role']!='admin' and g['granted_by']!=user['id']):
                    raise ConnectorError('Grant cannot be revoked by this user.')
                revoked={key}
                while True:
                    expanded=revoked|{g['id'] for g in access.grants.values() if g['parent_grant'] in revoked}
                    if expanded==revoked:break
                    revoked=expanded
                for key in revoked:db.execute('UPDATE tally_group_grants SET active=0 WHERE id=?',(key,))
                connector.store.audit(db,user['id'],'tally_group_access_revoked',dict(company=access.company,grants=sorted(revoked)))
                return {'message':'Group access revoked, including dependent delegations.'}
            group_id=data.get('group_id');uid=data.get('user_id')
            recipient=people.get(uid) if type(uid) is int else None
            if not isinstance(group_id,str) or group_id not in access.manageable(user):raise ConnectorError('Group is outside your permitted branch or needs a verified tree.')
            if not recipient or not recipient['active'] or recipient['role'] not in ('manager','salesperson'):
                raise ConnectorError('Choose an active manager or salesperson.')
            if user['role']=='manager' and (recipient['role']!='salesperson' or recipient['manager_id']!=user['id']):
                raise ConnectorError('Managers may delegate only to their own active salespeople.')
            parents=access.covering(user['id'],group_id) if user['role']=='manager' else []
            parent=parents[0]['id'] if parents else None
            if any(g['user_id']==uid and g['group_id']==group_id and g['granted_by']==user['id'] and access.effective(g['id']) for g in access.grants.values()):
                return {'message':'This group access is already assigned.'}
            from tally_connector import now
            db.execute('INSERT OR IGNORE INTO tally_access_users VALUES(?,?)',(access.company,uid))
            key=db.execute('INSERT INTO tally_group_grants(company,root,group_id,user_id,granted_by,parent_grant,active,at) VALUES(?,?,?,?,?,?,1,?)',
                (access.company,access.root,group_id,uid,user['id'],parent,now())).lastrowid
            connector.store.audit(db,user['id'],'tally_group_access_granted',dict(company=access.company,grant=key,group_id=group_id,user_id=uid,parent_grant=parent))
        return {'message':'Group access assigned, including current and future descendants. Dealer ownership is unchanged.'}
    finally:connector.lock.release()

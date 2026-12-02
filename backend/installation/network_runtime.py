"""Explicit private network selection. Schema presence permanently fences legacy.

No files/connections/workers on import. No flag can select legacy after d003.
"""
from dataclasses import dataclass
import ipaddress
import json
import re
from uuid import UUID
from sqlalchemy import text
from app.dedicated import _secret
from installation import require
from installation.rbac_contract import SECURITY_REVISIONS

MAX_STANDARD_DISCOVERY_CONCURRENCY = 3


@dataclass(frozen=True)
class NetworkSettings:
    mode: str
    host_id: UUID
    namespace: str | None

    def __post_init__(self):
        require(self.mode in {'controlled','blocked'},'NETWORK_MODE')
        require(isinstance(self.host_id,UUID),'NETWORK_HOST_ID')
        require((self.mode=='blocked' and self.namespace is None) or (isinstance(self.namespace,str) and re.fullmatch('[a-z0-9][a-z0-9._:-]{0,254}',self.namespace)),'NETWORK_NAMESPACE')

    @classmethod
    def load(cls,path):
        def pairs(items):
            data={}
            for k,v in items:
                require(k not in data,'NETWORK_DUPLICATE_KEY');data[k]=v
            return data
        return cls.from_mapping(json.loads(_secret(path),object_pairs_hook=pairs))

    @classmethod
    def from_mapping(cls, value):
        require(set(value)=={'version','mode','host_id','discovery_namespace'},'NETWORK_CONFIG_FIELDS')
        require(type(value['version']) is int and value['version']==1,'NETWORK_CONFIG_VERSION')
        require(value['mode'] in {'controlled','blocked'},'NETWORK_MODE')
        ns=value['discovery_namespace']
        require((value['mode']=='blocked' and ns is None) or (isinstance(ns,str) and re.fullmatch('[a-z0-9][a-z0-9._:-]{0,254}',ns)),'NETWORK_NAMESPACE')
        return cls(value['mode'],UUID(value['host_id']),ns)


def select_mode(settings,connect,policy,network=None,*,rollback=False):
    """Read-only pin before building the app. Return mode/schema, never bootstrap.

    An empty prepared schema also fences legacy, failing closed until reconciled.
    Caller never catches errors to select an older worker.
    """
    with connect() as c:
        with c.begin():
            c.execute(text('SET TRANSACTION READ ONLY'))
            present=c.execute(text("SELECT to_regnamespace('network_control') IS NOT NULL OR to_regnamespace('monitoring') IS NOT NULL")).scalar_one()
            if not present:
                require(network is None and not rollback,'NETWORK_SCHEMA_REQUIRED')
                return 'legacy',False
            namespace=network.namespace if network else None
            contract=c.execute(text('SELECT network_control.runtime_contract(:namespace)'),dict(namespace=namespace)).scalar_one()
            require(contract['database']==settings.values['database']['name'] and contract['system_identifier']==settings.values['database']['system_identifier'],'WRONG_NETWORK_DATABASE')
            require(contract['runtime_role']==settings.values['roles']['runtime'],'WRONG_NETWORK_ROLE')
            require(contract['application']=='d003a01a7230' and contract['security'] in SECURITY_REVISIONS,'NETWORK_REVISIONS')
            if rollback:
                require(contract['paused'] is True,'ROLLBACK_REQUIRES_NETWORK_PAUSE')
                require(c.execute(text('SELECT network_control.rollback_clear()')).scalar_one() is True,'ROLLBACK_REQUIRES_QUIESCENCE')
                return 'blocked',True
            if network is None or network.mode=='blocked':return 'blocked',True
            require(policy is not None and policy.network_namespace==network.namespace,'NETWORK_POLICY_NAMESPACE')
            # Standard HTTPS shares this role with its four request workers,
            # the coordinator and the persistent leader (1+4+1+3 = 9).
            # Reject an oversized candidate; never rewrite the policy snapshot
            # or silently select the legacy transport instead.
            require(policy.concurrency <= MAX_STANDARD_DISCOVERY_CONCURRENCY,
                    'NETWORK_DISCOVERY_DATABASE_BUDGET')
            binding=contract['binding']
            require(isinstance(binding,dict) and set(binding)=={'networks','ports'},'NETWORK_POLICY_BINDING')
            networks=[ipaddress.IPv4Network(n,strict=True) for n in binding['networks']]
            require(all(any(n.subnet_of(b) for b in networks) for n in policy.networks) and set(policy.ports)<=set(binding['ports']),'NETWORK_POLICY_SCOPE')
            return ('blocked' if contract['paused'] else 'controlled'),True


def verify_contract(settings,connection):
    contract=connection.execute(text('SELECT network_control.runtime_contract(NULL)')).scalar_one()
    require(contract['database']==settings.values['database']['name'] and contract['system_identifier']==settings.values['database']['system_identifier'],'WRONG_NETWORK_DATABASE')
    require(contract['runtime_role']==settings.values['roles']['runtime'] and contract['application']=='d003a01a7230' and contract['security'] in SECURITY_REVISIONS,'NETWORK_REVISIONS')
    connection.rollback()

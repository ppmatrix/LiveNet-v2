"""Separate Monitoring process configuration. No private files read on import."""
from dataclasses import dataclass
import json
from pathlib import Path
import re
import signal
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

from app.dedicated import _secret, _database_host, _check_libpq_environment
from app.network_control.store import PostgresStore
from app.monitoring.worker import Scheduler
from installation import require
from installation.rbac_contract import SECURITY_REVISIONS


@dataclass(frozen=True,repr=False)
class MonitorSettings:
    values: dict

    @classmethod
    def load(cls,path):
        # Private configuration contains only the worker credential reference.
        return cls.from_json(_secret(path), path)

    @classmethod
    def from_json(cls, raw, path):
        value=json.loads(raw,object_pairs_hook=cls._pairs)
        require(set(value)=={'version','environment','database','worker_role','password_file','host_id'},'MON_CONFIG_FIELDS')
        require(type(value['version']) is int and value['version']==1,'MON_CONFIG_VERSION')
        require(value['environment'] in {'DEV','STAGING','PROD'},'MON_ENVIRONMENT')
        db=value['database']
        require(set(db)=={'host','port','name','system_identifier','sslmode','ca_file'},'MON_DATABASE_FIELDS')
        _database_host(db['host'])
        require(type(db['port']) is int and 1<=db['port']<=65535,'MON_DATABASE_PORT')
        require(re.fullmatch('[a-z_][a-z0-9_]{0,62}',db['name']) is not None,'MON_DATABASE_NAME')
        require(re.fullmatch('[1-9][0-9]{0,19}',db['system_identifier']) is not None,'MON_SID_REQUIRED')
        require(value['worker_role']=='livenet_monitoring_worker','MON_WORKER_ROLE')
        require(db['sslmode'] in {'disable','verify-full'} and (value['environment']=='DEV' or db['sslmode']=='verify-full'),'MON_DATABASE_TLS')
        if db['sslmode']=='verify-full':require(isinstance(db['ca_file'],str) and Path(db['ca_file']).is_absolute(),'MON_DATABASE_CA')
        root=Path(__file__).resolve().parents[2]
        for source in (path,value['password_file']):
            p=Path(source)
            require(p.is_absolute() and p.resolve()!=root and root not in p.resolve().parents,'MON_PRIVATE_PATH')
        UUID(value['host_id'])
        return cls(value)

    @staticmethod
    def _pairs(items):
        value={}
        for key,item in items:
            require(key not in value,'MON_DUPLICATE_KEY');value[key]=item
        return value

    def connect(self):
        _check_libpq_environment()
        v=self.values;db=v['database']
        options=dict(sslmode='disable',gssencmode='disable',connect_timeout='5',
                     keepalives='1',keepalives_idle='5',keepalives_interval='2',keepalives_count='3',tcp_user_timeout='5000')
        if db['sslmode']=='verify-full':
            from app.postgres_tls import PostgresTLS
            options.update(PostgresTLS(db['ca_file']).query())
        url=URL.create('postgresql+psycopg',username=v['worker_role'],password=_secret(v['password_file']),
                       host=db['host'],port=db['port'],database=db['name'],query=options)
        engine=create_engine(url,poolclass=NullPool,hide_parameters=True,echo=False,
            connect_args={'options':'-c search_path=pg_catalog -c statement_timeout=5000 -c lock_timeout=1000 -c idle_in_transaction_session_timeout=5000'})
        connection=None
        try:
            connection=engine.connect()
            receipt=connection.execute(text('SELECT network_control.storage_identity()')).scalar_one()
            require(receipt['database']==db['name'] and receipt['system_identifier']==db['system_identifier'],'MON_WRONG_DATABASE')
            require(receipt['principal']==v['worker_role'] and receipt['unsafe_role'] is False,'MON_UNSAFE_WORKER')
            require(receipt['application']=='d003a01a7230' and receipt['security'] in SECURITY_REVISIONS,'MON_SCHEMA_REQUIRED')
            connection.rollback()
            return connection
        except BaseException:
            if connection is not None:connection.close()
            engine.dispose()
            raise


def monitor_serve(config_file):
    settings=MonitorSettings.load(config_file)
    scheduler=Scheduler(PostgresStore(settings.connect),UUID(settings.values['host_id']))
    previous={}
    def stop(signum,frame):scheduler.signal_stop()
    try:
        for sig in (signal.SIGTERM,signal.SIGINT):
            previous[sig]=signal.signal(sig,stop)
        return scheduler.run()
    finally:
        for sig,handler in previous.items():signal.signal(sig,handler)

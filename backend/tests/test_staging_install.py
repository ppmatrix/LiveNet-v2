"""Fresh STAGING installation using a disposable network namespace and PostgreSQL."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import ssl
import shutil
import site
import tempfile
import subprocess
import sys
import time
from urllib.request import build_opener, HTTPCookieProcessor, HTTPSHandler, ProxyHandler, Request
from uuid import uuid4

import pytest
from sqlalchemy import text

from installation import Refused
from installation.config import Settings
from installation.rbac_upgrade import upgrade
from installation.security_bootstrap import PURPOSE, bootstrap, local_host
from installation.staging import (INGRESS, enable_network, ingress_reference, install_worker_profile, network_policy, readiness,
                                  web_preflight, worker_preflight)
from types import SimpleNamespace

BACKEND = Path(__file__).resolve().parents[1]
BINS = Path('/usr/lib/postgresql/16/bin')
TARGET = '10.42.0.9'


def write(path, data):
    path.write_text(json.dumps(data) if isinstance(data, (dict, list)) else data)
    path.chmod(0o600)
    return path


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def run(*args, **kw):
    result = subprocess.run(args, capture_output=True, text=True, timeout=30, **kw)
    assert result.returncode == 0, (args, result.stdout, result.stderr)
    return result.stdout


@contextmanager
def process(args, log, *, env):
    with log.open('wb') as output:
        child = subprocess.Popen(args, cwd=BACKEND, env=env, stdout=output, stderr=output)
        try:
            yield child
        finally:
            if child.poll() is None:
                child.send_signal(signal.SIGTERM)
                try:
                    child.wait(45)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                    raise


def client(origin, cert):
    opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()),
                          HTTPSHandler(context=ssl.create_default_context(cafile=str(cert))))

    def request(path, method='GET', payload=None, headers=None, raw=False):
        headers = dict(headers or {}, Origin=origin)
        if payload is not None:
            headers['Content-Type'] = 'application/json'
        req = Request(origin+path, method=method, headers=headers,
                      data=None if payload is None else json.dumps(payload).encode())
        with opener.open(req, timeout=5) as response:
            return (response.read() if raw else json.load(response)), response.headers
    return request


@contextmanager
def privileged_nft():
    from installation import dev_boot
    prior = dev_boot.nft
    dev_boot.nft = lambda *args, source=None: subprocess.run(
        ['sudo','-n','/usr/sbin/nft',*args],input=source,check=True,
        capture_output=True,text=True,timeout=5).stdout
    try:
        yield
    finally:
        dev_boot.nft = prior


def verify_monitoring(settings, binding, policy, value, host, payload, password, cert, tmp_path, env):
    from installation.staging import EGRESS
    with tempfile.TemporaryDirectory(prefix='livenet-s3-worker-') as name:
        work = Path(name)
        work.chmod(0o755)
        code = work/'release/backend'
        code.mkdir(parents=True)
        for directory in ('app','installation'):
            shutil.copytree(BACKEND/directory,code/directory,ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(site.getsitepackages()[0],work/'deps',symlinks=True)
        ca = str(work/'pg-ca.crt')
        run('sudo','-n','install','-o','root','-m','0644',str(cert),ca)
        targets = work/'targets.json'
        run('sudo','-n','install','-o','root','-m','0644',str(payload),str(targets))
        worker_pass = work/'worker.password'
        run('sudo','-n','install','-o','nobody','-m','0400',password,str(worker_pass))
        source = write(tmp_path/'worker-source.json',dict(version=1,environment='STAGING',host_id=host,
            database=dict(value['database'],ca_file=ca),worker_role='livenet_monitoring_worker',
            password_file=str(worker_pass),allowed_checks_file=str(targets)))
        worker_cfg = work/'worker.json'
        run('sudo','-n','install','-o','nobody','-m','0400',str(source),str(worker_cfg))
        # The deployment provides the same canonical PostgreSQL CA path to
        # both users. Use the independent shared copy for this validation.
        shared = Settings(dict(settings.values,database=dict(settings.values['database'],ca_file=ca)))
        args = SimpleNamespace(worker_config=str(source),targets_file=str(targets),worker_user='nobody')
        worker_python = ['sudo','-n','-u','nobody','--','/usr/bin/env','-i','PATH=/usr/bin:/bin',
                         f'PYTHONPATH={code}:{work/"deps"}',str(Path(sys.executable).resolve()),'-B']
        with privileged_nft():
            worker_preflight(shared,binding,policy,args)
            try:
                # The port is listening but excluded from the worker allowlist.
                with socket.socket() as denied:
                    denied.bind((TARGET,4444))
                    denied.listen()
                    run(*worker_python,'-c',
                        'import socket\ntry: socket.create_connection(("10.42.0.9",4444),.3)\n'
                        'except TimeoutError: pass\nelse: raise SystemExit(1)')
                with socket.socket() as listener:
                    listener.bind((TARGET,4443))
                    listener.listen()
                    listener.settimeout(8)
                    command = worker_python+['-m','installation','monitor-pilot','--config',str(worker_cfg)]
                    with process(command,tmp_path/'worker.log',env=env) as monitor:
                        with listener.accept()[0] as peer:
                            peer.settimeout(5)
                            assert peer.recv(1)==b''
                        end = time.monotonic()+8
                        while time.monotonic()<end:
                            with settings.connect('admin') as c:
                                observations = c.execute(text("""SELECT r.technical_code,o.closure_proof
                                    FROM monitoring.results r JOIN network_control.operations o ON o.id=r.operation_id""")).all()
                                worker_pid = c.execute(text("""SELECT os_pid FROM network_control.instances
                                    WHERE domain='monitoring' AND status='ready'""")).scalar_one()
                            if observations:
                                break
                            time.sleep(.1)
                        assert observations==[('connected','socket_closed')]
                        run('sudo','-n','kill','-TERM',str(worker_pid))
                        assert monitor.wait(15)==0
            finally:
                run('sudo','-n','/usr/sbin/nft','delete','table','inet',EGRESS)


def test_fresh_staging_tls_gunicorn_and_monitoring(tmp_path):
    outer = os.environ.get('LIVENET_S3_OUTER_NETNS')
    if not outer:
        pytest.skip('requires disposable netns with the test address configured on loopback')
    assert outer != os.readlink('/proc/self/ns/net')
    tmp_path.chmod(0o700)
    env = dict(os.environ, PYTHONPATH=os.environ['PYTHONPATH'])
    data, sock = tmp_path/'pg', tmp_path/'socket'
    sock.mkdir()
    password_files = {role:str(write(tmp_path/role,secrets.token_urlsafe(30)))
                      for role in ('admin','migrator','runtime','worker')}
    cert, key = tmp_path/'cert.pem', tmp_path/'tls.key'
    run('openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
        '-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1',
        '-keyout',str(key),'-out',str(cert))
    key.chmod(0o600)
    run(str(BINS/'initdb'),'-D',str(data),'-A','scram-sha-256','-U','s3_admin',
        '--pwfile='+password_files['admin'],'--no-locale','-E','UTF8')
    (data/'pg_hba.conf').write_text('hostssl all all 127.0.0.1/32 scram-sha-256\n')
    dp, hp = port(), port()
    sid = next(line.rsplit(None,1)[-1] for line in run(str(BINS/'pg_controldata'),str(data)).splitlines()
               if line.startswith('Database system identifier:'))
    run(str(BINS/'pg_ctl'),'-D',str(data),'-l',str(tmp_path/'postgres.log'),'-o',
        f"-k {sock} -h 127.0.0.1 -p {dp} -c ssl=on -c ssl_cert_file={cert} -c ssl_key_file={key}",'-w','start')
    try:
        run(str(BINS/'createdb'),'-h','127.0.0.1','-p',str(dp),'-U','s3_admin','livenet_v2_staging',
            env=dict(env, PGSSLMODE='verify-full', PGSSLROOTCERT=str(cert),
                     PGPASSWORD=Path(password_files['admin']).read_text()))
        dist = Path(os.environ.get('LIVENET_S3_FRONTEND_DIST', str(BACKEND.parents[1]/'dist')))
        html = (dist/'index.html').read_bytes()
        install_state, web_state = tmp_path/'install-state', tmp_path/'web-state'
        origin = f'https://127.0.0.1:{hp}'
        value = dict(version=1,environment='STAGING',
            database=dict(host='127.0.0.1',port=dp,name='livenet_v2_staging',system_identifier=sid,
                          sslmode='verify-full',ca_file=str(cert)),
            roles=dict(admin='s3_admin',migrator='s3_migrator',runtime='s3_runtime'),
            password_files={role:password_files[role] for role in ('admin','migrator','runtime')},
            state_dir=str(install_state),frontend_dist=str(dist),
            csrf_key_file=str(write(tmp_path/'csrf',secrets.token_urlsafe(40))),
            https=dict(origin=origin,bind='127.0.0.1',port=hp,certificate=str(cert),key=str(key)))
        cfg = write(tmp_path/'installation.json',value)
        web_cfg = write(tmp_path/'web.json',dict(value,state_dir=str(web_state)))
        for phase in ('provision','migrate','grants','prepare-storage','migrate-storage','storage-grants','rbac-administration'):
            run(sys.executable,'-B','-m','installation.staging','--config',str(cfg),phase,env=env)
        settings = Settings.load(cfg)
        assert settings.values['environment']=='STAGING'
        with settings.connect('runtime') as c:
            assert c.execute(text('SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()')).scalar_one()
        with pytest.raises(Refused,match='RBAC_FIRST_ADMIN_REQUIRED'):
            upgrade(settings)
        now = datetime.now(timezone.utc)
        approval = write(tmp_path/'authority.json',dict(version=1,purpose=PURPOSE,operation_id=str(uuid4()),
            operation_reference='isolated/S3',environment='STAGING',database=value['database']['name'],
            system_identifier=sid,admin_role=value['roles']['admin'],uid=os.getuid(),host=local_host(),
            config_sha256=sha256(cfg.read_bytes()).hexdigest(),not_before=(now-timedelta(seconds=1)).isoformat(),
            expires_at=(now+timedelta(minutes=5)).isoformat()))
        first = bootstrap(str(cfg),str(approval),sha256(approval.read_bytes()).hexdigest())
        assert upgrade(settings)['revisions']=={'application':'d003a01a7230','security':'b12e01a7230'}
        install_worker_profile(settings,password_files['worker'])

        host, check_id = str(uuid4()), str(uuid4())
        network = write(tmp_path/'network.json',dict(version=1,mode='blocked',host_id=host,discovery_namespace=None))
        discovery = write(tmp_path/'discovery.json',dict(networks=['10.42.0.0/24'],ports=[4443],max_targets=4,
                    concurrency=1,target_timeout=1,job_timeout=10,max_jobs=1,network_namespace='s3'))
        targets = write(tmp_path/'targets.json',[])
        env.update(LIVENET_STAGING_WEB_CONFIG=str(web_cfg),LIVENET_NETWORK_CONFIG=str(network),
                   LIVENET_DISCOVERY_CONFIG=str(discovery))
        command = [sys.executable,'-B','-m','gunicorn','--config','gunicorn_staging.conf.py',
                   'staging_wsgi:create_app()']
        binding, policy = network_policy(network,discovery)
        web = Settings.load(web_cfg)
        web_preflight(settings,web,binding,policy)
        from installation.dev_boot import check_egress
        with privileged_nft():
            check_egress(ingress_reference(value['https'], ['127.0.0.1/32']),INGRESS,restore=True)
        with process(command,tmp_path/'web-paused.log',env=env) as server:
            readiness(settings,binding,server.pid,cert)
            request = client(origin,cert)
            for path in ('/inventory','/discovery','/monitoring','/alerts','/admin'):
                assert request(path,raw=True)[0] == html
            with pytest.raises(TimeoutError):
                socket.create_connection(('127.0.0.1',hp),.3,source_address=('127.0.0.2',0))
            csrf = request('/api/v1/auth/csrf')[0]['csrf_token']
            secret = json.loads(Path(first['credential_file']).read_text())['password']
            login = request('/api/v1/auth/login','POST',dict(login='security-admin',password=secret),
                            {'X-CSRF-Token':csrf})[0]['user']
            assert login['roles']==['security_admin']
            csrf = request('/api/v1/auth/csrf')[0]['csrf_token']
            url = '/api/v1/admin/users/'+login['id']+'/roles'
            roles = {'inventory_reader','inventory_editor','monitoring_reader','monitoring_editor','monitoring_operator'}
            _, headers = request(url)
            for role in sorted(roles):
                _, headers = request(url+'/'+role,'PUT',{}, {'If-Match':headers['ETag'],'X-CSRF-Token':csrf})
            assert set(request('/api/v1/auth/me')[0]['user']['roles'])==roles|{'security_admin'}
            assert request('/api/v1/admin/operations')[0]['discovery']['mode']=='blocked'
        assert server.returncode==0
        # The disposable check uses the real SQL API. Claim/admission and TCP
        # below still go through the production worker rather than a fixture.
        write(network,dict(version=1,mode='controlled',host_id=host,discovery_namespace='s3'))
        binding, policy = network_policy(network,discovery)
        enable_network(settings,binding,policy)
        with settings.connect('admin') as c, c.begin():
            rid, iid = uuid4(), uuid4()
            from test_monitoring_storage import sql
            sql(c, """INSERT INTO inventory.resources
              (id,resource_type,display_name,attributes,administrative_state,created_at,updated_at,row_version)
              VALUES (:rid,'service','S3 fixture','{}','active',clock_timestamp(),clock_timestamp(),1)""",rid=rid)
            sql(c, """INSERT INTO inventory.resource_identifiers
              (id,resource_id,identifier_type,identifier_value,normalized_value,namespace,source_type,source_instance,
               first_seen_at,last_seen_at,verification_status,evidence,valid_from,created_at,updated_at)
              VALUES (:iid,:rid,'ipv4',:ip,:ip,'s3','manual','isolated',clock_timestamp(),clock_timestamp(),
              'unverified','{}',clock_timestamp()-interval '1 second',clock_timestamp(),clock_timestamp())""",
                iid=iid,rid=rid,ip=TARGET)
        from uuid import UUID
        with settings.connect('runtime') as c, c.begin():
            sql(c,"SELECT monitoring.create_check(:cid,:rid,:actor,:key,CAST(:config AS jsonb))",
                cid=UUID(check_id),rid=rid,actor=UUID(login['id']),key=uuid4(),config=json.dumps(
                    dict(identifier_id=str(iid),namespace='s3',port=4443)))
            sql(c,"SELECT monitoring.set_enabled(:cid,:actor,:key,1,true)",
                cid=UUID(check_id),actor=UUID(login['id']),key=uuid4())
        with settings.connect('admin') as c, c.begin():
            sql(c, "UPDATE monitoring.schedule SET anchor_at=clock_timestamp()-interval '61 seconds', next_due_at=clock_timestamp()-interval '1 second'")
        payload = write(tmp_path/'targets-source.json',[dict(id=check_id,namespace='s3',ipv4=TARGET,port=4443)])
        run('sudo','-n','install','-o','root','-m','0644',str(payload),str(targets))
        env['LIVENET_MONITORING_TARGETS'] = str(targets)
        web_preflight(settings,web,binding,policy)
        with process(command,tmp_path/'web-controlled.log',env=env) as server:
            readiness(settings,binding,server.pid,cert)
            assert request('/api/v1/admin/operations')[0]['discovery']['state']=='READY'
            verify_monitoring(settings,binding,policy,value,host,payload,password_files['worker'],cert,tmp_path,env)
        assert server.returncode==0
        web_preflight(settings,web,binding,policy)
        with process(command,tmp_path/'web-restart.log',env=env) as server:
            readiness(settings,binding,server.pid,cert)
        assert server.returncode==0
        with settings.connect('admin') as c:
            assert not c.execute(text("""SELECT EXISTS (SELECT FROM network_control.operations
                        WHERE status IN ('reserved','in_flight','uncertain'))""")).scalar_one()
    finally:
        run(str(BINS/'pg_ctl'),'-D',str(data),'-m','fast','-w','stop')

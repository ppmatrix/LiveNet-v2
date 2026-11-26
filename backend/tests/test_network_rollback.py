"""Verified rollback bundle and blocked factory: no HTTPS bind or real network."""
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import json
import subprocess
import sys

import pytest
from sqlalchemy import event
from test_monitoring_storage import pg,store,sql,create,enable,leader,claim,WORKER
from test_discovery import prohibit_real_detection_sockets
from test_network_cutover import runtime_engine
from installation import Refused
from installation.rollback import build,verify,application,digest
from installation.network_runtime import select_mode


@pytest.fixture
def bundle(tmp_path):
    frontend=tmp_path/'assets';frontend.mkdir();(frontend/'index.html').write_text('<html>Isolated rollback assets</html>')
    (frontend/'app.js').write_text('/* synthetic build */')
    result=build(tmp_path/'rollback',frontend)
    return Path(result['directory']),result,frontend


def test_bundle_exact_closure_and_deterministic_private_manifest(bundle,tmp_path):
    root,result,frontend=bundle
    manifest=verify(root,result['manifest_sha256'])
    assert manifest['network_mode']=='blocked' and manifest['monitoring_started'] is False
    assert root.stat().st_mode & 0o777==0o700
    assert all(p.stat().st_mode & 0o777==0o600 for p in root.rglob('*') if p.is_file())
    assert not any(Path(p).suffix in {'.key','.crt','.dump','.log'} for p in manifest['files'])
    assert not any('state/' in p or 'discovery.json' in p for p in manifest['files'])
    second=build(tmp_path/'second',frontend)
    assert second['manifest_sha256']==result['manifest_sha256']


def test_tamper_extra_file_or_symlink_is_refused(bundle,tmp_path):
    root,result,_=bundle
    entry=root/'backend/app/discovery/routes.py';original=entry.read_bytes();entry.write_bytes(original+b'\n')
    with pytest.raises(Refused):verify(root,result['manifest_sha256'])
    entry.write_bytes(original)
    (root/'extra.py').write_text('unexpected')
    with pytest.raises(Refused):verify(root,result['manifest_sha256'])
    (root/'extra.py').unlink();(root/'frontend/linked').symlink_to(tmp_path,target_is_directory=True)
    with pytest.raises(Refused):verify(root,result['manifest_sha256'])


def test_launcher_is_self_contained_and_has_no_legacy_selector(bundle):
    root,_,_=bundle
    result=subprocess.run([sys.executable,'-B',str(root/'rollback_entry.py'),'--help'],capture_output=True,text=True,timeout=15)
    assert result.returncode==0 and '--manifest-sha256' in result.stdout
    assert '--mode' not in result.stdout
    assert not list(root.rglob('*.pyc'))


def test_rollback_factory_keeps_database_history_and_creates_no_worker(store,tmp_path,monkeypatch):
    s=store;e=runtime_engine(s)
    with s.pg.admin.begin() as c:sql(c,'UPDATE network_control.control SET paused=true')
    values=dict(s.pg.settings.values);values.update(environment='DEV',https=dict(origin='https://lab.test'),csrf_key_file='synthetic',frontend_dist=str(tmp_path))
    settings=SimpleNamespace(values=values)
    monkeypatch.setattr('installation.runtime.Settings.load',lambda _:settings)
    monkeypatch.setattr('installation.runtime.runtime_connection',lambda _:e.connect())
    monkeypatch.setattr('installation.runtime._secret',lambda _:'synthetic-key-at-least-thirty-two-characters')
    monkeypatch.setenv('LIVENET_NETWORK_CONFIG','must-not-be-read')
    monkeypatch.setenv('LIVENET_DISCOVERY_CONFIG','must-not-be-read')
    monkeypatch.setattr('app.discovery.worker.Worker.start',lambda _:pytest.fail('No legacy worker'))
    monkeypatch.setattr('app.discovery.controlled.ControlledWorker.start',lambda _:pytest.fail('No controlled worker in rollback'))
    from installation.monitoring_preflight import inspect,AFTER
    def fingerprint():
        with s.pg.admin.connect() as c:return inspect(c,expected_database='mon_disp_storage_test',expected_sid=s.pg.settings.values['database']['system_identifier'],expected_revisions=AFTER,runtime_role='mon_test_runtime')['fingerprints']
    before=fingerprint();seen=[]
    def trace(conn,cursor,statement,params,ctx,many):seen.append(statement.strip().split()[0].upper())
    event.listen(e,'before_cursor_execute',trace)
    try:
        app=application('synthetic',tmp_path)
        assert app.extensions['network_mode']=='blocked'
        assert app.config['NETWORK_ADMISSIONS_BLOCKED'] is True
        assert app.extensions['discovery']['worker'] is None
        assert app.extensions['inventory'].identifier_closer is not None
        assert app.extensions['discovery']['coordinator'].state=='BLOCKED'
    finally:event.remove(e,'before_cursor_execute',trace);e.dispose()
    assert set(seen)<={'SELECT','SET'} and fingerprint()==before


def test_rollback_refuses_unpaused_or_unknown_physical_reservations(store):
    s=store;e=runtime_engine(s)
    try:
        with pytest.raises(Refused,match='PAUSE'):select_mode(s.pg.settings,e.connect,None,rollback=True)
        # Make an unresolved operation in the disposable cluster only.
        c=create(s);enable(s,c['id']);owner=leader(s);claim(s,owner,c['id'])
        with s.pg.admin.begin() as db:sql(db,'UPDATE network_control.control SET paused=true')
        with pytest.raises(Refused,match='QUIESCENCE'):select_mode(s.pg.settings,e.connect,None,rollback=True)
    finally:e.dispose()


def test_verified_launcher_builds_blocked_app_without_binding_https(bundle,store,tmp_path,monkeypatch):
    from installation.rollback import launch
    s=store;root,result,_=bundle;e=runtime_engine(s)
    with s.pg.admin.begin() as db:sql(db,'UPDATE network_control.control SET paused=true')
    values=dict(s.pg.settings.values);values.update(environment='DEV',https=dict(origin='https://lab.test',bind='127.0.0.1',port=8443,certificate='preserved-cert',key='preserved-key'),csrf_key_file='synthetic',frontend_dist='unused-in-bundle')
    settings=SimpleNamespace(values=values)
    monkeypatch.setattr('installation.runtime.Settings.load',lambda _:settings)
    monkeypatch.setattr('installation.runtime.runtime_connection',lambda _:e.connect())
    monkeypatch.setattr('installation.runtime._secret',lambda _:'synthetic-key-at-least-thirty-two-characters')
    monkeypatch.setattr('app.dedicated._secret',lambda _:'synthetic-key')
    calls=[]
    def fake_https(bind,port,factory,cert,key):
        app=factory();assert app.extensions['network_mode']=='blocked'
        assert app.extensions['discovery']['worker'] is None
        calls.append((bind,port,cert,key))
    monkeypatch.setattr('installation.https.run_dev_https',fake_https)
    try:
        assert launch(root,'synthetic',result['manifest_sha256'])==0
        assert calls==[('127.0.0.1',8443,'preserved-cert','preserved-key')]
        assert launch(root,'synthetic','0'*64)==78 and len(calls)==1
    finally:e.dispose()

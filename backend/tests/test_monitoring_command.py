"""Command/configuration tests; no real monitoring process or TCP connections."""
import json
import signal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from installation import Refused
from installation.monitoring import MonitorSettings,monitor_serve


def config(tmp_path):
    password=tmp_path/'worker_password';password.write_text('test_only_worker_secret');password.chmod(0o600)
    value=dict(version=1,environment='DEV',database=dict(host='127.0.0.1',port=5432,name='isolated',system_identifier='12345',sslmode='disable',ca_file=None),
               worker_role='livenet_monitoring_worker',password_file=str(password),host_id=str(uuid4()))
    path=tmp_path/'monitoring.json';path.write_text(json.dumps(value));path.chmod(0o600)
    return path,value


def test_command_dispatch_is_independent_of_standard_settings(tmp_path,monkeypatch):
    from installation.__main__ import main
    monkeypatch.setattr('installation.__main__.Settings.load',lambda *a:(_ for _ in ()).throw(AssertionError('standard config forbidden')))
    called=[]
    monkeypatch.setattr('installation.monitoring.monitor_serve',lambda path:called.append(path) or 78)
    assert main(['monitor-serve','--config','test-only-path'])==78 and called==['test-only-path']


def test_private_worker_configuration_has_no_admin_runtime_credentials(tmp_path):
    path,value=config(tmp_path);settings=MonitorSettings.load(path)
    assert settings.values==value and 'password_files' not in settings.values


@pytest.mark.parametrize('change',[{'worker_role':'livenet_runtime'},{'admin_password_file':'not_allowed'},
                                 {'database':dict(host='127.0.0.1',port=5432,name='isolated',system_identifier=None,sslmode='disable',ca_file=None)},
                                 {'environment':'PROD'}])
def test_config_rejects_unpinned_or_excessive_credentials(tmp_path,change):
    path,value=config(tmp_path);path.write_text(json.dumps(value|change))
    with pytest.raises((Refused,TypeError)):MonitorSettings.load(path)


def test_configuration_must_be_private_and_keys_unique(tmp_path):
    path,value=config(tmp_path);path.chmod(0o644)
    with pytest.raises(ValueError):MonitorSettings.load(path)
    path.chmod(0o600);path.write_text('{"version":1,"version":1}')
    with pytest.raises(Refused):MonitorSettings.load(path)


def test_signals_request_cooperative_stop_and_are_restored(tmp_path,monkeypatch):
    path,value=config(tmp_path);handlers={};restored=[];stops=[]
    monkeypatch.setattr(MonitorSettings,'load',lambda *a:SimpleNamespace(values=value,connect=lambda:None))
    monkeypatch.setattr('installation.monitoring.binding_for', lambda invocation: {'invocation_id': invocation})
    monkeypatch.setattr('installation.monitoring.supervisor_ids', lambda: (1234, 1234))
    monkeypatch.setattr('installation.monitoring.client_for', lambda lease: object())
    monkeypatch.setenv('INVOCATION_ID', '1' * 32)
    def install(sig,handler):
        if callable(handler):handlers[sig]=handler;return 'old-handler'
        restored.append((sig,handler))
    monkeypatch.setattr('installation.monitoring.signal.signal',install)
    class FakeScheduler:
        def __init__(self,store,*a,**k):
            assert store.monitoring_lease is not None and store.monitoring_broker is not None
            assert store.monitoring_sql_fence
        def signal_stop(self):stops.append(True)
        def run(self):
            handlers[signal.SIGTERM](signal.SIGTERM,None)
            handlers[signal.SIGINT](signal.SIGINT,None)
            return 0
    monkeypatch.setattr('installation.monitoring.Scheduler',FakeScheduler)
    assert monitor_serve(str(path))==0 and len(stops)==2 and len(restored)==2


def test_import_and_https_startup_do_not_reference_scheduler():
    from pathlib import Path
    root=Path(__file__).resolve().parents[1]
    for name in ('app/__init__.py','installation/runtime.py','installation/https.py'):
        source=(root/name).read_text()
        assert 'Scheduler(' not in source and 'monitor_serve(' not in source

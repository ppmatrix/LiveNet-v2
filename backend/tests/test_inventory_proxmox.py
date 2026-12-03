"""Proxmox responses are simulated; PostgreSQL and portal authorization are real and disposable."""

from datetime import datetime
import json
from pathlib import Path
import ssl
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.inventory import proxmox
from app.inventory.models import Resource
from test_monitoring_storage import pg, sql, store
from test_security_rbac import ORIGIN, api, migrated, migrated_policy, password_hash


@pytest.fixture
def pilot(api, tmp_path, monkeypatch):
    s = api.s
    with s.pg.admin.begin() as connection:
        sql(connection, """UPDATE inventory.resources SET display_name='eceng-final',
            resource_type='virtual_machine' WHERE id=:id""", id=s.rid)
    config = tmp_path / 'proxmox.json'
    secret = tmp_path / 'token'
    secret.write_text('fictional-token-for-isolated-test\n')
    secret.chmod(0o400)
    ca = tmp_path / 'ca.crt'
    ca.write_bytes((Path(__file__).parent / 'fixtures/dev06-parsing-only-ca.crt').read_bytes())
    values = dict(resource_id=str(s.rid), origin='https://pve02.example.test:8006', node='pve02',
                  vmid=108, ca_file=str(ca), token_id='inventory@pve!read', token_secret_file=str(secret))
    config.write_text(json.dumps(values))
    api.app.config['PROXMOX_CONFIG_FILE'] = str(config)
    connect = Mock()
    monkeypatch.setattr(proxmox, 'HTTPSConnection', connect)
    connection = connect.return_value
    response = connection.getresponse.return_value
    response.status = 200
    response.read.return_value = json.dumps({'data': {
        'status': 'running', 'cpu': 0.125, 'mem': 2**30, 'maxmem': 2**32,
    }}).encode()
    client = api.login('isolated')
    path = f'/api/v1/inventory/resources/{s.rid}/proxmox'
    return client, path, config, values, connect, api


def test_only_bound_authorized_vm_is_collected(pilot, monkeypatch):
    client, path, config, values, connect, api = pilot
    assert api.app.test_client().get(path, base_url=ORIGIN).status_code == 401
    assert api.client.get(path, base_url=ORIGIN).status_code == 403
    with monkeypatch.context() as scoped:
        scoped.setattr(api.app.extensions['inventory'].access, 'read_scope', lambda _: Resource.id != api.s.rid)
        assert client.get(path, base_url=ORIGIN).status_code == 404
    config.write_text(json.dumps(values | {'resource_id': str(uuid4())}))
    assert client.get(path, base_url=ORIGIN).json == {'state': 'not_configured'}
    connect.assert_not_called()

    config.write_text(json.dumps(values))
    response = client.get(path, base_url=ORIGIN)
    assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
    data = response.json
    assert datetime.fromisoformat(data.pop('observed_at')).utcoffset().total_seconds() == 0
    assert data == dict(state='available', power_state='running', node='pve02', vmid=108,
                        cpu_percent=12.5, memory_bytes=2**30, memory_limit_bytes=2**32)
    assert connect.call_args.args == ('pve02.example.test', 8006)
    assert connect.call_args.kwargs['timeout'] == 3
    context = connect.call_args.kwargs['context']
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    connect.return_value.request.assert_called_once_with(
        'GET', '/api2/json/nodes/pve02/qemu/108/status/current',
        headers={'Accept': 'application/json', 'Authorization': 'PVEAPIToken=inventory@pve!read=fictional-token-for-isolated-test'})
    connect.return_value.close.assert_called_once()


@pytest.mark.parametrize('fault', ['timeout', 'certificate', 'redirect', 'denied', 'invalid_metrics', 'missing_secret'])
def test_failure_never_reports_a_stopped_vm(pilot, fault):
    client, path, config, values, connect, _ = pilot
    response = connect.return_value.getresponse.return_value
    if fault == 'timeout':
        connect.return_value.request.side_effect = TimeoutError()
    elif fault == 'certificate':
        connect.return_value.request.side_effect = ssl.SSLCertVerificationError()
    elif fault in ('redirect', 'denied'):
        response.status = 302 if fault == 'redirect' else 403
    elif fault == 'invalid_metrics':
        response.read.return_value = b'{"data":{"status":"stopped","cpu":0,"mem":false,"maxmem":1024}}'
    else:
        Path(values['token_secret_file']).unlink()
    result = client.get(path, base_url=ORIGIN)
    assert result.status_code == 200
    assert result.json == {'state': 'unavailable'}
    assert connect.call_count <= 1


def test_real_stopped_state_requires_a_valid_response(pilot):
    client, path, _, _, connect, _ = pilot
    response = connect.return_value.getresponse.return_value
    response.read.return_value = b'{"data":{"status":"stopped","cpu":0,"mem":0,"maxmem":4294967296}}'
    result = client.get(path, base_url=ORIGIN)
    assert result.json['power_state'] == 'stopped'

"""Standard candidate: real Unix PostgreSQL sessions, simulated TCP only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Lock, current_thread
from types import SimpleNamespace
from uuid import UUID, uuid4
import json
import os
import select
import subprocess
import sys

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from test_monitoring_storage import pg, store, sql
from test_discovery import policy, prohibit_real_detection_sockets
from test_security_api import password_hash, csrf, ORIGIN
from test_discovery_controlled import RawSocket
from app.discovery.controlled import ControlledWorker
from app.discovery.journal import JournalError
from installation.config import Settings
from installation.network_runtime import NetworkSettings, select_mode
from installation import Refused


@contextmanager
def unelected_process(f):
    program = """
import json,sys
from pathlib import Path
import psycopg
sock=Path(sys.argv[1])
assert sock.is_absolute() and str(sock).startswith('/tmp/')
with psycopg.connect(host=str(sock),dbname='mon_disp_storage_test',user='mon_test_runtime') as c:
    with c.cursor() as cur:
        cur.execute('SELECT current_database(),pg_backend_pid(),pg_try_advisory_lock(701030113)')
        db,pid,held=cur.fetchone()
        assert db=='mon_disp_storage_test' and held is False
        print(json.dumps(dict(held=held,pid=pid)),flush=True)
        sys.stdin.readline()
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(('PG', 'LIVENET_'))}
    process = subprocess.Popen([sys.executable, '-B', '-c', program, str(f.s.pg.sock)],
                               env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
    try:
        assert select.select([process.stdout], [], [], 10)[0], 'Child startup timeout'
        record = json.loads(process.stdout.readline())
        assert record['held'] is False
        yield record
    finally:
        try:
            _, error = process.communicate('done\n', timeout=5)
            assert process.returncode == 0, error
        finally:
            if process.poll() is None:
                # Only the child created immediately above, never a service.
                process.kill()
                process.wait(timeout=5)


@pytest.fixture
def candidate(store, tmp_path, monkeypatch, password_hash):
    from installation.runtime import create_standard_app
    s = store
    engine = create_engine(URL.create('postgresql+psycopg', username='mon_test_runtime',
                           host=str(s.pg.sock), database='mon_disp_storage_test'),
                           poolclass=NullPool, hide_parameters=True)
    lock = Lock()
    trace = SimpleNamespace(active=0, peak=0, hook=None, sockets=[])

    @event.listens_for(engine, 'connect')
    def opened(dbapi, record):
        with lock:
            trace.active += 1
            trace.peak = max(trace.peak, trace.active)

    @event.listens_for(engine, 'close')
    def closed(dbapi, record):
        with lock:
            trace.active -= 1

    @event.listens_for(engine, 'before_cursor_execute')
    def query(conn, cursor, statement, params, context, many):
        if trace.hook is not None:
            trace.hook(statement)

    values = dict(s.pg.settings.values, environment='DEV', state_dir=str(tmp_path/'operations'),
                  https=dict(origin=ORIGIN), csrf_key_file='synthetic',
                  frontend_dist=str(tmp_path))
    settings = Settings(values)
    original = Settings.connect
    monkeypatch.setattr(Settings, 'load', lambda _: settings)
    monkeypatch.setattr(Settings, 'connect',
                        lambda self, role: engine.connect() if self is settings and role == 'runtime'
                        else original(self, role))
    monkeypatch.setattr('installation.runtime._secret', lambda _: 'isolated-csrf-key-at-least-thirty-two-characters')
    namespace = tmp_path/'network.json'
    namespace.write_text(json.dumps(dict(version=1, mode='controlled', host_id=str(uuid4()), discovery_namespace='lab')))
    namespace.chmod(0o600)
    discovery = tmp_path/'discovery.json'
    discovery.write_text(json.dumps(policy(network_namespace='lab', concurrency=3, ports=[22], job_timeout=30).snapshot()))
    discovery.chmod(0o600)
    monkeypatch.setenv('LIVENET_NETWORK_CONFIG', str(namespace))
    monkeypatch.setenv('LIVENET_DISCOVERY_CONFIG', str(discovery))
    # Election, runtime pins, common registration and journal are real. Only
    # the automatic loop is suppressed; run_one is called explicitly in tests.
    monkeypatch.setattr(ControlledWorker, 'start', lambda self: self.acquire())
    app = create_standard_app('isolated')
    worker = app.extensions['discovery']['worker']
    def raw(*args):
        assert worker.coordinator.journal.read('attempt') == worker.coordinator.active_attempt
        sock = RawSocket()
        trace.sockets.append(sock)
        return sock
    worker.probe.socket_factory = raw
    with s.pg.admin.begin() as c:
        assert Path(sql(c, 'SHOW data_directory').scalar_one()) == s.pg.data
        assert sql(c, "SELECT rolconnlimit FROM pg_roles WHERE rolname='mon_test_runtime'").scalar_one() == 10
        sql(c, 'TRUNCATE security.login_throttles')
        sql(c, 'UPDATE security.local_users SET password_hash=:h WHERE id=:id', h=password_hash, id=s.actor)
    client = app.test_client()
    token = csrf(client)
    assert client.post('/api/v1/auth/login', base_url=ORIGIN,
                       json=dict(login='isolated', password='offline-api-password'),
                       headers={'Origin': ORIGIN, 'X-CSRF-Token': token}).status_code == 200
    trace.peak = trace.active
    yield SimpleNamespace(s=s, engine=engine, trace=trace, app=app, worker=worker,
                          client=client, settings=settings)
    trace.hook = None
    worker.close()
    engine.dispose()
    assert trace.active == 0


def enqueue(f, target='10.42.0.20-10.42.0.25'):
    from app.inventory.access import InventoryIdentity
    return UUID(f.worker.coordinator.submit(target, InventoryIdentity(f.s.actor))['id'])


def test_standard_candidate_rejects_eight_without_rewriting_policy(candidate):
    f = candidate
    p = policy(network_namespace='lab', concurrency=8)
    before = p.snapshot()
    with pytest.raises(Refused, match='NETWORK_DISCOVERY_DATABASE_BUDGET'):
        select_mode(f.settings, f.engine.connect, p, NetworkSettings('controlled', uuid4(), 'lab'))
    assert p.snapshot() == before and not f.trace.sockets


def test_nine_physical_connections_with_four_http_three_targets_and_coordinator(candidate):
    f = candidate
    job = enqueue(f)
    targets, http, coordinator = Event(), Event(), Event()
    release = Event()
    lock = Lock()
    counts = dict(targets=0, http=0)
    def hold(statement):
        name = current_thread().name
        if name.startswith('discovery-target') and 'network_control.reserve_operation' in statement:
            with lock:
                counts['targets'] += 1
                if counts['targets'] == 3:
                    targets.set()
            assert release.wait(15)
        elif name.startswith('budget-http') and 'FROM inventory.resources' in statement:
            with lock:
                counts['http'] += 1
                if counts['http'] == 4:
                    http.set()
            assert release.wait(15)
        elif name.startswith('budget-coordinator') and targets.is_set() and 'FROM discovery.jobs' in statement:
            coordinator.set()
            assert release.wait(15)
    f.trace.hook = hold
    cookies = list(f.client._cookies.values())
    def get_resource():
        client = f.app.test_client()
        for cookie in cookies:
            client.set_cookie(cookie.key, cookie.value, domain=cookie.domain, secure=cookie.secure)
        return client.get('/api/v1/inventory/resources/'+str(f.s.rid), base_url=ORIGIN).status_code
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='budget-coordinator') as jobs, \
         ThreadPoolExecutor(max_workers=4, thread_name_prefix='budget-http') as requests:
        running = jobs.submit(f.worker.run_one)
        responses = []
        try:
            assert targets.wait(10)
            responses = [requests.submit(get_resource) for _ in range(4)]
            assert http.wait(10) and coordinator.wait(10)
            with f.s.pg.admin.connect() as c:
                assert sql(c, "SELECT count(*) FROM pg_stat_activity WHERE usename='mon_test_runtime'").scalar_one() == 9
            assert f.trace.active == 9 and f.trace.peak == 9
            # One losing startup uses the explicitly budgeted tenth slot. It
            # cannot become a second producer; a further login is refused.
            with unelected_process(f):
                with f.s.pg.admin.connect() as c:
                    assert sql(c, "SELECT count(*) FROM pg_stat_activity WHERE usename='mon_test_runtime'").scalar_one() == 10
                with pytest.raises(DBAPIError):
                    f.engine.connect()
        finally:
            release.set()
        assert running.result(timeout=15)
        assert [r.result(timeout=10) for r in responses] == [200]*4
    f.trace.hook = None
    assert f.trace.peak == 9 and f.trace.active == 1
    assert f.worker.repository.job(job)['status'] == 'completed'
    assert len(f.trace.sockets) == 6 and all(s.connects == 1 and s.closed for s in f.trace.sockets)
    assert f.worker.coordinator.journal.read('attempt') is None
    with f.s.pg.admin.connect() as c:
        assert sql(c, "SELECT count(*) FROM network_control.operations WHERE status IN ('reserved','in_flight','uncertain')").scalar_one() == 0


def test_connection_exhaustion_after_t1_blocks_without_socket_or_replay(candidate, monkeypatch):
    f = candidate
    job = enqueue(f, '10.42.0.20/32')
    store = f.worker.network_controller.store
    original = store.write
    held = []
    fired = []
    def write(phase, **params):
        if phase == 'T2' and not fired:
            fired.append(True)
            # Persistent leader plus nine real sessions exhausts the role.
            held.extend(f.engine.connect() for _ in range(9))
        return original(phase, **params)
    monkeypatch.setattr(store, 'write', write)
    try:
        with pytest.raises(DBAPIError) as error:
            f.worker.run_one()
        # libpq startup failures do not always expose a SQLSTATE in psycopg.
        assert 'too many connections for role "mon_test_runtime"' in str(error.value.orig)
        assert f.trace.active == 10 and not f.trace.sockets
    finally:
        for c in held:
            c.close()
    assert f.worker.coordinator.state == 'BLOCKED'
    assert f.worker.coordinator.journal.read('attempt') is not None
    with pytest.raises(Exception):
        f.worker.run_one()
    assert not f.trace.sockets and f.worker.repository.job(job)['status'] == 'running'
    with f.s.pg.admin.connect() as c:
        assert sql(c, "SELECT count(*) FROM network_control.operations WHERE status IN ('reserved','uncertain')").scalar_one() == 1


def test_second_standard_instance_cannot_overlap_or_replace_owner(candidate):
    from installation.runtime import create_standard_app
    f = candidate
    owner = f.worker.coordinator.journal.read('owner')
    # start() is synchronous only in this fixture: the production loop catches
    # this failure and closes its unelected connection in its finally block.
    original = ControlledWorker.acquire
    def acquire_and_close_on_failure(self):
        try:
            return original(self)
        except BaseException:
            self.close()
            raise
    from unittest.mock import patch
    with patch.object(ControlledWorker, 'acquire', acquire_and_close_on_failure):
        with pytest.raises(JournalError, match='leadership_unavailable'):
            create_standard_app('isolated')
    with f.s.pg.admin.connect() as c:
        assert sql(c, "SELECT count(*) FROM network_control.instances WHERE domain='discovery'").scalar_one() == 1
        assert sql(c, "SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND granted AND classid=0 AND objid=701030113").scalar_one() == 1
    assert f.worker.coordinator.journal.read('owner') == owner and not f.trace.sockets
    assert f.trace.active == 1


def test_independent_process_cannot_take_existing_discovery_leadership(candidate):
    f = candidate
    with unelected_process(f):
        with f.s.pg.admin.connect() as c:
            assert sql(c, "SELECT count(*) FROM pg_stat_activity WHERE usename='mon_test_runtime'").scalar_one() == 2
    assert f.worker.coordinator.state == 'READY' and not f.trace.sockets
    with f.s.pg.admin.connect() as c:
        assert sql(c, "SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND granted AND classid=0 AND objid=701030113").scalar_one() == 1

"""Pilot against disposable PostgreSQL, with real TCP only in a private namespace."""
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
import errno
import http.client
import json
import os
import signal
import socket
import subprocess
from threading import Event
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy.engine import RootTransaction

from app.discovery.service import LEADER_KEY
from app.discovery.controlled import _AttemptAuthority
from app import create_app
from app.monitoring.worker import Scheduler, process_identity
from app.network_control.controller import Blocked, Endpoint
from app.network_control.recovery import LocalProcessVerifier, ProcessIdentity
from app.network_control.store import CommitUncertain, PostgresStore
from installation import Refused
from installation.monitoring_pilot import PilotStore, load_config, monitor_pilot
from test_monitoring_storage import WORKER, create, discovery_job, enable, pg, sql, store
from test_monitoring_worker import Raw, due, finish
from test_dev_https import application, certificates, servers
from test_discovery import policy
from test_discovery_controlled import RawSocket, controlled, submit


SOURCE = Path(__file__).resolve().parents[1]
EXAMPLE = SOURCE.parent / 'infra/dedicated/monitoring-dev/pilot/monitoring.example.json'
TARGET = Endpoint('lab', '10.42.0.9', 443)


@pytest.fixture(scope='module')
def pilot_profile(pg):
    script = (SOURCE / 'installation/sql/monitoring_pilot.sql').read_text()
    with pg.admin.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
        c.connection.driver_connection.execute(script)


@pytest.fixture
def pilot(pilot_profile, store, controlled):
    check = UUID(create(store, port=443)['id'])
    enable(store, check)
    due(store, check)
    schedulers = []
    host_id = uuid4()

    def make(*, allowed=None, socket_factory=None, host=host_id, **kwargs):
        if allowed is None:
            allowed = {check: TARGET}
        storage = PilotStore(lambda: store.connect(WORKER), allowed, host)
        worker = Scheduler(storage, host,
                           socket_factory=socket_factory or (lambda *_: Raw()),
                           prepare_leader=storage.prepare_leader, **kwargs)
        schedulers.append(worker)
        return worker

    yield SimpleNamespace(store=store, check=check, make=make, host=host_id, controlled=controlled)
    for worker in schedulers:
        worker.close()


@pytest.fixture
def running(pilot):
    discovery = pilot.controlled.make(host_id=pilot.host)
    discovery.acquire()
    pilot.discovery = discovery
    return pilot


def test_config_is_explicit_and_defaults_to_refusal(tmp_path):
    config = json.loads(EXAMPLE.read_text())
    file = tmp_path / 'monitoring.json'

    def load():
        if file.exists():
            file.chmod(0o600)
        file.write_text(json.dumps(config))
        file.chmod(0o400)
        return load_config(str(file))

    _, allowed = load()
    assert list(allowed.values()) == [TARGET]
    config['allowed_checks'][0]['ipv4'] = '8.8.8.8'
    with pytest.raises(Refused, match='MON_PILOT_CHECK'):
        load()
    config['allowed_checks'] = []
    with pytest.raises(Refused, match='MON_PILOT_CHECKS'):
        load()


def test_shared_allowlist_used_by_pilot_and_rejects_writable_file(tmp_path, monkeypatch):
    from app.monitoring import targets

    config = json.loads(EXAMPLE.read_text())
    allowlist = tmp_path / 'targets.json'
    allowlist.write_text(json.dumps(config.pop('allowed_checks')))
    allowlist.chmod(0o644)
    config['allowed_checks_file'] = str(allowlist)
    file = tmp_path / 'monitoring.json'
    file.write_text(json.dumps(config))
    file.chmod(0o400)
    fstat = os.fstat

    def treat_as_root_owned(fd):
        info = fstat(fd)
        owner = 0 if info.st_ino == allowlist.stat().st_ino else info.st_uid
        return SimpleNamespace(st_mode=info.st_mode, st_uid=owner, st_size=info.st_size)

    monkeypatch.setattr(targets.os, 'fstat', treat_as_root_owned)
    authorized = load_config(str(file))[1]
    assert targets.load_targets(str(allowlist)) == {check:(e.namespace,e.ipv4,e.port) for check,e in authorized.items()}
    allowlist.chmod(0o664)
    with pytest.raises(Refused, match='MON_PILOT_CHECK'):
        load_config(str(file))


def test_authorized_check_is_recorded_without_candidate_dependencies(running):
    store, check, make = running.store, running.check, running.make
    raw = Raw()
    worker = make(socket_factory=lambda *_: raw)
    worker.start()
    assert getattr(worker.store, 'monitoring_broker', None) is None
    assert getattr(worker.store, 'monitoring_lease', None) is None
    assert worker.tick() == 1
    finish(worker)
    assert raw.calls == 1 and raw.closed and worker.close()
    with store.pg.admin.connect() as c:
        assert sql(c, 'SELECT check_id,technical_code FROM monitoring.results').one() == (check, 'connected')
        assert sql(c, 'SELECT closure_proof FROM network_control.operations').scalar_one() == 'socket_closed'
    fresh = make()
    fresh.start()
    assert fresh.epoch > worker.epoch and fresh.tick() == 0


def test_continuous_loop_uses_schedule_and_clean_restart_does_not_replay(running):
    store, check = running.store, running.check
    disabled = UUID(create(store, port=22)['id'])
    allowed = {check: TARGET, disabled: Endpoint('lab', '10.42.0.9', 22)}

    def recorded():
        with store.pg.admin.connect() as c:
            return sql(c, 'SELECT check_id,sequence,technical_code FROM monitoring.results ORDER BY sequence').all()

    def wait_for_count(count):
        end = time.monotonic() + 8
        while time.monotonic() < end:
            if len(recorded()) >= count:
                return
            time.sleep(.05)
        pytest.fail(f'Timed out waiting for {count} persisted results')

    with ThreadPoolExecutor(max_workers=1) as loop:
        first = running.make(allowed=allowed)
        future = loop.submit(first.run)
        try:
            wait_for_count(1)
            with store.pg.admin.connect() as c:
                assert sql(c, """SELECT extract(epoch FROM next_due_at-last_slot)
                    FROM monitoring.schedule WHERE check_id=:id""", id=check).scalar_one() == 60
            # Move the disposable schedule to simulate time between occurrences.
            due(store, check)
            wait_for_count(2)
        finally:
            first.signal_stop()
            assert future.result(timeout=10) == 0

        second = running.make(allowed=allowed)
        second.start()
        try:
            assert second.epoch > first.epoch and second.tick() == 0
        finally:
            assert second.close()
    assert recorded() == [(check, 1, 'connected'), (check, 2, 'connected')]
    assert running.discovery.guard() and running.discovery.coordinator.state == 'READY'


def test_manual_entrypoint_stops_on_sigterm(running, monkeypatch):
    store, check = running.store, running.check
    settings = SimpleNamespace(connect=lambda: store.connect(WORKER), values={'host_id': str(running.host)})
    monkeypatch.setattr('installation.monitoring_pilot.load_config', lambda _: (settings, {check: TARGET}))
    raw = Raw()
    monkeypatch.setattr('app.monitoring.tcp.socket.socket', lambda *_: raw)
    tick = Scheduler.tick

    def stop_after_work(scheduler):
        assert tick(scheduler) == 1
        done, pending = wait(tuple(scheduler.futures), timeout=5)
        assert not pending
        for future in done:
            future.result()
        signal.raise_signal(signal.SIGTERM)

    monkeypatch.setattr(Scheduler, 'tick', stop_after_work)
    assert monitor_pilot('isolated fixture') == 0
    assert raw.calls == 1 and raw.closed
    with store.pg.admin.connect() as c:
        assert sql(c, "SELECT status FROM network_control.instances WHERE domain='monitoring'").scalar_one() == 'closed'


def test_kernel_tcp_and_https_with_controlled_discovery(pilot, servers, certificates):
    outer = os.getenv('LIVENET_PILOT_OUTER_NETNS')
    if not outer:
        pytest.skip('run with a disposable network namespace')
    assert outer != os.readlink('/proc/self/ns/net')
    store, check, make = pilot.store, pilot.check, pilot.make
    discovery = pilot.controlled.make(policy(network_namespace='lab',ports=[443]), socket.socket,
                                     host_id=pilot.host)
    discovery.acquire()
    app = create_app('testing')
    app.extensions['discovery']['worker'] = discovery
    server = servers(app)

    def health():
        conn = http.client.HTTPSConnection('127.0.0.1', server.port, context=certificates[1], timeout=3)
        try:
            conn.request('GET', '/api/v1/health')
            response = conn.getresponse()
            assert response.status == 200 and json.loads(response.read())['status'] == 'ok'
        finally:
            conn.close()

    with socket.socket() as listener, socket.socket() as discovery_listener:
        listener.bind((TARGET.ipv4, TARGET.port))
        listener.listen(1)
        listener.settimeout(4)
        discovery_listener.bind(('10.42.0.10', TARGET.port))
        discovery_listener.listen(2)
        discovery_listener.settimeout(4)
        worker = make(socket_factory=socket.socket)
        worker.start()
        assert worker.tick() == 1
        first_job = submit(pilot.controlled, discovery, '10.42.0.10/32')
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(discovery.run_one)
            health()
            assert future.result(timeout=8)
        client, _ = listener.accept()
        with client:
            client.settimeout(4)
            assert client.recv(1) == b''
        finish(worker)
        discovery_listener.accept()[0].close()
        assert pilot.controlled.repo.job(first_job)['observations'][0]['outcome'] == 'responded'
        assert worker.close()
        health()
        assert discovery.coordinator.state == 'READY'
        assert discovery.guard()
        second_job = submit(pilot.controlled, discovery, '10.42.0.10/32')
        assert discovery.run_one()
        discovery_listener.accept()[0].close()
        assert pilot.controlled.repo.job(second_job)['observations'][0]['outcome'] == 'responded'
    with store.pg.admin.connect() as c:
        assert sql(c, 'SELECT check_id,technical_code FROM monitoring.results').one() == (check, 'connected')


def test_coexistence_shares_endpoint_and_ten_slots(pilot):
    entered, release = Event(), Event()
    def pending(*_):
        raw = RawSocket(errno.EINPROGRESS, action=lambda endpoint: entered.set())
        raw.getsockopt = lambda *_: 0
        return raw

    d = pilot.controlled.make(policy(network_namespace='lab', ports=[443], concurrency=8,
                                     target_timeout=5, job_timeout=20), pending, host_id=pilot.host)
    d.acquire()
    d.probe.select_ready = lambda r,w,x,timeout: ([],w,[]) if release.wait(timeout) else ([],[],[])
    more = UUID(create(pilot.store, port=22)['id'])
    enable(pilot.store, more)
    due(pilot.store, more)
    extra = Endpoint(TARGET.namespace, TARGET.ipv4, 22)
    w = pilot.make(allowed={pilot.check: TARGET, more: extra})
    w.start()
    permit = w.controller.claim_monitoring(pilot.check)
    assert permit is not None
    assert w.controller.claim_monitoring(more) is not None
    # An active Monitoring reservation makes the same endpoint unavailable.
    conflict = submit(pilot.controlled, d)
    assert d.run_one()
    assert not entered.is_set()
    obs, = pilot.controlled.repo.job(conflict)['observations']
    assert obs['outcome'] == 'error' and d.coordinator.state == 'READY'

    identifier = submit(pilot.controlled, d, '10.42.0.20-10.42.0.28')
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(d.run_one)
        try:
            if not entered.wait(5):
                assert future.result(timeout=2)
                pytest.fail(f'Discovery did not open a socket: {pilot.controlled.repo.job(identifier)}')
            deadline = time.monotonic() + 4
            while True:
                with pilot.store.pg.admin.connect() as c:
                    slots = sql(c, """SELECT domain,count(*) FROM network_control.operations
                        WHERE status IN ('reserved','in_flight','uncertain') GROUP BY 1 ORDER BY 1""").all()
                if slots == [('discovery',8),('monitoring',2)]:
                    break
                assert time.monotonic() < deadline, slots
                time.sleep(.05)
            endpoint = Endpoint('lab', '10.42.0.28', 443)
            authority = _AttemptAuthority(d.coordinator, identifier, endpoint, lambda: False, d.guard)
            assert d.network_controller.reserve_discovery(identifier, endpoint, authority) is None
        finally:
            release.set()
        assert future.result(timeout=10)
    assert pilot.controlled.repo.job(identifier)['status'] == 'completed'
    assert w.close()


def test_other_check_ignored_and_wrong_port_does_not_block_monitoring(running):
    store, check, make = running.store, running.check, running.make
    ignore = make(allowed={uuid4(): TARGET})
    ignore.start()
    assert ignore.tick() == 0 and ignore.close()
    worker = make(allowed={check: Endpoint('lab', '10.42.0.9', 22)},
                  socket_factory=lambda *_: pytest.fail('unauthorized socket'))
    worker.start()
    assert worker.tick() == 0
    # Simulate the target changing after the scheduler read but before T1.
    assert worker.controller.claim_monitoring(check) is None
    assert worker.state == 'READY' and worker.close()
    with store.pg.admin.connect() as c:
        assert sql(c, 'SELECT count(*) FROM monitoring.runs').scalar_one() == 0
        assert sql(c, 'SELECT count(*) FROM network_control.operations').scalar_one() == 0
    with store.connect(WORKER) as c:
        assert sql(c, """SELECT has_function_privilege(current_user,
                    'monitoring.claim_occurrence(uuid,uuid,uuid,uuid)', 'EXECUTE')""").scalar_one() is False

    other = UUID(create(store, port=22)['id'])
    enable(store, other)
    due(store, other)
    endpoint = Endpoint('lab', '10.42.0.9', 22)
    worker = make(allowed={check: endpoint, other: endpoint})
    worker.start()
    assert worker.tick() == 1
    finish(worker)
    assert worker.close()
    with store.pg.admin.connect() as c:
        assert sql(c, 'SELECT check_id FROM monitoring.results').scalars().all() == [other]


def test_legacy_leader_or_unknown_blocks_pilot(pilot):
    with pilot.store.connect() as c:
        assert sql(c, 'SELECT pg_try_advisory_lock(:k)', k=LEADER_KEY).scalar_one()
        worker = pilot.make()
        with pytest.raises(Refused, match='MON_PILOT_DISCOVERY_NOT_CONTROLLED'):
            worker.start()
        worker.close()
    discovery_job(pilot.store)
    worker = pilot.make()
    with pytest.raises(Refused, match='MON_PILOT_DISCOVERY_NOT_CONTROLLED'):
        worker.start()


def test_wrong_host_or_lost_discovery_instance_lock_is_unknown(running):
    worker = running.make(host=uuid4())
    with pytest.raises(Refused, match='MON_PILOT_DISCOVERY_NOT_CONTROLLED'):
        worker.start()
    worker.close()
    discovery = running.discovery
    with discovery.leader_connection as c:
        sql(c, "SELECT pg_advisory_unlock(hashtextextended('MON/instance/'||CAST(:id AS text),0))",
            id=discovery.network_controller.instance)
        worker = running.make()
        with pytest.raises(Refused, match='MON_PILOT_DISCOVERY_NOT_CONTROLLED'):
            worker.start()


def test_loss_of_controlled_discovery_after_commit_prevents_socket(running):
    worker = running.make()
    worker.start()
    permit = worker.controller.claim_monitoring(running.check)
    assert permit is not None
    running.discovery.close()
    with pytest.raises(Blocked, match='NETWORK_CONFIRMATION_FAILED'):
        worker.controller.execute(permit, lambda: pytest.fail('socket created without controlled Discovery'))


def test_uncertain_commit_keeps_reservation_until_explicit_recovery(running, monkeypatch):
    store, make = running.store, running.make
    worker = make(socket_factory=lambda *_: pytest.fail('permit after uncertain commit'))
    # A registered disposable child provides real kernel process identity.
    with subprocess.Popen(['/usr/bin/sleep', '30']) as child:
        stat = Path(f'/proc/{child.pid}/stat').read_text()
        child_identity = dict(process_identity(), pid=child.pid, start_ticks=int(stat.rsplit(')', 1)[1].split()[19]))
        worker.identity_factory = lambda: child_identity
        worker.start()
        commit = RootTransaction.commit

        def lost(tx):
            commit(tx)
            raise OSError('lost COMMIT response')

        original = worker.store.write

        def inject(phase, **params):
            if phase != 'T1':
                return original(phase, **params)
            with monkeypatch.context() as scope:
                scope.setattr(RootTransaction, 'commit', lost)
                return original(phase, **params)

        monkeypatch.setattr(worker.store, 'write', inject)
        with pytest.raises(CommitUncertain, match='T1'):
            worker.tick()
        assert not worker.futures and not worker.close()
        with store.pg.admin.connect() as c:
            assert sql(c, 'SELECT status,started_at FROM network_control.operations').one() == ('reserved', None)
        fresh = make()
        with pytest.raises(Exception, match='PREVIOUS_OWNER_UNRESOLVED'):
            fresh.start()
        fresh.close()
        proof = ProcessIdentity(worker.instance, worker.host_id, child_identity['boot_id'],
                                child.pid, child_identity['start_ticks'])
        verifier = LocalProcessVerifier(worker.host_id)
        admin = PostgresStore(lambda: store.connect('mon_test_admin'))
        plan = uuid4()
        with pytest.raises(RuntimeError, match='UNPROVEN'):
            admin.recover(plan, proof, verifier)
        child.terminate()
        child.wait(timeout=5)
        assert admin.recover(plan, proof, verifier) == 'RECOVERED'
        assert admin.recover(plan, proof, verifier) == 'ALREADY_CLEAN'
    worker = make()
    worker.start()
    assert worker.tick() == 0


def test_drain_timeout_preserves_reservation_while_socket_survives(running):
    store, make = running.store, running.make
    entered, release = Event(), Event()

    class HoldClose(Raw):
        def close(self):
            entered.set()
            if not release.wait(8):
                raise RuntimeError('test socket still open')
            super().close()

    raw = HoldClose()
    worker = make(socket_factory=lambda *_: raw)
    worker.start()
    assert worker.tick() == 1
    try:
        assert entered.wait(5) and not worker.close(timeout=0)
        with pytest.raises(Blocked, match='MON_NOT_READY'):
            worker.tick()
        assert not raw.closed
        with store.pg.admin.connect() as c:
            assert sql(c, 'SELECT status,closure_proof FROM network_control.operations').one() == ('in_flight', None)
    finally:
        release.set()
        _, pending = wait(tuple(worker.futures), timeout=8)
        assert not pending and raw.closed

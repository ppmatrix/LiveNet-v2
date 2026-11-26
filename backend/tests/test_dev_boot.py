"""Boot checks use fixtures or disposable PostgreSQL with Unix sockets only."""
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4
import json
import subprocess

import pytest
from sqlalchemy.exc import OperationalError

from app.monitoring.worker import process_identity
from installation import Refused
from installation import dev_boot
from test_monitoring_pilot import pilot_profile
from test_monitoring_storage import claim, create, enable, leader, pg, sql, store

BOOT = Path(__file__).resolve().parents[2] / 'infra/dedicated/monitoring-dev/boot'


def test_egress_creates_only_when_absent_then_checks_kernel(monkeypatch):
    expected = (BOOT / 'egress.nft').read_text()
    events = []
    catalog = [{'metainfo': {}}, {'table': {'family': 'ip', 'name': 'docker'}}]

    def nft(*args, source=None):
        events.append((args, source))
        if args == ('-j', 'list', 'tables'):
            return json.dumps({'nftables': catalog})
        if args == ('-f', '-'):
            assert source == f'create table inet {dev_boot.TABLE}\n{expected}'
            catalog.append({'table': {'family': 'inet', 'name': dev_boot.TABLE}})
            return ''
        assert args == ('-s', 'list', 'table', 'inet', dev_boot.TABLE)
        return expected

    monkeypatch.setattr(dev_boot, 'nft', nft)
    dev_boot.egress(BOOT / 'egress.nft', restore=True)
    dev_boot.egress(BOOT / 'egress.nft', restore=True)
    dev_boot.egress(BOOT / 'egress.nft')
    assert [args for args, _ in events].count(('-f', '-')) == 1
    assert catalog[1] == {'table': {'family': 'ip', 'name': 'docker'}}


def test_egress_divergence_is_never_overwritten(monkeypatch):
    def nft(*args, source=None):
        assert source is None
        if args == ('-j', 'list', 'tables'):
            return json.dumps({'nftables': [{'metainfo': {}}, {
                'table': {'family': 'inet', 'name': dev_boot.TABLE}}]})
        return f'table inet {dev_boot.TABLE} {{\n}}'

    monkeypatch.setattr(dev_boot, 'nft', nft)
    with pytest.raises(Refused, match='DEV_EGRESS_DIVERGED'):
        dev_boot.egress(BOOT / 'egress.nft', restore=True)


def test_missing_postgres_exhausts_readiness_without_proceeding(monkeypatch):
    clock = iter((0, 1, 41))
    monkeypatch.setattr(dev_boot.time, 'monotonic', lambda: next(clock))
    monkeypatch.setattr(dev_boot.time, 'sleep', lambda _: None)

    def offline(_):
        raise OperationalError(None, None, RuntimeError('PostgreSQL offline'))

    monkeypatch.setattr(dev_boot, 'runtime_connection', offline)
    with pytest.raises(Refused, match='DEV_POSTGRES_NOT_READY'):
        dev_boot.wait_database(None)


@pytest.mark.parametrize('domain', ['discovery', 'monitoring'])
def test_clean_previous_boot_can_be_recovered_and_elects_new_epoch(store, domain):
    previous = leader(store, domain)
    binding = SimpleNamespace(host_id=previous.host)
    with pytest.raises(Refused, match='DEV_PREVIOUS_SESSION_UNRESOLVED'):
        dev_boot.recover_idle(store.pg.settings, binding, domain)
    previous.connection.close()
    # The fixture registered an old boot. Recovery verifies the actual host boot
    # and the absence of the previous database session and pending operations.
    dev_boot.recover_idle(store.pg.settings, binding, domain)
    dev_boot.recover_idle(store.pg.settings, binding, domain)
    current = leader(store, domain)
    assert current.epoch > previous.epoch
    with store.pg.admin.connect() as c:
        assert sql(c, 'SELECT status FROM network_control.instances WHERE id=:id', id=previous.id).scalar_one() == 'closed'
        assert sql(c, 'SELECT count(*) FROM network_control.recovery_receipts').scalar_one() == 1
        assert sql(c, 'SELECT count(*) FROM monitoring.results').scalar_one() == 0


def test_boot_recovery_preserves_uncertain_reservations(store):
    previous = leader(store)
    check = create(store)
    check_id = UUID(check['id'])
    enable(store, check_id)
    _, _, operation = claim(store, previous, check_id)
    with store.pg.admin.begin() as c:
        sql(c, "UPDATE network_control.operations SET status='uncertain' WHERE id=:id", id=operation)
    previous.connection.close()
    with pytest.raises(Refused, match='DEV_RESERVATIONS_REQUIRE_RECOVERY'):
        dev_boot.recover_idle(store.pg.settings, SimpleNamespace(host_id=previous.host), 'monitoring')
    with store.pg.admin.connect() as c:
        assert sql(c, 'SELECT status FROM network_control.operations WHERE id=:id', id=operation).scalar_one() == 'uncertain'
        assert sql(c, 'SELECT count(*) FROM network_control.recovery_receipts').scalar_one() == 0


def test_boot_recovery_preserves_discovery_journal(store):
    previous = leader(store, 'discovery')
    previous.connection.close()
    journal = dev_boot.journal_for(store.pg.settings)
    try:
        journal.acquire()
        journal.write('attempt', job_id=str(uuid4()), policy_sha256='a'*64)
    finally:
        journal.release()
    try:
        with pytest.raises(Refused, match='DEV_DISCOVERY_JOURNAL_REQUIRES_RECOVERY'):
            dev_boot.recover_idle(store.pg.settings, SimpleNamespace(host_id=previous.host), 'discovery')
        assert (journal.directory/'attempt.json').is_file()
    finally:
        (journal.directory/'attempt.json').unlink()


def test_web_readiness_requires_live_controlled_leader_for_main_pid(pilot_profile, store, monkeypatch):
    from io import BytesIO
    settings = dev_boot.Settings(dict(store.pg.settings.values, https={'certificate': 'isolated-fixture'}))
    boot = UUID(Path('/proc/sys/kernel/random/boot_id').read_text().strip())
    controlled = leader(store, 'discovery', identity={'boot_id': boot, 'pid': 12345, 'start_ticks': 1})

    def open_health(url, *, timeout):
        assert url == dev_boot.ORIGIN + '/api/v1/health'
        response = BytesIO(b'{"status":"ok"}')
        response.status = 200
        return response

    def once(predicate, reason, **_):
        if not predicate():
            raise Refused(reason)

    monkeypatch.setattr(dev_boot.ssl, 'create_default_context', lambda **_: object())
    monkeypatch.setattr(dev_boot, 'build_opener', lambda *_: SimpleNamespace(open=open_health))
    monkeypatch.setattr(dev_boot, 'wait_for', once)
    binding = SimpleNamespace(host_id=controlled.host)
    dev_boot.web_ready(settings, binding, 12345)
    with pytest.raises(Refused, match='DEV_DISCOVERY_NOT_READY'):
        dev_boot.web_ready(settings, binding, 12346)
    controlled.connection.close()
    with pytest.raises(Refused, match='DEV_DISCOVERY_NOT_READY'):
        dev_boot.web_ready(settings, binding, 12345)


def test_same_boot_restart_requires_process_death(store):
    # An owner cannot be recovered simply because its PostgreSQL session ended.
    with subprocess.Popen(['/usr/bin/sleep', '30']) as child:
        try:
            stat = Path(f'/proc/{child.pid}/stat').read_text().rsplit(') ', 1)[1].split()
            previous = leader(store, identity=dict(process_identity(), pid=child.pid, start_ticks=int(stat[19])))
            binding = SimpleNamespace(host_id=previous.host)
            previous.connection.close()
            with pytest.raises(RuntimeError, match='NETWORK_PHYSICAL_IDENTITY_UNPROVEN'):
                dev_boot.recover_idle(store.pg.settings, binding, 'monitoring')
        finally:
            child.terminate()
            child.wait(timeout=5)
    dev_boot.recover_idle(store.pg.settings, binding, 'monitoring')
    replacement = leader(store)
    assert replacement.epoch > previous.epoch

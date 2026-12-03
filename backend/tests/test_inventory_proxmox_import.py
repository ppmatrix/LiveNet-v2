"""Proxmox HTTP is doubled; RBAC, approval, grants and Map use disposable PostgreSQL."""

import json
from uuid import uuid4

import pytest

from app.inventory import proxmox
from app.inventory.models import Resource
from installation.admin import grant_inventory_map
from test_inventory_proxmox import pilot
from test_monitoring_storage import create, pg, sql, store
from test_security_api import csrf
from test_security_rbac import ORIGIN, api, migrated, migrated_policy, password_hash


ROOT = "/api/v1/inventory"
VM108 = dict(vmid=108, name="eceng-final", node="pve02")
VM109 = dict(vmid=109, name="demo-vm", node="pve02")


@pytest.fixture
def cluster_pilot(pilot, password_hash):
    client, _, path, legacy, transport, api = pilot
    s = api.s
    vm, host, guest, reader = s.rid, uuid4(), uuid4(), uuid4()
    with s.pg.admin.begin() as c:
        sql(c, "INSERT INTO security.local_users VALUES(:id,'import-reader',:h,'active',now(),now())",
            id=reader, h=password_hash)
        for who, role in [(reader, "inventory_reader"), (s.actor, "monitoring_editor")]:
            sql(c, """INSERT INTO security.global_role_grants VALUES(:id,:u,:r,'global',NULL,now())""",
                id=uuid4(), u=who, r=role)
        for resource, kind, name in [(host, "physical_host", "pve02"), (guest, "container", "ecEng")]:
            sql(c, """INSERT INTO inventory.resources
                (id,resource_type,display_name,attributes,administrative_state,created_at,updated_at,row_version)
                VALUES(:id,:kind,:name,'{}','active',now(),now(),1)""", id=resource, kind=kind, name=name)
        for src, dst in [(host, vm), (vm, guest)]:
            sql(c, """INSERT INTO inventory.resource_relations
                (id,source_resource_id,target_resource_id,relation_type,source_type,valid_from)
                VALUES(gen_random_uuid(),:src,:dst,'hosts','manual',now())""", src=src, dst=dst)
        sql(c, """INSERT INTO inventory.resource_identifiers
                (id,resource_id,identifier_type,identifier_value,normalized_value,namespace,source_type,
                 first_seen_at,last_seen_at,verification_status,evidence,valid_from,created_at,updated_at)
                VALUES (:id,:r,'ipv4','10.10.77.160','10.10.77.160','lab','manual',
                        now(),now(),'unverified','{}',now(),now(),now())""", id=(ip := uuid4()), r=guest)
        sql(c, """UPDATE network_control.control SET policy=CAST(:policy AS jsonb)""",
            policy=json.dumps({"lab": {"networks": ["10.10.77.160/32"], "ports": [443]}}))
    s.rid, s.identifier = guest, ip
    check = create(s, port=443)["id"]
    grant_inventory_map(s.pg.settings, proxmox_import=True)
    config = {k: v for k, v in legacy.items() if k not in {"resource_id", "vmid", "node"}}
    config.update(cluster_id="test-cluster", existing_vms={"108": str(vm)}, existing_nodes={"pve02": str(host)})
    path.write_text(json.dumps(config))
    visible = [dict(type="qemu", **VM108), dict(type="qemu", **VM109),
               dict(type="lxc", vmid=500, name="ignore-me", node="pve02")]
    nodes = [dict(type="node", node="pve02"), dict(type="node", node="pve01")]
    response = transport.return_value.getresponse.return_value

    def upstream(method, url, **kwargs):
        assert method == "GET"
        if url == "/api2/json/cluster/resources?type=vm":
            data = visible
        elif url == "/api2/json/cluster/resources?type=node":
            data = nodes
        else:
            assert url in {"/api2/json/nodes/pve02/qemu/108/status/current",
                           "/api2/json/nodes/pve02/qemu/109/status/current",
                           "/api2/json/nodes/pve03/qemu/109/status/current"}
            data = dict(status="running", cpu=0.25, mem=2**30, maxmem=2**32)
        response.read.return_value = json.dumps(dict(data=data)).encode()

    transport.return_value.request.side_effect = upstream

    def approve(items, using=client, topology=None):
        payload = {"items": items}
        if topology is not None:
            payload["topology"] = topology
        return using.post(ROOT + "/proxmox/approvals", base_url=ORIGIN, json=payload,
                          headers={"Origin": ORIGIN, "X-CSRF-Token": csrf(using)})

    def changes():
        with s.pg.admin.connect() as c:
            return tuple(sql(c, """SELECT (SELECT count(*) FROM inventory.resources),
              (SELECT count(*) FROM inventory.resource_identifiers),
              (SELECT count(*) FROM inventory.resource_relations),
              (SELECT count(*) FROM audit.events)""").one())

    return api, client, approve, changes, visible, (vm, host, guest, check), transport, path, nodes


def test_import_matches_existing_108_and_moves_only_managed_hosts(cluster_pilot):
    api, client, approve, changes, visible, (vm, host, guest, check), _, _, _ = cluster_pilot
    initial = changes()
    listing = client.get(ROOT + "/proxmox/candidates", base_url=ORIGIN)
    assert listing.json == {"items": [VM108, VM109],
                            "topology": {"cluster_id": "test-cluster", "nodes": ["pve01", "pve02"]}}
    assert changes() == initial

    # Metrics are available even before approving the explicit mapping for VM 108.
    assert client.get(f"{ROOT}/resources/{vm}/proxmox", base_url=ORIGIN).json["vmid"] == 108
    initial_approval = approve([VM108, VM109]).json["items"]
    assert initial_approval[0]["resource_id"] == str(vm)
    assert {row["node_resource_id"] for row in initial_approval} == {str(host)}
    imported = initial_approval[1]["resource_id"]
    assert changes()[0] == initial[0] + 1
    after = changes()
    assert approve([VM108, VM109]).json["items"] == initial_approval
    assert changes() == after
    assert client.get(f"{ROOT}/resources/{imported}/hosts", base_url=ORIGIN).json["items"][0]["id"] == str(host)

    visible[1]["node"] = "pve03"
    assert approve([VM109]).json["items"][0]["reason"] == "candidate_changed"
    assert changes() == after
    moved = approve([VM109 | {"node": "pve03"}]).json["items"][0]
    assert moved["resource_id"] == imported and moved["node_resource_id"] != str(host)
    assert client.get(f"{ROOT}/resources/{imported}/hosts", base_url=ORIGIN).json["items"][0]["id"] == moved["node_resource_id"]
    assert client.get(f"{ROOT}/resources/{imported}/proxmox", base_url=ORIGIN).json["node"] == "pve03"
    with api.s.pg.admin.connect() as c:
        assert sql(c, "SELECT count(*) FROM inventory.resource_relations WHERE target_resource_id=:r AND valid_until IS NOT NULL",
                   r=imported).scalar_one() == 1
        assert sql(c, """SELECT count(*) FROM inventory.resource_relations WHERE
                   (source_resource_id,target_resource_id) IN ((:h,:v),(:v,:g)) AND
                   source_type='manual' AND valid_until IS NULL""", h=host, v=vm, g=guest).scalar_one() == 2
        assert sql(c, "SELECT count(*) FROM monitoring.checks WHERE id=:id AND resource_id=:g",
                   id=check, g=guest).scalar_one() == 1


def test_acl_failures_and_manual_conflicts_do_not_mutate(cluster_pilot, monkeypatch):
    api, client, approve, changes, visible, (vm, _, _, _), transport, _, _ = cluster_pilot
    reader = api.login("import-reader")
    original = changes()
    assert reader.get(ROOT + "/proxmox/candidates", base_url=ORIGIN).status_code == 200
    assert api.client.get(ROOT + "/proxmox/candidates", base_url=ORIGIN).status_code == 403
    assert api.app.test_client().get(ROOT + "/proxmox/candidates", base_url=ORIGIN).status_code == 401
    assert approve([VM109], using=reader).status_code == 403
    assert client.post(ROOT + "/proxmox/approvals", base_url=ORIGIN, json={"items": [VM109]}).status_code == 403
    with monkeypatch.context() as limit:
        limit.setattr(api.app.extensions["inventory"].access, "update_scope", lambda _: Resource.id != vm)
        assert approve([VM108]).json["items"] == [
            dict(vmid=108, state="review", reason="resource_not_editable")]
    visible[0]["node"] = "pve03"
    assert approve([VM108 | {"node": "pve03"}]).json["items"] == [
        dict(vmid=108, state="review", reason="hosting_conflict")]
    visible.pop(1)
    assert approve([VM109]).json["items"][0]["reason"] == "candidate_changed"
    transport.return_value.request.side_effect = TimeoutError()
    assert client.get(ROOT + "/proxmox/candidates", base_url=ORIGIN).status_code == 503
    assert approve([VM109]).status_code == 503
    assert changes() == original


def seed_resource(c, kind, name):
    id_ = uuid4()
    sql(c, """INSERT INTO inventory.resources
        (id,resource_type,display_name,attributes,administrative_state,created_at,updated_at,row_version)
        VALUES(:id,:kind,:name,'{}','active',now(),now(),1)""", id=id_, kind=kind, name=name)
    return id_


def seed_relation(c, source, target, kind, *, future=False):
    id_ = uuid4()
    sql(c, """INSERT INTO inventory.resource_relations
        (id,source_resource_id,target_resource_id,relation_type,source_type,valid_from)
        VALUES(:id,:src,:dst,:kind,'manual',now() + make_interval(days => :days))""",
        id=id_, src=source, dst=target, kind=kind, days=int(future))
    return id_


def test_topology_creates_cluster_reuses_network_and_adds_node(cluster_pilot):
    api, client, approve, changes, _, (vm, host, guest, check), _, _, nodes = cluster_pilot
    with api.s.pg.admin.begin() as c:
        network = seed_resource(c, "network", "ppmatrix")
    initial = changes()
    topology = client.get(ROOT + "/proxmox/candidates", base_url=ORIGIN).json["topology"]
    assert changes() == initial
    assert approve([], using=api.login("import-reader"), topology=topology).status_code == 403
    response = approve([VM108], topology=topology | {"network_resource_id": str(network)})
    assert response.status_code == 200
    assert response.json["items"][0]["resource_id"] == str(vm)
    cluster = response.json["topology"]["resource_id"]
    after = changes()
    assert approve([VM108], topology=topology).json == response.json
    assert changes() == after
    nodes.append(dict(type="node", node="pve03"))
    assert approve([], topology=topology).json["topology"]["reason"] == "topology_changed"
    assert changes() == after
    latest = client.get(ROOT + "/proxmox/candidates", base_url=ORIGIN).json["topology"]
    assert approve([], topology=latest).json["topology"]["resource_id"] == cluster
    payload = client.get(ROOT + "/map", base_url=ORIGIN).json
    ids = {row["display_name"]: row["id"] for row in payload["resources"]}
    assert {(row["parent_id"], row["child_id"], row["relation_type"]) for row in payload["edges"]} == {
        (str(network), cluster, "connected_to"),
        *((cluster, ids[node], "member_of") for node in ("pve01", "pve02", "pve03")),
        (str(host), str(vm), "hosts"), (str(vm), str(guest), "hosts"),
    }
    assert changes()[0] == after[0] + 1
    assert changes()[2] == after[2] + 1
    with api.s.pg.admin.connect() as c:
        assert sql(c, "SELECT count(*) FROM monitoring.checks WHERE id=:id AND resource_id=:g",
                   id=check, g=guest).scalar_one() == 1


def test_manual_topology_requires_explicit_association_and_reports_conflict(cluster_pilot, monkeypatch):
    api, client, approve, changes, _, (_, pve02, _, _), _, path, _ = cluster_pilot
    config = json.loads(path.read_text())
    path.write_text(json.dumps(config | {"existing_nodes": {}}))
    with api.s.pg.admin.begin() as c:
        cluster = seed_resource(c, "cluster", "Proxmox")
        other = seed_resource(c, "cluster", "Outro cluster")
        pve01 = seed_resource(c, "physical_host", "pve01")
        network = seed_resource(c, "network", "ppmatrix")
        other_network = seed_resource(c, "network", "Outra rede")
        member_id = seed_relation(c, pve02, cluster, "member_of")
        net_id = seed_relation(c, network, cluster, "connected_to")
        conflict_id = seed_relation(c, pve01, other, "member_of")
    before = changes()
    topology = client.get(ROOT + "/proxmox/candidates", base_url=ORIGIN).json["topology"]
    assert approve([], topology=topology).json["topology"] == {
        "state": "review", "reason": "association_required", "subject": "Proxmox",
    }
    bound = topology | {"cluster_resource_id": str(cluster),
                        "node_resource_ids": {"pve01": str(pve01), "pve02": str(pve02)},
                        "network_resource_id": str(network)}
    with monkeypatch.context() as limit:
        limit.setattr(api.app.extensions["inventory"].access, "update_scope", lambda _: Resource.id != pve01)
        assert approve([], topology=bound).json["topology"]["reason"] == "resource_not_editable"
    assert changes() == before
    conflict = approve([], topology=bound).json["topology"]
    assert (conflict["reason"], conflict["current_source"], conflict["current_target"]) == (
        "member_of_conflict", "pve01", "Outro cluster",
    )
    assert changes() == before
    with api.s.pg.admin.begin() as c:
        sql(c, "UPDATE inventory.resource_relations SET valid_until = clock_timestamp() WHERE id=:id",
            id=conflict_id)
        scheduled = seed_relation(c, pve01, cluster, "member_of", future=True)
    decision = approve([], topology=bound).json["topology"]
    assert decision["reason"] == "relation_scheduled" and decision["valid_from"]
    with api.s.pg.admin.begin() as c:
        sql(c, "DELETE FROM inventory.resource_relations WHERE id=:id", id=scheduled)
    duplicate = bound | {"node_resource_ids": {"pve01": str(pve02), "pve02": str(pve02)}}
    assert approve([], topology=duplicate).json["topology"]["reason"] == "identity_conflict"
    assert changes() == before
    assert approve([], topology=bound).json["topology"] == {"state": "approved", "resource_id": str(cluster)}
    after = changes()
    assert approve([], topology=topology).json["topology"]["state"] == "approved"
    assert approve([], topology=topology | {"network_resource_id": str(other_network)}).json[
        "topology"]["reason"] == "connected_to_conflict"
    assert changes() == after
    with api.s.pg.admin.connect() as c:
        assert sql(c, """SELECT count(*) FROM inventory.resource_relations
            WHERE id IN (:member,:network) AND valid_until IS NULL AND source_type='manual'""",
            member=member_id, network=net_id).scalar_one() == 2

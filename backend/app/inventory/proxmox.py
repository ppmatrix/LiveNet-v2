"""Read-only Proxmox transport shared by the VM detail and Inventory import."""

from dataclasses import dataclass
from datetime import datetime, timezone
from http.client import HTTPException, HTTPSConnection
import json
from pathlib import Path
import re
import ssl
from urllib.parse import urlsplit
from uuid import UUID


TIMEOUT_SECONDS = 3
MAX_RESPONSE_BYTES = 1024 * 1024
VM_IDENTIFIER = "proxmox_qemu"
LXC_IDENTIFIER = "proxmox_lxc"
GUEST_TYPES = {
    "qemu": (VM_IDENTIFIER, "virtual_machine"),
    "lxc": (LXC_IDENTIFIER, "container"),
}
NODE_IDENTIFIER = "proxmox_node"
CLUSTER_IDENTIFIER = "proxmox_cluster"
SOURCE = "proxmox"


class Unavailable(Exception):
    pass


def valid_node(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,62}", value) is not None


def valid_vmid(value):
    return type(value) is int and 100 <= value <= 999999999


def _external_file(value):
    path = Path(value)
    source = Path(__file__).resolve().parents[3]
    if not path.is_absolute() or path.resolve().is_relative_to(source):
        raise ValueError("Invalid Proxmox file location")
    return path


def _uuid(value):
    if not isinstance(value, str):
        raise ValueError("Invalid resource identifier")
    return UUID(value)


@dataclass(frozen=True)
class Candidate:
    vmid: int
    name: str
    node: str
    kind: str

    def public(self):
        return dict(vmid=self.vmid, name=self.name, node=self.node, kind=self.kind)


@dataclass(frozen=True)
class Cluster:
    host: str
    port: int
    ca_file: Path
    token_id: str
    token_secret_file: Path
    cluster_id: str | None
    existing_vms: dict[int, UUID]
    existing_nodes: dict[str, UUID]
    legacy_node: str | None = None

    @classmethod
    def load(cls, config_file):
        try:
            return cls._load(config_file)
        except (OSError, TypeError, ValueError, RecursionError):
            raise Unavailable from None

    @classmethod
    def _load(cls, config_file):
        with _external_file(config_file).open(encoding="utf-8") as file:
            config = json.load(file)
        connection_fields = {"origin", "ca_file", "token_id", "token_secret_file"}
        if not isinstance(config, dict):
            raise ValueError("Invalid Proxmox configuration")
        origin = config.get("origin")
        if not isinstance(origin, str) or any(c.isspace() for c in origin):
            raise ValueError("Invalid Proxmox origin")
        url = urlsplit(origin)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.path not in ("", "/") or url.query or url.fragment or url.port == 0):
            raise ValueError("Invalid Proxmox origin")
        token_id = config.get("token_id")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+![A-Za-z0-9_.-]+", token_id):
            raise ValueError("Invalid Proxmox token identifier")
        common = (url.hostname, url.port or 443, _external_file(config["ca_file"]), token_id,
                  _external_file(config["token_secret_file"])) if connection_fields <= config.keys() else None
        if common and set(config) == connection_fields | {"resource_id", "node", "vmid"}:
            node, vmid = config["node"], config["vmid"]
            if not valid_node(node) or not valid_vmid(vmid):
                raise ValueError("Invalid legacy Proxmox binding")
            return cls(*common, None, {vmid: _uuid(config["resource_id"])}, {}, node)
        if (not common or "cluster_id" not in config
                or set(config) - (connection_fields | {"cluster_id", "existing_vms", "existing_nodes"})):
            raise ValueError("Invalid Proxmox cluster configuration")
        cluster_id = config["cluster_id"]
        vm_ids = config.get("existing_vms", {})
        nodes = config.get("existing_nodes", {})
        if (not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,62}", cluster_id)
                or not isinstance(vm_ids, dict) or not isinstance(nodes, dict)):
            raise ValueError("Invalid Proxmox cluster identity")
        if any(not re.fullmatch(r"[1-9][0-9]{2,8}", key) for key in vm_ids) or not all(map(valid_node, nodes)):
            raise ValueError("Invalid Proxmox resource mapping")
        existing_vms = {int(key): _uuid(value) for key, value in vm_ids.items()}
        existing_nodes = {key: _uuid(value) for key, value in nodes.items()}
        resources = [*existing_vms.values(), *existing_nodes.values()]
        if len(set(resources)) != len(resources):
            raise ValueError("Conflicting Proxmox resource mapping")
        return cls(*common, cluster_id, existing_vms, existing_nodes)

    def _get(self, path):
        from app.dedicated import _secret

        try:
            secret = _secret(self.token_secret_file)
            if not re.fullmatch(r"[A-Za-z0-9._~-]+", secret):
                raise ValueError("Invalid Proxmox token")
            context = ssl.create_default_context(cafile=str(self.ca_file))
            connection = HTTPSConnection(self.host, self.port, timeout=TIMEOUT_SECONDS, context=context)
            try:
                # The stdlib transport does not follow redirects or use proxy environment variables.
                connection.request("GET", "/api2/json" + path, headers={
                    "Accept": "application/json", "Authorization": f"PVEAPIToken={self.token_id}={secret}",
                })
                response = connection.getresponse()
                if response.status != 200:
                    raise ValueError("Proxmox request failed")
                body = response.read(MAX_RESPONSE_BYTES + 1)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise ValueError("Proxmox response too large")
            finally:
                connection.close()
            payload = json.loads(body)
            if not isinstance(payload, dict) or "data" not in payload:
                raise ValueError("Invalid Proxmox response")
            return payload["data"]
        except (HTTPException, OSError, TypeError, ValueError, RecursionError):
            raise Unavailable from None

    def candidates(self):
        candidates, _ = self.guest_inventory()
        return candidates

    def guest_inventory(self):
        data = self._get("/cluster/resources?type=vm")
        if not isinstance(data, list):
            raise Unavailable
        candidates, templates = {}, 0
        for row in data:
            if not isinstance(row, dict):
                raise Unavailable
            kind = row.get("type")
            if kind not in ("qemu", "lxc"):
                continue
            if row.get("template") == 1:
                templates += 1
                continue
            vmid, node = row.get("vmid"), row.get("node")
            if not valid_vmid(vmid) or not valid_node(node) or vmid in candidates:
                raise Unavailable
            name = row.get('name') or f"{'VM' if kind == 'qemu' else 'CT'} {vmid}"
            if not isinstance(name, str) or not name.strip() or len(name) > 255 or "\x00" in name:
                raise Unavailable
            candidates[vmid] = Candidate(vmid, name.strip(), node, kind)
        return candidates, templates

    def nodes(self):
        data = self._get("/cluster/resources?type=node")
        if not isinstance(data, list):
            raise Unavailable
        nodes = set()
        for row in data:
            if not isinstance(row, dict) or row.get("type") != "node":
                raise Unavailable
            node = row.get("node")
            if not valid_node(node) or node in nodes:
                raise Unavailable
            nodes.add(node)
        return sorted(nodes)

    def observe(self, node, vmid):
        data = self._get(f"/nodes/{node}/qemu/{vmid}/status/current")
        if not isinstance(data, dict) or data.get("status") not in ("running", "stopped"):
            raise Unavailable
        state = data["status"]
        if state == "running" and data.get("qmpstatus") == "paused":
            state = "paused"
        cpu, memory, capacity = (data.get(key) for key in ("cpu", "mem", "maxmem"))
        if (type(cpu) not in (int, float) or not 0 <= cpu <= 100
                or type(memory) is not int or type(capacity) is not int
                or not 0 <= memory <= 2**53 - 1 or not 0 < capacity <= 2**53 - 1):
            raise Unavailable
        return {
            "state": "available", "power_state": state, "node": node, "vmid": vmid,
            "cpu_percent": cpu * 100, "memory_bytes": memory, "memory_limit_bytes": capacity,
            "observed_at": datetime.now(timezone.utc).isoformat(),
        }

    def read_metrics(self, resource_id, identifiers):
        ids = {vmid for vmid, bound in self.existing_vms.items() if bound == resource_id}
        for namespace, value in identifiers:
            if namespace == self.cluster_id:
                if not re.fullmatch(r"[1-9][0-9]{2,8}", value):
                    raise Unavailable
                ids.add(int(value))
        if not ids:
            return {"state": "not_configured"}
        if len(ids) != 1:
            raise Unavailable
        vmid = ids.pop()
        if vmid in self.existing_vms and self.existing_vms[vmid] != resource_id:
            raise Unavailable
        node = self.legacy_node
        if node is None:
            candidate = self.candidates().get(vmid)
            if not candidate or candidate.kind != "qemu":
                raise Unavailable
            node = candidate.node
        return self.observe(node, vmid)

"""Single, administrator-configured QEMU binding for the Inventory pilot."""

from dataclasses import dataclass
from datetime import datetime, timezone
from http.client import HTTPException, HTTPSConnection
import json
import math
from pathlib import Path
import re
import ssl
from urllib.parse import urlsplit
from uuid import UUID


TIMEOUT_SECONDS = 3
MAX_RESPONSE_BYTES = 64 * 1024


def _external_file(value):
    path = Path(value)
    source = Path(__file__).resolve().parents[3]
    if not path.is_absolute() or path.resolve().is_relative_to(source):
        raise ValueError("Invalid Proxmox file location")
    return path


@dataclass(frozen=True)
class QemuBinding:
    resource_id: UUID
    host: str
    port: int
    node: str
    vmid: int
    ca_file: Path
    token_id: str
    token_secret_file: Path

    @classmethod
    def load(cls, config_file):
        with _external_file(config_file).open(encoding="utf-8") as file:
            config = json.load(file)
        if not isinstance(config, dict) or set(config) != {
            "resource_id", "origin", "node", "vmid", "ca_file", "token_id", "token_secret_file",
        }:
            raise ValueError("Invalid Proxmox configuration")
        origin = config["origin"]
        if not isinstance(origin, str) or any(c.isspace() for c in origin):
            raise ValueError("Invalid Proxmox origin")
        url = urlsplit(origin)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.path not in ("", "/") or url.query or url.fragment or url.port == 0):
            raise ValueError("Invalid Proxmox origin")
        node, vmid, token_id = (config[key] for key in ("node", "vmid", "token_id"))
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,62}", node)
                or type(vmid) is not int or not 100 <= vmid <= 999999999
                or not re.fullmatch(r"[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+![A-Za-z0-9_.-]+", token_id)):
            raise ValueError("Invalid Proxmox binding")
        resource_id = config["resource_id"]
        if not isinstance(resource_id, str):
            raise ValueError("Invalid resource identifier")
        return cls(UUID(resource_id), url.hostname, url.port or 443, node, vmid,
                   _external_file(config["ca_file"]), token_id,
                   _external_file(config["token_secret_file"]))

    def observe(self):
        from app.dedicated import _secret

        secret = _secret(self.token_secret_file)
        if not re.fullmatch(r"[A-Za-z0-9._~-]+", secret):
            raise ValueError("Invalid Proxmox token")
        context = ssl.create_default_context(cafile=str(self.ca_file))
        connection = HTTPSConnection(self.host, self.port, timeout=TIMEOUT_SECONDS, context=context)
        try:
            # One GET to a fixed API path. HTTPSConnection does not follow redirects
            # or consult proxy environment variables.
            connection.request("GET", f"/api2/json/nodes/{self.node}/qemu/{self.vmid}/status/current",
                               headers={"Accept": "application/json",
                                        "Authorization": f"PVEAPIToken={self.token_id}={secret}"})
            response = connection.getresponse()
            if response.status != 200:
                raise ValueError("Proxmox request failed")
            body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise ValueError("Proxmox response too large")
        finally:
            connection.close()
        payload = json.loads(body)
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or data.get("status") not in ("running", "stopped"):
            raise ValueError("Invalid Proxmox observation")
        state = data["status"]
        if state == "running" and data.get("qmpstatus") == "paused":
            state = "paused"
        cpu, memory, capacity = (data.get(key) for key in ("cpu", "mem", "maxmem"))
        if (type(cpu) not in (int, float) or not 0 <= cpu <= 100
                or not math.isfinite(cpu) or type(memory) is not int or type(capacity) is not int
                or not 0 <= memory <= 2**53 - 1 or not 0 < capacity <= 2**53 - 1):
            raise ValueError("Invalid Proxmox metrics")
        return {
            "state": "available", "power_state": state, "node": self.node, "vmid": self.vmid,
            "cpu_percent": cpu * 100, "memory_bytes": memory, "memory_limit_bytes": capacity,
            "observed_at": datetime.now(timezone.utc).isoformat(),
        }


def read_metrics(config_file, resource_id):
    if not config_file:
        return {"state": "not_configured"}
    try:
        binding = QemuBinding.load(config_file)
        if binding.resource_id == resource_id:
            return binding.observe()
    except (HTTPException, OSError, TypeError, ValueError, RecursionError):
        return {"state": "unavailable"}
    return {"state": "not_configured"}

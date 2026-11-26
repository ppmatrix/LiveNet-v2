"""Read the non-secret check allowlist shared by the portal and the pilot."""
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import stat
from uuid import UUID


PRIVATE_NETWORKS = tuple(IPv4Network(n) for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))


def parse_targets(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 10:
        raise ValueError('MON_PILOT_CHECKS')
    targets = {}
    for item in items:
        if (not isinstance(item, dict) or set(item) != {'id', 'namespace', 'ipv4', 'port'}
                or not all(isinstance(item[k], str) for k in ('id', 'namespace', 'ipv4'))):
            raise ValueError('MON_PILOT_CHECK')
        check, address = UUID(item['id']), IPv4Address(item['ipv4'])
        namespace, port = item['namespace'], item['port']
        if (check in targets or not re.fullmatch(r'[a-z0-9][a-z0-9._:-]{0,254}', namespace)
                or not any(address in net for net in PRIVATE_NETWORKS)
                or type(port) is not int or not 1 <= port <= 65535):
            raise ValueError('MON_PILOT_CHECK')
        targets[check] = (namespace, str(address), port)
    return targets


def load_targets(path):
    """A root-owned allowlist can be readable by both service users."""
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError('MON_PILOT_DUPLICATE_KEY')
        return data

    if not isinstance(path, str) or not Path(path).is_absolute():
        raise ValueError('MON_PILOT_TARGETS_PATH')
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 16384:
            raise ValueError('MON_PILOT_TARGETS_PERMISSIONS')
        return parse_targets(json.loads(file.read(16385), object_pairs_hook=unique))

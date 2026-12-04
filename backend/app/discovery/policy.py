"""Administrator-only scope and resource limits. No network on validation."""
from dataclasses import dataclass
import ipaddress
import json
import re

from app.dedicated import _secret

PRIVATE = tuple(ipaddress.ip_network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16'))


def internal(address):
    return any(address in n for n in PRIVATE) and not (address.is_loopback or address.is_multicast or address.is_link_local)


class TargetError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Policy:
    networks: tuple
    ports: tuple = (22,80,443)
    max_targets: int = 64
    concurrency: int = 8
    target_timeout: float = 1.0  # Existing config/API key; timeout per TCP connection.
    job_timeout: float = 60.0
    max_jobs: int = 2
    network_namespace: str | None = None  # Explicit opt-in controller binding, never inferred.

    network_ports: tuple = ()  # Optional per-CIDR TCP policy; the file format remains supported.

    @classmethod
    def load(cls, path):
        value=json.loads(_secret(path))
        return cls.from_mapping(value)

    @classmethod
    def from_mapping(cls, value):
        allowed={'networks','ports','max_targets','concurrency','target_timeout','job_timeout','max_jobs'}
        if not isinstance(value,dict) or set(value)-{'network_namespace','network_ports'}!=allowed:raise ValueError('Configuração Discovery inválida.')
        if 'network_namespace' in value and (not isinstance(value['network_namespace'],str) or re.fullmatch(r'[a-z0-9][a-z0-9._:-]{0,254}',value['network_namespace']) is None):raise ValueError('Namespace Discovery inválido.')
        if not isinstance(value['networks'],list) or not 1<=len(value['networks'])<=32:raise ValueError('Indique redes internas explícitas.')
        if not all(isinstance(n, str) for n in value['networks']):
            raise ValueError('Rede IPv4 inválida.')
        networks=tuple(ipaddress.IPv4Network(n,strict=True) for n in value['networks'])
        if not all(any(n.subnet_of(private) for private in PRIVATE) for n in networks):raise ValueError('Só são permitidas redes RFC1918.')
        ports=cls.from_ports(value['ports'], maximum=32 * 6 if 'network_ports' in value else 6)
        for name,maximum in [('max_targets',256),('concurrency',32),('max_jobs',4)]:
            if type(value[name]) is not int or not 1<=value[name]<=maximum:raise ValueError('Limite inválido.')
        for name,maximum in [('target_timeout',5),('job_timeout',300)]:
            if type(value[name]) not in (float,int) or not .1<=value[name]<=maximum:raise ValueError('Timeout inválido.')
        network_ports = value.get('network_ports')
        scoped = ()
        if 'network_ports' in value:
            if (not isinstance(network_ports, dict) or set(network_ports) != set(map(str, networks))
                    or len(networks) != len(network_ports)):
                raise ValueError('Indique as portas de cada rede.')
            scoped = tuple((str(net), tuple(cls.from_ports(network_ports[str(net)]))) for net in networks)
            if set(ports) != {port for _, selected in scoped for port in selected}:
                raise ValueError('Portas inválidas.')
        return cls(networks,tuple(ports),**{k:v for k,v in value.items()
                                           if k not in {'networks','ports','network_ports'}},network_ports=scoped)

    @staticmethod
    def from_ports(ports, *, maximum=6):
        if (not isinstance(ports, list) or not 1 <= len(ports) <= maximum
                or any(type(port) is not int or not 1 <= port <= 65535 for port in ports)
                or len(set(ports)) != len(ports)):
            raise ValueError('Portas inválidas.')
        return ports

    def snapshot(self):
        value = dict(networks=[str(n) for n in self.networks],ports=list(self.ports),max_targets=self.max_targets,
            concurrency=self.concurrency,target_timeout=self.target_timeout,job_timeout=self.job_timeout,max_jobs=self.max_jobs)
        if self.network_namespace is not None:value['network_namespace']=self.network_namespace
        if self.network_ports:value['network_ports']={n:list(ports) for n,ports in self.network_ports}
        return value

    def for_ports(self, ports):
        selected = self.from_mapping(dict(self.snapshot(), ports=ports))
        if not set(selected.ports).issubset(self.ports):
            raise ValueError('Portas fora da configuração Discovery autorizada.')
        return selected

    def _selection(self, network, ports):
        if not isinstance(network, str) or network not in set(map(str, self.networks)):
            raise TargetError('discovery_out_of_scope', 'Selecione uma rede autorizada.')
        allowed = dict(self.network_ports).get(network, self.ports)
        values = self.snapshot()
        values.pop('network_ports', None)
        effective = self.from_mapping(dict(values, networks=[network], ports=list(allowed)))
        return effective if ports is ... else effective.for_ports(ports)

    def effective(self, ports=..., *, network=None):
        if network is not None or self.network_ports:
            return self._selection(network, ports)
        return self if ports is ... else self.for_ports(ports)

    def job_snapshot(self, ports=..., *, network=None):
        if ports is ... and network is None and not self.network_ports:
            return self.snapshot()  # Existing clients and historical snapshots.
        value = self.effective(ports, network=network).snapshot()
        value['global_policy'] = self.snapshot()
        if network is not None:
            value['selected_network'] = network
        return value

    def for_job(self, snapshot):
        if not self.network_ports and snapshot == self.snapshot():
            return self
        if not isinstance(snapshot, dict):
            raise ValueError('Policy do job inválida.')
        value = dict(snapshot)
        if value.pop('global_policy', None) != self.snapshot():
            raise ValueError('Configuração global do job alterada.')
        selected = self.effective(value.get('ports'), network=value.pop('selected_network', None))
        if value != selected.snapshot():
            raise ValueError('Policy do job inválida.')
        return selected

    def connection_budget_seconds(self, targets):
        waves = (targets + self.concurrency - 1) // self.concurrency
        return round(waves * len(self.ports) * self.target_timeout, 9)

    def whole_network_budgets(self):
        budgets = {}
        for network in self.networks:
            name = str(network)
            targets = network.num_addresses - (2 if network.prefixlen < 31 else 0)
            effective = self.effective(network=name)
            budgets[name] = dict(targets=targets, connection_seconds=effective.connection_budget_seconds(targets))
        return budgets

    def targets(self, value):
        invalid = TargetError('discovery_invalid_range', 'Indique um CIDR IPv4 ou intervalo início-fim válido.')
        outside = TargetError('discovery_out_of_scope', 'Alvos fora das redes autorizadas ou endereços de rede/broadcast.')
        if not isinstance(value, str) or len(value) > 80:
            raise invalid
        value = value.strip()
        try:
            if '/' in value:
                network = ipaddress.IPv4Network(value, strict=True)
                first, last = network.network_address, network.broadcast_address
                if network.prefixlen < 31:
                    first, last = first + 1, last - 1
            else:
                parts = value.split('-')
                if len(parts) != 2:
                    raise invalid
                first, last = (ipaddress.IPv4Address(part.strip()) for part in parts)
        except ValueError:
            raise invalid from None
        if first > last:
            raise invalid

        count = int(last) - int(first) + 1
        if count > self.max_targets:
            # A large range still needs to overlap the selected network before reporting its limit.
            if not any(first in network and last in network for network in self.networks):
                raise outside
            raise TargetError('discovery_target_limit', 'Demasiados alvos para esta execução.')
        addresses = tuple(ipaddress.IPv4Address(n) for n in range(int(first), int(last) + 1))
        if not all(internal(a) and any(a in n and (n.prefixlen >= 31 or a not in
                (n.network_address, n.broadcast_address)) for n in self.networks) for a in addresses):
            raise outside
        return tuple(map(str, addresses))

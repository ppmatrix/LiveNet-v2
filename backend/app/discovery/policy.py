"""Administrator-only scope and resource limits. No network on validation."""
from dataclasses import dataclass
import ipaddress
import json
import re

from app.dedicated import _secret

PRIVATE = tuple(ipaddress.ip_network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16'))


def internal(address):
    return any(address in n for n in PRIVATE) and not (address.is_loopback or address.is_multicast or address.is_link_local)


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

    @classmethod
    def load(cls, path):
        value=json.loads(_secret(path))
        return cls.from_mapping(value)

    @classmethod
    def from_mapping(cls, value):
        allowed={'networks','ports','max_targets','concurrency','target_timeout','job_timeout','max_jobs'}
        if not isinstance(value,dict) or set(value)-{'network_namespace'}!=allowed:raise ValueError('Configuração Discovery inválida.')
        if 'network_namespace' in value and (not isinstance(value['network_namespace'],str) or re.fullmatch(r'[a-z0-9][a-z0-9._:-]{0,254}',value['network_namespace']) is None):raise ValueError('Namespace Discovery inválido.')
        if not isinstance(value['networks'],list) or not 1<=len(value['networks'])<=32:raise ValueError('Indique redes internas explícitas.')
        networks=tuple(ipaddress.IPv4Network(n,strict=True) for n in value['networks'])
        if not all(any(n.subnet_of(private) for private in PRIVATE) for n in networks):raise ValueError('Só são permitidas redes RFC1918.')
        ports=value['ports']
        if (not isinstance(ports,list) or not 1<=len(ports)<=6
                or any(type(p) is not int or not 1<=p<=65535 for p in ports)
                or len(set(ports))!=len(ports)):raise ValueError('Portas inválidas.')
        for name,maximum in [('max_targets',256),('concurrency',32),('max_jobs',4)]:
            if type(value[name]) is not int or not 1<=value[name]<=maximum:raise ValueError('Limite inválido.')
        for name,maximum in [('target_timeout',5),('job_timeout',300)]:
            if type(value[name]) not in (float,int) or not .1<=value[name]<=maximum:raise ValueError('Timeout inválido.')
        return cls(networks,tuple(ports),**{k:v for k,v in value.items() if k not in {'networks','ports'}})

    def snapshot(self):
        value = dict(networks=[str(n) for n in self.networks],ports=list(self.ports),max_targets=self.max_targets,
            concurrency=self.concurrency,target_timeout=self.target_timeout,job_timeout=self.job_timeout,max_jobs=self.max_jobs)
        if self.network_namespace is not None:value['network_namespace']=self.network_namespace
        return value

    def for_ports(self, ports):
        selected = self.from_mapping(dict(self.snapshot(), ports=ports))
        if not set(selected.ports).issubset(self.ports):
            raise ValueError('Portas fora da configuração Discovery autorizada.')
        return selected

    def job_snapshot(self, ports=...):
        if ports is ...:
            return self.snapshot()  # Existing clients and historical snapshots.
        value = self.for_ports(ports).snapshot()
        value['global_policy'] = self.snapshot()
        return value

    def for_job(self, snapshot):
        if snapshot == self.snapshot():
            return self
        if not isinstance(snapshot, dict):
            raise ValueError('Policy do job inválida.')
        value = dict(snapshot)
        if value.pop('global_policy', None) != self.snapshot():
            raise ValueError('Configuração global do job alterada.')
        selected = self.for_ports(value.get('ports'))
        if value != selected.snapshot():
            raise ValueError('Policy do job inválida.')
        return selected

    def targets(self, value):
        if not isinstance(value,str) or len(value)>80:raise ValueError('Indique um CIDR IPv4 ou intervalo início-fim.')
        value=value.strip()
        try:
            if '/' in value:
                network=ipaddress.IPv4Network(value,strict=True)
                total=network.num_addresses if network.prefixlen>=31 else network.num_addresses-2
                if total>self.max_targets:raise ValueError('Demasiados alvos.')
                addresses=tuple(network.hosts())
            else:
                parts=value.split('-')
                if len(parts)!=2:raise ValueError('Use CIDR ou início-fim.')
                first,last=(ipaddress.IPv4Address(part.strip()) for part in parts)
                count=int(last)-int(first)+1
                if not 1<=count<=self.max_targets:raise ValueError('Intervalo inválido ou demasiado grande.')
                addresses=tuple(ipaddress.IPv4Address(n) for n in range(int(first),int(last)+1))
            if not addresses or not all(internal(a) and any(a in n and
                (n.prefixlen>=31 or a not in (n.network_address,n.broadcast_address))
                for n in self.networks) for a in addresses):raise ValueError('Alvos fora das redes autorizadas ou endereços de rede/broadcast.')
        except (ipaddress.AddressValueError,ipaddress.NetmaskValueError):
            raise ValueError('Rede IPv4 inválida.') from None
        return tuple(str(a) for a in addresses)

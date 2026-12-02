"""One WSGI process owns Discovery. Start only via the STAGING unit."""

import os


from installation.dev_boot import wait_for
from installation.network_runtime import NetworkSettings
from installation.staging import load, web_settings

path = os.environ['LIVENET_STAGING_WEB_CONFIG']
settings = load(path)
web_settings(settings, path)
https = settings.values['https']
bind = f"{https['bind']}:{https['port']}"
certfile = https['certificate']
keyfile = https['key']
workers = 1
worker_class = 'gthread'
threads = 4
preload_app = False
reload = False
forwarded_allow_ips = ''
secure_scheme_headers = {}
accesslog = None
graceful_timeout = 45


def post_worker_init(worker):
    binding = NetworkSettings.load(os.environ['LIVENET_NETWORK_CONFIG'])
    app = worker.wsgi
    if binding.mode == 'blocked':
        if app.extensions['network_mode'] != 'blocked':
            raise RuntimeError('STAGING_DISCOVERY_NOT_PAUSED')
        return
    if app.extensions['network_mode'] != 'controlled':
        raise RuntimeError('STAGING_DISCOVERY_MODE_DIVERGED')

    def ready():
        service = app.extensions['discovery']
        coordinator = service['coordinator']
        if coordinator.public()['state'] == 'BLOCKED':
            raise RuntimeError('STAGING_DISCOVERY_BLOCKED')
        # READY in memory is set before common controller registration.
        return (coordinator.public()['state'] == 'READY'
                and service['worker'].network_controller is not None)

    wait_for(ready, 'STAGING_DISCOVERY_NOT_READY', seconds=20)


def worker_exit(server, worker):
    app = getattr(worker, 'wsgi', None)
    if app is None:
        return
    discovery = app.extensions.get('discovery', {}).get('worker')
    if discovery is not None:
        discovery.stop.set()
        if discovery.current_cancel is not None:
            discovery.current_cancel.set()
        if discovery.thread is not None:
            discovery.thread.join(15)
            if discovery.thread.is_alive():
                server.log.error('STAGING_DISCOVERY_DRAIN_INCOMPLETE')

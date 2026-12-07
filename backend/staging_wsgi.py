"""STAGING WSGI factory. Gunicorn calls it once in its single worker."""

import os

from installation.runtime import create_standard_app
from installation.staging import load, web_settings
from installation.staging_monitoring_port import SOCKET_PATH, request_port_scope


def create_app():
    path = os.environ['LIVENET_STAGING_WEB_CONFIG']
    web_settings(load(path), path)
    app = create_standard_app(path)
    if SOCKET_PATH.is_socket():
        app.config['MONITORING_SCOPE_APPLY'] = request_port_scope
    return app

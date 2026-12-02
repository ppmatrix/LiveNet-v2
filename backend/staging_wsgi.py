"""STAGING WSGI factory. Gunicorn calls it once in its single worker."""

import os

from installation.runtime import create_standard_app
from installation.staging import load, web_settings


def create_app():
    path = os.environ['LIVENET_STAGING_WEB_CONFIG']
    web_settings(load(path), path)
    return create_standard_app(path)

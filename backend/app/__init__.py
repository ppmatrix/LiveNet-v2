from flask import Flask

from .config import CONFIG_MAP, get_config_name


def create_app(config_name=None, *, inventory_access=None, inventory_session_factory=None,
               security_config=None, security_session_factory=None,
               discovery_policy=None, discovery_leader_factory=None, discovery_journal=None,
               discovery_mode="legacy", discovery_controller_factory=None, identifier_closer=None):
    """Create the app. Inventory denies access until real identity/RBAC is wired.

    Keyword dependencies are for trusted integration and isolated tests only;
    there is no anonymous mode, identity header or environment bypass.
    """
    if config_name is None:
        config_name = get_config_name()

    if config_name not in CONFIG_MAP:
        raise ValueError(
            f"Invalid configuration: {config_name}"
        )

    app = Flask(__name__)
    app.config.from_object(CONFIG_MAP[config_name])
    if security_config is not None:
        app.config.update(security_config)

    from .health.routes import health_bp
    app.register_blueprint(
        health_bp,
        url_prefix="/api/v1"
    )

    from .inventory.routes import inventory_bp, InventoryDependencies
    from .security.routes import init_security
    session_access = init_security(app, security_session_factory)
    app.extensions["inventory"] = InventoryDependencies(
        inventory_access if inventory_access is not None else session_access,
        inventory_session_factory, identifier_closer,
    )
    app.register_blueprint(inventory_bp, url_prefix="/api/v1/inventory")

    from .monitoring.api import bp as monitoring_bp
    app.register_blueprint(monitoring_bp)
    from .admin import bp as admin_bp
    app.register_blueprint(admin_bp)

    from .discovery.routes import init_discovery
    init_discovery(app,discovery_policy,discovery_leader_factory,journal=discovery_journal,
                   mode=discovery_mode,controller_factory=discovery_controller_factory)

    return app

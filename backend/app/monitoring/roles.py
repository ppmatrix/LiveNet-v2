"""Persistence role contract, intentionally not wired into operational auth yet."""
MONITORING_ROLES = ('monitoring_reader', 'monitoring_editor', 'monitoring_operator')
INVENTORY_ROLES = ('inventory_reader', 'inventory_editor')
ROLE_CHECK = "role IN ('inventory_reader','inventory_editor','monitoring_reader','monitoring_editor','monitoring_operator')"

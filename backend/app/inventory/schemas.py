"""M1.1 input contracts and explicit Resource serialization."""

import re
from datetime import timezone
from urllib.parse import urlsplit
from uuid import UUID

from app.inventory.images import IMAGE_ATTRIBUTE


RESOURCE_TYPES = frozenset({
    "physical_host", "virtual_machine", "container", "network_device",
    "storage_device", "iot_device", "service", "cluster", "network",
})
MANUAL_HOSTING_TYPES = ("service", "container")
ADMINISTRATIVE_STATES = frozenset({"active", "maintenance", "disabled", "archived"})
EDITABLE_STATES = ADMINISTRATIVE_STATES - {"archived"}

DETAIL_FIELDS = ("notes", "manual_power", "ssh_alias")
LINK_ATTRIBUTE = "_livenet_link"
MANUAL_POWER = ("on", "off")
SSH_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,252}")
EDITABLE_FIELDS = {"resource_type", "display_name", "description", "administrative_state"}


class InventoryValidationError(ValueError):
    pass


def validate_creation(payload):
    if not isinstance(payload, dict):
        raise InventoryValidationError("O corpo JSON deve ser um objeto.")
    if set(payload) - (EDITABLE_FIELDS | {"attributes", "link", *DETAIL_FIELDS}):
        raise InventoryValidationError("O corpo contém campos não permitidos.")
    resource_type = payload.get("resource_type")
    if not isinstance(resource_type, str) or resource_type not in RESOURCE_TYPES:
        raise InventoryValidationError("resource_type inválido.")
    name = payload.get("display_name")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 255:
        raise InventoryValidationError("display_name deve conter entre 1 e 255 caracteres.")
    description = payload.get("description")
    if description is not None and not isinstance(description, str):
        raise InventoryValidationError("description deve ser texto ou null.")
    attributes = payload.get("attributes", {})
    if not isinstance(attributes, dict) or attributes:
        raise InventoryValidationError("attributes apenas admite um objeto vazio nesta fase.")
    result = {"resource_type": resource_type, "display_name": name.strip(),
              "description": description, "attributes": _validate_details(payload)}
    if "administrative_state" in payload:
        state = payload["administrative_state"]
        if not isinstance(state, str) or state not in EDITABLE_STATES:
            raise InventoryValidationError("Estado administrativo inválido; arquivo não permitido.")
        result["administrative_state"] = state
    return result


def _validate_details(payload):
    details = {LINK_ATTRIBUTE: validate_resource_link(payload["link"])} if "link" in payload else {}
    for key in DETAIL_FIELDS:
        if key not in payload:
            continue
        value = payload[key]
        if value is None or value == "":
            details[key] = None
        elif key == "notes" and isinstance(value, str) and len(value) <= 10000 and "\x00" not in value:
            details[key] = value if value.strip() else None
        elif key == "manual_power" and value in MANUAL_POWER:
            details[key] = value
        elif key == "ssh_alias" and isinstance(value, str) and SSH_ALIAS.fullmatch(value):
            details[key] = value
        else:
            raise InventoryValidationError({
                "notes": "Indique notas em texto com até 10 000 caracteres.",
                "manual_power": "O sinalizador manual deve ser On, Off ou Não definido.",
                "ssh_alias": "Indique um único alias SSH, sem espaços, opções ou outros argumentos.",
            }[key])
    return details


def validate_resource_link(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
        if len(value) <= 2048 and not re.search(r"[\s\x00-\x1f\x7f\\]", value):
            try:
                url = urlsplit(value)
                if (url.scheme in ("http", "https") and url.hostname and url.username is None
                        and not re.search(r'[%<>"^|]', url.netloc)
                        and (not url.netloc.startswith("[") or re.fullmatch(r"\[[^]]+\](?::[0-9]*)?", url.netloc))):
                    # Accessing port validates the numeric range.
                    _ = url.port
                    return value
            except ValueError:
                pass
    raise InventoryValidationError("Enter a valid HTTP or HTTPS URL without credentials.")


def validate_update(payload):
    required = EDITABLE_FIELDS | {"row_version"}
    if (not isinstance(payload, dict) or not required <= payload.keys()
            or payload.keys() - (required | {"link", "hosted_on", *DETAIL_FIELDS})):
        raise InventoryValidationError("Indique os campos editáveis e a versão do registo.")
    version = payload["row_version"]
    if type(version) is not int or not 1 <= version < 2147483647:
        raise InventoryValidationError("Versão do registo inválida.")
    data = validate_creation({key: value for key, value in payload.items() if key not in {"row_version", "hosted_on"}})
    if "hosted_on" in payload:
        if data["resource_type"] not in MANUAL_HOSTING_TYPES:
            raise InventoryValidationError("O alojamento manual está disponível para serviços e contentores.")
        host_id = payload["hosted_on"]
        data["hosted_on"] = None if host_id is None else validate_resource_id(host_id)
    if not data["attributes"]:
        del data["attributes"]
    return {**data, "row_version": version}


def validate_query(args):
    allowed = {"page", "per_page", "resource_type", "administrative_state", "name"}
    if set(args) - allowed or any(len(args.getlist(key)) != 1 for key in args):
        raise InventoryValidationError("Parâmetros de consulta inválidos.")
    result = {}
    for key, default, maximum in (("page", "1", 2**31 - 1), ("per_page", "50", 100)):
        raw = args.get(key, default)
        if (not isinstance(raw, str) or len(raw) > 10
                or not re.fullmatch(r"[1-9][0-9]*", raw) or int(raw) > maximum):
            raise InventoryValidationError("Paginação inválida.")
        result[key] = int(raw)
    for key, catalogue in (("resource_type", RESOURCE_TYPES),
                           ("administrative_state", ADMINISTRATIVE_STATES)):
        value = args.get(key)
        if value is not None and value not in catalogue:
            raise InventoryValidationError("Filtro inválido.")
        result[key] = value
    name = args.get("name")
    if name is not None and (not name.strip() or len(name) > 255 or "\x00" in name):
        raise InventoryValidationError("Filtro de nome inválido.")
    if name is not None:
        result["name"] = name.strip()
    return result


def validate_resource_id(value):
    try:
        return UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise InventoryValidationError("Identificador de recurso inválido.") from None


def _timestamp(value):
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValueError("Resource timestamp must have timezone")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def serialize_resource(resource):
    attributes = {key: value for key, value in resource.attributes.items()
                  if key not in {*DETAIL_FIELDS, LINK_ATTRIBUTE, IMAGE_ATTRIBUTE}}
    return {
        "id": str(resource.id), "resource_type": resource.resource_type,
        "display_name": resource.display_name, "description": resource.description,
        "administrative_state": resource.administrative_state,
        "attributes": attributes, **{key: resource.attributes.get(key) for key in DETAIL_FIELDS},
        "link": resource.attributes.get(LINK_ATTRIBUTE), "has_image": bool(resource.attributes.get(IMAGE_ATTRIBUTE)),
        "created_at": _timestamp(resource.created_at),
        "updated_at": _timestamp(resource.updated_at),
        "archived_at": _timestamp(resource.archived_at), "row_version": resource.row_version,
    }

"""Kleiner Prüfer für die JSON-Schema-Teilmenge, die report.v1.schema.json nutzt.

Das Schema ist die einzige Quelle der Wahrheit; die Lambda-Laufzeit hat kein jsonschema-Paket.
Unterstützt: type, enum, const, pattern, minimum, maximum, exclusiveMinimum, maxLength,
minItems, maxItems, required, properties, additionalProperties=false, items, $ref auf #/$defs,
format=date. Fehlermeldungen enthalten Pfad und Regel, nie den eingesendeten Wert.
"""
import datetime
import re

_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "null": lambda v: v is None,
}


def validate(value, schema, root=None, path="$", errors=None, limit=20):
    root = root if root is not None else schema
    errors = errors if errors is not None else []
    if len(errors) >= limit:
        return errors

    def fail(rule):
        if len(errors) < limit:
            errors.append(f"{path}: {rule}")

    if "$ref" in schema:
        node = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        return validate(value, node, root, path, errors, limit)

    kind = schema.get("type")
    if kind is not None:
        kinds = kind if isinstance(kind, list) else [kind]
        if not any(_TYPES[k](value) for k in kinds):
            fail("Typ " + "/".join(kinds) + " erwartet")
            return errors
    if "const" in schema and (value != schema["const"] or isinstance(value, bool) != isinstance(schema["const"], bool)):
        fail("Wert nicht erlaubt")
        return errors
    if "enum" in schema and not any(value == option and type(value) is type(option) for option in schema["enum"]):
        fail("Wert nicht erlaubt")
        return errors

    if isinstance(value, str):
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            fail(f"länger als {schema['maxLength']} Zeichen")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            fail("Format ungültig")
        if schema.get("format") == "date":
            try:
                datetime.date.fromisoformat(value)
            except ValueError:
                fail("kein gültiges Datum")
    elif _TYPES["number"](value):
        if "minimum" in schema and value < schema["minimum"]:
            fail(f"kleiner als {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            fail(f"größer als {schema['maximum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            fail(f"nicht größer als {schema['exclusiveMinimum']}")
        if value != value or value in (float("inf"), float("-inf")):
            fail("keine endliche Zahl")
    elif isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            fail(f"weniger als {schema['minItems']} Einträge")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            fail(f"mehr als {schema['maxItems']} Einträge")
            return errors
        if "items" in schema:
            for index, item in enumerate(value):
                validate(item, schema["items"], root, f"{path}[{index}]", errors, limit)
    elif isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                fail(f"Feld {name} fehlt")
        props = schema.get("properties", {})
        for name, item in value.items():
            if name in props:
                validate(item, props[name], root, f"{path}.{name}", errors, limit)
            elif schema.get("additionalProperties") is False:
                fail(f"Feld {name} nicht erlaubt")
    return errors

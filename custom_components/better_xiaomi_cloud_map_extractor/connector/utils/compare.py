"""Comparing stored settings with what Xiaomi Cloud lists."""


def same_value(value: object) -> object:
    """A stored or listed value as compared: a hex token typed in capitals or a host with spaces
    around it (v2 YAML) is the same as the cloud's."""
    return value.strip().lower() if isinstance(value, str) else value

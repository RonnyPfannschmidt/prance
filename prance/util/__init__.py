"""This submodule contains utility code for Prance."""

__author__ = "Jens Finkhaeuser"
__copyright__ = "Copyright (c) 2016-2021 Jens Finkhaeuser"
__license__ = "MIT"
__all__ = ("exceptions", "formats", "fs", "iterators", "path", "resolver", "url")


def stringify_keys(data):
    """
    Recursively stringify keys in a dict-like object.

    :param dict-like data: A dict-like object to stringify keys in.
    :return: A new dict-like object of the same type with stringified keys,
        but the same values.
    """
    from collections.abc import Mapping
    from typing import Any

    assert isinstance(data, Mapping)

    ret: Any = type(data)()
    for key, value in data.items():
        if not isinstance(key, str):
            key = str(key)
        if isinstance(value, Mapping):
            value = stringify_keys(value)
        ret[key] = value
    return ret


def validation_backends():
    """Return a list of validation backends supported by the environment.

    Preference order favours actively maintained backends that support
    modern OpenAPI versions: openapi-spec-validator, then the deprecated
    swagger-spec-validator (Swagger 2.0 only), then deprecated flex.
    """
    ret = []

    try:
        import openapi_spec_validator  # noqa: F401

        ret.append("openapi-spec-validator")  # pragma: nocover
    except (ImportError, SyntaxError):  # pragma: nocover
        pass

    try:
        import swagger_spec_validator  # noqa: F401

        ret.append("swagger-spec-validator")  # pragma: nocover
    except (ImportError, SyntaxError):  # pragma: nocover
        pass

    try:
        import flex  # noqa: F401

        ret.append("flex")  # pragma: nocover
    except (ImportError, SyntaxError):  # pragma: nocover
        pass

    return tuple(ret)


def default_validation_backend():
    """Return the default validation backend, or raise an error."""
    backends = validation_backends()
    if len(backends) <= 0:  # pragma: nocover
        raise RuntimeError(
            "No validation backend available! Install "
            '"openapi-spec-validator" (prance[osv]).'
        )
    return backends[0]

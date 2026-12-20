import re

from django.core.validators import BaseValidator
from django.utils.deconstruct import deconstructible

__all__ = ("AddressFamilyValidator", "MACAddressValidator")


@deconstructible
class AddressFamilyValidator(BaseValidator):
    compare = lambda self, value, version: value.version != version  # noqa: E731
    message = "Enter a valid IPv%(limit_value)s address."
    code = "address_version"


@deconstructible
class MACAddressValidator(BaseValidator):
    """Not used, migration net.0007 imports it. `MACAddressField` checks the format itself."""

    compare = lambda self, value: (  # noqa: E731
        re.match(r"[0-9a-f]{2}([-:.]?)[0-9a-f]{2}(\\1[0-9a-f]{2}){4}$", value.lower())
        or re.match(r"([0-9a-f]{4}\.){2}[0-9a-f]{4}$", value.lower())
    )
    message = "Enter a valid Ethernet MAC address."
    code = "address_value"

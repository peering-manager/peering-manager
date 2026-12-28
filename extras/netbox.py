from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pynetbox
import requests
from django.conf import settings

from .ixapi import TimeoutSession

if TYPE_CHECKING:
    from pynetbox.core.response import RecordSet

__all__ = ("NetBox", "NetBoxError")

logger = logging.getLogger("peering.manager.netbox")


class NetBoxError(Exception):
    """
    Raised when devices cannot be retrieved from NetBox.
    """


class NetBox:
    """
    Class used to interact with the NetBox API.
    """

    def __init__(self) -> None:
        self.api: pynetbox.api | None = None
        if settings.NETBOX_URL:
            self.api = pynetbox.api(
                settings.NETBOX_URL,
                token=settings.NETBOX_API_TOKEN,
                threading=settings.NETBOX_API_THREADING,
            )
            self.api.http_session = TimeoutSession(settings.NETBOX_API_TIMEOUT)
            # Enable/disable SSL verification on user request
            self.api.http_session.verify = settings.NETBOX_API_VERIFY_SSL

    def get_devices(self) -> RecordSet:
        """
        Return all devices found with the NetBox API.
        """
        if not settings.NETBOX_DEVICE_ROLES and not settings.NETBOX_TAGS:
            return self.api.dcim.devices.all()

        filter = {}
        if settings.NETBOX_DEVICE_ROLES:
            logger.debug(f"will call dcim.devices.filter: role={settings.NETBOX_DEVICE_ROLES}")
            filter["role"] = settings.NETBOX_DEVICE_ROLES
        if settings.NETBOX_TAGS:
            logger.debug(f"will call dcim.devices.filter: tag={settings.NETBOX_TAGS}")
            filter["tag"] = settings.NETBOX_TAGS
        return self.api.dcim.devices.filter(**filter)

    def get_device_choices(self) -> list[tuple[int, str]]:
        """
        Return the ID and the name of all devices found with the NetBox API.
        """
        choices = []
        try:
            for device in self.get_devices():
                try:
                    choices.append((device.id, device.display))
                except AttributeError:
                    # Fallback to hold API attribute
                    choices.append((device.id, device.display_name))
        except (pynetbox.RequestError, pynetbox.ContentError, requests.RequestException) as e:
            logger.warning(f"cannot retrieve devices from netbox: {e}")
            raise NetBoxError(str(e)) from e

        return choices

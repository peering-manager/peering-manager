# NetBox

Peering Manager has a little integration with NetBox to improve workflows
regarding devices (routers). In most cases, users of NetBox will prefer to
avoid duplicating data from NetBox. For this particular reason, two approaches
are proposed to users.

1. When creating or editing a router, and when using `NETBOX_API`,
   `NETBOX_API_TOKEN` with a valid values, Peering Manager will propose to the
   user to select NetBox device from a dropdown list. This only create a link
   between the two sources of truth in a very basic way. If NetBox cannot be
   queried, the dropdown list is replaced by an input for the device ID.
2. Another more advanced integration, that can only works if the first one is
   also active, is to point a NetBox webhook on one of Peering Manager's API
   endpoint. In this way, Peering Manager will be able to create/update/delete
   devices based on what NetBox will send. The webhook is triggered by an event
   rule for the `dcim.device` object type, with the object created, updated and
   deleted events. An example of NetBox' webhook is displayed below. The
   webhook method must be `POST`, the URL must point to
   `/api/devices/routers/update-from-netbox/` and additional headers must
   contain the authentication header like `Authorization: Token <the token>`.
   The body template must be left empty.

![NetBox Webhook](../media/third-party/netbox-devices-webhook.png "NetBox Webhook")

Example of required minimal data for the webhook integration to work (other
data won't be used, if included):

```json
{
    "event": "deleted",
    "object_type": "dcim.device",
    "data": {
        "id": 1,
        "display": "etz-router01.as201281.net",
        "name": "etz-router01.as201281.net",
        "role": {
            "id": 7,
            "url": "/api/dcim/device-roles/7/",
            "display": "Router",
            "name": "Router",
            "slug": "router"
        },
        "platform": {
            "id": 3,
            "url": "/api/dcim/platforms/3/",
            "display": "Juniper Junos",
            "name": "Juniper Junos",
            "slug": "juniper-junos"
        },
        "status": {
            "value": "active",
            "label": "Active"
        },
        "local_context_data": null,
        "tags": []
    }
}
```

The webhook only updates the platform and the status of a known router. The
status of a router in maintenance is kept, it must be changed by hand once the
maintenance is over. A device without a platform gives a router without a
platform. Devices that do not match `NETBOX_DEVICE_ROLES` or `NETBOX_TAGS` get a
`400` response, which NetBox records as a failed job: use conditions in the
event rule to avoid sending them.

This has been tested with NetBox 4.7.

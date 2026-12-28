from django.conf import settings
from django.db import IntegrityError
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.routers import APIRootView

from core.api.serializers import JobSerializer
from core.models import Job
from peering_manager.api.viewsets import PeeringManagerModelViewSet

from ..enums import DeviceStatus
from ..filtersets import ConfigurationFilterSet, PlatformFilterSet, RouterFilterSet
from ..jobs import (
    poll_bgp_sessions,
    push_configuration_to_data_source,
    push_diff_to_data_source,
    render_configuration,
    set_napalm_configuration,
    test_napalm_connection,
)
from ..models import Configuration, Platform, Router
from .serializers import (
    ConfigurationSerializer,
    PlatformSerializer,
    RouterConfigureSerializer,
    RouterPushDiffSerializer,
    RouterSerializer,
)

MAINTENANCE_STATUSES = (DeviceStatus.PRE_MAINTENANCE, DeviceStatus.MAINTENANCE, DeviceStatus.POST_MAINTENANCE)


class DevicesRootView(APIRootView):
    def get_view_name(self):
        return "Devices"


class ConfigurationViewSet(PeeringManagerModelViewSet):
    queryset = Configuration.objects.all()
    serializer_class = ConfigurationSerializer
    filterset_class = ConfigurationFilterSet


class PlatformViewSet(PeeringManagerModelViewSet):
    queryset = Platform.objects.all()
    serializer_class = PlatformSerializer
    filterset_class = PlatformFilterSet


class RouterViewSet(PeeringManagerModelViewSet):
    queryset = Router.objects.all()
    serializer_class = RouterSerializer
    filterset_class = RouterFilterSet

    @extend_schema(
        operation_id="devices_routers_configuration",
        responses={
            202: OpenApiResponse(
                response=JobSerializer,
                description="Job scheduled to render the router configuration.",
            ),
            403: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="The user does not have the permission to render a configuration.",
            ),
            404: OpenApiResponse(response=OpenApiTypes.OBJECT, description="The router does not exist."),
        },
    )
    @action(detail=True, methods=["get"], url_path="configuration")
    def configuration(self, request, pk=None):
        # Check user permission first
        if not request.user.has_perm("devices.view_router_configuration"):
            return Response(status=status.HTTP_403_FORBIDDEN)

        router = self.get_object()
        job = Job.enqueue(
            render_configuration,
            router,
            name="devices.router.render_configuration",
            object=router,
            user=request.user,
        )
        return Response(
            JobSerializer(instance=job, context={"request": request}).data,
            status=status.HTTP_202_ACCEPTED,
        )

    @extend_schema(
        operation_id="devices_routers_configure",
        request=RouterConfigureSerializer,
        responses={
            202: OpenApiResponse(
                response=JobSerializer,
                description="Job scheduled to render configure routers.",
            ),
            400: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="Invalid list of routers provided.",
            ),
            403: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="The user does not have the permission to configure routers.",
            ),
            404: OpenApiResponse(response=OpenApiTypes.OBJECT, description="The router does not exist."),
        },
    )
    @action(detail=False, methods=["post"], url_path="configure")
    def configure(self, request):
        # Check user permission first
        if not request.user.has_perm("devices.deploy_router_configuration"):
            return Response(None, status=status.HTTP_403_FORBIDDEN)

        # Make sure request is valid
        serializer = RouterConfigureSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        router_ids = serializer.validated_data.get("routers")
        if len(router_ids) < 1:
            raise ValidationError("routers list must not be empty")
        commit = serializer.validated_data.get("commit")

        routers = Router.objects.filter(pk__in=router_ids)
        if not routers:
            return Response(status=status.HTTP_404_NOT_FOUND)

        jobs = []
        for router in routers:
            job = Job.enqueue(
                set_napalm_configuration,
                router,
                commit,
                name="devices.router.set_napalm_configuration",
                object=router,
                user=request.user,
            )
            jobs.append(job)

        return Response(
            JobSerializer(jobs, many=True, context={"request": request}).data,
            status=status.HTTP_202_ACCEPTED,
        )

    @extend_schema(
        operation_id="devices_routers_poll_bgp_sessions",
        responses={
            202: OpenApiResponse(
                response=JobSerializer,
                description="Job scheduled to poll BGP sessions.",
            ),
            403: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="The user does not have the permission to poll BGP sessions state.",
            ),
            404: OpenApiResponse(
                response=OpenApiTypes.OBJECT,
                description="The router does not exist.",
            ),
        },
    )
    @action(detail=True, methods=["post"], url_path="poll-bgp-sessions")
    def poll_bgp_sessions(self, request, pk=None):
        # Check user permission first
        if not request.user.has_perm("peering.change_directpeeringsession") or not request.user.has_perm(
            "peering.change_internetexchangepeeringsession"
        ):
            return Response(status=status.HTTP_403_FORBIDDEN)

        router = self.get_object()
        job = Job.enqueue(
            poll_bgp_sessions,
            router,
            name="devices.router.poll_bgp_sessions",
            object=router,
            user=request.user,
        )
        return Response(
            data=JobSerializer(instance=job, context={"request": request}).data,
            status=status.HTTP_202_ACCEPTED,
        )

    @extend_schema(
        operation_id="devices_routers_test_napalm_connection",
        request=RouterConfigureSerializer,
        responses={
            202: OpenApiResponse(
                response=JobSerializer,
                description="Job scheduled to test the router NAPALM connection.",
            ),
            404: OpenApiResponse(response=OpenApiTypes.OBJECT, description="The router does not exist."),
        },
    )
    @action(detail=True, methods=["get"], url_path="test-napalm-connection")
    def test_napalm_connection(self, request, pk=None):
        router = self.get_object()
        job = Job.enqueue(
            test_napalm_connection,
            router,
            name="devices.router.test_napalm_connection",
            object=router,
            user=request.user,
        )
        return Response(
            JobSerializer(instance=job, context={"request": request}).data,
            status=status.HTTP_202_ACCEPTED,
        )

    @extend_schema(
        operation_id="devices_routers_update_from_netbox",
        request=OpenApiTypes.OBJECT,
        responses={
            200: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="NetBox webhook has been processed successfully.",
            ),
            201: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="The device creation has been processed successfully.",
            ),
            400: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="The webhook body did not have the required data to take action.",
            ),
            403: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="The user does not have the permission to manage devices.",
            ),
            404: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="The device given in the webhook cannot be found.",
            ),
            409: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="A router not linked to this device already uses its name.",
            ),
            501: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="The device platform in the webhook does not match an avilable platform.",
            ),
        },
    )
    @action(detail=False, methods=["post"], url_path="update-from-netbox")
    def update_from_netbox(self, request):
        # Check user permission first
        if not self._can_sync_routers(request.user):
            return Response(status=status.HTTP_403_FORBIDDEN)

        try:
            event = request.data["event"]
            data = request.data["data"]
        except KeyError:
            # Fail if we do not find required keys
            return Response(status=status.HTTP_400_BAD_REQUEST)

        # Other models, such as virtual machines, look like a device but are not routers
        object_type = request.data.get("object_type", "dcim.device")
        if object_type != "dcim.device" or request.data.get("model", "device") != "device":
            return Response(status=status.HTTP_400_BAD_REQUEST)

        for i in ("id", "local_context_data", "name", "platform", "status"):
            if i not in data:
                # Fail if we do not find required keys
                return Response(status=status.HTTP_400_BAD_REQUEST)

        # `device_role` has been replaced by `role` in NetBox
        role = data.get("role") or data.get("device_role")
        if not role:
            return Response(status=status.HTTP_400_BAD_REQUEST)

        # Fail if not in device roles and/or not with correct tag(s)
        if settings.NETBOX_DEVICE_ROLES and role["slug"] not in settings.NETBOX_DEVICE_ROLES:
            return Response(status=status.HTTP_400_BAD_REQUEST)
        if settings.NETBOX_TAGS:
            tags = {t["slug"] for t in data.get("tags", [])}
            if not tags.intersection(settings.NETBOX_TAGS):
                return Response(status=status.HTTP_400_BAD_REQUEST)

        if event == "deleted":
            number, _ = Router.objects.filter(netbox_device_id=data["id"]).delete()
            return Response(status=status.HTTP_200_OK if number else status.HTTP_404_NOT_FOUND)

        platform = None
        if data["platform"]:
            try:
                # Platform slugs must be the same in NetBox and Peering Manager
                platform = Platform.objects.get(slug=data["platform"]["slug"])
            except Platform.DoesNotExist:
                # If platform does not exist, we can proceed
                return Response(status=status.HTTP_501_NOT_IMPLEMENTED)
        # Map NetBox status to Peering Manager's
        device_status = DeviceStatus.ENABLED if data["status"]["value"] == "active" else DeviceStatus.DISABLED

        return self._create_or_update_router(
            lookup={"netbox_device_id": data["id"]},
            name=data["name"],
            platform=platform,
            device_status=device_status,
            local_context_data=data["local_context_data"],
        )

    @staticmethod
    def _can_sync_routers(user):
        return (
            user.has_perm("devices.add_router")
            and user.has_perm("devices.change_router")
            and user.has_perm("devices.delete_router")
        )

    @staticmethod
    def _create_or_update_router(lookup, name, platform, device_status, local_context_data):
        """
        Create or update a router linked to a device from a source of truth.

        Only the platform and the status of a known router are updated, its name and
        hostname may have been changed on purpose in Peering Manager. The status of a
        router in maintenance is kept as the source of truth does not know about it.
        """
        try:
            router, created = Router.objects.get_or_create(
                **lookup,
                defaults={
                    "name": name,
                    "hostname": name,
                    "status": device_status,
                    "platform": platform,
                    "local_context_data": local_context_data,
                },
            )
        except IntegrityError:
            return Response(status=status.HTTP_409_CONFLICT)

        if created:
            return Response(status=status.HTTP_201_CREATED)

        router.platform = platform
        if router.status not in MAINTENANCE_STATUSES:
            router.status = device_status
        router.save()
        return Response(status=status.HTTP_200_OK)

    @extend_schema(
        operation_id="devices_routers_push_datasource",
        request=RouterConfigureSerializer,
        responses={
            202: OpenApiResponse(
                response=JobSerializer,
                description="Job scheduled to push router configurations to data sources.",
            ),
            400: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="Invalid list of routers provided.",
            ),
            403: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="The user does not have the permission to push router configurations to data sources.",
            ),
            404: OpenApiResponse(response=OpenApiTypes.OBJECT, description="The router does not exist."),
        },
    )
    @action(detail=False, methods=["post"], url_path="push-datasource")
    def push_datasource(self, request):
        # Check user permission first
        if not request.user.has_perm("devices.push_router_configuration_to_data_source"):
            return Response(None, status=status.HTTP_403_FORBIDDEN)

        # Make sure request is valid
        serializer = RouterConfigureSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        router_ids = serializer.validated_data.get("routers")
        if len(router_ids) < 1:
            raise ValidationError("routers list must not be empty")

        routers = Router.objects.filter(pk__in=router_ids)
        if not routers:
            return Response(status=status.HTTP_404_NOT_FOUND)

        jobs = []
        for router in routers:
            job = Job.enqueue(
                push_configuration_to_data_source,
                router,
                name="devices.router.push_to_data_source",
                object=router,
                user=request.user,
            )
            jobs.append(job)

        return Response(
            JobSerializer(jobs, many=True, context={"request": request}).data,
            status=status.HTTP_202_ACCEPTED,
        )

    @extend_schema(
        operation_id="devices_routers_push_diff_datasource",
        request=RouterPushDiffSerializer,
        responses={
            202: OpenApiResponse(
                response=JobSerializer,
                description="Job scheduled to push configuration diff to data source.",
            ),
            400: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="Invalid request (missing fields, empty diff, or router without data source).",
            ),
            403: OpenApiResponse(
                response=OpenApiTypes.NONE,
                description="The user does not have the permission to push to data sources.",
            ),
        },
    )
    @action(detail=False, methods=["post"], url_path="push-diff-datasource")
    def push_diff_datasource(self, request):
        if not request.user.has_perm("devices.push_router_configuration_to_data_source"):
            return Response(status=status.HTTP_403_FORBIDDEN)

        serializer = RouterPushDiffSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        router = Router.objects.get(pk=serializer.validated_data["router"])
        diff_content = serializer.validated_data["diff_content"]

        job = Job.enqueue(
            push_diff_to_data_source,
            router,
            diff_content,
            name="devices.router.push_diff_to_data_source",
            object=router,
            user=request.user,
        )

        return Response(
            JobSerializer(instance=job, context={"request": request}).data,
            status=status.HTTP_202_ACCEPTED,
        )

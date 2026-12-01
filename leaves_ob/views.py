from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.utils import timezone
from django.db.models import Q

from leaves_ob.models import LeaveOBApplication, OvertimeApplication
from leaves_ob.serializers import (
    LeaveOBApplicationSerializer,
    LeaveOBActionSerializer,
    OvertimeApplicationSerializer,
    OvertimeActionSerializer,
)

from users.permissions import PagePermission, has_page_permission
from users.views import user_has_module_permission

class HasLeaveApprovalPermission(permissions.BasePermission):
    """
    RBAC permission for Leave & OB applications approval/rejection.
    Requires 'attendance:leaves:edit' (or parent module) or Superadmin.
    """
    def has_permission(self, request, view):
        # KEPT: multi-key check - resolve in Phase 3
        return user_has_module_permission(
            request.user,
            'attendance:leaves',
            action='edit',
        )


class HasOvertimeApprovalPermission(permissions.BasePermission):
    """
    RBAC permission for Overtime applications approval/rejection.
    Requires 'attendance:overtime:edit' (or 'attendance:leaves:edit' / parent module) or Superadmin.
    """
    def has_permission(self, request, view):
        return (
            has_page_permission(request.user, 'attendance:overtime', 'edit')
            or has_page_permission(request.user, 'attendance:leaves', 'edit')
        )


class CanWithdrawLeave(permissions.BasePermission):
    """
    Allows applicant to withdraw their own pending leave/OB application,
    or users with 'attendance:leaves:edit'.
    """
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated)

    def has_object_permission(self, request, view, obj):
        if has_page_permission(request.user, 'attendance:leaves', 'edit'):
            return True
        person = getattr(request.user, 'person', None)
        return person is not None and obj.person_id == person.id


class CanCancelOT(permissions.BasePermission):
    """
    Allows applicant to cancel their own pending overtime application,
    or users with 'attendance:overtime:edit'.
    """
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated)

    def has_object_permission(self, request, view, obj):
        if has_page_permission(request.user, 'attendance:overtime', 'edit'):
            return True
        person = getattr(request.user, 'person', None)
        return person is not None and obj.person_id == person.id


class LeaveOBViewSet(viewsets.ModelViewSet):
    """
    CRUD ViewSet for Leave & Official Business (OB) Applications (/api/leaves-ob/).
    """
    queryset = LeaveOBApplication.objects.filter(is_archived=False).select_related('person', 'reviewed_by')
    serializer_class = LeaveOBApplicationSerializer
    permission_classes = [permissions.IsAuthenticated, PagePermission]
    page_key = 'attendance:leaves'
    pagination_class = None

    def get_permissions(self):
        if self.action in ['my_leaves', 'create', 'list', 'retrieve']:
            return [permissions.IsAuthenticated()]
        if self.action == 'withdraw':
            return [permissions.IsAuthenticated(), CanWithdrawLeave()]
        return super().get_permissions()

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action in ['list', 'retrieve', 'withdraw'] and not has_page_permission(
            self.request.user, 'attendance:leaves', 'view'
        ):
            person = getattr(self.request.user, 'person', None)
            if person is None:
                return qs.none()
            qs = qs.filter(person=person)
        status_val = self.request.query_params.get('status')
        if status_val and status_val.upper() != 'ALL':
            qs = qs.filter(status__iexact=status_val)

        req_type = self.request.query_params.get('requestType') or self.request.query_params.get('request_type')
        if req_type and req_type.upper() != 'ALL':
            qs = qs.filter(request_type__iexact=req_type)

        person_id = self.request.query_params.get('person') or self.request.query_params.get('personId')
        if person_id:
            qs = qs.filter(person_id=person_id)

        start_date = self.request.query_params.get('startDate') or self.request.query_params.get('start_date')
        if start_date:
            qs = qs.filter(end_date__gte=start_date)

        end_date = self.request.query_params.get('endDate') or self.request.query_params.get('end_date')
        if end_date:
            qs = qs.filter(start_date__lte=end_date)

        search = self.request.query_params.get('search')
        if search and search.strip():
            q = search.strip()
            qs = qs.filter(
                Q(person__name__icontains=q) |
                Q(reason__icontains=q) |
                Q(location__icontains=q)
            )

        return qs

    def perform_create(self, serializer):
        # Auto-link person if not explicitly passed and user has linked person
        person = serializer.validated_data.get('person')
        if not person:
            person = getattr(self.request.user, 'person', None)
            if not person:
                from users.models import Person
                person = Person.objects.filter(user=self.request.user).first() or Person.objects.filter(name__iexact=self.request.user.username).first()
            if person:
                serializer.save(person=person)
                return
        serializer.save()

    @action(detail=False, methods=['get'], url_path='my-leaves')
    def my_leaves(self, request):
        person = getattr(request.user, 'person', None)
        if not person:
            return Response([])
        records = LeaveOBApplication.objects.filter(
            person=person,
            is_archived=False
        ).select_related('person', 'reviewed_by').order_by('-start_date')
        serializer = self.get_serializer(records, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'], url_path='action', permission_classes=[permissions.IsAuthenticated, HasLeaveApprovalPermission])
    def process_action(self, request, pk=None):
        """
        HR Review / Approval / Rejection endpoint.
        """
        application = self.get_object()
        serializer = LeaveOBActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        action_type = serializer.validated_data['action']
        remarks = serializer.validated_data.get('remarks', '')

        if action_type == 'APPROVED':
            from biometrics_attendance.models import AttendanceRecord
            if AttendanceRecord.objects.filter(
                person=application.person,
                date__gte=application.start_date,
                date__lte=application.end_date,
                is_locked=True
            ).exists():
                return Response(
                    {"detail": "Cannot approve application: the date range contains locked attendance records."},
                    status=status.HTTP_400_BAD_REQUEST
                )

        application.status = action_type
        application.reviewed_by = request.user
        application.review_remarks = remarks
        application.reviewed_at = timezone.now()
        application.save()

        return Response(LeaveOBApplicationSerializer(application).data)

    @action(detail=True, methods=['post'], url_path='withdraw', permission_classes=[permissions.IsAuthenticated, CanWithdrawLeave])
    def withdraw(self, request, pk=None):
        """
        Allows applicant to withdraw a pending application.
        """
        application = self.get_object()
        if application.status != 'PENDING':
            return Response(
                {"detail": "Only pending applications can be withdrawn."},
                status=status.HTTP_400_BAD_REQUEST
            )
        application.status = 'WITHDRAWN'
        application.save()
        return Response(LeaveOBApplicationSerializer(application).data)


class OvertimeApplicationViewSet(viewsets.ModelViewSet):
    """
    CRUD ViewSet for Overtime Applications (/api/overtime/).
    """
    queryset = OvertimeApplication.objects.filter(is_archived=False).select_related('person', 'reviewed_by')
    serializer_class = OvertimeApplicationSerializer
    permission_classes = [permissions.IsAuthenticated, PagePermission]
    page_key = 'attendance:overtime'
    pagination_class = None

    def get_permissions(self):
        if self.action in ['my_overtime', 'create', 'list', 'retrieve']:
            return [permissions.IsAuthenticated()]
        if self.action == 'cancel':
            return [permissions.IsAuthenticated(), CanCancelOT()]
        return super().get_permissions()

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action in ['list', 'retrieve', 'cancel'] and not has_page_permission(
            self.request.user, 'attendance:overtime', 'view'
        ):
            person = getattr(self.request.user, 'person', None)
            if person is None:
                return qs.none()
            qs = qs.filter(person=person)
        status_val = self.request.query_params.get('status')
        if status_val and status_val.upper() != 'ALL':
            qs = qs.filter(status__iexact=status_val)

        person_id = self.request.query_params.get('person') or self.request.query_params.get('personId')
        if person_id:
            qs = qs.filter(person_id=person_id)

        date_val = self.request.query_params.get('date')
        if date_val:
            qs = qs.filter(date=date_val)

        start_date = self.request.query_params.get('startDate') or self.request.query_params.get('start_date')
        if start_date:
            qs = qs.filter(date__gte=start_date)

        end_date = self.request.query_params.get('endDate') or self.request.query_params.get('end_date')
        if end_date:
            qs = qs.filter(date__lte=end_date)

        search = self.request.query_params.get('search')
        if search and search.strip():
            q = search.strip()
            qs = qs.filter(
                Q(person__name__icontains=q) |
                Q(reason__icontains=q)
            )

        return qs

    def perform_create(self, serializer):
        # Auto-link person if not explicitly passed and user has linked person
        person = serializer.validated_data.get('person')
        if not person:
            person = getattr(self.request.user, 'person', None)
            if not person:
                from users.models import Person
                person = Person.objects.filter(user=self.request.user).first() or Person.objects.filter(name__iexact=self.request.user.username).first()
            if person:
                serializer.save(person=person)
                return
        serializer.save()

    @action(detail=False, methods=['get'], url_path='my-overtime')
    def my_overtime(self, request):
        person = getattr(request.user, 'person', None)
        if not person:
            return Response([])
        records = OvertimeApplication.objects.filter(
            person=person,
            is_archived=False
        ).select_related('person', 'reviewed_by').order_by('-date', '-created_at')
        serializer = self.get_serializer(records, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'], url_path='action', permission_classes=[permissions.IsAuthenticated, HasOvertimeApprovalPermission])
    def process_action(self, request, pk=None):
        """
        HR Review / Approval / Rejection endpoint.
        """
        application = self.get_object()
        serializer = OvertimeActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        action_type = serializer.validated_data['action']
        remarks = serializer.validated_data.get('remarks', '')

        application.status = action_type
        application.reviewed_by = request.user
        application.review_remarks = remarks
        application.reviewed_at = timezone.now()
        application.save()

        return Response(OvertimeApplicationSerializer(application).data)

    @action(detail=True, methods=['post'], url_path='cancel', permission_classes=[permissions.IsAuthenticated, CanCancelOT])
    def cancel(self, request, pk=None):
        """
        Allows applicant to cancel a pending application.
        """
        application = self.get_object()
        if application.status != 'PENDING':
            return Response(
                {"detail": "Only pending applications can be cancelled."},
                status=status.HTTP_400_BAD_REQUEST
            )
        application.status = 'CANCELLED'
        application.save()
        return Response(OvertimeApplicationSerializer(application).data)

from datetime import datetime, date, time
from decimal import Decimal
from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.response import Response
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from django.utils import timezone
from django.db.models import Q

from biometrics_attendance.models import (
    BiometricImportBatch, BiometricLog, AttendanceRecord,
    AbnormalClocking, AttendancePeriod, AttendanceSummary
)
from biometrics_attendance.serializers import (
    BiometricImportBatchSerializer, BiometricLogSerializer, AttendanceRecordSerializer,
    AbnormalClockingSerializer, JustifyExceptionSerializer, FieldLogSerializer,
    AttendancePeriodSerializer, AttendanceSummarySerializer
)
from biometrics_attendance.engine import process_biometric_import
from users.models import Person
from users.permissions import PagePermission, has_page_permission
from users.views import user_has_module_permission

class HasBiometricUploadPermission(permissions.BasePermission):
    """
    RBAC permission for biometric upload endpoint.
    Requires 'attendance:biometrics' view/edit permission or Superadmin.
    """
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        # KEPT: multi-key check - resolve in Phase 3
        if request.method in permissions.SAFE_METHODS:
            return user_has_module_permission(
                request.user,
                'attendance:biometrics',
                action='view',
            )
        return user_has_module_permission(
            request.user,
            'attendance:biometrics',
            action='edit',
        )

class BiometricImportViewSet(viewsets.ModelViewSet):
    """
    ViewSet for Biometric Import Batches and File Processing.
    """
    queryset = BiometricImportBatch.objects.all().order_by('-imported_at')
    serializer_class = BiometricImportBatchSerializer
    permission_classes = [permissions.IsAuthenticated, HasBiometricUploadPermission]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    @action(detail=False, methods=['post'], url_path='upload')
    def upload_file(self, request):
        """
        Uploads and parses biometric timecard files (07Statistic.xls, .xlsx, .csv).
        """
        file_obj = request.FILES.get('file')
        if not file_obj:
            return Response(
                {"detail": "No file uploaded. Please upload a valid .xls, .xlsx, or .csv file."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Duplicate file detection: block re-upload of the same filename
        if BiometricImportBatch.objects.filter(file_name=file_obj.name).exists():
            existing = BiometricImportBatch.objects.filter(
                file_name=file_obj.name
            ).order_by('-imported_at').first()
            imported_at = existing.imported_at.strftime('%b %d, %Y %I:%M %p') if existing.imported_at else 'previously'
            return Response(
                {
                    "detail": (
                        f"This file has already been imported. "
                        f"\"{file_obj.name}\" was uploaded on {imported_at}. "
                        f"To re-import, delete the existing batch first."
                    ),
                    "duplicate": True,
                    "existing_batch_id": str(existing.id),
                    "success": False,
                },
                status=status.HTTP_409_CONFLICT
            )

        try:
            result = process_biometric_import(
                file_obj=file_obj,
                file_name=file_obj.name,
                user_identifier=request.user.username
            )
        except Exception as e:
            return Response(
                {"detail": f"Failed to parse biometric file: {str(e)}", "success": False},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not result['success']:
            return Response(result, status=status.HTTP_400_BAD_REQUEST)

        return Response(result, status=status.HTTP_200_OK)

    def destroy(self, request, *args, **kwargs):
        """
        Deletes a biometric batch and any associated unlocked attendance records and raw logs.
        """
        instance = self.get_object()
        file_name = instance.file_name
        batch_id = str(instance.id)

        deleted_logs_count = instance.raw_logs.all().delete()[0]
        deleted_att_count = instance.attendance_records.filter(is_locked=False).delete()[0]
        instance.delete()

        from settings.models import AuditLog
        AuditLog.objects.create(
            table_name='biometric_import_batches',
            action='DELETE',
            changed_by=request.user.username if request.user else 'SYSTEM',
            new_data=f"Deleted biometric import batch '{file_name}' ({batch_id}): {deleted_logs_count} logs, {deleted_att_count} attendance records removed."
        )

        return Response({
            'success': True,
            'message': f"Biometric batch '{file_name}' and its associated records were successfully deleted."
        }, status=status.HTTP_200_OK)

    @action(detail=False, methods=['delete', 'post'], url_path='clear-latest')
    def clear_latest(self, request):
        """
        Deletes the most recently uploaded biometric batch and its records.
        """
        latest = BiometricImportBatch.objects.order_by('-imported_at').first()
        if not latest:
            return Response({'success': True, 'message': 'No biometric batches to delete.'}, status=status.HTTP_200_OK)

        file_name = latest.file_name
        batch_id = str(latest.id)
        deleted_logs_count = latest.raw_logs.all().delete()[0]
        deleted_att_count = latest.attendance_records.filter(is_locked=False).delete()[0]
        latest.delete()

        from settings.models import AuditLog
        AuditLog.objects.create(
            table_name='biometric_import_batches',
            action='DELETE',
            changed_by=request.user.username if request.user else 'SYSTEM',
            new_data=f"Cleared latest biometric batch '{file_name}' ({batch_id}): {deleted_logs_count} logs, {deleted_att_count} attendance records removed."
        )

        return Response({
            'success': True,
            'message': f"Latest biometric batch '{file_name}' deleted successfully."
        }, status=status.HTTP_200_OK)

class HasFieldLogPermission(permissions.BasePermission):
    """
    Allows users with 'attendance:edit' OR employees logging a field punch for their own linked Person.
    """
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if has_page_permission(user, 'attendance', 'edit'):
            return True
        person = getattr(user, 'person', None)
        if person is None:
            return False
        req_person_id = request.data.get('person_id') or request.data.get('person')
        if not req_person_id:
            return False
        return str(req_person_id) == str(person.id)


class AttendanceRecordViewSet(viewsets.ModelViewSet):
    """
    ViewSet for Querying and Updating Daily Attendance Records (/api/attendance/).
    """
    queryset = AttendanceRecord.objects.filter(is_archived=False).select_related('person', 'batch')
    serializer_class = AttendanceRecordSerializer
    permission_classes = [permissions.IsAuthenticated, PagePermission]
    page_key = 'attendance'
    pagination_class = None

    def get_permissions(self):
        if self.action == 'my_attendance':
            return [permissions.IsAuthenticated()]
        if self.action == 'field_log':
            return [permissions.IsAuthenticated(), HasFieldLogPermission()]
        return super().get_permissions()

    def get_queryset(self):
        qs = super().get_queryset()
        person_id = self.request.query_params.get('person') or self.request.query_params.get('personId')
        if person_id:
            qs = qs.filter(person_id=person_id)

        biometric_id = self.request.query_params.get('biometricId') or self.request.query_params.get('biometric_id')
        if biometric_id:
            qs = qs.filter(person__biometric_id=biometric_id)

        start_date = self.request.query_params.get('startDate') or self.request.query_params.get('start_date')
        if start_date:
            qs = qs.filter(date__gte=start_date)

        end_date = self.request.query_params.get('endDate') or self.request.query_params.get('end_date')
        if end_date:
            qs = qs.filter(date__lte=end_date)

        date_val = self.request.query_params.get('date')
        if date_val:
            qs = qs.filter(date=date_val)

        status_val = self.request.query_params.get('status')
        if status_val and status_val.upper() != 'ALL':
            qs = qs.filter(status__iexact=status_val)

        person_type = self.request.query_params.get('personType') or self.request.query_params.get('person_type')
        if person_type and person_type.upper() != 'ALL':
            qs = qs.filter(person__person_type__iexact=person_type)

        search = self.request.query_params.get('search')
        if search and search.strip():
            q = search.strip()
            qs = qs.filter(
                Q(person__name__icontains=q) |
                Q(person__biometric_id__icontains=q) |
                Q(memo__icontains=q)
            )

        return qs

    @action(detail=False, methods=['get'], url_path='my-attendance')
    def my_attendance(self, request):
        person = getattr(request.user, 'person', None)
        if not person:
            return Response([])
        qs = AttendanceRecord.objects.filter(
            person=person,
            is_archived=False
        ).select_related('person', 'batch').order_by('-date')
        serializer = self.get_serializer(qs, many=True)
        return Response(serializer.data)

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.is_locked:
            return Response(
                {"detail": "Attendance record is locked and cannot be modified."},
                status=status.HTTP_400_BAD_REQUEST
            )
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.is_locked:
            return Response(
                {"detail": "Attendance record is locked and cannot be modified."},
                status=status.HTTP_400_BAD_REQUEST
            )
        return super().partial_update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.is_locked:
            return Response(
                {"detail": "Attendance record is locked and cannot be deleted."},
                status=status.HTTP_400_BAD_REQUEST
            )
        return super().destroy(request, *args, **kwargs)

    @action(detail=False, methods=['post'], url_path='field-log')
    def field_log(self, request):
        """
        Submits manual field / official business punch for offsite employees.
        """
        serializer = FieldLogSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        person = Person.objects.filter(id=data['person_id'], is_archived=False).first()
        if not person:
            return Response({"detail": "Personnel record not found."}, status=status.HTTP_404_NOT_FOUND)

        log_date = data['date']
        if AttendanceRecord.objects.filter(person=person, date=log_date, is_locked=True).exists():
            return Response(
                {"detail": "Cannot submit field log for a locked attendance date."},
                status=status.HTTP_400_BAD_REQUEST
            )
        am_in_t = data.get('am_in') or time(9, 0)
        pm_out_t = data.get('pm_out') or time(18, 0)
        dt_am_in = timezone.make_aware(
            datetime.combine(log_date, am_in_t),
            timezone.get_current_timezone(),
        )
        dt_pm_out = timezone.make_aware(
            datetime.combine(log_date, pm_out_t),
            timezone.get_current_timezone(),
        )

        worked_mins = max(0, int((dt_pm_out - dt_am_in).total_seconds() / 60) - 60)
        actual_hours = round(Decimal(worked_mins) / Decimal(60), 2)

        record, _ = AttendanceRecord.objects.update_or_create(
            person=person,
            date=log_date,
            defaults={
                'am_in': dt_am_in,
                'pm_out': dt_pm_out,
                'actual_hours': actual_hours,
                'required_hours': Decimal('8.00'),
                'status': 'BUSINESS_TRIP',
                'is_business_trip': True,
                'is_field_ob': True,
                'memo': f"Field OB Log at {data.get('location', 'Offsite')}. {data.get('reason', '')}".strip(),
                'is_archived': False
            }
        )
        return Response(AttendanceRecordSerializer(record).data, status=status.HTTP_201_CREATED)


from users.views import user_has_module_permission

class HasAttendanceExceptionPermission(permissions.BasePermission):
    """
    RBAC permission for AbnormalClockingViewSet.
    - list / retrieve: requires 'attendance:exceptions:view' (or parent module) or SUPER_ADMIN/HR management role.
    - justify: requires 'attendance:exceptions:edit' (or parent module) or SUPER_ADMIN/HR management role,
      OR the target record must belong to caller's own Person record (self-justify).
    - create / update / destroy: requires 'attendance:exceptions:edit' or management role.
    """
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        action = getattr(view, 'action', '')
        if action == 'justify':
            # Detail action: permit authenticated caller to reach has_object_permission
            return True
        # KEPT: multi-key check - resolve in Phase 3
        if action in ['list', 'retrieve'] or request.method in permissions.SAFE_METHODS:
            return user_has_module_permission(
                request.user,
                'attendance:exceptions',
                action='view',
            )
        return user_has_module_permission(
            request.user,
            'attendance:exceptions',
            action='edit',
        )

    def has_object_permission(self, request, view, obj):
        action = getattr(view, 'action', '')
        if action == 'justify':
            # Manager / Supervisor with edit permission can justify anyone
            # KEPT: multi-key check - resolve in Phase 3
            if user_has_module_permission(
                request.user,
                'attendance:exceptions',
                action='edit',
            ):
                return True
            # Otherwise, check if target record belongs to caller's own Person record
            user_person = getattr(request.user, 'person', None)
            if user_person and obj.person_id == user_person.id:
                return True
            if obj.person and getattr(obj.person, 'user_id', None) == request.user.id:
                return True
            return False

        # KEPT: multi-key check - resolve in Phase 3
        if action in ['retrieve'] or request.method in permissions.SAFE_METHODS:
            return user_has_module_permission(
                request.user,
                'attendance:exceptions',
                action='view',
            )
        return user_has_module_permission(
            request.user,
            'attendance:exceptions',
            action='edit',
        )


class AbnormalClockingViewSet(viewsets.ModelViewSet):
    """
    ViewSet for Anomaly Exceptions and Justifications (/api/attendance/exceptions/).
    """
    queryset = AbnormalClocking.objects.filter(is_archived=False).select_related('person', 'attendance_record', 'justified_by')
    serializer_class = AbnormalClockingSerializer
    permission_classes = [permissions.IsAuthenticated, HasAttendanceExceptionPermission]
    pagination_class = None

    def get_queryset(self):
        qs = super().get_queryset()
        status_filter = self.request.query_params.get('status')
        if status_filter and status_filter.upper() != 'ALL':
            qs = qs.filter(status__iexact=status_filter)

        person_id = self.request.query_params.get('person') or self.request.query_params.get('personId')
        if person_id:
            qs = qs.filter(person_id=person_id)

        start_date = self.request.query_params.get('startDate') or self.request.query_params.get('start_date')
        if start_date:
            qs = qs.filter(date__gte=start_date)

        end_date = self.request.query_params.get('endDate') or self.request.query_params.get('end_date')
        if end_date:
            qs = qs.filter(date__lte=end_date)

        return qs

    @action(detail=True, methods=['post'], url_path='justify')
    def justify(self, request, pk=None):
        """
        Supervisor / HR justification for tardiness or missing punch.
        """
        exception = self.get_object()
        serializer = JustifyExceptionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        exception.status = serializer.validated_data['status']
        exception.reason = serializer.validated_data['reason']
        exception.justified_by = request.user
        exception.justified_at = timezone.now()
        exception.save()

        # Update linked AttendanceRecord if excused
        if exception.attendance_record and exception.status in ('EXCUSED', 'JUSTIFIED', 'RESOLVED'):
            att = exception.attendance_record
            att.is_abnormal = False
            att.memo = (att.memo or '') + f" [Justified by {request.user.username}: {exception.reason}]"
            att.save()

        return Response(AbnormalClockingSerializer(exception).data)


class AttendancePeriodViewSet(viewsets.ModelViewSet):
    queryset = AttendancePeriod.objects.filter(is_archived=False)
    serializer_class = AttendancePeriodSerializer
    permission_classes = [permissions.IsAuthenticated, PagePermission]
    page_key = 'attendance'
    pagination_class = None


class AttendanceSummaryViewSet(viewsets.ModelViewSet):
    queryset = AttendanceSummary.objects.filter(is_archived=False).select_related('period', 'person')
    serializer_class = AttendanceSummarySerializer
    permission_classes = [permissions.IsAuthenticated, PagePermission]
    page_key = 'attendance'
    pagination_class = None
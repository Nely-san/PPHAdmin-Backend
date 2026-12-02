import requests
from django.conf import settings
from django.db import transaction, IntegrityError
from django.db.models import Case, When, Value, IntegerField
from django.utils import timezone
try:
    from google.oauth2 import id_token
    from google.auth.transport import requests as google_requests
except ImportError:
    id_token = None
    google_requests = None
from rest_framework import viewsets, permissions, status
from rest_framework import serializers as drf_serializers
from rest_framework.views import APIView
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenObtainPairView
from rest_framework_simplejwt.tokens import RefreshToken

from django.contrib.auth.tokens import default_token_generator
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.utils.encoding import force_bytes, force_str
from django.utils.dateparse import parse_date
from django.core.mail import send_mail

from users.models import (
    User,
    Person,
    PersonProfile,
    CharacterReference,
    Role,
    PagePermission,
    UserPagePermission,
    Notification,
    NotificationPreference,
    RegistrationSetting,
)
from users.serializers import (
    UserProfileSerializer,
    PersonDetailSerializer,
    PersonDetailAdminWriteSerializer,
    PersonProfileSelfServiceSerializer,
    CustomTokenObtainPairSerializer,
    RegisterSerializer,
    AccountApprovalSerializer,
    NotificationSerializer,
    NotificationPreferenceSerializer
)
from users.throttles import AuthLoginThrottle, PasswordResetThrottle
from biometrics_attendance.models import BiometricEnrollment
from audit.signals import record_audit_log

ROLE_ORDER_MAP = {
    'SUPER_ADMIN': 1,
    'ADMIN': 2,
}


from users.permissions import user_has_module_permission, has_page_permission  # noqa: F401


class HasUserManagementViewPermission(permissions.BasePermission):
    """
    Enforces authorization for User viewing endpoints (e.g. pending-approvals).
    Requires 'user-management:view' (or 'user-management') permission or SUPER_ADMIN.
    """
    def has_permission(self, request, view):
        return user_has_module_permission(
            request.user,
            'user-management',
            action='view',
        )


class HasUserManagementEditPermission(permissions.BasePermission):
    """
    Enforces authorization for User approval and rejection endpoints.
    Requires 'user-management:edit' (or 'user-management') permission or SUPER_ADMIN.
    """
    def has_permission(self, request, view):
        return user_has_module_permission(
            request.user,
            'user-management',
            action='edit',
        )


class HasUserManagementDeletePermission(permissions.BasePermission):
    """
    Enforces authorization for User archiving and deletion endpoints.
    Requires 'user-management:delete' (or 'user-management') permission or SUPER_ADMIN.
    """
    def has_permission(self, request, view):
        return user_has_module_permission(
            request.user,
            'user-management',
            action='delete',
        )


class HasUserListPermission(permissions.BasePermission):
    """
    Allows viewing user directory for SUPER_ADMIN/is_superuser or holders of
    view permission on user-management, roles-permissions, archive-vault, or hr-archive.
    """
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if not getattr(user, 'is_active', False) or getattr(user, 'is_archived', False):
            return False
        role_code = getattr(getattr(user, 'role', None), 'code', None)
        if getattr(user, 'is_superuser', False) or role_code == 'SUPER_ADMIN':
            return True
        return any(
            has_page_permission(user, key, 'view')
            for key in ('user-management', 'roles-permissions', 'archive-vault', 'hr-archive')
        )


class HasUserEditPermission(permissions.BasePermission):
    """
    Allows creating/editing user accounts for user-management:edit or roles-permissions:edit,
    plus narrow archive-state restoration (is_active/is_archived/email only) for archive-vault:edit.
    Blocks privilege-escalation keys on payloads from callers without sufficient privilege.
    """
    PRIVILEGE_READONLY_KEYS = frozenset({
        'is_staff',
        'approval_status',
        'approved_by',
        'approved_at',
        'rejection_reason',
    })
    PERM_KEYS = frozenset({
        'page_codes',
        'pageCodes',
        'custom_permissions',
        'customPermissions',
    })
    RESTORE_ONLY_KEYS = frozenset({
        'is_active',
        'isActive',
        'is_archived',
        'isArchived',
        'email',
    })

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if not getattr(user, 'is_active', False) or getattr(user, 'is_archived', False):
            return False

        role_code = getattr(getattr(user, 'role', None), 'code', None)
        is_super_admin = bool(getattr(user, 'is_superuser', False) or role_code == 'SUPER_ADMIN')
        can_edit_users = has_page_permission(user, 'user-management', 'edit')
        can_edit_roles = has_page_permission(user, 'roles-permissions', 'edit')
        can_edit_vault = has_page_permission(user, 'archive-vault', 'edit')

        data = getattr(request, 'data', None)
        keys = set(data.keys()) if hasattr(data, 'keys') else set()

        if is_super_admin or can_edit_users or can_edit_roles:
            if not is_super_admin and (keys & self.PRIVILEGE_READONLY_KEYS):
                return False
            if not can_edit_users and (keys & self.PERM_KEYS):
                return False
            return True

        if can_edit_vault and request.method in ('PUT', 'PATCH'):
            return bool(keys) and keys.issubset(self.RESTORE_ONLY_KEYS)

        return False


class UserViewSet(viewsets.ModelViewSet):
    """
    User account management with Single Super Admin, Undeletable Super Admin protections,
    and Account Review & Approval Lifecycle.
    """
    queryset = User.objects.all()
    serializer_class = UserProfileSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        qs = User.objects.select_related(
            'role', 'approved_by', 'person', 'person__profile_extension'
        ).prefetch_related(
            'role__permissions',
            'custom_permissions',
            'person__profile_extension__character_references',
        )
        # Detail actions do not restrict queryset by list filters
        if self.action and self.action not in ['list', 'pending_approvals']:
            return qs

        include_archived = self.request.query_params.get('include_archived', 'false').lower() == 'true'
        include_pending = self.request.query_params.get('include_pending', 'false').lower() == 'true'
        if not include_archived:
            qs = qs.filter(is_archived=False)
        
        approval_status = self.request.query_params.get('approval_status')
        if approval_status:
            qs = qs.filter(approval_status=approval_status.upper())
        elif not include_pending:
            qs = qs.filter(approval_status='APPROVED', is_active=True)
            
        role_when_clauses = [When(role__code=code, then=Value(rank)) for code, rank in ROLE_ORDER_MAP.items()]

        qs = qs.annotate(
            is_pending_order=Case(
                When(approval_status='PENDING', is_archived=False, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            ),
            role_hierarchy_order=Case(
                *role_when_clauses,
                default=Value(99),
                output_field=IntegerField(),
            )
        ).order_by('is_pending_order', 'role_hierarchy_order', 'username')

        return qs

    def get_permissions(self):
        if self.action == 'destroy':
            return [permissions.IsAuthenticated(), HasUserManagementDeletePermission()]
        if self.action in ['list', 'retrieve']:
            return [permissions.IsAuthenticated(), HasUserListPermission()]
        if self.action in ['create', 'update', 'partial_update']:
            return [permissions.IsAuthenticated(), HasUserEditPermission()]
        return super().get_permissions()

    def destroy(self, request, *args, **kwargs):
        user = self.get_object()
        if user.role and user.role.code == 'SUPER_ADMIN':
            return Response(
                {"detail": "The Super Admin account is permanent and cannot be deleted or deactivated."},
                status=status.HTTP_400_BAD_REQUEST
            )
        user.is_active = False
        user.save(update_fields=['is_active'])
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'], url_path='archive', permission_classes=[permissions.IsAuthenticated, HasUserManagementDeletePermission])
    def archive_user(self, request, pk=None):
        user = self.get_object()
        if user.role and user.role.code == 'SUPER_ADMIN':
            return Response(
                {"detail": "The Super Admin account cannot be deactivated."},
                status=status.HTTP_400_BAD_REQUEST
            )
        user.is_active = False
        user.save(update_fields=['is_active'])
        return Response(self.get_serializer(user).data)

    @action(detail=True, methods=['post'], url_path='deactivate', permission_classes=[permissions.IsAuthenticated, HasUserManagementEditPermission])
    def deactivate_user(self, request, pk=None):
        user = self.get_object()
        if user.role and user.role.code == 'SUPER_ADMIN':
            return Response(
                {"detail": "The Super Admin account cannot be deactivated."},
                status=status.HTTP_400_BAD_REQUEST
            )
        user.is_active = False
        user.save(update_fields=['is_active'])
        return Response(self.get_serializer(user).data)

    @action(detail=True, methods=['post'], url_path='unarchive', permission_classes=[permissions.IsAuthenticated, HasUserManagementEditPermission])
    def unarchive_user(self, request, pk=None):
        user = self.get_object()
        user.is_active = True
        user.save(update_fields=['is_active'])
        return Response(self.get_serializer(user).data)

    @action(detail=True, methods=['post'], url_path='activate', permission_classes=[permissions.IsAuthenticated, HasUserManagementEditPermission])
    def activate_user(self, request, pk=None):
        user = self.get_object()
        user.is_active = True
        user.save(update_fields=['is_active'])
        return Response(self.get_serializer(user).data)

    @action(detail=False, methods=['get'], url_path='pending-approvals', permission_classes=[permissions.IsAuthenticated, HasUserManagementViewPermission])
    def pending_approvals(self, request):
        """
        List all accounts awaiting admin review & approval.
        """
        pending_users = User.objects.filter(approval_status='PENDING', is_archived=False).order_by('-created_at')
        serializer = self.get_serializer(pending_users, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'], url_path='approve', permission_classes=[permissions.IsAuthenticated, HasUserManagementEditPermission])
    def approve_user(self, request, pk=None):
        """
        Approve an account, assign dynamic role and accessible pages, and activate login.
        """
        user = self.get_object()
        payload = dict(request.data)
        for k, v in payload.items():
            if isinstance(v, list) and k not in ['page_codes']:
                payload[k] = v[0] if len(v) > 0 else None
        payload['action'] = 'APPROVE'

        serializer = AccountApprovalSerializer(data=payload)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        data = serializer.validated_data
        role = None
        if data.get('role_id'):
            role = Role.objects.filter(id=data['role_id'], is_archived=False).first()
        elif data.get('role_code'):
            role = Role.objects.filter(code=data['role_code'], is_archived=False).first()

        if not role:
            role = Role.objects.filter(code='ADMIN', is_archived=False).first()

        if not role:
            return Response({"role": "Valid role is required."}, status=status.HTTP_400_BAD_REQUEST)

        # Enforce single Super Admin safeguard
        if role.code == 'SUPER_ADMIN':
            existing_sa = User.objects.filter(role__code='SUPER_ADMIN', is_archived=False).exclude(pk=user.pk)
            if existing_sa.exists():
                return Response(
                    {"detail": "System policy strictly allows only one active Super Admin account."},
                    status=status.HTTP_400_BAD_REQUEST
                )

        user.role = role
        user.approval_status = 'APPROVED'
        user.is_active = True
        user.approved_by = request.user
        user.approved_at = timezone.now()
        user.rejection_reason = None

        # Assign custom page permissions if provided, else basic baseline permissions
        page_codes = data.get('page_codes')
        if page_codes is not None and len(page_codes) > 0:
            pages = PagePermission.objects.filter(code__in=page_codes)
            user.custom_permissions.set(pages)
        else:
            basic_pages = PagePermission.objects.filter(code__in=['dashboard', 'calendar', 'profile'])
            user.custom_permissions.set(basic_pages)

        user.save()
        return Response(
            UserProfileSerializer(user).data,
            status=status.HTTP_200_OK
        )

    @action(detail=True, methods=['post'], url_path='reject', permission_classes=[permissions.IsAuthenticated, HasUserManagementEditPermission])
    def reject_user(self, request, pk=None):
        """
        Reject an account application with a mandatory rejection reason.
        """
        user = self.get_object()
        if user.role and user.role.code == 'SUPER_ADMIN':
            return Response(
                {"detail": "The Super Admin account cannot be rejected."},
                status=status.HTTP_400_BAD_REQUEST
            )

        payload = dict(request.data)
        for k, v in payload.items():
            if isinstance(v, list):
                payload[k] = v[0] if len(v) > 0 else None
        payload['action'] = 'REJECT'

        serializer = AccountApprovalSerializer(data=payload)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        data = serializer.validated_data
        user.approval_status = 'REJECTED'
        user.is_active = False
        user.rejection_reason = data.get('rejection_reason')
        user.approved_by = request.user
        user.approved_at = timezone.now()
        user.save()

        return Response(
            UserProfileSerializer(user).data,
            status=status.HTTP_200_OK
        )


class HasEmployeePermission(permissions.BasePermission):
    """
    RBAC permission check for Employee / Person profile management endpoints.
    Routes module/action checks through has_page_permission() (so UserPagePermission
    overrides take precedence over role/custom permissions).
    Profile/date_started writes preserve the explicit 'employees:profiles:edit' gate.
    """
    @staticmethod
    def _has_any(user, keys, action):
        return any(has_page_permission(user, k, action) for k in keys)

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False

        action_name = getattr(view, 'action', '')
        if action_name == 'link_biometric':
            return self._has_any(user, ('employees', 'personnel'), 'edit')
        if action_name == 'unlink_biometric':
            return self._has_any(user, ('employees', 'personnel'), 'delete')

        if request.method in permissions.SAFE_METHODS:
            return self._has_any(user, ('employees', 'personnel'), 'view')

        if request.method == 'POST':
            if action_name in ['archive_person', 'unarchive_person']:
                return self._has_any(user, ('employees', 'personnel'), 'delete')
            return self._has_any(user, ('employees', 'personnel'), 'add')

        if request.method in ['PUT', 'PATCH']:
            if 'profile' in request.data or 'date_started' in request.data or 'dateStarted' in request.data:
                role_code = getattr(getattr(user, 'role', None), 'code', None)
                if getattr(user, 'is_superuser', False) or role_code == 'SUPER_ADMIN':
                    return True
                if not getattr(user, 'is_active', False) or getattr(user, 'is_archived', False):
                    return False
                if getattr(user, 'role_id', None) is None:
                    return False
                override = UserPagePermission.objects.filter(
                    user=user, page_key='employees:profiles', is_archived=False
                ).first()
                if override is not None:
                    return has_page_permission(user, 'employees:profiles', 'edit')
                role_codes = set(user.role.permissions.values_list('code', flat=True)) if getattr(user, 'role', None) else set()
                custom_codes = set(user.custom_permissions.values_list('code', flat=True))
                return 'employees:profiles:edit' in (role_codes | custom_codes)
            return self._has_any(user, ('employees', 'personnel'), 'edit')

        if request.method == 'DELETE':
            return self._has_any(user, ('employees', 'personnel'), 'delete')

        return False


class PersonViewSet(viewsets.ModelViewSet):
    """
    Personnel (Employee & OJT) profiles management.
    """
    queryset = Person.objects.filter(is_archived=False)
    serializer_class = PersonDetailSerializer
    permission_classes = [permissions.IsAuthenticated, HasEmployeePermission]
    pagination_class = None

    def get_serializer_class(self):
        if getattr(self, 'action', None) in ['update', 'partial_update']:
            return PersonDetailAdminWriteSerializer
        return PersonDetailSerializer

    def perform_update(self, serializer):
        with transaction.atomic():
            return super().perform_update(serializer)

    def perform_create(self, serializer):
        with transaction.atomic():
            person = serializer.save()

            raw_profile = self.request.data.get('profile') if hasattr(self.request, 'data') else None
            if isinstance(raw_profile, dict):
                registration_value = (
                    raw_profile.get('registration_date')
                    or raw_profile.get('registrationDate')
                )
            else:
                registration_value = None

            onboarding_date = parse_date(str(registration_value)) if registration_value else None
            if onboarding_date is None:
                onboarding_date = timezone.localdate()

            person.date_started = onboarding_date
            person.save(update_fields=['date_started'])
            profile, _ = PersonProfile.objects.get_or_create(person=person)
            profile.registration_date = onboarding_date
            profile.save(update_fields=['registration_date'])
            return person

    def get_queryset(self):
        from django.db.models import Q
        qs = Person.objects.select_related('user', 'profile_extension').prefetch_related(
            'profile_extension__character_references'
        )
        if self.action and self.action not in ['list']:
            return qs

        include_archived = self.request.query_params.get('include_archived', 'false').lower() == 'true'
        include_pending = self.request.query_params.get('include_pending', 'false').lower() == 'true'
        
        if not include_archived:
            qs = qs.filter(is_archived=False).exclude(status='ARCHIVED')
        else:
            status_param = self.request.query_params.get('status')
            if status_param == 'ARCHIVED':
                qs = qs.filter(Q(is_archived=True) | Q(status='ARCHIVED'))

        if not include_pending:
            qs = qs.filter(
                Q(user__isnull=True) | Q(user__approval_status='APPROVED', user__is_active=True)
            )
        return qs

    @action(detail=True, methods=['post'], url_path='archive')
    def archive_person(self, request, pk=None):
        person = self.get_object()
        person.archive(user_identifier=request.user.username)
        return Response(PersonDetailSerializer(person).data)

    @action(detail=True, methods=['post'], url_path='unarchive')
    def unarchive_person(self, request, pk=None):
        person = self.get_object()
        person.restore()
        return Response(PersonDetailSerializer(person).data)

    @action(detail=True, methods=['post'], url_path='link-biometric')
    def link_biometric(self, request, pk=None):
        raw_external_id = (
            request.data.get('external_biometric_id')
            or request.data.get('externalBiometricId')
            or request.data.get('biometricId')
            or request.data.get('biometric_id')
        )
        external_id = str(raw_external_id).strip() if raw_external_id is not None else ''

        if not external_id:
            return Response(
                {'detail': 'external_biometric_id is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(external_id) > 50:
            return Response(
                {'detail': 'external_biometric_id must be 50 characters or fewer.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            with transaction.atomic():
                person = Person.objects.select_for_update().get(pk=pk)
                active = (
                    BiometricEnrollment.objects
                    .select_for_update()
                    .filter(
                        person=person,
                        status='ENROLLED',
                        is_active=True,
                    )
                    .first()
                )
                old_external_id = person.biometric_id

                duplicate_external = (
                    BiometricEnrollment.objects
                    .select_for_update()
                    .filter(
                        status='ENROLLED',
                        is_active=True,
                        external_biometric_id=external_id,
                    )
                    .exclude(person=person)
                    .exists()
                )
                if duplicate_external:
                    return Response(
                        {'detail': 'This biometric ID is already actively enrolled to another person.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                if active:
                    if active.external_biometric_id != external_id:
                        return Response(
                            {'detail': 'This person already has an active biometric enrollment.'},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
                    active.status = 'REVOKED'
                    active.is_active = False
                    active.save(update_fields=['status', 'is_active', 'updated_at'])

                enrollment = BiometricEnrollment.objects.create(
                    person=person,
                    external_biometric_id=external_id,
                    device_name='',
                    device_id='',
                    status='ENROLLED',
                    is_active=True,
                    enrolled_by=request.user,
                )
                person.biometric_id = external_id
                person.save(update_fields=['biometric_id', 'updated_at'])
        except Person.DoesNotExist:
            return Response(
                {'detail': 'Person not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        except IntegrityError:
            return Response(
                {'detail': 'This biometric ID is already actively enrolled to another person.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            record_audit_log(
                table_name='persons',
                record_id=str(person.pk),
                action='LINK_BIOMETRIC',
                old_data={'biometric_id': old_external_id},
                new_data={'biometric_id': external_id},
                changed_by=request.user.username,
            )
        except Exception:
            pass

        return Response(
            {
                'id': str(enrollment.pk),
                'person_id': str(person.pk),
                'external_biometric_id': external_id,
                'status': 'ENROLLED',
                'is_active': True,
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=['post'], url_path='unlink-biometric')
    def unlink_biometric(self, request, pk=None):
        try:
            with transaction.atomic():
                person = Person.objects.select_for_update().get(pk=pk)
                active = (
                    BiometricEnrollment.objects
                    .select_for_update()
                    .filter(
                        person=person,
                        status='ENROLLED',
                        is_active=True,
                    )
                    .first()
                )
                if active is None:
                    return Response(
                        {'detail': 'No active biometric enrollment found.'},
                        status=status.HTTP_404_NOT_FOUND,
                    )

                old_external_id = active.external_biometric_id
                active.status = 'REVOKED'
                active.is_active = False
                active.save(update_fields=['status', 'is_active', 'updated_at'])

                if person.biometric_id == old_external_id:
                    person.biometric_id = None
                    person.save(update_fields=['biometric_id', 'updated_at'])
        except Person.DoesNotExist:
            return Response(
                {'detail': 'Person not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            record_audit_log(
                table_name='persons',
                record_id=str(person.pk),
                action='UNLINK_BIOMETRIC',
                old_data={'biometric_id': old_external_id},
                new_data={'biometric_id': None},
                changed_by=request.user.username,
            )
        except Exception:
            pass

        return Response(
            {
                'person_id': str(person.pk),
                'external_biometric_id': old_external_id,
                'status': 'REVOKED',
                'is_active': False,
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=['patch', 'put'], url_path='ojt-hours')
    def update_ojt_hours(self, request, pk=None):
        person = self.get_object()
        hours_to_add = request.data.get('hoursToAdd') or request.data.get('hours_to_add')
        rendered = request.data.get('renderedOjtHours') or request.data.get('rendered_ojt_hours')
        
        from decimal import Decimal
        if hours_to_add is not None:
            current = person.rendered_ojt_hours or Decimal('0.00')
            person.rendered_ojt_hours = max(Decimal('0.00'), current + Decimal(str(hours_to_add)))
            person.save(update_fields=['rendered_ojt_hours', 'updated_at'])
        elif rendered is not None:
            person.rendered_ojt_hours = Decimal(str(rendered))
            person.save(update_fields=['rendered_ojt_hours', 'updated_at'])
            
        return Response(PersonDetailSerializer(person).data)


class CustomLoginView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer
    throttle_classes = [AuthLoginThrottle]


class PasswordResetRequestView(APIView):
    """
    Initiates self-service password reset flow.
    Generates a secure cryptographic one-time token and sends an email reset link.
    """
    permission_classes = [permissions.AllowAny]
    throttle_classes = [PasswordResetThrottle]

    def post(self, request):
        identifier = (request.data.get('email') or request.data.get('username') or '').strip()
        if not identifier:
            return Response(
                {'error': 'Please provide your registered email address or username.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        user = User.objects.filter(email__iexact=identifier, is_archived=False).first()
        if not user:
            user = User.objects.filter(username__iexact=identifier, is_archived=False).first()

        # Generic response to prevent account enumeration
        generic_message = 'If an active account with that identifier exists, a password reset link has been dispatched.'

        if user:
            token = default_token_generator.make_token(user)
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            frontend_url = getattr(settings, 'FRONTEND_URL', 'http://localhost:5173')
            reset_url = f"{frontend_url}/reset-password?uid={uid}&token={token}"

            subject = 'PPHAdmin - Password Reset Instructions'
            message = (
                f"Hello {user.username},\n\n"
                f"A password reset request was initiated for your PPHAdmin account.\n\n"
                f"To reset your password, please visit the following link:\n"
                f"{reset_url}\n\n"
                f"This link will expire in 1 hour. If you did not make this request, you can safely ignore this email.\n\n"
                f"Regards,\nPPHAdmin Security Team"
            )
            try:
                send_mail(
                    subject,
                    message,
                    getattr(settings, 'DEFAULT_FROM_EMAIL', 'noreply@pphadmin.local'),
                    [user.email] if user.email else [],
                    fail_silently=True
                )
            except Exception as e:
                print(f"[Password Reset Email Notice]: {e}")

            if settings.DEBUG:
                print(f"[DEV Password Reset URL]: {reset_url}")

        return Response({'message': generic_message}, status=status.HTTP_200_OK)


class PasswordResetConfirmView(APIView):
    """
    Verifies cryptographic one-time token and updates the user's password.
    """
    permission_classes = [permissions.AllowAny]
    throttle_classes = [AuthLoginThrottle]

    def post(self, request):
        uidb64 = request.data.get('uid')
        token = request.data.get('token')
        new_password = request.data.get('new_password')

        if not uidb64 or not token or not new_password:
            return Response({'error': 'UID, token, and new password are required.'}, status=status.HTTP_400_BAD_REQUEST)

        if len(new_password) < 6:
            return Response({'error': 'Password must be at least 6 characters long.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            uid = force_str(urlsafe_base64_decode(uidb64))
            user = User.objects.get(pk=uid, is_archived=False)
        except (TypeError, ValueError, OverflowError, User.DoesNotExist):
            return Response({'error': 'Invalid or expired password reset link.'}, status=status.HTTP_400_BAD_REQUEST)

        if not default_token_generator.check_token(user, token):
            return Response({'error': 'This password reset link has expired or has already been used.'}, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(new_password)
        user.save()

        return Response({'message': 'Password has been reset successfully. You may now log in with your new password.'}, status=status.HTTP_200_OK)


@api_view(['GET', 'POST', 'PATCH'])
@permission_classes([permissions.AllowAny])
def registration_toggle_view(request):
    """
    Database toggle governing public self-registration.
    GET is public. POST/PATCH requires user-management permission or Superadmin.
    """
    setting = RegistrationSetting.get_setting()
    if request.method in ['POST', 'PATCH']:
        if not request.user or not request.user.is_authenticated:
            return Response({"detail": "Authentication required."}, status=status.HTTP_401_UNAUTHORIZED)
        if not user_has_module_permission(request.user, 'user-management', action='edit'):
            return Response({"detail": "Permission denied."}, status=status.HTTP_403_FORBIDDEN)
        enabled = request.data.get('is_self_registration_enabled')
        if enabled is not None:
            setting.is_self_registration_enabled = bool(enabled)
            setting.save()
    return Response({'is_self_registration_enabled': setting.is_self_registration_enabled})


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def register_view(request):
    """
    Public registration endpoint for new users.
    """
    serializer = RegisterSerializer(data=request.data)
    if serializer.is_valid():
        user = serializer.save()
        response_serializer = UserProfileSerializer(user)
        return Response(response_serializer.data, status=status.HTTP_201_CREATED)
    
    errors = serializer.errors
    error_messages = []
    for field, field_errors in errors.items():
        if isinstance(field_errors, list):
            error_messages.append(f"{field.capitalize()}: {field_errors[0]}")
        else:
            error_messages.append(f"{field.capitalize()}: {field_errors}")
    return Response(
        {"detail": " ".join(error_messages), "errors": errors},
        status=status.HTTP_400_BAD_REQUEST
    )


@api_view(['GET', 'PATCH'])
@permission_classes([permissions.IsAuthenticated])
def current_user_view(request):
    """
    Returns authenticated user profile, dynamic role, and allowed pages.

    Self-service profile edit is intentional: `IsAuthenticated` + linked-Person ownership.
    Admin/HR edit of other employees is gated by `employees:profiles:edit` on `PersonViewSet`.
    """
    if request.method == 'PATCH':
        try:
            with transaction.atomic():
                person = Person.objects.select_for_update().filter(user=request.user).first()
                if person is None:
                    return Response(
                        {'detail': 'No Person record is linked to this user.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                profile, _ = PersonProfile.objects.select_for_update().get_or_create(
                    person=person
                )

                profile_fields = [
                    field.name for field in PersonProfile._meta.fields
                    if field.name in PersonProfileSelfServiceSerializer().fields
                ]
                old_data = {
                    field: getattr(profile, field)
                    for field in profile_fields
                }
                old_data['character_references'] = [
                    {
                        'id': str(reference.id),
                        'name': reference.name,
                        'relationship': reference.relationship,
                        'contact_number': reference.contact_number,
                        'email_address': reference.email_address,
                        'position_or_company': reference.position_or_company,
                        'display_order': reference.display_order,
                    }
                    for reference in profile.character_references.filter(is_archived=False)
                ]

                profile_serializer = PersonProfileSelfServiceSerializer(
                    profile,
                    data=request.data,
                    partial=True,
                )
                profile_serializer.is_valid(raise_exception=True)
                updated_profile = profile_serializer.save()

                new_data = {
                    field: getattr(updated_profile, field)
                    for field in profile_fields
                }
                new_data['character_references'] = [
                    {
                        'id': str(reference.id),
                        'name': reference.name,
                        'relationship': reference.relationship,
                        'contact_number': reference.contact_number,
                        'email_address': reference.email_address,
                        'position_or_company': reference.position_or_company,
                        'display_order': reference.display_order,
                    }
                    for reference in updated_profile.character_references.filter(is_archived=False)
                ]

                changed_fields = {
                    key: {'old': old_data[key], 'new': new_data[key]}
                    for key in new_data
                    if old_data.get(key) != new_data[key]
                }
                if changed_fields:
                    try:
                        record_audit_log(
                            table_name='person_profiles',
                            record_id=str(updated_profile.pk),
                            action='PROFILE_UPDATE',
                            old_data=old_data,
                            new_data=new_data,
                            changed_by=request.user.username,
                        )
                    except Exception:
                        pass
        except drf_serializers.ValidationError as exc:
            return Response(exc.detail, status=status.HTTP_400_BAD_REQUEST)
        except IntegrityError as exc:
            return Response(
                {'detail': 'Profile update could not be saved because of invalid reference data.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        response_data = UserProfileSerializer(request.user).data
        response_data['profile'] = PersonProfileSelfServiceSerializer(updated_profile).data
        return Response(response_data)

    person = getattr(request.user, 'person', None)
    response_data = UserProfileSerializer(request.user).data
    if person is not None:
        profile, _ = PersonProfile.objects.get_or_create(person=person)
        response_data['profile'] = PersonProfileSelfServiceSerializer(profile).data
    else:
        response_data['profile'] = None
    return Response(response_data)


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def logout_view(request):
    """
    Blacklists refresh token on logout if provided.
    """
    try:
        refresh_token = request.data.get('refresh_token') or request.data.get('refresh')
        if refresh_token:
            token = RefreshToken(refresh_token)
            token.blacklist()
    except Exception:
        pass
    return Response({"detail": "Successfully logged out."})


class ChangePasswordView(APIView):
    """
    Endpoint for authenticated users to update their password.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        current_password = request.data.get('current_password')
        new_password = request.data.get('new_password')

        if not current_password or not new_password:
            return Response({'error': 'Current and new passwords are required.'}, status=status.HTTP_400_BAD_REQUEST)

        user = request.user

        if not user.check_password(current_password):
            return Response({'error': 'Incorrect current password.'}, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(new_password)
        user.save()

        return Response({'message': 'Password updated successfully.'}, status=status.HTTP_200_OK)


class GoogleLoginView(APIView):
    """
    Endpoint for Google Sign-In and Sign-Up.
    Cryptographically verifies the Google ID Token (or access token) before authenticating,
    matching with existing accounts, or auto-provisioning a new Employee User and Person profile.
    """
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        raw_token = (
            request.data.get('id_token') or
            request.data.get('credential') or
            request.data.get('token')
        )
        access_token = request.data.get('access_token')

        email = None
        first_name = ''
        last_name = ''
        name = ''

        if raw_token:
            try:
                google_client_id = getattr(settings, 'GOOGLE_CLIENT_ID', None)
                audience = google_client_id if (google_client_id and not google_client_id.startswith('YOUR_')) else None
                idinfo = id_token.verify_oauth2_token(
                    raw_token,
                    google_requests.Request(),
                    audience=audience
                )

                email = idinfo.get('email', '').strip().lower()
                first_name = idinfo.get('given_name', '').strip()
                last_name = idinfo.get('family_name', '').strip()
                name = idinfo.get('name', '').strip() or f"{first_name} {last_name}".strip()
                email_verified = idinfo.get('email_verified', True)

                if not email_verified:
                    return Response({'error': 'Google email is not verified.'}, status=status.HTTP_400_BAD_REQUEST)
            except Exception as e:
                return Response(
                    {'error': f'Invalid Google ID token signature or token expired: {str(e)}'},
                    status=status.HTTP_400_BAD_REQUEST
                )
        elif access_token:
            try:
                userinfo_res = requests.get(
                    'https://www.googleapis.com/oauth2/v3/userinfo',
                    headers={'Authorization': f'Bearer {access_token}'},
                    timeout=10
                )
                if userinfo_res.status_code != 200:
                    return Response({'error': 'Failed to verify Google access token.'}, status=status.HTTP_400_BAD_REQUEST)
                idinfo = userinfo_res.json()
                email = idinfo.get('email', '').strip().lower()
                first_name = idinfo.get('given_name', '').strip()
                last_name = idinfo.get('family_name', '').strip()
                name = idinfo.get('name', '').strip() or f"{first_name} {last_name}".strip()
                email_verified = idinfo.get('email_verified', True)
                if not email_verified:
                    return Response({'error': 'Google email is not verified.'}, status=status.HTTP_400_BAD_REQUEST)
            except Exception as e:
                return Response(
                    {'error': f'Failed to verify Google access token: {str(e)}'},
                    status=status.HTTP_400_BAD_REQUEST
                )
        else:
            return Response(
                {'error': 'Google ID token or valid OAuth credential is required for authentication.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not email:
            return Response({'error': 'Email could not be verified from Google credentials.'}, status=status.HTTP_400_BAD_REQUEST)

        user = User.objects.filter(email__iexact=email, is_archived=False).first()
        is_new_user = False

        if not user:
            # ---------------------------------------------------------------------------------
            # GOOGLE SIGN-UP FLOW: Provision new User + linked Person HR profile
            # ---------------------------------------------------------------------------------
            is_new_user = True
            base_username = email.split('@')[0]
            username = base_username
            counter = 1
            while User.objects.filter(username__iexact=username).exists():
                username = f"{base_username}{counter}"
                counter += 1

            admin_role = Role.objects.filter(code='ADMIN').first()
            if not admin_role:
                raise RuntimeError("Default role 'ADMIN' not found.")

            user = User.objects.create(
                username=username,
                email=email,
                role=admin_role,
                approval_status='PENDING',  # Account awaits admin review & approval
                is_active=False,
                is_staff=False,
                is_archived=False
            )
            # Google OAuth users don't need a local raw password
            user.set_unusable_password()
            user.save()

            # Update or create corresponding personnel HR profile
            display_name = name if name else username
            person = Person.objects.filter(user=user).first()
            if person:
                person.name = display_name
                person.save(update_fields=['name'])
            else:
                Person.objects.create(
                    user=user,
                    name=display_name,
                    person_type='EMPLOYEE',
                    employment_mode='FULL_TIME',
                    rate_type='DAILY',
                    base_rate=0.00,
                    status='ACTIVE'
                )

            serializer = UserProfileSerializer(user)
            return Response({
                'is_new_user': True,
                'approval_status': 'PENDING',
                'message': 'Account registered successfully with Google. Please wait for an administrator to approve your account before you can log in.',
                'user': serializer.data
            }, status=status.HTTP_201_CREATED)

        if user.approval_status == 'PENDING':
            return Response({
                'error': 'Your account registration is pending approval. You cannot log in until an administrator approves your account.'
            }, status=status.HTTP_403_FORBIDDEN)

        if user.approval_status == 'REJECTED':
            reason = f" Reason: {user.rejection_reason}" if user.rejection_reason else ""
            return Response({
                'error': f'Your account registration has been rejected.{reason}'
            }, status=status.HTTP_403_FORBIDDEN)

        if not user.is_active:
            return Response({
                'error': 'Your account has been deactivated. Please contact an administrator.'
            }, status=status.HTTP_403_FORBIDDEN)

        if user.role is None:
            return Response({
                'error': 'Account has no role. Contact SUPER_ADMIN.'
            }, status=status.HTTP_401_UNAUTHORIZED)

        refresh = RefreshToken.for_user(user)
        refresh['username'] = user.username
        refresh['role'] = user.role.code

        serializer = UserProfileSerializer(user)

        return Response({
            'access': str(getattr(refresh, 'access_token', '')),
            'access_token': str(getattr(refresh, 'access_token', '')),
            'refresh': str(refresh),
            'is_new_user': False,
            'user': serializer.data
        }, status=status.HTTP_200_OK)


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def notifications_list_view(request):
    """
    Returns the list of notifications for the current authenticated user.
    Supports cursor-based and limit-based pagination.
    """
    qs = Notification.objects.filter(user=request.user, is_archived=False).order_by('-created_at')

    cursor = request.query_params.get('cursor')
    if cursor:
        cursor_item = Notification.objects.filter(id=cursor).first()
        if cursor_item:
            qs = qs.filter(created_at__lt=cursor_item.created_at)

    limit = request.query_params.get('limit')
    try:
        limit = int(limit) if limit else 20
        if limit < 1:
            limit = 20
    except (ValueError, TypeError):
        limit = 20

    notifications = qs[:limit]
    serializer = NotificationSerializer(notifications, many=True)
    return Response(serializer.data)


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def notifications_unread_count_view(request):
    """Returns the unread notifications count for the current authenticated user."""
    count = Notification.objects.filter(user=request.user, is_read=False, is_archived=False).count()
    return Response({"unreadCount": count})


@api_view(['PUT', 'POST'])
@permission_classes([permissions.IsAuthenticated])
def notification_mark_read_view(request, pk=None):
    """Marks a specific notification as read."""
    notification = Notification.objects.filter(id=pk, user=request.user, is_archived=False).first()
    if not notification:
        return Response({'detail': 'Notification not found.'}, status=status.HTTP_404_NOT_FOUND)
    notification.is_read = True
    notification.save(update_fields=['is_read', 'updated_at'])
    return Response(NotificationSerializer(notification).data)


@api_view(['PUT', 'POST'])
@permission_classes([permissions.IsAuthenticated])
def notifications_mark_all_read_view(request):
    """Marks all unread notifications for the user as read."""
    unread_qs = Notification.objects.filter(user=request.user, is_read=False, is_archived=False)
    count = unread_qs.count()
    unread_qs.update(is_read=True)
    return Response({"status": "success", "count": count})


@api_view(['GET', 'PUT', 'PATCH'])
@permission_classes([permissions.IsAuthenticated])
def notification_preferences_view(request):
    """Retrieves or updates notification preferences for current user."""
    pref, _ = NotificationPreference.objects.get_or_create(user=request.user)
    if request.method in ['PUT', 'PATCH']:
        serializer = NotificationPreferenceSerializer(pref, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)
    return Response(NotificationPreferenceSerializer(pref).data)


class HasAttendanceResetPermission(permissions.BasePermission):
    """
    Allows SUPER_ADMIN, is_superuser, ADMIN role, or users with 'archive-vault:delete'.
    """
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if not user.is_active or getattr(user, 'is_archived', False):
            return False
        if getattr(user, 'is_superuser', False):
            return True
        role_code = user.role.code if user.role else None
        if role_code in ('SUPER_ADMIN', 'ADMIN'):
            return True
        return has_page_permission(user, 'archive-vault', 'delete')


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated, HasAttendanceResetPermission])
def attendance_reset_view(request):
    """
    Resets biometric attendance logs and cleans out imported temporary accounts.
    Logs audit trail event.
    """
    imported_persons = Person.objects.filter(is_newly_imported=True, is_archived=False)
    count = imported_persons.count()
    for p in imported_persons:
        p.archive(user_identifier=request.user.username)

    from settings.models import AuditLog
    AuditLog.objects.create(
        table_name='attendance_records',
        action='RESET',
        changed_by=request.user.username,
        new_data=f"Attendance and biometrics vault reset. {count} newly imported temporary record(s) archived."
    )

    return Response({
        'status': 'success',
        'message': f'Attendance records reset cleanly. {count} temporary imported record(s) purged.'
    }, status=status.HTTP_200_OK)


class UserPagePermissionViewSet(viewsets.ViewSet):
    lookup_field = 'page_key'
    permission_classes = [permissions.IsAuthenticated]

    def _caller_may_edit(self, request, target_user):
        if not request.user or not request.user.is_authenticated:
            return False
        if not request.user.is_active or getattr(request.user, 'is_archived', False):
            return False
        if getattr(request.user, 'is_superuser', False):
            return True
        if request.user.role and request.user.role.code == 'SUPER_ADMIN':
            return True
        from users.permissions import has_page_permission
        return has_page_permission(request.user, 'roles-permissions', 'edit')

    def list(self, request, user_id=None):
        from django.shortcuts import get_object_or_404
        from users.models import User, UserPagePermission
        from users.serializers import UserPagePermissionListSerializer
        target = get_object_or_404(User, pk=user_id)
        if not self._caller_may_edit(request, target):
            return Response({'detail': 'Forbidden'}, status=403)
        rows = UserPagePermission.objects.filter(
            user=target, is_archived=False
        )
        return Response(UserPagePermissionListSerializer(rows, many=True).data)

    def update(self, request, user_id=None, page_key=None, **kwargs):
        import json
        from django.shortcuts import get_object_or_404
        from users.models import User, UserPagePermission
        from settings.models import AuditLog
        from users.serializers import (
            UserPagePermissionEditSerializer, UserPagePermissionListSerializer
        )
        page_key = page_key or kwargs.get('pk')
        target = get_object_or_404(User, pk=user_id)
        if not self._caller_may_edit(request, target):
            return Response({'detail': 'Forbidden'}, status=403)
        data = {**request.data, 'page_key': page_key}
        ser = UserPagePermissionEditSerializer(
            data=data,
            context={'request': request, 'target_user': target},
        )
        ser.is_valid(raise_exception=True)
        v = ser.validated_data
        existing = UserPagePermission.objects.filter(
            user=target, page_key=page_key, is_archived=False
        ).first()
        old_data = None
        if existing:
            old_data = {
                'can_view': existing.can_view,
                'can_add': existing.can_add,
                'can_edit': existing.can_edit,
                'can_delete': existing.can_delete,
            }
        row, _ = UserPagePermission.objects.update_or_create(
            user=target, page_key=page_key,
            defaults={
                'can_view': v.get('can_view', False),
                'can_add': v.get('can_add', False),
                'can_edit': v.get('can_edit', False),
                'can_delete': v.get('can_delete', False),
                'updated_by': request.user,
                'is_archived': False,
            },
        )
        new_data = {
            'can_view': row.can_view,
            'can_add': row.can_add,
            'can_edit': row.can_edit,
            'can_delete': row.can_delete,
        }
        if old_data != new_data:
            changed_by = getattr(request.user, 'username', str(request.user.pk))
            AuditLog.objects.create(
                table_name='user_page_permissions',
                record_id=str(target.pk),
                action='update' if old_data else 'create',
                old_data=json.dumps(old_data) if old_data else '{}',
                new_data=json.dumps(new_data),
                changed_by=changed_by,
            )
        return Response(UserPagePermissionListSerializer(row).data)

    @action(detail=False, methods=['post'], url_path='reset',
            permission_classes=[permissions.IsAuthenticated])
    def reset(self, request, user_id=None):
        import json
        from django.shortcuts import get_object_or_404
        from users.models import User, UserPagePermission
        from settings.models import AuditLog
        target = get_object_or_404(User, pk=user_id)
        if not self._caller_may_edit(request, target):
            return Response({'detail': 'Forbidden'}, status=403)
        count, _ = UserPagePermission.objects.filter(user=target).delete()
        changed_by = getattr(request.user, 'username', str(request.user.pk))
        AuditLog.objects.create(
            table_name='user_page_permissions',
            record_id=str(target.pk),
            action='reset',
            old_data=json.dumps({'deleted': count}),
            new_data='{}',
            changed_by=changed_by,
        )
        return Response({'detail': f'Reset {count} permissions'}, status=200)


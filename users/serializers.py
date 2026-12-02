import logging
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from users.models import (
    User,
    Role,
    PagePermission,
    Person,
    PersonProfile,
    CharacterReference,
    Notification,
    NotificationPreference,
)
from users.permissions import has_page_permission

from settings.serializers import PagePermissionSerializer, RoleSerializer

logger = logging.getLogger(__name__)


class CharacterReferenceSelfServiceSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(required=False)

    class Meta:
        model = CharacterReference
        fields = [
            'id',
            'name',
            'relationship',
            'contact_number',
            'email_address',
            'position_or_company',
            'display_order',
        ]


class PersonProfileSelfServiceSerializer(serializers.ModelSerializer):
    character_references = CharacterReferenceSelfServiceSerializer(many=True)

    class Meta:
        model = PersonProfile
        fields = [
            'house_number',
            'street',
            'barangay',
            'city_municipality',
            'province_region',
            'zip_code',
            'landline',
            'mobile_number',
            'highest_education_attainment',
            'course',
            'education_school',
            'year_graduated',
            'character_references',
            'partners_code',
            'birth_date',
            'birth_place',
            'citizenship',
            'gender',
            'civil_status',
            'tin_number',
            'property_status',
            'accreditation_date',
            'current_position',
            'previous_position',
            'position_time_period',
            'prc_license_number',
            'prc_license_time_period',
            'hlurb_license_number',
            'hlurb_license_time_period',
            'partners_recruiter',
            'executive_partner',
            'team_director',
            'division_broker',
        ]
        read_only_fields = [
            'partners_code',
            'birth_date',
            'birth_place',
            'citizenship',
            'gender',
            'civil_status',
            'tin_number',
            'property_status',
            'accreditation_date',
            'current_position',
            'previous_position',
            'position_time_period',
            'prc_license_number',
            'prc_license_time_period',
            'hlurb_license_number',
            'hlurb_license_time_period',
            'partners_recruiter',
            'executive_partner',
            'team_director',
            'division_broker',
        ]

    def to_internal_value(self, data):
        writable_fields = {name for name, field in self.fields.items() if not field.read_only}
        unknown_fields = set(data.keys()) - writable_fields
        if unknown_fields:
            locked_fields = ', '.join(sorted(unknown_fields))
            raise serializers.ValidationError({
                'detail': f'Locked or unsupported profile fields: {locked_fields}',
            })
        return super().to_internal_value(data)

    def validate_character_references(self, value):
        if len(value) > 5:
            raise serializers.ValidationError(
                'A person profile may have at most 5 character references.'
            )
        return value

    def update(self, instance, validated_data):
        references_data = validated_data.pop('character_references', None)

        for field, value in validated_data.items():
            setattr(instance, field, value)
        instance.save()

        if references_data is not None:
            submitted_ids = set()
            for reference_data in references_data:
                reference_id = reference_data.get('id')
                if reference_id:
                    reference = instance.character_references.filter(
                        id=reference_id,
                        is_archived=False,
                    ).first()
                    if reference is None:
                        raise serializers.ValidationError({
                            'character_references': 'Character reference does not belong to this profile.',
                        })
                    for field, value in reference_data.items():
                        setattr(reference, field, value)
                    reference.save()
                    submitted_ids.add(reference.id)
                else:
                    reference = CharacterReference(
                        person_profile=instance,
                        **reference_data,
                    )
                    try:
                        reference.full_clean(
                            exclude=['id', 'created_at', 'updated_at', 'archived_at', 'archived_by']
                        )
                    except DjangoValidationError as exc:
                        raise serializers.ValidationError(
                            exc.message_dict if hasattr(exc, 'message_dict') else exc.messages
                        )
                    reference.save()
                    submitted_ids.add(reference.id)

            instance.character_references.filter(is_archived=False).exclude(
                id__in=submitted_ids
            ).delete()

        return instance


class CharacterReferenceReadOnlySerializer(serializers.ModelSerializer):
    class Meta:
        model = CharacterReference
        fields = [
            'id',
            'name',
            'relationship',
            'contact_number',
            'email_address',
            'position_or_company',
            'display_order',
        ]
        read_only_fields = fields


class PersonProfileReadOnlySerializer(serializers.ModelSerializer):
    character_references = CharacterReferenceReadOnlySerializer(many=True, read_only=True)

    class Meta:
        model = PersonProfile
        fields = [
            'partners_code',
            'birth_date',
            'birth_place',
            'citizenship',
            'gender',
            'civil_status',
            'tin_number',
            'house_number',
            'street',
            'barangay',
            'city_municipality',
            'province_region',
            'zip_code',
            'landline',
            'mobile_number',
            'highest_education_attainment',
            'course',
            'education_school',
            'year_graduated',
            'property_status',
            'accreditation_date',
            'current_position',
            'previous_position',
            'position_time_period',
            'prc_license_number',
            'prc_license_time_period',
            'hlurb_license_number',
            'hlurb_license_time_period',
            'partners_recruiter',
            'executive_partner',
            'team_director',
            'division_broker',
            'character_references',
        ]
        read_only_fields = fields


class PersonProfileAdminWriteSerializer(serializers.ModelSerializer):
    character_references = CharacterReferenceSelfServiceSerializer(many=True, required=False)

    class Meta:
        model = PersonProfile
        fields = [
            'partners_code',
            'birth_date',
            'birth_place',
            'citizenship',
            'gender',
            'civil_status',
            'tin_number',
            'house_number',
            'street',
            'barangay',
            'city_municipality',
            'province_region',
            'zip_code',
            'landline',
            'mobile_number',
            'highest_education_attainment',
            'course',
            'education_school',
            'year_graduated',
            'property_status',
            'accreditation_date',
            'current_position',
            'previous_position',
            'position_time_period',
            'prc_license_number',
            'prc_license_time_period',
            'hlurb_license_number',
            'hlurb_license_time_period',
            'partners_recruiter',
            'executive_partner',
            'team_director',
            'division_broker',
            'character_references',
        ]
        extra_kwargs = {field: {
            'required': False,
            'allow_null': True,
        } for field in fields if field != 'character_references'}

    def validate_character_references(self, value):
        if len(value) > 5:
            raise serializers.ValidationError(
                'A person profile may have at most 5 character references.'
            )
        return value

    def update(self, instance, validated_data):
        references_data = validated_data.pop('character_references', None)

        for field, value in validated_data.items():
            setattr(instance, field, value)
        instance.save()

        if references_data is not None:
            submitted_ids = set()
            for reference_data in references_data:
                reference_id = reference_data.get('id')
                if reference_id:
                    reference = instance.character_references.filter(
                        id=reference_id,
                        is_archived=False,
                    ).first()
                    if reference is not None:
                        for field, value in reference_data.items():
                            setattr(reference, field, value)
                        reference.save()
                        submitted_ids.add(reference.id)
                else:
                    reference = CharacterReference(
                        person_profile=instance,
                        **reference_data,
                    )
                    try:
                        reference.full_clean(
                            exclude=['id', 'created_at', 'updated_at', 'archived_at', 'archived_by']
                        )
                    except DjangoValidationError as exc:
                        raise serializers.ValidationError(
                            exc.message_dict if hasattr(exc, 'message_dict') else exc.messages
                        )
                    reference.save()
                    submitted_ids.add(reference.id)

            instance.character_references.filter(is_archived=False).exclude(
                id__in=submitted_ids
            ).delete()

        return instance




class PersonDetailSerializer(serializers.ModelSerializer):
    user_id = serializers.CharField(source='user.id', read_only=True, default=None)
    username = serializers.CharField(source='user.username', read_only=True, default=None)
    approval_status = serializers.CharField(source='user.approval_status', read_only=True, default=None)
    is_active = serializers.BooleanField(source='user.is_active', read_only=True, default=None)
    date_joined = serializers.DateTimeField(source='user.date_joined', read_only=True, default=None)

    biometric_id = serializers.CharField(read_only=True)
    is_archived = serializers.BooleanField(read_only=True)
    archived_at = serializers.DateTimeField(read_only=True)
    archived_by = serializers.CharField(read_only=True)
    profile = PersonProfileReadOnlySerializer(source='profile_extension', read_only=True)

    class Meta:
        model = Person
        fields = [
            'id', 'user_id', 'username', 'approval_status', 'is_active',
            'is_archived', 'archived_at', 'archived_by',
            'biometric_id', 'name', 'person_type', 'employment_mode', 
            'rate_type', 'base_rate', 'date_started', 'date_ended', 'status', 
            'school_name', 'coordinator_contact', 
            'required_ojt_hours', 'rendered_ojt_hours', 'is_newly_imported',
            'work_setup', 'notes', 'shift_code', 'work_days', 'has_government_deductions',
            'profile', 'date_joined'
        ]

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        ret['isArchived'] = bool(ret.get('is_archived'))
        ret['archivedAt'] = ret.get('archived_at')
        ret['biometricId'] = ret.get('biometric_id')
        ret['personType'] = ret.get('person_type')
        ret['employmentMode'] = ret.get('employment_mode')
        ret['rateType'] = ret.get('rate_type')
        ret['baseRate'] = float(ret.get('base_rate') or 0)
        ret['dateStarted'] = ret.get('date_started')
        ret['dateEnded'] = ret.get('date_ended')
        ret['schoolName'] = ret.get('school_name')
        ret['coordinatorContact'] = ret.get('coordinator_contact')
        ret['requiredOjtHours'] = float(ret.get('required_ojt_hours') or 0) if ret.get('required_ojt_hours') is not None else None
        ret['renderedOjtHours'] = float(ret.get('rendered_ojt_hours') or 0) if ret.get('rendered_ojt_hours') is not None else None
        ret['isNewlyImported'] = ret.get('is_newly_imported')
        ret['hasGovernmentDeductions'] = ret.get('has_government_deductions')
        ret['workSetup'] = ret.get('work_setup')
        ret['shiftCode'] = ret.get('shift_code')
        ret['workDays'] = ret.get('work_days')
        ret['dateJoined'] = ret.get('date_joined')
        return ret

    def to_internal_value(self, data):
        mapped_data = data.copy() if hasattr(data, 'copy') else dict(data)
        camel_to_snake = {
            'biometricId': 'biometric_id',
            'personType': 'person_type',
            'employmentMode': 'employment_mode',
            'rateType': 'rate_type',
            'baseRate': 'base_rate',
            'hasGovernmentDeductions': 'has_government_deductions',
            'dateStarted': 'date_started',
            'dateEnded': 'date_ended',
            'schoolName': 'school_name',
            'coordinatorContact': 'coordinator_contact',
            'requiredOjtHours': 'required_ojt_hours',
            'renderedOjtHours': 'rendered_ojt_hours',
            'isNewlyImported': 'is_newly_imported',
            'workSetup': 'work_setup',
            'shiftCode': 'shift_code',
            'workDays': 'work_days',
        }
        for camel, snake in camel_to_snake.items():
            if camel in mapped_data and snake not in mapped_data:
                mapped_data[snake] = mapped_data[camel]
        if mapped_data.get('date_started') == '':
            mapped_data['date_started'] = None
        mapped_data.pop('biometric_id', None)
        mapped_data.pop('biometricId', None)

        return super().to_internal_value(mapped_data)

    def create(self, validated_data):
        user_id = self.initial_data.get('user_id') or self.initial_data.get('userId')
        username = self.initial_data.get('username')
        if not validated_data.get('user'):
            if user_id:
                user = User.objects.filter(id=user_id).first()
                if user and not getattr(user, 'person', None):
                    validated_data['user'] = user
            elif username:
                user = User.objects.filter(username__iexact=username).first()
                if user and not getattr(user, 'person', None):
                    validated_data['user'] = user
        return super().create(validated_data)

    def update(self, instance, validated_data):
        username = self.initial_data.get('username')
        user_id = self.initial_data.get('user_id') or self.initial_data.get('userId')
        if instance.user:
            if username is not None:
                cleaned_username = username.strip() if isinstance(username, str) else ''
                if cleaned_username and instance.user.username != cleaned_username:
                    existing_user = User.objects.filter(username__iexact=cleaned_username).exclude(id=instance.user.id).first()
                    if existing_user:
                        raise serializers.ValidationError({'username': f"Username '{cleaned_username}' is already taken."})
                    instance.user.username = cleaned_username
                    instance.user.save(update_fields=['username'])
        else:
            if user_id:
                user = User.objects.filter(id=user_id).first()
                if user and (not getattr(user, 'person', None) or user.person == instance):
                    instance.user = user
            elif username:
                cleaned_username = username.strip() if isinstance(username, str) else ''
                if cleaned_username:
                    user = User.objects.filter(username__iexact=cleaned_username).first()
                    if user and (not getattr(user, 'person', None) or user.person == instance):
                        instance.user = user
        return super().update(instance, validated_data)


class PersonDetailAdminWriteSerializer(PersonDetailSerializer):
    profile = PersonProfileAdminWriteSerializer(source='profile_extension', required=False)
    date_started = serializers.DateField(required=False, allow_null=True)

    def to_internal_value(self, data):
        return super().to_internal_value(data)

    def update(self, instance, validated_data):
        profile_data = validated_data.pop('profile_extension', None)
        instance = super().update(instance, validated_data)
        if profile_data is not None:
            profile, _ = PersonProfile.objects.get_or_create(person=instance)
            profile_serializer = PersonProfileAdminWriteSerializer(profile, data=profile_data, partial=True)
            if profile_serializer.is_valid(raise_exception=True):
                profile_serializer.save()
        return instance



class UserProfileSerializer(serializers.ModelSerializer):
    role = serializers.SerializerMethodField()
    role_detail = RoleSerializer(source='role', read_only=True)
    allowed_pages = serializers.SerializerMethodField()
    effective_permissions = serializers.SerializerMethodField()
    navigation = serializers.SerializerMethodField()
    biometrics = serializers.SerializerMethodField()
    role_code = serializers.CharField(write_only=True, required=False)
    role_id = serializers.PrimaryKeyRelatedField(
        queryset=Role.objects.filter(is_archived=False), source='role', write_only=True, required=False
    )
    person = serializers.SerializerMethodField()
    password = serializers.CharField(write_only=True, required=False)
    custom_permissions = PagePermissionSerializer(many=True, read_only=True)
    page_codes = serializers.ListField(child=serializers.CharField(), write_only=True, required=False)
    approved_by_username = serializers.CharField(source='approved_by.username', read_only=True)
    school_name = serializers.CharField(write_only=True, required=False, allow_null=True, allow_blank=True)
    schoolName = serializers.CharField(write_only=True, required=False, allow_null=True, allow_blank=True)
    date_joined = serializers.DateTimeField(read_only=True)

    class Meta:
        model = User
        fields = [
            'id', 'username', 'email', 'role', 'role_detail', 'allowed_pages', 'effective_permissions', 'navigation',
            'role_code', 'role_id', 'person', 'password', 'is_active', 'is_staff', 
            'approval_status', 'rejection_reason', 'approved_by', 'approved_by_username',
            'approved_at', 'custom_permissions', 'page_codes', 'is_archived', 'created_at',
            'school_name', 'schoolName', 'biometrics', 'date_joined'
        ]
        read_only_fields = [
            'is_staff',
            'approval_status',
            'approved_by',
            'approved_at',
            'rejection_reason',
        ]

    def get_person(self, obj):
        person = getattr(obj, 'person', None)
        if person is None:
            return None

        data = PersonDetailSerializer(person).data
        data.pop('biometric_id', None)
        data.pop('biometricId', None)
        return data

    def get_biometrics(self, obj):
        person = getattr(obj, 'person', None)
        if person is None:
            return {
                'is_enrolled': False,
                'status': 'NOT_ENROLLED',
            }

        is_enrolled = bool(person.biometric_id and str(person.biometric_id).strip())
        return {
            'is_enrolled': is_enrolled,
            'status': 'ENROLLED' if is_enrolled else 'NOT_ENROLLED',
        }

    def get_role(self, obj):
        return obj.role.code if obj.role else 'ADMIN'

    def get_allowed_pages(self, obj):
        if not obj.role:
            return list(obj.custom_permissions.values_list('code', flat=True))
        role_pages = set(obj.role.permissions.values_list('code', flat=True))
        custom_pages = set(obj.custom_permissions.values_list('code', flat=True))
        return list(role_pages | custom_pages)

    def get_effective_permissions(self, obj):
        """
        Returns a dict: {page_key: {view, add, edit, delete}}.
        Batched resolver — mirrors has_page_permission's branches.
        Kept in sync with backend/users/permissions.py::has_page_permission.
        Any change to has_page_permission must be reflected here.
        """
        from users.models import UserPagePermission, PagePermission
        from users.permissions import READONLY_PAGE_KEYS

        # Fail-closed checks (mirror has_page_permission)
        if obj is None:
            return {}
        if not getattr(obj, 'is_authenticated', False):
            return {}
        if getattr(obj, 'is_active', False) is False:
            return {}
        if getattr(obj, 'is_archived', False):
            return {}
        if getattr(obj, 'is_superuser', False):
            # All true for every catalog key
            catalog = PagePermission.objects.filter(is_archived=False).values_list('code', flat=True)
            return {k: {'view': True, 'add': True, 'edit': True, 'delete': True} for k in catalog}
        if getattr(obj, 'role_id', None) is None:
            return {}
        role = getattr(obj, 'role', None)
        if role is None:
            return {}
        if role.code == 'SUPER_ADMIN':
            catalog = PagePermission.objects.filter(is_archived=False).values_list('code', flat=True)
            return {k: {'view': True, 'add': True, 'edit': True, 'delete': True} for k in catalog}

        # Pre-fetch for batching (do NOT call has_page_permission per row)
        overrides = {
            row.page_key: row
            for row in UserPagePermission.objects.filter(user=obj, is_archived=False)
        }
        role_codes = set(role.permissions.values_list('code', flat=True))
        custom_codes = set(obj.custom_permissions.values_list('code', flat=True))
        all_codes = role_codes | custom_codes

        catalog = PagePermission.objects.filter(is_archived=False).values_list('code', flat=True)

        def _eval(page_key, action):
            # --- Override branch (mirror has_page_permission) ---
            override = overrides.get(page_key)
            if override is not None:
                if not override.can_view:
                    return False
                if action == 'view':
                    return True
                if page_key in READONLY_PAGE_KEYS:
                    return False
                if action == 'add':
                    return override.can_add
                if action == 'edit':
                    return override.can_edit
                if action == 'delete':
                    return override.can_delete
                return False

            # --- Fallback branch (mirror has_page_permission) ---
            # Exact match
            if page_key in all_codes or f"{page_key}:{action}" in all_codes:
                granted = True
            elif action == 'view' and any(c.startswith(f"{page_key}:") for c in all_codes):
                granted = True
            elif ':' in page_key:
                parent = page_key.split(':')[0]
                granted = (parent in all_codes) or (f"{parent}:{action}" in all_codes)
            else:
                granted = False

            if not granted:
                return False
            # Intentional Phase 2 behavior change: readonly keys deny non-view
            if action != 'view' and page_key in READONLY_PAGE_KEYS:
                return False
            return True

        result = {}
        for key in catalog:
            result[key] = {
                'view': _eval(key, 'view'),
                'add': _eval(key, 'add'),
                'edit': _eval(key, 'edit'),
                'delete': _eval(key, 'delete'),
            }
        return result

    def get_navigation(self, obj):
        from settings.models import ModuleAccess
        from settings.serializers import ModuleAccessSerializer

        allowed_codes = self.get_allowed_pages(obj)
        # Always include dashboard
        if 'dashboard' not in allowed_codes:
            allowed_codes.append('dashboard')
        # Extract base codes in case granular format like 'employees:view' is used
        base_codes = set(c.split(':')[0] for c in allowed_codes)
        modules = ModuleAccess.objects.filter(code__in=base_codes, is_archived=False).order_by('display_order', 'id')
        return ModuleAccessSerializer(modules, many=True).data


    def to_internal_value(self, data):
        mapped_data = data.copy() if hasattr(data, 'copy') else dict(data)
        if 'schoolName' in mapped_data and 'school_name' not in mapped_data:
            mapped_data['school_name'] = mapped_data['schoolName']
        if 'isArchived' in mapped_data and 'is_archived' not in mapped_data:
            mapped_data['is_archived'] = mapped_data['isArchived']
        if 'isActive' in mapped_data and 'is_active' not in mapped_data:
            mapped_data['is_active'] = mapped_data['isActive']
        ret = super().to_internal_value(mapped_data)
        if 'page_codes' in mapped_data:
            ret['page_codes'] = mapped_data['page_codes']
        elif 'custom_permissions' in mapped_data and isinstance(mapped_data['custom_permissions'], list):
            ret['page_codes'] = [
                item if isinstance(item, str) else item.get('code')
                for item in mapped_data['custom_permissions'] if item
            ]
        elif 'customPermissions' in mapped_data and isinstance(mapped_data['customPermissions'], list):
            ret['page_codes'] = [
                item if isinstance(item, str) else item.get('code')
                for item in mapped_data['customPermissions'] if item
            ]
        if 'role' in data and 'role_code' not in ret and 'role' not in ret:
            ret['role_code'] = data['role']
        if 'schoolName' in data and 'school_name' not in ret:
            ret['school_name'] = data['schoolName']
        elif 'school_name' in data and 'school_name' not in ret:
            ret['school_name'] = data['school_name']
        if 'isArchived' in data and 'is_archived' not in ret:
            ret['is_archived'] = data['isArchived']
        if 'isActive' in data and 'is_active' not in ret:
            ret['is_active'] = data['isActive']
        return ret

    @staticmethod
    def _actor_holds_page_code(actor, code):
        if not isinstance(code, str) or not code:
            return False
        parts = code.rsplit(':', 1)
        if len(parts) == 2 and parts[1] in ('view', 'add', 'edit', 'delete'):
            return has_page_permission(actor, parts[0], parts[1])
        return has_page_permission(actor, code, 'view')

    def _resolve_incoming_role_code(self, attrs):
        if 'role' in attrs and attrs['role'] is not None:
            return getattr(attrs['role'], 'code', None)
        if 'role_code' in attrs and attrs['role_code']:
            return str(attrs['role_code']).strip()
        initial = self.initial_data if isinstance(self.initial_data, dict) else {}
        raw_role = initial.get('role_code') or initial.get('role')
        if isinstance(raw_role, str) and raw_role.strip():
            return raw_role.strip()
        role_id = initial.get('role_id')
        if role_id is not None:
            role_obj = Role.objects.filter(pk=role_id).first()
            return getattr(role_obj, 'code', None)
        return None

    def validate(self, attrs):
        initial = self.initial_data if isinstance(self.initial_data, dict) else {}
        has_role_write = (
            'role' in attrs
            or 'role_code' in attrs
            or any(k in initial for k in ('role', 'role_id', 'role_code'))
        )
        incoming_role_code = self._resolve_incoming_role_code(attrs) if has_role_write else None
        instance_role_code = (
            getattr(getattr(self.instance, 'role', None), 'code', None)
            if self.instance is not None
            else None
        )

        request = self.context.get('request')
        actor = request.user if request else None
        if actor is None:
            logger.warning(
                "UserProfileSerializer.validate called without request/actor context; skipping actor privilege guards."
            )
        else:
            actor_role_code = getattr(getattr(actor, 'role', None), 'code', None)
            actor_is_super_admin = bool(
                getattr(actor, 'is_superuser', False) or actor_role_code == 'SUPER_ADMIN'
            )

            # 1. Block non-superuser from assigning SUPER_ADMIN
            if (
                has_role_write
                and incoming_role_code
                and incoming_role_code.upper() == 'SUPER_ADMIN'
                and not actor_is_super_admin
            ):
                raise serializers.ValidationError({
                    'role': 'Only SUPER_ADMIN users can assign the SUPER_ADMIN role.'
                })

            # 2. Block editing an existing SUPER_ADMIN unless actor is SUPER_ADMIN
            if (
                self.instance is not None
                and instance_role_code == 'SUPER_ADMIN'
                and not actor_is_super_admin
            ):
                raise serializers.ValidationError({
                    'detail': 'Only SUPER_ADMIN users can modify SUPER_ADMIN accounts.'
                })

            # 2b. Block role changes unless actor is SUPER_ADMIN or has user-management:edit / roles-permissions:edit
            if (
                has_role_write
                and not actor_is_super_admin
                and not (
                    has_page_permission(actor, 'user-management', 'edit')
                    or has_page_permission(actor, 'roles-permissions', 'edit')
                )
            ):
                raise serializers.ValidationError({
                    'role': 'Only user-management or roles-permissions editors can assign or change user roles.'
                })

            # 3. Block privilege-field writes (page_codes, custom_permissions) unless actor has user-management:edit
            has_perm_write = (
                'page_codes' in attrs
                or 'custom_permissions' in attrs
                or any(k in initial for k in ('page_codes', 'custom_permissions', 'customPermissions'))
            )
            if has_perm_write and not has_page_permission(actor, 'user-management', 'edit'):
                raise serializers.ValidationError({
                    'detail': 'Only user-management editors can modify page_codes or custom_permissions.'
                })

            # 4. Block self-escalation beyond actor's own permissions
            if (
                'page_codes' in attrs
                and self.instance is not None
                and getattr(actor, 'pk', None) == self.instance.pk
            ):
                for code in (attrs.get('page_codes') or []):
                    if not self._actor_holds_page_code(actor, code):
                        raise serializers.ValidationError({
                            'page_codes': f"You cannot grant yourself permission '{code}' because you do not hold it."
                        })

        # Single SUPER_ADMIN invariant (mirrors approve_user & User.clean)
        if incoming_role_code and incoming_role_code.upper() == 'SUPER_ADMIN':
            existing_sa = User.objects.filter(role__code='SUPER_ADMIN', is_archived=False)
            if self.instance is not None:
                existing_sa = existing_sa.exclude(pk=self.instance.pk)
            if existing_sa.exists():
                raise serializers.ValidationError({
                    'detail': 'System policy strictly allows only one active Super Admin account.'
                })

        # Prevent editing role or archiving the Super Admin account
        if instance_role_code == 'SUPER_ADMIN':
            if 'role' in attrs and getattr(attrs['role'], 'code', None) != 'SUPER_ADMIN':
                raise serializers.ValidationError({"role": "The Super Admin account cannot be changed to another role."})
            if 'role_code' in attrs and attrs['role_code'] != 'SUPER_ADMIN':
                raise serializers.ValidationError({"role": "The Super Admin account cannot be changed to another role."})
            if attrs.get('is_archived', False):
                raise serializers.ValidationError({"is_archived": "The Super Admin account cannot be archived."})
            if attrs.get('is_active') is False:
                raise serializers.ValidationError({"is_active": "The Super Admin account cannot be deactivated."})
        return attrs

    def create(self, validated_data):
        password = validated_data.pop('password', None)
        role_code = validated_data.pop('role_code', None)
        page_codes = validated_data.pop('page_codes', None)
        school_name = validated_data.pop('school_name', None)
        if school_name is None:
            school_name = validated_data.pop('schoolName', None)
        if school_name is None:
            school_name = self.initial_data.get('school_name') or self.initial_data.get('schoolName')

        person_id = self.initial_data.get('person_id') or self.initial_data.get('personId')
        if role_code and 'role' not in validated_data:
            role = Role.objects.filter(code=role_code).first()
            if role:
                validated_data['role'] = role
        # Admins creating users explicitly via dashboard default to APPROVED and active
        validated_data.setdefault('approval_status', 'APPROVED')
        validated_data.setdefault('is_active', True)
        user = User.objects.create(**validated_data)
        if password:
            user.set_password(password)
            user.save()

        if page_codes is not None:
            perms = PagePermission.objects.filter(code__in=page_codes)
            user.custom_permissions.set(perms)

        if person_id:
            try:
                target_person = Person.objects.filter(id=person_id, is_archived=False).first()
                if target_person:
                    # Clean up any placeholder person auto-created by post_save signal
                    auto_created = Person.objects.filter(user=user).exclude(id=target_person.id).first()
                    if auto_created:
                        auto_created.delete()
                    target_person.user = user
                    if school_name is not None:
                        target_person.school_name = school_name.strip() if isinstance(school_name, str) else school_name
                    if user.role and user.role.code == 'OJT' and target_person.person_type != 'OJT':
                        target_person.person_type = 'OJT'
                        target_person.employment_mode = 'INTERN'
                        target_person.rate_type = 'HOURLY'
                    target_person.save()
            except Exception:
                pass
        else:
            try:
                person = getattr(user, 'person', None) or Person.objects.filter(user=user).first()
                if person:
                    updated = False
                    if school_name is not None:
                        person.school_name = school_name.strip() if isinstance(school_name, str) else school_name
                        updated = True
                    if user.role and user.role.code == 'OJT':
                        if person.person_type != 'OJT':
                            person.person_type = 'OJT'
                            person.employment_mode = 'INTERN'
                            person.rate_type = 'HOURLY'
                            updated = True
                    if updated:
                        person.save()
            except Exception:
                pass

        return user

    def update(self, instance, validated_data):
        password = validated_data.pop('password', None)
        role_code = validated_data.pop('role_code', None)
        page_codes = validated_data.pop('page_codes', None)
        school_name = validated_data.pop('school_name', None)
        if school_name is None:
            school_name = validated_data.pop('schoolName', None)
        if school_name is None and ('school_name' in self.initial_data or 'schoolName' in self.initial_data):
            school_name = self.initial_data.get('school_name') if 'school_name' in self.initial_data else self.initial_data.get('schoolName')

        if role_code:
            role = Role.objects.filter(code=role_code).first()
            if role:
                validated_data['role'] = role

        is_archived_val = validated_data.get('is_archived')
        if is_archived_val is not None:
            if is_archived_val and not instance.is_archived:
                request = self.context.get('request')
                user_identifier = request.user.username if request and hasattr(request, 'user') and request.user else None
                instance.archived_at = timezone.now()
                instance.archived_by = user_identifier
            elif not is_archived_val and instance.is_archived:
                instance.archived_at = None
                instance.archived_by = None

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        if password:
            instance.set_password(password)
        instance.save()

        if page_codes is not None:
            perms = PagePermission.objects.filter(code__in=page_codes)
            instance.custom_permissions.set(perms)

        # Zero cascade: user archival/deactivation NEVER archives the linked Person!

        if school_name is not None:
            try:
                person = getattr(instance, 'person', None) or Person.objects.filter(user=instance).first()
                if person:
                    person.school_name = school_name.strip() if isinstance(school_name, str) else school_name
                    if instance.role and instance.role.code == 'OJT' and person.person_type != 'OJT':
                        person.person_type = 'OJT'
                        person.employment_mode = 'INTERN'
                        person.rate_type = 'HOURLY'
                    person.save()
            except Exception:
                pass

        return instance


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        if user.role is None:
            from rest_framework.exceptions import AuthenticationFailed
            raise AuthenticationFailed('Account has no role. Contact SUPER_ADMIN.')
        token = super().get_token(user)
        token['username'] = user.username
        token['role'] = user.role.code
        return token

    def validate(self, attrs):
        username_or_email = (attrs.get('username') or '').strip()
        password = attrs.get('password', '')

        if not username_or_email:
            raise serializers.ValidationError({
                "detail": "Username or email is required."
            })

        if not password:
            raise serializers.ValidationError({
                "detail": "Password is required."
            })

        # Support login via either username or email
        user_obj = User.objects.filter(username__iexact=username_or_email).first()
        if not user_obj:
            user_obj = User.objects.filter(email__iexact=username_or_email).first()

        if not user_obj:
            raise serializers.ValidationError({
                "detail": "No account found with that username or email."
            })

        if not user_obj.check_password(password):
            raise serializers.ValidationError({
                "detail": "Incorrect password. Please try again."
            })

        if user_obj.is_archived:
            raise serializers.ValidationError({
                "detail": "This account has been archived. Please contact an administrator."
            })

        if user_obj.role is None:
            from rest_framework.exceptions import AuthenticationFailed
            raise AuthenticationFailed('Account has no role. Contact SUPER_ADMIN.')

        if user_obj.approval_status == 'PENDING' or not user_obj.is_active:
            if user_obj.approval_status == 'PENDING':
                raise serializers.ValidationError({
                    "detail": "Your account registration is pending approval. You cannot log in until an administrator approves your account."
                })
            elif user_obj.approval_status == 'REJECTED':
                reason = f" Reason: {user_obj.rejection_reason}" if user_obj.rejection_reason else ""
                raise serializers.ValidationError({
                    "detail": f"Your account registration has been rejected.{reason}"
                })
            else:
                raise serializers.ValidationError({
                    "detail": "Your account is currently inactive. You cannot log in until it is activated."
                })

        if user_obj.approval_status != 'APPROVED':
            raise serializers.ValidationError({
                "detail": "Your account is not approved. You cannot log in until an administrator approves your account."
            })

        attrs['username'] = user_obj.username
        data = super().validate(attrs)

        # Safety check on authenticated user
        if not self.user.is_active or self.user.approval_status != 'APPROVED':
            raise serializers.ValidationError({
                "detail": "Your account registration is pending approval. You cannot log in until an administrator approves your account."
            })

        data['user'] = UserProfileSerializer(self.user).data
        return data


class RegisterSerializer(serializers.ModelSerializer):
    username = serializers.CharField(
        min_length=3,
        max_length=150,
        required=True,
        error_messages={
            'blank': 'Username cannot be blank.',
            'min_length': 'Username must be at least 3 characters long.',
            'required': 'Username is required.'
        }
    )
    email = serializers.EmailField(
        required=True,
        error_messages={
            'blank': 'Email cannot be blank.',
            'invalid': 'Please enter a valid email address.',
            'required': 'Email is required.'
        }
    )
    password = serializers.CharField(
        write_only=True,
        min_length=6,
        required=True,
        error_messages={
            'blank': 'Password cannot be blank.',
            'min_length': 'Password must be at least 6 characters long.',
            'required': 'Password is required.'
        }
    )

    class Meta:
        model = User
        fields = ['id', 'username', 'email', 'password']

    def validate_username(self, value):
        val = value.strip()
        if not val:
            raise serializers.ValidationError("Username cannot be empty.")
        if User.objects.filter(username__iexact=val).exists():
            raise serializers.ValidationError("A user with this username already exists.")
        return val

    def validate_email(self, value):
        val = value.strip().lower()
        if not val:
            raise serializers.ValidationError("Email cannot be empty.")
        if User.objects.filter(email__iexact=val).exists():
            raise serializers.ValidationError("A user with this email address already exists.")
        return val

    def create(self, validated_data):
        username = validated_data['username'].strip()
        email = validated_data['email'].strip().lower()
        password = validated_data['password']

        admin_role = Role.objects.filter(code='ADMIN').first()
        if not admin_role:
            raise serializers.ValidationError({'detail': "Role 'ADMIN' not found."})

        user = User.objects.create(
            username=username,
            email=email,
            role=admin_role,
            approval_status='PENDING',
            is_active=False,
            is_staff=False,
            is_archived=False
        )
        user.set_password(password)
        user.save()

        # Link or create a Person profile
        if not getattr(user, 'person', None):
            Person.objects.get_or_create(
                user=user,
                defaults={
                    'name': username,
                    'person_type': 'EMPLOYEE',
                    'employment_mode': 'FULL_TIME',
                    'rate_type': 'DAILY',
                    'base_rate': 0.00,
                    'status': 'ACTIVE'
                }
            )

        return user


class AccountApprovalSerializer(serializers.Serializer):
    """
    Serializer for handling account review, approval with role/page assignment, or rejection.
    """
    action = serializers.ChoiceField(choices=['APPROVE', 'REJECT'])
    role_code = serializers.CharField(required=False, allow_null=True)
    role_id = serializers.IntegerField(required=False, allow_null=True)
    page_codes = serializers.ListField(
        child=serializers.CharField(), required=False, allow_empty=True
    )
    rejection_reason = serializers.CharField(required=False, allow_blank=True, allow_null=True)

    def validate(self, attrs):
        action = attrs.get('action')
        if action == 'REJECT' and not attrs.get('rejection_reason'):
            raise serializers.ValidationError({
                "rejection_reason": "A rejection reason is required when rejecting an account."
            })
        if action == 'APPROVE' and not attrs.get('role_code') and not attrs.get('role_id'):
            raise serializers.ValidationError({
                "role": "A role must be assigned when approving an account."
            })
        return attrs


class NotificationSerializer(serializers.ModelSerializer):
    userId = serializers.CharField(source='user.id', read_only=True)
    isRead = serializers.BooleanField(source='is_read')
    actionUrl = serializers.CharField(source='action_url', allow_null=True, required=False)
    createdAt = serializers.DateTimeField(source='created_at', read_only=True)
    updatedAt = serializers.DateTimeField(source='updated_at', read_only=True)

    class Meta:
        model = Notification
        fields = [
            'id', 'userId', 'title', 'message', 'isRead',
            'category', 'priority', 'actionUrl', 'createdAt', 'updatedAt'
        ]


class NotificationPreferenceSerializer(serializers.ModelSerializer):
    enableInApp = serializers.BooleanField(source='enable_in_app', required=False)
    notifyAttendance = serializers.BooleanField(source='notify_attendance', required=False)
    notifyPayroll = serializers.BooleanField(source='notify_payroll', required=False)
    notifyLeave = serializers.BooleanField(source='notify_leave', required=False)

    class Meta:
        model = NotificationPreference
        fields = ['enableInApp', 'notifyAttendance', 'notifyPayroll', 'notifyLeave']

    def to_internal_value(self, data):
        mapped_data = data.copy() if hasattr(data, 'copy') else dict(data)
        camel_to_snake = {
            'enableInApp': 'enable_in_app',
            'notifyAttendance': 'notify_attendance',
            'notifyPayroll': 'notify_payroll',
            'notifyLeave': 'notify_leave',
        }
        for camel, snake in camel_to_snake.items():
            if camel in mapped_data and snake not in mapped_data:
                mapped_data[snake] = mapped_data[camel]
        return super().to_internal_value(mapped_data)


from users.models import UserPagePermission


class UserPagePermissionListSerializer(serializers.ModelSerializer):
    page_key_name = serializers.SerializerMethodField()

    class Meta:
        model = UserPagePermission
        fields = [
            'id', 'page_key', 'page_key_name',
            'can_view', 'can_add', 'can_edit', 'can_delete',
            'updated_by_id', 'updated_at',
        ]
        read_only_fields = fields

    def get_page_key_name(self, obj):
        from users.models import PagePermission
        row = PagePermission.objects.filter(code=obj.page_key).first()
        return row.name if row else obj.page_key


class UserPagePermissionEditSerializer(serializers.Serializer):
    page_key = serializers.CharField()
    can_view = serializers.BooleanField(required=False, default=False)
    can_add = serializers.BooleanField(required=False, default=False)
    can_edit = serializers.BooleanField(required=False, default=False)
    can_delete = serializers.BooleanField(required=False, default=False)

    def validate_page_key(self, value):
        from users.models import PagePermission
        if not PagePermission.objects.filter(code=value).exists():
            raise serializers.ValidationError(
                f"Unknown page_key: {value}"
            )
        return value

    def validate(self, attrs):
        from users.permissions import has_page_permission
        actor = self.context['request'].user
        target_user = self.context['target_user']
        page_key = attrs['page_key']
        field_to_action = {
            'can_view': 'view', 'can_add': 'add',
            'can_edit': 'edit', 'can_delete': 'delete',
        }

        if target_user.pk == actor.pk:
            raise serializers.ValidationError(
                "You cannot edit your own permissions."
            )

        if (target_user.role and target_user.role.code == 'SUPER_ADMIN'
                and (not actor.role or actor.role.code != 'SUPER_ADMIN')):
            raise serializers.ValidationError(
                "Only a SUPER_ADMIN can edit a SUPER_ADMIN's permissions."
            )

        current = UserPagePermission.objects.filter(
            user=target_user, page_key=page_key, is_archived=False
        ).first()

        for field, action in field_to_action.items():
            new_val = bool(attrs.get(field, False))
            old_val = bool(getattr(current, field, False)) if current else False
            if new_val and not old_val:
                if not has_page_permission(actor, page_key, action):
                    raise serializers.ValidationError(
                        f"You cannot grant {page_key}:{action} — you do not hold it."
                    )
            elif old_val and not new_val:
                if not has_page_permission(actor, page_key, 'view'):
                    raise serializers.ValidationError(
                        f"You cannot revoke {page_key}:{action} — you cannot view that page."
                    )

        return attrs

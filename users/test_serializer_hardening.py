from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from users.models import PagePermission, Role, User
from users.serializers import UserProfileSerializer


class UserProfileSerializerHardeningTests(APITestCase):
    def setUp(self):
        self.super_admin_role, _ = Role.objects.get_or_create(
            code='SUPER_ADMIN',
            defaults={'name': 'Super Administrator', 'is_system_role': True},
        )
        self.admin_role, _ = Role.objects.get_or_create(
            code='ADMIN',
            defaults={'name': 'Admin', 'is_system_role': True},
        )
        perm_um_edit, _ = PagePermission.objects.get_or_create(
            code='user-management:edit',
            defaults={'name': 'User Management Edit', 'module': 'SYSTEM'},
        )
        self.admin_role.permissions.add(perm_um_edit)
        self.emp_role = Role.objects.create(
            code='TEST_HARDENING_EMP',
            name='Test Hardening Employee',
        )

        self.super_admin = User.objects.filter(
            role=self.super_admin_role,
            is_archived=False,
        ).first()
        if not self.super_admin:
            self.super_admin = User.objects.create_superuser(
                username='hardening_sa',
                email='hardening_sa@example.com',
                password='Password123!',
            )

        self.admin = User.objects.create_user(
            username='hardening_admin',
            email='hardening_admin@example.com',
            password='Password123!',
            role=self.admin_role,
            is_active=True,
            approval_status='APPROVED',
        )
        self.employee = User.objects.create_user(
            username='hardening_emp',
            email='hardening_emp@example.com',
            password='Password123!',
            role=self.emp_role,
            is_active=True,
            approval_status='APPROVED',
        )
        self.target_user = User.objects.create_user(
            username='hardening_target',
            email='hardening_target@example.com',
            password='Password123!',
            role=self.emp_role,
            is_active=True,
            approval_status='APPROVED',
        )

    def test_employee_cannot_assign_super_admin(self):
        self.client.force_authenticate(user=self.employee)
        res = self.client.patch(
            reverse('users-detail', args=[self.employee.pk]),
            {'role_id': self.super_admin_role.id},
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        reloaded = User.objects.get(pk=self.employee.pk)
        self.assertEqual(reloaded.role_id, self.emp_role.id)

        # Defense-in-depth: serializer layer also rejects when invoked directly
        from rest_framework.test import APIRequestFactory
        req = APIRequestFactory().patch('/')
        req.user = self.employee
        ser = UserProfileSerializer(
            instance=self.employee,
            data={'role_id': self.super_admin_role.id},
            partial=True,
            context={'request': req},
        )
        self.assertFalse(ser.is_valid())
        self.assertIn('role', ser.errors)

    def test_employee_cannot_assign_admin(self):
        """
        With PR C's HasUserEditPermission in place on UserViewSet,
        the HTTP PATCH returns 403; serializer-level validation also rejects with 'role' error.
        """
        self.client.force_authenticate(user=self.employee)
        res = self.client.patch(
            reverse('users-detail', args=[self.employee.pk]),
            {'role_id': self.admin_role.id},
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        reloaded = User.objects.get(pk=self.employee.pk)
        self.assertEqual(reloaded.role_id, self.emp_role.id)

        from rest_framework.test import APIRequestFactory
        req = APIRequestFactory().patch('/')
        req.user = self.employee
        ser = UserProfileSerializer(
            instance=self.employee,
            data={'role_id': self.admin_role.id},
            partial=True,
            context={'request': req},
        )
        self.assertFalse(ser.is_valid())
        self.assertIn('role', ser.errors)

    def test_employee_cannot_edit_page_codes(self):
        self.client.force_authenticate(user=self.employee)
        res = self.client.patch(
            reverse('users-detail', args=[self.employee.pk]),
            {'page_codes': ['system-settings']},
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        reloaded = User.objects.get(pk=self.employee.pk)
        self.assertEqual(reloaded.custom_permissions.count(), 0)

        from rest_framework.test import APIRequestFactory
        req = APIRequestFactory().patch('/')
        req.user = self.employee
        ser = UserProfileSerializer(
            instance=self.employee,
            data={'page_codes': ['system-settings']},
            partial=True,
            context={'request': req},
        )
        self.assertFalse(ser.is_valid())
        self.assertIn('user-management', str(ser.errors['detail']))

    def test_employee_cannot_edit_custom_permissions(self):
        self.client.force_authenticate(user=self.employee)
        res = self.client.patch(
            reverse('users-detail', args=[self.employee.pk]),
            {'custom_permissions': ['system-settings']},
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        reloaded = User.objects.get(pk=self.employee.pk)
        self.assertEqual(reloaded.custom_permissions.count(), 0)

        from rest_framework.test import APIRequestFactory
        req = APIRequestFactory().patch('/')
        req.user = self.employee
        ser = UserProfileSerializer(
            instance=self.employee,
            data={'custom_permissions': ['system-settings']},
            partial=True,
            context={'request': req},
        )
        self.assertFalse(ser.is_valid())
        self.assertIn('user-management', str(ser.errors['detail']))

    def test_employee_cannot_edit_approval_fields(self):
        """
        With PR C's HasUserEditPermission on UserViewSet, an employee PATCHing
        /api/users/{id}/ is blocked with HTTP 403 before serializer validation.
        """
        self.client.force_authenticate(user=self.employee)
        res = self.client.patch(
            reverse('users-detail', args=[self.employee.pk]),
            {
                'is_staff': True,
                'approval_status': 'REJECTED',
                'rejection_reason': 'Spoofed',
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        reloaded = User.objects.get(pk=self.employee.pk)
        self.assertFalse(reloaded.is_staff)
        self.assertEqual(reloaded.approval_status, 'APPROVED')
        self.assertIsNone(reloaded.rejection_reason)

    def test_admin_cannot_assign_super_admin(self):
        self.client.force_authenticate(user=self.admin)
        res = self.client.patch(
            reverse('users-detail', args=[self.target_user.pk]),
            {'role_id': self.super_admin_role.id},
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('role', res.data)
        reloaded = User.objects.get(pk=self.target_user.pk)
        self.assertEqual(reloaded.role_id, self.emp_role.id)

    def test_super_admin_can_assign_admin(self):
        self.client.force_authenticate(user=self.super_admin)
        res = self.client.patch(
            reverse('users-detail', args=[self.target_user.pk]),
            {'role_id': self.admin_role.id},
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        reloaded = User.objects.get(pk=self.target_user.pk)
        self.assertEqual(reloaded.role_id, self.admin_role.id)

    def test_admin_cannot_edit_super_admin_account(self):
        original_email = self.super_admin.email
        self.client.force_authenticate(user=self.admin)
        res = self.client.patch(
            reverse('users-detail', args=[self.super_admin.pk]),
            {'email': 'hijacked@example.com'},
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('detail', res.data)
        reloaded = User.objects.get(pk=self.super_admin.pk)
        self.assertEqual(reloaded.email, original_email)

    def test_self_edit_page_codes_limited_to_actor_pages(self):
        perm_um_edit, _ = PagePermission.objects.get_or_create(
            code='user-management:edit',
            defaults={'name': 'User Management Edit', 'module': 'SYSTEM'},
        )
        PagePermission.objects.get_or_create(
            code='archive-vault',
            defaults={'name': 'Archive Vault', 'module': 'SYSTEM'},
        )
        scoped_role = Role.objects.create(
            code='TEST_SCOPED_UM_ADMIN',
            name='Test Scoped UM Admin',
        )
        scoped_role.permissions.add(perm_um_edit)
        scoped_admin = User.objects.create_user(
            username='hardening_scoped_admin',
            email='hardening_scoped_admin@example.com',
            password='Password123!',
            role=scoped_role,
            is_active=True,
            approval_status='APPROVED',
        )

        self.client.force_authenticate(user=scoped_admin)
        res = self.client.patch(
            reverse('users-detail', args=[scoped_admin.pk]),
            {'page_codes': ['archive-vault']},
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('page_codes', res.data)
        reloaded = User.objects.get(pk=scoped_admin.pk)
        self.assertEqual(reloaded.custom_permissions.count(), 0)

    def test_no_request_context_skips_guard(self):
        serializer = UserProfileSerializer(
            instance=self.employee,
            data={'email': 'x@x.com'},
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)

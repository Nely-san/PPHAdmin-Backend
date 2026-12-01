from datetime import date
from decimal import Decimal
from rest_framework import status
from rest_framework.test import APITestCase

from biometrics_attendance.models import AttendanceRecord
from leaves_ob.models import LeaveOBApplication, OvertimeApplication
from payroll.models import PayrollRecord
from users.models import PagePermission, Person, Role, User, UserPagePermission


class PrCRbacLockdownTests(APITestCase):
    def setUp(self):
        self.admin_role, _ = Role.objects.get_or_create(
            code='ADMIN',
            defaults={'name': 'Admin', 'is_system_role': True},
        )
        self.emp_role = Role.objects.create(
            code='PR_C_EMP',
            name='PR C Employee',
        )

        # Ensure ADMIN has baseline permissions needed by tests
        for code in ('user-management', 'user-management:edit', 'attendance', 'attendance:view', 'payroll', 'system-settings'):
            perm, _ = PagePermission.objects.get_or_create(
                code=code, defaults={'name': code, 'module': 'SYSTEM'}
            )
            self.admin_role.permissions.add(perm)

        self.admin = User.objects.create_user(
            username='prc_admin',
            email='prc_admin@example.com',
            password='Password123!',
            role=self.admin_role,
            is_active=True,
            approval_status='APPROVED',
        )
        self.employee = User.objects.create_user(
            username='prc_emp1',
            email='prc_emp1@example.com',
            password='Password123!',
            role=self.emp_role,
            is_active=True,
            approval_status='APPROVED',
        )
        self.other_employee = User.objects.create_user(
            username='prc_emp2',
            email='prc_emp2@example.com',
            password='Password123!',
            role=self.emp_role,
            is_active=True,
            approval_status='APPROVED',
        )

        self.emp_person = getattr(self.employee, 'person', None) or Person.objects.create(
            user=self.employee, name='PR C Emp 1', status='ACTIVE'
        )
        self.other_person = getattr(self.other_employee, 'person', None) or Person.objects.create(
            user=self.other_employee, name='PR C Emp 2', status='ACTIVE'
        )

        PayrollRecord.objects.create(
            person=self.emp_person,
            cutoff_start=date(2026, 3, 1),
            cutoff_end=date(2026, 3, 15),
            gross_pay=Decimal('5000.00'),
            net_pay=Decimal('4500.00'),
            status='DRAFT',
        )
        AttendanceRecord.objects.create(
            person=self.emp_person,
            date=date(2026, 3, 2),
            actual_hours=Decimal('8.00'),
            status='PRESENT',
        )

    def test_has_employee_permission_override_precedence(self):
        emp_perm, _ = PagePermission.objects.get_or_create(
            code='employees', defaults={'name': 'Employees', 'module': 'HR'}
        )
        role_with_emp = Role.objects.create(code='PR_C_HR', name='PR C HR')
        role_with_emp.permissions.add(emp_perm)
        hr_user = User.objects.create_user(
            username='prc_hr_override',
            password='Password123!',
            role=role_with_emp,
            is_active=True,
            approval_status='APPROVED',
        )
        self.client.force_authenticate(user=hr_user)
        self.assertEqual(self.client.get('/api/persons/').status_code, status.HTTP_200_OK)

        # UserPagePermission override revoking 'employees' overrides role grant -> 403
        UserPagePermission.objects.create(
            user=hr_user, page_key='employees', can_view=False
        )
        self.assertEqual(self.client.get('/api/persons/').status_code, status.HTTP_403_FORBIDDEN)

    def test_payroll_endpoints_smoke(self):
        self.client.force_authenticate(user=self.employee)
        self.assertEqual(self.client.get('/api/payroll/my-payslips/').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get('/api/payroll/my-payslips/history/').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get('/api/payroll/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            self.client.post('/api/payroll/calculate/', {'cutoff_start': '2026-03-01', 'cutoff_end': '2026-03-15'}).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(self.client.get('/api/payroll/rate-adjustments/').status_code, status.HTTP_403_FORBIDDEN)

    def test_attendance_endpoints_smoke(self):
        self.client.force_authenticate(user=self.employee)
        self.assertEqual(self.client.get('/api/attendance/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get('/api/attendance/my-attendance/').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get('/api/attendance/periods/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get('/api/attendance/summaries/').status_code, status.HTTP_403_FORBIDDEN)

        res_own_field = self.client.post('/api/attendance/field-log/', {
            'person_id': str(self.emp_person.id),
            'date': '2026-03-10',
            'location': 'Client Site',
            'reason': 'Deployment',
        })
        self.assertEqual(res_own_field.status_code, status.HTTP_201_CREATED)

        res_other_field = self.client.post('/api/attendance/field-log/', {
            'person_id': str(self.other_person.id),
            'date': '2026-03-10',
            'location': 'Client Site',
            'reason': 'Spoofed',
        })
        self.assertEqual(res_other_field.status_code, status.HTTP_403_FORBIDDEN)

        # Admin AttendancePage flow
        self.client.force_authenticate(user=self.admin)
        self.assertEqual(
            self.client.get(f'/api/attendance/?personId={self.emp_person.id}').status_code,
            status.HTTP_200_OK,
        )

    def test_leaves_and_overtime_scoping_and_idor(self):
        other_leave = LeaveOBApplication.objects.create(
            person=self.other_person,
            request_type='VACATION_LEAVE',
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 2),
            total_days=2.0,
            reason='Other leave',
            status='PENDING',
        )
        other_ot = OvertimeApplication.objects.create(
            person=self.other_person,
            date=date(2026, 4, 3),
            hours=Decimal('2.00'),
            reason='Other OT',
            status='PENDING',
        )

        self.client.force_authenticate(user=self.employee)

        # Cannot file leave for someone else -> 400
        res_other = self.client.post('/api/leaves-ob/', {
            'person': str(self.other_person.id),
            'request_type': 'VACATION_LEAVE',
            'start_date': '2026-04-05',
            'end_date': '2026-04-05',
            'reason': 'Spoofed leave',
        })
        self.assertEqual(res_other.status_code, status.HTTP_400_BAD_REQUEST)

        # Cannot self-approve own leave -> 400
        res_approve = self.client.post('/api/leaves-ob/', {
            'person': str(self.emp_person.id),
            'request_type': 'VACATION_LEAVE',
            'start_date': '2026-04-05',
            'end_date': '2026-04-05',
            'reason': 'Self-approve attempt',
            'status': 'APPROVED',
        })
        self.assertEqual(res_approve.status_code, status.HTTP_400_BAD_REQUEST)

        # Can file own pending leave -> 201, and withdraw own pending leave -> 200
        res_own = self.client.post('/api/leaves-ob/', {
            'request_type': 'VACATION_LEAVE',
            'start_date': '2026-04-05',
            'end_date': '2026-04-05',
            'reason': 'Own leave',
        })
        self.assertEqual(res_own.status_code, status.HTTP_201_CREATED)
        own_leave_id = res_own.data['id']
        self.assertEqual(res_own.data['status'], 'PENDING')

        # List scoped to self only
        list_leaves = self.client.get('/api/leaves-ob/')
        self.assertEqual(list_leaves.status_code, status.HTTP_200_OK)
        self.assertEqual([r['id'] for r in list_leaves.data], [own_leave_id])

        # Cannot withdraw someone else's leave -> 404 (not in self queryset) or 403
        self.assertIn(
            self.client.post(f'/api/leaves-ob/{other_leave.id}/withdraw/').status_code,
            (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND),
        )
        self.assertEqual(
            self.client.post(f'/api/leaves-ob/{own_leave_id}/withdraw/').status_code,
            status.HTTP_200_OK,
        )

        # Same checks for overtime: cannot file for other, cannot self-approve, cannot cancel other's OT
        self.assertEqual(
            self.client.post('/api/overtime/', {
                'person': str(self.other_person.id),
                'date': '2026-04-06',
                'hours': 2.0,
                'reason': 'Spoof OT',
            }).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.post('/api/overtime/', {
                'date': '2026-04-06',
                'hours': 2.0,
                'reason': 'Self approve OT',
                'status': 'APPROVED',
            }).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertIn(
            self.client.post(f'/api/overtime/{other_ot.id}/cancel/').status_code,
            (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND),
        )

    def test_users_and_module_access_smoke(self):
        self.client.force_authenticate(user=self.employee)
        self.assertEqual(self.client.get('/api/users/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get('/api/module-access/').status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.admin)
        self.assertEqual(self.client.get('/api/users/').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get('/api/module-access/').status_code, status.HTTP_200_OK)
        self.assertEqual(
            self.client.patch(f'/api/users/{self.other_employee.id}/', {'is_staff': True}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.patch(f'/api/users/{self.other_employee.id}/', {'role': 'ADMIN'}, format='json').status_code,
            status.HTTP_200_OK,
        )

    def test_archive_vault_edit_can_restore_user_only(self):
        vault_perm, _ = PagePermission.objects.get_or_create(
            code='archive-vault:edit', defaults={'name': 'Archive Vault Edit', 'module': 'SYSTEM'}
        )
        vault_role = Role.objects.create(code='PR_C_VAULT_OP', name='Vault Operator')
        vault_role.permissions.add(vault_perm)
        vault_user = User.objects.create_user(
            username='prc_vault_op',
            email='prc_vault_op@example.com',
            password='Password123!',
            role=vault_role,
            is_active=True,
            approval_status='APPROVED',
        )
        archived_target = User.objects.create_user(
            username='prc_archived_target',
            email='prc_archived_target@example.com',
            password='Password123!',
            role=self.emp_role,
            is_active=False,
            is_archived=True,
            approval_status='APPROVED',
        )

        self.client.force_authenticate(user=vault_user)

        # Allowed: ArchiveVaultPage restore payload (isActive/is_active/isArchived/is_archived)
        res_restore = self.client.patch(
            f'/api/users/{archived_target.id}/',
            {'isActive': True, 'is_active': True, 'isArchived': False, 'is_archived': False},
            format='json',
        )
        self.assertEqual(res_restore.status_code, status.HTTP_200_OK)
        archived_target.refresh_from_db()
        self.assertTrue(archived_target.is_active)
        self.assertFalse(archived_target.is_archived)

        # Denied: extra non-restore fields (e.g., role, page_codes, password) or POST create -> 403
        self.assertEqual(
            self.client.patch(
                f'/api/users/{archived_target.id}/',
                {'is_active': True, 'role': 'ADMIN'},
                format='json',
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.patch(
                f'/api/users/{archived_target.id}/',
                {'password': 'NewPassword123!'},
                format='json',
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(
                '/api/users/',
                {'username': 'vault_created', 'password': 'Password123!'},
                format='json',
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )

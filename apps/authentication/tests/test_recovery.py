import json
import os
import unittest
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.test import Client, override_settings
from django.utils import timezone

from apps.authentication.mail import DeliveryError
from apps.authentication.models import AuthThrottle, AuthToken, Invitation, RecoveryRequest
from apps.authentication.services.accounts import RESET_LINK_DETAIL
from apps.authentication.tokens import decode_token, issue_access
from apps.organization.models import Area
from apps.workers.models import Worker, WorkerArea


class RecoveryAutomationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("AUTH_TEST_SQLITE") != "1" or connection.vendor != "sqlite":
            raise unittest.SkipTest("Recovery tests require isolated SQLite")
        cls.tables = [Area, Worker, WorkerArea, AuthThrottle, AuthToken, Invitation, RecoveryRequest]
        with connection.schema_editor() as editor:
            for model in cls.tables:
                editor.create_model(model)
        cls.settings = override_settings(
            ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"],
            AUTH_JWT_KEY="synthetic-recovery-test-key",
            PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
        )
        cls.settings.enable()

    @classmethod
    def tearDownClass(cls):
        with connection.schema_editor() as editor:
            for model in reversed(cls.tables):
                editor.delete_model(model)
        cls.settings.disable()

    def setUp(self):
        self.atomic = transaction.atomic()
        self.atomic.__enter__()
        self.client = Client()
        self.area = Area.objects.create(code="QA", name="Área sintética", active=True)

    def tearDown(self):
        transaction.set_rollback(True)
        self.atomic.__exit__(None, None, None)

    def worker(self, code, email, role="TRABAJADOR", active=True, **changes):
        password = changes.pop("password", make_password(None))
        worker = Worker.objects.create(
            first_names="Persona",
            last_names=code,
            email=email,
            password=password,
            rol=role,
            active=active,
            **changes,
        )
        if role == "TRABAJADOR":
            WorkerArea.objects.create(worker=worker, area=self.area)
        return worker

    def post_recovery(self, email):
        return self.client.post(
            "/api/auth/recovery-requests/",
            data=json.dumps({"email": email}),
            content_type="application/json",
        )

    @patch("apps.authentication.services.accounts.send_link")
    def test_known_eligible_email_sends_link_and_resolves_on_reset(self, send_link):
        admin = self.worker("A00", "admin0@gmail.com", role="ADMINISTRADOR")
        worker = self.worker("R01", "worker@gmail.com")

        response = self.post_recovery("Worker@Gmail.com")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"detail": RESET_LINK_DETAIL})
        send_link.assert_called_once()
        recipient, name, purpose, token = send_link.call_args.args
        self.assertEqual((recipient, name, purpose), (worker.email, worker.first_names, "reset"))
        self.assertEqual(decode_token(token, "reset")["sub"], str(worker.pk))
        record = AuthToken.objects.get(user=worker, purpose="reset")
        self.assertIsNone(record.consumed_at)
        recovery = RecoveryRequest.objects.get()
        self.assertEqual(recovery.user_id, worker.pk)
        self.assertIsNone(recovery.resolved_at)
        self.assertIsNone(recovery.resolved_by_id)

        admin_token = issue_access(admin, timezone.now() + timedelta(hours=1))
        pending_list = self.client.get(
            "/api/auth/admin/recovery-requests/",
            HTTP_AUTHORIZATION=f"Bearer {admin_token}",
        ).json()
        self.assertEqual(pending_list["results"][0]["status"], "pending")

        reset = self.client.post(
            "/api/auth/reset/",
            data=json.dumps(
                {
                    "token": token,
                    "password": "NewPassword!2026",
                    "password_confirmation": "NewPassword!2026",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(reset.status_code, 200)
        recovery.refresh_from_db()
        self.assertIsNotNone(recovery.resolved_at)

        resolved_list = self.client.get(
            "/api/auth/admin/recovery-requests/",
            HTTP_AUTHORIZATION=f"Bearer {admin_token}",
        ).json()
        self.assertEqual(resolved_list["results"][0]["status"], "resolved")

    @patch("apps.authentication.services.accounts.send_link")
    def test_unknown_and_ineligible_emails_return_explicit_errors(self, send_link):
        self.worker("R02", "pending@gmail.com", active=False)

        missing = self.post_recovery("missing@gmail.com")
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(missing.json().get("message", missing.json()["title"]), "No existe una cuenta registrada con ese correo.")

        pending = self.post_recovery("pending@gmail.com")
        self.assertEqual(pending.status_code, 400)
        self.assertIn("no está activa", pending.json().get("message", pending.json()["title"]))

        send_link.assert_not_called()
        self.assertFalse(RecoveryRequest.objects.exists())
        self.assertFalse(AuthToken.objects.filter(purpose="reset").exists())

    @patch("apps.authentication.services.accounts.send_link")
    def test_provider_failure_consumes_token_and_returns_error(self, send_link):
        worker = self.worker("R03", "failed@gmail.com")
        send_link.side_effect = DeliveryError("fallo sintético", "failed")

        response = self.post_recovery(worker.email)

        self.assertEqual(response.status_code, 503)
        self.assertIsNotNone(AuthToken.objects.get(user=worker, purpose="reset").consumed_at)
        self.assertFalse(RecoveryRequest.objects.exists())

    def test_admin_listing_returns_only_recovery_requests(self):
        admin = self.worker("A01", "admin@gmail.com", role="ADMINISTRADOR")
        active = self.worker("R04", "recovery@gmail.com")
        pending = self.worker("R05", "pending-list@gmail.com", active=False)
        Invitation.objects.create(
            user=pending,
            email_digest="synthetic-digest",
            delivery_status="accepted",
            created_by=admin,
        )
        old = RecoveryRequest.objects.create(user=active, resolved_at=timezone.now())
        RecoveryRequest.objects.filter(pk=old.pk).update(requested_at=timezone.now() - timedelta(days=2))
        latest = RecoveryRequest.objects.create(user=active)
        RecoveryRequest.objects.filter(pk=latest.pk).update(requested_at=timezone.now() - timedelta(days=1))
        token = issue_access(admin, timezone.now() + timedelta(hours=1))

        response = self.client.get(
            "/api/auth/admin/recovery-requests/",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["total"], 2)
        self.assertEqual([row["id"] for row in payload["results"]], [latest.pk, old.pk])
        first_row = payload["results"][0]
        self.assertEqual(first_row["account_id"], active.pk)
        self.assertEqual(first_row["name"], f"{active.first_names} {active.last_names}")
        self.assertEqual(first_row["email"], active.email)
        self.assertEqual(first_row["status"], "pending")
        self.assertIsNotNone(first_row["requested_at"])
        self.assertIsNone(first_row["resolved_at"])
        for forbidden in ("active", "delivery_status", "role", "areas", "all_areas"):
            self.assertNotIn(forbidden, first_row)
        self.assertEqual(payload["results"][1]["status"], "resolved")
        self.assertIsNotNone(payload["results"][1]["resolved_at"])

        search = self.client.get(
            "/api/auth/admin/recovery-requests/?search=recovery",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        self.assertEqual(search.status_code, 200)
        self.assertEqual(search.json()["total"], 2)

        empty_search = self.client.get(
            "/api/auth/admin/recovery-requests/?search=pending-list",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        self.assertEqual(empty_search.status_code, 200)
        self.assertEqual(empty_search.json()["total"], 0)

    def test_admin_accounts_status_reflects_real_state(self):
        admin = self.worker("A03", "admin3@gmail.com", role="ADMINISTRADOR", password=make_password("StrongPass123"))
        pending = self.worker("R07", "pending-acc@gmail.com", active=False)
        Invitation.objects.create(
            user=pending,
            email_digest="synthetic-digest",
            delivery_status="accepted",
            created_by=admin,
        )
        deactivated = self.worker(
            "R08",
            "disabled@gmail.com",
            active=False,
            password=make_password("StrongPass123"),
        )
        token = issue_access(admin, timezone.now() + timedelta(hours=1))

        response = self.client.get(
            "/api/auth/admin/accounts/",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        self.assertEqual(response.status_code, 200)
        rows = {row["id"]: row for row in response.json()["results"]}
        self.assertEqual(rows[admin.pk]["account_status"], "active")
        self.assertIsNone(rows[admin.pk]["delivery_status"])
        self.assertIs(rows[admin.pk]["is_blocked"], False)
        self.assertEqual(rows[pending.pk]["account_status"], "pending_activation")
        self.assertEqual(rows[pending.pk]["delivery_status"], "accepted")
        self.assertIs(rows[pending.pk]["is_blocked"], False)
        self.assertEqual(rows[deactivated.pk]["account_status"], "inactive")
        self.assertIsNone(rows[deactivated.pk]["delivery_status"])
        self.assertIs(rows[deactivated.pk]["is_blocked"], False)
        self.assertIsNone(rows[deactivated.pk]["blocked_until"])

    def test_unlimited_login_attempts_concurrent_sessions_and_error_format(self):
        self.worker("R09", "multi@gmail.com", password=make_password("StrongPass123"))
        self.client.get("/api/auth/csrf/")
        csrf = self.client.cookies["csrftoken"].value

        for _ in range(7):
            failed = self.client.post(
                "/api/auth/login/",
                data={"email": "multi@gmail.com", "password": "WrongPassword123"},
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
            self.assertEqual(failed.status_code, 401)
            body = failed.json()
            self.assertTrue({"title", "timestamp", "code"}.issubset(set(body)))
            self.assertTrue(set(body).issubset({"title", "message", "timestamp", "code", "account_id", "delivery_status"}))
            self.assertEqual(body["code"], "invalid_credentials")

        session_one = self.client.post(
            "/api/auth/login/",
            data={"email": "multi@gmail.com", "password": "StrongPass123"},
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(session_one.status_code, 200)
        token_one = session_one.json()["access"]

        session_two = self.client.post(
            "/api/auth/login/",
            data={"email": "multi@gmail.com", "password": "StrongPass123"},
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(session_two.status_code, 200)
        token_two = session_two.json()["access"]

        self.assertEqual(
            self.client.get("/api/auth/me/", HTTP_AUTHORIZATION=f"Bearer {token_one}").status_code,
            200,
        )
        self.assertEqual(
            self.client.get("/api/auth/me/", HTTP_AUTHORIZATION=f"Bearer {token_two}").status_code,
            200,
        )

        bad_link = self.client.post(
            "/api/auth/reset/preview/",
            data={"token": "invalid-token"},
            content_type="application/json",
        )
        self.assertEqual(bad_link.status_code, 400)
        body = bad_link.json()
        self.assertTrue({"title", "timestamp", "code"}.issubset(set(body)))
        self.assertTrue(set(body).issubset({"title", "message", "timestamp", "code", "account_id", "delivery_status"}))
        self.assertEqual(bad_link.json()["code"], "invalid_link")

    def test_admin_listing_is_protected_and_manual_issue_route_is_removed(self):
        admin = self.worker("A02", "admin2@gmail.com", role="ADMINISTRADOR")
        worker = self.worker("R06", "worker2@gmail.com")
        token = issue_access(worker, timezone.now() + timedelta(hours=1))
        self.assertEqual(
            self.client.get(
                "/api/auth/admin/recovery-requests/",
                HTTP_AUTHORIZATION=f"Bearer {token}",
            ).status_code,
            403,
        )
        admin_token = issue_access(admin, timezone.now() + timedelta(hours=1))
        self.assertEqual(
            self.client.post(
                f"/api/auth/admin/recovery-requests/{worker.pk}/issue/",
                data=json.dumps({}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {admin_token}",
            ).status_code,
            404,
        )

    def test_password_minimum_length_is_six_characters(self):
        validate_password("Tq7#pX")
        with self.assertRaises(ValidationError):
            validate_password("Tq7#p")

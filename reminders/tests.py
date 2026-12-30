from datetime import timedelta
import json
from pathlib import Path
import re
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .command_processor import extract_advance_notice
from .date_time_processor import extract_event_datetime
from .language_service import detect_command_language
from .models import EmailVerificationOTP, Reminder, UserProfile
from .n8n_service import send_reminder_to_n8n, send_reminder_to_n8n_with_detail
from .twilio_service import sign_reminder_id
from .views import extract_title


class ParserTests(TestCase):
    def test_relative_5_minutes_is_not_treated_as_advance_notice_in_initial_command(self):
        for cmd in [
            "Remind me in 5 minutes",
            "I have a meeting after 5 minutes",
            "Call me 5 minutes later",
            "5 mint baad reminder lga do",
        ]:
            self.assertIsNone(
                extract_advance_notice(cmd, require_before_keyword=True),
                f"Should not treat relative offset in {cmd!r} as advance notice",
            )
            dt = extract_event_datetime(cmd)
            self.assertIsNotNone(dt, f"Should extract datetime from {cmd!r}")
            self.assertGreater(dt, timezone.now())

    def test_explicit_before_phrase_extracts_advance_notice(self):
        self.assertEqual(
            extract_advance_notice(
                "I have a meeting tomorrow at 4 PM, call me 30 minutes before",
                require_before_keyword=True,
            ),
            30,
        )
        self.assertEqual(
            extract_advance_notice("At event time", require_before_keyword=False),
            0,
        )
        self.assertEqual(
            extract_advance_notice("30 minutes", require_before_keyword=False),
            30,
        )

    def test_extract_title_handles_imp_meeting_without_article(self):
        self.assertEqual(
            extract_title("I have imp meeting at 11:30 AM, call me 5 min before"),
            "Imp Meeting",
        )
        self.assertEqual(
            extract_title("I have to call mom at 5 PM"),
            "Call Mom",
        )


class ReminderFlowTests(TestCase):
    def setUp(self):
        gemini_patch = patch.dict("os.environ", {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""})
        gemini_patch.start()
        self.addCleanup(gemini_patch.stop)
        self.user = User.objects.create_user(username="tester", password="secret")
        UserProfile.objects.create(user=self.user, phone_number="+919876543210")
        self.client.force_login(self.user)
        self.url = reverse("reminder_home")

    @patch("reminders.views.send_reminder_to_n8n_with_detail", return_value=(True, "Call scheduled via n8n!"))
    def test_five_minute_relative_reminder_saves_via_ajax_and_quick_options(self, mock_n8n):
        res1 = self.client.post(
            self.url,
            {"command": "Remind me in 5 minutes", "input_method": "text"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res1.status_code, 200)
        data1 = res1.json()
        self.assertEqual(data1["stage"], "confirm")
        values = [opt["value"] for opt in data1["quick_options"]]
        self.assertEqual(values, ["Yes", "No"])

        res2 = self.client.post(
            self.url,
            {"command": "Yes", "input_method": "text"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res2.status_code, 200)
        data2 = res2.json()
        self.assertIn("Reminder saved successfully.", data2["response"])
        self.assertIn("Call scheduled via n8n!", data2["response"])
        self.assertEqual(data2["stage"], "idle")

        reminder = Reminder.objects.get(user=self.user)
        self.assertEqual(reminder.advance_notice_minutes, 0)
        self.assertEqual(reminder.input_method, "text")
        self.assertEqual(reminder.language, "en")
        self.assertEqual(reminder.status, "scheduled")
        self.assertGreater(reminder.reminder_datetime, timezone.now())
        mock_n8n.assert_called_once()

    def test_event_five_minutes_away_filters_past_quick_options(self):
        res1 = self.client.post(
            self.url,
            {"command": "I have a meeting in 5 minutes", "input_method": "text"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res1.status_code, 200)
        data1 = res1.json()
        self.assertEqual(data1["stage"], "advance_notice")
        values = [opt["value"] for opt in data1["quick_options"]]
        self.assertIn("0 minutes", values)
        self.assertNotIn("30 minutes before", values)

        res_bad = self.client.post(
            self.url,
            {"command": "30 minutes before", "input_method": "text"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_bad.status_code, 200)
        self.assertIn("in the past", res_bad.json()["response"])
        self.assertEqual(res_bad.json()["stage"], "advance_notice")

        res_good = self.client.post(
            self.url,
            {"command": "2 minutes before", "input_method": "text"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_good.status_code, 200)
        self.assertEqual(res_good.json()["stage"], "confirm")

    def test_future_event_offers_30_min_before_and_confirm_options(self):
        res1 = self.client.post(
            self.url,
            {"command": "I have a dentist appointment tomorrow at 4 PM", "input_method": "text"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        data1 = res1.json()
        self.assertEqual(data1["stage"], "advance_notice")
        self.assertIn("30 minutes before", [opt["value"] for opt in data1["quick_options"]])

        res2 = self.client.post(
            self.url,
            {"command": "30 minutes before", "input_method": "text"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        data2 = res2.json()
        self.assertEqual(data2["stage"], "confirm")
        self.assertEqual([opt["value"] for opt in data2["quick_options"]], ["Yes", "No"])

    def test_home_html_contains_no_inline_or_internal_css(self):
        res = self.client.get(self.url)
        self.assertEqual(res.status_code, 200)
        html = res.content.decode("utf-8")
        self.assertNotIn("<style", html.lower())
        self.assertNotIn("style=", html.lower())
        self.assertIn("auto-proceed-toggle", html)
        self.assertIn("mic-button", html)
        self.assertIn("gemini-audio-button", html)
        self.assertNotIn("live-mic-button", html)
        self.assertIn("reminders-list", html)
        self.assertIn("phone-form", html)

    @patch("reminders.views.send_reminder_to_n8n_with_detail", return_value=(True, "Call scheduled via n8n!"))
    def test_recent_reminders_list_shows_only_current_users_newest_first(self, mock_n8n):
        other_user = User.objects.create_user(username="other", password="secret")
        now = timezone.now()
        Reminder.objects.create(
            user=other_user,
            title="Other Secret",
            event_datetime=now + timedelta(hours=2),
            advance_notice_minutes=15,
            reminder_datetime=now + timedelta(hours=1, minutes=45),
            input_method="text",
        )
        Reminder.objects.create(
            user=self.user,
            title="Morning Standup",
            event_datetime=now + timedelta(hours=3),
            advance_notice_minutes=10,
            reminder_datetime=now + timedelta(hours=2, minutes=50),
            input_method="voice",
        )
        Reminder.objects.create(
            user=self.user,
            title="Doctor Visit",
            event_datetime=now + timedelta(hours=5),
            advance_notice_minutes=30,
            reminder_datetime=now + timedelta(hours=4, minutes=30),
            input_method="text",
        )

        res = self.client.get(self.url)
        html = res.content.decode("utf-8")
        self.assertNotIn("Other Secret", html)
        self.assertIn("Doctor Visit", html)
        self.assertIn("Morning Standup", html)
        self.assertLess(html.index("Doctor Visit"), html.index("Morning Standup"))

        res_confirm = self.client.post(
            self.url,
            {"command": "Remind me to call mom in 5 minutes", "input_method": "voice"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        recent = res_confirm.json()["recent_reminders"]
        self.assertEqual(len(recent), 3)
        self.assertEqual(recent[0]["title"], "Call Mom")

    @patch("reminders.views.send_reminder_to_n8n", return_value=True)
    def test_edit_and_delete_reminder_enforces_ownership_and_future_validation(self, mock_n8n):
        other_user = User.objects.create_user(username="other2", password="secret")
        now = timezone.now()
        own_reminder = Reminder.objects.create(
            user=self.user,
            title="Team Sync",
            event_datetime=now + timedelta(hours=4),
            advance_notice_minutes=15,
            reminder_datetime=now + timedelta(hours=3, minutes=45),
            input_method="text",
        )
        other_reminder = Reminder.objects.create(
            user=other_user,
            title="Private Task",
            event_datetime=now + timedelta(hours=4),
            advance_notice_minutes=15,
            reminder_datetime=now + timedelta(hours=3, minutes=45),
            input_method="text",
        )

        res_forbidden_edit = self.client.post(
            reverse("edit_reminder", args=[other_reminder.id]),
            {"event_datetime": (now + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M"), "advance_notice_minutes": "10"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_forbidden_edit.status_code, 404)

        res_forbidden_del = self.client.post(
            reverse("delete_reminder", args=[other_reminder.id]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_forbidden_del.status_code, 404)

        past_dt = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        res_past = self.client.post(
            reverse("edit_reminder", args=[own_reminder.id]),
            {"event_datetime": past_dt, "advance_notice_minutes": "10"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_past.status_code, 400)
        self.assertFalse(res_past.json()["ok"])

        new_event_local = timezone.localtime(
            now + timedelta(hours=6), ZoneInfo("Asia/Kolkata")
        ).strftime("%Y-%m-%dT%H:%M")
        res_ok = self.client.post(
            reverse("edit_reminder", args=[own_reminder.id]),
            {"title": "Updated Sync", "event_datetime": new_event_local, "advance_notice_minutes": "30"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_ok.status_code, 200)
        self.assertTrue(res_ok.json()["ok"])
        own_reminder.refresh_from_db()
        self.assertEqual(own_reminder.title, "Updated Sync")
        self.assertEqual(own_reminder.advance_notice_minutes, 30)
        self.assertEqual(own_reminder.status, "scheduled")
        self.assertEqual(
            own_reminder.reminder_datetime,
            own_reminder.event_datetime - timedelta(minutes=30),
        )

        res_del = self.client.post(
            reverse("delete_reminder", args=[own_reminder.id]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_del.status_code, 200)
        self.assertTrue(res_del.json()["ok"])
        self.assertFalse(Reminder.objects.filter(id=own_reminder.id).exists())
        self.assertEqual(len(res_del.json()["recent_reminders"]), 0)

    def test_update_phone_number_and_missing_profile_safety(self):
        no_profile_user = User.objects.create_user(username="noprofile", password="secret")
        self.client.force_login(no_profile_user)

        res_bad = self.client.post(
            reverse("update_phone_number"),
            {"phone_number": "9876543210"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_bad.status_code, 400)

        res_ok = self.client.post(
            reverse("update_phone_number"),
            {"phone_number": "+91 98765 43211"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_ok.status_code, 200)
        self.assertEqual(res_ok.json()["phone_number"], "+919876543211")
        self.assertEqual(no_profile_user.profile.phone_number, "+919876543211")

        # Saving phone number later auto-schedules future pending reminders
        user_with_delayed_phone = User.objects.create_user(username="delayed", password="secret")
        self.client.force_login(user_with_delayed_phone)
        future_rem = Reminder.objects.create(
            user=user_with_delayed_phone,
            title="Delayed Setup",
            event_datetime=timezone.now() + timedelta(hours=2),
            advance_notice_minutes=5,
            reminder_datetime=timezone.now() + timedelta(hours=1, minutes=55),
            input_method="text",
            status="pending",
        )
        with patch("reminders.views.send_reminder_to_n8n", return_value=True):
            res_delay = self.client.post(
                reverse("update_phone_number"),
                {"phone_number": "+919876543222"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(res_delay.status_code, 200)
        future_rem.refresh_from_db()
        self.assertEqual(future_rem.status, "scheduled")
        self.assertIn("pending reminder scheduled", res_delay.json()["message"])

        # Without profile does not crash send_reminder_to_n8n
        user_without_profile = User.objects.create_user(username="bare", password="secret")
        now = timezone.now()
        rem = Reminder.objects.create(
            user=user_without_profile,
            title="Test",
            event_datetime=now + timedelta(hours=1),
            advance_notice_minutes=5,
            reminder_datetime=now + timedelta(minutes=55),
            input_method="text",
        )
        self.assertFalse(send_reminder_to_n8n(rem))

    def test_upcoming_and_happened_event_sections_and_live_json(self):
        now = timezone.now()
        happened = Reminder.objects.create(
            user=self.user,
            title="Morning Sync",
            event_datetime=now - timedelta(minutes=5),
            advance_notice_minutes=0,
            reminder_datetime=now - timedelta(minutes=5),
            input_method="voice",
            status="scheduled",
        )
        upcoming = Reminder.objects.create(
            user=self.user,
            title="Evening Call",
            event_datetime=now + timedelta(hours=2),
            advance_notice_minutes=5,
            reminder_datetime=now + timedelta(hours=1, minutes=55),
            input_method="text",
            status="scheduled",
        )

        res_api = self.client.get(reverse("recent_reminders_json"))
        self.assertEqual(res_api.status_code, 200)
        self.assertIn("no-store", res_api.get("Cache-Control", ""))
        items = res_api.json()["recent_reminders"]
        by_id = {item["id"]: item for item in items}

        happened.refresh_from_db()
        self.assertEqual(happened.status, "completed")
        self.assertEqual(by_id[happened.id]["section"], "happened")
        self.assertFalse(by_id[happened.id]["is_upcoming"])
        self.assertEqual(by_id[happened.id]["status_label"], "Event Happened")

        self.assertEqual(by_id[upcoming.id]["section"], "upcoming")
        self.assertTrue(by_id[upcoming.id]["is_upcoming"])
        self.assertEqual(by_id[upcoming.id]["status_label"], "Upcoming")

        html = self.client.get(self.url).content.decode("utf-8")
        self.assertIn("Upcoming Events", html)
        self.assertIn("Event Happened", html)
        self.assertNotIn("No upcoming events", html)

        # Deleting upcoming leaves only happened events + "No upcoming events" message
        upcoming.delete()
        html_after = self.client.get(self.url).content.decode("utf-8")
        self.assertIn("No upcoming events", html_after)
        self.assertIn("Event Happened", html_after)

    @patch("reminders.views.send_reminder_to_n8n_with_detail", return_value=(True, "Call scheduled via n8n!"))
    def test_twilio_pickup_marks_happened_status_api_blocks_deleted_and_voice_snooze_reschedules(self, mock_n8n):
        # 1. Live Twilio POST pickup marks reminder completed immediately
        now = timezone.now()
        scheduled = Reminder.objects.create(
            user=self.user,
            title="Client Sync",
            event_datetime=now + timedelta(minutes=15),
            advance_notice_minutes=5,
            reminder_datetime=now + timedelta(minutes=10),
            input_method="voice",
            status="scheduled",
        )
        tok = sign_reminder_id(scheduled.id)
        expected = scheduled.reminder_datetime.isoformat()

        # Status API says should_call=True for matching expected timestamp
        res_status_ok = self.client.get(
            reverse("reminder_status_api", args=[scheduled.id]),
            {"token": tok, "expected": expected},
        )
        self.assertEqual(res_status_ok.status_code, 200)
        self.assertTrue(res_status_ok.json()["should_call"])

        # Mismatched expected timestamp (stale wait) says should_call=False
        res_status_stale = self.client.get(
            reverse("reminder_status_api", args=[scheduled.id]),
            {"token": tok, "expected": (scheduled.reminder_datetime - timedelta(minutes=30)).isoformat()},
        )
        self.assertEqual(res_status_stale.status_code, 200)
        self.assertFalse(res_status_stale.json()["should_call"])
        self.assertEqual(res_status_stale.json()["reason"], "rescheduled")

        # Twilio POST pickup immediately moves scheduled -> completed
        res_pickup = self.client.post(
            f"{reverse('twilio_voice_twiml', args=[scheduled.id])}?token={tok}&expected={__import__('urllib.parse').parse.quote(expected)}",
            {"CallSid": "CA12345", "CallStatus": "in-progress"},
        )
        self.assertEqual(res_pickup.status_code, 200)
        self.assertIn("<Gather", res_pickup.content.decode("utf-8"))
        scheduled.refresh_from_db()
        self.assertEqual(scheduled.status, "completed")

        # 2. Saying "mujhe adhe ghantey baad call krna" reschedules +30m via n8n
        before_call = timezone.now()
        res_snooze = self.client.post(
            f"{reverse('twilio_voice_reply', args=[scheduled.id])}?token={tok}",
            {"SpeechResult": "mujhe adhe ghantey baad call krna"},
        )
        self.assertEqual(res_snooze.status_code, 200)
        xml_snooze = res_snooze.content.decode("utf-8")
        self.assertIn("rescheduled", xml_snooze.lower())
        self.assertIn("<Hangup/>", xml_snooze)
        scheduled.refresh_from_db()
        self.assertEqual(scheduled.status, "scheduled")
        self.assertGreater(scheduled.reminder_datetime, before_call + timedelta(minutes=28))
        self.assertGreater(scheduled.event_datetime, before_call + timedelta(minutes=28))
        mock_n8n.assert_called_once()
        self.assertEqual(mock_n8n.call_args.kwargs.get("action"), "reschedule")

        # 3. Deleted reminder reports should_call=False (prevents orphan call)
        deleted_id = scheduled.id
        scheduled.delete()
        res_deleted = self.client.get(
            reverse("reminder_status_api", args=[deleted_id]),
            {"token": tok},
        )
        self.assertEqual(res_deleted.status_code, 404)
        self.assertFalse(res_deleted.json()["should_call"])
        self.assertEqual(res_deleted.json()["status"], "deleted")


class TwilioAndN8nIntegrationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="caller", password="secret")
        UserProfile.objects.create(user=self.user, phone_number="+919876543210")
        now = timezone.now()
        self.reminder = Reminder.objects.create(
            user=self.user,
            title="Imp Meeting",
            event_datetime=now + timedelta(hours=2),
            advance_notice_minutes=5,
            reminder_datetime=now + timedelta(hours=1, minutes=55),
            input_method="voice",
        )
        self.token = sign_reminder_id(self.reminder.id)

    def test_twilio_twiml_greeting_and_thank_you_hangup(self):
        # Unsigned requests are rejected
        res_unauth = self.client.get(reverse("twilio_voice_twiml", args=[self.reminder.id]))
        self.assertEqual(res_unauth.status_code, 403)

        # Signed greeting returns Gather + Say with spoken message
        res_greet = self.client.get(
            reverse("twilio_voice_twiml", args=[self.reminder.id]),
            {"token": self.token},
        )
        self.assertEqual(res_greet.status_code, 200)
        self.assertEqual(res_greet["Content-Type"], "application/xml")
        xml_greet = res_greet.content.decode("utf-8")
        self.assertIn('<Gather input="speech"', xml_greet)
        self.assertIn("Imp Meeting", xml_greet)

        # Repeat request keeps Gather open
        res_repeat = self.client.post(
            f"{reverse('twilio_voice_reply', args=[self.reminder.id])}?token={self.token}",
            {"SpeechResult": "Please repeat"},
        )
        self.assertEqual(res_repeat.status_code, 200)
        self.assertIn('<Gather input="speech"', res_repeat.content.decode("utf-8"))
        self.reminder.refresh_from_db()
        self.assertEqual(self.reminder.status, "pending")

        # Thank you response disconnects with Hangup and marks reminder completed
        res_thanks = self.client.post(
            f"{reverse('twilio_voice_reply', args=[self.reminder.id])}?token={self.token}",
            {"SpeechResult": "Thank you"},
        )
        self.assertEqual(res_thanks.status_code, 200)
        xml_thanks = res_thanks.content.decode("utf-8")
        self.assertIn("<Hangup/>", xml_thanks)
        self.assertNotIn("<Gather", xml_thanks)
        self.reminder.refresh_from_db()
        self.assertEqual(self.reminder.status, "completed")

    @patch.dict("os.environ", {"N8N_WEBHOOK_URL": "https://example.n8n.cloud/webhook/test"})
    @patch("reminders.n8n_service.requests.post")
    def test_send_reminder_to_n8n_sends_spoken_message_and_phone(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_post.return_value = mock_resp

        ok = send_reminder_to_n8n(self.reminder, action="create")
        self.assertTrue(ok)
        mock_post.assert_called_once()
        sent_payload = mock_post.call_args.kwargs["json"]
        self.assertEqual(sent_payload["action"], "create")
        self.assertEqual(sent_payload["reminder_id"], self.reminder.id)
        self.assertEqual(sent_payload["phone_number"], "+919876543210")
        self.assertIn("Imp Meeting", sent_payload["spoken_message"])
        self.assertIn("event_time_display", sent_payload)

    @patch.dict("os.environ", {"N8N_WEBHOOK_URL": "https://example.n8n.cloud/webhook/test"})
    @patch("reminders.n8n_service.requests.post")
    def test_send_reminder_to_n8n_reports_404_inactive_workflow(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        http_err = __import__("requests").HTTPError(response=mock_resp)
        mock_resp.raise_for_status.side_effect = http_err
        mock_post.return_value = mock_resp

        ok, detail = send_reminder_to_n8n_with_detail(self.reminder, action="create")
        self.assertFalse(ok)
        self.assertIn("404", detail)

    def test_n8n_workflow_json_is_valid(self):
        workflow_path = Path(__file__).resolve().parent.parent / "n8n" / "remindai_twilio_call_workflow.json"
        self.assertTrue(workflow_path.exists())
        data = json.loads(workflow_path.read_text(encoding="utf-8"))
        self.assertEqual(len(data["nodes"]), 16)
        node_names = {node["name"] for node in data["nodes"]}
        self.assertIn("Receive Reminder (Webhook)", node_names)
        self.assertIn("Wait Until Reminder Time", node_names)
        self.assertIn("Has Status URL?", node_names)
        self.assertIn("Check Reminder Status", node_names)
        self.assertIn("Should Still Call?", node_names)
        self.assertIn("Place Twilio Voice Call", node_names)
        self.assertIn("Twilio Voice Start (Webhook)", node_names)
        self.assertIn("Respond Start TwiML", node_names)
        self.assertIn("Twilio Speech Reply (Webhook)", node_names)
        self.assertIn("Route Speech Reply", node_names)
        self.assertIn("Respond Goodbye TwiML", node_names)


class AuthenticationAndAccessTests(TestCase):
    def setUp(self):
        self.active_user = User.objects.create_user(
            username="alice",
            email="alice@example.com",
            password="strong-password-123",
        )
        UserProfile.objects.create(
            user=self.active_user, phone_number="+919876500001"
        )
        self.inactive_user = User.objects.create_user(
            username="disabled",
            email="disabled@example.com",
            password="strong-password-123",
            is_active=False,
        )
        UserProfile.objects.create(
            user=self.inactive_user, phone_number="+919876500002"
        )

        now = timezone.now()
        self.active_reminder = Reminder.objects.create(
            user=self.active_user,
            title="Active Call",
            event_datetime=now + timedelta(hours=2),
            advance_notice_minutes=5,
            reminder_datetime=now + timedelta(hours=1, minutes=55),
            input_method="text",
            status="scheduled",
        )
        self.inactive_reminder = Reminder.objects.create(
            user=self.inactive_user,
            title="Inactive Call",
            event_datetime=now + timedelta(hours=2),
            advance_notice_minutes=5,
            reminder_datetime=now + timedelta(hours=1, minutes=55),
            input_method="text",
            status="scheduled",
        )

    def test_unauthenticated_users_cannot_access_app_or_apis(self):
        self.assertRedirects(
            self.client.get(reverse("reminder_home")),
            f"{reverse('login')}?next=/",
            fetch_redirect_response=False,
        )

        res_post_home = self.client.post(
            reverse("reminder_home"),
            {"command": "Remind me in 5 minutes"},
        )
        self.assertEqual(res_post_home.status_code, 302)
        self.assertIn(reverse("login"), res_post_home.url)
        self.assertEqual(Reminder.objects.count(), 2)

        for method, url in [
            ("post", reverse("reminder_home")),
            ("post", reverse("edit_reminder", args=[self.active_reminder.id])),
            ("post", reverse("delete_reminder", args=[self.active_reminder.id])),
            ("post", reverse("update_phone_number")),
            ("get", reverse("recent_reminders_json")),
        ]:
            res = getattr(self.client, method)(
                url,
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertEqual(res.status_code, 401, f"Expected 401 for {url}")
            self.assertFalse(res.json()["ok"])

        for url, meth in [
            (reverse("twilio_voice_twiml", args=[self.active_reminder.id]), "post"),
            (reverse("twilio_voice_reply", args=[self.active_reminder.id]), "post"),
            (reverse("reminder_status_api", args=[self.active_reminder.id]), "get"),
            (reverse("reminder_complete_api", args=[self.active_reminder.id]), "post"),
        ]:
            res = getattr(self.client, meth)(url)
            self.assertEqual(res.status_code, 403, f"Expected 403 for unsigned {url}")

    def test_inactive_user_cannot_login_or_trigger_calls(self):
        res_login = self.client.post(
            reverse("login"),
            {"identifier": "disabled@example.com", "password": "strong-password-123"},
        )
        self.assertEqual(res_login.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

        with patch.dict("os.environ", {"N8N_WEBHOOK_URL": "https://example.n8n.cloud/webhook/test"}):
            ok, detail = send_reminder_to_n8n_with_detail(self.inactive_reminder)
            self.assertFalse(ok)
            self.assertIn("active authenticated", detail.lower())

        tok = sign_reminder_id(self.inactive_reminder.id)
        res_status = self.client.get(
            reverse("reminder_status_api", args=[self.inactive_reminder.id]),
            {"token": tok},
        )
        self.assertEqual(res_status.status_code, 200)
        self.assertFalse(res_status.json()["should_call"])
        self.assertEqual(res_status.json()["reason"], "user_inactive")

        res_twiml = self.client.post(
            f"{reverse('twilio_voice_twiml', args=[self.inactive_reminder.id])}?token={tok}"
        )
        self.assertEqual(res_twiml.status_code, 200)
        self.assertIn("<Hangup/>", res_twiml.content.decode("utf-8"))
        self.assertNotIn("<Gather", res_twiml.content.decode("utf-8"))

        res_reply = self.client.post(
            f"{reverse('twilio_voice_reply', args=[self.inactive_reminder.id])}?token={tok}",
            {"SpeechResult": "call me in 30 minutes"},
        )
        self.assertEqual(res_reply.status_code, 403)

    def test_active_user_can_login_use_app_and_logout_with_clean_css(self):
        res_login_page = self.client.get(reverse("login"))
        self.assertEqual(res_login_page.status_code, 200)
        login_html = res_login_page.content.decode("utf-8")
        self.assertIn("data-password-toggle", login_html)
        self.assertIn('data-target="id_password"', login_html)
        self.assertIn("js/auth.js", login_html)
        self.assertNotIn("<style", login_html.lower())
        self.assertNotIn("style=", login_html.lower())

        res_login = self.client.post(
            reverse("login"),
            {"identifier": "alice@example.com", "password": "strong-password-123"},
        )
        self.assertRedirects(res_login, reverse("reminder_home"))

        res_home = self.client.get(reverse("reminder_home"))
        self.assertEqual(res_home.status_code, 200)
        home_html = res_home.content.decode("utf-8")
        self.assertIn("alice", home_html)
        self.assertIn("Active Call", home_html)
        self.assertIn("Logout", home_html)

        res_logout = self.client.post(reverse("logout"))
        self.assertRedirects(res_logout, reverse("login"))
        self.assertEqual(self.client.get(reverse("reminder_home")).status_code, 302)


class EmailOTPRegistrationTests(TestCase):
    def setUp(self):
        self.existing_user = User.objects.create_user(
            username="existing",
            email="olduser@example.com",
            password="ExistingUserPass!23",
        )
        now = timezone.now()
        Reminder.objects.create(
            user=self.existing_user,
            title="Old Saved Meeting",
            event_datetime=now + timedelta(hours=3),
            advance_notice_minutes=5,
            reminder_datetime=now + timedelta(hours=2, minutes=55),
            input_method="text",
            status="scheduled",
        )

    def test_register_requires_email_otp_before_creating_user_and_preserves_old_users(self):
        res_page = self.client.get(reverse("register"))
        self.assertEqual(res_page.status_code, 200)
        reg_html = res_page.content.decode("utf-8")
        self.assertEqual(reg_html.count("data-password-toggle"), 2)
        self.assertIn('data-target="id_password"', reg_html)
        self.assertIn('data-target="id_confirm_password"', reg_html)
        self.assertIn("js/auth.js", reg_html)
        self.assertNotIn("<style", reg_html.lower())
        self.assertNotIn("style=", reg_html.lower())

        # Submitting registration sends 6-digit OTP but does NOT create User yet
        res_reg = self.client.post(
            reverse("register"),
            {
                "username": "newmember",
                "email": "newmember@example.com",
                "password": "VelvetSky!9482",
                "confirm_password": "VelvetSky!9482",
            },
        )
        self.assertRedirects(res_reg, reverse("verify_otp"))
        self.assertFalse(User.objects.filter(username="newmember").exists())
        self.assertEqual(EmailVerificationOTP.objects.filter(email="newmember@example.com", is_used=False).count(), 1)
        self.assertEqual(len(mail.outbox), 1)
        match = re.search(r"\b(\d{6})\b", mail.outbox[0].body)
        self.assertIsNotNone(match)
        real_otp = match.group(1)

        res_otp_page = self.client.get(reverse("verify_otp"))
        otp_html = res_otp_page.content.decode("utf-8")
        self.assertEqual(res_otp_page.status_code, 200)
        self.assertIn("ne***@example.com", otp_html)
        self.assertNotIn("<style", otp_html.lower())
        self.assertNotIn("style=", otp_html.lower())

        # Wrong OTP leaves user uncreated
        wrong_otp = "000000" if real_otp != "000000" else "999999"
        res_bad = self.client.post(reverse("verify_otp"), {"otp": wrong_otp})
        self.assertEqual(res_bad.status_code, 200)
        self.assertIn("4 attempts remaining", res_bad.content.decode("utf-8"))
        self.assertFalse(User.objects.filter(username="newmember").exists())

        # Valid OTP creates new user in DB, logs in, and shows fresh empty reminders
        res_ok = self.client.post(reverse("verify_otp"), {"otp": real_otp})
        self.assertRedirects(res_ok, reverse("reminder_home"))
        new_user = User.objects.get(username="newmember")
        self.assertEqual(new_user.email, "newmember@example.com")
        self.assertTrue(new_user.is_active)

        home_new_html = self.client.get(reverse("reminder_home")).content.decode("utf-8")
        self.assertIn("No upcoming events", home_new_html)
        self.assertNotIn("Old Saved Meeting", home_new_html)

        # Logout and log in as old user -> old user's saved reminder is preserved
        self.client.post(reverse("logout"))
        res_old_login = self.client.post(
            reverse("login"),
            {"identifier": "olduser@example.com", "password": "ExistingUserPass!23"},
        )
        self.assertRedirects(res_old_login, reverse("reminder_home"))
        home_old_html = self.client.get(reverse("reminder_home")).content.decode("utf-8")
        self.assertIn("Old Saved Meeting", home_old_html)

    def test_duplicate_email_expired_otp_and_unconfigured_prod_email_guard(self):
        # Duplicate email rejected cleanly
        res_dup = self.client.post(
            reverse("register"),
            {
                "username": "someoneelse",
                "email": "OLDUSER@example.com",
                "password": "AnotherStrongPass!23",
                "confirm_password": "AnotherStrongPass!23",
            },
        )
        self.assertEqual(res_dup.status_code, 200)
        self.assertIn("already exists", res_dup.content.decode("utf-8"))
        self.assertFalse(User.objects.filter(username="someoneelse").exists())

        # Expired OTP cannot create user
        mail.outbox.clear()
        self.client.post(
            reverse("register"),
            {
                "username": "expireduser",
                "email": "expired@example.com",
                "password": "ExpiredPass!23",
                "confirm_password": "ExpiredPass!23",
            },
        )
        real_otp = re.search(r"\b(\d{6})\b", mail.outbox[0].body).group(1)
        EmailVerificationOTP.objects.filter(email="expired@example.com").update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )
        res_exp = self.client.post(reverse("verify_otp"), {"otp": real_otp})
        self.assertEqual(res_exp.status_code, 200)
        self.assertIn("expired", res_exp.content.decode("utf-8").lower())
        self.assertFalse(User.objects.filter(username="expireduser").exists())

        # Resend cooldown & unconfigured production console backend guard
        with override_settings(
            DEBUG=False,
            EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend",
        ):
            res_prod = self.client.post(
                reverse("register"),
                {
                    "username": "noconfig",
                    "email": "noconfig@example.com",
                    "password": "StrongPass!234",
                    "confirm_password": "StrongPass!234",
                },
            )
            self.assertEqual(res_prod.status_code, 200)
            self.assertIn("SMTP email delivery is not configured", res_prod.content.decode("utf-8"))
            self.assertFalse(User.objects.filter(username="noconfig").exists())

    def test_registration_uses_smtp_backend_and_handles_smtp_errors(self):
        captured = {}

        def _fake_smtp_send(backend_self, email_messages):
            captured["count"] = len(email_messages)
            captured["msg"] = email_messages[0]
            return len(email_messages)

        with override_settings(
            DEBUG=False,
            EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
            EMAIL_HOST="smtp.gmail.com",
            EMAIL_PORT=587,
            EMAIL_USE_TLS=True,
            EMAIL_USE_SSL=False,
            EMAIL_HOST_USER="sender@gmail.com",
            EMAIL_HOST_PASSWORD="app-password",
            DEFAULT_FROM_EMAIL="RemindAI <sender@gmail.com>",
        ):
            with patch(
                "django.core.mail.backends.smtp.EmailBackend.send_messages",
                autospec=True,
                side_effect=_fake_smtp_send,
            ):
                res = self.client.post(
                    reverse("register"),
                    {
                        "username": "smtpuser",
                        "email": "smtpuser@example.com",
                        "password": "VelvetSky!9482",
                        "confirm_password": "VelvetSky!9482",
                    },
                )
                self.assertRedirects(res, reverse("verify_otp"))
                self.assertEqual(captured["count"], 1)
                msg = captured["msg"]
                self.assertEqual(msg.to, ["smtpuser@example.com"])
                self.assertEqual(msg.from_email, "RemindAI <sender@gmail.com>")
                self.assertRegex(msg.body, r"\b\d{6}\b")
                self.assertEqual(msg.alternatives[0][1], "text/html")

            with patch(
                "django.core.mail.EmailMultiAlternatives.send",
                side_effect=__import__("smtplib").SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted"),
            ):
                res_err = self.client.post(
                    reverse("register"),
                    {
                        "username": "badauthuser",
                        "email": "badauth@example.com",
                        "password": "VelvetSky!9482",
                        "confirm_password": "VelvetSky!9482",
                    },
                )
                self.assertEqual(res_err.status_code, 200)
                self.assertIn("SMTP authentication failed", res_err.content.decode("utf-8"))
                self.assertFalse(User.objects.filter(username="badauthuser").exists())
                self.assertFalse(
                    EmailVerificationOTP.objects.filter(email="badauth@example.com", is_used=False).exists()
                )


class BilingualVoiceAutoScheduleTests(TestCase):
    def setUp(self):
        gemini_patch = patch.dict("os.environ", {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""})
        gemini_patch.start()
        self.addCleanup(gemini_patch.stop)
        self.user = User.objects.create_user(username="voiceuser", password="secret")
        UserProfile.objects.create(user=self.user, phone_number="+919876543210")
        self.client.force_login(self.user)
        self.url = reverse("reminder_home")

    def test_hindi_hinglish_english_parsers_and_language_detection(self):
        self.assertEqual(
            detect_command_language("Meri meeting hai 4 bje so tum 2 min pehle call krna"),
            "hi",
        )
        self.assertEqual(
            detect_command_language("मेरी मीटिंग है 4 बजे तो तुम 2 मिनट पहले कॉल करना"),
            "hi",
        )
        self.assertEqual(
            detect_command_language("I have a meeting tomorrow at 4 PM, call me 15 minutes before"),
            "en",
        )
        self.assertEqual(
            extract_advance_notice("Meri meeting hai 4 bje so tum 2 min pehle call krna", require_before_keyword=True),
            2,
        )
        self.assertEqual(
            extract_advance_notice("Kal subah 10 baje meeting hai aadha ghanta pehle call krna", require_before_keyword=True),
            30,
        )
        self.assertEqual(
            extract_advance_notice("मेरी मीटिंग है 4 बजे तो तुम आधे घंटे पहले कॉल करना", require_before_keyword=True),
            30,
        )
        self.assertEqual(
            extract_title("Meri client meeting hai 4 bje so tum 2 min pehle call krna"),
            "Client Meeting",
        )
        self.assertEqual(
            extract_title("मेरी मीटिंग है 4 बजे तो तुम 2 मिनट पहले कॉल करना"),
            "Meeting",
        )

        # Verify '4 bje' at 12:45 PM IST resolves to same-day 4:00 PM IST cleanly
        india_tz = ZoneInfo("Asia/Kolkata")
        fake_now = timezone.now().astimezone(india_tz).replace(hour=12, minute=45, second=0, microsecond=0)
        with patch("reminders.date_time_processor.timezone.now", return_value=fake_now):
            dt = extract_event_datetime("Meri meeting hai 4 bje so tum 2 min pehle call krna")
            self.assertIsNotNone(dt)
            dt_ist = dt.astimezone(india_tz)
            self.assertEqual(dt_ist.date(), fake_now.date())
            self.assertEqual((dt_ist.hour, dt_ist.minute), (16, 0))

    @patch("reminders.views.send_reminder_to_n8n_with_detail", return_value=(True, "Call scheduled via n8n!"))
    def test_one_shot_hindi_and_english_voice_commands_auto_schedule_and_set_call_language(self, mock_n8n):
        # 1. Hinglish voice command auto-schedules immediately without confirmation prompt
        res_hi = self.client.post(
            self.url,
            {
                "command": "Kal subah 10 baje meri meeting hai aadha ghanta pehle call karna",
                "input_method": "voice",
                "voice_lang": "en-IN",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_hi.status_code, 200)
        data_hi = res_hi.json()
        self.assertEqual(data_hi["stage"], "idle")
        self.assertEqual(data_hi["quick_options"], [])
        self.assertIn("Hindi me call aayegi", data_hi["response"])

        rem_hi = Reminder.objects.filter(user=self.user, language="hi").first()
        self.assertIsNotNone(rem_hi)
        self.assertEqual(rem_hi.title, "Meeting")
        self.assertEqual(rem_hi.advance_notice_minutes, 30)
        self.assertEqual(rem_hi.status, "scheduled")
        self.assertEqual(data_hi["recent_reminders"][0]["language"], "hi")
        self.assertEqual(data_hi["recent_reminders"][0]["language_label"], "Hindi Call")

        # 2. Devanagari Hindi voice command auto-schedules cleanly
        res_dev = self.client.post(
            self.url,
            {
                "command": "कल सुबह 11 बजे मेरी मीटिंग है तो तुम 2 मिनट पहले कॉल करना",
                "input_method": "voice",
                "voice_lang": "hi-IN",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_dev.status_code, 200)
        self.assertEqual(res_dev.json()["stage"], "idle")
        rem_dev = Reminder.objects.filter(user=self.user, advance_notice_minutes=2).first()
        self.assertIsNotNone(rem_dev)
        self.assertEqual(rem_dev.language, "hi")
        self.assertEqual(rem_dev.status, "scheduled")

        # 3. English voice command auto-schedules with English call language
        res_en = self.client.post(
            self.url,
            {
                "command": "I have an interview tomorrow at 3 PM call me 15 minutes before",
                "input_method": "voice",
                "voice_lang": "en-IN",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_en.status_code, 200)
        data_en = res_en.json()
        self.assertEqual(data_en["stage"], "idle")
        rem_en = Reminder.objects.filter(user=self.user, language="en").first()
        self.assertIsNotNone(rem_en)
        self.assertEqual(rem_en.advance_notice_minutes, 15)
        self.assertEqual(rem_en.title, "Interview")

        # Verify Twilio greeting/repeat/reschedule/goodbye speak Hindi for 'hi' and English for 'en'
        tok_hi = sign_reminder_id(rem_hi.id)
        xml_hi_greet = self.client.get(
            reverse("twilio_voice_twiml", args=[rem_hi.id]),
            {"token": tok_hi},
        ).content.decode("utf-8")
        self.assertIn('language="hi-IN"', xml_hi_greet)
        self.assertIn("नमस्ते!", xml_hi_greet)

        xml_hi_repeat = self.client.post(
            f"{reverse('twilio_voice_reply', args=[rem_hi.id])}?token={tok_hi}",
            {"SpeechResult": "dobara bolo"},
        ).content.decode("utf-8")
        self.assertIn('language="hi-IN"', xml_hi_repeat)
        self.assertIn("दोबारा", xml_hi_repeat)

        xml_hi_bye = self.client.post(
            f"{reverse('twilio_voice_reply', args=[rem_hi.id])}?token={tok_hi}",
            {"SpeechResult": "dhanyawad"},
        ).content.decode("utf-8")
        self.assertIn('language="hi-IN"', xml_hi_bye)
        self.assertIn("धन्यवाद!", xml_hi_bye)
        self.assertIn("<Hangup/>", xml_hi_bye)

        tok_en = sign_reminder_id(rem_en.id)
        xml_en_greet = self.client.get(
            reverse("twilio_voice_twiml", args=[rem_en.id]),
            {"token": tok_en},
        ).content.decode("utf-8")
        self.assertIn('language="en-IN"', xml_en_greet)
        self.assertIn("Hello! This is your RemindAI assistant.", xml_en_greet)


class GeminiIntelligenceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="gemuser", password="secret")
        UserProfile.objects.create(user=self.user, phone_number="+919876543210")

    def _mock_gemini_response(self, payload_dict):
        mock_resp = MagicMock(status_code=200)
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": json.dumps(payload_dict)}]
                    }
                }
            ]
        }
        return mock_resp

    @patch("reminders.views.send_reminder_to_n8n_with_detail", return_value=(True, "Call scheduled via n8n!"))
    def test_gemini_text_intent_parsing_auto_schedules_and_falls_back_on_error(self, mock_n8n):
        self.client.force_login(self.user)
        india_tz = ZoneInfo("Asia/Kolkata")
        future_evt = (timezone.now().astimezone(india_tz) + timedelta(days=2)).replace(
            hour=15, minute=0, second=0, microsecond=0
        )

        gemini_payload = {
            "transcript": "yar parso dopahar 3 baje dentist ke paas jana hai 20 min pehle yaad dilana",
            "intent": "schedule",
            "title": "Dentist Appointment",
            "event_datetime_iso": future_evt.isoformat(),
            "advance_notice_minutes": 20,
            "language": "hi",
            "reply_message": "",
        }

        with (
            patch.dict("os.environ", {"GEMINI_API_KEY": "test-gem-key"}),
            patch("reminders.gemini_service.requests.post", return_value=self._mock_gemini_response(gemini_payload)) as mock_post,
        ):
            res = self.client.post(
                reverse("reminder_home"),
                {"command": gemini_payload["transcript"], "input_method": "voice"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertEqual(data["ai_provider"], "gemini")
            self.assertEqual(data["stage"], "idle")
            self.assertIn("Hindi me call aayegi", data["response"])
            mock_post.assert_called_once()
            self.assertEqual(mock_post.call_args.kwargs["headers"]["x-goog-api-key"], "test-gem-key")

        rem = Reminder.objects.get(user=self.user, title="Dentist Appointment")
        self.assertEqual(rem.advance_notice_minutes, 20)
        self.assertEqual(rem.language, "hi")
        self.assertEqual(rem.status, "scheduled")

        # Fallback to deterministic local parser when Gemini request errors out
        with (
            patch.dict("os.environ", {"GEMINI_API_KEY": "test-gem-key"}),
            patch("reminders.gemini_service.requests.post", side_effect=__import__("requests").Timeout("timed out")),
        ):
            res_fb = self.client.post(
                reverse("reminder_home"),
                {"command": "I have a meeting tomorrow at 4 PM call me 10 minutes before", "input_method": "voice"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertEqual(res_fb.status_code, 200)
            self.assertEqual(res_fb.json()["ai_provider"], "local")
            self.assertEqual(res_fb.json()["stage"], "idle")
            self.assertTrue(Reminder.objects.filter(user=self.user, title="Meeting", advance_notice_minutes=10).exists())

    @patch("reminders.views.send_reminder_to_n8n_with_detail", return_value=(True, "Call scheduled via n8n!"))
    def test_direct_audio_upload_to_gemini_multimodal_endpoint(self, mock_n8n):
        audio_url = reverse("voice_audio_command")

        # Requires authentication
        self.assertEqual(
            self.client.post(audio_url, HTTP_X_REQUESTED_WITH="XMLHttpRequest").status_code,
            401,
        )

        self.client.force_login(self.user)
        html = self.client.get(reverse("reminder_home")).content.decode("utf-8")
        self.assertIn("gemini-audio-button", html)
        self.assertIn(audio_url, html)
        self.assertNotIn("<style", html.lower())
        self.assertNotIn("style=", html.lower())

        # Missing audio -> 400
        self.assertEqual(self.client.post(audio_url).status_code, 400)

        # Missing GEMINI_API_KEY -> 503
        audio_file = SimpleUploadedFile("voice.webm", b"WEBM_BYTES" * 40, content_type="audio/webm;codecs=opus")
        with patch.dict("os.environ", {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}):
            res_no_key = self.client.post(audio_url, {"audio": audio_file})
            self.assertEqual(res_no_key.status_code, 503)

        # Configured GEMINI_API_KEY -> sends inlineData audio and auto-schedules
        india_tz = ZoneInfo("Asia/Kolkata")
        future_evt = (timezone.now().astimezone(india_tz) + timedelta(hours=3)).replace(
            second=0, microsecond=0
        )
        gem_audio_payload = {
            "transcript": "Meri client call hai 3 ghante baad 5 min pehle yaad dilana",
            "intent": "schedule",
            "title": "Client Call",
            "event_datetime_iso": future_evt.isoformat(),
            "advance_notice_minutes": 5,
            "language": "hi",
            "reply_message": "",
        }
        audio_file2 = SimpleUploadedFile("voice.webm", b"WEBM_BYTES" * 40, content_type="audio/webm;codecs=opus")

        with (
            patch.dict("os.environ", {"GEMINI_API_KEY": "test-audio-key"}),
            patch("reminders.gemini_service.requests.post", return_value=self._mock_gemini_response(gem_audio_payload)) as mock_post,
        ):
            res_ok = self.client.post(audio_url, {"audio": audio_file2, "voice_lang": "en-IN"})
            self.assertEqual(res_ok.status_code, 200)
            data = res_ok.json()
            self.assertTrue(data["ok"])
            self.assertEqual(data["ai_provider"], "gemini")
            self.assertEqual(data["transcript"], gem_audio_payload["transcript"])
            self.assertEqual(data["stage"], "idle")

            sent_parts = mock_post.call_args.kwargs["json"]["contents"][0]["parts"]
            self.assertEqual(sent_parts[0]["inlineData"]["mimeType"], "audio/webm")
            self.assertTrue(len(sent_parts[0]["inlineData"]["data"]) > 20)

        rem = Reminder.objects.get(user=self.user, title="Client Call")
        self.assertEqual(rem.language, "hi")
        self.assertEqual(rem.input_method, "voice")
        self.assertEqual(rem.status, "scheduled")

    @patch("reminders.views.send_reminder_to_n8n_with_detail", return_value=(True, "Call scheduled via n8n!"))
    def test_gemini_conversational_twilio_call_reply(self, mock_n8n):
        now = timezone.now()
        rem = Reminder.objects.create(
            user=self.user,
            title="Team Sync",
            event_datetime=now + timedelta(hours=1),
            advance_notice_minutes=5,
            reminder_datetime=now + timedelta(minutes=55),
            input_method="voice",
            language="hi",
            status="scheduled",
        )
        tok = sign_reminder_id(rem.id)
        target_dt = timezone.localtime(now + timedelta(hours=2), ZoneInfo("Asia/Kolkata")).replace(second=0, microsecond=0)
        gem_call_reply = {
            "action": "reschedule",
            "reschedule_datetime_iso": target_dt.isoformat(),
        }

        with (
            patch.dict("os.environ", {"GEMINI_API_KEY": "test-call-key"}),
            patch("reminders.gemini_service.requests.post", return_value=self._mock_gemini_response(gem_call_reply)),
        ):
            res = self.client.post(
                f"{reverse('twilio_voice_reply', args=[rem.id])}?token={tok}",
                {"SpeechResult": "abhi thoda vyast hoon do ghante mein baat karunga"},
            )
            self.assertEqual(res.status_code, 200)
            xml = res.content.decode("utf-8")
            self.assertIn('language="hi-IN"', xml)
            self.assertIn("रीशेड्यूल", xml)
            rem.refresh_from_db()
            self.assertEqual(rem.status, "scheduled")
            mock_n8n.assert_called_once()

    @patch("reminders.views.send_reminder_to_n8n_with_detail", return_value=(True, "Call scheduled via n8n!"))
    def test_hands_free_greeting_and_direct_fix_command_without_notice(self, mock_n8n):
        self.client.force_login(self.user)
        home_url = reverse("reminder_home")
        audio_url = reverse("voice_audio_command")

        html = self.client.get(home_url).content.decode("utf-8")
        self.assertIn("voice-reply-toggle", html)
        self.assertNotIn("<style", html.lower())
        self.assertNotIn("style=", html.lower())

        # 1. Saying 'Hi' returns conversational greeting via Gemini
        greet_payload = {
            "transcript": "Hi",
            "intent": "greeting",
            "title": "Reminder",
            "event_datetime_iso": "",
            "advance_notice_minutes": -1,
            "language": "en",
            "reply_message": "Hi! How can I help you? Tell me your event, date, and time to fix a reminder.",
        }
        audio_hi = SimpleUploadedFile("hi.webm", b"WEBM_HI" * 30, content_type="audio/webm")
        with (
            patch.dict("os.environ", {"GEMINI_API_KEY": "test-conv-key"}),
            patch("reminders.gemini_service.requests.post", return_value=self._mock_gemini_response(greet_payload)),
        ):
            res_greet = self.client.post(audio_url, {"audio": audio_hi, "voice_lang": "en-IN"})
            self.assertEqual(res_greet.status_code, 200)
            data_greet = res_greet.json()
            self.assertTrue(data_greet["ok"])
            self.assertEqual(data_greet["intent"], "greeting")
            self.assertEqual(data_greet["stage"], "idle")
            self.assertFalse(data_greet["scheduled"])
            self.assertIn("Hi! How can I help you?", data_greet["response"])
            self.assertIn("Hi! How can I help you?", data_greet["tts_text"])

        # 2. Next turn: voice command with event + datetime and NO before-offset (-1 from Gemini) auto-schedules immediately
        india_tz = ZoneInfo("Asia/Kolkata")
        future_evt = (timezone.now().astimezone(india_tz) + timedelta(days=1)).replace(
            hour=20, minute=0, second=0, microsecond=0
        )
        fix_payload = {
            "transcript": "Kal 8 baje important event hai reminder fix karo",
            "intent": "ask_notice",
            "title": "Important Event",
            "event_datetime_iso": future_evt.isoformat(),
            "advance_notice_minutes": -1,
            "language": "hi",
            "reply_message": "Kitni der pehle call karoon?",
        }
        audio_cmd = SimpleUploadedFile("cmd.webm", b"WEBM_CMD" * 30, content_type="audio/webm")
        with (
            patch.dict("os.environ", {"GEMINI_API_KEY": "test-conv-key"}),
            patch("reminders.gemini_service.requests.post", return_value=self._mock_gemini_response(fix_payload)),
        ):
            res_cmd = self.client.post(audio_url, {"audio": audio_cmd, "voice_lang": "en-IN"})
            self.assertEqual(res_cmd.status_code, 200)
            data_cmd = res_cmd.json()
            self.assertTrue(data_cmd["ok"])
            self.assertEqual(data_cmd["intent"], "schedule")
            self.assertEqual(data_cmd["stage"], "idle")
            self.assertTrue(data_cmd["scheduled"])
            self.assertEqual(data_cmd["quick_options"], [])
            self.assertIn("schedule ho gaya hai", data_cmd["response"])
            self.assertIn("Done! Reminder fixed for Important Event", data_cmd["tts_text"])

        rem_gem = Reminder.objects.get(user=self.user, title="Important Event")
        self.assertEqual(rem_gem.advance_notice_minutes, 0)
        self.assertEqual(rem_gem.language, "hi")
        self.assertEqual(rem_gem.status, "scheduled")

        # 3. Deterministic fallback also greets on 'Hi' and auto-schedules 'Mere kal 9 baje ka event hai reminder fix karo'
        with patch.dict("os.environ", {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}):
            fb_hi = self.client.post(
                home_url,
                {"command": "Hi", "input_method": "voice", "voice_lang": "hi-IN"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertEqual(fb_hi.status_code, 200)
            fb_hi_json = fb_hi.json()
            self.assertEqual(fb_hi_json["intent"], "greeting")
            self.assertIn("Hi! How can I help you?", fb_hi_json["response"])

            fb_fix = self.client.post(
                home_url,
                {
                    "command": "Mere kal 9 baje ka event hai reminder fix karo",
                    "input_method": "voice",
                    "voice_lang": "en-IN",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertEqual(fb_fix.status_code, 200)
            fb_fix_json = fb_fix.json()
            self.assertEqual(fb_fix_json["stage"], "idle")
            self.assertTrue(fb_fix_json["scheduled"])

        rem_fb = Reminder.objects.get(user=self.user, title="Event")
        self.assertEqual(rem_fb.advance_notice_minutes, 0)
        self.assertEqual(rem_fb.language, "hi")
        self.assertEqual(rem_fb.status, "scheduled")

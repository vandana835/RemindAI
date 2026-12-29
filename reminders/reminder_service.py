from django.utils import timezone
from datetime import timedelta

from .models import Reminder


def save_reminder(
    user,
    title,
    event_datetime,
    advance_notice_minutes,
    input_method
):

    reminder_datetime = event_datetime - timedelta(
        minutes=advance_notice_minutes
    )

    if reminder_datetime <= timezone.now():
        return None, "Reminder time must be in the future."

    reminder = Reminder.objects.create(
        user=user,
        title=title,
        event_datetime=event_datetime,
        advance_notice_minutes=advance_notice_minutes,
        reminder_datetime=reminder_datetime,
        input_method=input_method,
        status='pending'
    )

    return reminder, "Reminder saved successfully."
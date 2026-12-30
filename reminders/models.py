
from django.db import models
from django.contrib.auth.models import User


class Reminder(models.Model):

    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('scheduled', 'Scheduled'),
        ('completed', 'Completed'),
        ('cancelled', 'Cancelled'),
    ]

    INPUT_METHOD_CHOICES = [
        ('text', 'Text'),
        ('voice', 'Voice'),
    ]

    LANGUAGE_CHOICES = [
        ('en', 'English'),
        ('hi', 'Hindi'),
    ]

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='reminders'
    )

    title = models.CharField(max_length=255)

    description = models.TextField(blank=True, null=True)

    event_datetime = models.DateTimeField()

    advance_notice_minutes = models.PositiveIntegerField()

    reminder_datetime = models.DateTimeField()

    input_method = models.CharField(
        max_length=10,
        choices=INPUT_METHOD_CHOICES
    )

    language = models.CharField(
        max_length=10,
        choices=LANGUAGE_CHOICES,
        default='en',
    )

    status = models.CharField(
        max_length=20,
        
        choices=STATUS_CHOICES,
        default='pending'
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title




class UserProfile(models.Model):

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name='profile'
    )

    phone_number = models.CharField(
        max_length=15,
        unique=True
    )

    def __str__(self):
        return self.user.username


class EmailVerificationOTP(models.Model):
    email = models.EmailField(db_index=True)
    username = models.CharField(max_length=150)
    password_hash = models.CharField(max_length=255)
    otp_hash = models.CharField(max_length=255)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    is_used = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.username} <{self.email}>"


from django.contrib import admin
from .models import EmailVerificationOTP, Reminder, UserProfile


@admin.register(Reminder)
class ReminderAdmin(admin.ModelAdmin):

    list_display = (
        'id',
        'title',
        'user',
        'event_datetime',
        'advance_notice_minutes',
        'reminder_datetime',
        'input_method',
        'language',
        'status',
    )

    list_filter = ('status', 'input_method', 'language', 'created_at')

    search_fields = ('title', 'description', 'user__username')

    ordering = ('-created_at',)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = (
        'user',
        'phone_number',
    )


@admin.register(EmailVerificationOTP)
class EmailVerificationOTPAdmin(admin.ModelAdmin):
    list_display = (
        'username',
        'email',
        'attempts',
        'is_used',
        'expires_at',
        'created_at',
    )
    list_filter = ('is_used', 'created_at')
    search_fields = ('username', 'email')
    exclude = ('password_hash', 'otp_hash')
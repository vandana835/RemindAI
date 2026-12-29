
from django.contrib import admin
from .models import Reminder, UserProfile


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
        'status',
    )

    list_filter = ('status', 'input_method', 'created_at')

    search_fields = ('title', 'description', 'user__username')

    ordering = ('-created_at',)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = (
        'user',
        'phone_number',
    )
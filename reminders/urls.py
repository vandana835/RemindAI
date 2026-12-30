from django.urls import path
from . import views

urlpatterns = [
    path('login/', views.login_view, name='login'),
    path('register/', views.register_view, name='register'),
    path('verify-otp/', views.verify_otp_view, name='verify_otp'),
    path('verify-otp/resend/', views.resend_otp_view, name='resend_otp'),
    path('logout/', views.logout_view, name='logout'),
    path('', views.reminder_home, name='reminder_home'),
    path('reminders/<int:reminder_id>/edit/', views.edit_reminder, name='edit_reminder'),
    path('reminders/<int:reminder_id>/delete/', views.delete_reminder, name='delete_reminder'),
    path('profile/phone/', views.update_phone_number, name='update_phone_number'),
    path('profile/phone/verify/start/', views.verify_twilio_phone_start, name='verify_twilio_phone_start'),
    path('profile/phone/verify/status/', views.verify_twilio_phone_status, name='verify_twilio_phone_status'),
    path('api/reminders/recent/', views.recent_reminders_json, name='recent_reminders_json'),
    path('twilio/voice/<int:reminder_id>/', views.twilio_voice_twiml, name='twilio_voice_twiml'),
    path('twilio/voice/<int:reminder_id>/reply/', views.twilio_voice_reply, name='twilio_voice_reply'),
    path('api/reminders/<int:reminder_id>/status/', views.reminder_status_api, name='reminder_status_api'),
    path('api/reminders/<int:reminder_id>/complete/', views.reminder_complete_api, name='reminder_complete_api'),
]

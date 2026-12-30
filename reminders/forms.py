import re

from django import forms
from django.contrib.auth import authenticate
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.db.models import Q


class EmailOrUsernameLoginForm(forms.Form):
    identifier = forms.CharField(
        label="Username or Email",
        max_length=254,
        strip=True,
    )
    password = forms.CharField(
        label="Password",
        widget=forms.PasswordInput,
        strip=False,
    )

    def __init__(self, request=None, *args, **kwargs):
        self.request = request
        self.user_cache = None
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        identifier = cleaned.get("identifier", "").strip()
        password = cleaned.get("password")

        if identifier and password:
            matched_user = User.objects.filter(
                Q(username__iexact=identifier) | Q(email__iexact=identifier)
            ).first()
            lookup_username = matched_user.username if matched_user else identifier

            user = authenticate(
                self.request,
                username=lookup_username,
                password=password,
            )
            if user is None:
                # Check if an inactive user matched so they receive a clear error
                if matched_user and matched_user.check_password(password) and not matched_user.is_active:
                    raise forms.ValidationError("This account is inactive.")
                raise forms.ValidationError(
                    "Invalid username/email or password."
                )
            if not user.is_active:
                raise forms.ValidationError("This account is inactive.")
            self.user_cache = user

        return cleaned

    def get_user(self):
        return self.user_cache


class RegistrationForm(forms.Form):
    username = forms.CharField(
        max_length=150,
        validators=[UnicodeUsernameValidator()],
    )
    email = forms.EmailField(max_length=254)
    password = forms.CharField(widget=forms.PasswordInput, strip=False)
    confirm_password = forms.CharField(widget=forms.PasswordInput, strip=False)

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError("This username is already taken.")
        return username

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(
                "An account with this email already exists. Please sign in instead."
            )
        return email

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get("password")
        confirm = cleaned.get("confirm_password")
        username = cleaned.get("username")
        email = cleaned.get("email")

        if password and confirm and password != confirm:
            self.add_error("confirm_password", "Passwords do not match.")
        elif password:
            temp_user = User(username=username or "", email=email or "")
            validate_password(password, user=temp_user)

        return cleaned


class OTPVerifyForm(forms.Form):
    otp = forms.CharField(max_length=6, min_length=6, strip=True)

    def clean_otp(self):
        code = re.sub(r"\s+", "", self.cleaned_data["otp"])
        if not re.fullmatch(r"\d{6}", code):
            raise forms.ValidationError("Enter a valid 6-digit OTP code.")
        return code

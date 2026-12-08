from django import forms
from django.conf import settings
from django.contrib.auth import password_validation
from django.contrib.auth.forms import AuthenticationForm, PasswordResetForm
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.forms import modelformset_factory
from django.urls import reverse
from django.utils.html import format_html

from catalog.models import PrintRate, Shop

from .models import Role, User
from .services import check_account_change, is_locked


EMAIL_TAKEN = "An account with this email already exists."


def save_unique_email(form, save):
    """Run `save`. If another request took the email first, report it on the form and return None."""
    try:
        with transaction.atomic():
            return save()
    except IntegrityError:
        form.add_error("email", EMAIL_TAKEN)
        return None


class SignupForm(forms.ModelForm):
    password1 = forms.CharField(label="Password", widget=forms.PasswordInput)
    password2 = forms.CharField(label="Confirm password", widget=forms.PasswordInput)
    accept_privacy = forms.BooleanField(
        label="I have read and agree to the Privacy Notice",
        error_messages={"required": "You need to agree to the Privacy Notice to create an account."},
    )

    class Meta:
        model = User
        fields = ["email", "full_name", "phone_number"]  # role is never user-settable

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["accept_privacy"].help_text = format_html(
            '<a href="{}" target="_blank" rel="noopener">Read the Privacy Notice</a>', reverse("accounts:privacy"))

    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data["email"])
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get("password1"), cleaned.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "Passwords do not match.")
        elif p1:
            candidate = User(email=cleaned.get("email", ""), full_name=cleaned.get("full_name", ""))
            try:
                password_validation.validate_password(p1, candidate)
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return cleaned

    def save(self, commit=True):
        user = super().save(commit=False)
        user.role = Role.STUDENT
        user.email_confirmed = not settings.EMAIL_CONFIRMATION_REQUIRED  # BR-28
        user.phone_number = self.cleaned_data.get("phone_number") or None
        user.set_password(self.cleaned_data["password1"])
        if commit:
            user.save()
        return user


class EmailLoginForm(AuthenticationForm):
    """Login form that asks for an email address (the User model's USERNAME_FIELD)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].widget = forms.EmailInput(attrs={"autocomplete": "email", "autofocus": True})
        self.fields["username"].label = "Email"
        self.unconfirmed = False

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if not user.email_confirmed:  # BR-28
            self.unconfirmed = True
            raise forms.ValidationError(
                "Please confirm your email address first. Open the link we emailed you, or ask for a new one.",
                code="unconfirmed")


class ProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ["full_name", "email", "phone_number"]
        labels = {"full_name": "Full name", "email": "Email", "phone_number": "Contact number"}

    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data["email"])
        if User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean_phone_number(self):
        return (self.cleaned_data.get("phone_number") or "").strip() or None  # format: see the model


class AdminUserForm(ProfileForm):
    """Admin edit of any account. Superuser role/status are locked (rule 1 in services)."""

    class Meta(ProfileForm.Meta):
        fields = ["full_name", "email", "phone_number", "role", "is_active"]
        labels = {**ProfileForm.Meta.labels, "role": "Role", "is_active": "Active (can log in)"}

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.actor = actor
        if is_locked(self.instance):
            self.fields["role"].disabled = True
            self.fields["is_active"].disabled = True
            self.fields["role"].help_text = "Superuser: manage in Django admin."

    def clean(self):
        cd = super().clean()
        role, active = cd.get("role"), cd.get("is_active")
        # Inside clean() self.instance still holds the ORIGINAL values (construct_instance runs later).
        if self.instance.pk and role is not None and active is not None:
            try:
                check_account_change(self.actor, self.instance, role, active)
            except ValidationError as exc:
                self.add_error(None, exc)
        return cd


class AdminUserCreateForm(SignupForm):
    """Admin-only: creates a user of any role. New users are active."""

    role = forms.ChoiceField(choices=Role.choices, initial=Role.STUDENT)
    field_order = ["full_name", "email", "phone_number", "role", "password1", "password2"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        del self.fields["accept_privacy"]  # the person agrees themselves when they first use the account

    def save(self, commit=True):
        user = super().save(commit=False)
        user.role = self.cleaned_data["role"]
        user.email_confirmed = True  # the admin vouches for accounts they create
        if commit:
            user.save()
        return user


class ShopForm(forms.ModelForm):
    class Meta:
        model = Shop
        fields = ["name", "location", "contact_email", "contact_phone", "is_active"]
        labels = {"is_active": "Accepting online orders", "contact_phone": "Contact phone", "contact_email": "Contact email"}
        help_texts = {
            "contact_email": "Shown on the Privacy Notice as the contact for questions about personal data. Optional.",
            "contact_phone": "Shown in the page footer and on the Privacy Notice. Optional.",
        }


RateFormSet = modelformset_factory(PrintRate, fields=["price_per_page", "is_active"], extra=0, can_delete=False,
                                   edit_only=True)  # rates are edited here, never created


class ResetRequestForm(PasswordResetForm):
    """Asks for the account's email. Inactive accounts and accounts without a usable password (such as an
    anonymized account) never get a link: Django's get_users skips both."""

    email = forms.EmailField(label="Email", max_length=120, widget=forms.EmailInput(attrs={"autocomplete": "email"}))


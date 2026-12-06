from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST
from django.urls import reverse_lazy

from . import emailconfirm
from .forms import EmailLoginForm, ProfileForm, SignupForm, save_unique_email
from .models import User


def signup(request):
    if request.user.is_authenticated:
        return redirect("home")
    form = SignupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = save_unique_email(form, form.save)
        if user and not user.email_confirmed:  # BR-28: confirm the email before the first login
            request.session[PENDING_KEY] = user.email
            link = emailconfirm.send_confirmation(request, user)
            if link is None:
                messages.warning(request, "Your account was created, but the confirmation email could not be sent. Try again below.")
            return redirect("accounts:confirm_sent")
        if user:
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            messages.success(request, f"Account created. Welcome to PrintQ, {user.full_name}.")
            return redirect("home")
    return render(request, "accounts/signup.html", {"form": form})


PENDING_KEY = "printq_pending_confirm"


def _dev_link(request, user):
    """With the console mail backend (no mail server), show the link so the flow can still be tried."""
    if settings.DEBUG and settings.EMAIL_BACKEND.endswith("console.EmailBackend") and user and not user.email_confirmed:
        return emailconfirm.link_for(request, user)
    return None


def confirm_sent(request):
    """'Check your email' page, with a form to ask for a new link."""
    email = request.session.get(PENDING_KEY, "")
    user = User.objects.filter(email__iexact=email).first() if email else None
    return render(request, "accounts/confirm_sent.html", {"email": email, "dev_link": _dev_link(request, user)})


def confirm_email(request, token):
    try:
        user = emailconfirm.user_for_token(token)
    except emailconfirm.LinkInvalid:
        return render(request, "accounts/confirm_invalid.html", status=400)
    if not user.email_confirmed:
        user.email_confirmed = True
        user.save(update_fields=["email_confirmed"])
    request.session.pop(PENDING_KEY, None)
    messages.success(request, "Your email is confirmed. You can log in now.")
    return redirect("accounts:login")


@require_POST
def confirm_resend(request):
    email = User.objects.normalize_email((request.POST.get("email") or "").strip())
    if not email or "@" not in email:
        messages.error(request, "Enter the email address you signed up with.")
        return redirect("accounts:confirm_sent")
    request.session[PENDING_KEY] = email
    if not emailconfirm.may_resend(email):
        messages.warning(request, "An email was sent a moment ago. Please wait a minute before asking again.")
        return redirect("accounts:confirm_sent")
    user = User.objects.filter(email__iexact=email, role="STUDENT", is_active=True, email_confirmed=False).first()
    if user:
        emailconfirm.send_confirmation(request, user)
    # The same answer whether or not the address exists, so this page cannot be used to find accounts.
    messages.success(request, "If that address has an account waiting for confirmation, a new email is on its way.")
    return redirect("accounts:confirm_sent")


def privacy(request):
    """The Privacy Notice. Public, so it can be read before signing up."""
    return render(request, "accounts/privacy.html")


@login_required
def profile(request):
    return render(request, "accounts/profile.html", {"profile_user": request.user})


@login_required
def profile_edit(request):
    # Edit a fresh copy so failed validation never leaks half-edited values into request.user (nav bar).
    form = ProfileForm(request.POST or None, instance=User.objects.get(pk=request.user.pk))
    if request.method == "POST":
        if form.is_valid() and save_unique_email(form, form.save):
            messages.success(request, "Profile updated.")
            return redirect("accounts:profile")
        messages.error(request, "Please fix the errors below.")
    return render(request, "accounts/profile_edit.html", {"form": form})


class LoginView(auth_views.LoginView):
    template_name = "accounts/login.html"
    authentication_form = EmailLoginForm
    redirect_authenticated_user = True

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, f"Welcome back, {self.request.user.full_name}.")
        return response


class LogoutView(auth_views.LogoutView):
    def post(self, request, *args, **kwargs):
        response = super().post(request, *args, **kwargs)
        messages.info(request, "You have been logged out.")
        return response


class PasswordChangeView(auth_views.PasswordChangeView):
    template_name = "accounts/password_change.html"
    success_url = reverse_lazy("accounts:profile")

    def form_valid(self, form):
        response = super().form_valid(form)  # Django keeps the session valid (update_session_auth_hash)
        messages.success(self.request, "Password changed.")
        return response

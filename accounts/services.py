"""Account-administration rules (single source of truth for admin edits, toggles and password resets)."""
from django.core.exceptions import ValidationError
from django.db import transaction

from .models import Role, User

SUPERUSER_MSG = "Superuser accounts keep the Admin role and stay active. Manage them in Django admin."
SELF_DEACTIVATE_MSG = "You can't deactivate your own account."
LAST_ADMIN_MSG = "PrintQ needs at least one active admin. Make someone else an admin first."


def is_locked(user) -> bool:
    """Superuser accounts are managed in Django admin, not in the app."""
    return user.is_superuser


def other_active_admins(target) -> int:
    return User.objects.filter(role=Role.ADMIN, is_active=True).exclude(pk=target.pk).count()


def check_account_change(actor, target, new_role, new_active, admin_rows=None) -> None:
    """Raise ValidationError (plain message) if the change is not allowed.

    admin_rows: optional list of (pk, is_active) for all ADMIN-role users, read under a lock by
    apply_account_change. When given, rule 3 counts from it instead of querying again.
    """
    # An anonymized account is closed for good: no edits, no reactivation.
    if is_anonymized(target):
        raise ValidationError(ALREADY_ANON_MSG_CHANGE)
    # Rule 1 (R1/R13): only an actual role/status change of a superuser is blocked.
    if is_locked(target) and (new_role != target.role or new_active != target.is_active):
        raise ValidationError(SUPERUSER_MSG)
    # Rule 2
    if target.pk == actor.pk and not new_active:
        raise ValidationError(SELF_DEACTIVATE_MSG)
    # Rule 3: an active admin is being demoted or deactivated while no other active admin exists.
    if target.role == Role.ADMIN and target.is_active and (new_role != Role.ADMIN or not new_active):
        if admin_rows is not None:
            others = sum(1 for pk, active in admin_rows if active and pk != target.pk)
        else:
            others = other_active_admins(target)
        if others == 0:
            raise ValidationError(LAST_ADMIN_MSG)


@transaction.atomic
def apply_account_change(actor, target_pk, *, role=None, is_active, **fields) -> User:
    """Serialize admin-role changes, re-check the rules, then save.

    select_for_update locks the admin rows so two concurrent demotions cannot both pass rule 3.
    Note: SQLite (used in tests) ignores select_for_update, so tests cover the logic only.
    """
    admin_rows = list(User.objects.select_for_update().filter(role=Role.ADMIN).values_list("pk", "is_active"))
    target = User.objects.select_for_update().get(pk=target_pk)  # fresh row, ORIGINAL values
    role = target.role if role is None else role
    check_account_change(actor, target, role, is_active, admin_rows=admin_rows)
    for key, value in fields.items():
        setattr(target, key, value)
    target.role, target.is_active = role, is_active
    target.save()
    return target


def can_reset_password(actor, target) -> bool:
    return not is_locked(target) or actor.pk == target.pk


# --- Anonymize an account (data privacy: remove personal details, keep the shop's transaction history) ---------
ANON_EMAIL_DOMAIN = "anonymized.invalid"  # a reserved name that can never be a real address
ANON_NAME = "Deleted user"
SELF_ANON_MSG = "You can't anonymize your own account."
ADMIN_ANON_MSG = "Admin accounts can't be anonymized. Change this account to another role first."
ALREADY_ANON_MSG = "This account was already anonymized."
ALREADY_ANON_MSG_CHANGE = "This account was anonymized, so it can no longer be changed."


def is_anonymized(user) -> bool:
    return (user.email or "").endswith("@" + ANON_EMAIL_DOMAIN)


def check_anonymize(actor, target) -> None:
    """Raise ValidationError (plain message) if the account may not be anonymized now."""
    from orders.models import Order, Status

    if is_anonymized(target):
        raise ValidationError(ALREADY_ANON_MSG)
    if target.pk == actor.pk:
        raise ValidationError(SELF_ANON_MSG)
    if is_locked(target):
        raise ValidationError(SUPERUSER_MSG)
    if target.role == Role.ADMIN:
        raise ValidationError(ADMIN_ANON_MSG)
    active = Order.objects.filter(user=target).exclude(status__in=[Status.COMPLETED, Status.CANCELLED]).count()
    if active:
        raise ValidationError(
            f"This account has {active} active order{'s' if active != 1 else ''}. "
            "Complete or cancel them first, then anonymize the account.")


def anonymize_account(actor, target_pk) -> User:
    """Permanently remove a student's or operator's personal details and stored files.

    Removed: name, email, contact number, order notes, and the stored files and file names of the account's
    finished orders and unconfirmed uploads. The account is deactivated and its password made unusable.
    Kept: every order, its prices, pages, copies and status history, and the log rows that name this account
    (they now show "Deleted user"), so the shop's transaction records stay whole (BR-09, BR-16).
    Files are cleared first, so if storage fails nothing about the account changes and the action can be retried.
    """
    from orders import services as order_services
    from orders import storage
    from orders.models import Order, PendingUpload

    target = User.objects.get(pk=target_pk)
    check_anonymize(actor, target)

    for order in Order.objects.filter(user=target, status__in=order_services.FILE_DELETE_STATUSES):
        if order.items.exclude(file_url="").exists():
            order_services.delete_order_files(order.pk, actor)

    paths = list(PendingUpload.objects.filter(user=target).values_list("file_url", flat=True))
    if paths:
        if not storage.delete_files(paths):
            raise ValidationError("Some stored files could not be deleted right now. Please try again.")
        PendingUpload.objects.filter(user=target).delete()

    with transaction.atomic():
        target = User.objects.select_for_update().get(pk=target_pk)
        check_anonymize(actor, target)  # re-check under the lock: an order may have been placed meanwhile
        Order.objects.filter(user=target).update(notes=None)
        target.email = f"deleted-{target.pk}@{ANON_EMAIL_DOMAIN}"
        target.full_name = ANON_NAME
        target.phone_number = None
        target.is_active = False
        target.set_unusable_password()
        target.save()
    return target


from django.db.models import Q

from apps.pagination import cursor_page
from apps.workers.models import Worker
from apps.workers.services.areas import area_summaries

from ..models import RecoveryRequest


def search_people(queryset, search, prefix):
    for word in search.split():
        queryset = queryset.filter(
            Q(**{prefix + "first_names__icontains": word})
            | Q(**{prefix + "last_names__icontains": word})
            | Q(**{prefix + "email__icontains": word})
        )
    return queryset


def account_status(user):
    if user.active:
        return "active"
    if not user.has_usable_password():
        return "pending_activation"
    return "inactive"


def account_snapshots(accounts):
    areas = area_summaries(accounts)
    rows = []
    for user in accounts:
        status = account_status(user)
        invitation = user.invitation if hasattr(user, "invitation") else None
        rows.append(
            {
                "id": user.pk,
                "name": f"{user.first_names} {user.last_names}",
                "email": user.email,
                "role": user.global_role,
                "active": user.active,
                "account_status": status,
                "delivery_status": (
                    invitation.delivery_status
                    if invitation is not None and status == "pending_activation"
                    else None
                ),
                "is_blocked": False,
                "blocked_until": None,
                **areas[user.pk],
            }
        )
    return rows


def account_page(user, query):
    accounts = Worker.objects.select_related("invitation")
    accounts = search_people(accounts, query["search"], "")
    if "active" in query:
        accounts = accounts.filter(active=query["active"])
    status = query.get("status")
    if status == "active":
        accounts = accounts.filter(active=True)
    elif status == "pending_activation":
        accounts = accounts.filter(active=False).filter(Q(password="") | Q(password__startswith="!"))
    elif status == "inactive":
        accounts = accounts.filter(active=False).exclude(Q(password="") | Q(password__startswith="!"))
    return cursor_page(accounts, query=query, user=user, resource="accounts", serialize=account_snapshots)


def recovery_snapshots(requests):
    return [
        {
            "id": entry.pk,
            "account_id": entry.user_id,
            "name": f"{entry.user.first_names} {entry.user.last_names}".strip(),
            "email": entry.user.email,
            "requested_at": entry.requested_at,
            "resolved_at": entry.resolved_at,
            "status": "resolved" if entry.resolved_at else "pending",
        }
        for entry in requests
    ]


def recovery_page(user, query):
    requests = RecoveryRequest.objects.select_related("user")
    requests = search_people(requests, query["search"], "user__")
    return cursor_page(requests, query=query, user=user, resource="recoveries", serialize=recovery_snapshots)

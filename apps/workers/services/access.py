from django.db.models import Exists, OuterRef, Q

from apps.authentication.models import FINAL_ROLES
from apps.organization.services.areas import active_area_ids
from ..models import Worker, WorkerArea


def eligible_workers(area_ids, search="", *, assume_active=False):
    areas = list(area_ids) if assume_active else active_area_ids(area_ids)
    workers = _eligible_workers(Q(area_id__in=areas))
    for word in search.split():
        workers = workers.filter(Q(first_names__icontains=word) | Q(last_names__icontains=word))
    return workers


def eligible_workers_in_outer_project_area():
    return _eligible_workers(Q(area_id=OuterRef(OuterRef("area_id"))))


def _eligible_workers(area_filter):
    memberships = WorkerArea.objects.filter(worker_id=OuterRef("pk")).filter(area_filter)
    return Worker.objects.filter(active=True, rol__in=FINAL_ROLES).filter(
        Q(rol="ADMINISTRADOR") | Exists(memberships)
    )

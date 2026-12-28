from apps.organization.models import Area

from ..models import WorkerArea


def authorized_areas(worker):
    areas = Area.objects.filter(active=True)
    if worker.global_role == "ADMINISTRADOR":
        return areas
    return areas.filter(worker_memberships__worker=worker)


def area_summary(worker):
    return {
        "areas": list(authorized_areas(worker).order_by("name").values("id", "name")),
    }


def area_summaries(workers):
    workers = list(workers)
    selected = {}
    for worker_id, area_id in WorkerArea.objects.filter(worker__in=workers).values_list("worker_id", "area_id"):
        selected.setdefault(worker_id, set()).add(area_id)
    area_ids = set()
    for ids in selected.values():
        area_ids.update(ids)
    areas = Area.objects.filter(active=True)
    if not any(worker.global_role == "ADMINISTRADOR" for worker in workers):
        areas = areas.filter(pk__in=area_ids)
    areas = list(areas.order_by("name").values("id", "name"))
    return {
        worker.pk: {
            "areas": [area for area in areas if worker.global_role == "ADMINISTRADOR" or area["id"] in selected.get(worker.pk, set())],
        }
        for worker in workers
    }

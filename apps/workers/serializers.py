from django.contrib.auth.hashers import make_password
from django.db import transaction
from rest_framework import serializers

from apps.organization.models import Area, Specialty
from .models import Worker, WorkerArea, WorkerSpecialty
from .services.specialties import replace_worker_specialties
from .validators import gmail_address


class WorkerSpecialtySerializer(serializers.ModelSerializer):
    id = serializers.PrimaryKeyRelatedField(source="specialty", queryset=Specialty.objects.all())
    level = serializers.IntegerField(min_value=1, max_value=3, required=False, default=1)
    name = serializers.CharField(source="specialty.name", read_only=True)

    class Meta:
        model = WorkerSpecialty
        fields = ["id", "name", "level"]


class WorkerSpecialtyTargetSerializer(serializers.Serializer):
    specialty_id = serializers.IntegerField(min_value=1, required=False)
    id = serializers.IntegerField(min_value=1, required=False)

    def validate(self, attrs):
        identifier = (
            self.context.get("specialty_id")
            or attrs.pop("specialty_id", None) or attrs.pop("id", None)
        )
        if identifier is None:
            raise serializers.ValidationError({"specialty_id": "Selecciona una especialidad."})
        field = serializers.PrimaryKeyRelatedField(queryset=Specialty.objects.all())
        try:
            specialty = field.run_validation(identifier)
        except serializers.ValidationError as failure:
            raise serializers.ValidationError({"specialty_id": failure.detail}) from None
        attrs.pop("specialty_id", None)
        attrs.pop("id", None)
        attrs["specialty"] = specialty
        return attrs


class WorkerSpecialtyWriteSerializer(WorkerSpecialtyTargetSerializer):
    level = serializers.IntegerField(min_value=1, max_value=3, required=False, allow_null=True)
    increment = serializers.IntegerField(required=False, default=1)


class WorkerSerializer(serializers.ModelSerializer):
    specialties = WorkerSpecialtySerializer(many=True, required=False, source="worker_specialties")
    area_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        write_only=True,
    )
    areas = serializers.SerializerMethodField()

    class Meta:
        model = Worker
        fields = [
            "id",
            "first_names",
            "last_names",
            "email",
            "weekly_hours",
            "active",
            "specialties",
            "area_ids",
            "areas",
        ]
        read_only_fields = ["id", "areas"]

    def get_areas(self, obj):
        prefetched = getattr(obj, "_prefetched_objects_cache", {})
        memberships = prefetched.get("area_memberships")
        if memberships is not None:
            return [
                {"id": membership.area_id, "name": membership.area.name}
                for membership in sorted(memberships, key=lambda item: (item.area.name.casefold(), item.area_id))
            ]
        return list(
            Area.objects.filter(worker_memberships__worker=obj).order_by("name").values("id", "name")
        )

    def validate_area_ids(self, value):
        if len(value) != len(set(value)):
            raise serializers.ValidationError("Selecciona áreas sin duplicados.")
        active_ids = set(Area.objects.filter(active=True, pk__in=value).values_list("pk", flat=True))
        missing = [area_id for area_id in value if area_id not in active_ids]
        if missing:
            raise serializers.ValidationError("Hay áreas inexistentes o inactivas.")
        return value

    def _sync_areas(self, worker, area_ids):
        WorkerArea.objects.filter(worker=worker).delete()
        if area_ids:
            WorkerArea.objects.bulk_create(
                [WorkerArea(worker=worker, area_id=area_id) for area_id in area_ids],
                ignore_conflicts=True,
            )

    def create(self, validated_data):
        validated_data.setdefault("password", make_password(None))
        specialties_data = validated_data.pop("worker_specialties", [])
        area_ids = validated_data.pop("area_ids", None)
        with transaction.atomic():
            worker = Worker.objects.create(**validated_data)
            if area_ids is not None:
                self._sync_areas(worker, area_ids)
            replace_worker_specialties(worker, specialties_data)
        return worker

    def update(self, instance, validated_data):
        specialties_data = validated_data.pop("worker_specialties", None)
        area_ids = validated_data.pop("area_ids", None)
        with transaction.atomic():
            instance = Worker.objects.select_for_update().get(pk=instance.pk)
            if validated_data:
                for attr, value in validated_data.items():
                    setattr(instance, attr, value)
                instance.save(update_fields=list(validated_data.keys()))
            if area_ids is not None:
                self._sync_areas(instance, area_ids)
            if specialties_data is not None:
                replace_worker_specialties(instance, specialties_data)
        return instance

    def validate_specialties(self, values):
        identifiers = [item["specialty"].pk for item in values]
        if len(identifiers) != len(set(identifiers)):
            raise serializers.ValidationError("No repitas una especialidad.")
        return values

    def validate_email(self, value):
        return gmail_address(value)

from uuid import uuid4

from django.utils.text import slugify
from rest_framework import serializers

from .models import Area, Specialty


class AreaSerializer(serializers.ModelSerializer):
    code = serializers.CharField(max_length=30, required=False, allow_blank=True)

    class Meta:
        model = Area
        fields = ["id", "code", "name", "active"]
        read_only_fields = ["id"]

    def validate(self, attrs):
        code = (attrs.get("code") or "").strip()
        if not self.instance:
            attrs["code"] = code or self._generate_code(attrs.get("name", ""))
        elif code:
            attrs["code"] = code
        else:
            attrs.pop("code", None)
        return attrs

    def _generate_code(self, name):
        base = slugify(name).upper().replace("-", "")[:24] or "AREA"
        candidate = base[:30]
        while Area.objects.filter(code=candidate).exists():
            suffix = uuid4().hex[:4].upper()
            candidate = f"{base[:25]}-{suffix}"[:30]
        return candidate


class SpecialtySerializer(serializers.ModelSerializer):
    class Meta:
        model = Specialty
        fields = ["id", "name"]
        read_only_fields = ["id"]

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import models
from django.utils import timezone

from apps.organization.models import Area, Specialty

ROLES = ("ADMINISTRADOR", "TRABAJADOR")


class SegundoDateTimeField(models.DateTimeField):
    def db_type(self, connection):
        if connection.vendor == "mysql":
            return "datetime"
        return super().db_type(connection)

    def pre_save(self, model_instance, add):
        value = super().pre_save(model_instance, add)
        if value is not None:
            value = value.replace(microsecond=0)
            setattr(model_instance, self.attname, value)
        return value


class TrabajadorManager(BaseUserManager):
    def get_by_natural_key(self, username):
        return self.get(email=username)


class Worker(AbstractBaseUser):
    id = models.BigAutoField(primary_key=True)
    first_names = models.CharField(max_length=100, db_column="nombres")
    last_names = models.CharField(max_length=120, db_column="apellidos")
    email = models.EmailField(max_length=254, db_column="correo", null=True, blank=True, unique=True)
    password = models.CharField(max_length=255, db_column="password_hash")
    rol = models.CharField(
        max_length=24,
        db_column="rol",
        choices=[(role, role) for role in ROLES],
        default="TRABAJADOR",
    )
    weekly_hours = models.DecimalField(
        max_digits=5, decimal_places=2, db_column="horas_semanales", default=40
    )
    active = models.BooleanField(db_column="activo", default=True)
    created_at = SegundoDateTimeField(db_column="creado_en", auto_now_add=True)
    updated_at = SegundoDateTimeField(db_column="actualizado_en", auto_now=True)
    specialties = models.ManyToManyField(Specialty, through="WorkerSpecialty", related_name="workers")
    last_login = None

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []
    objects = TrabajadorManager()

    @property
    def global_role(self):
        return self.rol

    @property
    def is_active(self):
        return self.active

    @property
    def is_staff(self):
        return self.rol == "ADMINISTRADOR"

    @property
    def is_superuser(self):
        return False

    def has_perm(self, perm, obj=None):
        return False

    def has_module_perms(self, app_label):
        return False

    class Meta:
        db_table = "trabajador"
        managed = False

    def __str__(self):
        return f"{self.first_names} {self.last_names}".strip()


class WorkerArea(models.Model):
    pk = models.CompositePrimaryKey("worker_id", "area_id")
    worker = models.ForeignKey(
        Worker,
        on_delete=models.CASCADE,
        db_column="trabajador_id",
        db_constraint=False,
        related_name="area_memberships",
    )
    area = models.ForeignKey(
        Area,
        on_delete=models.DO_NOTHING,
        db_column="area_id",
        db_constraint=False,
        related_name="worker_memberships",
    )

    class Meta:
        db_table = "trabajador_area"


class WorkerSpecialty(models.Model):
    pk = models.CompositePrimaryKey("worker", "specialty")
    worker = models.ForeignKey(
        Worker, on_delete=models.CASCADE, db_column="trabajador_id", related_name="worker_specialties"
    )
    specialty = models.ForeignKey(
        Specialty, on_delete=models.CASCADE, db_column="especialidad_id", related_name="worker_specialties"
    )
    level = models.PositiveSmallIntegerField(db_column="nivel", default=1)

    class Meta:
        db_table = "trabajador_especialidad"
        managed = False

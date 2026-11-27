from django.contrib.auth.models import AbstractUser
from django.db import models


class Usuario(AbstractUser):
    class Rol(models.TextChoices):
        ADMIN = 'ADMIN', 'Administrador'
        COORDINADOR = 'COORDINADOR', 'Coordinador Académico'
        DOCENTE = 'DOCENTE', 'Docente'

    dni = models.CharField(max_length=8, unique=True, verbose_name='DNI')
    telefono = models.CharField(max_length=15, blank=True, null=True, verbose_name='Teléfono')
    rol = models.CharField(
        max_length=20,
        choices=Rol.choices,
        default=Rol.DOCENTE,
        verbose_name='Rol en el sistema'
    )

    class Meta:
        verbose_name = 'Usuario'
        verbose_name_plural = 'Usuarios'

    def __str__(self):
        return f"{self.get_full_name() or self.username} ({self.get_rol_display()})"
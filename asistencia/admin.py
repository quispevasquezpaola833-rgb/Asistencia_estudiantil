from django.contrib import admin
from .models import (
    SesionClase,
    RegistroAsistencia,
    SolicitudJustificacion,
    AlertaRiesgoAsistencia,
)


@admin.register(SesionClase)
class SesionClaseAdmin(admin.ModelAdmin):
    list_display = ('curso', 'periodo', 'fecha', 'hora_inicio', 'hora_fin', 'tema', 'registrado_por')
    list_filter = ('periodo', 'curso', 'fecha')
    search_fields = ('curso__nombre', 'tema')


@admin.register(RegistroAsistencia)
class RegistroAsistenciaAdmin(admin.ModelAdmin):
    list_display = ('estudiante', 'sesion', 'estado', 'hora_marcacion', 'observacion')
    list_filter = ('estado', 'sesion__curso', 'sesion__fecha')
    search_fields = ('estudiante__nombres', 'estudiante__apellidos', 'observacion')


@admin.register(SolicitudJustificacion)
class SolicitudJustificacionAdmin(admin.ModelAdmin):
    list_display = ('registro', 'estado', 'solicitado_por', 'revisado_por', 'creado_en')
    list_filter = ('estado', 'creado_en')
    search_fields = ('registro__estudiante__nombres', 'registro__estudiante__apellidos', 'motivo')


@admin.register(AlertaRiesgoAsistencia)
class AlertaRiesgoAsistenciaAdmin(admin.ModelAdmin):
    list_display = ('estudiante', 'curso', 'total_faltas', 'porcentaje_inasistencia', 'estado', 'actualizado_en')
    list_filter = ('estado', 'curso')
    search_fields = ('estudiante__nombres', 'estudiante__apellidos', 'curso__nombre')
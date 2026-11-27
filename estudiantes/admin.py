from django.contrib import admin
from .models import Estudiante, Matricula


@admin.register(Estudiante)
class EstudianteAdmin(admin.ModelAdmin):
    list_display = ('codigo_estudiante', 'dni', 'apellidos', 'nombres', 'programa', 'estado')
    list_filter = ('programa', 'estado')
    search_fields = ('codigo_estudiante', 'dni', 'apellidos', 'nombres', 'correo_institucional')


@admin.register(Matricula)
class MatriculaAdmin(admin.ModelAdmin):
    list_display = ('estudiante', 'curso', 'periodo', 'fecha_matricula', 'activo')
    list_filter = ('periodo', 'curso', 'activo')
    search_fields = ('estudiante__codigo_estudiante', 'estudiante__apellidos', 'curso__nombre')
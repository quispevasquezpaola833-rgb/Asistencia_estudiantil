from django.contrib import admin
from .models import ProgramaEstudio, PeriodoAcademico, Curso


@admin.register(ProgramaEstudio)
class ProgramaEstudioAdmin(admin.ModelAdmin):
    list_display = ('codigo', 'nombre', 'activo')
    list_filter = ('activo',)
    search_fields = ('codigo', 'nombre')


@admin.register(PeriodoAcademico)
class PeriodoAcademicoAdmin(admin.ModelAdmin):
    list_display = ('nombre', 'fecha_inicio', 'fecha_fin', 'activo')
    list_filter = ('activo',)


@admin.register(Curso)
class CursoAdmin(admin.ModelAdmin):
    list_display = ('codigo', 'nombre', 'programa', 'semestre', 'docente')
    list_filter = ('programa', 'semestre', 'docente')
    search_fields = ('codigo', 'nombre')
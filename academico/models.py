from django.db import models
from django.conf import settings


class ProgramaEstudio(models.Model):
    codigo = models.CharField(max_length=10, unique=True, verbose_name='Código')
    nombre = models.CharField(max_length=120, verbose_name='Programa de Estudio')
    activo = models.BooleanField(default=True, verbose_name='Activo')

    class Meta:
        verbose_name = 'Programa de Estudio'
        verbose_name_plural = 'Programas de Estudio'

    def __str__(self):
        return f"{self.codigo} - {self.nombre}"


class PeriodoAcademico(models.Model):
    nombre = models.CharField(max_length=20, unique=True, verbose_name='Periodo (ej. 2026-II)')
    fecha_inicio = models.DateField(verbose_name='Fecha de Inicio')
    fecha_fin = models.DateField(verbose_name='Fecha de Fin')
    activo = models.BooleanField(default=True, verbose_name='Periodo Actual')

    class Meta:
        verbose_name = 'Periodo Académico'
        verbose_name_plural = 'Periodos Académicos'

    def __str__(self):
        return self.nombre


class Curso(models.Model):
    SEMESTRES = [
        ('I', 'I Semestre'),
        ('II', 'II Semestre'),
        ('III', 'III Semestre'),
        ('IV', 'IV Semestre'),
        ('V', 'V Semestre'),
        ('VI', 'VI Semestre'),
    ]

    codigo = models.CharField(max_length=15, unique=True, verbose_name='Código de Curso')
    nombre = models.CharField(max_length=150, verbose_name='Unidad Didáctica / Curso')
    programa = models.ForeignKey(
        ProgramaEstudio,
        on_delete=models.CASCADE,
        related_name='cursos',
        verbose_name='Programa de Estudio'
    )
    semestre = models.CharField(max_length=5, choices=SEMESTRES, verbose_name='Semestre')
    seccion = models.CharField(max_length=10, default='A', verbose_name='Sección')
    docente = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        limit_choices_to={'rol': 'DOCENTE'},
        related_name='cursos_dictados',
        verbose_name='Docente Asignado'
    )

    class Meta:
        verbose_name = 'Curso'
        verbose_name_plural = 'Cursos'

    def __str__(self):
        return f"{self.nombre} ({self.programa.codigo} - {self.semestre} '{self.seccion}')"


class HorarioCurso(models.Model):
    """Horarios y ambientes por unidad didáctica (RF-AS06)."""
    DIAS_SEMANA = [
        (0, 'Lunes'),
        (1, 'Martes'),
        (2, 'Miércoles'),
        (3, 'Jueves'),
        (4, 'Viernes'),
        (5, 'Sábado'),
    ]

    curso = models.ForeignKey(
        Curso,
        on_delete=models.CASCADE,
        related_name='horarios',
        verbose_name='Unidad Didáctica / Curso'
    )
    dia_semana = models.IntegerField(choices=DIAS_SEMANA, verbose_name='Día de la Semana')
    hora_inicio = models.TimeField(verbose_name='Hora de Inicio')
    hora_fin = models.TimeField(verbose_name='Hora de Fin')
    ambiente = models.CharField(max_length=80, verbose_name='Ambiente / Aula / Laboratorio')

    class Meta:
        verbose_name = 'Horario de Curso'
        verbose_name_plural = 'Horarios de Cursos'
        ordering = ['curso', 'dia_semana', 'hora_inicio']
        unique_together = ('curso', 'dia_semana', 'hora_inicio')

    def __str__(self):
        return f"{self.curso.nombre} - {self.get_dia_semana_display()} ({self.hora_inicio:%H:%M}-{self.hora_fin:%H:%M}) [{self.ambiente}]"
from django.db import models
from academico.models import ProgramaEstudio, PeriodoAcademico, Curso


class Estudiante(models.Model):
    class Estado(models.TextChoices):
        ACTIVO = 'ACTIVO', 'Activo'
        RETIRADO = 'RETIRADO', 'Retirado'
        EGRESADO = 'EGRESADO', 'Egresado'

    codigo_estudiante = models.CharField(max_length=15, unique=True, verbose_name='Código de Estudiante')
    dni = models.CharField(max_length=8, unique=True, verbose_name='DNI')
    nombres = models.CharField(max_length=100, verbose_name='Nombres')
    apellidos = models.CharField(max_length=100, verbose_name='Apellidos')
    correo_institucional = models.EmailField(unique=True, verbose_name='Correo Institucional')
    telefono = models.CharField(max_length=15, blank=True, null=True, verbose_name='Teléfono')
    programa = models.ForeignKey(
        ProgramaEstudio,
        on_delete=models.PROTECT,
        related_name='estudiantes',
        verbose_name='Programa de Estudio'
    )
    estado = models.CharField(
        max_length=15,
        choices=Estado.choices,
        default=Estado.ACTIVO,
        verbose_name='Estado'
    )
    fecha_registro = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Estudiante'
        verbose_name_plural = 'Estudiantes'
        ordering = ['apellidos', 'nombres']

    def __str__(self):
        return f"{self.apellidos}, {self.nombres} ({self.codigo_estudiante})"


class Matricula(models.Model):
    estudiante = models.ForeignKey(
        Estudiante,
        on_delete=models.CASCADE,
        related_name='matriculas',
        verbose_name='Estudiante'
    )
    curso = models.ForeignKey(
        Curso,
        on_delete=models.CASCADE,
        related_name='matriculados',
        verbose_name='Curso'
    )
    periodo = models.ForeignKey(
        PeriodoAcademico,
        on_delete=models.CASCADE,
        related_name='matriculas',
        verbose_name='Periodo Académico'
    )
    fecha_matricula = models.DateField(auto_now_add=True, verbose_name='Fecha de Matrícula')
    activo = models.BooleanField(default=True, verbose_name='Matrícula Activa')

    class Meta:
        verbose_name = 'Matrícula'
        verbose_name_plural = 'Matrículas'
        unique_together = ('estudiante', 'curso', 'periodo')

    def __str__(self):
        return f"{self.estudiante.codigo_estudiante} -> {self.curso.nombre} ({self.periodo.nombre})"
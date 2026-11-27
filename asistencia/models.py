import uuid
from django.db import models
from django.conf import settings
from django.utils import timezone
from academico.models import Curso, PeriodoAcademico
from estudiantes.models import Estudiante


class ConfiguracionAsistencia(models.Model):
    """Parámetros configurables de tardanza y límites de riesgo (RF-AS13, RF-AS18)."""
    nombre = models.CharField(
        max_length=100,
        default='Reglamento Institucional',
        verbose_name='Nombre de Configuración'
    )
    minutos_tolerancia_tardanza = models.PositiveIntegerField(
        default=10,
        verbose_name='Minutos de Tolerancia / Tardanza'
    )
    porcentaje_alerta_riesgo = models.DecimalField(
        max_digits=5,
        decimal_places=1,
        default=20.0,
        verbose_name='% Límite de Inasistencia para Alerta'
    )
    porcentaje_critico_inasistencia = models.DecimalField(
        max_digits=5,
        decimal_places=1,
        default=30.0,
        verbose_name='% Límite Crítico de Inasistencia'
    )
    activo = models.BooleanField(default=True, verbose_name='Configuración Activa')
    actualizado_en = models.DateTimeField(auto_now=True, verbose_name='Última Actualización')

    class Meta:
        verbose_name = 'Configuración de Asistencia'
        verbose_name_plural = 'Configuraciones de Asistencia'
        ordering = ['-activo', '-actualizado_en']

    def __str__(self):
        return f"{self.nombre} (Tardanza: {self.minutos_tolerancia_tardanza} min | Riesgo: {self.porcentaje_alerta_riesgo}%)"


class SesionClase(models.Model):
    curso = models.ForeignKey(
        Curso,
        on_delete=models.CASCADE,
        related_name='sesiones',
        verbose_name='Curso'
    )
    periodo = models.ForeignKey(
        PeriodoAcademico,
        on_delete=models.CASCADE,
        related_name='sesiones',
        verbose_name='Periodo Académico'
    )
    fecha = models.DateField(verbose_name='Fecha de Clase')
    hora_inicio = models.TimeField(verbose_name='Hora de Inicio')
    hora_fin = models.TimeField(verbose_name='Hora de Fin')
    tema = models.CharField(max_length=200, verbose_name='Tema Tratado')
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        verbose_name='Registrado por'
    )
    # Soporte QR temporal por sesión (RF-AS11)
    qr_token = models.CharField(
        max_length=64,
        unique=True,
        blank=True,
        null=True,
        verbose_name='Token QR Temporal'
    )
    qr_expira_en = models.DateTimeField(
        blank=True,
        null=True,
        verbose_name='Expiración del Código QR'
    )
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Sesión de Clase'
        verbose_name_plural = 'Sesiones de Clase'
        ordering = ['-fecha', '-hora_inicio']
        unique_together = ('curso', 'fecha', 'hora_inicio')

    def generar_qr_temporal(self, minutos_vigencia=15):
        self.qr_token = uuid.uuid4().hex
        self.qr_expira_en = timezone.now() + timezone.timedelta(minutes=minutos_vigencia)
        self.save(update_fields=['qr_token', 'qr_expira_en'])
        return self.qr_token

    @property
    def qr_vigente(self):
        if not self.qr_token or not self.qr_expira_en:
            return False
        return timezone.now() <= self.qr_expira_en

    def __str__(self):
        return f"{self.curso.nombre} - {self.fecha} ({self.tema})"


class RegistroAsistencia(models.Model):
    class EstadoAsistencia(models.TextChoices):
        PRESENTE = 'P', 'Presente'
        TARDANZA = 'T', 'Tardanza'
        FALTA = 'F', 'Falta'
        JUSTIFICADO = 'J', 'Justificado'

    class MedioRegistro(models.TextChoices):
        MANUAL = 'MANUAL', 'Registro Manual'
        QR = 'QR', 'Código QR'

    sesion = models.ForeignKey(
        SesionClase,
        on_delete=models.CASCADE,
        related_name='registros',
        verbose_name='Sesión de Clase'
    )
    estudiante = models.ForeignKey(
        Estudiante,
        on_delete=models.CASCADE,
        related_name='asistencias',
        verbose_name='Estudiante'
    )
    estado = models.CharField(
        max_length=1,
        choices=EstadoAsistencia.choices,
        default=EstadoAsistencia.PRESENTE,
        verbose_name='Estado'
    )
    medio_registro = models.CharField(
        max_length=10,
        choices=MedioRegistro.choices,
        default=MedioRegistro.MANUAL,
        verbose_name='Medio de Registro'
    )
    validado_por_docente = models.BooleanField(
        default=True,
        verbose_name='Validado por Docente'
    )
    hora_marcacion = models.TimeField(blank=True, null=True, verbose_name='Hora de Marcación')
    observacion = models.CharField(max_length=255, blank=True, null=True, verbose_name='Observación / Justificación')

    class Meta:
        verbose_name = 'Registro de Asistencia'
        verbose_name_plural = 'Registros de Asistencia'
        unique_together = ('sesion', 'estudiante')

    def __str__(self):
        return f"{self.estudiante.apellidos} - {self.sesion.fecha}: {self.get_estado_display()}"


class SolicitudJustificacion(models.Model):
    class EstadoSolicitud(models.TextChoices):
        PENDIENTE = 'PENDIENTE', 'Pendiente'
        APROBADA = 'APROBADA', 'Aprobada'
        OBSERVADA = 'OBSERVADA', 'Observada'
        RECHAZADA = 'RECHAZADA', 'Rechazada'

    registro = models.OneToOneField(
        RegistroAsistencia,
        on_delete=models.CASCADE,
        related_name='solicitud_justificacion',
        verbose_name='Registro de Asistencia'
    )
    motivo = models.TextField(verbose_name='Motivo de la Justificación')
    evidencia = models.FileField(
        upload_to='justificaciones/%Y/%m/',
        blank=True,
        null=True,
        verbose_name='Archivo de Evidencia'
    )
    estado = models.CharField(
        max_length=15,
        choices=EstadoSolicitud.choices,
        default=EstadoSolicitud.PENDIENTE,
        verbose_name='Estado de Evaluación'
    )
    observacion_revision = models.TextField(
        blank=True,
        null=True,
        verbose_name='Observación de Revisión'
    )
    solicitado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='justificaciones_solicitadas',
        verbose_name='Solicitado por'
    )
    revisado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='justificaciones_revisadas',
        verbose_name='Revisado por'
    )
    creado_en = models.DateTimeField(auto_now_add=True, verbose_name='Fecha de Solicitud')
    revisado_en = models.DateTimeField(blank=True, null=True, verbose_name='Fecha de Evaluación')

    class Meta:
        verbose_name = 'Solicitud de Justificación'
        verbose_name_plural = 'Solicitudes de Justificación'
        ordering = ['-creado_en']

    def __str__(self):
        return f"Justificación {self.registro.estudiante} ({self.registro.sesion.fecha}) - {self.get_estado_display()}"


class AlertaRiesgoAsistencia(models.Model):
    class EstadoAlerta(models.TextChoices):
        ACTIVA = 'ACTIVA', 'Alerta Activa'
        DERIVADA = 'DERIVADA', 'Derivada a Tutor'
        SEGUIMIENTO = 'SEGUIMIENTO', 'En Seguimiento'
        RESUELTA = 'RESUELTA', 'Resuelta'

    estudiante = models.ForeignKey(
        Estudiante,
        on_delete=models.CASCADE,
        related_name='alertas_asistencia',
        verbose_name='Estudiante'
    )
    curso = models.ForeignKey(
        Curso,
        on_delete=models.CASCADE,
        related_name='alertas_asistencia',
        verbose_name='Curso'
    )
    total_faltas = models.PositiveIntegerField(default=0, verbose_name='Total de Faltas')
    porcentaje_inasistencia = models.DecimalField(
        max_digits=5,
        decimal_places=1,
        default=0.0,
        verbose_name='% Inasistencia'
    )
    estado = models.CharField(
        max_length=15,
        choices=EstadoAlerta.choices,
        default=EstadoAlerta.ACTIVA,
        verbose_name='Estado del Caso'
    )
    derivado_a = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='alertas_asistencia_derivadas',
        verbose_name='Tutor Derivado'
    )
    derivado_en = models.DateTimeField(
        blank=True,
        null=True,
        verbose_name='Fecha de Derivación'
    )
    acciones_seguimiento = models.TextField(
        blank=True,
        null=True,
        verbose_name='Acciones y Derivación / Seguimiento'
    )
    actualizado_en = models.DateTimeField(auto_now=True, verbose_name='Última Actualización')

    class Meta:
        verbose_name = 'Alerta de Riesgo de Asistencia'
        verbose_name_plural = 'Alertas de Riesgo de Asistencia'
        ordering = ['-actualizado_en']
        unique_together = ('estudiante', 'curso')

    def __str__(self):
        return f"Riesgo: {self.estudiante} - {self.curso} ({self.porcentaje_inasistencia}%)"
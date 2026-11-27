from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from academico.models import Curso, PeriodoAcademico
from estudiantes.models import Estudiante, Matricula
from .models import (
    AlertaRiesgoAsistencia,
    RegistroAsistencia,
    SesionClase,
    SolicitudJustificacion,
)


def _recalcular_alertas_curso(curso):
    total_sesiones = SesionClase.objects.filter(curso=curso).count()
    if total_sesiones == 0:
        return

    matriculas = Matricula.objects.filter(curso=curso, activo=True).select_related('estudiante')
    for mat in matriculas:
        estudiante = mat.estudiante
        faltas = RegistroAsistencia.objects.filter(
            sesion__curso=curso,
            estudiante=estudiante,
            estado=RegistroAsistencia.EstadoAsistencia.FALTA,
        ).count()
        porcentaje = round((faltas / total_sesiones) * 100, 1)

        alerta, _ = AlertaRiesgoAsistencia.objects.get_or_create(
            estudiante=estudiante,
            curso=curso,
        )
        alerta.total_faltas = faltas
        alerta.porcentaje_inasistencia = porcentaje
        alerta.save()


@login_required
def dashboard_asistencia(request):
    total_estudiantes = Estudiante.objects.filter(estado=Estudiante.Estado.ACTIVO).count()
    total_cursos = Curso.objects.count()
    total_sesiones = SesionClase.objects.count()
    justificaciones_pendientes = SolicitudJustificacion.objects.filter(
        estado=SolicitudJustificacion.EstadoSolicitud.PENDIENTE
    ).count()
    alertas_activas = AlertaRiesgoAsistencia.objects.exclude(
        estado=AlertaRiesgoAsistencia.EstadoAlerta.RESUELTA
    ).count()

    cursos = Curso.objects.select_related('programa', 'docente').all().order_by('nombre')
    resumen_cursos = []

    for curso in cursos:
        registros = RegistroAsistencia.objects.filter(sesion__curso=curso)
        total_reg = registros.count()
        presentes = registros.filter(estado=RegistroAsistencia.EstadoAsistencia.PRESENTE).count()
        tardanzas = registros.filter(estado=RegistroAsistencia.EstadoAsistencia.TARDANZA).count()
        faltas = registros.filter(estado=RegistroAsistencia.EstadoAsistencia.FALTA).count()
        justificados = registros.filter(estado=RegistroAsistencia.EstadoAsistencia.JUSTIFICADO).count()

        if total_reg > 0:
            porcentaje = round(((presentes + justificados) / total_reg) * 100, 1)
        else:
            porcentaje = 0.0

        resumen_cursos.append({
            'curso': curso,
            'porcentaje': porcentaje,
            'presentes': presentes,
            'tardanzas': tardanzas,
            'faltas': faltas,
            'justificados': justificados,
        })

    context = {
        'total_estudiantes': total_estudiantes,
        'total_cursos': total_cursos,
        'total_sesiones': total_sesiones,
        'justificaciones_pendientes': justificaciones_pendientes,
        'alertas_activas': alertas_activas,
        'resumen_cursos': resumen_cursos,
    }
    return render(request, 'asistencia/dashboard.html', context)


@login_required
def tomar_asistencia(request, curso_id):
    curso = get_object_or_404(Curso, id=curso_id)
    fecha_hoy = timezone.localdate()
    periodo_activo = (
        PeriodoAcademico.objects.filter(activo=True).first()
        or PeriodoAcademico.objects.order_by('-fecha_inicio').first()
    )
    matriculas = (
        Matricula.objects.filter(curso=curso, activo=True)
        .select_related('estudiante', 'periodo')
        .order_by('estudiante__apellidos', 'estudiante__nombres')
    )

    if not periodo_activo and matriculas.exists():
        periodo_activo = matriculas.first().periodo

    sesion = SesionClase.objects.filter(curso=curso, fecha=fecha_hoy).first()

    if request.method == 'POST':
        if not periodo_activo:
            context = {
                'curso': curso,
                'fecha_hoy': fecha_hoy,
                'sesion': None,
                'lista_estudiantes': [],
            }
            return render(request, 'asistencia/tomar_asistencia.html', context)

        if not sesion:
            sesion = SesionClase.objects.create(
                curso=curso,
                periodo=periodo_activo,
                fecha=fecha_hoy,
                hora_inicio='08:00',
                hora_fin='09:30',
                tema='Sesión de clase',
                registrado_por=request.user,
            )
        else:
            sesion.periodo = periodo_activo or sesion.periodo
            sesion.registrado_por = request.user
            sesion.save()

        estados_validos = {choice[0] for choice in RegistroAsistencia.EstadoAsistencia.choices}
        for mat in matriculas:
            estado_elegido = request.POST.get(
                f'estado_{mat.estudiante.id}',
                RegistroAsistencia.EstadoAsistencia.PRESENTE,
            )
            if estado_elegido not in estados_validos:
                estado_elegido = RegistroAsistencia.EstadoAsistencia.PRESENTE
            observacion = (request.POST.get(f'obs_{mat.estudiante.id}') or '').strip()

            RegistroAsistencia.objects.update_or_create(
                sesion=sesion,
                estudiante=mat.estudiante,
                defaults={
                    'estado': estado_elegido,
                    'hora_marcacion': timezone.localtime().time(),
                    'observacion': observacion or None,
                },
            )

        _recalcular_alertas_curso(curso)
        return redirect('dashboard_asistencia')

    registros_previos = {}
    if sesion:
        for reg in RegistroAsistencia.objects.filter(sesion=sesion):
            registros_previos[reg.estudiante_id] = reg

    lista_estudiantes = []
    for mat in matriculas:
        est = mat.estudiante
        reg_prev = registros_previos.get(est.id)
        lista_estudiantes.append({
            'estudiante': est,
            'estado_actual': reg_prev.estado if reg_prev else RegistroAsistencia.EstadoAsistencia.PRESENTE,
            'observacion_actual': reg_prev.observacion if (reg_prev and reg_prev.observacion) else '',
        })

    sesion_activa = sesion or (object() if periodo_activo else None)

    context = {
        'curso': curso,
        'fecha_hoy': fecha_hoy,
        'sesion': sesion_activa,
        'lista_estudiantes': lista_estudiantes,
    }
    return render(request, 'asistencia/tomar_asistencia.html', context)


@login_required
def gestionar_justificaciones(request):
    if request.method == 'POST':
        accion = request.POST.get('accion')

        if accion == 'crear':
            registro_id = request.POST.get('registro_id')
            motivo = (request.POST.get('motivo') or '').strip()
            evidencia = request.FILES.get('evidencia')

            if registro_id and motivo:
                registro = get_object_or_404(RegistroAsistencia, id=registro_id)
                SolicitudJustificacion.objects.update_or_create(
                    registro=registro,
                    defaults={
                        'motivo': motivo,
                        'evidencia': evidencia if evidencia else None,
                        'estado': SolicitudJustificacion.EstadoSolicitud.PENDIENTE,
                        'solicitado_por': request.user,
                    },
                )

        elif accion == 'evaluar':
            solicitud_id = request.POST.get('solicitud_id')
            nuevo_estado = request.POST.get('estado')
            observacion_revision = (request.POST.get('observacion_revision') or '').strip()
            solicitud = get_object_or_404(SolicitudJustificacion, id=solicitud_id)

            estados_eval = {choice[0] for choice in SolicitudJustificacion.EstadoSolicitud.choices}
            if nuevo_estado in estados_eval:
                solicitud.estado = nuevo_estado
                solicitud.observacion_revision = observacion_revision or None
                solicitud.revisado_por = request.user
                solicitud.revisado_en = timezone.now()
                solicitud.save()

                if nuevo_estado == SolicitudJustificacion.EstadoSolicitud.APROBADA:
                    solicitud.registro.estado = RegistroAsistencia.EstadoAsistencia.JUSTIFICADO
                    solicitud.registro.save()
                    _recalcular_alertas_curso(solicitud.registro.sesion.curso)

        return redirect('gestionar_justificaciones')

    solicitudes = SolicitudJustificacion.objects.select_related(
        'registro__estudiante',
        'registro__sesion__curso',
        'solicitado_por',
        'revisado_por',
    ).all()
    registros_faltas = (
        RegistroAsistencia.objects.select_related('estudiante', 'sesion__curso')
        .filter(
            estado__in=[
                RegistroAsistencia.EstadoAsistencia.FALTA,
                RegistroAsistencia.EstadoAsistencia.TARDANZA,
            ]
        )
        .order_by('-sesion__fecha')
    )

    context = {
        'solicitudes': solicitudes,
        'registros_faltas': registros_faltas,
        'estados_solicitud': SolicitudJustificacion.EstadoSolicitud.choices,
    }
    return render(request, 'asistencia/justificaciones.html', context)


@login_required
def gestionar_alertas(request):
    if request.method == 'POST':
        alerta_id = request.POST.get('alerta_id')
        nuevo_estado = request.POST.get('estado')
        acciones = (request.POST.get('acciones_seguimiento') or '').strip()
        alerta = get_object_or_404(AlertaRiesgoAsistencia, id=alerta_id)

        estados_alerta = {choice[0] for choice in AlertaRiesgoAsistencia.EstadoAlerta.choices}
        if nuevo_estado in estados_alerta:
            alerta.estado = nuevo_estado
        alerta.acciones_seguimiento = acciones or None
        alerta.save()
        return redirect('gestionar_alertas')

    alertas = AlertaRiesgoAsistencia.objects.select_related(
        'estudiante', 'curso__programa', 'curso__docente'
    ).all()
    context = {
        'alertas': alertas,
        'estados_alerta': AlertaRiesgoAsistencia.EstadoAlerta.choices,
    }
    return render(request, 'asistencia/alertas.html', context)


@login_required
def consulta_personal(request):
    estudiantes = Estudiante.objects.filter(estado=Estudiante.Estado.ACTIVO).order_by('apellidos', 'nombres')
    estudiante_id = request.GET.get('estudiante')
    curso_id = request.GET.get('curso')
    periodo_id = request.GET.get('periodo')

    estudiante_seleccionado = None
    registros = RegistroAsistencia.objects.none()
    resumen_cursos = []

    if estudiante_id:
        estudiante_seleccionado = get_object_or_404(Estudiante, id=estudiante_id)
        registros = (
            RegistroAsistencia.objects.select_related('sesion__curso', 'sesion__periodo')
            .filter(estudiante=estudiante_seleccionado)
            .order_by('-sesion__fecha', '-sesion__hora_inicio')
        )

        if curso_id:
            registros = registros.filter(sesion__curso_id=curso_id)
        if periodo_id:
            registros = registros.filter(sesion__periodo_id=periodo_id)

        cursos_qs = (
            registros.values(
                'sesion__curso__id',
                'sesion__curso__codigo',
                'sesion__curso__nombre',
                'sesion__periodo__nombre',
            )
            .annotate(
                total_sesiones=Count('id'),
                presentes=Count('id', filter=Q(estado=RegistroAsistencia.EstadoAsistencia.PRESENTE)),
                tardanzas=Count('id', filter=Q(estado=RegistroAsistencia.EstadoAsistencia.TARDANZA)),
                faltas=Count('id', filter=Q(estado=RegistroAsistencia.EstadoAsistencia.FALTA)),
                justificados=Count('id', filter=Q(estado=RegistroAsistencia.EstadoAsistencia.JUSTIFICADO)),
            )
            .order_by('sesion__curso__nombre')
        )

        for item in cursos_qs:
            total = item['total_sesiones'] or 1
            asistencias_efectivas = item['presentes'] + item['justificados']
            pct_asistencia = round((asistencias_efectivas / total) * 100, 1)
            pct_inasistencia = round((item['faltas'] / total) * 100, 1)
            resumen_cursos.append({
                'curso_id': item['sesion__curso__id'],
                'codigo': item['sesion__curso__codigo'],
                'curso': item['sesion__curso__nombre'],
                'periodo': item['sesion__periodo__nombre'],
                'total_sesiones': item['total_sesiones'],
                'presentes': item['presentes'],
                'tardanzas': item['tardanzas'],
                'faltas': item['faltas'],
                'justificados': item['justificados'],
                'pct_asistencia': pct_asistencia,
                'pct_inasistencia': pct_inasistencia,
            })

    context = {
        'estudiantes': estudiantes,
        'cursos': Curso.objects.all().order_by('nombre'),
        'periodos': PeriodoAcademico.objects.all().order_by('-fecha_inicio'),
        'estudiante_seleccionado': estudiante_seleccionado,
        'estudiante_id': str(estudiante_id) if estudiante_id else '',
        'curso_id': str(curso_id) if curso_id else '',
        'periodo_id': str(periodo_id) if periodo_id else '',
        'registros': registros,
        'resumen_cursos': resumen_cursos,
    }
    return render(request, 'asistencia/consulta_personal.html', context)


@login_required
def consolidado_asistencia(request):
    curso_id = request.GET.get('curso')
    periodo_id = request.GET.get('periodo')
    docente_id = request.GET.get('docente')

    registros = RegistroAsistencia.objects.select_related(
        'estudiante',
        'sesion__curso__docente',
        'sesion__curso__programa',
        'sesion__periodo',
    )

    if curso_id:
        registros = registros.filter(sesion__curso_id=curso_id)
    if periodo_id:
        registros = registros.filter(sesion__periodo_id=periodo_id)
    if docente_id:
        registros = registros.filter(sesion__curso__docente_id=docente_id)

    consolidado_qs = (
        registros.values(
            'estudiante__id',
            'estudiante__codigo_estudiante',
            'estudiante__apellidos',
            'estudiante__nombres',
            'sesion__curso__id',
            'sesion__curso__nombre',
            'sesion__curso__docente__first_name',
            'sesion__curso__docente__last_name',
            'sesion__curso__docente__username',
            'sesion__periodo__nombre',
        )
        .annotate(
            total_sesiones=Count('id'),
            presentes=Count('id', filter=Q(estado=RegistroAsistencia.EstadoAsistencia.PRESENTE)),
            tardanzas=Count('id', filter=Q(estado=RegistroAsistencia.EstadoAsistencia.TARDANZA)),
            faltas=Count('id', filter=Q(estado=RegistroAsistencia.EstadoAsistencia.FALTA)),
            justificados=Count('id', filter=Q(estado=RegistroAsistencia.EstadoAsistencia.JUSTIFICADO)),
        )
        .order_by('sesion__curso__nombre', 'estudiante__apellidos', 'estudiante__nombres')
    )

    filas_consolidado = []
    for fila in consolidado_qs:
        total = fila['total_sesiones'] or 1
        asistencias_efectivas = fila['presentes'] + fila['justificados']
        pct_asistencia = round((asistencias_efectivas / total) * 100, 1)
        pct_inasistencia = round((fila['faltas'] / total) * 100, 1)

        nombre_completo_docente = (
            f"{fila['sesion__curso__docente__first_name'] or ''} {fila['sesion__curso__docente__last_name'] or ''}"
        ).strip()
        docente_display = nombre_completo_docente or fila['sesion__curso__docente__username'] or 'Sin asignar'

        filas_consolidado.append({
            'codigo': fila['estudiante__codigo_estudiante'],
            'estudiante': f"{fila['estudiante__apellidos']}, {fila['estudiante__nombres']}",
            'curso': fila['sesion__curso__nombre'],
            'docente': docente_display,
            'periodo': fila['sesion__periodo__nombre'],
            'total_sesiones': fila['total_sesiones'],
            'presentes': fila['presentes'],
            'tardanzas': fila['tardanzas'],
            'faltas': fila['faltas'],
            'justificados': fila['justificados'],
            'pct_asistencia': pct_asistencia,
            'pct_inasistencia': pct_inasistencia,
        })

    User = get_user_model()
    docentes = User.objects.filter(cursos_dictados__isnull=False).distinct().order_by('last_name', 'first_name', 'username')

    context = {
        'cursos': Curso.objects.all().order_by('nombre'),
        'periodos': PeriodoAcademico.objects.all().order_by('-fecha_inicio'),
        'docentes': docentes,
        'curso_id': str(curso_id) if curso_id else '',
        'periodo_id': str(periodo_id) if periodo_id else '',
        'docente_id': str(docente_id) if docente_id else '',
        'filas_consolidado': filas_consolidado,
    }
    return render(request, 'asistencia/consolidado.html', context)
from datetime import datetime, timedelta
from io import BytesIO
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from openpyxl import Workbook
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from academico.models import Curso, PeriodoAcademico
from estudiantes.models import Estudiante, Matricula
from .models import (
    AlertaRiesgoAsistencia,
    ConfiguracionAsistencia,
    RegistroAsistencia,
    SesionClase,
    SolicitudJustificacion,
)


def _es_admin(user):
    return bool(
        user.is_authenticated
        and (user.is_superuser or getattr(user, 'rol', None) == 'ADMIN')
    )


def _es_coordinador(user):
    return bool(
        user.is_authenticated
        and (_es_admin(user) or getattr(user, 'rol', None) == 'COORDINADOR')
    )


def _es_docente(user):
    return bool(
        user.is_authenticated
        and (
            _es_admin(user)
            or _es_coordinador(user)
            or getattr(user, 'rol', None) == 'DOCENTE'
        )
    )


def _requiere_rol_docente_o_superior(user):
    if not _es_docente(user):
        raise PermissionDenied('No tienes permisos de docente o coordinación para esta acción.')


def _requiere_rol_coordinador_o_admin(user):
    if not _es_coordinador(user):
        raise PermissionDenied('Solo Coordinador Académico o Administrador pueden realizar esta acción.')


def _obtener_configuracion_activa():
    return ConfiguracionAsistencia.objects.filter(activo=True).first()


def _calcular_estado_por_hora(hora_marcacion, hora_inicio_sesion, minutos_tolerancia):
    if not hora_marcacion or not hora_inicio_sesion:
        return RegistroAsistencia.EstadoAsistencia.PRESENTE
    fecha_ref = timezone.localdate()
    dt_inicio = datetime.combine(fecha_ref, hora_inicio_sesion)
    dt_limite = dt_inicio + timedelta(minutes=minutos_tolerancia)
    dt_marca = datetime.combine(fecha_ref, hora_marcacion)
    if dt_marca > dt_limite:
        return RegistroAsistencia.EstadoAsistencia.TARDANZA
    return RegistroAsistencia.EstadoAsistencia.PRESENTE


def _recalcular_alertas_curso(curso):
    total_sesiones = SesionClase.objects.filter(curso=curso).count()
    if total_sesiones == 0:
        return

    config = _obtener_configuracion_activa()
    umbral_alerta = float(config.porcentaje_alerta_riesgo) if config else 20.0

    matriculas = Matricula.objects.filter(curso=curso, activo=True).select_related('estudiante')
    for mat in matriculas:
        estudiante = mat.estudiante
        faltas = RegistroAsistencia.objects.filter(
            sesion__curso=curso,
            estudiante=estudiante,
            estado=RegistroAsistencia.EstadoAsistencia.FALTA,
        ).count()
        porcentaje = round((faltas / total_sesiones) * 100, 1)

        if porcentaje >= umbral_alerta or faltas > 0:
            alerta, creada = AlertaRiesgoAsistencia.objects.get_or_create(
                estudiante=estudiante,
                curso=curso,
                defaults={
                    'total_faltas': faltas,
                    'porcentaje_inasistencia': porcentaje,
                    'estado': AlertaRiesgoAsistencia.EstadoAlerta.ACTIVA,
                },
            )
            if not creada:
                alerta.total_faltas = faltas
                alerta.porcentaje_inasistencia = porcentaje
                if porcentaje >= umbral_alerta and alerta.estado == AlertaRiesgoAsistencia.EstadoAlerta.RESUELTA:
                    alerta.estado = AlertaRiesgoAsistencia.EstadoAlerta.ACTIVA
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

    config = _obtener_configuracion_activa()

    context = {
        'total_estudiantes': total_estudiantes,
        'total_cursos': total_cursos,
        'total_sesiones': total_sesiones,
        'justificaciones_pendientes': justificaciones_pendientes,
        'alertas_activas': alertas_activas,
        'resumen_cursos': resumen_cursos,
        'config_asistencia': config,
        'es_admin': _es_admin(request.user),
        'es_coordinador': _es_coordinador(request.user),
        'es_docente': _es_docente(request.user),
    }
    return render(request, 'asistencia/dashboard.html', context)


@login_required
def tomar_asistencia(request, curso_id):
    _requiere_rol_docente_o_superior(request.user)
    curso = get_object_or_404(Curso, id=curso_id)

    if (
        not _es_coordinador(request.user)
        and getattr(curso, 'docente_id', None)
        and curso.docente_id != request.user.id
    ):
        raise PermissionDenied('Este curso no está asignado a tu cuenta docente.')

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
    config = _obtener_configuracion_activa()
    minutos_tolerancia = config.minutos_tolerancia_tardanza if config else 10

    if request.method == 'POST':
        if not periodo_activo:
            context = {
                'curso': curso,
                'fecha_hoy': fecha_hoy,
                'sesion': None,
                'lista_estudiantes': [],
                'minutos_tolerancia': minutos_tolerancia,
            }
            return render(request, 'asistencia/tomar_asistencia.html', context)

        tema_post = (request.POST.get('tema') or '').strip()
        hora_inicio_post = (request.POST.get('hora_inicio') or '').strip()
        hora_fin_post = (request.POST.get('hora_fin') or '').strip()

        if not sesion:
            sesion, _ = SesionClase.objects.get_or_create(
                curso=curso,
                fecha=fecha_hoy,
                hora_inicio=hora_inicio_post or '08:00',
                defaults={
                    'periodo': periodo_activo,
                    'hora_fin': hora_fin_post or '09:30',
                    'tema': tema_post or 'Sesión de clase',
                    'registrado_por': request.user,
                },
            )
        else:
            sesion.periodo = periodo_activo or sesion.periodo
            if tema_post:
                sesion.tema = tema_post
            if hora_inicio_post:
                sesion.hora_inicio = hora_inicio_post
            if hora_fin_post:
                sesion.hora_fin = hora_fin_post
            sesion.registrado_por = request.user
            sesion.save()

        estados_validos = {choice[0] for choice in RegistroAsistencia.EstadoAsistencia.choices}
        calcular_auto = request.POST.get('calcular_tardanza_auto') == '1'
        hora_actual = timezone.localtime().time()

        for mat in matriculas:
            estado_elegido = request.POST.get(
                f'estado_{mat.estudiante.id}',
                RegistroAsistencia.EstadoAsistencia.PRESENTE,
            )
            if calcular_auto and estado_elegido == RegistroAsistencia.EstadoAsistencia.PRESENTE:
                estado_elegido = _calcular_estado_por_hora(
                    hora_actual, sesion.hora_inicio, minutos_tolerancia
                )
            if estado_elegido not in estados_validos:
                estado_elegido = RegistroAsistencia.EstadoAsistencia.PRESENTE

            observacion = (request.POST.get(f'obs_{mat.estudiante.id}') or '').strip()

            RegistroAsistencia.objects.update_or_create(
                sesion=sesion,
                estudiante=mat.estudiante,
                defaults={
                    'estado': estado_elegido,
                    'medio_registro': RegistroAsistencia.MedioRegistro.MANUAL,
                    'validado_por_docente': True,
                    'hora_marcacion': hora_actual,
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
        'minutos_tolerancia': minutos_tolerancia,
    }
    return render(request, 'asistencia/tomar_asistencia.html', context)


@login_required
def generar_qr_sesion(request, sesion_id):
    _requiere_rol_docente_o_superior(request.user)
    sesion = get_object_or_404(SesionClase, id=sesion_id)
    if (
        not _es_coordinador(request.user)
        and getattr(sesion.curso, 'docente_id', None)
        and sesion.curso.docente_id != request.user.id
    ):
        raise PermissionDenied('Este curso no está asignado a tu cuenta docente.')

    minutos = int(request.POST.get('minutos_vigencia') or 15)
    token = sesion.generar_qr_temporal(minutos_vigencia=minutos)
    return JsonResponse({
        'sesion_id': sesion.id,
        'qr_token': token,
        'qr_vigente': sesion.qr_vigente,
        'expira_en': sesion.qr_expira_en.isoformat() if sesion.qr_expira_en else None,
    })


@login_required
def marcar_asistencia_qr(request):
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'Método no permitido'}, status=405)

    token = (request.POST.get('qr_token') or '').strip()
    estudiante_id = request.POST.get('estudiante_id')
    if not token or not estudiante_id:
        return JsonResponse({'ok': False, 'error': 'Datos incompletos'}, status=400)

    sesion = get_object_or_404(SesionClase, qr_token=token)
    if not sesion.qr_vigente:
        return JsonResponse({'ok': False, 'error': 'El código QR ha expirado'}, status=400)

    estudiante = get_object_or_404(Estudiante, id=estudiante_id)
    matricula_valida = Matricula.objects.filter(
        estudiante=estudiante,
        curso=sesion.curso,
        periodo=sesion.periodo,
        activo=True,
    ).exists()
    if not matricula_valida:
        return JsonResponse({'ok': False, 'error': 'Estudiante no matriculado en la sesión'}, status=400)

    config = _obtener_configuracion_activa()
    minutos_tolerancia = config.minutos_tolerancia_tardanza if config else 10
    hora_actual = timezone.localtime().time()
    estado_calc = _calcular_estado_por_hora(hora_actual, sesion.hora_inicio, minutos_tolerancia)

    registro, creado = RegistroAsistencia.objects.get_or_create(
        sesion=sesion,
        estudiante=estudiante,
        defaults={
            'estado': estado_calc,
            'medio_registro': RegistroAsistencia.MedioRegistro.QR,
            'validado_por_docente': True,
            'hora_marcacion': hora_actual,
            'observacion': 'Marcación mediante código QR temporal',
        },
    )
    if not creado:
        return JsonResponse({'ok': False, 'error': 'Asistencia ya registrada para esta sesión'}, status=409)

    _recalcular_alertas_curso(sesion.curso)
    return JsonResponse({
        'ok': True,
        'registro_id': registro.id,
        'estado': registro.get_estado_display(),
        'hora_marcacion': hora_actual.strftime('%H:%M:%S'),
    })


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
                existente = SolicitudJustificacion.objects.filter(registro=registro).first()
                evidencia_final = evidencia if evidencia else (existente.evidencia if existente else None)

                SolicitudJustificacion.objects.update_or_create(
                    registro=registro,
                    defaults={
                        'motivo': motivo,
                        'evidencia': evidencia_final,
                        'estado': SolicitudJustificacion.EstadoSolicitud.PENDIENTE,
                        'solicitado_por': request.user,
                    },
                )

        elif accion == 'evaluar':
            _requiere_rol_coordinador_o_admin(request.user)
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

                registro = solicitud.registro
                if nuevo_estado == SolicitudJustificacion.EstadoSolicitud.APROBADA:
                    registro.estado = RegistroAsistencia.EstadoAsistencia.JUSTIFICADO
                elif registro.estado == RegistroAsistencia.EstadoAsistencia.JUSTIFICADO:
                    registro.estado = RegistroAsistencia.EstadoAsistencia.FALTA
                registro.save()
                _recalcular_alertas_curso(registro.sesion.curso)

        return redirect('gestionar_justificaciones')

    solicitudes = SolicitudJustificacion.objects.select_related(
        'registro__estudiante',
        'registro__sesion__curso',
        'solicitado_por',
        'revisado_por',
    ).all()
    registros_elegibles = (
        RegistroAsistencia.objects.select_related('estudiante', 'sesion__curso')
        .filter(
            estado__in=[
                RegistroAsistencia.EstadoAsistencia.FALTA,
                RegistroAsistencia.EstadoAsistencia.TARDANZA,
                RegistroAsistencia.EstadoAsistencia.JUSTIFICADO,
            ]
        )
        .order_by('-sesion__fecha')
    )

    context = {
        'solicitudes': solicitudes,
        'registros_elegibles': registros_elegibles,
        'registros_faltas': registros_elegibles,
        'estados_solicitud': SolicitudJustificacion.EstadoSolicitud.choices,
        'puede_evaluar': _es_coordinador(request.user),
    }
    return render(request, 'asistencia/justificaciones.html', context)


@login_required
def gestionar_alertas(request):
    User = get_user_model()

    if request.method == 'POST':
        _requiere_rol_coordinador_o_admin(request.user)
        accion = request.POST.get('accion')

        if accion == 'recalcular':
            for curso in Curso.objects.all():
                _recalcular_alertas_curso(curso)
            return redirect('gestionar_alertas')

        alerta_id = request.POST.get('alerta_id')
        if alerta_id:
            nuevo_estado = request.POST.get('estado')
            acciones = (request.POST.get('acciones_seguimiento') or '').strip()
            tutor_id = request.POST.get('derivado_a')
            alerta = get_object_or_404(AlertaRiesgoAsistencia, id=alerta_id)

            estados_alerta = {choice[0] for choice in AlertaRiesgoAsistencia.EstadoAlerta.choices}
            if nuevo_estado in estados_alerta:
                alerta.estado = nuevo_estado
                if nuevo_estado == AlertaRiesgoAsistencia.EstadoAlerta.DERIVADA and not alerta.derivado_en:
                    alerta.derivado_en = timezone.now()

            if tutor_id:
                alerta.derivado_a = User.objects.filter(id=tutor_id).first()
                if not alerta.derivado_en:
                    alerta.derivado_en = timezone.now()

            alerta.acciones_seguimiento = acciones or None
            alerta.save()
        return redirect('gestionar_alertas')

    for curso in Curso.objects.all():
        _recalcular_alertas_curso(curso)

    alertas = AlertaRiesgoAsistencia.objects.select_related(
        'estudiante', 'curso__programa', 'curso__docente', 'derivado_a'
    ).order_by('-porcentaje_inasistencia', '-total_faltas', 'estudiante__apellidos')

    tutores = (
        User.objects.filter(is_active=True)
        .filter(Q(rol__in=['COORDINADOR', 'ADMIN']) | Q(is_superuser=True))
        .distinct()
        .order_by('last_name', 'first_name', 'username')
    )

    context = {
        'alertas': alertas,
        'tutores': tutores,
        'estados_alerta': AlertaRiesgoAsistencia.EstadoAlerta.choices,
        'puede_gestionar_alertas': _es_coordinador(request.user),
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


def _obtener_filas_consolidado_filtradas(request):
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

    filas = []
    for fila in consolidado_qs:
        total = fila['total_sesiones'] or 1
        asistencias_efectivas = fila['presentes'] + fila['justificados']
        pct_asistencia = round((asistencias_efectivas / total) * 100, 1)
        pct_inasistencia = round((fila['faltas'] / total) * 100, 1)

        nombre_completo_docente = (
            f"{fila['sesion__curso__docente__first_name'] or ''} {fila['sesion__curso__docente__last_name'] or ''}"
        ).strip()
        docente_display = nombre_completo_docente or fila['sesion__curso__docente__username'] or 'Sin asignar'

        filas.append({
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
    return filas


@login_required
def consolidado_asistencia(request):
    curso_id = request.GET.get('curso')
    periodo_id = request.GET.get('periodo')
    docente_id = request.GET.get('docente')
    filas_consolidado = _obtener_filas_consolidado_filtradas(request)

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


@login_required
def exportar_consolidado_excel(request):
    filas = _obtener_filas_consolidado_filtradas(request)

    wb = Workbook()
    ws = wb.active
    ws.title = 'Consolidado Asistencia'

    encabezados = [
        'Código',
        'Estudiante',
        'Curso / Unidad Didáctica',
        'Docente',
        'Periodo',
        'Total Sesiones',
        'Presentes',
        'Tardanzas',
        'Faltas',
        'Justificados',
        '% Asistencia',
        '% Inasistencia',
    ]
    ws.append(encabezados)

    for fila in filas:
        ws.append([
            fila['codigo'],
            fila['estudiante'],
            fila['curso'],
            fila['docente'],
            fila['periodo'],
            fila['total_sesiones'],
            fila['presentes'],
            fila['tardanzas'],
            fila['faltas'],
            fila['justificados'],
            fila['pct_asistencia'],
            fila['pct_inasistencia'],
        ])

    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    response = HttpResponse(
        buffer.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="consolidado_asistencia_asistec360.xlsx"'
    return response


@login_required
def exportar_consolidado_pdf(request):
    filas = _obtener_filas_consolidado_filtradas(request)

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), topMargin=24, bottomMargin=24, leftMargin=24, rightMargin=24)
    styles = getSampleStyleSheet()
    elementos = [
        Paragraph('Asistec 360 — Reporte Consolidado de Asistencia', styles['Title']),
        Spacer(1, 12),
    ]

    datos_tabla = [[
        'Código',
        'Estudiante',
        'Curso',
        'Periodo',
        'Ses.',
        'P',
        'T',
        'F',
        'J',
        '% Asist.',
        '% Faltas',
    ]]

    for fila in filas:
        datos_tabla.append([
            str(fila['codigo']),
            str(fila['estudiante']),
            str(fila['curso']),
            str(fila['periodo']),
            str(fila['total_sesiones']),
            str(fila['presentes']),
            str(fila['tardanzas']),
            str(fila['faltas']),
            str(fila['justificados']),
            f"{fila['pct_asistencia']}%",
            f"{fila['pct_inasistencia']}%",
        ])

    tabla = Table(datos_tabla, repeatRows=1)
    tabla.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#102747')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F4F7FB')]),
        ('ALIGN', (4, 1), (-1, -1), 'CENTER'),
    ]))
    elementos.append(tabla)
    doc.build(elementos)

    buffer.seek(0)
    response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
    response['Content-Disposition'] = 'attachment; filename="consolidado_asistencia_asistec360.pdf"'
    return response
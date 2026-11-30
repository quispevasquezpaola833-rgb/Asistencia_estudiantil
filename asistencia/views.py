import csv
import io
import json
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from academico.models import Curso, PeriodoAcademico
from estudiantes.models import Estudiante

from .models import (
    AlertaRiesgoAsistencia,
    ConfiguracionAsistencia,
    RegistroAsistencia,
    SesionClase,
    SolicitudJustificacion,
)

try:
    from academico.models import Matricula
except ImportError:
    try:
        from estudiantes.models import Matricula
    except ImportError:
        Matricula = None

TARDANZAS_POR_FALTA = 3


def _es_rol_staff(user):
    rol = getattr(user, "rol", None)
    return user.is_superuser or rol in ("ADMIN", "COORDINADOR")


def _es_docente(user):
    return getattr(user, "rol", None) == "DOCENTE"


def _cursos_visibles_para_usuario(user):
    return Curso.objects.all()


def _matriculas_activas_qs(curso=None, periodo=None, estudiante=None):
    if Matricula is None:
        return Estudiante.objects.none()
    qs = Matricula.objects.all()
    if curso is not None:
        qs = qs.filter(curso=curso)
    if estudiante is not None:
        qs = qs.filter(estudiante=estudiante)
    return qs


def _parse_json_or_post(request):
    if request.content_type and "application/json" in request.content_type:
        try:
            return json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return {}
    return request.POST.dict()


def _config_activa():
    return ConfiguracionAsistencia.objects.filter(activo=True).first()


def _calcular_estado_por_hora(sesion, hora_marcacion=None):
    hora_actual = hora_marcacion or timezone.localtime().time()
    hora_inicio = getattr(sesion, "hora_inicio", None)
    if not hora_inicio:
        return RegistroAsistencia.EstadoAsistencia.PRESENTE

    cfg = _config_activa()
    tolerancia_min = int(getattr(cfg, "minutos_tolerancia_tardanza", 10) or 0)

    fecha_ref = sesion.fecha or timezone.localdate()
    tz = timezone.get_current_timezone()
    dt_inicio = timezone.make_aware(timezone.datetime.combine(fecha_ref, hora_inicio), tz)
    dt_limite = dt_inicio + timedelta(minutes=tolerancia_min)
    dt_marca = timezone.make_aware(timezone.datetime.combine(fecha_ref, hora_actual), tz)

    if dt_marca > dt_limite:
        return RegistroAsistencia.EstadoAsistencia.TARDANZA
    return RegistroAsistencia.EstadoAsistencia.PRESENTE


def _recalcular_alertas_curso(curso, periodo=None):
    periodo_obj = periodo or getattr(curso, "periodo", None)
    sesiones_qs = SesionClase.objects.filter(curso=curso)
    if periodo_obj:
        sesiones_qs = sesiones_qs.filter(Q(periodo=periodo_obj) | Q(periodo__isnull=True))

    total_sesiones = sesiones_qs.count()
    if total_sesiones == 0:
        return

    cfg = _config_activa()
    limite_alerta = float(getattr(cfg, "porcentaje_alerta_riesgo", 20.0) or 20.0)

    if Matricula is not None:
        matriculas = list(
            _matriculas_activas_qs(curso=curso, periodo=periodo_obj).select_related("estudiante")
        )
        estudiantes = [m.estudiante for m in matriculas]
    else:
        estudiantes = list(
            Estudiante.objects.filter(asistencias__sesion__in=sesiones_qs).distinct()
        )

    for estudiante in estudiantes:
        regs = RegistroAsistencia.objects.filter(sesion__in=sesiones_qs, estudiante=estudiante)
        faltas = regs.filter(estado=RegistroAsistencia.EstadoAsistencia.FALTA).count()
        tardanzas = regs.filter(estado=RegistroAsistencia.EstadoAsistencia.TARDANZA).count()

        faltas_por_tardanza = tardanzas // TARDANZAS_POR_FALTA if TARDANZAS_POR_FALTA > 0 else 0
        inasistencias_efectivas = faltas + faltas_por_tardanza
        porcentaje_inasistencia = round((inasistencias_efectivas / total_sesiones) * 100, 1)

        alerta = AlertaRiesgoAsistencia.objects.filter(
            estudiante=estudiante,
            curso=curso,
        ).first()

        if porcentaje_inasistencia >= limite_alerta:
            if alerta:
                alerta.total_faltas = faltas
                alerta.porcentaje_inasistencia = porcentaje_inasistencia
                if alerta.estado == AlertaRiesgoAsistencia.EstadoAlerta.RESUELTA:
                    alerta.estado = AlertaRiesgoAsistencia.EstadoAlerta.ACTIVA
                alerta.save()
            else:
                AlertaRiesgoAsistencia.objects.create(
                    estudiante=estudiante,
                    curso=curso,
                    total_faltas=faltas,
                    porcentaje_inasistencia=porcentaje_inasistencia,
                    estado=AlertaRiesgoAsistencia.EstadoAlerta.ACTIVA,
                )
        elif alerta and alerta.estado == AlertaRiesgoAsistencia.EstadoAlerta.ACTIVA:
            alerta.total_faltas = faltas
            alerta.porcentaje_inasistencia = porcentaje_inasistencia
            alerta.estado = AlertaRiesgoAsistencia.EstadoAlerta.RESUELTA
            alerta.save()


@login_required
def dashboard_asistencia(request):
    cursos = _cursos_visibles_para_usuario(request.user).order_by("nombre")
    periodos = PeriodoAcademico.objects.order_by("-id")

    curso_id = request.GET.get("curso")
    periodo_id = request.GET.get("periodo")

    if curso_id:
        cursos = cursos.filter(pk=curso_id)
    if periodo_id:
        cursos = cursos.filter(periodo_id=periodo_id)

    resumen_cursos = []
    for curso in cursos:
        sesiones_qs = SesionClase.objects.filter(curso=curso)
        if periodo_id:
            sesiones_qs = sesiones_qs.filter(Q(periodo_id=periodo_id) | Q(periodo__isnull=True))
        elif getattr(curso, "periodo_id", None):
            sesiones_qs = sesiones_qs.filter(Q(periodo=curso.periodo) | Q(periodo__isnull=True))

        regs = RegistroAsistencia.objects.filter(sesion__in=sesiones_qs)
        presentes = regs.filter(estado=RegistroAsistencia.EstadoAsistencia.PRESENTE).count()
        tardanzas = regs.filter(estado=RegistroAsistencia.EstadoAsistencia.TARDANZA).count()
        faltas = regs.filter(estado=RegistroAsistencia.EstadoAsistencia.FALTA).count()
        justificados = regs.filter(estado=RegistroAsistencia.EstadoAsistencia.JUSTIFICADO).count()

        total_marcas = presentes + tardanzas + faltas + justificados
        if total_marcas > 0:
            porcentaje = round(((presentes + tardanzas + justificados) / total_marcas) * 100, 1)
        else:
            porcentaje = 0.0

        resumen_cursos.append({
            "curso": curso,
            "porcentaje": porcentaje,
            "presentes": presentes,
            "tardanzas": tardanzas,
            "faltas": faltas,
            "justificados": justificados,
        })

    justificaciones_pendientes = SolicitudJustificacion.objects.filter(
        estado=SolicitudJustificacion.EstadoSolicitud.PENDIENTE
    ).count()

    alertas_activas_qs = AlertaRiesgoAsistencia.objects.select_related("estudiante", "curso").exclude(
        estado=AlertaRiesgoAsistencia.EstadoAlerta.RESUELTA
    )
    alertas_activas = alertas_activas_qs.count()

    context = {
        "cursos": cursos,
        "periodos": periodos,
        "resumen_cursos": resumen_cursos,
        "justificaciones_pendientes": justificaciones_pendientes,
        "alertas_activas": alertas_activas,
        "alertas_count": alertas_activas,
        "alertas_recientes": alertas_activas_qs.order_by("-actualizado_en")[:5],
    }
    return render(request, "asistencia/dashboard.html", context)


@login_required
def tomar_asistencia(request, curso_id):
    curso = get_object_or_404(Curso, pk=curso_id)
    if not _es_rol_staff(request.user) and not (
        _es_docente(request.user) and getattr(curso, "docente_id", None) == request.user.id
    ):
        raise PermissionDenied("No tienes permiso para registrar asistencia en este curso.")

    fecha_str = request.GET.get("fecha") or request.POST.get("fecha")
    if fecha_str:
        fecha_sesion = timezone.datetime.strptime(fecha_str, "%Y-%m-%d").date()
    else:
        fecha_sesion = timezone.localdate()

    periodo_curso = getattr(curso, "periodo", None)
    if periodo_curso is None and Matricula is not None and hasattr(Matricula, "periodo"):
        mat_con_periodo = (
            _matriculas_activas_qs(curso=curso)
            .exclude(periodo__isnull=True)
            .select_related("periodo")
            .first()
        )
        if mat_con_periodo:
            periodo_curso = mat_con_periodo.periodo

    if periodo_curso is None:
        periodo_curso = PeriodoAcademico.objects.order_by("-id").first()

    if periodo_curso is None:
        campos_periodo = {f.name for f in PeriodoAcademico._meta.fields}
        defaults_p = {}
        for nombre_campo in ("nombre", "codigo", "descripcion", "titulo"):
            if nombre_campo in campos_periodo:
                defaults_p[nombre_campo] = "Periodo Actual"
        periodo_curso = PeriodoAcademico.objects.create(**defaults_p)

    sesion = SesionClase.objects.filter(curso=curso, fecha=fecha_sesion).order_by("-id").first()
    if not sesion:
        ahora_t = timezone.localtime().time().replace(microsecond=0)
        fin_t = (
            timezone.datetime.combine(fecha_sesion, ahora_t) + timedelta(hours=1, minutes=30)
        ).time()
        sesion, _ = SesionClase.objects.get_or_create(
            curso=curso,
            fecha=fecha_sesion,
            hora_inicio=ahora_t,
            defaults={
                "periodo": periodo_curso,
                "hora_fin": fin_t,
                "tema": "Sesión de clase",
                "registrado_por": request.user,
            },
        )

    if Matricula is not None:
        est_ids = list(
            _matriculas_activas_qs(curso=curso).values_list("estudiante_id", flat=True)
        )
        if est_ids:
            estudiantes = list(
                Estudiante.objects.filter(id__in=est_ids).order_by("apellidos", "nombres")
            )
        else:
            estudiantes = list(Estudiante.objects.order_by("apellidos", "nombres"))
    else:
        estudiantes = list(Estudiante.objects.order_by("apellidos", "nombres"))

    estados_validos = {
        RegistroAsistencia.EstadoAsistencia.PRESENTE,
        RegistroAsistencia.EstadoAsistencia.TARDANZA,
        RegistroAsistencia.EstadoAsistencia.FALTA,
        RegistroAsistencia.EstadoAsistencia.JUSTIFICADO,
    }

    if request.method == "POST" and sesion is not None:
        tema = (request.POST.get("tema") or "").strip()
        if tema:
            sesion.tema = tema
            sesion.save(update_fields=["tema"])

        guardados = 0
        for est in estudiantes:
            nuevo_estado = (request.POST.get(f"estado_{est.id}") or "").strip().upper()
            obs = (
                request.POST.get(f"obs_{est.id}")
                or request.POST.get(f"observacion_{est.id}")
                or ""
            ).strip()

            if nuevo_estado in estados_validos:
                RegistroAsistencia.objects.update_or_create(
                    sesion=sesion,
                    estudiante=est,
                    defaults={
                        "estado": nuevo_estado,
                        "medio_registro": RegistroAsistencia.MedioRegistro.MANUAL,
                        "validado_por_docente": True,
                        "observacion": obs or None,
                    },
                )
                guardados += 1

        _recalcular_alertas_curso(curso, sesion.periodo)
        messages.success(
            request, f"Asistencia guardada correctamente ({guardados} registros actualizados)."
        )
        return redirect(f"{request.path}?fecha={fecha_sesion.isoformat()}")

    registros_map = {
        reg.estudiante_id: reg
        for reg in RegistroAsistencia.objects.filter(sesion=sesion)
    } if sesion is not None else {}

    lista_estudiantes = []
    for est in estudiantes:
        reg = registros_map.get(est.id)
        lista_estudiantes.append({
            "estudiante": est,
            "registro": reg,
            "estado_actual": reg.estado if reg else RegistroAsistencia.EstadoAsistencia.PRESENTE,
            "observacion_actual": (reg.observacion or "") if reg else "",
        })

    context = {
        "curso": curso,
        "sesion": sesion,
        "fecha_sesion": fecha_sesion,
        "fecha_hoy": fecha_sesion,
        "filas": lista_estudiantes,
        "lista_estudiantes": lista_estudiantes,
    }
    return render(request, "asistencia/tomar_asistencia.html", context)


@login_required
@require_POST
def generar_qr_sesion(request, sesion_id):
    sesion = get_object_or_404(
        SesionClase.objects.select_related("curso"), pk=sesion_id
    )
    if not _es_rol_staff(request.user) and not (
        _es_docente(request.user) and getattr(sesion.curso, "docente_id", None) == request.user.id
    ):
        return JsonResponse(
            {"ok": False, "error": "Sin permisos para generar QR en esta sesión."}, status=403
        )

    data = _parse_json_or_post(request)
    try:
        minutos = int(data.get("minutos_vigencia", 15))
    except (TypeError, ValueError):
        minutos = 15
    minutos = max(1, min(minutos, 240))

    token = sesion.generar_qr_temporal(minutos_vigencia=minutos)
    return JsonResponse({
        "ok": True,
        "sesion_id": sesion.id,
        "qr_token": token,
        "qr_vigente": sesion.qr_vigente,
        "expira_en": sesion.qr_expira_en.isoformat() if sesion.qr_expira_en else None,
    })


@login_required
@require_POST
def marcar_asistencia_qr(request):
    data = _parse_json_or_post(request)
    qr_token = (data.get("qr_token") or "").strip()
    estudiante_id = data.get("estudiante_id")

    if not qr_token:
        return JsonResponse({"ok": False, "error": "El campo qr_token es obligatorio."}, status=400)

    sesion = SesionClase.objects.select_related("curso", "periodo").filter(qr_token=qr_token).first()
    if not sesion:
        return JsonResponse({"ok": False, "error": "Código QR inválido o inexistente."}, status=404)

    if not sesion.qr_vigente:
        return JsonResponse({"ok": False, "error": "El código QR ha expirado."}, status=400)

    if estudiante_id:
        estudiante = get_object_or_404(Estudiante, pk=estudiante_id)
    else:
        estudiante = Estudiante.objects.filter(usuario=request.user).first()
        if not estudiante:
            return JsonResponse(
                {"ok": False, "error": "No se pudo identificar al estudiante."}, status=400
            )

    es_docente_curso = (
        _es_docente(request.user) and getattr(sesion.curso, "docente_id", None) == request.user.id
    )
    es_propio_estudiante = getattr(estudiante, "usuario_id", None) == request.user.id
    if not _es_rol_staff(request.user) and not es_docente_curso and not es_propio_estudiante:
        return JsonResponse(
            {"ok": False, "error": "No autorizado para registrar asistencia de otro estudiante."},
            status=403,
        )

    periodo_obj = sesion.periodo or getattr(sesion.curso, "periodo", None)
    if Matricula is not None and not _matriculas_activas_qs(
        curso=sesion.curso, periodo=periodo_obj, estudiante=estudiante
    ).exists():
        return JsonResponse(
            {"ok": False, "error": "El estudiante no cuenta con matrícula activa en este curso/periodo."},
            status=400,
        )

    if RegistroAsistencia.objects.filter(sesion=sesion, estudiante=estudiante).exists():
        return JsonResponse(
            {"ok": False, "error": "Asistencia ya registrada para esta sesión."},
            status=409,
        )

    hora_actual = timezone.localtime().time()
    estado_calculado = _calcular_estado_por_hora(sesion, hora_actual)

    registro = RegistroAsistencia.objects.create(
        sesion=sesion,
        estudiante=estudiante,
        estado=estado_calculado,
        medio_registro=RegistroAsistencia.MedioRegistro.QR,
        validado_por_docente=True,
        hora_marcacion=hora_actual,
    )

    _recalcular_alertas_curso(sesion.curso, periodo_obj)

    return JsonResponse({
        "ok": True,
        "registro_id": registro.id,
        "estudiante_id": estudiante.id,
        "estado": registro.estado,
        "hora_marcacion": hora_actual.strftime("%H:%M:%S"),
    }, status=200)


@login_required
@require_POST
@transaction.atomic
def importar_padron_excel(request):
    if not _es_rol_staff(request.user) and not _es_docente(request.user):
        raise PermissionDenied("No tienes permiso para importar padrones.")

    archivo = request.FILES.get("archivo")
    if not archivo:
        messages.error(request, "Debes seleccionar un archivo Excel (.xlsx) o CSV para importar.")
        return redirect("dashboard_asistencia")

    curso_def = None
    if request.POST.get("curso_id"):
        curso_def = get_object_or_404(Curso, pk=request.POST.get("curso_id"))
        if not _es_rol_staff(request.user) and getattr(curso_def, "docente_id", None) != request.user.id:
            raise PermissionDenied("No puedes importar padrón a un curso que no te pertenece.")

    periodo_def = None
    if request.POST.get("periodo_id"):
        periodo_def = get_object_or_404(PeriodoAcademico, pk=request.POST.get("periodo_id"))

    nombre_archivo = (archivo.name or "").lower()
    filas_datos = []

    try:
        if nombre_archivo.endswith(".csv"):
            contenido = archivo.read().decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(contenido))
            for row in reader:
                filas_datos.append({(k or "").strip().lower(): (v or "").strip() for k, v in row.items()})
        elif nombre_archivo.endswith(".xlsx"):
            import openpyxl

            wb = openpyxl.load_workbook(archivo, data_only=True)
            ws = wb.active
            headers = [
                str(cell.value or "").strip().lower()
                for cell in next(ws.iter_rows(min_row=1, max_row=1))
            ]
            for row in ws.iter_rows(min_row=2, values_only=True):
                if not any(row):
                    continue
                item = {}
                for idx, h in enumerate(headers):
                    if h:
                        val = row[idx] if idx < len(row) else ""
                        item[h] = "" if val is None else str(val).strip()
                filas_datos.append(item)
        else:
            messages.error(request, "Formato no soportado. Usa un archivo .xlsx o .csv.")
            return redirect("dashboard_asistencia")
    except Exception as exc:
        messages.error(request, f"Error al leer el archivo: {exc}")
        return redirect("dashboard_asistencia")

    if not filas_datos:
        messages.warning(request, "El archivo no contiene filas para importar.")
        return redirect("dashboard_asistencia")

    procesados = 0
    matriculas_nuevas = 0
    cursos_afectados = set()

    for fila in filas_datos:
        codigo = fila.get("codigo") or fila.get("cod_estudiante") or ""
        apellidos = fila.get("apellidos") or ""
        nombres = fila.get("nombres") or ""

        if not codigo or not (apellidos or nombres):
            continue

        defaults_est = {}
        if hasattr(Estudiante, "apellidos") and apellidos:
            defaults_est["apellidos"] = apellidos
        if hasattr(Estudiante, "nombres") and nombres:
            defaults_est["nombres"] = nombres
        if hasattr(Estudiante, "dni") and fila.get("dni"):
            defaults_est["dni"] = fila.get("dni")
        if hasattr(Estudiante, "correo") and fila.get("correo"):
            defaults_est["correo"] = fila.get("correo")

        estudiante, _ = Estudiante.objects.update_or_create(codigo=codigo, defaults=defaults_est)
        procesados += 1

        curso_fila = curso_def
        if not curso_fila and fila.get("curso_id"):
            curso_fila = Curso.objects.filter(pk=fila.get("curso_id")).first()
        if not curso_fila and fila.get("curso_codigo") and hasattr(Curso, "codigo"):
            curso_fila = Curso.objects.filter(codigo__iexact=fila.get("curso_codigo")).first()

        periodo_fila = periodo_def or (getattr(curso_fila, "periodo", None) if curso_fila else None)
        if not periodo_fila and fila.get("periodo_id"):
            periodo_fila = PeriodoAcademico.objects.filter(pk=fila.get("periodo_id")).first()

        if curso_fila and Matricula is not None:
            mat_kwargs = {"estudiante": estudiante, "curso": curso_fila}
            if hasattr(Matricula, "periodo"):
                mat_kwargs["periodo"] = periodo_fila
            mat_defaults = {"activo": True} if hasattr(Matricula, "activo") else {}
            _, created_mat = Matricula.objects.get_or_create(**mat_kwargs, defaults=mat_defaults)
            if created_mat:
                matriculas_nuevas += 1
            cursos_afectados.add((curso_fila.id, periodo_fila.id if periodo_fila else None))

    for c_id, p_id in cursos_afectados:
        c_obj = Curso.objects.filter(pk=c_id).first()
        p_obj = PeriodoAcademico.objects.filter(pk=p_id).first() if p_id else None
        if c_obj:
            _recalcular_alertas_curso(c_obj, p_obj)

    messages.success(
        request,
        f"Padrón procesado: {procesados} estudiantes y {matriculas_nuevas} matrículas nuevas.",
    )
    return redirect("dashboard_asistencia")


@login_required
def gestionar_justificaciones(request):
    if request.method == "POST":
        accion = (request.POST.get("accion") or "").strip().lower()

        if accion == "crear" or (
            "solicitud_id" not in request.POST
            and "justificacion_id" not in request.POST
            and "registro_id" not in request.POST
        ):
            registro_id = (
                request.POST.get("registro_id")
                or request.POST.get("asistencia_id")
                or request.POST.get("registro")
            )
            motivo = (request.POST.get("motivo") or "").strip()
            evidencia = request.FILES.get("evidencia")

            if not registro_id or not motivo:
                messages.error(request, "Selecciona el registro de asistencia e indica el motivo.")
                return redirect("gestionar_justificaciones")

            registro = get_object_or_404(RegistroAsistencia, pk=registro_id)
            existente = SolicitudJustificacion.objects.filter(registro=registro).first()
            if existente:
                existente.motivo = motivo
                if evidencia:
                    existente.evidencia = evidencia
                existente.estado = SolicitudJustificacion.EstadoSolicitud.PENDIENTE
                existente.solicitado_por = request.user
                existente.save()
                messages.success(
                    request,
                    "Ya existía una solicitud para este registro; se actualizó correctamente.",
                )
            else:
                SolicitudJustificacion.objects.create(
                    registro=registro,
                    motivo=motivo,
                    evidencia=evidencia,
                    estado=SolicitudJustificacion.EstadoSolicitud.PENDIENTE,
                    solicitado_por=request.user,
                )
                messages.success(request, "Solicitud de justificación enviada correctamente.")
            return redirect("gestionar_justificaciones")

        if not _es_rol_staff(request.user) and not _es_docente(request.user):
            raise PermissionDenied("No tienes permiso para evaluar justificaciones.")

        just_id = (
            request.POST.get("solicitud_id")
            or request.POST.get("justificacion_id")
            or request.POST.get("registro_id")
        )
        nuevo_estado = (request.POST.get("estado") or "").upper()
        obs = (
            request.POST.get("observacion_revision")
            or request.POST.get("observacion_evaluacion")
            or request.POST.get("observacion")
            or ""
        ).strip()

        solicitud = get_object_or_404(
            SolicitudJustificacion.objects.select_related(
                "registro", "registro__sesion", "registro__sesion__curso"
            ),
            pk=just_id,
        )

        estados_eval = {
            SolicitudJustificacion.EstadoSolicitud.APROBADA,
            SolicitudJustificacion.EstadoSolicitud.OBSERVADA,
            SolicitudJustificacion.EstadoSolicitud.RECHAZADA,
        }
        if nuevo_estado in estados_eval:
            solicitud.estado = nuevo_estado
            solicitud.observacion_revision = obs or solicitud.observacion_revision
            solicitud.revisado_por = request.user
            solicitud.revisado_en = timezone.now()
            solicitud.save()

            if nuevo_estado == SolicitudJustificacion.EstadoSolicitud.APROBADA and solicitud.registro:
                solicitud.registro.estado = RegistroAsistencia.EstadoAsistencia.JUSTIFICADO
                solicitud.registro.save(update_fields=["estado"])
                sesion = solicitud.registro.sesion
                _recalcular_alertas_curso(sesion.curso, sesion.periodo)

            messages.success(
                request, f"Justificación marcada como {solicitud.get_estado_display()}."
            )
        else:
            messages.error(request, "Estado de evaluación no válido.")

        return redirect("gestionar_justificaciones")

    solicitudes = SolicitudJustificacion.objects.select_related(
        "registro",
        "registro__estudiante",
        "registro__sesion",
        "registro__sesion__curso",
    ).order_by("-creado_en")

    registros_elegibles = RegistroAsistencia.objects.select_related(
        "estudiante", "sesion", "sesion__curso"
    ).filter(
        estado__in=[
            RegistroAsistencia.EstadoAsistencia.FALTA,
            RegistroAsistencia.EstadoAsistencia.TARDANZA,
        ]
    ).order_by("-id")

    return render(
        request,
        "asistencia/justificaciones.html",
        {
            "solicitudes": solicitudes,
            "registros_elegibles": registros_elegibles,
            "estados_solicitud": SolicitudJustificacion.EstadoSolicitud.choices,
        },
    )


@login_required
def gestionar_alertas(request):
    cursos_visibles = _cursos_visibles_para_usuario(request.user)

    if request.method == "POST":
        if not _es_rol_staff(request.user) and not _es_docente(request.user):
            raise PermissionDenied("No tienes permiso para gestionar alertas.")

        if request.POST.get("accion") == "recalcular":
            for curso in cursos_visibles:
                _recalcular_alertas_curso(curso, getattr(curso, "periodo", None))
            messages.success(request, "Alertas recalculadas según el registro actual.")
            return redirect("gestionar_alertas")

        alerta_id = request.POST.get("alerta_id")
        alerta = get_object_or_404(
            AlertaRiesgoAsistencia.objects.select_related("curso"), pk=alerta_id
        )

        nuevo_estado = (request.POST.get("estado") or "").upper()
        seguimiento = (
            request.POST.get("acciones_seguimiento")
            or request.POST.get("seguimiento")
            or request.POST.get("accion_seguimiento")
            or ""
        ).strip()
        tutor_id = request.POST.get("derivado_a")

        estados_alerta = {
            AlertaRiesgoAsistencia.EstadoAlerta.ACTIVA,
            AlertaRiesgoAsistencia.EstadoAlerta.DERIVADA,
            AlertaRiesgoAsistencia.EstadoAlerta.SEGUIMIENTO,
            AlertaRiesgoAsistencia.EstadoAlerta.RESUELTA,
        }
        if nuevo_estado in estados_alerta:
            alerta.estado = nuevo_estado
            if nuevo_estado == AlertaRiesgoAsistencia.EstadoAlerta.DERIVADA:
                alerta.derivado_en = timezone.now()
                if tutor_id:
                    User = get_user_model()
                    alerta.derivado_a = User.objects.filter(pk=tutor_id).first()
                elif not alerta.derivado_a:
                    alerta.derivado_a = request.user

        if seguimiento:
            alerta.acciones_seguimiento = seguimiento

        alerta.save()
        messages.success(request, "Alerta y seguimiento actualizados.")
        return redirect("gestionar_alertas")

    alertas = AlertaRiesgoAsistencia.objects.select_related(
        "estudiante", "curso", "derivado_a"
    ).filter(curso__in=cursos_visibles).order_by("-actualizado_en")

    return render(
        request,
        "asistencia/alertas.html",
        {
            "alertas": alertas,
            "estados_alerta": AlertaRiesgoAsistencia.EstadoAlerta.choices,
        },
    )


@login_required
def consulta_personal(request):
    estudiantes = Estudiante.objects.order_by("apellidos", "nombres")
    cursos = Curso.objects.order_by("nombre")
    periodos = PeriodoAcademico.objects.order_by("-id")

    estudiante_id = request.GET.get("estudiante")
    curso_id = request.GET.get("curso")
    periodo_id = request.GET.get("periodo")

    estudiante_sel = Estudiante.objects.filter(pk=estudiante_id).first() if estudiante_id else None
    if not estudiante_sel and not _es_rol_staff(request.user) and not _es_docente(request.user):
        estudiante_sel = Estudiante.objects.filter(usuario=request.user).first()

    resumen_cursos = []
    if estudiante_sel:
        if Matricula is not None:
            mats = _matriculas_activas_qs(estudiante=estudiante_sel).select_related("curso")
            if curso_id:
                mats = mats.filter(curso_id=curso_id)
            if periodo_id and hasattr(Matricula, "periodo"):
                mats = mats.filter(periodo_id=periodo_id)
            pares_curso_periodo = [(m.curso, getattr(m, "periodo", None)) for m in mats]
        else:
            qs_c = Curso.objects.filter(sesiones__registros__estudiante=estudiante_sel).distinct()
            if curso_id:
                qs_c = qs_c.filter(pk=curso_id)
            if periodo_id:
                qs_c = qs_c.filter(periodo_id=periodo_id)
            pares_curso_periodo = [(c, getattr(c, "periodo", None)) for c in qs_c]

        for curso_obj, periodo_obj in pares_curso_periodo:
            sesiones_qs = SesionClase.objects.filter(curso=curso_obj)
            if periodo_obj:
                sesiones_qs = sesiones_qs.filter(Q(periodo=periodo_obj) | Q(periodo__isnull=True))

            total_sesiones = sesiones_qs.count()
            regs = RegistroAsistencia.objects.filter(
                sesion__in=sesiones_qs, estudiante=estudiante_sel
            )

            presentes = regs.filter(estado=RegistroAsistencia.EstadoAsistencia.PRESENTE).count()
            tardanzas = regs.filter(estado=RegistroAsistencia.EstadoAsistencia.TARDANZA).count()
            faltas = regs.filter(estado=RegistroAsistencia.EstadoAsistencia.FALTA).count()
            justificados = regs.filter(estado=RegistroAsistencia.EstadoAsistencia.JUSTIFICADO).count()

            asistidos = presentes + tardanzas + justificados
            pct_asistencia = round((asistidos / total_sesiones) * 100, 1) if total_sesiones else 0.0
            pct_inasistencia = round((faltas / total_sesiones) * 100, 1) if total_sesiones else 0.0

            resumen_cursos.append({
                "curso": curso_obj,
                "periodo": periodo_obj,
                "sesiones": total_sesiones,
                "presentes": presentes,
                "tardanzas": tardanzas,
                "faltas": faltas,
                "justificados": justificados,
                "pct_asistencia": pct_asistencia,
                "pct_inasistencia": pct_inasistencia,
            })

    context = {
        "estudiantes": estudiantes,
        "cursos": cursos,
        "periodos": periodos,
        "estudiante_sel": estudiante_sel,
        "curso_id": curso_id,
        "periodo_id": periodo_id,
        "resumen_cursos": resumen_cursos,
    }
    return render(request, "asistencia/consulta_personal.html", context)


def _construir_filas_consolidado(request):
    curso_id = request.GET.get("curso")
    periodo_id = request.GET.get("periodo")
    docente_id = request.GET.get("docente")

    if Matricula is not None:
        mats = _matriculas_activas_qs().select_related("estudiante", "curso")
        if hasattr(Matricula, "periodo"):
            mats = mats.select_related("periodo")
        if curso_id:
            mats = mats.filter(curso_id=curso_id)
        if periodo_id and hasattr(Matricula, "periodo"):
            mats = mats.filter(periodo_id=periodo_id)
        if docente_id and hasattr(Curso, "docente"):
            mats = mats.filter(curso__docente_id=docente_id)

        filas = []
        for mat in mats.order_by("curso__nombre", "estudiante__apellidos"):
            periodo_obj = getattr(mat, "periodo", None) or getattr(mat.curso, "periodo", None)
            sesiones_qs = SesionClase.objects.filter(curso=mat.curso)
            if periodo_obj:
                sesiones_qs = sesiones_qs.filter(Q(periodo=periodo_obj) | Q(periodo__isnull=True))

            total_ses = sesiones_qs.count()
            regs = RegistroAsistencia.objects.filter(
                sesion__in=sesiones_qs, estudiante=mat.estudiante
            )

            p = regs.filter(estado=RegistroAsistencia.EstadoAsistencia.PRESENTE).count()
            t = regs.filter(estado=RegistroAsistencia.EstadoAsistencia.TARDANZA).count()
            f = regs.filter(estado=RegistroAsistencia.EstadoAsistencia.FALTA).count()
            j = regs.filter(estado=RegistroAsistencia.EstadoAsistencia.JUSTIFICADO).count()

            pct_asist = round(((p + t + j) / total_ses) * 100, 1) if total_ses else 0.0
            pct_falt = round((f / total_ses) * 100, 1) if total_ses else 0.0

            docente_obj = getattr(mat.curso, "docente", None)
            filas.append({
                "codigo": mat.estudiante.codigo,
                "estudiante": str(mat.estudiante),
                "curso": mat.curso.nombre,
                "docente": str(docente_obj) if docente_obj else "-",
                "periodo": str(periodo_obj) if periodo_obj else "-",
                "sesiones": total_ses,
                "presentes": p,
                "tardanzas": t,
                "faltas": f,
                "justificados": j,
                "pct_asistencia": pct_asist,
                "pct_inasistencia": pct_falt,
            })
        return filas

    return []


@login_required
def consolidado_asistencia(request):
    User = get_user_model()
    cursos = Curso.objects.order_by("nombre")
    periodos = PeriodoAcademico.objects.order_by("-id")
    docentes = User.objects.filter(rol="DOCENTE").order_by("first_name", "last_name", "username")

    filas = _construir_filas_consolidado(request)

    return render(
        request,
        "asistencia/consolidado.html",
        {
            "cursos": cursos,
            "periodos": periodos,
            "docentes": docentes,
            "filas": filas,
            "filtros": {
                "curso": request.GET.get("curso", ""),
                "periodo": request.GET.get("periodo", ""),
                "docente": request.GET.get("docente", ""),
            },
        },
    )


@login_required
def exportar_consolidado_excel(request):
    import openpyxl

    filas = _construir_filas_consolidado(request)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Consolidado Asistencia"

    ws.append([
        "Código", "Estudiante", "Curso", "Docente", "Periodo",
        "Sesiones", "Presentes", "Tardanzas", "Faltas", "Justificados",
        "% Asistencia", "% Inasistencia",
    ])

    for r in filas:
        ws.append([
            r["codigo"],
            r["estudiante"],
            r["curso"],
            r["docente"],
            r["periodo"],
            r["sesiones"],
            r["presentes"],
            r["tardanzas"],
            r["faltas"],
            r["justificados"],
            r["pct_asistencia"],
            r["pct_inasistencia"],
        ])

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="consolidado_asistencia_asistec360.xlsx"'
    return response


@login_required
def exportar_consolidado_pdf(request):
    filas = _construir_filas_consolidado(request)

    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

        buffer = io.BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), topMargin=24, bottomMargin=24)
        styles = getSampleStyleSheet()
        elementos = [
            Paragraph("Asistec 360 — Consolidado de Asistencia", styles["Title"]),
            Spacer(1, 12),
        ]

        data = [[
            "Código", "Estudiante", "Curso", "Docente", "Periodo",
            "Ses.", "P", "T", "F", "J", "% Asist.", "% Inasist.",
        ]]
        for r in filas:
            data.append([
                r["codigo"],
                r["estudiante"],
                r["curso"],
                r["docente"],
                r["periodo"],
                str(r["sesiones"]),
                str(r["presentes"]),
                str(r["tardanzas"]),
                str(r["faltas"]),
                str(r["justificados"]),
                f"{r['pct_asistencia']}%",
                f"{r['pct_inasistencia']}%",
            ])

        tabla = Table(data, repeatRows=1)
        tabla.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E293B")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("ALIGN", (5, 1), (-1, -1), "CENTER"),
        ]))
        elementos.append(tabla)
        doc.build(elementos)
        pdf_bytes = buffer.getvalue()
    except ImportError:
        lineas = ["Asistec 360 - Consolidado de Asistencia"]
        for r in filas:
            lineas.append(
                f"{r['codigo']} | {r['estudiante']} | {r['curso']} | Asist: {r['pct_asistencia']}% | Falt: {r['pct_inasistencia']}%"
            )
        texto_plano = "\\n".join(lineas).replace("(", "[").replace(")", "]")
        stream = f"BT /F1 10 Tf 40 750 Td 14 TL ({texto_plano}) Tj ET"
        pdf_bytes = (
            "%PDF-1.4\n"
            "1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
            "2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
            "3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n"
            f"4 0 obj << /Length {len(stream)} >> stream\n{stream}\nendstream endobj\n"
            "5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
            "xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n0000000115 00000 n \n0000000241 00000 n \n0000000330 00000 n \n"
            "trailer << /Size 6 /Root 1 0 R >>\nstartxref\n400\n%%EOF"
        ).encode("latin-1", errors="replace")

    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="consolidado_asistencia_asistec360.pdf"'
    return response
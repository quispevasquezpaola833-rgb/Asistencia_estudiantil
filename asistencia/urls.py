from django.urls import path
from . import views

urlpatterns = [
    path('', views.dashboard_asistencia, name='dashboard_asistencia'),
    path('curso/<int:curso_id>/tomar/', views.tomar_asistencia, name='tomar_asistencia'),
    path('justificaciones/', views.gestionar_justificaciones, name='gestionar_justificaciones'),
    path('alertas/', views.gestionar_alertas, name='gestionar_alertas'),
    path('consulta-personal/', views.consulta_personal, name='consulta_personal'),
    path('consolidado/', views.consolidado_asistencia, name='consolidado_asistencia'),
    path('consolidado/excel/', views.exportar_consolidado_excel, name='exportar_consolidado_excel'),
    path('consolidado/pdf/', views.exportar_consolidado_pdf, name='exportar_consolidado_pdf'),
    path('sesion/<int:sesion_id>/qr/', views.generar_qr_sesion, name='generar_qr_sesion'),
    path('qr/marcar/', views.marcar_asistencia_qr, name='marcar_asistencia_qr'),
]
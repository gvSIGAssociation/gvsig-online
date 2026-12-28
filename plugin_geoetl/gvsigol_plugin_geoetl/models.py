import uuid
try:
    from django.db.models import JSONField
except ImportError:
    from django_jsonfield_backport.models import JSONField
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext as _
from gvsigol_auth import auth_backend
from django.contrib.auth.models import User

class ETLworkspaces(models.Model):

    name = models.CharField(max_length=250)
    description = models.CharField(max_length=500, null=True, blank=True)
    workspace = models.TextField()
    username = models.CharField(max_length=250)
    parameters = models.TextField(null=True, blank=True)
    concat = models.BooleanField(default=False)
    # Lanzar el proceso desde fuera (etl_api): solo si está activado y con su token.
    # Del token solo se guarda el hash; el usuario lo ve una vez, al generarlo.
    api_enabled = models.BooleanField(default=False)
    api_token_hash = models.CharField(max_length=64, blank=True, default='')
    api_token_hint = models.CharField(max_length=8, blank=True, default='')
    api_token_created = models.DateTimeField(null=True, blank=True)
    api_last_call = models.DateTimeField(null=True, blank=True)
    
    def __str__(self):
        return self.name

    def can_execute(self, request_or_user):
        """
        Checks whether the user can execute this workspace.

        Parameters
        ----------
        request_or_user: Request | HttpRequest | User
            A Django Request object | A DRF HttpRequest object | A Django User object

        Returns
        -------
        True if the user can execute this workspace, False otherwise
        """
        if isinstance(request_or_user, User):
            user = request_or_user
        else:
            user = request_or_user.user
        if user.is_superuser or (user.is_staff and user.username == self.username):
            return True
        user_roles = auth_backend.get_roles(request_or_user)
        return self.etlworkspaceexecuterole_set.filter(role__in=user_roles).exists()
    
    def can_edit(self, request_or_user):
        """
        Checks whether the user can edit this workspace.

        Parameters
        ----------
        request_or_user: Request | HttpRequest | User
            A Django Request object | A DRF HttpRequest object | A Django User object

        Returns
        -------
        True if the user can edit this workspace, False otherwise
        """
        if isinstance(request_or_user, User):
            user = request_or_user
        else:
            user = request_or_user.user
        if user.is_superuser or (user.is_staff and user.username == self.username):
            return True

        user_roles = auth_backend.get_roles(request_or_user)
        return self.etlworkspaceeditrole_set.filter(role__in=user_roles).exists()

    def can_edit_restrictedly(self, request_or_user):
        """
        Checks whether the user can edit restrictedly this workspace.

        Parameters
        ----------
        request_or_user: Request | HttpRequest | User
            A Django Request object | A DRF HttpRequest object | A Django User object

        Returns
        -------
        True if the user can edit restrictedly this workspace, False otherwise
        """
        if isinstance(request_or_user, User):
            user = request_or_user
        else:
            user = request_or_user.user
        if user.is_staff and user.username == self.username:
            return True

        user_roles = auth_backend.get_roles(request_or_user)
        return self.etlworkspaceeditrestrictedrole_set.filter(role__in=user_roles).exists()

class ETLstatus(models.Model):

    name = models.CharField(max_length=250)
    message = models.TextField(null=True, blank=True)
    status = models.CharField(max_length=50, null=True, blank=True)
    id_ws = models.IntegerField(null=True, blank=True)
    last_exec = models.DateTimeField(auto_now_add=False, null=True, blank=True)
    # Fin de la última ejecución (correcta, con error o parada). Vacío mientras se ejecuta.
    last_end = models.DateTimeField(null=True, blank=True)
    visualizer_session_id = models.UUIDField(null=True, blank=True)
    celery_task_id = models.CharField(max_length=250, null=True, blank=True, default='')
    # Filas que han salido por cada puerto en la ejecución en curso o la última (etl_rowcount).
    node_counts = JSONField(null=True, blank=True)

    
    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['id_ws'],
                condition=models.Q(id_ws__isnull=False),
                name='unique_etlstatus_per_workspace'
            )
        ]

    RUNNING_STATUSES = ('Running', 'Stopping')
    FINISHED_STATUSES = ('Success', 'Error', 'Cancelled')

    def save(self, *args, **kwargs):
        # El fin lo pone el estado: al lanzar se borra y al acabar se anota (solo la primera vez, para que
        # retocar el mensaje de un proceso ya acabado no mueva la hora). Un fin anterior al inicio es de la
        # ejecución pasada.
        before = self.last_end
        if self.status == 'Running':
            self.last_end = None
        elif self.status in self.FINISHED_STATUSES and (
                self.last_end is None or (self.last_exec and self.last_end < self.last_exec)):
            self.last_end = timezone.now()
        update_fields = kwargs.get('update_fields')
        if update_fields is not None and self.last_end != before:
            kwargs['update_fields'] = list(set(update_fields) | {'last_end'})
        super().save(*args, **kwargs)
    
    def __str__(self):
        return self.name


class ETLrun(models.Model):
    """Una ejecución de un proceso, para el historial. Se conservan las ETL_RUN_HISTORY_KEEP más recientes."""

    TRIGGER_LIST = 'list'
    TRIGGER_EDITOR = 'editor'
    TRIGGER_SCHEDULED = 'scheduled'
    TRIGGER_API = 'api'

    status_row = models.IntegerField(null=True, blank=True, db_index=True)   # ETLstatus.pk
    id_ws = models.IntegerField(null=True, blank=True, db_index=True)        # vacío: canvas sin guardar
    name = models.CharField(max_length=250)
    concat = models.BooleanField(default=False)
    trigger = models.CharField(max_length=20, default=TRIGGER_EDITOR)
    launched_by = models.CharField(max_length=150, blank=True, default='')
    started_at = models.DateTimeField(db_index=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=50, default='Running')
    message = models.TextField(blank=True, default='')
    node_counts = JSONField(null=True, blank=True)

    class Meta:
        ordering = ['-started_at', '-id']

    def duration(self):
        if not self.ended_at or not self.started_at or self.ended_at < self.started_at:
            return None
        return int(round((self.ended_at - self.started_at).total_seconds()))

    def __str__(self):
        return '%s (%s)' % (self.name, self.started_at)


class ETLworkspaceVersion(models.Model):
    """Una versión guardada del canvas de un proceso (etl_versions). Se conservan las últimas de cada proceso."""

    ORIGIN_SAVE = 'save'
    ORIGIN_RESTORE = 'restore'
    ORIGIN_INITIAL = 'initial'   # lo que había guardado antes de que existieran las versiones
    ORIGIN_UPLOAD = 'upload'

    etl_ws = models.ForeignKey(ETLworkspaces, on_delete=models.CASCADE, related_name='versions')
    number = models.PositiveIntegerField()
    name = models.CharField(max_length=250)
    description = models.CharField(max_length=500, null=True, blank=True)
    workspace = models.TextField()
    author = models.CharField(max_length=150, blank=True, default='')
    created_at = models.DateTimeField(default=timezone.now)
    origin = models.CharField(max_length=20, default=ORIGIN_SAVE)
    restored_from = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ['-number']
        constraints = [
            models.UniqueConstraint(fields=['etl_ws', 'number'], name='unique_etl_version_number'),
        ]

    def __str__(self):
        return '%s v%s' % (self.name, self.number)


class ETLcheckBaseline(models.Model):
    """Filas que dejó pasar un nodo «Comprobar datos» la última vez, para la regla de variación (etl_quality)."""

    id_ws = models.IntegerField(db_index=True)
    node_id = models.CharField(max_length=64)
    row_count = models.BigIntegerField()
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['id_ws', 'node_id'], name='unique_etl_check_baseline'),
        ]


class segex_FechaFinGarantizada(models.Model):
    entity = models.CharField(max_length=250)
    type = models.IntegerField(null=False)
    fechafingarantizada = models.DateTimeField(auto_now_add=False, null=False)

    def __str__(self):
        return self.name


class enterapi_LastDownload(models.Model):
    id_ws = models.IntegerField(null=False)
    entity = models.CharField(max_length=250)
    epigraph = models.CharField(max_length=250)
    last_download = models.DateTimeField(null=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['id_ws', 'entity', 'epigraph'],
                name='unique_enterapi_last_download'
            )
        ]

    def __str__(self):
        return '%s / %s / %s: %s' % (self.id_ws, self.entity, self.epigraph, self.last_download)


class cadastral_requests(models.Model):
    name = models.CharField(max_length=20, default='cadastral_requests')
    requests = models.IntegerField(null=False, default=0)
    lastRequest = models.DateTimeField(auto_now_add=True, null=False)

    def __str__(self):
        return self.name

class EtlWorkspaceExecuteRole(models.Model):
    etl_ws = models.ForeignKey(ETLworkspaces, on_delete=models.CASCADE)
    role = models.TextField()

    class Meta:
        indexes = [
            models.Index(fields=['etl_ws', 'role']),
        ]
        constraints = [
           models.UniqueConstraint(fields=['etl_ws', 'role'], name='unique_exec_permission_per_role_and_etlws')
        ]

class EtlWorkspaceEditRole(models.Model):
    etl_ws = models.ForeignKey(ETLworkspaces, on_delete=models.CASCADE)
    role = models.TextField()

    class Meta:
        indexes = [
            models.Index(fields=['etl_ws', 'role']),
        ]
        constraints = [
           models.UniqueConstraint(fields=['etl_ws', 'role'], name='unique_edit_permission_per_role_and_etlws')
        ]

class EtlWorkspaceEditRestrictedRole(models.Model):
    etl_ws = models.ForeignKey(ETLworkspaces, on_delete=models.CASCADE)
    role = models.TextField()

    class Meta:
        indexes = [
            models.Index(fields=['etl_ws', 'role']),
        ]
        constraints = [
           models.UniqueConstraint(fields=['etl_ws', 'role'], name='unique_restricted_edit_permission_per_role_and_etlws')
        ]

class SendEmails(models.Model):
    etl_ws = models.ForeignKey(ETLworkspaces, on_delete=models.CASCADE)
    send_after = models.BooleanField(default=False)
    send_fails = models.BooleanField(default=False)
    emails = models.TextField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['etl_ws']),
        ]
        constraints = [
           models.UniqueConstraint(fields=['etl_ws'], name='unique_etlws_per_send_row')
        ]
        
class SendEndpoint(models.Model):
    etl_ws = models.ForeignKey(ETLworkspaces, on_delete=models.CASCADE)
    send_after = models.BooleanField(default=False)
    send_fails = models.BooleanField(default=False)
    url = models.TextField(null=True, blank=True)
    parameters = models.TextField(null=True, blank=True)
    method = models.CharField(max_length=10)

    METHODS = ('GET', 'POST', 'PUT', 'DELETE')

    @classmethod
    def clean_method(cls, value):
        """Método HTTP válido; versiones anteriores lo guardaban como "('POST',)"."""
        text = str(value or '').upper()
        for method in cls.METHODS:
            if method in text:
                return method
        return 'POST'

    class Meta:
        indexes = [
            models.Index(fields=['etl_ws']),
        ]
        constraints = [
           models.UniqueConstraint(fields=['etl_ws'], name='unique_etlws_per_endpoint_row')
        ]

class ETLPluginSettings(models.Model):
    ttl_hours = models.PositiveIntegerField(default=24, help_text="Tiempo en horas tras el cual las tablas temporales se consideran obsoletas.")
    
    class Meta:
        verbose_name = "Configuración del Plugin ETL"
        verbose_name_plural = "Configuración del Plugin ETL"

    def __str__(self):
        return f"Configuración ETL (TTL: {self.ttl_hours}h)"

class TempETLTable(models.Model):
    table_name = models.CharField(max_length=255, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Tabla Temporal de ETL"
        verbose_name_plural = "Tablas Temporales de ETL"

    def __str__(self):
        return f"{self.table_name} (creada: {self.created_at})"

class ETLVisualizerSession(models.Model):
    session_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    run_key    = models.CharField(max_length=300)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        verbose_name = "Sesión Visualizador ETL"
        verbose_name_plural = "Sesiones Visualizador ETL"

    def __str__(self):
        return f"Session {self.session_id} ({self.run_key})"


class ETLVisualizerLayer(models.Model):
    session       = models.ForeignKey(ETLVisualizerSession, on_delete=models.CASCADE,
                                      related_name='layers')
    name          = models.CharField(max_length=250)
    layer_group   = models.CharField(max_length=250, default='Visualizer')
    color         = models.CharField(max_length=20)
    has_geometry  = models.BooleanField(default=False)
    feature_count = models.IntegerField(default=0)
    table_name    = models.CharField(max_length=250)
    extent_3857   = models.CharField(max_length=200, null=True, blank=True)
    truncated     = models.BooleanField(default=False)
    layer_order   = models.IntegerField(default=0)

    class Meta:
        verbose_name = "Capa Visualizador ETL"
        verbose_name_plural = "Capas Visualizador ETL"
        ordering = ['layer_order']

    def __str__(self):
        return f"{self.name} ({self.session.session_id})"


class ETLCanvasDelivery(models.Model):
    """
    Counts Celery redeliveries of run_canvas_background by task_id.
    Survives worker OOM/SIGKILL so poison messages can be acked after N attempts.
    """
    task_id = models.CharField(max_length=255, unique=True, db_index=True)
    deliveries = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "ETL canvas Celery delivery"
        verbose_name_plural = "ETL canvas Celery deliveries"

    def __str__(self):
        return f"{self.task_id}: {self.deliveries}"


def translations_placeholder():
    test = _("gvsigol_plugin_geoetl manual title")
    test = _("gvsigol_plugin_geoetl manual desc")
import datetime
import logging
import shutil

from odoo import api, fields, models
from odoo.exceptions import UserError

from ..common import os
from ..container import docker_pull, docker_run, docker_state, docker_stop

_logger = logging.getLogger(__name__)


class WorkloadResources(models.AbstractModel):
    _name = 'runbot.workload.resources'
    _description = 'Workload resources'

    cpu_request = fields.Float('CPU request', help='CPUs reserved on the host for placement')
    cpu_max = fields.Float('CPU max', help='Maximum CPUs usable by the container (cgroup quota), 0 for the default')
    mem_request = fields.Float('Memory request (GiB)', help='Memory reserved on the host while running as a service (idle running build, dev container)')
    mem_max = fields.Float('Memory max (GiB)', help='Memory limit of the container, reserved on the host while testing')


class WorkloadCategory(models.Model):
    _name = 'runbot.workload.category'
    _description = 'Workload category'
    _order = 'name'

    name = fields.Char('Name', required=True)
    code = fields.Char('Code', required=True)
    stop_after = fields.Integer('Stop after (minutes)', help='Stop services without activity for this duration, 0 to disable')
    archive_after = fields.Integer('Archive after (hours)', help='Archive stopped services after this duration, 0 to disable')

    _code_unique = models.Constraint('unique (code)', 'Workload category code must be unique')

    @api.model
    def _get(self, code):
        return self.search([('code', '=', code)], limit=1)


class DevContainer(models.Model):
    _name = 'runbot.dev.container'
    _description = 'Dev container'
    _inherit = ['runbot.workload.resources']
    _order = 'id desc'

    name = fields.Char('Name', required=True)
    user_id = fields.Many2one('res.users', 'Owner', required=True, default=lambda self: self.env.user)
    dockerfile_id = fields.Many2one('runbot.dockerfile', 'Dockerfile', required=True)
    command = fields.Char(
        'Command', required=True, default='sleep infinity',
        help='Command started in the container. A service listening on port 8069 is reachable through the container url.')
    category_id = fields.Many2one(
        'runbot.workload.category', 'Category', required=True,
        default=lambda self: self.env['runbot.workload.category']._get('dev_container'))
    state = fields.Selection([
        ('pending', 'Pending'),
        ('running', 'Running'),
        ('stopped', 'Stopped'),
        ('archived', 'Archived'),
    ], default='pending', required=True, index=True)
    requested_action = fields.Selection([('stop', 'Stop'), ('archive', 'Archive')])
    host = fields.Char('Host name', index=True)
    port = fields.Integer('Port')
    start_date = fields.Datetime('Start date')
    stop_date = fields.Datetime('Stop date')
    archive_path = fields.Char('Archive', readonly=True)
    container_name = fields.Char(compute='_compute_container_name')
    url = fields.Char('Url', compute='_compute_url')

    def _compute_container_name(self):
        for container in self:
            container.container_name = f'dev-{container.id:05d}' if container.id else False

    @api.depends('state', 'host')
    def _compute_url(self):
        use_ssl = self.env['ir.config_parameter'].sudo().get_param('runbot.use_ssl', default=True)
        scheme = 'https' if use_ssl else 'http'
        for container in self:
            container.url = f'{scheme}://{container.container_name}.{container.host}' if container.state == 'running' else False

    def _path(self, *paths):
        self.ensure_one()
        return self.env['runbot.runbot']._path('devcontainer', self.container_name, *paths)

    # actions

    def action_start(self):
        for container in self:
            if container.state == 'stopped':
                container.write({'state': 'pending', 'requested_action': False})
            elif container.state == 'archived':
                container.write({'state': 'pending', 'requested_action': False, 'host': False})

    def action_stop(self):
        self.filtered(lambda c: c.state == 'running').requested_action = 'stop'

    def action_archive(self):
        self.filtered(lambda c: c.state in ('running', 'stopped')).requested_action = 'archive'

    def unlink(self):
        if self.filtered(lambda c: c.state != 'archived' and c.host):
            raise UserError('Archive dev containers before deleting them')
        for container in self:
            if container.archive_path and os.path.exists(container.archive_path):
                os.remove(container.archive_path)
        return super().unlink()

    # host side scheduling

    def _schedule(self):
        """Process one container on its host, returns True if something changed"""
        self.ensure_one()
        if self.host != self.env['runbot.host']._get_current_name():
            return False
        if self.state == 'pending':
            self._start()
            return True
        if self.state == 'running':
            container_state = docker_state(self.container_name, self._path())
            if self.requested_action in ('stop', 'archive') or self._is_idle():
                docker_stop(self.container_name, self._path())
                self._set_stopped()
                return True
            started_since = (fields.Datetime.now() - self.start_date).total_seconds() if self.start_date else 0
            if container_state in ('END', 'VOID') or (container_state in ('GHOST', 'UNKNOWN') and started_since > 60):
                _logger.info('Dev container %s is not running anymore (%s)', self.container_name, container_state)
                self._set_stopped()
                return True
            return False
        if self.state == 'stopped':
            archive_after = self.category_id.archive_after
            stopped_since = fields.Datetime.now() - (self.stop_date or fields.Datetime.now())
            if self.requested_action == 'archive' or (archive_after and stopped_since > datetime.timedelta(hours=archive_after)):
                self._archive()
                return True
        return False

    def _set_stopped(self):
        self.write({
            'state': 'stopped',
            'stop_date': fields.Datetime.now(),
            'requested_action': 'archive' if self.requested_action == 'archive' else False,
        })

    def _is_idle(self):
        stop_after = self.category_id.stop_after
        if not stop_after:
            return False
        last_activity = self.env['runbot.runbot']._last_http_activity(self.container_name, self.start_date)
        return last_activity and last_activity < fields.Datetime.now() - datetime.timedelta(minutes=stop_after)

    def _start(self):
        runbot = self.env['runbot.runbot']
        path = self._path()
        try:
            if self.archive_path and not os.path.exists(path):
                _logger.info('Restoring dev container %s from %s', self.container_name, self.archive_path)
                runbot._restore_folder(self.archive_path, path)
            os.makedirs(self._path('logs'), exist_ok=True)
            image_tag = self.dockerfile_id.image_tag
            host = self.env['runbot.host']._get_current()
            docker_registry_url = host._get_docker_registry_url()
            if docker_registry_url and host.use_remote_docker_registry:
                result = docker_pull(f'{docker_registry_url}/{image_tag}')
                if result['success']:
                    result['image'].tag(image_tag)
            self.write({
                'port': self.env['runbot.build']._find_port(),
                'state': 'running',
                'start_date': fields.Datetime.now(),
                'requested_action': False,
            })
            self.env.flush_all()
            runbot._reload_nginx()
            docker_run(
                cmd=self.command,
                build_dir=path,
                log_path=self._path('logs', 'container.txt'),
                container_name=self.container_name,
                image_tag=image_tag,
                exposed_ports=[self.port],
                cpus=self.cpu_max or 0,
                memory=int(self.mem_max * 1024 ** 3) or None,
                env_variables=['RUNBOT_DEV_CONTAINER=1'],
                network_enabled=True,
                oom_score_adj=500,
            )
        except Exception:
            _logger.exception('Failed to start dev container %s', self.container_name)
            self._set_stopped()

    def _archive(self):
        archive = self.env['runbot.runbot']._archive_folder(self._path(), self.container_name)
        if not archive:
            _logger.warning('Cannot archive dev container %s, no archive path configured', self.container_name)
            self.requested_action = False
            return
        shutil.rmtree(self._path(), ignore_errors=True)
        self.write({
            'state': 'archived',
            'archive_path': archive,
            'host': False,
            'port': 0,
            'requested_action': False,
        })

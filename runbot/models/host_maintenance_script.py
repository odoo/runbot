import contextlib
import logging
from datetime import timedelta

import psycopg2.extensions
from passlib.context import CryptContext

from odoo import api, fields, models, tools
from odoo.exceptions import ValidationError
from odoo.tools.safe_eval import safe_eval, test_python_expr

from ..common import ReProxy

_logger = logging.getLogger(__name__)

CODE_DEFAULT = """# Available: env, host, get_db_cursor(database), _logger, datetime, dateutil, json, re, CryptContext
# get_db_cursor(database) opens a cursor on a runbot.database, inside the build container.
# Nothing is committed unless cr.commit() is called; always close the cursors.
# Define a `run` function returning a dict {'error': ..., 'result': ...}
# Example:
# def run():
#     errors = []
#     databases = env['runbot.build'].search([('local_state', '=', 'running'), ('host', '=', host.name)]).database_ids
#     for db in databases:
#         cr = None
#         try:
#             cr = get_db_cursor(db)
#             cr.execute("UPDATE res_users SET ... WHERE login = %s", ['admin'])
#             cr.commit()
#         except Exception as e:
#             errors.append(f'{db.name}: {e}')
#         finally:
#             if cr:
#                 cr.close()
#     return {'error': errors, 'result': f'{len(databases) - len(errors)} databases updated'}
"""


class MaintenanceCursor(psycopg2.extensions.cursor):

    @property
    def connection(self):
        raise AttributeError('The connection is not available in maintenance scripts')

    def commit(self):
        super().connection.commit()

    def rollback(self):
        super().connection.rollback()

    def close(self):
        cnx = super().connection
        if not cnx.closed:
            cnx.close()  # what was not committed is rolled back


def _to_text(value):
    if not value:
        return False
    if isinstance(value, (list, tuple)):
        return '\n'.join(str(item) for item in value)
    return str(value)


class HostMaintenanceScript(models.Model):
    _name = 'runbot.host.maintenance.script'
    _description = "Script to maintain the running builds databases"
    _inherit = 'mail.thread'

    name = fields.Char('Script name', required=True, tracking=True)
    active = fields.Boolean('Active', default=True, tracking=True)
    host_ids = fields.Many2many('runbot.host', string='Limit to hosts', help='Run on all builder hosts if empty')
    interval_minutes = fields.Integer('Interval (minutes)', default=60, required=True, tracking=True)
    python_code = fields.Text('Python code', tracking=True, default=CODE_DEFAULT)
    state_ids = fields.One2many('runbot.host.maintenance.script.state', 'script_id', string='Executions')

    @api.constrains('python_code')
    def _check_python_code(self):
        for script in self:
            msg = test_python_expr(expr=script.python_code.strip(), mode="exec")
            if msg:
                raise ValidationError(msg)

    @api.constrains('interval_minutes')
    def _check_interval_minutes(self):
        for script in self:
            if script.interval_minutes <= 0:
                raise ValidationError('The interval must be strictly positive')

    @api.model_create_multi
    def create(self, vals_list):
        res = super().create(vals_list)
        self.env.registry.clear_cache()
        return res

    def write(self, values):
        res = super().write(values)
        self.env.registry.clear_cache()
        return res

    def unlink(self):
        res = super().unlink()
        self.env.registry.clear_cache()
        return res

    @tools.ormcache('host_id')
    def _get_schedule(self, host_id):
        """Return ((script_id, next_run), ...) for the active scripts of the host.
        next_run is False if the script never ran on the host.
        Cleared when a script or a state is modified."""
        scripts = self.search(['|', ('host_ids', '=', False), ('host_ids', 'in', [host_id])])
        states = self.env['runbot.host.maintenance.script.state'].search([('host_id', '=', host_id), ('script_id', 'in', scripts.ids)])
        last_runs = {state.script_id.id: state.last_run for state in states}
        return tuple(
            (script.id, last_runs[script.id] + timedelta(minutes=script.interval_minutes) if last_runs.get(script.id) else False)
            for script in scripts
        )

    def _make_python_ctx(self, host, get_db_cursor):
        return {
            'env': host.env,
            'host': host,
            'get_db_cursor': get_db_cursor,
            '_logger': _logger,
            'datetime': tools.safe_eval.datetime,
            'dateutil': tools.safe_eval.dateutil,
            'json': tools.safe_eval.json,
            're': ReProxy,
            'CryptContext': CryptContext,
        }

    def _run_python(self, host):
        """Run the script, return the `error` and `result` returned by its `run`
        function, as text.
        The cursors left open by the script are closed (without commit)."""
        self.ensure_one()
        with contextlib.ExitStack() as stack:
            def get_db_cursor(database):
                cnx = database.build_id._pg_container_connect(database.name)
                stack.callback(cnx.close)
                return cnx.cursor(cursor_factory=MaintenanceCursor)

            eval_ctx = self._make_python_ctx(host, get_db_cursor)
            safe_eval(self.python_code.strip(), eval_ctx, mode="exec")
            run = eval_ctx.get('run')
            output = run() if callable(run) else None
            if output is None:
                output = {}
            if not isinstance(output, dict):
                raise ValueError(f'run must return a dict with error and result keys, got {type(output).__name__}')
            return {'error': _to_text(output.get('error')), 'result': _to_text(output.get('result'))}


class HostMaintenanceScriptState(models.Model):
    _name = 'runbot.host.maintenance.script.state'
    _description = "Last execution of a host maintenance script on a host"

    script_id = fields.Many2one('runbot.host.maintenance.script', required=True, index=True, ondelete='cascade')
    host_id = fields.Many2one('runbot.host', required=True, ondelete='cascade')
    last_run = fields.Datetime('Last run')
    last_error = fields.Text('Last error')
    last_result = fields.Text('Last result')

    _script_host_unique = models.Constraint(
        'unique (script_id,host_id)',
        "Only one state per script and host",
    )

    # the states are part of HostMaintenanceScript._get_schedule
    @api.model_create_multi
    def create(self, vals_list):
        res = super().create(vals_list)
        self.env.registry.clear_cache()
        return res

    def write(self, values):
        res = super().write(values)
        self.env.registry.clear_cache()
        return res

    def unlink(self):
        res = super().unlink()
        self.env.registry.clear_cache()
        return res

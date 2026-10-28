from unittest.mock import MagicMock

from odoo.tools import mute_logger

from ..models.host_maintenance_script import MaintenanceCursor
from .common import RunbotCase


class TestHostMaintenanceScript(RunbotCase):

    def setUp(self):
        super().setUp()
        self.host = self.env['runbot.host'].create({'name': 'test_host'})
        self.build = self.Build.create({
            'params_id': self.base_params.id,
            'port': '1234',
            'host': self.host.name,
            'local_state': 'running',
        })
        self.db_ok = self.env['runbot.database'].create({'build_id': self.build.id, 'name': f'{self.build.dest}-all'})
        self.db_bad = self.env['runbot.database'].create({'build_id': self.build.id, 'name': f'{self.build.dest}-bad'})

        self.connections = {}

        def pg_container_connect(build, db_name):
            cnx = MagicMock()
            cnx.closed = False

            def close():
                cnx.closed = True
            cnx.close.side_effect = close
            self.connections[db_name] = cnx
            return cnx

        self.patch(type(self.build), '_pg_container_connect', pg_container_connect)

    def _create_script(self, code):
        return self.env['runbot.host.maintenance.script'].create({
            'name': 'Reset',
            'interval_minutes': 10,
            'python_code': code,
        })

    def _cursor(self, db_name):
        return self.connections[db_name].cursor.return_value

    def _executed(self, db_name):
        return [c.args[0] for c in self._cursor(db_name).execute.call_args_list]

    def test_maintenance_script_errors_by_database(self):
        script = self._create_script("""
def run():
    errors = []
    databases = env['runbot.build'].search([('local_state', '=', 'running'), ('host', '=', host.name)]).database_ids
    for db in databases:
        cr = None
        try:
            cr = get_db_cursor(db)
            cr.execute('UPDATE res_users SET active = true')
            if db.name.endswith('-bad'):
                raise Exception('boom')
            cr.commit()
        except Exception as e:
            errors.append(f'{db.name}: {e}')
        finally:
            if cr:
                cr.close()
    return {'error': errors, 'result': f'{len(databases) - len(errors)} databases updated'}
""")
        self.env['runbot.runbot']._run_maintenance_scripts(self.host)

        # executed on each running database, the failing one does not prevent the commit of the others
        self.assertEqual(set(self.connections), {self.db_ok.name, self.db_bad.name})
        for db_name in self.connections:
            self.assertIn('UPDATE res_users SET active = true', self._executed(db_name))
            self.connections[db_name].cursor.assert_called_once_with(cursor_factory=MaintenanceCursor)
            self._cursor(db_name).close.assert_called_once()
            self.assertTrue(self.connections[db_name].closed)
        self._cursor(self.db_ok.name).commit.assert_called_once()
        self._cursor(self.db_bad.name).commit.assert_not_called()
        self.assertEqual(script.state_ids.host_id, self.host)
        self.assertTrue(script.state_ids.last_run)
        self.assertEqual(script.state_ids.last_error, f'{self.db_bad.name}: boom')
        self.assertEqual(script.state_ids.last_result, '1 databases updated')

        # not executed again before the interval
        self.connections.clear()
        self.env['runbot.runbot']._run_maintenance_scripts(self.host)
        self.assertFalse(self.connections)

        # scripts limited to another host are not executed
        script.host_ids = self.env['runbot.host'].create({'name': 'other_host'})
        script.state_ids.last_run = False
        self.env['runbot.runbot']._run_maintenance_scripts(self.host)
        self.assertFalse(self.connections)

    def test_maintenance_script_unclosed_cursors(self):
        # cursors left open are closed without commit, also when the script fails
        script = self._create_script("""
for db in env['runbot.build'].search([('local_state', '=', 'running'), ('host', '=', host.name)]).database_ids:
    get_db_cursor(db).execute('DELETE FROM res_users')
raise Exception('boom')
""")
        with mute_logger('odoo.addons.runbot.models.runbot'):
            self.env['runbot.runbot']._run_maintenance_scripts(self.host)

        self.assertEqual(set(self.connections), {self.db_ok.name, self.db_bad.name})
        for db_name, cnx in self.connections.items():
            self._cursor(db_name).commit.assert_not_called()
            self.assertTrue(cnx.closed)
        self.assertEqual(script.state_ids.last_error, "Exception('boom')")
        self.assertFalse(script.state_ids.last_result)

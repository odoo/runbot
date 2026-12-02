# -*- coding: utf-8 -*-
import datetime

from unittest.mock import patch

from odoo import fields
from odoo.tests import tagged
from odoo.exceptions import UserError, ValidationError
from .common import RunbotCase, RunbotCaseMinimalSetup


def rev_parse(repo, branch_name):
    """
    simulate a rev parse by returning a fake hash of form
    'rp_odoo-dev/enterprise_saas-12.2__head'
    should be overwitten if a pr head should match a branch head
    """
    head_hash = 'rp_%s_%s_head' % (repo.name.split(':')[1], branch_name.split('/')[-1])
    return head_hash


@tagged('-at_install', 'post_install')
class TestBuildParams(RunbotCaseMinimalSetup):

    def setUp(self):
        super(TestBuildParams, self).setUp()

    def test_params(self):

        server_commit = self.Commit.create({
            'name': 'dfdfcfcf0000ffffffffffffffffffffffffffff',
            'tree_hash': '0dfdfcfcf0000fffffffffffffffffffffffffff',
            'repo_id': self.repo_odoo.id
        })

        params = self.BuildParameters.create({
            'version_id': self.version_13.id,
            'project_id': self.project.id,
            'config_id': self.default_config.id,
            'commit_link_ids': [
                (0, 0, {'commit_id': server_commit.id})
            ],
            'config_data': {'foo': 'bar'}
        })

        # test that when the same params does not create a new record
        same_params = self.BuildParameters.create({
            'version_id': self.version_13.id,
            'project_id': self.project.id,
            'config_id': self.default_config.id,
            'commit_link_ids': [
                (0, 0, {'commit_id': server_commit.id})
            ],
            'config_data': {'foo': 'bar'}
        })

        self.assertEqual(params.fingerprint, same_params.fingerprint)
        self.assertEqual(params.id, same_params.id)

        # Test that a copied param without changes does not create a new record
        copied_params = params.copy()
        self.assertEqual(copied_params.id, params.id)

        # Test copy with a parameter change
        other_commit = self.Commit.create({
            'name': 'deadbeef0000ffffffffffffffffffffffffffff',
            'tree_hash': '0',
            'repo_id': self.repo_odoo.id
        })

        copied_params = params.copy({
            'commit_link_ids': [
                (0, 0, {'commit_id': other_commit.id})
            ]
        })
        self.assertNotEqual(copied_params.id, params.id)

    def test_trigger_build_config(self):
        """Test that a build gets the build config from the trigger"""
        self.additionnal_setup()
        self.start_patchers()

        self.trigger_server.description = expected_description = "A nice trigger description"

        # A commit is found on the dev remote
        branch_a_name = 'master-test-something'
        self.push_commit(self.remote_odoo_dev, branch_a_name, 'nice subject', sha='d0d0caca')

        # batch preparation
        self.repo_odoo._update_batches()

        # prepare last_batch
        bundle = self.env['runbot.bundle'].search([('name', '=', branch_a_name), ('project_id', '=', self.project.id)])
        bundle.last_batch._process()
        build_slot = bundle.last_batch.slot_ids.filtered(lambda rec: rec.trigger_id == self.trigger_server)
        self.assertEqual(build_slot.build_id.params_id.config_id, self.trigger_server.config_id)
        self.assertEqual(build_slot.build_id.description, expected_description, "A build description should reflect the trigger description")

    def test_custom_trigger_config(self):
        """Test that a bundle with a custom trigger creates a build with appropriate config"""
        self.additionnal_setup()
        self.start_patchers()

        # A commit is found on the dev remote
        branch_a_name = 'master-test-something'
        self.push_commit(self.remote_odoo_dev, branch_a_name, 'nice subject', sha='d0d0caca')
        # batch preparation
        self.repo_odoo.project_id.process_delay = 10
        self.repo_odoo._update_batches()

        # create a custom config and a new trigger
        custom_config = self.env['runbot.build.config'].create({'name': 'A Custom Config'})

        # create a custom trigger for the bundle
        bundle = self.Bundle.search([('name', '=', branch_a_name), ('project_id', '=', self.project.id)])

        # create a custom trigger with the custom config linked to the bundle
        self.env['runbot.bundle.trigger.custom'].create({
            'trigger_id': self.trigger_server.id,
            'bundle_id': bundle.id,
            'config_id': custom_config.id
        })

        self.repo_odoo.project_id.process_delay = 0
        bundle.last_batch._process()
        build_slot = bundle.last_batch.slot_ids.filtered(lambda rec: rec.trigger_id == self.trigger_server)
        self.assertEqual(build_slot.build_id.params_id.config_id, custom_config)

        # Test custom trigger if targetting non base bundle
        branch_b_name = 'master-test-something-other-thing'
        self.push_commit(self.remote_odoo_dev, branch_b_name, 'Subject', sha='d0d0abab')
        self.repo_odoo.project_id.process_delay = 10
        self.repo_odoo._update_batches()
        bundle_b = self.Bundle.search([('name', '=', branch_b_name), ('project_id', '=', self.project.id)])
        bundle_b.write({
            'branch_ids': [(0, 0, {
                'name': '1',
                'is_pr': True,
                'pull_head_remote_id': self.remote_odoo.id,
                'pull_head_name': f'remote:{branch_b_name}',
                'target_branch_name': bundle.name,
                'remote_id': self.remote_odoo.id,
            })]
        })
        self.assertEqual(bundle.all_trigger_custom_ids, bundle_b.all_trigger_custom_ids)
        self.repo_odoo.project_id.process_delay = 0
        bundle_b.last_batch._process()
        build_slot = bundle_b.last_batch.slot_ids.filtered(lambda rec: rec.trigger_id == self.trigger_server)
        self.assertEqual(build_slot.build_id.params_id.config_id, custom_config)

    def test_trigger_dependency(self):
        self.start_patchers()
        self.additionnal_setup()
        self.assertEqual(self.project.trigger_ids, self.trigger_server | self.trigger_addons)
        minimal_config = self.env['runbot.build.config'].create({'name': 'Minimal Check'})
        other_triggers = self.project.trigger_ids
        self.assertEqual(other_triggers.mapped('name'), ['Server trigger', 'Addons trigger'])
        trigger_minimal_check = self.Trigger.create({
            'sequence': 0,
            'name': 'minimal_check',
            'repo_ids': [(4, self.repo_enterprise.id), (4, self.repo_odoo.id)],
            'config_id': minimal_config.id,
            'project_id': self.project.id,
            'starts_before_ids': other_triggers.ids,
        })
        self.assertEqual(self.trigger_server.starts_after_ids, trigger_minimal_check)
        self.assertEqual(self.trigger_addons.starts_after_ids, trigger_minimal_check)

        branch_a_name = 'master-test-something'
        self.push_commit(self.remote_odoo_dev, branch_a_name, 'nice subject', sha='d0d0caca')
        self.repo_odoo._update_batches()
        bundle = self.Bundle.search([('name', '=', branch_a_name), ('project_id', '=', self.project.id)])
        batch = bundle.last_batch
        batch._process()
        self.assertEqual(batch.slot_ids.mapped('trigger_id.name'), ['minimal_check', 'Server trigger', 'Addons trigger'], 'All three slot should have been created')
        minimal_check_build = batch.slot_ids.build_id
        self.assertEqual(len(minimal_check_build), 1, 'Only minimal check should have started')
        self.assertEqual(minimal_check_build.trigger_id.name, 'minimal_check', 'Only minimal check should have started')

        with self.env.cr.savepoint() as sp:
            minimal_check_build.local_result = 'ko'
            minimal_check_build.local_state = 'done'
            batch._process()
            all_builds = batch.slot_ids.build_id
            self.assertEqual(len(all_builds), 1, 'Only minimal check should have started')
            self.assertEqual(batch.state, 'done')
            sp.rollback()

        with self.env.cr.savepoint() as sp:
            # same failure, but the dependant trigger opts in to start anyway
            self.trigger_server.starts_after_failure = True
            minimal_check_build.local_result = 'ko'
            minimal_check_build.local_state = 'done'
            batch._process()
            all_builds = batch.slot_ids.build_id
            self.assertEqual(
                all_builds.trigger_id.mapped('name'),
                ['minimal_check', 'Server trigger'],
                'Server trigger should have started despite the failed dependency',
            )
            self.assertEqual(all_builds.mapped('local_state'), ['done', 'pending'])
            self.assertEqual(batch.state, 'ready')
            sp.rollback()

        minimal_check_build.local_result = 'ok'
        minimal_check_build.local_state = 'done'
        batch._process()
        all_builds = batch.slot_ids.build_id

        self.assertEqual(
            all_builds.trigger_id.mapped('name'),
            ['minimal_check', 'Server trigger'],
            'Other builds should have started (server only since addons was not updated)',
        )
        self.assertEqual(batch.state, 'ready')
        self.assertEqual(all_builds.mapped('local_state'), ['done', 'pending'])
        server_builds = all_builds[1]
        server_builds.local_result = 'ok'
        server_builds.local_state = 'done'
        batch._process()
        self.assertEqual(batch.state, 'done')

    def test_trigger_config_data(self):
        """Test that a config_data on the trigger is given to the build"""
        self.additionnal_setup()
        self.start_patchers()

        # A commit is found on the dev remote
        branch_a_name = 'master-test-something'
        self.push_commit(self.remote_odoo_dev, branch_a_name, 'nice subject', sha='d0d0caca')
        # batch preparation
        self.repo_odoo.project_id.process_delay = 10
        self.repo_odoo._update_batches()

        # set config data on the trigger
        self.trigger_server.config_data = {'moc_var': 'bar'}

        # create a custom trigger for the bundle
        bundle = self.Bundle.search([('name', '=', branch_a_name), ('project_id', '=', self.project.id)])

        self.repo_odoo.project_id.process_delay = 0
        bundle.last_batch._process()
        build_slot = bundle.last_batch.slot_ids.filtered(lambda rec: rec.trigger_id == self.trigger_server)
        self.assertIn(
            'moc_var', build_slot.params_id.config_data
        )
        self.assertEqual('bar', build_slot.params_id.config_data['moc_var'])

    def test_trigger_config_data_custom_trigger(self):
        """Test that a config_data on a custom trigger overrides the config_data on the trigger"""
        self.additionnal_setup()
        self.start_patchers()

        # A commit is found on the dev remote
        branch_a_name = 'master-test-something'
        self.push_commit(self.remote_odoo_dev, branch_a_name, 'nice subject', sha='d0d0caca')
        # batch preparation
        self.repo_odoo.project_id.process_delay = 10
        self.repo_odoo._update_batches()

        # set config data on the trigger
        self.trigger_server.config_data = {'moc_var': 'bar'}

        # create a custom trigger for the bundle
        bundle = self.Bundle.search([('name', '=', branch_a_name), ('project_id', '=', self.project.id)])

        # create a custom trigger with the custom config linked to the bundle
        self.env['runbot.bundle.trigger.custom'].create({
            'trigger_id': self.trigger_server.id,
            'bundle_id': bundle.id,
            'config_data': {'moc_var': 'foo'},
        })

        self.repo_odoo.project_id.process_delay = 0
        bundle.last_batch._process()
        build_slot = bundle.last_batch.slot_ids.filtered(lambda rec: rec.trigger_id == self.trigger_server)
        self.assertIn(
            'moc_var', build_slot.params_id.config_data
        )
        self.assertEqual('foo', build_slot.params_id.config_data['moc_var'])

class TestBuildResult(RunbotCase):

    def setUp(self):
        super(TestBuildResult, self).setUp()

        self.server_commit = self.Commit.create({
            'name': 'dfdfcfcf0000ffffffffffffffffffffffffffff',
            'tree_hash': '0dfdfcfcf0000fffffffffffffffffffffffffff',
            'repo_id': self.repo_odoo.id
        })

        self.addons_commit = self.Commit.create({
            'name': 'd0d0caca0000ffffffffffffffffffffffffffff',
            'tree_hash': '0d0d0caca0000fffffffffffffffffffffffffff',
            'repo_id': self.repo_enterprise.id,
        })

        self.server_params = self.base_params.copy({'commit_link_ids': [
            (0, 0, {'commit_id': self.server_commit.id})
        ]})

        self.addons_params = self.base_params.copy({'commit_link_ids': [
            (0, 0, {'commit_id': self.server_commit.id}),
            (0, 0, {'commit_id': self.addons_commit.id})
        ]})

        self.start_patcher('find_patcher', 'odoo.addons.runbot.common.find', 0)

    def test_base_fields(self):

        build = self.Build.create({
            'params_id': self.server_params.id,
            'port': '1234'
        })

        self.assertEqual(build.dest, '%05d-13-0' % build.id)

        other = self.Build.create({
            'params_id': self.server_params.id,
            'local_result': 'ko'
        })

        other.write({'local_result': 'ok'})
        self.assertEqual(other.local_result, 'ko')

        # test a bulk write, that one cannot change from 'ko' to 'ok'
        builds = self.Build.browse([build.id, other.id])
        with self.assertRaises(ValidationError):
            builds.write({'local_result': 'warn'})
        # self.assertEqual(build.local_result, 'warn')
        # self.assertEqual(other.local_result, 'ko')


    def test_markdown_description(self):
        build = self.Build.create({
            'params_id': self.server_params.id,
            'description': 'A nice **description**'
        })
        self.assertEqual(build.md_description, 'A nice <strong>description</strong>')

        build.description = "<script>console.log(foo)</script>"
        self.assertEqual(build.md_description, "&lt;script&gt;console.log(foo)&lt;/script&gt;")

    @patch('odoo.addons.runbot.models.build.BuildResult._get_available_modules')
    def test_filter_modules(self, mock_get_available_modules):
        """ test module filtering """

        self.addons_params.trigger_id = self.trigger_addons

        build = self.Build.create({
            'params_id': self.addons_params.id,
        })

        mock_get_available_modules.return_value = {
            self.repo_odoo: ['good_module', 'bad_module', 'other_good', 'l10n_be', 'hw_foo', 'hwgood', 'hw_explicit'],
            self.repo_enterprise: ['other_mod_1', 'other_mod_2'],
        }

        self.repo_odoo.modules = '-bad_module,-hw_*,hw_explicit,-l10n_*'

        self.repo_enterprise.modules = False  # no filter, should not crash

        modules_to_test = build._get_modules_to_test(modules_patterns='')
        self.assertEqual(modules_to_test, sorted(['good_module', 'hwgood', 'other_good', 'hw_explicit', 'other_mod_1', 'other_mod_2']))

        self.repo_enterprise.modules = '-*'

        modules_to_test = build._get_modules_to_test(modules_patterns='')
        self.assertEqual(modules_to_test, sorted(['good_module', 'hwgood', 'other_good', 'hw_explicit']))

        modules_to_test = build._get_modules_to_test(modules_patterns='-*, l10n_be')
        self.assertEqual(modules_to_test, sorted(['l10n_be']))
        modules_to_test = build._get_modules_to_test(modules_patterns='l10n_be')
        self.assertEqual(modules_to_test, sorted(['good_module', 'hwgood', 'other_good', 'hw_explicit', 'l10n_be']))
        # star to get all available mods
        modules_to_test = build._get_modules_to_test(modules_patterns='*, -hw_*, hw_explicit')
        self.assertEqual(modules_to_test, sorted(['good_module', 'bad_module', 'other_good', 'l10n_be', 'hwgood', 'hw_explicit', 'other_mod_1', 'other_mod_2']))

        self.env['runbot.module.filter'].create([{
            'trigger_id': self.trigger_addons.id,
            'repo_id': self.repo_odoo.id,
            'modules': '-*',
        }, {
            'trigger_id': self.trigger_addons.id,
            'repo_id': self.repo_enterprise.id,
            'modules': '*',
        }, {
            'trigger_id': self.trigger_addons.id,
            'repo_id': self.repo_enterprise.id,
            'modules': '-other_mod_1',
        }])
        modules_to_test = build._get_modules_to_test(modules_patterns='')

        self.assertEqual(modules_to_test, sorted(['other_mod_2']))

    def test_build_cmd_log_config(self):
        """ test that the log_config parameter is set in the .odoorc file """
        build = self.Build.create({
            'params_id': self.server_params.id,
        })
        cmd = build._cmd(py_version=3)
        self.assertIn('log_config = /data/build/logconfig.json', cmd.get_config())

    def test_build_cmd_custom_pre_post(self):
        """ test that the log_config parameter is set in the .odoorc file """
        custom_pre = ['pip install something:someversion'.split()]
        custom_post = ["psql -l > database list".split()]
        self.server_params.config_data = {
            'pres': [custom_pre],
            'posts': [custom_post],
        }
        self.env.flush_all()
        build = self.Build.create({
            'params_id': self.server_params.id,
        })
        cmd = build._cmd(py_version=3)
        self.assertIn(['python3', '-m', 'pip', 'install', '--progress-bar', 'off', '-r', 'odoo/requirements.txt'], cmd.pres)
        self.assertIn(custom_pre, cmd.pres)
        self.assertIn(custom_post, cmd.posts)


    def test_build_cmd_server_path_no_dep(self):
        """ test that the server path and addons path """
        build = self.Build.create({
            'params_id': self.server_params.id,
        })
        cmd = build._cmd(py_version=3)
        self.assertEqual('python3', cmd[0])
        self.assertEqual('odoo/server.py', cmd[1])
        self.assertIn('--addons-path', cmd)
        # TODO fix the _get_addons_path and/or _docker_source_folder
        # addons_path_pos = cmd.index('--addons-path') + 1
        # self.assertEqual(cmd[addons_path_pos], 'bar/addons,bar/core/addons')

    def test_build_cmd_server_path_with_dep(self):
        """ test that the server path and addons path are correct"""

        def is_file(file):
            self.assertIn(file, [
                self.env['runbot.runbot']._path('sources/enterprise/0d0d0caca0000fffffffffffffffffffffffffff/requirements.txt'),
                self.env['runbot.runbot']._path('sources/odoo/0dfdfcfcf0000fffffffffffffffffffffffffff/requirements.txt'),
                self.env['runbot.runbot']._path('sources/odoo/0dfdfcfcf0000fffffffffffffffffffffffffff/server.py'),
                self.env['runbot.runbot']._path('sources/odoo/0dfdfcfcf0000fffffffffffffffffffffffffff/odoo/tools/config.py'),
                self.env['runbot.runbot']._path('sources/odoo/0dfdfcfcf0000fffffffffffffffffffffffffff/odoo/sql_db.py'),
            ])
            return file != self.env['runbot.runbot']._path('static/sources/enterprise/0d0d0caca0000fffffffffffffffffffffffffff/requirements.txt')

        def is_dir(file):
            paths = [
                'sources/odoo/0dfdfcfcf0000fffffffffffffffffffffffffff/addons',
                'sources/odoo/0dfdfcfcf0000fffffffffffffffffffffffffff/core/addons',
                'sources/enterprise/0d0d0caca0000fffffffffffffffffffffffffff'
            ]
            self.assertTrue(any([path in file for path in paths]))  # checking that addons path existence check looks ok
            return True

        self.patchers['isfile'].side_effect = is_file
        self.patchers['isdir'].side_effect = is_dir

        build = self.Build.create({
            'params_id': self.addons_params.id,
        })

        cmd = build._cmd(py_version=3)
        self.assertIn('--addons-path', cmd)
        addons_path_pos = cmd.index('--addons-path') + 1
        self.assertEqual(cmd[addons_path_pos], 'odoo/addons,odoo/core/addons,enterprise')
        self.assertEqual('odoo/server.py', cmd[1])
        self.assertEqual('python3', cmd[0])

    def test_build_gc_date(self):
        """ test build gc date and gc_delay"""
        build = self.Build.create({
            'params_id': self.server_params.id,
            'local_state': 'done'
        })

        child_build = self.Build.create({
            'params_id': self.server_params.id,
            'parent_id': build.id,
            'local_state': 'done',
        })

        # verify that the gc_day is set 30 days later (29 days since we should be a few microseconds later)
        delta = fields.Datetime.from_string(build.gc_date) - datetime.datetime.now()
        self.assertEqual(delta.days, 29)
        child_delta = fields.Datetime.from_string(child_build.gc_date) - datetime.datetime.now()
        self.assertEqual(child_delta.days, 14)

        # Keep child build ten days more
        child_build.gc_delay = 10
        child_delta = fields.Datetime.from_string(child_build.gc_date) - datetime.datetime.now()
        self.assertEqual(child_delta.days, 24)

        # test the gc filter used by _local_cleanup
        self.assertEqual(list(build._filter_to_clean([build.dest], label='workspace')), [])
        build.job_end = datetime.datetime.now() - datetime.timedelta(days=31)
        self.assertEqual(list(build._filter_to_clean([build.dest], label='workspace')), [build.dest])

    @patch('odoo.addons.runbot.models.build._logger')
    def test_build_skip(self, mock_logger):
        """test build is skipped"""
        build = self.Build.create({
            'params_id': self.server_params.id,
            'port': '1234',
        })
        build._skip()
        self.assertEqual(build.local_state, 'done')
        self.assertEqual(build.local_result, 'skipped')

        other_build = self.Build.create({
            'params_id': self.server_params.id,
            'port': '1234',
        })
        other_build._skip(reason='A good reason')
        self.assertEqual(other_build.local_state, 'done')
        self.assertEqual(other_build.local_result, 'skipped')
        log_first_part = '%s skip %%s' % (other_build.dest)
        mock_logger.info.assert_called_with(log_first_part, 'A good reason')

    def test_children(self):
        build1 = self.Build.create({
            'params_id': self.server_params.id,
        })
        self.assertEqual('pending', build1.global_state)

        build1.local_state = 'testing'
        self.assertEqual('testing', build1.global_state)

        build1_1 = self.Build.create({
            'params_id': self.server_params.id,
            'parent_id': build1.id,
        })
        build1_2 = self.Build.create({
            'params_id': self.server_params.id,
            'parent_id': build1.id,
        })
        self.assertEqual('testing', build1.global_state)
        self.assertEqual('pending', build1_1.global_state)
        self.assertEqual('pending', build1_2.global_state)

        build1_1.local_state = 'testing'
        self.assertEqual('testing', build1.global_state)
        self.assertEqual('testing', build1_1.global_state)
        self.assertEqual('pending', build1_2.global_state)

        build1_1_1 = self.Build.create({
            'params_id': self.server_params.id,
            'parent_id': build1_1.id,
        })
        build1_1_2 = self.Build.create({
            'params_id': self.server_params.id,
            'parent_id': build1_1.id,
        })

        self.assertEqual('testing', build1.global_state)
        self.assertEqual('testing', build1_1.global_state)
        self.assertEqual('pending', build1_2.global_state)
        self.assertEqual('pending', build1_1_1.global_state)
        self.assertEqual('pending', build1_1_2.global_state)

        build1_2.flush_recordset()
        expected = """ UPDATE "runbot_build"
                    SET "global_state" = "__tmp"."global_state"::VARCHAR, "local_state" = "__tmp"."local_state"::VARCHAR, "write_date" = "__tmp"."write_date"::timestamp, "write_uid" = "__tmp"."write_uid"::int4
                    FROM (VALUES %s) AS "__tmp"("id", "global_state", "local_state", "write_date", "write_uid")
                    WHERE "runbot_build"."id" = "__tmp"."id" """

        with self.assertQueries([expected]):
            build1_2.local_state = "testing"
            build1_2.flush_recordset()

        self.assertEqual('testing', build1.global_state)
        self.assertEqual('testing', build1_2.global_state)

        with self.assertQueries([]):  # no change should be triggered
            build1_2.local_state = "testing"

        # with self.assertQueries(['''UPDATE "runbot_build" SET "global_state"=%s,"local_state"=%s,"write_date"=%s,"write_uid"=%s WHERE id IN %s''']):
        build1.local_state = 'done'
        build1.flush_recordset()

        self.assertEqual('waiting', build1.global_state)
        self.assertEqual('testing', build1_1.global_state)

        # with self.assertQueries([]): # write the same value, no update should be triggered
        build1.local_state = 'done'
        build1.flush_recordset()

        build1_1.local_state = 'done'

        self.assertEqual('waiting', build1.global_state)
        self.assertEqual('waiting', build1_1.global_state)
        self.assertEqual('testing', build1_2.global_state)
        self.assertEqual('pending', build1_1_1.global_state)
        self.assertEqual('pending', build1_1_2.global_state)

        build1_1_1.local_state = 'testing'

        self.assertEqual('waiting', build1.global_state)
        self.assertEqual('waiting', build1_1.global_state)
        self.assertEqual('testing', build1_2.global_state)
        self.assertEqual('testing', build1_1_1.global_state)
        self.assertEqual('pending', build1_1_2.global_state)

        with self.assertQueries([]):
            build1_2.local_state = 'testing'

        self.assertEqual('waiting', build1.global_state)
        self.assertEqual('waiting', build1_1.global_state)
        self.assertEqual('testing', build1_2.global_state)
        self.assertEqual('testing', build1_1_1.global_state)
        self.assertEqual('pending', build1_1_2.global_state)

        build1_2.local_state = 'done'
        build1_1_1.local_state = 'done'
        build1_1_2.local_state = 'testing'

        self.assertEqual('waiting', build1.global_state)
        self.assertEqual('waiting', build1_1.global_state)
        self.assertEqual('done', build1_2.global_state)
        self.assertEqual('done', build1_1_1.global_state)
        self.assertEqual('testing', build1_1_2.global_state)

        build1_1_2.local_state = 'done'

        # simulate scheduler ran
        build1_1._update_globals()
        build1_2._update_globals()
        build1._update_globals()

        self.assertEqual('done', build1.global_state)
        self.assertEqual('done', build1_1.global_state)
        self.assertEqual('done', build1_2.global_state)
        self.assertEqual('done', build1_1_1.global_state)
        self.assertEqual('done', build1_1_2.global_state)

    def test_rebuild_sent_status(self):
        # setup everything to ensure status are created
        # TODO rework default setup to have a consistent state for all tests
        bundle = self.dev_bundle
        self.trigger_addons.unlink()  # TODO should not be needed, but will generate a warning without that
        batch = bundle._force()
        batch._prepare()
        bundle.last_batch = batch
        self.server_params.trigger_id = self.trigger_server
        self.trigger_server.ci_context = 'ci/test'
        batch.commit_link_ids[0].match_type = 'head'
        batch.commit_link_ids[0].commit_id = self.server_params.commit_link_ids[0].commit_id

        current_max = self.env['runbot.commit.status'].search([], order='id desc', limit=1).id or 0
        build1 = self.Build.create({
            'params_id': self.server_params.id,
        })
        batch.slot_ids[0].build_id = build1

        build1_1 = self.Build.create({
            'params_id': self.server_params.id,
            'parent_id': build1.id,
        })
        build1.local_state = 'done'
        build1.local_result = 'ok'
        build1_1.local_state = 'done'
        build1_1.local_result = 'ko'
        build1_1._update_globals()
        build1._update_globals()
        self.assertEqual('ko', build1.global_result)
        self.assertEqual('done', build1.global_state)
        self.cr.precommit.run()

        new_status = self.env['runbot.commit.status'].search([('id', '>', current_max)], order='id')
        current_max = new_status[-1].id
        self.assertEqual(new_status.mapped('state'), ['error'])
        new_build = build1_1._rebuild()
        self.assertEqual('ok', build1.global_result)
        self.assertEqual('waiting', build1.global_state)

        self.cr.precommit.run()
        new_status = self.env['runbot.commit.status'].search([('id', '>', current_max)], order='id')
        self.assertEqual(new_status.mapped('state'), ['pending'])

    def test_superseded_light_status(self):
        bundle = self.dev_bundle
        self.trigger_addons.unlink()
        batch = bundle._force()
        batch._prepare()
        self.trigger_server.ci_context = 'ci/test'
        self.trigger_server.light_config_id = self.Config.create({'name': 'Light config'})
        batch.commit_link_ids[0].match_type = 'head'
        batch.commit_link_ids[0].commit_id = self.server_params.commit_link_ids[0].commit_id
        light_params = self.server_params.copy({
            'trigger_id': self.trigger_server.id,
            'config_id': self.trigger_server.light_config_id.id,
            'commit_link_ids': [(0, 0, {'commit_id': self.server_commit.id})],
        })
        light_build = self.Build.create({'params_id': light_params.id})
        batch.slot_ids[0].build_id = light_build
        light_build._prepare_github_status()  # done by _create_build when linking
        self.cr.precommit.run()

        def light_status():
            return self.env['runbot.commit.status'].search([('context', '=', 'ci/test (light)')], order='id desc', limit=1)

        self.assertEqual(light_status().state, 'pending')

        # the default config is enabled, a new batch with a non light slot is created
        new_batch = bundle._force()
        self.env['runbot.batch.slot'].create({
            'batch_id': new_batch.id,
            'trigger_id': self.trigger_server.id,
            'params_id': self.server_params.id,
            'link_type': 'created',
        })

        light_build.write({'local_state': 'done', 'local_result': 'killed'})
        self.cr.precommit.run()
        self.assertEqual(light_status().state, 'success')

    def test_rebuild_sub_sub_build(self):
        build1 = self.Build.create({
            'params_id': self.server_params.id,
        })
        build1.local_state = 'testing'
        build1_1 = self.Build.create({
            'params_id': self.server_params.id,
            'parent_id': build1.id,
        })
        build1_1.local_state = 'testing'
        build1.local_state = 'done'
        build1_1_1 = self.Build.create({
            'params_id': self.server_params.id,
            'parent_id': build1_1.id,
        })
        build1_1_1.local_state = 'testing'
        build1_1.local_state = 'done'
        self.assertEqual('waiting', build1.global_state)
        self.assertEqual('waiting', build1_1.global_state)
        self.assertEqual('testing', build1_1_1.global_state)

        build1_1_1.local_result = 'ko'
        build1_1_1.local_state = 'done'

        # simulate scheduler ran
        build1_1._update_globals()
        build1._update_globals()

        self.assertEqual('done', build1.global_state)
        self.assertEqual('done', build1_1.global_state)
        self.assertEqual('done', build1_1_1.global_state)
        self.assertEqual('ko', build1.global_result)
        self.assertEqual('ko', build1_1.global_result)
        self.assertEqual('ko', build1_1_1.global_result)

        rebuild1_1_1 = self.Build.create({  # this is a rebuild
            'params_id': self.server_params.id,
            'parent_id': build1_1.id,
        })
        build1_1_1.orphan_result = True

        # simulate scheduler ran
        build1_1._update_globals()
        build1._update_globals()

        self.assertEqual('ok', build1.global_result)
        self.assertEqual('ok', build1_1.global_result)
        self.assertEqual('ko', build1_1_1.global_result)
        self.assertEqual('waiting', build1.global_state)
        self.assertEqual('waiting', build1_1.global_state)
        self.assertEqual('done', build1_1_1.global_state)
        self.assertEqual('pending', rebuild1_1_1.global_state)

        rebuild1_1_1.local_result = 'ok'
        rebuild1_1_1.local_state = 'done'

        # simulate scheduler ran
        build1_1._update_globals()
        build1._update_globals()

        self.assertEqual('ok', build1.global_result)
        self.assertEqual('ok', build1_1.global_result)
        self.assertEqual('ko', build1_1_1.global_result)
        self.assertEqual('ok', rebuild1_1_1.global_result)
        self.assertEqual('done', build1.global_state)
        self.assertEqual('done', build1_1.global_state)
        self.assertEqual('done', build1_1_1.global_state)
        self.assertEqual('done', rebuild1_1_1.global_state)

    def test_build_cmd_faketime(self):
        """ test that the faketime command is properly added"""
        self.server_params.config_data = {
            'skip_requirements': True,
            'faketime': '2024-02-04 02:42:00 UTC',
        }
        self.env.flush_all()
        build = self.Build.create({
            'params_id': self.server_params.id,
            'build_start': datetime.datetime(2025, 1, 1, 12, 00),
        })
        offset = datetime.datetime(2024, 2, 4, 2, 42) - datetime.datetime(2025, 1, 1, 12, 00)
        self.assertEqual(build._get_faketime_offset(), offset)
        cmd = build._cmd(py_version=3)
        self.assertIn(f'faketime --disable-shm -f {int(offset.total_seconds())} python3 odoo/server.py', str(cmd))

        # the fake clock of a child starts where the parent one was when the child was created
        with patch('odoo.addons.runbot.models.build.time') as mock_time:  # ensure build_time has the expected value
            mock_time.time.return_value = datetime.datetime(2025, 1, 1, 13, 00).timestamp()
            child_build = build._add_child({})
        child_build.build_start = datetime.datetime(2025, 1, 1, 13, 30)
        self.assertEqual(child_build._get_faketime_offset(), datetime.datetime(2024, 2, 4, 3, 42) - datetime.datetime(2025, 1, 1, 13, 30))

        build.build_end = datetime.datetime(2025, 1, 1, 14, 00)
        second_child = build._add_child({})
        second_child.build_start = datetime.datetime(2025, 1, 1, 14, 00)
        self.assertEqual(second_child._get_faketime_offset(), datetime.datetime(2024, 2, 4, 4, 42) - datetime.datetime(2025, 1, 1, 14, 00))
        self.assertIn(f'faketime --disable-shm -f {int(second_child._get_faketime_offset().total_seconds())} python3 odoo/server.py', str(second_child._cmd(py_version=3)))

    def test_format_message(self):
        def get_log(message):
            return self.env['ir.logging'].create({
                'build_id': build.id,
                'type': 'server',
                'message': message,
                'level': 'INFO',
                'name': 'odoo.addons.web.tests.test_web',
                'path': '',
                'func': '',
                'line': '',
            })
        build = self.Build.create({
            'params_id': self.server_params.id,
            'description': 'A nice **description** with a link to odoo.com',
        })
        self.assertEqual(
            build._format_message(get_log('File "/data/build/odoo/addons/web/tests/test_web.py", line 42, in test_web')),
            'File &#34;<a href="https://False/blob/dfdfcfcf0000ffffffffffffffffffffffffffff/addons/web/tests/test_web.py#L42" target="_blank" class="subtle_link">/data/build/odoo/addons/web/tests/test_web.py</a>&#34;, line 42, in test_web'
        )

        self.assertEqual(
            build._format_message(get_log('File "/data/build/odoo/addons/web/tests/test_web.py", in test_web')),
            'File &#34;<a href="https://False/blob/dfdfcfcf0000ffffffffffffffffffffffffffff/addons/web/tests/test_web.py" target="_blank" class="subtle_link">/data/build/odoo/addons/web/tests/test_web.py</a>&#34;, in test_web'
        )

class TestGc(RunbotCaseMinimalSetup):

    def test_repo_gc_testing(self):
        """ test that builds are killed when room is needed on a host """

        self.additionnal_setup()

        self.start_patchers()

        host = self.env['runbot.host'].create({
            'name': 'runbot_xxx',
            'nb_worker': 2
        })

        # A commit is found on the dev remote
        branch_a_name = 'master-test-something'
        self.push_commit(self.remote_odoo_dev, branch_a_name, 'nice subject', sha='d0d0caca')

        # batch preparation
        self.repo_odoo._update_batches()

        # prepare last_batch
        bundle_a = self.env['runbot.bundle'].search([('name', '=', branch_a_name)])
        bundle_a.last_batch._process()

        # now we should have a build in pending state in the bundle
        self.assertEqual(len(bundle_a.last_batch.slot_ids), 2)
        build_a = bundle_a.last_batch.slot_ids[0].build_id
        self.assertEqual(build_a.local_state, 'pending')
        self.assertEqual(build_a.local_state, 'pending')
        self.assertEqual(build_a.global_state, 'pending')

        # now another commit is found in another branch
        branch_b_name = 'master-test-other-thing'
        self.push_commit(self.remote_odoo_dev, branch_b_name, 'other subject', sha='cacad0d0')
        self.repo_odoo._update_batches()
        bundle_b = self.env['runbot.bundle'].search([('name', '=', branch_b_name)])
        bundle_b.last_batch._process()

        build_b = bundle_b.last_batch.slot_ids[0].build_id

        # the two builds are starting tests on two different hosts
        build_a.write({'local_state': 'testing', 'host': host.name})
        build_b.write({'local_state': 'testing', 'host': 'runbot_yyy'})


        # no room needed, verify that nobody got killed
        self.Runbot._gc_testing(host)
        self.assertFalse(build_a.to_kill)
        self.assertFalse(build_b.to_kill)

        # a new commit is pushed on branch_a
        self.push_commit(self.remote_odoo_dev, branch_a_name, 'new subject', sha='d0cad0ca')
        self.repo_odoo._update_batches()
        bundle_a = self.env['runbot.bundle'].search([('name', '=', branch_a_name)])
        bundle_a.last_batch._process()
        build_a_last = bundle_a.last_batch.slot_ids[0].build_id
        self.assertEqual(build_a_last.local_state, 'pending')
        self.assertTrue(build_a.killable, 'The previous build in the batch should be killable')

        # the build_b create a child build
        children_b = self.Build.create({
            'params_id': build_b.params_id.copy().id,
            'parent_id': build_b.id,
            'build_type': build_b.build_type,
        })

        # no room needed, verify that nobody got killed
        self.Runbot._gc_testing(host)
        self.assertFalse(build_a.to_kill)
        self.assertFalse(build_b.to_kill)
        self.assertFalse(build_a_last.to_kill)
        self.assertFalse(children_b.to_kill)

        # now children_b starts on runbot_xxx
        children_b.write({'local_state': 'testing', 'host': host.name})

        # we are  now in a situation where there is no more room on runbot_xxx
        # and there is a pending build: build_a_last
        # so we need to make room
        self.Runbot._gc_testing(host)

        # the killable build should have been marked to be killed
        self.assertTrue(build_a.to_kill)
        self.assertFalse(build_b.to_kill)
        self.assertFalse(build_a_last.to_kill)
        self.assertFalse(children_b.to_kill)


class TestGithubStatus(RunbotCase):

    def setUp(self):
        super().setUp()
        self.build = self.Build.create({
            'params_id': self.base_params.id,
            'description': 'A nice **description**'
        })

    def test_change_state(self):
        self.callcount = 0

        def github_status(build):
            self.callcount += 1

        with patch('odoo.addons.runbot.models.build.BuildResult._prepare_github_status', github_status):
            self.callcount = 0
            self.build.local_state = 'testing'
            self.assertEqual(self.build.global_state, 'testing')

            self.assertEqual(self.callcount, 0, "_prepare_github_status shouldn't have been called")

            self.callcount = 0
            self.build.local_state = 'running'
            self.assertEqual(self.build.global_state, 'running')

            self.assertEqual(self.callcount, 1, "_prepare_github_status should have been called")

            self.callcount = 0
            self.build.local_state = 'done'
            self.assertEqual(self.callcount, 0, "_prepare_github_status shouldn't have been called")

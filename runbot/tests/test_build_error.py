import hashlib
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import HttpCase, new_test_user, tagged

from .common import RunbotCase

RTE_ERROR = """FAIL: TestUiTranslate.test_admin_tour_rte_translator
Traceback (most recent call last):
  File "/data/build/odoo/addons/website/tests/test_ui.py", line 89, in test_admin_tour_rte_translator
    self.start_tour("/", 'rte_translator', login='admin', timeout=120)
  File "/data/build/odoo/odoo/tests/common.py", line 1062, in start_tour
    res = self.browser_js(url_path=url_path, code=code, ready=ready, **kwargs)
          ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/data/build/odoo/odoo/tests/common.py", line 1046, in browser_js
    self.fail('%s\n%s' % (message, error))
AssertionError: The test code "odoo.startTour('rte_translator')" failed
Tour rte_translator failed at step click language dropdown (trigger: .js_language_selector .dropdown-toggle)
"""


class TestBuildErrorCommon(RunbotCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        qualify_tour = cls.env['runbot.error.qualify.regex'].create({
            "regex": r"Tour (?P<tour_name>\w+) failed( at step (?P<tour_step>[\w ]+) in mode (?P<tour_mode>\w+))?",
        })
        qualify_test = cls.env['runbot.error.qualify.regex'].create({
            "regex": r"FAIL: (?P<test_class>\w+).(?P<test_method>\w+)",
        })

        qualify_tour.action_generate_fields()
        qualify_test.action_generate_fields()
        model = cls.env['ir.model']._get('runbot.build.error.content').id
        cls.x_tour_name = cls.env['ir.model.fields'].search([('name', '=', 'x_tour_name'), ('model_id', '=', model)], limit=1)
        cls.x_tour_step = cls.env['ir.model.fields'].search([('name', '=', 'x_tour_step'), ('model_id', '=', model)], limit=1)
        cls.x_tour_mode = cls.env['ir.model.fields'].search([('name', '=', 'x_tour_mode'), ('model_id', '=', model)], limit=1)
        cls.x_test_class = cls.env['ir.model.fields'].search([('name', '=', 'x_test_class'), ('model_id', '=', model)], limit=1)
        cls.x_test_method = cls.env['ir.model.fields'].search([('name', '=', 'x_test_method'), ('model_id', '=', model)], limit=1)

    def create_test_build(self, vals):
        create_vals = {
            'params_id': self.base_params.id,
            'port': '1234',
            'local_result': 'ok'
        }
        create_vals.update(vals)
        return self.Build.create(create_vals)

    def create_params(self, vals):
        create_vals = {
            'version_id': self.version_13.id,
            'project_id': self.project.id,
            'config_id': self.default_config.id,
            'create_batch_id': self.dev_batch.id,
        }
        create_vals.update(vals)
        return self.BuildParameters.create(create_vals)

    def create_log(self, vals):
        log_vals = {
            'level': 'ERROR',
            'type': 'server',
            'name': 'test-build-error-name',
            'path': '/data/build/odoo/addons/web_studio/tests/test_ui.py',
            'func': 'test-build-error-func',
            'line': 1,
        }
        log_vals.update(vals)
        return self.IrLog.create(log_vals)

    def setUp(self):
        super().setUp()
        self.BuildError = self.env['runbot.build.error']
        self.BuildErrorContent = self.env['runbot.build.error.content']
        self.BuildErrorLink = self.env['runbot.build.error.link']
        self.RunbotTeam = self.env['runbot.team']
        self.ErrorRegex = self.env['runbot.error.regex']
        self.IrLog = self.env['ir.logging']


class TestBuildError(TestBuildErrorCommon):

    def test_create_write_clean(self):

        self.ErrorRegex.create({
            'regex': r'\d+',
            're_type': 'cleaning',
        })

        error_content = self.BuildErrorContent.create({
            'content': 'foo bar 242',
        })

        expected = 'foo bar %'
        expected_hash = hashlib.sha256(expected.encode()).hexdigest()
        self.assertEqual(error_content.cleaned_content, expected)
        self.assertEqual(error_content.fingerprint, expected_hash)

        # Let's ensure that the fingerprint changes if we clean with an additional regex
        self.ErrorRegex.create({
            'regex': 'bar',
            're_type': 'cleaning',
        })
        error_content.action_clean_content()
        expected = 'foo % %'
        expected_hash = hashlib.sha256(expected.encode()).hexdigest()
        self.assertEqual(error_content.cleaned_content, expected)
        self.assertEqual(error_content.fingerprint, expected_hash)

    def test_fields(self):
        version_1 = self.Version.create({'name': '1.0'})
        version_2 = self.Version.create({'name': '2.0'})
        bundle_1 = self.Bundle.create({'name': 'v1', 'project_id': self.project.id})
        bundle_2 = self.Bundle.create({'name': 'v2', 'project_id': self.project.id})
        batch_1 = self.Batch.create({'bundle_id': bundle_1.id})
        batch_2 = self.Batch.create({'bundle_id': bundle_2.id})

        params_1 = self.BuildParameters.create({
            'version_id': version_1.id,
            'project_id': self.project.id,
            'config_id': self.default_config.id,
            'create_batch_id': batch_1.id,
        })
        params_2 = self.BuildParameters.create({
            'version_id': version_2.id,
            'project_id': self.project.id,
            'config_id': self.default_config.id,
            'create_batch_id': batch_2.id,
        })

        build_1 = self.Build.create({
            'local_result': 'ko',
            'local_state': 'done',
            'params_id': params_1.id,
        })
        build_2 = self.Build.create({
            'local_result': 'ko',
            'local_state': 'done',
            'params_id': params_2.id,
        })

        self.env['runbot.batch.slot'].create({
            'build_id': build_1.id,
            'batch_id': batch_1.id,
            'params_id': build_1.params_id.id,
            'link_type': 'created',
        })
        self.env['runbot.batch.slot'].create({
            'build_id': build_2.id,
            'batch_id': batch_2.id,
            'params_id': build_2.params_id.id,
            'link_type': 'created',
        })

        error = self.BuildError.create({})
        error_content_1 = self.BuildErrorContent.create({'content': 'foo bar v1', 'error_id': error.id})
        error_content_2 = self.BuildErrorContent.create({'content': 'foo bar v2', 'error_id': error.id})
        error_content_2b = self.BuildErrorContent.create({'content': 'bar v2', 'error_id': error.id})
        l_1 = self.BuildErrorLink.create({'build_id': build_1.id, 'error_content_id': error_content_1.id})
        l_2 = self.BuildErrorLink.create({'build_id': build_2.id, 'error_content_id': error_content_2.id})
        l_3 = self.BuildErrorLink.create({'build_id': build_2.id, 'error_content_id': error_content_2b.id})

        self.assertEqual(error_content_1.build_ids, build_1)
        self.assertEqual(error_content_2.build_ids, build_2)
        self.assertEqual(error_content_2b.build_ids, build_2)
        self.assertEqual(error.build_ids, build_1 | build_2)

        self.assertEqual(error_content_1.bundle_ids, bundle_1)
        self.assertEqual(error_content_2.bundle_ids, bundle_2)
        self.assertEqual(error_content_2b.bundle_ids, bundle_2)
        self.assertEqual(error.bundle_ids, bundle_1 | bundle_2)

        self.assertEqual(error_content_1.version_ids, version_1)
        self.assertEqual(error_content_2.version_ids, version_2)
        self.assertEqual(error_content_2b.version_ids, version_2)
        self.assertEqual(error.version_ids, version_1 | version_2)

        self.assertEqual(error_content_1.build_error_link_ids, l_1)
        self.assertEqual(error_content_2.build_error_link_ids, l_2)
        self.assertEqual(error_content_2b.build_error_link_ids, l_3)
        self.assertEqual(error.build_error_link_ids, l_1 | l_2 | l_3)
        self.assertEqual(error.unique_build_error_link_ids, l_1 | l_2)

    def test_merge_test_tags(self):
        error_a = self.BuildError.create({
            'content': 'foo',
        })
        error_b = self.BuildError.create({
            'content': 'bar',
            'test_tags': 'blah',
        })

        self.assertEqual(self.BuildError._disabling_tags(), ['-blah'])

        error_a._merge(error_b)

        self.assertEqual(self.BuildError._disabling_tags(), ['-blah'])
        self.assertEqual(error_a.test_tags, 'blah')
        self.assertEqual(error_b.test_tags, False)
        self.assertEqual(error_b.active, False)

    def test_merge_pr_ids(self):
        error_a = self.BuildError.create({
            'content': 'foo',
        })
        error_b = self.BuildError.create({
            'content': 'bar',
            'breaking_pr_id': self.dev_pr.id,
            'fixing_pr_id': self.dev_pr.id,
        })

        error_a._merge(error_b)

        self.assertEqual(error_a.fixing_pr_id, self.dev_pr)
        self.assertEqual(error_a.breaking_pr_id, self.dev_pr)

    def test_duplicate_breaking_pr(self):
        pr_branch = self.Branch.create({
            'name': '242',
            'is_pr': True,
            'alive': True,
            'remote_id': self.remote_odoo.id,
            'target_branch_name': self.branch_odoo.name,
            'pull_head_name': f'{self.remote_odoo.owner}:{self.dev_branch.name}',
        })

        error_a = self.BuildError.create({'content': 'error A', 'breaking_pr_id': pr_branch.id})
        error_b = self.BuildError.create({'content': 'error B', 'breaking_pr_id': pr_branch.id})
        error_c = self.BuildError.create({'content': 'error C', 'breaking_pr_id': pr_branch.id})
        error_d = self.BuildError.create({'content': 'error D'})

        # Test compute count (excludes self)
        self.assertEqual(error_a.duplicate_breaking_pr_count, 2)
        self.assertEqual(error_b.duplicate_breaking_pr_count, 2)
        self.assertEqual(error_c.duplicate_breaking_pr_count, 2)
        self.assertEqual(error_d.duplicate_breaking_pr_count, 0)

        # Test action returns all errors including self
        action = error_a.action_view_duplicate_breaking_pr()
        self.assertEqual(action['type'], 'ir.actions.act_window')
        self.assertEqual(action['res_model'], 'runbot.build.error')
        errors_in_action = self.BuildError.search(action['domain'])
        self.assertIn(error_a, errors_in_action)
        self.assertEqual(len(errors_in_action), 3)

        # Test count update on deactivation
        error_b.active = False
        error_a.invalidate_recordset(['duplicate_breaking_pr_count'])
        self.assertEqual(error_a.duplicate_breaking_pr_count, 1)

        # Test count update on breaking PR removal
        error_a.breaking_pr_id = False
        self.assertEqual(error_a.duplicate_breaking_pr_count, 0)

    def test_onchange_test_tags(self):
        error = self.BuildError.create({})
        error_content = self.BuildErrorContent.create({'content': 'very bad trip', 'error_id': error.id})
        build_13 = self.create_test_build({'local_result': 'ko'})
        self.BuildErrorLink.create({
            'build_id': build_13.id,
            'error_content_id': error_content.id,
        })
        self.assertEqual(error.tags_min_version_id.id, False)
        self.assertEqual(error.tags_max_version_id.id, False)

        error.test_tags = '/account'
        error._onchange_test_tags()
        self.assertEqual(error.tags_min_version_id, self.version_13)
        self.assertEqual(error.tags_max_version_id, self.version_13)

        version_14 = self.Version._get('14.0')
        params_14 = self.create_params({'version_id': version_14.id})
        build_14 = self.create_test_build({'local_result': 'ko', 'params_id': params_14.id})
        self.BuildErrorLink.create({
            'build_id': build_14.id,
            'error_content_id': error_content.id,
        })
        error._onchange_test_tags()
        self.assertEqual(error.tags_min_version_id, self.version_13)
        self.assertEqual(error.tags_max_version_id, version_14)

    def test_parse_logs_updates_version_bounds(self):
        build_13 = self.create_test_build({'local_result': 'ko', 'local_state': 'done'})
        log_data = {
            'name': 'test-parse-logs',
            'type': 'server',
            'path': 'runbot',
            'level': 'ERROR',
            'func': 'test_trip',
            'line': 242,
            'message': 'Error Very Bad Trip',
            'build_id': build_13.id,
        }
        log_13 = self.IrLog.create(log_data)

        action = self.BuildError._parse_logs(log_13, update_tags=True)
        self.assertEqual(action.get('type'), 'ir.actions.act_window')
        error_content = self.BuildErrorContent.browse(action.get('res_id'))
        error = error_content.error_id
        error.test_tags = '/account'
        error._update_version_tags()
        self.assertEqual(error.tags_min_version_id, self.version_13)
        self.assertEqual(error.tags_max_version_id, self.version_13)

        # Scanning a newer build extends the max without updating the min
        version_14 = self.Version._get('14.0')
        params_14 = self.create_params({'version_id': version_14.id})
        build_14 = self.create_test_build({'local_result': 'ko', 'local_state': 'done', 'params_id': params_14.id})
        log_data.update({'build_id': build_14.id})
        log_14 = self.IrLog.create(log_data)
        self.BuildError._parse_logs(log_14, update_tags=True)
        self.assertIn(build_14, error.build_ids)
        self.assertEqual(error.tags_min_version_id, self.version_13)
        self.assertEqual(error.tags_max_version_id, version_14)

    def test_parse_logs_other_project(self):
        other_project = self.env['runbot.project'].create({'name': 'Other'})
        other_content = self.BuildErrorContent.create({'content': 'Error Very Bad Trip', 'project_id': other_project.id})
        build = self.create_test_build({'local_result': 'ko', 'local_state': 'done'})
        log = self.IrLog.create({
            'name': 'test-parse-logs',
            'type': 'server',
            'path': 'runbot',
            'level': 'ERROR',
            'func': 'test_trip',
            'line': 242,
            'message': 'Error Very Bad Trip',
            'build_id': build.id,
        })
        action = self.BuildError._parse_logs(log)
        error_content = self.BuildErrorContent.browse(action.get('res_id'))
        self.assertEqual(error_content.fingerprint, other_content.fingerprint)
        self.assertEqual(error_content.project_id, self.project)
        self.assertFalse(other_content.build_ids)

    def test_parse_logs_no_update_without_flag(self):
        build_13 = self.create_test_build({'local_result': 'ko', 'local_state': 'done'})
        log_13 = self.IrLog.create({
            'name': 'test-parse-logs',
            'type': 'server',
            'path': 'runbot',
            'level': 'ERROR',
            'func': 'test_trip',
            'line': 242,
            'message': 'Error Very Bad Trip',
            'build_id': build_13.id,
        })
        action = self.BuildError._parse_logs(log_13)
        self.assertEqual(action.get('type'), 'ir.actions.act_window')
        error_content = self.BuildErrorContent.browse(action.get('res_id'))
        error = error_content.error_id
        error.test_tags = '/discuss'
        self.assertFalse(error.tags_min_version_id)
        self.assertFalse(error.tags_max_version_id)

    def test_update_version_tags_no_update_inside_bounds(self):
        version_14 = self.Version._get('14.0')
        version_16 = self.Version._get('16.0')
        params_14 = self.create_params({'version_id': version_14.id})
        params_16 = self.create_params({'version_id': version_16.id})
        build_14 = self.create_test_build({'local_result': 'ko', 'params_id': params_14.id})
        build_16 = self.create_test_build({'local_result': 'ko', 'params_id': params_16.id})

        error = self.BuildError.create({})
        error_content = self.BuildErrorContent.create({'content': 'inside bounds test', 'error_id': error.id})
        link_14 = self.BuildErrorLink.create({'build_id': build_14.id, 'error_content_id': error_content.id})
        link_16 = self.BuildErrorLink.create({'build_id': build_16.id, 'error_content_id': error_content.id})

        error.test_tags = '/account'
        error._update_version_tags()
        self.assertEqual(error.tags_min_version_id, version_14)
        self.assertEqual(error.tags_max_version_id, version_16)

        link_14.unlink()
        self.assertNotIn(version_14, error.version_ids)
        # There is only version 16.0 on the error now but if we update the tags, it should leave the min at 14.0
        error._update_version_tags()
        self.assertEqual(error.tags_min_version_id, version_14)
        self.assertEqual(error.tags_max_version_id, version_16)

        link_14 = self.BuildErrorLink.create({'build_id': build_14.id, 'error_content_id': error_content.id})
        link_16.unlink()
        self.assertNotIn(version_16, error.version_ids)
        # Now there is only version 14.0 on the error but if we update the tags, it should leave the max at 16.0
        error._update_version_tags()
        self.assertEqual(error.tags_min_version_id, version_14)
        self.assertEqual(error.tags_max_version_id, version_16)

    def test_relink_contents(self):
        build_a = self.create_test_build({'local_result': 'ko', 'local_state': 'done'})
        error_content_a = self.BuildErrorContent.create({'content': 'foo bar'})
        self.BuildErrorLink.create({'build_id': build_a.id, 'error_content_id': error_content_a.id})
        error_a = error_content_a.error_id

        build_b = self.create_test_build({'local_result': 'ko', 'local_state': 'done'})
        error_content_b = self.BuildErrorContent.create({'content': 'foo bar'})
        self.BuildErrorLink.create({'build_id': build_b.id, 'error_content_id': error_content_b.id})
        error_b = error_content_b.error_id
        self.assertNotEqual(error_a, error_b)
        self.assertEqual(self.BuildErrorContent.search([('fingerprint', '=', error_content_a.fingerprint)]), error_content_a | error_content_b)
        (error_content_a | error_content_b)._relink()
        self.assertEqual(self.BuildErrorContent.search([('fingerprint', '=', error_content_a.fingerprint)]), error_content_a)
        self.assertTrue(error_a.active, 'The first merged error should stay active')
        self.assertFalse(error_b.active, 'The second merged error should have stay deactivated')
        self.assertIn(build_a, error_a.build_error_link_ids.build_id)
        self.assertIn(build_a, error_a.build_ids)
        self.assertIn(build_b, error_a.build_error_link_ids.build_id)
        self.assertIn(build_b, error_a.build_ids)
        self.assertFalse(error_b.build_error_link_ids)
        self.assertFalse(error_b.build_ids)

        error_content_c = self.BuildErrorContent.create({'content': 'foo foo'})

        # let's ensure we cannot relink errors with different fingerprints
        with self.assertRaises(AssertionError):
            (error_content_a | error_content_c)._relink()

        # relink two build errors while the build <--> build_error relation already exists
        error_content_d = self.BuildErrorContent.create({'content': 'foo bar'})
        self.BuildErrorLink.create({'build_id': build_a.id, 'error_content_id': error_content_d.id})
        (error_content_a | error_content_d)._relink()
        self.assertIn(build_a, error_content_a.build_error_link_ids.build_id)
        self.assertIn(build_a, error_content_a.build_ids)
        self.assertFalse(error_content_d.build_error_link_ids)
        self.assertFalse(error_content_d.build_ids)

    def test_relink_simple(self):
        build_a = self.create_test_build({'local_result': 'ko', 'local_state': 'done'})
        error_content_a = self.BuildErrorContent.create({'content': 'foo bar'})
        error_a = error_content_a.error_id
        error_a.active = False
        self.BuildErrorLink.create({'build_id': build_a.id, 'error_content_id': error_content_a.id})
        build_b = self.create_test_build({'local_result': 'ko', 'local_state': 'done'})
        error_content_b = self.BuildErrorContent.create({'content': 'foo bar'})
        error_b = error_content_b.error_id
        error_b.test_tags = 'footag[@test, comma]\nfootag2[@test, comma],footag3[@test, comma]'
        self.BuildErrorLink.create({'build_id': build_b.id, 'error_content_id': error_content_b.id})

        self.assertEqual(self.BuildErrorContent.search([('fingerprint', '=', error_content_a.fingerprint)]), error_content_a | error_content_b)
        (error_content_a | error_content_b)._relink()
        self.assertEqual(self.BuildErrorContent.search([('fingerprint', '=', error_content_a.fingerprint)]), error_content_a)
        self.assertFalse(error_b.error_content_ids)

        self.assertTrue(error_a.active, 'The merged error without test tags should have been deactivated')
        self.assertEqual(error_a.test_tags, 'footag[@test, comma]\nfootag2[@test, comma],footag3[@test, comma]', 'Tags should have been transfered from b to a')
        self.assertFalse(error_b.active, 'The merged error with test tags should remain active')
        self.assertIn(build_a, error_content_a.build_ids)
        self.assertIn(build_b, error_content_a.build_ids)
        self.assertFalse(error_content_b.build_ids)
        self.assertEqual(error_a.active, True)

        tagged_error_content = self.BuildErrorContent.create({'content': 'foo bar'})
        tagged_error = tagged_error_content.error_id
        tagged_error.test_tags = 'bartag[@test, comma]\nbartag2[@test, comma],bartag3[@test, comma]'
        (error_content_a | tagged_error_content)._relink()
        self.assertEqual(error_a.test_tags, 'footag[@test, comma]\nfootag2[@test, comma]\nfootag3[@test, comma]\nbartag[@test, comma]\nbartag2[@test, comma]\nbartag3[@test, comma]')
        self.assertTrue(error_a.active)
        self.assertFalse(tagged_error.active)

    def test_relink_linked(self):
        build_a = self.create_test_build({'local_result': 'ko', 'local_state': 'done'})
        error_content_a = self.BuildErrorContent.create({'content': 'foo bar'})
        error_a = error_content_a.error_id
        error_a.active = False
        self.BuildErrorLink.create({'build_id': build_a.id, 'error_content_id': error_content_a.id})
        build_b = self.create_test_build({'local_result': 'ko', 'local_state': 'done'})
        error_content_b = self.BuildErrorContent.create({'content': 'foo bar'})
        error_b = error_content_b.error_id
        error_b.test_tags = 'footag'
        self.BuildErrorLink.create({'build_id': build_b.id, 'error_content_id': error_content_b.id})

        linked_error = self.BuildErrorContent.create({'content': 'foo foo bar', 'error_id': error_b.id})

        self.assertEqual(self.BuildErrorContent.search([('fingerprint', '=', error_content_a.fingerprint)]), error_content_a | error_content_b)
        (error_content_a | error_content_b)._relink()
        self.assertEqual(self.BuildErrorContent.search([('fingerprint', '=', error_content_a.fingerprint)]), error_content_a)
        self.assertEqual(error_b.error_content_ids, linked_error)
        self.assertTrue(error_a.active, 'Main error should have been reactivated')
        self.assertEqual(error_a.test_tags, False, 'Tags should remain on b')
        self.assertEqual(error_b.test_tags, 'footag', 'Tags should remain on b')
        self.assertTrue(error_b.active, 'The merged error with test tags should remain active')
        self.assertIn(build_a, error_content_a.build_ids)
        self.assertIn(build_b, error_content_a.build_ids)
        self.assertFalse(error_content_b.build_ids)
        self.assertEqual(error_a.active, True)
        self.assertEqual(linked_error.error_id, error_b)

    def test_build_scan(self):
        ko_build = self.create_test_build({'local_result': 'ok', 'local_state': 'testing'})
        ko_build_b = self.create_test_build({'local_result': 'ok', 'local_state': 'testing'})
        ok_build = self.create_test_build({'local_result': 'ok', 'local_state': 'running'})

        self.env['runbot.error.regex'].create({
            'regex': '^FAIL: ',
            're_type': 'cleaning',
        })

        self.env['runbot.error.regex'].create({
            'regex': r'\s*\^+',
            're_type': 'cleaning',
            'replacement': "''",
        })

        error_team = self.RunbotTeam.create({
            'name': 'test-error-team',
            'path_glob': '*/test_ui.py',
        })

        # Test the build parse and ensure that an 'ok' build is not parsed
        self.create_log({'create_date': fields.Datetime.from_string('2023-08-29 00:46:21'), 'message': RTE_ERROR, 'build_id': ko_build.id})
        # As it happens that a same error could appear again in the same build, ensure that the parsing adds only one link
        self.create_log({'create_date': fields.Datetime.from_string('2023-08-29 00:48:21'), 'message': RTE_ERROR, 'build_id': ko_build.id})

        # now simulate another build with the same errors
        self.create_log({'create_date': fields.Datetime.from_string('2023-08-29 01:46:21'), 'message': RTE_ERROR, 'build_id': ko_build_b.id})
        self.create_log({'create_date': fields.Datetime.from_string('2023-08-29 01:46:21'), 'message': RTE_ERROR, 'build_id': ko_build_b.id})

        # The error also appears in a running build
        self.create_log({'create_date': fields.Datetime.from_string('2023-08-29 01:46:21'), 'message': RTE_ERROR, 'build_id': ok_build.id})

        self.assertEqual(ko_build.local_result, 'ko', 'Testing build should have gone ko after error log')
        self.assertEqual(ok_build.local_result, 'ok', 'Running build should not have gone ko after error log')

        ko_build._parse_logs()
        ko_build_b._parse_logs()
        ok_build._parse_logs()
        build_error = ko_build.build_error_ids
        self.assertTrue(build_error)
        error_content = build_error.error_content_ids
        self.assertTrue(error_content.fingerprint.startswith('af0e88f3'))
        self.assertTrue(error_content.cleaned_content.startswith('%'), 'The cleaner should have replace "FAIL: " with a "%" sign by default')
        self.assertFalse('^' in error_content.cleaned_content, 'The cleaner should have removed the "^" chars')
        error_link = self.env['runbot.build.error.link'].search([('build_id', '=', ko_build.id), ('error_content_id', '=', error_content.id)])
        self.assertTrue(error_link, 'An error link should exists')
        self.assertIn(ko_build, error_content.build_ids, 'Ko build should be in build_error_link_ids')
        self.assertEqual(error_link.log_date, fields.Datetime.from_string('2023-08-29 00:46:21'))
        self.assertIn(ko_build, error_content.build_ids, 'The parsed build should be added to the runbot.build.error')
        self.assertFalse(self.BuildErrorLink.search([('build_id', '=', ok_build.id)]), 'A successful build should not be associated to a runbot.build.error')
        self.assertEqual(error_content.file_path, '/data/build/odoo/addons/web_studio/tests/test_ui.py')
        self.assertEqual(build_error.team_id, error_team)

        # Test that build with same error is added to the errors
        ko_build_same_error = self.create_test_build({'local_result': 'ko'})
        self.create_log({'create_date': fields.Datetime.from_string('2023-08-29 01:46:21'), 'message': RTE_ERROR, 'build_id': ko_build_same_error.id})
        ko_build_same_error._parse_logs()
        self.assertIn(ko_build_same_error, error_content.build_ids, 'The parsed build should be added to the existing runbot.build.error')

        # Test that line numbers does not interfere with error recognition
        ko_build_diff_number = self.create_test_build({'local_result': 'ko'})
        rte_diff_numbers = RTE_ERROR.replace('89', '100').replace('1062', '1000').replace('1046', '4610')
        self.create_log({'create_date': fields.Datetime.from_string('2023-08-29 01:46:21'), 'message': rte_diff_numbers, 'build_id': ko_build_diff_number.id})
        ko_build_diff_number._parse_logs()
        self.assertIn(ko_build_diff_number, build_error.build_ids, 'The parsed build with different line numbers in error should be added to the runbot.build.error')

        # Test that when an error re-appears after the bug has been fixed,
        # a new build error is created, with the old one linked
        build_error.active = False
        ko_build_new = self.create_test_build({'local_result': 'ko'})
        self.create_log({'create_date': fields.Datetime.from_string('2023-08-29 01:46:21'), 'message': RTE_ERROR, 'build_id': ko_build_new.id})
        ko_build_new._parse_logs()
        self.assertNotIn(ko_build_new, build_error.build_ids, 'The parsed build should not be added to a fixed runbot.build.error')
        new_build_error = self.BuildErrorLink.search([('build_id', '=', ko_build_new.id)]).error_content_id.error_id
        self.assertIn(ko_build_new, new_build_error.build_ids, 'The parsed build with a re-apearing error should generate a new runbot.build.error')
        self.assertEqual(build_error, new_build_error.previous_error_id, 'The old error should appear in history')

    def test_seen_date(self):
        # create all the records before the tests to evaluate compute dependencies
        build_a = self.create_test_build({'local_result': 'ok', 'local_state': 'testing'})
        first_seen_date = fields.Datetime.from_string('2023-08-29 00:46:21')
        self.create_log({'create_date': first_seen_date, 'message': RTE_ERROR, 'build_id': build_a.id})

        build_b = self.create_test_build({'local_result': 'ok', 'local_state': 'testing'})
        new_seen_date = fields.Datetime.from_string('2023-08-29 02:46:21')
        self.create_log({'create_date': new_seen_date, 'message': RTE_ERROR, 'build_id': build_b.id})

        build_c = self.create_test_build({'local_result': 'ok', 'local_state': 'testing'})
        child_seen_date = fields.Datetime.from_string('2023-09-01 12:00:00')
        self.create_log({'create_date': child_seen_date, 'message': 'Fail: foo bar error', 'build_id': build_c.id})

        build_d = self.create_test_build({'local_result': 'ok', 'local_state': 'testing'})
        new_child_seen_date = fields.Datetime.from_string('2023-09-02 12:00:00')
        self.create_log({'create_date': new_child_seen_date, 'message': 'Fail: foo bar error', 'build_id': build_d.id})

        build_a._parse_logs()
        build_error_a = build_a.build_error_ids
        self.assertEqual(build_error_a.first_seen_date, first_seen_date)
        self.assertEqual(build_error_a.first_seen_build_id, build_a)
        self.assertEqual(build_error_a.last_seen_date, first_seen_date)
        self.assertEqual(build_error_a.last_seen_build_id, build_a)

        # a new build with the same error should be the last seen
        build_b._parse_logs()
        self.assertEqual(build_error_a.last_seen_date, new_seen_date)
        self.assertEqual(build_error_a.last_seen_build_id, build_b)

        # a new build error is linked to the current one
        build_c._parse_logs()
        build_error_c = build_c.build_error_ids
        self.assertNotIn(build_c, build_error_a.build_ids)
        build_error_a._merge(build_error_c)
        self.assertIn(build_c, build_error_a.build_ids)
        self.assertEqual(build_error_a.last_seen_date, child_seen_date)
        self.assertEqual(build_error_a.last_seen_build_id, build_c)

        # a new build appears in the linked error
        build_d._parse_logs()
        self.assertEqual(build_error_a.last_seen_date, new_child_seen_date)
        self.assertEqual(build_error_a.last_seen_build_id, build_d)

    def test_build_error_links(self):
        build_a = self.create_test_build({'local_result': 'ko'})
        build_b = self.create_test_build({'local_result': 'ko'})

        error_content_a = self.env['runbot.build.error.content'].create({
            'content': 'foo',
        })

        self.BuildErrorLink.create({'build_id': build_a.id, 'error_content_id': error_content_a.id})
        error_content_b = self.env['runbot.build.error.content'].create({
            'content': 'bar',
            'random': True
        })
        self.BuildErrorLink.create({'build_id': build_b.id, 'error_content_id': error_content_b.id})

        #  test that the random bug is parent when linking errors
        self.assertNotEqual(error_content_a.error_id, error_content_b.error_id)
        all_errors = error_content_a | error_content_b
        all_errors.action_link_errors_contents()
        self.assertEqual(error_content_a.error_id, error_content_b.error_id, 'Error should be linked')

        #  Test build_ids
        self.assertEqual(build_a, error_content_a.build_ids)
        self.assertEqual(build_b, error_content_b.build_ids)
        error = error_content_a.error_id
        self.assertEqual(build_a | build_b, error.build_ids)

    def test_build_error_test_tags_no_version(self):
        build_a = self.create_test_build({'local_result': 'ko'})
        build_b = self.create_test_build({'local_result': 'ko'})

        error_a = self.BuildError.create({
            'content': 'foo',
            'build_ids': [(6, 0, [build_a.id])],
            'random': True,
            'active': True,
            'test_tags': 'foo,bar',
        })

        error_b = self.BuildError.create({
            'content': 'bar',
            'build_ids': [(6, 0, [build_b.id])],
            'random': True,
            'active': False,
            'test_tags': 'blah',
        })

        self.assertIn('-foo', self.BuildError._disabling_tags())
        self.assertIn('-bar', self.BuildError._disabling_tags())

        # test that test tags on fixed errors are not taken into account
        self.assertNotIn('-blah', self.BuildError._disabling_tags())

    def test_build_error_test_tags_min_max_version(self):
        version_17 = self.env['runbot.version']._get('17.0')
        version_saas_171 = self.env['runbot.version']._get('saas-17.1')
        version_master = self.env['runbot.version']._get('master')

        build_v13 = self.create_test_build({'local_result': 'ko'})
        build_v17 = self.create_test_build({'local_result': 'ko', 'params_id': self.create_params({'version_id': version_17.id}).id})
        build_saas_171 = self.create_test_build({'local_result': 'ko', 'params_id': self.create_params({'version_id': version_saas_171.id}).id})
        build_master = self.create_test_build({'local_result': 'ko', 'params_id': self.create_params({'version_id': version_master.id}).id})

        errors = self.BuildError.create(
            [
                {
                    "content": "foobar",
                    "build_ids": [(6, 0, [build_v13.id])],
                    "test_tags": "every,where",
                },
                {
                    "content": "blah",
                    "build_ids": [(6, 0, [build_v17.id])],
                    "test_tags": "tag_17_up_to_master",
                    "tags_min_version_id": version_17.id,
                },
                {
                    "content": "spam",
                    "build_ids": [(6, 0, [build_v17.id])],
                    "test_tags": "tag_up_to_17",
                    "tags_max_version_id": version_17.id,
                },
                {
                    "content": "eggs",
                    "build_ids": [(6, 0, [build_saas_171.id])],
                    "test_tags": "tag_only_17.1",
                    "tags_min_version_id": version_saas_171.id,
                    "tags_max_version_id": version_saas_171.id,
                },
            ]
        )

        self.assertEqual(errors[1].tags_min_version_id, version_17)
        self.assertEqual(errors[3].tags_min_version_id, version_saas_171)

        self.assertEqual(errors[3].tags_min_version_excluded_id, version_17, f'{errors[3].tags_min_version_excluded_id.name} does not match version_17')

        self.assertEqual(sorted(['-every', '-where', '-tag_17_up_to_master', '-tag_up_to_17', '-tag_only_17.1']), sorted(self.BuildError._disabling_tags()), "Should return the whole list without parameters")
        self.assertEqual(sorted(['-every', '-where', '-tag_up_to_17']), sorted(self.BuildError._disabling_tags(build_v13)))
        self.assertEqual(sorted(['-every', '-where', '-tag_up_to_17', '-tag_17_up_to_master']), sorted(self.BuildError._disabling_tags(build_v17)))
        self.assertEqual(sorted(['-every', '-where', '-tag_17_up_to_master', '-tag_only_17.1']), sorted(self.BuildError._disabling_tags(build_saas_171)))
        self.assertEqual(sorted(['-every', '-where', '-tag_17_up_to_master']), sorted(self.BuildError._disabling_tags(build_master)))
        error_master = self.BuildError.create([{
                "content": "blah",
                "build_ids": [(6, 0, [build_v17.id])],
                "test_tags": "tag_master_only",
                "tags_max_version_id": version_master.id,
                "tags_min_version_id": version_master.id,
        }])

        self.assertEqual(error_master.tags_min_version_id, version_master)
        self.assertEqual(error_master.tags_max_version_id, version_master)
        self.assertEqual(error_master.tags_min_version_excluded_id, version_saas_171)
        
        version_99 = self.env['runbot.version']._get('99.0')
        self.env.flush_all()
        self.env.cache.invalidate()
        build_v99 = self.create_test_build({'local_result': 'ko', 'params_id': self.create_params({'version_id': version_99.id}).id})
        self.assertEqual(error_master.tags_min_version_excluded_id, version_saas_171, "excluded id shouldn't have changed")
        self.assertEqual(error_master.tags_min_version_id, version_99)
        self.assertEqual(sorted(['-every', '-where', '-tag_17_up_to_master', '-tag_master_only']), sorted(self.BuildError._disabling_tags(build_v99)))

    def test_build_error_test_tags_fixing_pr(self):
        fix_commit = self.env['runbot.commit'].create({
            'name': 'dfdfcfcf0000ffffffffffffffffffffffffffff',
            'repo_id': self.repo_odoo.id
        })
        branch_pr = self.Branch.create({
            'name': '1337',
            'remote_id': self.remote_odoo.id,
            'is_pr': True,
            'head': fix_commit.id,
        })
        commit_link_id = self.env['runbot.commit.link'].create({
            'commit_id': fix_commit.id,
            'match_type': 'head',
            'branch_id': branch_pr.id,
        })
        batch = self.env['runbot.batch'].create({
            'bundle_id': branch_pr.bundle_id.id,
        })
        build_fixing = self.create_test_build({'params_id': self.create_params({'create_batch_id': batch.id, 'commit_link_ids': commit_link_id}).id})
        build_random = self.create_test_build({})
        self.BuildError.create({
            'content': 'foo',
            'test_tags': 'bar',
            'fixing_pr_id': branch_pr.id,
        })
        self.assertEqual([], self.BuildError._disabling_tags(build_fixing))
        self.assertEqual(['-bar'], self.BuildError._disabling_tags(build_random))

    def test_build_error_qualifers(self):
        error_contents = self.BuildErrorContent.create(
            [
                {
                    "content": "Tour foobar_tour failed at step click_here in mode admin",
                },
                {
                    "content": "Tour foobar_tour failed at step click_here in mode demo",
                },
                {
                    "content": "Tour foobar_tour failed -> click_here",
                },
                {
                    "content": "Tour foobar_tour failed",
                },
            ]
        )
        self.assertEqual(len(error_contents), 4)
        self.assertEqual(len(self.BuildError.search([('error_content_ids', 'in', error_contents.ids)])), 4)

        expected_common_qualifiers = {'tour_name': 'foobar_tour', 'tour_step': 'click_here'}
        self.assertEqual(error_contents[0].qualifiers.dict, {**expected_common_qualifiers, 'tour_mode': 'admin'})
        self.assertEqual(error_contents[1].qualifiers.dict, {**expected_common_qualifiers, 'tour_mode': 'demo'})
        self.assertEqual(error_contents[2].qualifiers.dict, {'tour_name': 'foobar_tour'})

        self.env['runbot.error.qualify.regex'].create({
            "regex": r"Tour (?P<tour_name>\w+) failed -> (?P<tour_step>\w+)"
        })

        error_contents._qualify()
        self.assertEqual(error_contents[0].qualifiers.dict, {**expected_common_qualifiers, 'tour_mode': 'admin'})
        self.assertEqual(error_contents[1].qualifiers.dict, {**expected_common_qualifiers, 'tour_mode': 'demo'})
        self.assertEqual(error_contents[2].qualifiers.dict, expected_common_qualifiers)

        # now let's say that we merge admin and demo errors
        main_error = error_contents[0].error_id
        self.assertEqual(len(main_error.error_content_ids), 1)
        main_error._merge(error_contents[1].error_id)
        self.assertEqual(len(main_error.error_content_ids), 2)

        self.assertEqual(main_error.common_qualifiers.dict, expected_common_qualifiers)
        self.env.flush_all()
        self.assertEqual(len(main_error.similar_ids), 1)
        self.assertEqual(main_error.similar_ids[0], error_contents[2].error_id)

        # let's merge all errors and verify the qualifiers
        main_error._merge(error_contents.error_id)

        self.assertEqual(len(main_error.error_content_ids), 4)
        self.assertEqual(main_error.common_qualifiers.dict, {'tour_name': 'foobar_tour'})
        self.assertEqual(main_error.unique_qualifiers.dict, {'tour_name': 'foobar_tour', 'tour_step': 'click_here'})

    def test_build_error_team_wildcards(self):
        website_team = self.RunbotTeam.create({
            'name': 'website_test',
            'path_glob': '*website*,-*website_sale*'
        })

        self.assertTrue(website_team.dashboard_id.exists())
        teams = self.env['runbot.team'].search(['|', ('path_glob', '!=', False), ('module_ownership_ids', '!=', False)])
        self.assertFalse(teams._get_team('/data/build/odoo/addons/web_studio/tests/test_ui.py'))
        self.assertFalse(teams._get_team('/data/build/enterprise/website_sale/tests/test_sale_process.py'))
        self.assertEqual(website_team, teams._get_team('/data/build/odoo/addons/website_crm/tests/test_website_crm'))
        self.assertEqual(website_team, teams._get_team('/data/build/odoo/addons/website/tests/test_ui'))

    def test_build_error_team_wildcards_precedence(self):
        l10n_team = self.RunbotTeam.create({'name': 'l10n_test', 'path_glob': '*l10n_*'})
        l10n_us_team = self.RunbotTeam.create({'name': 'l10n_us_test', 'path_glob': '*l10n_us*'})
        l10n_be_team = self.RunbotTeam.create({'name': 'l10n_be_test', 'path_glob': '*/l10n_be*'})
        l10n_odoo_team = self.RunbotTeam.create({'name': 'l10n_odoo_test', 'path_glob': '/data/build/odoo/addons/l10n_*'})

        for teams in (l10n_team | l10n_us_team | l10n_be_team | l10n_odoo_team, l10n_odoo_team | l10n_be_team | l10n_us_team | l10n_team):
            # the longest wildcard wins
            self.assertEqual(l10n_us_team, teams._get_team('/data/build/enterprise/l10n_us_reports/tests/test_ui.py'))
            self.assertEqual(l10n_be_team, teams._get_team('/data/build/enterprise/l10n_be_reports/tests/test_ui.py'))
            self.assertEqual(l10n_team, teams._get_team('/data/build/enterprise/l10n_fr_reports/tests/test_ui.py'))
            # wildcards not starting with `*` win, even when shorter
            self.assertEqual(l10n_odoo_team, teams._get_team('/data/build/odoo/addons/l10n_us/tests/test_ui.py'))
            self.assertEqual(l10n_odoo_team, teams._get_team('/data/build/odoo/addons/l10n_be/tests/test_ui.py'))

    def test_build_error_team_ownership(self):
        website_team = self.RunbotTeam.create({
            'name': 'website_test',
            'path_glob': ''
        })
        sale_team = self.RunbotTeam.create({
            'name': 'sale_test',
            'path_glob': ''
        })
        module_website = self.env['runbot.module'].create({
            'name': 'website_crm'
        })
        module_sale = self.env['runbot.module'].create({
            'name': 'website_sale'
        })
        self.env['runbot.module.ownership'].create({'module_id': module_website.id, 'team_id': website_team.id, 'is_fallback': True})
        self.env['runbot.module.ownership'].create({'module_id': module_sale.id, 'team_id': sale_team.id, 'is_fallback': False})
        self.env['runbot.module.ownership'].create({'module_id': module_sale.id, 'team_id': website_team.id, 'is_fallback': True})

        self.repo_odoo.name = 'odoo'
        self.repo_enterprise.name = 'enterprise'
        teams = self.env['runbot.team'].search(['|', ('path_glob', '!=', False), ('module_ownership_ids', '!=', False)])
        self.assertFalse(teams._get_team('/data/build/odoo/addons/web_studio/tests/test_ui.py'))
        self.assertEqual(website_team, teams._get_team('/data/build/odoo/addons/website_crm/tests/test_website_crm'))
        self.assertEqual(sale_team, teams._get_team('/data/build/enterprise/website_sale/tests/test_sale_process.py'))
        self.assertEqual(website_team, teams._get_team_from_module('website_crm'))

    def test_dashboard_tile_simple(self):
        self.additionnal_setup()
        bundle = self.env['runbot.bundle'].search([('project_id', '=', self.project.id)])
        bundle.last_batch.state = 'done'
        bundle._compute_last_done_batch()  # force the recompute
        self.assertTrue(bool(bundle.last_done_batch.exists()))
        # simulate a failed build that we want to monitor
        failed_build = bundle.last_done_batch.slot_ids[0].build_id
        failed_build.global_result = 'ko'
        failed_build.flush_recordset()

        team = self.env['runbot.team'].create({'name': 'Test team'})
        dashboard = self.env['runbot.dashboard.tile'].create({
            'project_id': self.project.id,
            'category_id': bundle.last_done_batch.category_id.id,
        })

        self.assertEqual(dashboard.build_ids, failed_build)

    def test_build_error_notification(self):
        self.stop_patcher('isfile')  # prevent user creation
        responsible = new_test_user(self.env, login='fixman', name='fixman', password='fixpass')

        # check that a message is sent when an error is assigned to someone
        error = self.BuildError.create({})
        with patch.object(self.env.registry['runbot.build.error'], 'message_notify') as message_notify:
            error.responsible = responsible
            message_notify.assert_called()

        # check that a message is NOT sent when an error disabled AND assigned to someone
        fixed_error = self.BuildError.create({})
        with patch.object(self.env.registry['runbot.build.error'], 'message_notify') as message_notify:
            fixed_error.write({
                'responsible': responsible.id,
                'active': False,
            })
            message_notify.assert_not_called()

        # Finally check that a message is not sent when adding a responsible on an already fixed error
        innactive_error = self.BuildError.create({'active': False})
        with patch.object(self.env.registry['runbot.build.error'], 'message_notify') as message_notify:
            innactive_error.responsible = responsible
            message_notify.assert_not_called()

    def test_build_error_acl(self):
        self.stop_patcher('isfile')  # prevent user creation
        self.start_patcher('message_notify', 'odoo.addons.mail.models.mail_thread.MailThread.message_notify')
        test_team = self.env['runbot.team'].create({
            'name': 'test-team',
            'project_id': self.project.id,
        })
        responsible = new_test_user(self.env, login='fixman', name='fixman', groups='base.group_user')
        user_lambda = new_test_user(self.env, login='lambda', name='lambda', groups='base.group_user')
        error_manager = new_test_user(self.env, login='errorman', name='errorman', groups='base.group_user,runbot.group_runbot_error_manager')
        runbot_manager = new_test_user(self.env, login='runbotman', name='runbotman', groups='base.group_user,runbot.group_runbot_admin')

        error = self.BuildError.create({})

        # check writable fields by any user
        error.with_user(user_lambda).write({
            'responsible': responsible.id,
            'customer': error_manager.id,
            'fixing_pr_id': self.dev_pr.id,
            'breaking_pr_id': self.dev_pr.id,
            'random': True,
            'team_id': test_team.id,
        })

        # check other fields for a user lambda
        with self.assertRaises(AccessError):
            error.with_user(user_lambda).description = 'test description'

        # now check that an error manager can set a test_tag
        error.with_user(error_manager).test_tags = 'brol'

        # and the runbot admin user can change it back
        error.with_user(runbot_manager).test_tags = False

    def _post_investigation_note(self, error, user, text):
        return self.env['runbot.build.error.investigation'].with_user(user).create({'error_id': error.id, 'note': text})

    def test_investigation_notes(self):
        self.stop_patcher('isfile')  # prevent user creation
        user = new_test_user(self.env, login='investigator', name='investigator', groups='base.group_user')
        error = self.BuildError.create({})

        with self.assertRaises(ValidationError):
            self._post_investigation_note(error, user, ' \n ')

        note = self._post_investigation_note(error, user, 'checked the logs\n<b>not html</b>')

        self.assertEqual(error.investigation_ids, note)
        self.assertEqual(error.with_user(user).investigation_ids, note)

        with self.assertRaises(AccessError):
            note.with_user(user).body = 'rewritten'
        with self.assertRaises(AccessError):
            note.with_user(user).unlink()
        with self.assertRaises(AccessError):
            error.with_user(user).write({'investigation_ids': [Command.create({'note': 'through the error'})]})

    def test_investigation_note_verification(self):
        self.stop_patcher('isfile')  # prevent user creation
        author = new_test_user(self.env, login='author', name='author', groups='base.group_user')
        peer = new_test_user(self.env, login='peer', name='peer', groups='base.group_user')
        other = new_test_user(self.env, login='other', name='other', groups='base.group_user')
        admin = new_test_user(self.env, login='rbadmin', name='rbadmin', groups='base.group_user,runbot.group_runbot_admin')
        error = self.BuildError.create({})

        note = self._post_investigation_note(error, author, 'the cache is stale')
        self.assertEqual(note.state, 'unverified')

        my_note = note.with_user(author)
        self.assertFalse(my_note.can_vouch)
        with self.assertRaises(UserError):
            my_note.action_vouch()

        peer_note = note.with_user(peer)
        self.assertTrue(peer_note.can_vouch)
        peer_note.action_vouch()
        self.assertEqual(note.state, 'confirmed')
        self.assertEqual(note.voucher_ids, peer)
        self.assertEqual(note.voucher_count, 1)
        with self.assertRaises(UserError):  # vouching twice
            peer_note.action_vouch()

        note.with_user(other).action_vouch()
        self.assertEqual(note.voucher_ids, peer | other)
        self.assertEqual(note.voucher_count, 2)

        peer_note.action_unvouch()
        self.assertEqual(note.voucher_ids, other)
        self.assertEqual(note.state, 'confirmed')
        with self.assertRaises(UserError):  # only my own vouch can be removed
            peer_note.action_unvouch()
        note.with_user(other).action_unvouch()
        self.assertEqual(note.state, 'unverified')

        # only the author or a runbot admin retracts
        self.assertFalse(peer_note.can_retract)
        with self.assertRaises(UserError):
            peer_note.action_retract()
        peer_note.action_vouch()
        my_note.action_retract()
        self.assertFalse(note.active)
        self.assertEqual(note.state, 'confirmed', 'retracting does not change the status, it is a separate property')
        self.assertNotIn(note, error.investigation_ids, 'retracted notes are hidden from the investigation notes')
        self.assertNotIn(note.id, error.read(['investigation_ids'])[0]['investigation_ids'], 'also for the web client, which reads x2many fields without active_test')
        self.assertIn(note.mail_message_id, error.message_ids, 'but the original message is kept in the chatter')
        with self.assertRaises(UserError):  # nothing to vouch for anymore
            note.with_user(other).action_vouch()
        with self.assertRaises(UserError):  # already retracted
            my_note.action_retract()

        evidence = error.message_ids.filtered(lambda m: 'Retracted investigation note' in (m.body or ''))
        self.assertEqual(len(evidence), 1)
        self.assertIn(author.name, evidence.body)
        self.assertIn('the cache is stale', evidence.body)

        other_note = self._post_investigation_note(error, author, 'second explanation')
        self.assertTrue(other_note.with_user(admin).can_retract)
        other_note.with_user(admin).action_retract()
        self.assertFalse(other_note.active)
        self.assertFalse(error.investigation_ids)

    def test_build_error_project_acl(self):
        self.stop_patcher('isfile')  # prevent user creation
        error_content = self.env['runbot.build.error.content'].create({'content': 'foo bar', 'project_id': self.project.id})
        error = error_content.error_id
        error_link = self.env['runbot.build.error.link'].create({'build_id': self.Build.create({'params_id': self.base_params.id}).id, 'error_content_id': error_content.id})
        # runbot.group_user is implied by base.group_user
        self.project.group_ids = self.env.ref('runbot.group_user')
        internal_user = new_test_user(self.env, login='internal', groups='base.group_user')
        self.assertEqual(self.BuildError.with_user(internal_user).search([('id', '=', error.id)]), error)
        self.assertEqual(self.env['runbot.build.error.content'].with_user(internal_user).search([('id', '=', error_content.id)]), error_content)
        self.assertEqual(self.env['runbot.build.error.link'].with_user(internal_user).search([('id', '=', error_link.id)]), error_link)

        self.project.group_ids = self.env.ref('runbot.group_runbot_admin')
        self.assertFalse(self.BuildError.with_user(internal_user).search([('id', '=', error.id)]))
        self.assertFalse(self.env['runbot.build.error.content'].with_user(internal_user).search([('id', '=', error_content.id)]))
        # links have no rule, their contents and builds are restricted
        self.assertEqual(self.env['runbot.build.error.link'].with_user(internal_user).search([('id', '=', error_link.id)]), error_link)


class TestErrorMerge(TestBuildErrorCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['runbot.build.error.merge'].create({
            'name': 'Test Merge',
            'merge_filter_ids': [
                (0, 0, {'field_id': cls.x_tour_name.id}),
                (0, 0, {'field_id': cls.x_tour_step.id}),
            ],
            'auto_merge': True,
        })
        cls.env['runbot.error.qualify.regex'].create({
            "regex": r"Tour (?P<tour_name>\w+) failed -> (?P<tour_step>\w+)"
        })

    def create_errors(self, active):
        error_content_1 = self.env['runbot.build.error.content'].create({
            'content': 'Tour foobar_tour failed at step click_here in mode admin',
        })

        self.assertEqual(error_content_1.qualifiers.dict, {'tour_name': 'foobar_tour', 'tour_step': 'click_here', 'tour_mode': 'admin'})
        error_content_1.error_id.active = active

        error_content_2 = self.env['runbot.build.error.content'].create({
            'content': 'Tour foobar_tour failed -> click_here',
        })
        return error_content_1, error_content_2

    def test_auto_merge(self):
        error_content_1, error_content_2 = self.create_errors(True)
        self.assertEqual(error_content_1.error_id, error_content_2.error_id, "Errors should have been merged automatically")

    def test_auto_merge_inactive(self):
        error_content_1, error_content_2 = self.create_errors(False)
        self.assertNotEqual(error_content_1.error_id, error_content_2.error_id, "Errors should not have been merged automatically since first error was archived")

    def _prepare_perfs_tests(self):
        self.env.user.name
        # create a first error to warmup caches
        self.env['runbot.build.error.content'].create({
            'content': 'Something',
        })
        self.env.flush_all()

    def test_error_merge_performance_one(self):
        error_contents = self.env['runbot.build.error.content']
        self._prepare_perfs_tests()
        with self.profile(collectors=['sql']), self.assertQueryCount(6):
            error_contents |= self.env['runbot.build.error.content'].create({
                'content': 'Tour foobar_tour failed at step click_here in mode mode_one',
            })

    def test_error_merge_performance_multi(self):
        error_contents = self.env['runbot.build.error.content']
        self._prepare_perfs_tests()
        with self.profile(collectors=['sql']), self.assertQueryCount(33):  # TODO improve me
            # +2 flush: 2 query for build count (on error and on content)
            # +4*10 for each error_content, 4 query
            #   search the error matching the content
            #   insert
            #   --- (rmoved) post message create
            #   search error history (could be computed)
            # +2 to create the first error

            for i in range(10):
                mode = chr(97 + i)
                error_contents |= self.env['runbot.build.error.content'].create({
                    'content': f'Tour foobar_tour failed at step click_here in mode mode_{mode}',
                })
            self.assertEqual(len(error_contents), 10)
            self.assertEqual(len(error_contents.error_id), 1)

    def test_error_merge_performance_multi_no_auto_merge(self):
        error_contents = self.env['runbot.build.error.content']
        self._prepare_perfs_tests()
        with self.profile(collectors=['sql']), self.assertQueryCount(42):  # TODO improve me
            # +2 flush: 2 query for build count (on error and on content)
            # +6*10 for each error_content, 4 query
            #   search the error matching the content (only i enough qualifiers match a rule)
            #   create the error
            #   -- (removed) post message on error
            #   insert
            #   -- (removed) post message create
            #   search error history (could be computed)
            for i in range(10):
                step = chr(97 + i)
                error_contents |= self.env['runbot.build.error.content'].create({
                    'content': f'Tour foobar_tour failed at step step_{step} in mode mode',
                })
            self.assertEqual(len(error_contents), 10)
            self.assertEqual(len(error_contents.error_id), 10)

    def test_error_content_multiple_canonical_tags(self):
        error_content_1 = self.env['runbot.build.error.content'].create({
            'content': 'Tour foobar_tour failed at step step_14 in mode mode',
            'metadata': {'test': {'canonical_tag': '/base/tests/test_file.py:TestUi.TestUi'}},
        })
        self.assertEqual(error_content_1.canonical_tag, '/base/tests/test_file.py:TestUi.TestUi')
        error_content_2 = self.env['runbot.build.error.content'].create({
            'content': 'Tour foobar_tour failed at step step_14 in mode mode',
            'metadata': {'test': {'canonical_tag': '/web/tests/test_file.py:TestUi.TestUi'}},
        })
        self.assertEqual(error_content_2.canonical_tag, '/web/tests/test_file.py:TestUi.TestUi')
        self.assertNotEqual(error_content_1, error_content_2)
        self.assertEqual(error_content_1.error_id, error_content_2.error_id)
        self.assertEqual(error_content_1.error_id.canonical_tags, '/base/tests/test_file.py:TestUi.TestUi\n/web/tests/test_file.py:TestUi.TestUi')
        error_content_1.error_id.test_tags = error_content_1.error_id.canonical_tags
        self.assertEqual(error_content_1.error_id._disabling_tags(), [
            '-/base/tests/test_file.py:TestUi.TestUi',
            '-/web/tests/test_file.py:TestUi.TestUi',
        ])
        error_content_3 = self.env['runbot.build.error.content'].create({
            'content': 'Tour foobar_tour failed at step step_14 in mode mode',
            'metadata': {'test': {'canonical_tag': '/web/tests/test_file.py:TestJs.test_unit_desktop[@web/some , comma\\[\\] and brackets]'}},
        })
        self.assertEqual(error_content_3.canonical_tag, '/web/tests/test_file.py:TestJs.test_unit_desktop[@web/some , comma\\[\\] and brackets]')
        self.assertNotEqual(error_content_1, error_content_2)
        self.assertEqual(error_content_1.error_id, error_content_2.error_id)
        self.assertEqual(error_content_1.error_id.canonical_tags, """/base/tests/test_file.py:TestUi.TestUi\n/web/tests/test_file.py:TestJs.test_unit_desktop[@web/some , comma\\[\\] and brackets]\n/web/tests/test_file.py:TestUi.TestUi""")
        error_content_1.error_id.test_tags = error_content_1.error_id.canonical_tags
        self.assertEqual(error_content_1.error_id._disabling_tags(), [
                '-/base/tests/test_file.py:TestUi.TestUi',
                '-/web/tests/test_file.py:TestJs.test_unit_desktop[@web/some , comma\\[\\] and brackets]',
                '-/web/tests/test_file.py:TestUi.TestUi',
            ], "disabling tags must keep the escaping and correct format")
        error_content_1.error_id.test_tags = error_content_1.error_id.test_tags.replace('\n', ',')
        self.assertEqual(error_content_1.error_id._disabling_tags(), [
                '-/base/tests/test_file.py:TestUi.TestUi',
                '-/web/tests/test_file.py:TestJs.test_unit_desktop[@web/some , comma\\[\\] and brackets]',
                '-/web/tests/test_file.py:TestUi.TestUi',
            ], "_disabling_tags shoudl also work fine with comma separted tags")
        error_content_1.error_id.test_tags = error_content_1.error_id.test_tags.replace('\\', '')
        self.assertEqual(error_content_1.error_id._disabling_tags(), [
            '-/base/tests/test_file.py:TestUi.TestUi',
            '-/web/tests/test_file.py:TestJs.test_unit_desktop[@web/some , comma[] and brackets]',
            '-/web/tests/test_file.py:TestUi.TestUi',
        ])


class TestCodeOwner(RunbotCase):

    def setUp(self):
        super().setUp()
        self.cow_deb = self.env['runbot.codeowner'].create({
            'project_id': self.project.id,
            'github_teams': 'runbot',
            'regex': '.*debian.*',
        })

        self.cow_web = self.env['runbot.codeowner'].create({
            'project_id': self.project.id,
            'github_teams': 'website',
            'regex': '.*website.*',
        })

        self.cow_crm = self.env['runbot.codeowner'].create({
            'project_id': self.project.id,
            'github_teams': 'crm',
            'regex': '.*crm.*',
        })

        self.cow_all = self.cow_deb | self.cow_web | self.cow_crm

    def test_codeowner_invalid_regex(self):
        with self.assertRaises(ValidationError):
            self.env['runbot.codeowner'].create({
                'project_id': self.project.id,
                'regex': '*debian.*',
                'github_teams': 'rd-test',
            })


@tagged('-at_install', 'post_install')
class TestBuildErrorPages(RunbotCase, HttpCase):

    def test_error_pages(self):
        self.project.group_ids = False
        error_content = self.env['runbot.build.error.content'].create({'content': 'foo bar', 'project_id': self.project.id})
        error = error_content.error_id
        builds = self.Build.create([{'params_id': self.base_params.id}, {'params_id': self.base_params.id}])
        self.env['runbot.build.error.link'].create([{'build_id': build.id, 'error_content_id': error_content.id} for build in builds])
        # visible without login when the project requires no group
        for url in (f'/runbot/error/{error.id}', f'/runbot/error/foo-bar-{error.id}', '/runbot/errors', '/runbot/errors?limit=0'):
            with self.subTest(url=url):
                response = self.url_open(url)
                self.assertEqual(response.status_code, 200)
                self.assertIn('foo bar', response.text)

        self.project.group_ids = self.env.ref('runbot.group_user')
        self.assertEqual(self.url_open(f'/runbot/error/{error.id}').status_code, 404)
        self.assertEqual(self.url_open('/runbot/error/foo').status_code, 404)
        self.assertNotIn('foo bar', self.url_open('/runbot/errors').text)
        # os.path patches break the filestore (user avatar) and the http sessions
        for patcher_name in ('isfile', 'isdir', 'file_exist'):
            self.stop_patcher(patcher_name)
        new_test_user(self.env, login='error_user', groups='base.group_user', password='error_user')
        self.authenticate('error_user', 'error_user')
        response = self.url_open(f'/runbot/error/{error.id}')
        self.assertEqual(response.status_code, 200)
        self.assertIn('foo bar', response.text)

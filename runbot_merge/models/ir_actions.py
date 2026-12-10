import json
import logging

import requests

from odoo import models

_logger = logging.getLogger(__name__)

class ExtendedServerActionContext(models.Model):
    _inherit = 'ir.actions.server'

    def _get_eval_context(self, action=None):
        # hide from pytest as it's not on the PYTHONPATH
        from odoo.addons.saas_worker.auth_util import SaasAuth
        ctx = super()._get_eval_context(action=action)
        session = requests.Session()
        ctx.update(
            requests=session,
            loads=json.loads,
            dumps=json.dumps,
            call_runbot=lambda path, json=None: session.request(
                method='GET' if json is None else 'POST',
                url=f'https://runbot.odoo.com/runbot{path}',
                json=json,
                auth=SaasAuth(),
            )
        )
        return ctx


class BaseAutomation(models.Model):
    _name = 'base.automation'
    _inherit = ['mail.thread', 'base.automation']

    def _process(self, records, domain_post=None):
        """Overrides base.automation to:

        - make `_process` error-safe, otherwise the fucking thing completely
          fucks up whatever triggered the automation
        - ignore the special case of a `create` returning records which already
          exist (get-or-create), which really confuses ba
        """
        automation_done = self._context.get('__action_done', {})
        records_done = automation_done.get(self, records.browse())
        records -= records_done
        if (partial := records.env.context.get('created_partial')) is not None:
            records &= records.browse(partial)
        if not records:
            return

        try:
            with self.env.cr.savepoint(flush=False):
                super()._process(records, domain_post=domain_post)
        except Exception as e:
            # exc_info into server actions / safe_eval is useless, so just use
            # error and stack info (to know the trigger call)
            _logger.error(
                "Automation %r crashed on %s: %s",
                self.sudo().name, records, e, stack_info=True,
            )
            self.message_post(
                body=f"Crashed on {records}: {e}",
                subtype_xmlid="mail.mt_comment",
                partner_ids=self.env.ref('runbot_merge.group_admin').users.partner_id.ids,
            )

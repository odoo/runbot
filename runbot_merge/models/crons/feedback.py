from __future__ import annotations

import contextlib
import json
import logging
import typing

from requests import HTTPError

from odoo import fields, models

from ... import utils

if typing.TYPE_CHECKING:
    from ..pull_requests import Repository

_logger = logging.getLogger(__name__)

STATE_STATUS_MAP = {
    'opened': ('failure', "Waiting for statuses. Waiting for approval."),
    'approved': ('failure', "Waiting for statuses."),
    'validated': ('failure', "Waiting for approval."),
    'ready': ('success', "Ready."),
    'error': ('error', "PR is in error."),
}

class Status(models.Model):
    """Queue of PRs to update the status of
    """
    _name = 'runbot_merge.pull_requests.status'
    _description = "Queue of PRs to update the status of"
    _inherit = ['runbot_merge.queue.retryable']
    _cron_name = 'runbot_merge.cron.pull_requests.status'
    _logger = _logger.getChild('status')

    pr_id = fields.Many2one('runbot_merge.pull_requests', index=True, ondelete='cascade')

    def _process_item(self) -> None:
        # TODO: richer description via checks API if app
        #       - more explanations
        #       - notify of non-state concerns e.g. merge method, draft, other PRs, ...
        #       - maybe possible actions as buttons
        #       - link to merge commit if state merged (easier than finding
        #         deployment info, maybe suppress deployment?
        # might need a more formal state machine to avoid duplicating checks...
        pr = self.pr_id
        state, description = STATE_STATUS_MAP.get(pr.state, (None, None))
        gh = pr.repository.github()
        if state is not None:
            gh('POST', f'statuses/{pr.head}', json={
                'context': 'mergebot',
                'state': state,  # error, failure, pending, success
                'description': description,
                'target_url': pr.url,
            })
        if pr.state == 'merged':
            merged_head = json.loads(pr.commits_map)['']
            deployment = gh('POST', 'deployments', json={
                'ref': pr.head, 'environment': 'merge',
                'description': f"Merge {pr.display_name} into {pr.target.name}",
                'task': 'merge',
                'auto_merge': False,
                'required_contexts': [],
            }).json()
            gh('POST', f'deployments/{deployment["id"]}/statuses', json={
                'state': 'success',
                'target_url': f'https://github.com/{pr.repository.name}/commit/{merged_head}',
                'description': f"Merged {pr.display_name} in {pr.target.name} at {merged_head}"
            })


class Feedback(models.Model):
    """ Queue of feedback comments to send to PR users
    """
    _name = _description = 'runbot_merge.pull_requests.feedback'
    _inherit = ['runbot_merge.queue.retryable']
    _cron_name = 'runbot_merge.feedback_cron'
    _logger = _logger.getChild('comment')

    repository = fields.Many2one('runbot_merge.repository', required=True, index=True)
    # store the PR number (not id) as we may want to send feedback to PR
    # objects on non-handled branches
    pull_request = fields.Integer(group_operator=None, index=True)
    message = fields.Char()
    close = fields.Boolean()
    reaction = fields.Char()

    def _process_item(self):
        repo = self.repository
        gh = repo.github()
        message = self.message
        with contextlib.suppress(json.JSONDecodeError):
            data = json.loads(message or '')
            message = data.get('message')

            if data.get('base'):
                gh('PATCH', f'pulls/{self.pull_request}', json={'base': data['base']})

        if self.close:
            gh.close(self.pull_request)

        if message:
            gh.comment(self.pull_request, message)

        if self.reaction:
            gh('POST', self.reaction, json={'content': 'eyes'})

    def _on_failure(self) -> bool:
        import sys
        _, e, _ = sys.exc_info()

        if isinstance(e, HTTPError) and e.response.status_code == 500:
            self.sequence = self.RETRY_LIMIT
            self.with_user(1).message_notify(
                subject=f"{e.response.reason}, disabled feedback cron",
                body=e.response.text or str(e),
                partner_ids=self.env.ref('runbot_merge.group_admin').users.partner_id.ids,
            )

        if isinstance(e, HTTPError) and e.response.status_code == 404 and self.reaction:
            _logger.info(
                "Comment not found (%s) when trying to send a reaction to %s#%s (%s)",
                e, self.repository.name, self.pull_request, self.reaction,
            )
            return True

        _logger.exception(
            "Error while trying to %s %s#%s (%s)",
            'close' if self.close else 'send a comment to',
            self.repository.name, self.pull_request,
            utils.shorten(self.message, 200)
        )
        return super()._on_failure()


class FeedbackTemplate(models.Model):
    _name = 'runbot_merge.pull_requests.feedback.template'
    _description = "str.format templates for feedback messages, no integration," \
                   "but that's their purpose"
    _inherit = ['mail.thread']

    template = fields.Text(tracking=True)
    help = fields.Text(readonly=True)

    def _format(self, **args):
        return self.template.format_map(args)

    def _send(self, *, repository: Repository, pull_request: int, format_args: dict) -> Feedback:
        try:
            feedback = {
                'repository': repository.id,
                'pull_request': pull_request,
                'message': self.template.format_map(format_args),
            }
            return self.env['runbot_merge.pull_requests.feedback'].create(feedback)
        except Exception:
            _logger.exception("Failed to render template %s", self.get_external_id())
            raise
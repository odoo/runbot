import datetime
import logging
import re
from collections import OrderedDict, defaultdict
from itertools import pairwise
from subprocess import CalledProcessError

import werkzeug.utils
from markupsafe import Markup
from dateutil.relativedelta import relativedelta
from werkzeug.exceptions import BadRequest, Forbidden, NotFound

from odoo import fields
from odoo.fields import Domain
from odoo.http import Controller, Response, request, route
from odoo.tools import str2bool

_logger = logging.getLogger(__name__)


class Runbot(Controller):

    def _pending(self):
        ICP = request.env['ir.config_parameter'].sudo().get_param
        warn = int(ICP('runbot.pending.warning', 5))
        crit = int(ICP('runbot.pending.critical', 12))
        pending_count = request.env['runbot.build'].search_count([('local_state', '=', 'pending'), ('build_type', '!=', 'scheduled'), ('host', '=', False)])
        pending_assigned_count = request.env['runbot.build'].search_count([('local_state', '=', 'pending'), ('build_type', '!=', 'scheduled'), ('host', '!=', False)])
        level = ['info', 'warning', 'danger'][int(pending_count > warn) + int(pending_count > crit)]
        return pending_count, level, pending_assigned_count

    def _slots_infos(self):
        pending_count, level, pending_assigned_count = self._pending()
        return {
            'pending_count': pending_count,
            'pending_assigned_count': pending_assigned_count,
            'pending_level': level,
            'hosts_data': request.env['runbot.host'].search([('assigned_only', '=', False)]),
        }

    @route(['/',
            '/runbot',
            '/runbot/<model("runbot.project"):project>',
            '/runbot/<model("runbot.project"):project>/search/<search>'], website=True, auth='public', type='http')
    def bundles(self, project=None, search='', refresh=False, limit=40, has_pr=None, category=None, filter_mode=None, **kwargs):
        search = search if len(search) < 60 else search[:200]
        default_filter_mode = request.httprequest.cookies.get('filter_mode', 'sticky')
        if default_filter_mode in ('mine', 'team') and not request.env.user._is_internal():
            default_filter_mode = 'sticky'
        filter_mode = filter_mode or ('all' if search else default_filter_mode)
        env = request.env
        projects = self.env['runbot.project'].search([('hidden', '=', False)])
        if not project and projects:
            project = projects[0]

        context = {
            'search': search,
            'filter_mode': filter_mode,
            'message': request.env['ir.config_parameter'].sudo().get_param('runbot.runbot_message'),
            **self._slots_infos(),
        }
        if project:
            domain = [('last_batch', '!=', False), ('project_id', '=', project.id)]
            if not search:
                domain.append(('no_build', '=', False))

            if has_pr is not None:
                domain.append(('has_active_pr', '=', bool(has_pr)))

            if filter_mode == 'sticky':
                domain.append(('sticky', '=', True))
            elif filter_mode == 'nosticky':
                domain.append(('sticky', '=', False))
            elif filter_mode == 'mine':
                domain.append(('author_ids', 'in', request.env.user.id))
            elif filter_mode == 'team':
                domain.append(('team_id', 'in', request.env.user.runbot_team_ids.ids))

            if search:
                search_domains = []
                for search_elem in search.split("|"):
                    if search_elem.isnumeric():
                        search_domains.append([('branch_ids', 'any', [('name', '=', search_elem)])])
                    if ':' in search_elem:
                        search_domains.append([('branch_ids', 'any', [('pull_head_name', '=', search_elem)])])
                    operator = '=ilike' if '%' in search_elem else 'ilike'
                    search_domains.append([('name', operator, search_elem)])
                search_domain = Domain.OR(search_domains)
                domain = Domain.AND([domain, search_domain])

            query = request.env['runbot.bundle']._search(domain)
            query.order = """
             (case when "runbot_bundle".sticky then 1 when "runbot_bundle".sticky is null then 2 else 2 end),
                    case when "runbot_bundle".sticky then "runbot_bundle".version_number end collate "C" desc,
                    "runbot_bundle".last_batch desc
            """
            query.limit = min(int(limit), 200)
            bundles = env['runbot.bundle'].browse(query)

            category_id = int(category) if category and category.isdigit() else env['ir.model.data']._xmlid_to_res_id('runbot.default_category')

            trigger_display = request.httprequest.cookies.get('trigger_display_%s' % project.id, None)
            if trigger_display is not None:
                trigger_display = [int(td) for td in trigger_display.split('-') if td]
            bundles = bundles.with_context(category_id=category_id)

            triggers = env['runbot.trigger'].search([('project_id', '=', project.id)])
            context.update({
                'active_category_id': category_id,
                'bundles': bundles,
                'project': project,
                'triggers': triggers,
                'trigger_display': trigger_display,
                'has_pr': has_pr,
                'search': search,
            })

        return request.render('runbot.bundles', context)

    @route([
        '/runbot/bundle/<model("runbot.bundle"):bundle>',
        '/runbot/bundle/<model("runbot.bundle"):bundle>/page/<int:page>',
        '/runbot/bundle/<string:bundle>',
        ], website=True, auth='public', type='http', sitemap=False)
    def bundle(self, bundle=None, page=1, limit=50, expand_custom=False, category=None, **kwargs):
        if isinstance(bundle, str):
            domain = [('name', '=', bundle)]
            if ':' in bundle:
                domain = [('branch_ids.pull_head_name', '=', bundle)]
            bundle = request.env['runbot.bundle'].search(domain, limit=1, order='id')
            if not bundle:
                raise NotFound
            slug = request.env['ir.http']._slug
            return werkzeug.utils.redirect(f'/runbot/bundle/{slug(bundle)}')
        category_id = int(category) if category and category.isdigit() else request.env['ir.model.data']._xmlid_to_res_id('runbot.default_category')
        domain = [('bundle_id', '=', bundle.id), ('hidden', '=', False), ('category_id', '=', category_id)]
        batch_count = request.env['runbot.batch'].search_count(domain)
        pager = request.website.pager(
            url='/runbot/bundle/%s' % bundle.id,
            url_args={'category': category} if category else None,
            total=batch_count,
            page=page,
            step=int(limit),
        )
        batchs = request.env['runbot.batch'].search(domain, limit=limit, offset=pager.get('offset', 0), order='id desc')
        last_batch = request.env['runbot.batch'].search(domain, limit=1, order='id desc')

        trigger_display = request.httprequest.cookies.get('trigger_display_%s' % bundle.project_id.id, None)
        if trigger_display is not None:
            trigger_display = [int(td) for td in trigger_display.split('-') if td]

        # compute if we should display the new batch button
        context = {
            'bundle': bundle,
            **self._slots_infos(),
            'batchs': batchs,
            'pager': pager,
            'project': bundle.project_id,
            'title': 'Bundle %s' % bundle.name,
            'active_category_id': category_id,
            'page_info_state': last_batch._get_global_result(),
            'expand_custom': expand_custom,
            'needs_update': bundle.last_batch and bundle.last_batch.sudo().needs_update(),
            'triggers': request.env['runbot.trigger'].search([('project_id', '=', bundle.project_id.id)]),
            'trigger_display': trigger_display,
        }

        return request.render('runbot.bundle', context)

    @route([
        '/runbot/bundle/<model("runbot.bundle"):bundle>/force',
        '/runbot/bundle/<model("runbot.bundle"):bundle>/force/<int:auto_rebase>',
    ], type='http', auth="user", methods=['GET', 'POST'], csrf=False)
    def force_bundle(self, bundle, auto_rebase=False, use_base_commits=False, **_post):
        if not request.env.user.has_group('runbot.group_runbot_advanced_user') and ':' not in bundle.name and not bundle.last_batch.needs_update():
            message = "Only users with a specific group can do that. Please contact runbot administrators"
            raise Forbidden(message)
        _logger.info('user %s forcing bundle %s', request.env.user.name, bundle.name)  # user must be able to read bundle
        batch = bundle.sudo()._force() or bundle.sudo().last_batch
        batch._log('Batch forced by %s', request.env.user.name)
        batch._prepare(auto_rebase=bool(auto_rebase), use_base_commits=str2bool(use_base_commits, False))
        batch._process()
        return werkzeug.utils.redirect('/runbot/batch/%s' % batch.id)

    @route(['/runbot/batch/<int:batch_id>'], website=True, auth='public', type='http', sitemap=False)
    def batch(self, batch_id=None, **kwargs):
        batch = request.env['runbot.batch'].browse(batch_id)
        context = {
            'batch': batch,
            'project': batch.bundle_id.project_id,
            'title': 'Batch %s (%s)' % (batch.id, batch.bundle_id.name),
            'page_info_state': batch._get_global_result(),
            **self._slots_infos(),
        }
        return request.render('runbot.batch', context)

    @route(['/runbot/batch/<int:batch_id>/prioritize'], website=True, auth='user', type='http', sitemap=False)
    def batch_priority(self, batch_id=None, **kwargs):
        batch = request.env['runbot.batch'].browse(batch_id)
        batch.sudo().priority_level = int(batch.create_date.timestamp() - 3600)
        return werkzeug.utils.redirect('/runbot/batch/%s' % batch_id)

    @route(['/runbot/batch/slot/<model("runbot.batch.slot"):slot>/build'], auth='user', type='http')
    def slot_create_build(self, slot=None, **kwargs):
        build = slot.sudo()._create_missing_build()
        return werkzeug.utils.redirect(f'/runbot/batch/{slot.batch_id.id}/build/{build.id}')

    @route([
        '/runbot/commit/<model("runbot.commit"):commit>',
        '/runbot/commit/<string(minlength=6, maxlength=40):commit_hash>',
    ], website=True, auth='public', type='http', sitemap=False)
    def commit(self, commit=None, commit_hash=None, **kwargs):
        if commit_hash:
            commit = request.env['runbot.commit'].search([('name', '=like', f'{commit_hash}%')], limit=1)
            if not commit.exists():
                raise NotFound()
            slug = request.env['ir.http']._slug
            return request.redirect(f"/runbot/commit/{slug(commit)}")
        status_list, last_status_by_context = commit._get_last_statuses()
        context = {
            'commit': commit,
            'project': commit.repo_id.project_id,
            'reflogs': request.env['runbot.ref.log'].search([('commit_id', '=', commit.id)]),
            'status_list': status_list,
            'last_status_by_context': last_status_by_context,
            'title': 'Commit %s' % commit.name[:8],
        }
        return request.render('runbot.commit', context)

    @route(['/runbot/commit/resend/<int:status_id>'], website=True, auth='user', type='http')
    def resend_status(self, status_id=None, **kwargs):
        CommitStatus = request.env['runbot.commit.status']
        status = CommitStatus.browse(status_id)
        if not status.exists():
            raise NotFound()
        last_status = CommitStatus.search([('commit_id', '=', status.commit_id.id), ('context', '=', status.context)], order='id desc', limit=1)
        if status != last_status:
            message = "Only the last status can be resent"
            raise Forbidden(message)
        if not last_status.sent_date or (datetime.datetime.now() - last_status.sent_date).seconds > 60:  # ensure at least 60sec between two resend
            new_status = status.sudo().copy()
            new_status.description = 'Status resent by %s' % request.env.user.name
            new_status._send()
            _logger.info('github status %s resent by %s', status_id, request.env.user.name)
        return werkzeug.utils.redirect('/runbot/commit/%s' % status.commit_id.id)

    @route([
        '/runbot/tree_hash/<string(minlength=6, maxlength=40):tree_hash>',
        '/runbot/<model("runbot.project"):project>/tree_hash/<string(minlength=6, maxlength=40):tree_hash>',
    ], website=True, auth='public', type='http', sitemap=False)
    def tree_hash(self, tree_hash=None, project=None, **kwargs):
        if not project:
            project = self.env.ref('runbot.main_project')
        if tree_hash:
            ref_logs = self.env["runbot.ref.log"].search([
                ("commit_id.repo_id.project_id", "=", project.id),
                ("commit_id.tree_hash", "=", tree_hash),
            ])
            if ref_logs:
                batches = self.env['runbot.batch'].search([('commit_link_ids.commit_id.tree_hash', '=', tree_hash)], order='create_date desc')
                context = {
                    'tree_hash': tree_hash,
                    'ref_logs': ref_logs,
                    'batches': batches,
                    'project': project,
                    'repo': ref_logs[0].branch_id.repo_id,
                }
                return request.render('runbot.tree_hash', context)
        raise NotFound

    @route([
        '/runbot/build/<int:build_id>/<operation>',
    ], type='http', auth="user", methods=['POST'], csrf=False)
    def build_operations(self, build_id, operation, **post):
        build = request.env['runbot.build'].sudo().browse(build_id)
        build.check_access('read')
        if operation == 'rebuild':
            build = build._rebuild()
        elif operation == 'kill':
            build._ask_kill()
        elif operation == 'wakeup':
            build._wake_up()

        return str(build.id)

    @route('/runbot/wake_up/<string:service>', type='http', auth='user', sitemap=False)
    def wake_up_service(self, service, **kwargs):
        """Landing page of requests to a build or dev container that is not running on the requested host"""
        use_ssl = request.env['ir.config_parameter'].sudo().get_param('runbot.use_ssl', default=True)
        scheme = 'https' if use_ssl else 'http'
        if match := re.match(r'^dev-(\d+)', service):
            container = request.env['runbot.dev.container'].browse(int(match[1])).exists()
            if not container:
                raise NotFound
            name, state, host = container.name, container.state, container.host
            if state in ('stopped', 'archived'):
                container.action_start()
            ready = state == 'running'
        elif match := re.match(r'^(\d+)-', service):
            build = request.env['runbot.build'].sudo().browse(int(match[1])).exists()
            if not build:
                raise NotFound
            build.check_access('read')
            name, state, host = build.dest, build.requested_action or build.local_state, build.host
            if state == 'done':
                build._wake_up()
            ready = state == 'running'
        else:
            raise NotFound
        # running services are only reachable once nginx is reloaded on their host, wait a bit before redirecting
        url = f'{scheme}://{service}.{host}' if ready else f'/runbot/wake_up/{service}'
        message = f'{name} is ready, redirecting' if ready else f'Waking up {name} ({state}), this page will refresh automatically'
        return Response(
            Markup('<html><head><meta http-equiv="refresh" content="%s;url=%s"/></head><body><p>%s</p></body></html>') % (3 if ready else 5, url, message),
            content_type='text/html',
        )

    @route([
        '/runbot/build/<int:build_id>',
        '/runbot/batch/<int:from_batch>/build/<int:build_id>',
    ], type='http', auth="public", website=True, sitemap=False)
    def build(self, build_id, search=None, from_batch=None, **post):
        build = request.env['runbot.build'].browse(build_id)
        route = None
        if from_batch:
            from_batch = request.env['runbot.batch'].browse(int(from_batch))
            route = build._get_route_from_batch(from_batch)
            if not route:
                # the url may have been forged replacing the build id, redirect to hide the batch
                return werkzeug.utils.redirect('/runbot/build/%s' % build_id)

            from_batch = from_batch.with_context(batch=from_batch)
        Build = request.env['runbot.build'].with_context(batch=from_batch)

        build = Build.browse(build_id)
        if not build.exists():
            return request.not_found()
        parent = (route and (route[-2] if len(route) > 1 else build.parent_id)) or build.parent_id
        if parent:
            siblings = (parent.children_ids | parent.linked_children_build_ids).sorted('id')
        else:
            siblings = (from_batch.slot_ids.build_id if from_batch else build).sorted('id')
        context = {
            'build': build,
            'from_batch': from_batch,
            'project': build.params_id.project_id,
            'title': 'Build %s' % build.id,
            'siblings': siblings,
            'page_info_state': build.global_result,
            # following logic is not the most efficient but good enough
            'prev_ko': next((b for b in reversed(siblings) if b.id < build.id and b.global_result != 'ok'), Build),
            'prev_bu': next((b for b in reversed(siblings) if b.id < build.id), Build),
            'next_bu': next((b for b in siblings if b.id > build.id), Build),
            'next_ko': next((b for b in siblings if b.id > build.id and b.global_result != 'ok'), Build),
            **self._slots_infos(),
        }
        return request.render("runbot.build", context)

    @route([
    '/runbot/build/search',
    ], website=True, auth='public', type='http', sitemap=False)
    def builds(self, limit=100, **kwargs):
        limit = min(int(limit), 1000)
        domain = []
        for key in ('config_id', 'version_id', 'project_id', 'trigger_id', 'create_batch_id.bundle_id', 'create_batch_id'):  # allowed params
            value = kwargs.get(key)
            if value:
                domain.append((f'params_id.{key}', '=', int(value)))

        for key in ('global_state', 'local_state', 'global_result', 'local_result'):
            value = kwargs.get(key)
            if value:
                domain.append((f'{key}', '=', value))

        for key in ('description',):
            if key in kwargs:
                value = kwargs.get(key)
                operator = 'ilike' if '%' in value else '='
                domain.append((f'{key}', operator, value))

        context = {
            'builds': request.env['runbot.build'].search(domain, limit=limit),
        }

        return request.render('runbot.build_search', context)

    @route(['/runbot/build/<int:build_id>/routes'], type='http', auth='public', website=True, sitemap=False)
    def build_routes(self, build_id, limit=200, **post):
        build = request.env['runbot.build'].browse(build_id)
        if not build.exists():
            return request.not_found()
        return request.render('runbot.build_routes', {
            'build': build,
            'routes': build._get_routes(limit=int(limit)),
            'title': 'Routes to build %s' % build.id,
        })

    @route([
        '/runbot/branch/<model("runbot.branch"):branch>',
        ], website=True, auth='public', type='http', sitemap=False)
    def branch(self, branch=None, **kwargs):
        pr_branch = branch.bundle_id.branch_ids.filtered(lambda rec: not rec.is_pr and rec.id != branch.id and rec.remote_id.repo_id == branch.remote_id.repo_id)[:1]
        branch_pr = branch.bundle_id.branch_ids.filtered(lambda rec: rec.is_pr and rec.id != branch.id and rec.remote_id.repo_id == branch.remote_id.repo_id)[:1]
        context = {
            'branch': branch,
            'project': branch.remote_id.repo_id.project_id,
            'title': 'Branch %s' % branch.name,
            'pr_branch': pr_branch,
            'branch_pr': branch_pr,
            }

        return request.render('runbot.branch', context)

    @route([
        '/runbot/glances',
        '/runbot/glances/<int:project_id>',
        ], type='http', auth='public', website=True, sitemap=False)
    def glances(self, project_id=None, **kwargs):
        project_ids = [project_id] if project_id else request.env['runbot.project'].search([]).ids  # search for access rights
        bundles = request.env['runbot.bundle'].search([('sticky', '=', True), ('project_id', 'in', project_ids)])
        pending_count, level, pending_assigned_count = self._pending()
        qctx = {
            'pending_count': pending_count,
            'pending_assigned_count': pending_assigned_count,
            'pending_level': level,
            'bundles': bundles,
            'title': 'Glances',
        }
        return request.render("runbot.glances", qctx)

    @route(['/runbot/monitoring',
            '/runbot/monitoring/<int:category_id>',
            '/runbot/monitoring/<int:category_id>/<int:view_id>'], type='http', auth='user', website=True, sitemap=False)
    def monitoring(self, category_id=None, view_id=None, **kwargs):
        pending_count, level, pending_assigned_count = self._pending()
        hosts_data = request.env['runbot.host'].search([])
        if category_id:
            category = request.env['runbot.category'].browse(category_id)
            assert category.exists()
        else:
            category = request.env.ref('runbot.nightly_category')
            category_id = category.id
        bundles = request.env['runbot.bundle'].search([('sticky', '=', True)])  # NOTE we dont filter on project
        qctx = {
            'category': category,
            'pending_count': pending_count,
            'pending_assigned_count': pending_assigned_count,
            'pending_level': level,
            'bundles': bundles,
            'hosts_data': hosts_data,
            'auto_tags': request.env['runbot.build.error']._disabling_tags(),
            'build_errors': request.env['runbot.build.error'].search([('random', '=', True)]),
            'kwargs': kwargs,
            'title': 'monitoring',
        }
        return request.render(view_id if view_id else "runbot.monitoring", qctx)

    @route(['/runbot/errors/assign/<int:build_error_id>',
            ], type='http', auth='user', methods=['POST'], csrf=False, sitemap=False)
    def build_errors_assign(self, build_error_id=None, **kwargs):
        build_error = request.env['runbot.build.error'].browse(build_error_id)
        if build_error.responsible:
            return build_error.responsible.name
        if request.env.user._is_internal():
            build_error.sudo().responsible = request.env.user
            return request.env.user.name
        return 'Error'

    @route(['/runbot/errors',
            '/runbot/errors/page/<int:page>',
            ], type='http', auth='public', website=True, sitemap=False)
    def build_errors(self, sort=None, page=1, limit=20, **kwargs):
        sort_order_choices = {
            'last_seen_date desc': 'Last seen date: Newer First',
            'last_seen_date asc': 'Last seen date: Older First',
            'build_count desc': 'Number seen: High to Low',
            'build_count asc': 'Number seen: Low to High',
            'responsible asc': 'Assignee: A - Z',
            'responsible desc': 'Assignee: Z - A',
            'team_id asc': 'Team',
            'name asc': 'Name',
        }

        sort_order = sort if sort in sort_order_choices else 'last_seen_date desc'
        limit = min(max(int(limit), 1), 100)

        BuildError = request.env['runbot.build.error']
        current_user_errors = current_team_errors = BuildError
        if not request.env.user._is_public():
            current_user_errors = BuildError.search(Domain('responsible', '=', request.env.user.id), order='last_seen_date desc, build_count desc')
            current_team_errors = BuildError.search(Domain([
                ('responsible', '=', False),
                ('team_id', 'in', request.env.user.runbot_team_ids.ids),
            ]), order='last_seen_date desc, build_count desc')
        domain = Domain([('responsible', '!=', request.env.user.id), ('build_count', '>', 1)])
        build_errors_count = BuildError.search_count(domain)
        url_args = {}
        url_args['sort'] = sort
        pager = request.website.pager(url='/runbot/errors/', url_args=url_args, total=build_errors_count, page=page, step=limit)

        build_errors = BuildError.search(domain, order=sort_order, limit=limit, offset=pager.get('offset', 0))

        qctx = {
            'current_user_errors': current_user_errors,
            'current_team_errors': current_team_errors,
            'build_errors': build_errors,
            'build_errors_count': build_errors_count,
            'title': 'Build Errors',
            'sort_order_choices': sort_order_choices,
            'sort_order': sort_order,
            'page': page,
            'pager': pager,
        }
        return request.render('runbot.build_error', qctx)

    @route([
        '/runbot/error/<int:build_error_id>',
        '/runbot/error/<string:build_error_slug>',
    ], type='http', auth='public', website=True, sitemap=False)
    def build_error_details(self, build_error_id=None, build_error_slug=None, **kwargs):
        if build_error_slug:
            # e.g. /runbot/error/some-error-name-42
            build_error_id = request.env['ir.http']._unslug(build_error_slug)[1]
            if not build_error_id:
                raise NotFound()
        build_error = request.env['runbot.build.error'].with_context(active_test=False).search([('id', '=', build_error_id)])
        if not build_error:
            raise NotFound()
        return request.render('runbot.build_error_details', {
            'build_error': build_error,
            'title': 'Error %s' % build_error.id,
        })

    @route(['/runbot/teams', '/runbot/teams/<model("runbot.team"):team>'], type='http', auth='user', website=True, sitemap=False)
    def team_dashboards(self, team=None, hide_empty=False, **kwargs):
        teams = request.env['runbot.team'].search([]) if not team else None
        domain = [('id', 'in', team.assignment_ids.ids)] if team else []

        # Sort & Filter
        sortby = kwargs.get('sortby', 'count')
        searchbar_sortings = {
            'date': {'label': 'Recently Seen', 'order': 'last_seen_date desc'},
            'count': {'label': 'Nb Seen', 'order': 'build_count desc'},
        }
        order = searchbar_sortings[sortby]['order']
        searchbar_filters = {
            'all': {'label': 'All', 'domain': []},
            'unassigned': {'label': 'Unassigned', 'domain': [('responsible', '=', False)]},
            'not_one': {'label': 'Seen more than once', 'domain': [('build_count', '>', 1)]},
        }

        for trigger in team.assignment_ids.trigger_ids if team else []:
            k = f'trigger_{trigger.name.lower().replace(" ", "_")}'
            searchbar_filters.update(
                {k: {'label': f'Trigger {trigger.name}', 'domain': [('trigger_ids', '=', trigger.id)]}},
            )

        filterby = kwargs.get('filterby', 'not_one')
        if filterby not in searchbar_filters:
            filterby = 'not_one'
        domain = Domain.AND([domain, searchbar_filters[filterby]['domain']])

        qctx = {
            'team': team,
            'teams': teams,
            'assignment_ids': request.env['runbot.build.error'].search(domain, order=order),
            'hide_empty': str2bool(hide_empty, False),
            'searchbar_sortings': searchbar_sortings,
            'sortby': sortby,
            'searchbar_filters': OrderedDict(sorted(searchbar_filters.items())),
            'filterby': filterby,
        }
        return request.render('runbot.team', qctx)

    @route(['/runbot/dashboards/<model("runbot.dashboard"):dashboard>'], type='http', auth='user', website=True, sitemap=False)
    def dashboards(self, dashboard=None, hide_empty=False, **kwargs):
        qctx = {
            'dashboard': dashboard,
            'hide_empty': str2bool(hide_empty, False),
        }
        return request.render('runbot.dashboard_page', qctx)

    def _get_stats_parents(self, top_builds):
        """Map the builds whose stats count in the given top builds to these top builds."""
        def without_orphans(tree):
            # orphan builds don't count in their parent, e.g. once replaced by a rebuild, nor do their children
            tree_no_prefetch = tree.with_context(prefetch_fields=False)
            orphan_ids = set(tree_no_prefetch.filtered('orphan_result').ids)
            if not orphan_ids:
                return tree
            return tree.browse([b.id for b in tree_no_prefetch if orphan_ids.isdisjoint(b.ancestors.ids)])

        builds = without_orphans(top_builds.search([('id', 'child_of', top_builds.ids)]))
        parents = defaultdict(set)
        for build in builds.with_context(prefetch_fields=False):
            parents[build.id].add(build.top_parent.id)

        # linked builds are top builds of their own tree, possibly linked to several builds
        linked_parents = defaultdict(set)
        for link in builds.child_link_ids.filtered(lambda link: not link.orphan_result):
            linked_parents[link.child_id.id] |= parents[link.parent_id.id]
        linked_builds = without_orphans(builds.search([('id', 'child_of', list(linked_parents))]))
        for build in linked_builds.with_context(prefetch_fields=False):
            parents[build.id] |= linked_parents[build.top_parent.id]
        return parents

    @route(['/runbot/stats/'], type='jsonrpc', auth="user", website=False, sitemap=False)
    def stats_json(self, bundle_id=False, trigger_id=False, key_category='', key_step=None, center_build_id=False, limit=100, **post):
        """ Json stats """
        trigger_id = trigger_id and int(trigger_id)
        bundle_id = bundle_id and int(bundle_id)
        center_build_id = center_build_id and int(center_build_id)
        limit = min(int(limit), 1000)

        trigger = request.env['runbot.trigger'].browse(trigger_id)
        bundle = request.env['runbot.bundle'].browse(bundle_id)
        if not trigger_id or not bundle_id or not trigger.exists() or not bundle.exists():
            return request.not_found()

        batch_domain = [
            ('state', '=', 'done'),
            ('bundle_id', '=', bundle_id),
            ('category_id', '=', trigger.category_id.id),
        ]
        batches = request.env['runbot.batch']
        if center_build_id:
            center_batch = request.env['runbot.build'].browse(center_build_id).slot_ids.batch_id.filtered(lambda b: b.bundle_id == bundle)
            if center_batch:
                center_batch_id = center_batch[0].id
                batches = batches.search(
                    Domain.AND([batch_domain, [('id', '>=', center_batch_id)]]),
                    order='id', limit=limit / 2)
                batch_domain = Domain.AND([batch_domain, [('id', '<=', center_batch_id)]])
                limit -= len(batches)
        batches |= batches.search(batch_domain, order='id desc', limit=limit)
        builds = batches.slot_ids.build_id.filtered(lambda b: b.params_id.trigger_id == trigger)
        if not builds:
            return {'stats': {}, 'dates': {}, 'builds': []}

        parents = self._get_stats_parents(builds)
        if not parents:
            # only orphan builds
            return {'stats': {}, 'dates': {}, 'builds': []}
        dates = {b.top_parent.id: b.create_date for b in builds.with_context(prefetch_fields=False)}
        query = "SELECT build_id, values FROM runbot_build_stat WHERE build_id IN %s AND category = %s"
        values = [tuple(parents), key_category]
        if key_step:
            step_query = "dynamic_step_name LIKE %s"
            values.append(key_step)
            if config_steps := request.env['runbot.build.config.step'].search([('name', '=like', key_step)]):
                # stats of a config step have no dynamic step name
                step_query += " OR (COALESCE(dynamic_step_name, '') = '' AND config_step_id IN %s)"
                values.append(tuple(config_steps.ids))
            query += f" AND ({step_query})"

        request.env.cr.execute(query, values)  # read manually is way faster than using orm
        res = {}

        for (build_id, values) in request.env.cr.fetchall():
            if values:
                for parent_id in parents[build_id]:
                    current_values = res.setdefault(parent_id, {})
                    for key, value in values.items():
                        if key in current_values:
                            current_values[key] += value
                        else:
                            current_values[key] = value
            # we need to update here to manage the post install case: we want to combine stats from all post_install childrens.
        # ordered on their first batch, a rebuild being newer than the builds of the next batches
        batch_per_build = {}
        for slot in batches.slot_ids.sorted(lambda slot: slot.batch_id.id):
            batch_per_build.setdefault(slot.build_id.id, slot.batch_id.id)
        return {
            'stats': res,
            'dates': dates,
            'builds': sorted(res, key=batch_per_build.get),
        }

    @route(['/runbot/stats/<model("runbot.bundle"):bundle>'], type='http', auth="user", website=True, sitemap=False)
    def modules_stats(self, bundle, search=None, **post):
        """Modules statistics"""
        top_builds = bundle.last_done_batch.slot_ids.build_id
        top_builds |= bundle.with_context(category_id=request.env.ref('runbot.nightly_category').id).last_done_batch.slot_ids.build_id
        parents = self._get_stats_parents(top_builds)
        all_stats = top_builds.browse(list(parents)).sudo().stat_ids
        category_per_trigger = {}
        step_per_trigger_category = {}
        all_categories = set()
        all_steps = set()
        all_triggers = set()
        for stat in all_stats:
            # as the stats route, the trigger of the top builds
            stat_triggers = top_builds.browse(parents[stat.build_id.id]).params_id.trigger_id
            has_stats = False
            for stat_trigger in stat_triggers:
                if stat_trigger.has_stats:
                    has_stats = True
                    all_triggers.add(stat_trigger)
                    category_per_trigger.setdefault(stat_trigger, set()).add(stat.category)
                    step_per_trigger_category.setdefault((stat_trigger, stat.category), set()).add(stat.dynamic_step_name or stat.config_step_id.name)
            if has_stats:
                all_categories.add(stat.category)
                all_steps.add(stat.dynamic_step_name or stat.config_step_id.name)
        all_triggers = sorted(all_triggers, key=lambda t: (t.category_id.id, t.sequence, t.id))
        main_trigger = all_triggers[0] if all_triggers else None
        context = {
            'category_triggers': {
                category: ','.join(str(trigger.id) for trigger in all_triggers if category in category_per_trigger[trigger])
                for category in all_categories
            },
            'step_scopes': {
                step: ','.join(f'{trigger.id}:{category}' for (trigger, category), steps in step_per_trigger_category.items() if step in steps)
                for step in all_steps
            },
            'category_per_trigger': category_per_trigger,
            'step_per_trigger_category': step_per_trigger_category,
            'bundle': bundle,
            'main_trigger': main_trigger,
            'all_categories': sorted(all_categories),
            'all_steps': sorted(all_steps),
            'all_triggers': all_triggers,
        }
        return request.render("runbot.modules_stats", context)

    @route(['/runbot/load_info'], type='http', auth="user", website=True, sitemap=False)
    def load_infos(self, host: str | None = None, **post):
        build_by_bundle = {}

        domain = [('local_state', 'in', ('pending', 'testing'))]
        if host:
            domain.append(('host', '=', host))

        for build in request.env['runbot.build'].search(domain, order='id'):
            build_by_bundle.setdefault(build.params_id.create_batch_id.bundle_id, []).append(build)

        build_by_bundle = list(build_by_bundle.items())
        build_by_bundle.sort(key=lambda x: -len(x[1]))
        pending_count, level, pending_assigned_count = self._pending()
        context = {
            'build_by_bundle': build_by_bundle,
            'pending_count': pending_count,
            'pending_assigned_count': pending_assigned_count,
            'pending_level': level,
            'hosts_data': request.env['runbot.host'].search([('assigned_only', '=', False)]),
        }

        return request.render("runbot.load_info", context)

    @route(['/runbot/queue'], type='http', auth="user", website=True, sitemap=False)
    def queue(self, **post):
        priority_builds, normal_builds, scheduled_builds, waiting_builds = request.env['runbot.runbot']._get_build_to_assign()
        queue = (
            [(build, 'priority') for build in priority_builds]
            + [(build, False) for build in normal_builds]
            + [(build, 'scheduled') for build in scheduled_builds]
            + [(build, 'waiting') for build in waiting_builds]
        )
        context = {
            'queue': queue,
        }
        context.update(self._slots_infos())
        return request.render("runbot.queue", context)

    @route([
        '/runbot/run/<build_id>',
        '/runbot/run/<build_id>/<db_suffix>',
    ], type='http', auth="public", website=True, sitemap=False)
    def access_running(self, build_id, db_suffix=None, **kwargs):
        build = request.env['runbot.build'].browse(int(build_id)).exists()
        run_url = build._get_run_url(db_suffix)
        _logger.info('Redirecting to %s', run_url)
        return werkzeug.utils.redirect(run_url)

    @route(['/runbot/parse_log/<model("ir.logging"):ir_log>'], type='http', auth='user', sitemap=False)
    def parse_log(self, ir_log, **kwargs):
        request.env['runbot.build.error']._parse_logs(ir_log, update_tags=True)
        return werkzeug.utils.redirect('/runbot/build/%s' % ir_log.build_id.id)

    @route(['/runbot/bundle/<int:bundle_id>/triggers/<string:action>'], type='http', auth='user', sitemap=False)
    def configure_bundle_triggers(self, bundle_id, action, expand_custom=False, **kwargs):
        if not request.env.user.has_group('runbot.group_user'):
            raise NotFound()

        bundle = request.env['runbot.bundle'].browse(bundle_id)
        if bundle.is_base or bundle.is_staging:
            raise NotFound()
        if action == 'disable_all':
            bundle.sudo()._configure_custom_trigger_start_mode('disabled')
        elif action == 'force_all':
            bundle.sudo()._configure_custom_trigger_start_mode('force')
        elif action == 'auto_all':
            bundle.sudo()._configure_custom_trigger_start_mode('auto')
        elif action == 'light_all':
            bundle.sudo()._configure_custom_trigger_start_mode('light')
        else:
            raise NotFound()
        if expand_custom:
            return werkzeug.utils.redirect(f'/runbot/bundle/{bundle_id}?expand_custom=1')
        return werkzeug.utils.redirect(f'/runbot/bundle/{bundle_id}')

    @route(['/runbot/bundle/<int:bundle_id>/toggle_freeze'], type='http', auth='user', sitemap=False)
    def toggle_freeze_tag(self, bundle_id, **kwargs):
        if not request.env.user.has_group('runbot.group_freeze_leader'):
            raise Forbidden("Only Freeze Leaders can toggle the next freeze tag")
        bundle = request.env['runbot.bundle'].browse(bundle_id)
        if not bundle.exists():
            raise NotFound()
        if bundle.is_base or bundle.is_staging:
            raise Forbidden("Base or Staging's bundle cannot be tagged")
        tag = bundle.project_id.next_freeze_tag_id
        if not tag:
            return request.redirect(f'/runbot/bundle/{bundle.id}')
        msg = f"freeze {bundle.project_id.next_freeze_tag_id.name}"
        if tag in bundle.tag_ids:
            bundle.sudo().tag_ids -= tag
            bundle.sudo().with_context(mail_create_nosubscribe=True).message_post(body=f"Removed from {msg}")
        else:
            bundle.sudo().tag_ids |= tag
            bundle.sudo().with_context(mail_create_nosubscribe=True).message_post(body=f"Added to {msg}")
        return request.redirect(f'/runbot/bundle/{bundle.id}')

    @route(['/runbot/trigger_custom/<int:trigger_custom_id>/set_mode/<string:mode>'], type='http', auth='user', sitemap=False)
    def configure_custom_trigger(self, trigger_custom_id, mode, **kwargs):
        if not request.env.user.has_group('runbot.group_user'):
            raise NotFound()
        trigger_custom = request.env['runbot.bundle.trigger.custom'].browse(trigger_custom_id)
        bundle = trigger_custom.bundle_id
        if bundle.is_base or bundle.is_staging:
            raise NotFound()

        trigger_custom.sudo().start_mode = mode
        return werkzeug.utils.redirect(f'/runbot/bundle/{trigger_custom.bundle_id.id}?expand_custom=1')

    @route(['/runbot/trigger/report/<model("runbot.trigger"):trigger_id>'], type='http', auth='user', website=True, sitemap=False)
    def report_view(self, trigger_id=None, **kwargs):
        return request.render("runbot.trigger_report", {
            'trigger': trigger_id,
            'project': trigger_id.project_id,
        })

    @route([
        '/runbot/dockerfile',
        '/runbot/dockerfile/<int:dockerfile_id>',
        '/runbot/dockerfile/tag/<string:docker_tag>',
        '/runbot/dockerfile/result/<string:dockerfile_result_id>',
        '/runbot/dockerfile/version/<string:version>',
    ], type='http', auth='public', sitemap=False)
    def dockerfile_content(self, dockerfile_id=None, version=None, docker_tag=None, dockerfile_result_id=None, **kwargs):
        dockerfile_sudo = request.env['runbot.dockerfile'].sudo()
        dockerfile_result = None
        if 'id' in kwargs:
            dockerfile_id = int(kwargs['id'])
        if dockerfile_id:  # keep 'id' for historical reasons
            dockerfile = dockerfile_sudo.browse(dockerfile_id).exists()
        elif docker_tag:
            dockerfile = dockerfile_sudo.search([('image_tag', '=', docker_tag)])
        elif version:
            dockerfile = dockerfile_sudo.search([('version_ids.name', '=', version)])
        elif dockerfile_result_id:
            dockerfile_result = request.env['runbot.docker_build_result'].sudo().browse(int(dockerfile_result_id)).exists()
            dockerfile = dockerfile_result.dockerfile_id
        else:
            raise NotFound

        if dockerfile.public_visibility or request.env.user.has_group('runbot.group_runbot_admin'):
            if dockerfile_result:
                render = dockerfile_result.content
            else:
                render = dockerfile.layer_ids.render_layers({
                'USERUID': '${USERUID}',
                'USERGID': '${USERGID}',
                'USERNAME': '${USERNAME}',
            })
            return Response(response=render, status=200, mimetype='text/plain')

        if dockerfile:
            _logger.error('Trying to access a non public docker image')
        raise NotFound

    @route([
        '/runbot/dockerfile_result/<int:dockerfile_result_id>',
        '/runbot/dockerfile_result/<dockerfile_tag>/<dockerfile_hash>',
    ], type='http', auth='public', website=True, sitemap=False)
    def dockerfile_result(self, dockerfile_result_id=None, dockerfile_tag=None, dockerfile_hash=None, **kwargs):
        dockerfile_result_sudo = request.env['runbot.docker_build_result'].sudo()
        if dockerfile_result_id:
            dockerfile_result = dockerfile_result_sudo.browse(dockerfile_result_id).exists()
        elif dockerfile_tag and dockerfile_hash:
            dockerfile_tag = dockerfile_tag.removesuffix('.future')
            dockerfile_result = dockerfile_result_sudo.search([('dockerfile_id.image_tag', '=', dockerfile_tag), ('identifier', '=', dockerfile_hash[:12])], limit=1, order='id desc')
        else:
            raise NotFound

        if not dockerfile_result:
            raise NotFound

        dockerfile = dockerfile_result.dockerfile_id

        if not (dockerfile_result.dockerfile_id.public_visibility or request.env.user.has_group('runbot.group_runbot_admin')):
            raise NotFound

        future_result = dockerfile._get_last_successful_result_for_ident(dockerfile.image_future_identifier)
        current_result = dockerfile._get_last_successful_result_for_ident(dockerfile.image_identifier)

        return request.render("runbot.docker_result_template", {
            'dockerfile_result': dockerfile_result,
            'dockerfile': dockerfile,
            'future_result': future_result,
            'current_result': current_result,
        })

    @route([
        '/runbot/dockerfile_result/diff/<string:result_ids>',
    ], type='http', auth='public', website=True, sitemap=False)
    def dockerfile_result_diff(self, result_ids, **kwargs):
        max_results = 100
        result_ids = result_ids.split(',')
        if len(result_ids) > max_results:
            raise BadRequest(f'At most {max_results} results can be compared')
        try:
            result_ids = [int(result_id) for result_id in result_ids]
        except ValueError:
            raise NotFound
        results = request.env['runbot.docker_build_result'].sudo().browse(result_ids)
        if len(set(result_ids)) < 2 or len(results.exists()) != len(set(result_ids)):
            raise NotFound
        if not (all(results.dockerfile_id.mapped('public_visibility')) or request.env.user.has_group('runbot.group_runbot_admin')):
            raise NotFound
        diffs = []
        for result_a, result_b in pairwise(results):
            diff = result_a._getdocker_metadata_diff(result_b.id)
            diffs.append((result_a, result_b, {key: [value] if isinstance(value, str) else value for key, value in diff.items()}))
        return request.render("runbot.docker_result_diff_template", {
            'diffs': diffs[::-1],
        })

    @route([
        '/runbot/batches/ids/<string:batch_ids>',
        '/runbot/batches/ids/<string:batch_ids>/<model("runbot.build.error"):build_error>',
        '/runbot/batches/<int:project_id>/<int:category_id>/<batches_date>',
        '/runbot/batches/<int:project_id>/<int:category_id>/<batches_date>/<model("runbot.build.error"):build_error>',
        ], type='http', auth="public", website=True, sitemap=False)
    def batches_by_date(self, batch_ids=None, project_id=None, category_id=None, batches_date=None, build_error=None, title=None, **kwargs):
        limit = int(kwargs.get('limit', 25)) if int(kwargs.get('limit', 25)) < 100 else 25
        try:
            start_date = fields.Date.from_string(batches_date)
        except ValueError:
            raise NotFound
        if batch_ids:
            batch_ids = [int(bid) for bid in batch_ids.split(',')]
            batches = request.env['runbot.batch'].browse(batch_ids).exists().sorted(lambda b: b.bundle_id.version_id.number, reverse=True)
            if not batches:
                raise NotFound
            next_date_url = None
            previous_date_url = None
        else:
            end_date = start_date + relativedelta(days=1)
            next_date_url = f'/runbot/batches/{project_id}/{category_id}/{end_date}/{build_error.id if build_error else ""}'
            previous_date_url = f'/runbot/batches/{project_id}/{category_id}/{start_date - relativedelta(days=1)}/{build_error.id if build_error else ""}'
            batches = request.env["runbot.batch"].search([
                ("category_id", "=", category_id),
                ("bundle_id.project_id", "=", project_id),
                ("create_date", ">=", start_date),
                ("create_date", "<", end_date),
            ], limit=limit)

        builds_by_batch_id = None
        if build_error:
            builds_by_batch_id = {}
            for batch in batches:
                builds_by_batch_id[batch.id] = build_error.build_ids.filtered_domain([('id', 'child_of', batch.slot_ids.build_id.ids)])

        build_error = build_error if build_error else request.env['runbot.build.error']
        diff_versions_filter = build_error.version_ids
        diff_repos_filter = build_error.trigger_ids.dependency_ids
        commit_link_details_url = f'/runbot/commit_link/details/{",".join(map(str, batches.commit_link_ids.ids))}'

        return request.render("runbot.batches_by_date", {
            'build_error': build_error,
            'title': title,
            'batches_date': batches_date,
            'batches': batches,
            'next_date_url': next_date_url,
            'previous_date_url': previous_date_url,
            'commit_link_details_url': commit_link_details_url,
            'builds_by_batch_id': builds_by_batch_id,
            'category': request.env['runbot.category'].browse(category_id),
            'diff_versions_filter': diff_versions_filter,
            'diff_repos_filter': diff_repos_filter,
        })

    @route([
        "/runbot/commit_link/details/<string:commit_link_ids>",
        ], type="http", auth="user", website=True, sitemap=False)
    def commit_links_diffs(self, commit_link_ids=None, versions_filter_ids=None, repos_filter_ids=None, **kwargs):
        commit_links = request.env['runbot.commit.link'].browse([int(id) for id in commit_link_ids.split(',')])
        if versions_filter_ids:
            vids = [int(v) for v in versions_filter_ids.split(',')]
            commit_links = commit_links.filtered_domain([('branch_id.bundle_id.version_id.id', 'in', vids)])
        if repos_filter_ids:
            rids = [int(r) for r in repos_filter_ids.split(',')]
            commit_links = commit_links.filtered_domain([('branch_id.repo_id.id', 'in', rids)])
        diff_by_commit_link_ids = {}
        popot_filter = ":!*.po :!*.pot"
        git_show_filter = ["--", "."] + popot_filter.split()
        selected_commit_links = request.env['runbot.commit.link']
        for commit_link in commit_links:
            if commit_link.merge_base_commit_id:
                git_show_argument = f"{commit_link.merge_base_commit_id.name}..{commit_link.commit_id.name}"
                try:
                    diff = commit_link.commit_id.repo_id.sudo()._git(['show', git_show_argument] + git_show_filter, errors='ignore').removeprefix('commit ')
                except CalledProcessError as e:
                    diff = f'Error with command git command:\n{e.cmd}\n{e.stdout}'
                diff_by_commit_link_ids[commit_link.id] = diff
                selected_commit_links |= commit_link

        return request.render("runbot.commit_link_details", {
            'commit_links': selected_commit_links,
            'diff_by_commit_link_ids': diff_by_commit_link_ids,
        })

    @route([
        '/runbot/json/last_batches_infos',
        '/runbot/json/last_batches_infos/<int:project_id>',
        ], type='http', auth='public', website=True, sitemap=False)
    def repos_heads(self, project_id=None, bundle_name=None, **kwargs):
        project_id = project_id or request.env.ref('runbot.main_project').id
        domain = [('project_id', '=', project_id)]
        if bundle_name:
            domain = Domain.AND([domain, [('name', '=', bundle_name)]])
        else:
            domain = Domain.AND([domain, [('sticky', '=', True)]])
        bundles = request.env['runbot.bundle'].search(domain, order='id desc, name')
        last_batches_infos = dict()
        for bundle in bundles:
            batch = bundle.last_batch if bundle.last_batch.state != 'preparing' else bundle.last_done_batch
            last_batches_infos[bundle.name] = {
                "commits": [
                    {
                        "repo": commit_link.commit_id.repo_id.name,
                        "head": commit_link.commit_id.name,
                        "match_type": commit_link.match_type,
                    }
                    for commit_link in batch.commit_link_ids
                ],
                "autotags": request.env["runbot.build.error"].sudo()._disabling_tags(build_id=batch.slot_ids.build_id[0]),
            }
        return request.make_json_response(last_batches_infos)

    @route([
        '/runbot/bundle/tag/<model("runbot.bundle.tag"):bundle_tag_id>',
        '/runbot/<model("runbot.project"):project>/bundle/tag/<model("runbot.bundle.tag"):bundle_tag_id>',
        ], type="http", auth="user", website=True, sitemap=False)
    def bundles_by_tag(self, bundle_tag_id=None, project=None, **kwargs):
        projects = self.env['runbot.project'].search([('hidden', '=', False)])
        if not project and projects:
            project = projects[0]
        bundles_by_team = defaultdict(list)
        bundles = self.env['runbot.bundle'].search([('tag_ids', 'in', bundle_tag_id.id)])
        nb_bundles_done = len(bundles.filtered(lambda b: b.has_pr and not b.has_active_pr))
        for bundle in bundles:
            bundles_by_team[bundle.team_id.name or 'No Team Defined'].append(bundle)

        qctx = {
            'tag': bundle_tag_id,
            'bundles': bundles,
            'bundles_by_team': bundles_by_team,
            'nb_bundles_done': nb_bundles_done,
        }
        return request.render('runbot.bundles_by_tag', qctx)

    @route([
        '/runbot/versions',
        ], website=True, auth='public', type='http', sitemap=False)
    def versions(self, **kwargs):
        project = self.env.ref('runbot.main_project')
        bundles = self.env['runbot.bundle'].sudo().search([('is_base', '=', True), ('project_id', '=', project.id), ('sticky', '=', True)])
        qctx = {
            'category': self.env.ref('runbot.nightly_category'),
            'project': project,
            'bundles': bundles,
            'keys': ['os_version', 'python_version', 'chrome_version', 'psql_version', 'pip_freeze', 'packages'],
        }
        return request.render('runbot.versions', qctx)

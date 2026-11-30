import glob
import logging
import random
import re
import shutil
import signal
import subprocess
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import docker
import psutil
from requests.exceptions import HTTPError

from odoo import fields, models
from odoo.exceptions import UserError
from odoo.tools import config, file_open

from ..common import dest_reg, os, sanitize
from ..container import docker_ps, docker_stop, docker_inspect_container

_logger = logging.getLogger(__name__)


class Runbot(models.AbstractModel):
    _name = 'runbot.runbot'
    _description = 'Base runbot model'

    def _commit(self):
        self.env.cr.commit()
        self.env.cache.invalidate()
        self.env.clear()

    def _root(self):
        """Return root directory of repository"""
        return os.path.abspath(os.sep.join([os.path.dirname(__file__), '../static']))

    def _path(self, *path_parts):
        """Return the repo build path"""
        root = self.env['runbot.runbot']._root()
        file_path = os.path.normpath(os.sep.join([root] + [sanitize(path) for path_part in path_parts for path in path_part.split(os.sep) if path]))
        if not file_path.startswith(root):
            raise UserError('Invalid path')
        return file_path

    def _scheduler(self, host):
        self._gc_testing(host)
        self._commit()
        processed = 0
        for build in host._get_builds([('requested_action', 'in', ['wake_up', 'deathrow'])]):
            build = build.browse(build.id)
            processed += 1
            build._process_requested_actions()
            self._commit()
        if host._process_messages():
            self._commit()
        testing_builds = host._get_builds([('local_state', '=', 'testing')])
        host._process_logs(testing_builds)
        self._commit()
        self._docker_check_oom_kills(testing_builds)
        self._commit()
        for build in host._get_builds([('local_state', 'in', ['testing', 'running'])]) | self._get_builds_to_init(host):
            build = build.browse(build.id)  # remove preftech ids, manage build one by one
            result = build._schedule()
            if result:
                processed += 1
            self._commit()
            if callable(result):
                result()  # start docker
                self._commit()
        for build in host._get_builds([('global_state', 'in', ['pending', 'testing', 'waiting', 'running'])]):
            build = build.browse(build.id)  # remove preftech ids, manage build one by one
            build._update_globals()
            self._commit()
        self._gc_running(host)
        self._commit()
        self._gc_memory_pressure(host)
        self._commit()
        for container in self.env['runbot.dev.container'].search([('host', '=', host.name), ('state', 'in', ('pending', 'running', 'stopped'))]):
            if container._schedule():
                processed += 1
            self._commit()
        self._archive_stopped_builds(host)
        self._commit()
        self._reload_nginx()
        self._commit()
        return processed

    def _get_build_to_assign(self):
        non_allocated_domain = [('local_state', '=', 'pending'), ('host', '=', False)]
        build_to_assign = self.env['runbot.build'].search(non_allocated_domain, order='priority_level')
        waiting_builds = build_to_assign.filtered(lambda b: b.params_id.reference_build_id and b.params_id.reference_build_id.local_state not in ('running', 'done'))
        build_to_assign -= waiting_builds
        priority_builds = build_to_assign.filtered(lambda b: b.build_type == 'priority' or b.config_id.use_extra_slot)
        build_to_assign -= priority_builds
        scheduled_builds = build_to_assign.filtered(lambda b: b.build_type == 'scheduled')
        normal_builds = build_to_assign - scheduled_builds
        return priority_builds, normal_builds, scheduled_builds, waiting_builds

    def _assign_pending_builds(self):
        _logger.info('Assigning pending builds to hosts')
        priority_builds, normal_builds, scheduled_builds, __ = self._get_build_to_assign()

        hosts = self.env['runbot.host'].search([('is_builder', '=', True), ('assigned_only', '=', False)])
        builders = hosts.filtered(lambda host: host.nb_worker > 0 and host._accepts('build'))
        usage_by_host = hosts._get_resource_usage()
        self._commit()  # avoid to lock builds for too long in case one of them is modified during the assignment process

        def assign(model, assignments, values_for_host):
            for host_name, ids in assignments.items():
                records = self.env[model].browse(ids)
                _logger.info('Assigning %s %s to host %s', model, records.ids, host_name)
                records.invalidate_recordset()  # should be done by _commit() but lets be safe and explicit
                for record in records:  # rebrowse to only prefetch the concerned records
                    values = values_for_host(record, host_name)
                    if values:
                        record.write(values)
                    else:
                        _logger.warning('%s %s was already assigned or is not pending anymore, skipping assignment', model, record.id)
                self._commit()

        def best_host(candidates, slots_modifier=None):
            def free(host):
                usage = usage_by_host[host.name]
                free_slots = ((host.nb_worker + slots_modifier) or host.nb_worker) - usage['builds'] if slots_modifier is not None else 0
                return (free_slots, host.mem_allocatable - usage['mem'], host.cpu_allocatable - usage['cpu'])
            return max(candidates, key=free)

        for builds, slots_modifier in [(priority_builds, 1), (normal_builds, 0), (scheduled_builds, -1)]:
            assignments = defaultdict(list)
            nb_slots = {host.name: (host.nb_worker + slots_modifier) or host.nb_worker for host in builders}
            for build in builds:
                if not any(usage_by_host[host.name]['builds'] < nb_slots[host.name] for host in builders):
                    break  # no slot left anywhere for this tier
                candidates = [host for host in builders if host._fits(usage_by_host[host.name], build.cpu_request, build.mem_max, nb_slots[host.name])]
                if not candidates:
                    continue  # doesn't fit anywhere for now, smaller builds may
                host = best_host(candidates, slots_modifier)
                usage = usage_by_host[host.name]
                usage['builds'] += 1
                usage['cpu'] += build.cpu_request
                usage['mem'] += build.mem_max
                assignments[host.name].append(build.id)
            assign('runbot.build', assignments, lambda build, host_name: {'host': host_name} if not build.host and build.local_state == 'pending' else None)

        # archived running builds to wake up on another host
        wake_up_builds = self.env['runbot.build'].search([('requested_action', '=', 'wake_up'), ('host', '=', False), ('local_state', '=', 'done')])
        assignments = defaultdict(list)
        for build in wake_up_builds:
            candidates = [host for host in builders if host._fits(usage_by_host[host.name], 0, build.mem_request)]
            if candidates:
                host = best_host(candidates)
                usage_by_host[host.name]['mem'] += build.mem_request
                assignments[host.name].append(build.id)
        assign('runbot.build', assignments, lambda build, host_name: {'host': host_name} if not build.host and build.requested_action == 'wake_up' else None)

        # dev containers
        containers = self.env['runbot.dev.container'].search([('state', '=', 'pending'), ('host', '=', False)], order='id')
        assignments = defaultdict(list)
        for container in containers:
            candidates = [host for host in hosts if host._accepts(container.category_id.code) and host._fits(usage_by_host[host.name], container.cpu_request, container.mem_request)]
            if candidates:
                host = best_host(candidates)
                usage_by_host[host.name]['cpu'] += container.cpu_request
                usage_by_host[host.name]['mem'] += container.mem_request
                assignments[host.name].append(container.id)
        assign('runbot.dev.container', assignments, lambda container, host_name: {'host': host_name} if not container.host and container.state == 'pending' else None)

    def _get_builds_to_init(self, host):
        domain_host = host._get_build_domain()
        used_slots = len(host._get_builds([('local_state', '=', 'testing')]))
        available_slots = host.nb_worker - used_slots
        build_to_init = self.env['runbot.build']
        if available_slots > 0:
            build_to_init |= self.env['runbot.build'].search(domain_host + [('local_state', '=', 'pending')], limit=available_slots)
        if available_slots + 1 > 0:
            build_to_init |= self.env['runbot.build'].search(domain_host + [('local_state', '=', 'pending'), ('build_type', '=', 'priority')], limit=1)
        if not build_to_init or not (host.cpu_allocatable or host.mem_allocatable):
            return build_to_init
        # builds can be assigned by other ways than the assigner (keep_host, assigned_only hosts), check resources again
        usage = host._get_resource_usage(include_pending=False)[host.name]
        fitting_builds = self.env['runbot.build']
        for build in build_to_init:
            nb_slots = host.nb_worker + (1 if build.build_type == 'priority' else 0)
            if host._fits(usage, build.cpu_request, build.mem_max, nb_slots):
                usage['builds'] += 1
                usage['cpu'] += build.cpu_request
                usage['mem'] += build.mem_max
                fitting_builds |= build
        return fitting_builds

    def _gc_running(self, host):
        running_max = host._get_running_max()
        Build = self.env['runbot.build']
        cannot_be_killed_ids = host._get_builds([('gc_running_date', '>', fields.Date.today())]).ids
        sticky_bundles = self.env['runbot.bundle'].search([('sticky', '=', True), ('project_id.keep_sticky_running', '=', True)])
        cannot_be_killed_ids += [
            build.id
            for build in sticky_bundles.mapped('last_batchs.slot_ids.build_id')
            if build.host == host.name
        ][:running_max]
        build_ids = host._get_builds([('local_state', '=', 'running'), ('id', 'not in', cannot_be_killed_ids)], order='job_start desc').ids
        for build in Build.browse(build_ids)[running_max:]:
            build._kill(None)
        stop_after = self.env['runbot.workload.category']._get('build').stop_after
        if stop_after:
            limit = fields.Datetime.now() - timedelta(minutes=stop_after)
            for build in Build.browse(build_ids)[:running_max]:
                last_activity = self._last_http_activity(build.dest, build.job_start)
                if build.local_state == 'running' and last_activity and last_activity < limit:
                    build._log('_gc_running', f'Stopped after {stop_after} minutes without activity')
                    build._kill(None)

    def _gc_memory_pressure(self, host):
        """Stop the least recently active service if the host is low on memory"""
        if not host.mem_min_available:
            return
        available = psutil.virtual_memory().available / 1024 ** 3
        if available >= host.mem_min_available:
            return
        candidates = []
        running_builds = host._get_builds([('local_state', '=', 'running'), '|', ('gc_running_date', '=', False), ('gc_running_date', '<=', fields.Date.today())])
        for build in running_builds:
            candidates.append((self._last_http_activity(build.dest, build.job_start) or datetime.min, build))
        for container in self.env['runbot.dev.container'].search([('host', '=', host.name), ('state', '=', 'running')]):
            candidates.append((self._last_http_activity(container.container_name, container.start_date) or datetime.min, container))
        if not candidates:
            _logger.warning('Host is low on memory (%.1f GiB available) but no service can be stopped', available)
            return
        __, service = min(candidates, key=lambda candidate: candidate[0])
        _logger.warning('Host is low on memory (%.1f GiB available), stopping %s', available, service.display_name)
        if service._name == 'runbot.build':
            service._log('_gc_memory_pressure', f'Stopped because the host is low on memory ({available:.1f} GiB available)')
            service._kill(None)
        else:
            docker_stop(service.container_name, service._path())
            service._set_stopped()

    def _archive_stopped_builds(self, host):
        """Archive one stopped running build per call, so that it can be restored later, possibly on another host"""
        archive_after = self.env['runbot.workload.category']._get('build').archive_after
        if not archive_after or not self._archive_root():
            return
        build = host._get_builds([
            ('local_state', '=', 'done'),
            ('service_stop_date', '<', fields.Datetime.now() - timedelta(hours=archive_after)),
            ('archive_path', '=', False),
        ], order='service_stop_date')[:1]
        if not build:
            return
        if not os.path.exists(build._path('postgres')):
            build.archive_path = 'none'  # nothing worth archiving (cleaned or no database)
            return
        try:
            build.archive_path = self._archive_folder(build._path(), build.dest)
            build._log('_archive', f'Build archived in {build.archive_path}')
        except Exception:
            _logger.exception('Failed to archive build %s', build.dest)
            build.archive_path = 'failed'

    def _last_http_activity(self, name, default=None):
        """Last request routed by nginx to the service `name`, or default if more recent"""
        try:
            timestamp = os.path.getmtime(self._path('nginx', 'activity', f'{name}.log'))
            last_activity = datetime.fromtimestamp(timestamp, timezone.utc).replace(tzinfo=None)
        except FileNotFoundError:
            last_activity = None
        candidates = [date for date in (last_activity, default) if date]
        return max(candidates) if candidates else None

    def _archive_root(self):
        return self.env['ir.config_parameter'].sudo().get_param('runbot.archive_path', '')

    def _archive_folder(self, folder, name):
        """Archive folder in the archive path, returns the archive path or False if archiving is not configured"""
        root = self._archive_root()
        if not root:
            return False
        os.makedirs(root, exist_ok=True)
        use_zstd = bool(shutil.which('zstd'))
        target = os.path.join(root, f'{name}.tar.{"zst" if use_zstd else "gz"}')
        tmp_target = f'{target}.tmp'
        subprocess.run(['tar', '--zstd' if use_zstd else '--gzip', '-cf', tmp_target, '-C', os.path.dirname(folder), os.path.basename(folder)], check=True)
        os.replace(tmp_target, target)  # only expose complete archives
        return target

    def _restore_folder(self, archive, folder):
        """Replace folder by the content of an archive created by _archive_folder"""
        tmp_folder = f'{folder}.restore'
        shutil.rmtree(tmp_folder, ignore_errors=True)
        os.makedirs(tmp_folder)
        subprocess.run(['tar', '-xf', archive, '-C', tmp_folder], check=True)
        shutil.rmtree(folder, ignore_errors=True)
        os.replace(os.path.join(tmp_folder, os.path.basename(folder)), folder)
        shutil.rmtree(tmp_folder, ignore_errors=True)

    def _gc_testing(self, host):
        """garbage collect builds that could be killed"""
        # decide if we need room
        Build = self.env['runbot.build']
        domain_host = host._get_build_domain()
        testing_builds = Build.search(domain_host + [('local_state', 'in', ['testing', 'pending']), ('message_ids', '=', False)])
        used_slots = len(testing_builds)
        available_slots = host.nb_worker - used_slots
        nb_pending = Build.search_count([('local_state', '=', 'pending'), ('host', '=', False)])
        if available_slots > 0 or nb_pending == 0:
            return

        killable_build = []

        for build in testing_builds:
            if build.top_parent.killable:
                killable_build.append(build.top_parent)
                continue
            # a build can have multiple parents but no direct parent id
            # in this cas we can kill under two conditions:
            # - the build is not linked to any parent non killable build (or the link are orphan_result)
            # - the build won't be linked again to any
            if not build.parent_id and build.parent_link_ids:
                has_alive_parent = not all(l.orphan_result or l.parent_id.top_parent.killable for l in build.parent_link_ids)
                if not has_alive_parent:
                    top_parents = build.linked_parent_build_ids.top_parent
                    candidate_batches = top_parents.slot_ids.batch_id.bundle_id.last_batch.filtered(lambda b: b.state in ['preparing', 'ready'])
                    if any(candidate_batche.state == 'preparing' for candidate_batche in candidate_batches):
                        continue
                    if any(batch.slot_ids.filtered(lambda s: s.trigger_id in top_parents.trigger_id and (not s.build_id or s.build_id.local_state != 'done')) for batch in candidate_batches):
                        continue
                    killable_build.append(build.top_parent)
                    continue

        for build in killable_build:
            build._ask_kill(message='Build automatically killed, new build found.')

    def _reload_nginx(self):
        env = self.env
        settings = {}
        settings['port'] = config.get('http_port')
        settings['runbot_static'] = self.env['runbot.runbot']._root() + os.sep
        settings['base_url'] = self.get_base_url()
        nginx_dir = self.env['runbot.runbot']._path('nginx')
        settings['nginx_dir'] = nginx_dir
        settings['re_escape'] = re.escape
        host_name = self.env['runbot.host']._get_current_name()
        settings['host_name'] = self.env['runbot.host']._get_current_name()

        settings['builds'] = env['runbot.build'].search([('local_state', '=', 'running'), ('host', '=', host_name)])
        settings['dev_containers'] = env['runbot.dev.container'].search([('state', '=', 'running'), ('host', '=', host_name)])
        os.makedirs(os.path.join(nginx_dir, 'activity'), exist_ok=True)

        nginx_config = env['ir.ui.view']._render_template("runbot.nginx_config", settings)
        os.makedirs(nginx_dir, exist_ok=True)
        content = None
        nginx_conf_path = self.env['runbot.runbot']._path('nginx', 'nginx.conf')
        content = ''
        if os.path.isfile(nginx_conf_path):
            with file_open(nginx_conf_path, 'r') as f:
                content = f.read()
        if content != nginx_config:
            _logger.info('reload nginx')
            with open(nginx_conf_path, 'w') as f:
                f.write(str(nginx_config))
            try:
                pid = int(file_open(self.env['runbot.runbot']._path('nginx', 'nginx.pid')).read().strip(' \n'))
                os.kill(pid, signal.SIGHUP)
            except Exception:
                _logger.info('start nginx')
                if subprocess.call(['/usr/sbin/nginx', '-p', nginx_dir, '-c', 'nginx.conf']):
                    # obscure nginx bug leaving orphan worker listening on nginx port
                    if not subprocess.call(['pkill', '-f', '-P1', 'nginx: worker']):
                        _logger.warning('failed to start nginx - orphan worker killed, retrying')
                        subprocess.call(['/usr/sbin/nginx', '-p', nginx_dir, '-c', 'nginx.conf'])
                    else:
                        _logger.warning('failed to start nginx - failed to kill orphan worker - oh well')

    def _fetch_loop_turn(self, host, pull_info_failures, default_sleep=1):
        with self._manage_host_exception(host) as manager:
            repos = self.env['runbot.repo'].search([('mode', '!=', 'disabled')])
            processing_batch = self.env['runbot.batch'].search([('state', 'in', ('preparing', 'ready'))], order='id asc')
            preparing_batch = processing_batch.filtered(lambda b: b.state == 'preparing')
            self._commit()
            for repo in repos:
                try:
                    repo._update_batches(force=bool(preparing_batch), ignore=pull_info_failures)
                    self._commit() # commit is mainly here to avoid to lose progression in case of fetch failure or concurrent update
                except HTTPError as e:
                    # Sometimes a pr pull info can fail.
                    # - Most of the time it is only temporary and it will be successfull on next try.
                    # - In some rare case the pr will always fail (github inconsistency) The pr exists in git (for-each-ref) but not on github api.
                    # For this rare case, we store the pr in memory in order to unstuck other pr/branches update.
                    # We consider that this error should not remain, in this case github needs to fix this inconsistency.
                    # Another solution would be to create the pr with fake pull info. This idea is not the best one
                    # since we want to avoid to have many pr with fake pull_info in case of temporary failure of github services.
                    # With this solution, the pr will be retried once every 15 minutes
                    # We dont except to have pr with this kind of persistent failure more than every few mounths/years.
                    self.env.cr.rollback()
                    self.env.clear()
                    pull_number = e.response.url.split('/')[-1]
                    pull_info_failures[pull_number] = time.time()
                    self._warning('Pr pull info failed for %s', pull_number)
                    self._commit()

            if processing_batch:
                for batch in processing_batch:
                    if batch._process():
                        self._commit()
            self._commit()


            # cleanup old pull_info_failures
            for pr_number, t in pull_info_failures.copy().items():
                if t + 15*60 < time.time():
                    _logger.warning('Removing %s from pull_info_failures', pr_number)
                    del pull_info_failures[pr_number]


        return manager.get('sleep', default_sleep)

    def _scheduler_loop_turn(self, host, sleep=5):
        with self._manage_host_exception(host) as manager:
            if self._scheduler(host):
                sleep = 0.1
        return manager.get('sleep', sleep)

    @contextmanager
    def _manage_host_exception(self, host):
        res = {}
        try:
            yield res
            host.last_success = datetime.now()
        except Exception as e:
            self.env.cr.rollback()
            self.env.clear()
            _logger.exception(e)
            message = str(e)
            if host.last_exception == message:
                host.exception_count += 1
            else:
                host.last_exception = str(e)
                host.exception_count = 1
            self._commit()
            res['sleep'] = random.uniform(0, 3)
        else:
            if host.last_exception:
                host.last_exception = ""
                host.exception_count = 0
            self._commit()

    def _source_cleanup(self):
        try:
            if self.pool._init:
                return
            _logger.info('Source cleaning')

            host_name = self.env['runbot.host']._get_current_name()
            cannot_be_deleted_path = set()
            for commit in self.env['runbot.commit.export'].search([('host', '=', host_name)]).mapped('commit_id'):
                cannot_be_deleted_path.add(commit._source_path())

            # the following part won't be usefull anymore once runbot.commit.export is populated
            cannot_be_deleted_builds = self.env['runbot.build'].search([('host', '=', host_name), ('local_state', 'in', ('pending', 'testing', 'running'))])
            cannot_be_deleted_builds |= cannot_be_deleted_builds.mapped('params_id.builds_reference_ids')
            for build in cannot_be_deleted_builds:
                for build_commit in build.params_id.commit_link_ids:
                    cannot_be_deleted_path.add(build_commit.commit_id._source_path())

            to_delete = set()
            to_keep = set()
            repos = self.env['runbot.repo'].search([('mode', '!=', 'disabled')])
            for repo in repos:
                repo_source = repo._source_path('*')
                for source_dir in glob.glob(repo_source):
                    if source_dir not in cannot_be_deleted_path:
                        to_delete.add(source_dir)
                    else:
                        to_keep.add(source_dir)

            # we are comparing cannot_be_deleted_path with to keep to sensure that the algorithm is working, we want to avoid to erase file by mistake
            # note: it is possible that a parent_build is in testing without checkouting sources, but it should be exceptions
            if to_delete:
                if cannot_be_deleted_path != to_keep:
                    _logger.warning('Inconsistency between sources and database: \n%s \n%s' % (cannot_be_deleted_path-to_keep, to_keep-cannot_be_deleted_path))
                to_delete = list(to_delete)
                to_keep = list(to_keep)
                cannot_be_deleted_path = list(cannot_be_deleted_path)
                for source_dir in to_delete:
                    _logger.info('Deleting source: %s' % source_dir)
                    assert 'static' in source_dir
                    shutil.rmtree(source_dir)
                _logger.info('%s/%s source folder where deleted (%s kept)' % (len(to_delete), len(to_delete+to_keep), len(to_keep)))
        except:
            _logger.exception('An exception occured while cleaning sources')
            pass

    def _docker_cleanup(self):
        _logger.info('Docker cleaning')
        docker_ps_result = [container for container in docker_ps() if container != "runbot-registry"]

        containers = {}
        ignored = []
        for dc in docker_ps_result:
            build = self.env['runbot.build']._build_from_dest(dc)
            if build:
                containers[build.id] = dc
        if containers:
            candidates = self.env['runbot.build'].search([('id', 'in', list(containers.keys())), ('local_state', '=', 'done')])
            for c in candidates:
                _logger.info('container %s found running with build state done', containers[c.id])
                docker_stop(containers[c.id], c._path())
        ignored = {dc for dc in docker_ps_result if not dest_reg.match(dc)}
        if ignored:
            _logger.info('docker (%s) not deleted because not dest format', list(ignored))

    def _docker_check_oom_kills(self, builds):
        for build in builds:
            if not build.oom_killed:
                container_name = build._get_docker_name()
                inspection = docker_inspect_container(container_name)
                if inspection.get('State', {}).get('OOMKilled', False):
                    build.oom_killed = True
                    build._log('oom', 'A process was killed by the OOM killer in container')

    def _start_docker_registry(self):
        """
        Start a docker registry if not already running.
        The registry is in `always_restart` mode, meaning that it will restart properly after a reboot.
        """
        docker_client = docker.from_env()
        try:
            registry_container = docker_client.containers.get('runbot-registry')
        except docker.errors.NotFound:
            registry_container = None

        if registry_container:
            if registry_container.status in ('running', 'created', 'restarting'):
                if registry_container.status != 'running':
                    _logger.info('Docker registry container already found with status %s, skipping start procedure.', registry_container.status)
                return

            _logger.info('Docker registry container found with status %s, trying the start procedure.', registry_container.status)

        try:
            registry_container = docker_client.containers.run(
                'registry:2',
                name='runbot-registry',
                volumes={f'{os.path.join(self._root(), "docker-registry")}':{'bind': '/var/lib/registry', 'mode': 'rw'}},
                ports={5000: ('127.0.0.1', 5001)},
                restart_policy={"Name": "always"},
                detach=True
            )
            _logger.info('Docker registry started')
            # TODO push local images in registry here 
        except Exception as e:
            message = f'Starting registry failed with exception: {e}'
            self.warning(message)
            _logger.error(message)

    def _backup_databases(self):
        icp = self.env['ir.config_parameter'].sudo()
        db_gc_days = int(icp.get_param('runbot.db_gc_days', default=30))
        min_create_date = datetime.now() - timedelta(days=db_gc_days)
        batches_to_backup = self.env['runbot.batch'].search([('bundle_id.sticky', '=', True), ('create_date', '>', min_create_date)])
        builds_to_backup = batches_to_backup.slot_ids.filtered(lambda rec: rec.trigger_id.backup_databases and rec.build_id.global_state == 'done').build_id
        backup_location = self._path('backups')
        os.makedirs(backup_location, exist_ok=True)
        existing_backups = {f.removesuffix('.zip') for f in os.listdir(backup_location) if f.endswith('.zip')}
        _logger.info('Checking %s databases', len(builds_to_backup.database_ids))
        for database in builds_to_backup.database_ids:
            if database.name in existing_backups:
                existing_backups.discard(database.name)
                continue
            _logger.info('Backing up database %s', database.name)
            url = f'{database.build_id._http_log_url()}{database.name}.zip'
            assert str(database.build_id.id) in database.name  # ensure that database are well uniquified by build in order to avoid to forget to adapt this if it changes in the future
            backup_dest = self._path('backups', f'{database.name}.zip')
            try:
                subprocess.run(['wget', '-q', '-O', backup_dest, url], check=True)
            except subprocess.CalledProcessError as e:
                _logger.error('Failed to backup database %s: %s', database.name, e)
                if os.path.exists(backup_dest):
                    os.remove(backup_dest)
        # cleanup old backup
        # we could keep them longer than on hosts but let's keep it simple for now
        for remaining_backup in existing_backups:
            _logger.info('Removing old backup %s', remaining_backup)
            os.remove(self._path('backups', f'{remaining_backup}.zip'))

    def _warning(self, message, *args):
        if args:
            message = message % args
        existing = self.env['runbot.warning'].search([('message', '=', message)], limit=1)
        if existing:
            existing.count += 1
        else:
            return self.env['runbot.warning'].create({'message': message})


class RunbotWarning(models.Model):
    """
    Generic Warnings for runbot
    """
    _order = 'write_date desc, id desc'

    _name = 'runbot.warning'
    _description = 'Generic Runbot Warning'

    message = fields.Char("Warning", index=True)
    count = fields.Integer("Count", default=1)

#!/usr/bin/python3
import argparse
import docker
import logging
import os
import psutil
import re
import shutil
import sys
import threading
import time
import signal
import subprocess

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from logging.handlers import WatchedFileHandler

LOG_FORMAT = '%(asctime)s %(levelname)s %(name)s: %(message)s'
logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
logging.getLogger('odoo.addons.runbot').setLevel(logging.DEBUG)
logging.addLevelName(25, "!NFO")

CPU_COUNT = os.cpu_count()
_logger = logging.getLogger(__name__)


class RunbotClient():

    def __init__(self, env):
        self.env = env
        self.ask_interrupt = threading.Event()
        self.host = self.env['runbot.host']._get_current()
        self.count = 0
        self.max_count = 60
        self.repos_to_gc = []
        self.gc_process = None
        self.gc_thread = None
        self.gc_thread_repo = None
        self.gc_thread_result = None
        self.repo_update_times = {}

    def on_start(self):
        pass

    def main_loop(self):
        from odoo import fields
        from odoo.tools.misc import str2bool  # ruff: ignore[import-outside-top-level]
        self.on_start()
        signal.signal(signal.SIGINT, self.signal_handler)
        signal.signal(signal.SIGTERM, self.signal_handler)
        signal.signal(signal.SIGQUIT, self.dump_stack)
        self.host = self.env['runbot.host']._get_current()
        self.update_next_git_gc_date()
        self._gc_cleanup()
        self.host._bootstrap()
        logging.info(
            'Host %s running with %s slots on pid %s%s',
            self.host.name,
            self.host.nb_worker,
            os.getpid(),
            ' (assigned only)' if self.host.assigned_only else ''
        )
        previous_queries = self.env.cr.sql_log_count
        while True:
            try:
                if self.env.registry != self.env.registry.check_signaling():
                    self.env.reset()
                    self.env = self.env()
                    self.host = self.env['runbot.host']._get_current()
                if str2bool(self.env['ir.config_parameter'].sudo().get_param('runbot.pause_all_hosts', 'False')):
                    self.env.cr.rollback()
                    self.env.clear()
                    # don't even access hosts to make upgrades possible
                    _logger.info('All hosts are paused, sleeping 10s')
                    self.sleep(10)
                    if self.ask_interrupt.is_set():
                        return
                    continue
                start = time.time()
                profiler = self._get_profiler()
                with profiler or nullcontext():
                    self.host.last_start_loop = fields.Datetime.now()
                    try:
                        self.host.disk_used = round(self.host._get_disk_usage().used / 1024**3)
                    except OSError:
                        _logger.warning('Unable to get disk usage', exc_info=True)
                    self.env.cr.commit()
                    self.count = self.count % self.max_count
                    if self.host.paused:
                        _logger.info('Host is paused')
                        sleep_time = 5
                    else:
                        sleep_time = self.loop_turn()
                    self.count += 1
                    loop_time = time.time() - start
                    if profiler:
                        if loop_time < self.host.profile_min_loop_time:
                            profiler.db = None  # don't save this profile
                        else:
                            self.host.profile_count -= 1
                    self.host.last_end_loop = fields.Datetime.now()
                    self.env.cr.commit()
                    self.env.clear()
                    _logger.info('Work done in %.2fs and %s queries%s', time.time() - start, self.env.cr.sql_log_count - previous_queries, self._gc_progress())
                    previous_queries = self.env.cr.sql_log_count
                self.sleep(sleep_time)
            except Exception:
                _logger.exception('Builder main loop failed')
                self.env.cr.rollback()
                self.env.clear()
                self.sleep(10)
            if self.ask_interrupt.is_set():
                return

    def _get_profiler(self):
        from odoo.tools.profiler import Profiler  # ruff: ignore[import-outside-top-level]
        if self.host.profile_count <= 0:
            return None
        collectors = []
        params = {}
        if self.host.profile_sql:
            collectors.append('sql')
        if self.host.profile_async:
            collectors.append('traces_async')
            params['traces_async_interval'] = self.host.profile_async_interval
        if not collectors:
            return None
        return Profiler(collectors=collectors, db=self.env.cr.dbname, params=params)

    def loop_turn(self):
        raise NotImplementedError()

    def signal_handler(self, _signal, _frame):
        if self.ask_interrupt.is_set():
            _logger.info("Second Interrupt detected, force exit")
            os._exit(1)

        _logger.info("Interrupt detected")
        self.ask_interrupt.set()
        if self.gc_process:
            self.gc_process.terminate()  # git takes its own children down with it

    def dump_stack(self, _signal, _frame):
        import odoo
        odoo.tools.misc.dumpstacks()

    def sleep(self, t):
        self.ask_interrupt.wait(t)

    def update_next_git_gc_date(self):
        now = datetime.now()
        gc_hour = int(self.env['ir.config_parameter'].sudo().get_param('runbot.git_gc_hour', '23'))
        gc_minutes = self.host.id % 60  # deterministic minutes
        self.next_git_gc_date = datetime(now.year, now.month, now.day, gc_hour, gc_minutes)
        while self.next_git_gc_date <= now:
            self.next_git_gc_date += timedelta(days=1)
        _logger.info('Next git gc scheduled on %s', self.next_git_gc_date)

    def _gc_progress(self):
        if self.gc_thread is not None and self.gc_thread.is_alive():
            return f' ({self.gc_thread.name} in progress)'
        return ''

    def _gc_path(self, repo):
        # basename of the live path, already sanitized the same way
        return self.env['runbot.runbot']._path('repo-gc', os.path.basename(repo.path))

    def _gc_to_remove_path(self, repo):
        return self.env['runbot.runbot']._path('repo-to_remove', os.path.basename(repo.path))

    def _gc_cleanup(self):
        for directory in ('repo-gc', 'repo-to_remove'):
            path = self.env['runbot.runbot']._path(directory)
            leftovers = os.listdir(path) if os.path.isdir(path) else []
            if leftovers:
                _logger.info('Discarding leftover %s copies: %s', directory, leftovers)
                shutil.rmtree(path, ignore_errors=True)

    def git_gc(self):
        if self.gc_thread is not None:
            if self.gc_thread.is_alive():
                return
            self._gc_finalize()  # move the repositories
            return

        if self.repos_to_gc:
            self._gc_start_next()
            return

        if self.next_git_gc_date < datetime.now():
            self.repos_to_gc = self.env['runbot.repo'].search([('mode', '!=', 'disabled')]).ids
            _logger.info('Starting git gc cycle on %s repositories', len(self.repos_to_gc))
            self.update_next_git_gc_date()

    def update_repos(self):
        """Fully fetch the repos flagged with builder_update every runbot.builder_repo_update_delay seconds"""
        delay = int(self.env['ir.config_parameter'].sudo().get_param('runbot.builder_repo_update_delay', 3600))
        repos = self.env['runbot.repo'].search([('builder_update', '=', True), ('mode', '!=', 'disabled')])
        for repo in repos:
            if self.gc_thread_repo and self.gc_thread_repo[0] == repo.id:
                continue  # the gc finalize will update it
            if time.time() - self.repo_update_times.get(repo.id, 0) < delay:
                continue
            repo.with_context(commit_before_git=True)._update(force=True)
            self.repo_update_times[repo.id] = time.time()
            self.env.cr.commit()

    def _gc_start_next(self):
        repo = self.env['runbot.repo'].browse(self.repos_to_gc.pop(0))
        if not repo.exists():
            _logger.info('Skipping git gc for repo id %s: repo no longer exists', repo.id)
            return
        if not os.path.isdir(repo.path):
            _logger.info('Skipping git gc for %s: repo path missing', repo.name)
            return

        _logger.info('Starting git gc of %s', repo.name)
        gc_path = self._gc_path(repo)
        # a copy may remain if a previous gc was killed and the orphan git process
        # was still writing in it while the startup cleanup was removing it
        shutil.rmtree(gc_path, ignore_errors=True)
        os.makedirs(os.path.dirname(gc_path), exist_ok=True)
        try:
            shutil.copytree(
                repo.path, gc_path,
                copy_function=os.link,  # hardlink the files instead of copying them
                symlinks=True,  # copy symlinks as symlinks, don't follow them
            )
        except OSError as e:
            _logger.warning('Failed to snapshot %s for git gc: %s', repo.name, e)
            shutil.rmtree(gc_path, ignore_errors=True)
            return

        # same fetch as repo._update, but on the copy, to bring it up to date with the
        # remotes before swapping it in
        fetch_command = repo._get_git_command(['fetch', '-p', '--all', '-j2'])
        fetch_command[fetch_command.index(repo.path)] = gc_path

        self.gc_thread_repo = (repo.id, repo.name, repo.path, gc_path)
        self.gc_thread_result = {}
        self.gc_thread = threading.Thread(
            target=self._gc_thread_main,
            args=(repo.name, gc_path, fetch_command, self.gc_thread_result),
            name=f'gc of {repo.name}',  # also shows up in dumpstacks
            daemon=True,
        )
        self.gc_thread.start()

    def _gc_thread_main(self, repo_name, gc_path, fetch_command, result):
        """Runs in a background thread: filesystem and subprocess only, no env/cursor access."""
        steps = [
            ('gc', ['git', '-C', gc_path, 'gc', '--prune=all', '--quiet'], True),
            ('fetch', fetch_command, False),  # a failed fetch still leaves a gc'ed copy worth swapping
        ]
        for step, command, needed in steps:
            start = time.time()
            self.gc_process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            output, _ = self.gc_process.communicate()
            _logger.info('Git %s of %s took %.2fs', step, repo_name, time.time() - start)
            if self.gc_process.returncode:
                result['error'] = f'git {step} failed for {repo_name} with exit status {self.gc_process.returncode} and message "{output.decode()[:300]}"'
                _logger.warning(result['error'])  # the runbot warning is only created in the main loop
                if needed:
                    return
        result['done'] = True

    def _gc_finalize(self):
        repo_id, repo_name, live_path, gc_path = self.gc_thread_repo
        result = self.gc_thread_result
        self.gc_thread = None
        self.gc_thread_repo = None
        self.gc_thread_result = None

        if 'error' in result:
            self.env['runbot.runbot']._warning(f'{result["error"]} on {self.host.name}')
        elif 'done' not in result:  # the thread crashed before setting anything
            self.env['runbot.runbot']._warning(f'git gc crashed for {repo_name} on {self.host.name}')

        if 'done' not in result:  # the gc itself failed, keep the live repo untouched
            shutil.rmtree(gc_path, ignore_errors=True)
            self.env.cr.commit()
            return

        repo = self.env['runbot.repo'].browse(repo_id)
        to_remove_path = self._gc_to_remove_path(repo)
        # a previous finalize may have failed before removing it, and the startup
        # cleanup never ran since the process is still alive
        shutil.rmtree(to_remove_path, ignore_errors=True)
        os.makedirs(os.path.dirname(to_remove_path), exist_ok=True)
        os.rename(live_path, to_remove_path)
        os.rename(gc_path, live_path)
        threading.Thread(target=shutil.rmtree, args=(to_remove_path,), kwargs={'ignore_errors': True}, daemon=True).start()

        # closes the gap between the thread's fetch and the swap, and doubles as the
        # daily forced update, speeding up individual commit fetches
        repo._update(force=True)
        self.env.cr.commit()
        _logger.info('Swapped in the gc of %s', repo_name)


def run(client_class):
    # parse args
    parser = argparse.ArgumentParser()
    parser.add_argument('--odoo-path', help='Odoo sources path', default=str(Path(__file__).parent.parent.parent / 'odoo'))
    parser.add_argument('--db_host')
    parser.add_argument('--db_port')
    parser.add_argument('--db_user')
    parser.add_argument('--db_password')
    parser.add_argument('-d', '--database', default='runbot', help='name of runbot db')
    parser.add_argument('--addons-path', type=str, dest="addons_path")
    parser.add_argument('--logfile', default=False)
    parser.add_argument('--forced-host-name', default=False)

    args = parser.parse_args()
    if args.logfile:
        dirname = os.path.dirname(args.logfile)
        if dirname and not os.path.isdir(dirname):
            os.makedirs(dirname)

        handler = WatchedFileHandler(args.logfile)
        formatter = logging.Formatter(LOG_FORMAT)
        handler.setFormatter(formatter)
        logging.getLogger().addHandler(handler)

    # configure odoo

    try:
        sys.path.append(args.odoo_path)
        import odoo
        from odoo import tools
        _logger.info("Starting scheduler on database %s", args.database)
        tools.config['db_host'] = args.db_host
        tools.config['db_port'] = args.db_port
        tools.config['db_user'] = args.db_user
        tools.config['db_password'] = args.db_password
        addon_path = os.path.abspath(os.path.join(os.path.dirname(os.path.realpath(__file__)), '..'))
        config_addons_path = args.addons_path or tools.config['addons_path']
        if isinstance(config_addons_path, list):
            config_addons_path = ','.join(config_addons_path)
        if addon_path not in config_addons_path:
            config_addons_path = ','.join([config_addons_path, addon_path])
        tools.config['addons_path'] = config_addons_path
        tools.config['forced_host_name'] = args.forced_host_name
        import odoo.modules

        # create environment
        registry = odoo.modules.registry.Registry(args.database)
        with registry.cursor() as cr:
            env = odoo.api.Environment(cr, odoo.SUPERUSER_ID, {})
            client = client_class(env)
            # run main loop
            client.main_loop()
    except Exception as e:
        _logger.exception(str(e))
        raise e
    _logger.info("Stopping gracefully")

def human_size(nb):
    for i, u in enumerate(['', ' KiB', ' MiB', ' GiB']):
        if nb < 1000 or i == 3:  # 1000 to avoid things like 1001 MiB
            break
        nb = nb / 1024
    return f'{nb:.2f}{u}'

def get_cpu_time():
    """returns system cpus times in microseconds"""
    return sum([t for t in psutil.cpu_times()]) * 10 ** 6

def get_docker_stats(container_id):
    """
    Cgroup V1 path is /sys/fs/cgroup/memory/docker/{container_id}/memory.usage_in_bytes'
    https://docs.docker.com/config/containers/runmetrics/#find-the-cgroup-for-a-given-container
    on our runbot, we use cgroup V2 + systemd driver
    We could add a method to find the right path instead of hard coding
    Returns a tupple with:
    (time, current memory usage, cpu usage in microseconds, current system usage microseconds)
    """
    try:
        memory_current = int(Path(f'/sys/fs/cgroup/system.slice/docker-{container_id}.scope/memory.current').read_text().strip())
    except Exception:  # should we log exception in order to debug ... but will spam the logs ...
        memory_current = 0
    try:
        cpu_stats = Path(f'/sys/fs/cgroup/system.slice/docker-{container_id}.scope/cpu.stat').read_text()
        cpu_usage_line = cpu_stats.split('\n')[0]
        usage_usec = cpu_usage_line and int(cpu_usage_line.split()[1])
    except Exception:
        usage_usec = 0
    return (time.time(), memory_current, usage_usec, get_cpu_time())

def prepare_stats_log(dest, previous_stats, current_stats):
    current_time, current_mem, current_cpu, current_cpu_time = current_stats

    if not previous_stats:
        return (current_time, 0, 0, current_cpu, current_cpu_time), ''

    _, logged_mem, logged_cpu_percent, previous_cpu, previous_cpu_time,  = previous_stats

    mem_ratio = (current_mem - logged_mem) / (logged_mem or 1) * 100
    cpu_delta = current_cpu - previous_cpu
    system_delta = (current_cpu_time - previous_cpu_time) / CPU_COUNT
    cpu_percent = cpu_delta / system_delta * 100
    cpu_percent_delta = (cpu_percent - logged_cpu_percent)
    cpu_percent_ratio = cpu_percent_delta / (logged_cpu_percent or 0.000001) * 100

    log_lines = []
    date_time = datetime.fromtimestamp(current_time).astimezone(tz=timezone.utc).strftime('%Y-%m-%d %H:%M:%S,%f')[:-3]
    if abs(mem_ratio) > 10:  #  hard-coded values. We should find a way to configure.
        humanized = f'({human_size(current_mem)})'
        log_lines.append(f'{date_time} Memory: {current_mem:>11} {humanized:>11} ({mem_ratio:>+5.1f}%)')
        logged_mem = current_mem
    if abs(cpu_percent_ratio) > 20 and abs(cpu_percent_delta) > 2:
        log_lines.append(f'{date_time}    CPU: {cpu_percent:>11.2f} ({cpu_percent_ratio:>+5.1f}%)')
        logged_cpu_percent = cpu_percent
    previous_stats = current_time, logged_mem, logged_cpu_percent, current_cpu, current_cpu_time
    return previous_stats, '\n'.join(log_lines)

def docker_monitoring_loop(builds_dir):
    builds_dir = Path(builds_dir)
    docker_client = docker.from_env()
    previous_stats_per_docker = {}
    _logger.info('Starting docker monitoring loop thread')
    while True:
        try:
            stats_per_docker = dict()
            for container in docker_client.containers.list(filters={'status': 'running'}):
                try:
                    if re.match(r'^\d+-.+_.+', container.name):
                        dest, suffix = container.name.split('_', maxsplit=1)
                        container_log_dir = builds_dir / dest / 'logs'
                        if not container_log_dir.exists():
                            _logger.warning('Log dir not found: `%s`', container_log_dir)
                            continue
                        current_stats = get_docker_stats(container.id)
                        previous_stats = previous_stats_per_docker.get(container.name)
                        previous_stats, log_line = prepare_stats_log(dest, previous_stats, current_stats)
                        if log_line:
                            stat_log_file = container_log_dir / f'{suffix}-stats.txt'
                            with open(stat_log_file, mode='a', encoding='utf-8') as f:
                                f.write(f'{log_line}\n')
                        stats_per_docker[container.name] = previous_stats
                except docker.errors.NotFound:
                    continue
            previous_stats_per_docker = stats_per_docker
            time.sleep(1)
        except Exception as e:
            _logger.exception('Monitoring loop thread exception: %s', e)
            time.sleep(60)

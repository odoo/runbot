# -*- coding: utf-8 -*-

from . import batch
from . import branch
from . import build
from . import build_config
from . import build_config_codeowner
from . import build_error
from . import build_error_merge
from . import build_job
from . import bundle
from . import codeowner
from . import commit
from . import custom_trigger
from . import database
from . import docker
from . import host
from . import host_maintenance_script
from . import ir_action
from . import ir_cron
from . import ir_http
from . import ir_model_fields_converter
from . import ir_qweb
from . import ir_logging
from . import oauth_provider
from . import project
from . import repo
from . import res_config_settings
from . import res_users
from . import runbot
from . import semgrep_rule
from . import team
from . import upgrade
from . import user
from . import version
from . import website

# those imports have to be at the end otherwise the sql view cannot be initialised
from . import build_stat
from . import build_stat_regex

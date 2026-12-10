{
    'name': 'merge bot',
    'version': '1.24',
    'depends': ['contacts', 'mail', 'website', 'base_automation'],
    'data': [
        'security/security.xml',
        'security/ir.model.access.csv',
        'models/crons/ir.model.access.csv',

        'automation/pull_requests.xml',
        'data/merge_cron.xml',
        'models/crons/cleanup_scratch_branches.xml',
        'data/runbot_merge.pull_requests.feedback.template.csv',

        'views/res_partner.xml',
        'views/base_automation.xml',
        'views/runbot_merge_project.xml',
        'views/batch.xml',
        'views/mergebot.xml',
        'views/queues.xml',
        'views/configuration.xml',
        'views/templates.xml',
        'models/project_freeze/views.xml',
        'models/staging_cancel/views.xml',
        'models/backport/views.xml',
        'models/ir_cron/views.xml',
        'models/crons/forwardport_views.xml',
        'models/commands/acls.xml',
        'models/commands/views.xml',
        'models/crons/validate.xml',
        'models/crons/status_request.xml',

        'data/frontend.xml',
    ],
    'assets': {
       'web._assets_primary_variables': [
          ('prepend', 'runbot_merge/static/scss/primary_variables.scss'),
       ],
        'web.assets_backend': [
            'runbot_merge/static/scss/runbot_merge_backend.scss',
        ],
        'runbot_merge.assets_frontend': [
            'web/static/src/libs/fontawesome/css/font-awesome.css',
            'web/static/fonts/fonts.scss',
            'runbot_merge/static/src/**/*.css',
            'runbot_merge/static/src/**/*.js',
        ],
    },
    'pre_init_hook': '_check_citext',
    'license': 'LGPL-3',
}

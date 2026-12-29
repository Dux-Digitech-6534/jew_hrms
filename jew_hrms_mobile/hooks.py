app_name = "jew_hrms_mobile"
app_title = "JEW HRMS Mobile"
app_publisher = "DUX Digitech"
app_description = "Jain Engineering Works HRMS mobile backend and hosted SPA"
app_email = "admin@duxdigitech.in"
app_license = "mit"

required_apps = ["frappe", "erpnext", "hrms"]

website_route_rules = [
	{"from_route": "/jew-hrms", "to_route": "jew_hrms"},
	{"from_route": "/jew-hrms/<path:app_path>", "to_route": "jew_hrms"},
]

# Apps
# ------------------

# required_apps = []

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "jew_hrms_mobile",
# 		"logo": "/assets/jew_hrms_mobile/logo.png",
# 		"title": "JEW HRMS Mobile",
# 		"route": "/jew_hrms_mobile",
# 		"has_permission": "jew_hrms_mobile.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/jew_hrms_mobile/css/jew_hrms_mobile.css"
# app_include_js = "/assets/jew_hrms_mobile/js/jew_hrms_mobile.js"

# include js, css files in header of web template
# web_include_css = "/assets/jew_hrms_mobile/css/jew_hrms_mobile.css"
# web_include_js = "/assets/jew_hrms_mobile/js/jew_hrms_mobile.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "jew_hrms_mobile/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "jew_hrms_mobile/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# automatically load and sync documents of this doctype from downstream apps
# importable_doctypes = [doctype_1]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "jew_hrms_mobile.utils.jinja_methods",
# 	"filters": "jew_hrms_mobile.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "jew_hrms_mobile.install.before_install"
# after_install = "jew_hrms_mobile.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "jew_hrms_mobile.uninstall.before_uninstall"
# after_uninstall = "jew_hrms_mobile.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "jew_hrms_mobile.utils.before_app_install"
# after_app_install = "jew_hrms_mobile.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "jew_hrms_mobile.utils.before_app_uninstall"
# after_app_uninstall = "jew_hrms_mobile.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "jew_hrms_mobile.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

permission_query_conditions = {
	"Leave Application": "jew_hrms_mobile.api.leave_application_permission_query",
	"Leave Details": "jew_hrms_mobile.api.leave_details_permission_query",
}

has_permission = {
	"Leave Application": "jew_hrms_mobile.api.leave_application_has_permission",
	"Leave Details": "jew_hrms_mobile.api.leave_details_has_permission",
}

# Document Events
# ---------------
# Hook on document methods and events

# Gmail daily-limit failover between the two Gmail accounts (active only where site_config has "jew_smtp_failover")
override_doctype_class = {
	"Email Queue": "jew_hrms_mobile.email_failover.JEWEmailQueue",
}

doc_events = {
	"Leave Application": {
		"before_insert": "jew_hrms_mobile.api.set_initial_leave_approval_stage",
		"after_insert": "jew_hrms_mobile.api.send_initial_leave_stage_email",
		"validate": [
			"jew_hrms_mobile.api.sync_leave_terminal_status",
			"jew_hrms_mobile.api.validate_leave_application_cl_cap",
			"jew_hrms_mobile.api.validate_leave_application_pending_balance",
		],
		"on_submit": [
			"jew_hrms_mobile.api.sync_approved_leave_to_salary_slip",
			"jew_hrms_mobile.birthday_policy.on_leave_submit",
		],
	},
	"Employee": {
		# 29 Dec 2026: the app login stays with the person when records are merged / edited (see employee_link.py)
		"validate": "jew_hrms_mobile.employee_link.validate",
		"after_rename": "jew_hrms_mobile.employee_link.after_rename",
		"on_update": [
			"jew_hrms_mobile.api.sync_employee_statutory_deductions",
			# A Department Head (Dept Head Email) gets the "Punch Audit Team Only" role -> opens Punch audit, sees own team only
			"jew_hrms_mobile.punch_audit.on_employee_update",
			# Site employee (Site Time / NP2-6J shift) -> site Sunday-working holiday list (no-op unless site_config jew_site_sunday_holiday_list)
			"jew_hrms_mobile.api.site_sunday_assign_on_update",
		],
	},
	"Salary Structure Assignment": {
		"on_submit": "jew_hrms_mobile.api.sync_statutory_deductions_on_ssa_submit",
	},
	"Employee Checkin": {
		"before_validate": "jew_hrms_mobile.attendance_fields.populate_employee_checkin_fields",
	},
	"Attendance": {
		"before_validate": "jew_hrms_mobile.attendance_fields.populate_attendance_fields",
		"on_submit": "jew_hrms_mobile.api.np26_flag_nhd",
	},
	"Sales Invoice": {
		"before_naming": "jew_hrms_mobile.sales_invoice_naming.set_credit_note_naming_series",
	},
	"Purchase Invoice": {
		"before_naming": "jew_hrms_mobile.purchase_invoice_naming.set_debit_note_naming_series",
	},
}

# Scheduled Tasks
# ---------------

scheduler_events = {
	"daily": [
		# Reconcile past days that have check-ins but no Attendance:
		# IN+OUT -> policy status (safety net); IN-only -> Present + Missing Mark Out regularization.
		"jew_hrms_mobile.api.process_missing_attendance",
		# Sunday rule (no-op unless site_config has jew_sunday_default_present): default Present on finished Sundays; 4 absent Sundays -> Absent
		"jew_hrms_mobile.api.run_site_sunday_assign_missing",
		"jew_hrms_mobile.api.run_sunday_default_present",
		"jew_hrms_mobile.api.run_sunday_four_absent_rule",
		# Leave approval reminder: every 3 days to the approver of the stage a leave waits at (DH / MD / HR) until approved or
		# rejected. Nothing is auto-approved or auto-forwarded (the name is historical).
		"jew_hrms_mobile.api.auto_approve_stale_owner_leaves",
		# Fires daily but only actually generates Salary Slips on the last day
		# of the month (see run_month_end_salary_slip_generation's own check).
		"jew_hrms_mobile.api.run_month_end_salary_slip_generation",
		# Work-anniversary notice to HR only (HRMS's all-employee version is off).
		"jew_hrms_mobile.api.send_work_anniversary_hr_notice",
		# Birthday reminder to HR only (no other employee is notified).
		"jew_hrms_mobile.api.send_birthday_hr_notice",
		# Delete Punch audit photos older than the retention period (default 90 days, set on the Punch audit page).
		# Its own job: it no longer depends on process_missing_attendance finishing.
		"jew_hrms_mobile.punch_audit.daily_purge",
	],
	"cron": {
		# Alert System Managers as soon as any outgoing email finally fails (e.g. an
		# SMTP daily sending-limit error) instead of it silently sitting in Email
		# Queue with status=Error until someone happens to check.
		"*/15 * * * *": ["jew_hrms_mobile.api.notify_admins_of_failed_emails"],
		# Daily STAFF attendance report emailed to HR at 10:00 (Asia/Kolkata) for the previous day.
		"0 10 * * *": ["jew_hrms_mobile.api.send_daily_staff_attendance"],
	},
}

# Testing
# -------

# before_tests = "jew_hrms_mobile.install.before_tests"

# Extend DocType Class
# ------------------------------
#
# Specify custom mixins to extend the standard doctype controller.
# extend_doctype_class = {
# 	"Task": "jew_hrms_mobile.custom.task.CustomTaskMixin"
# }

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "jew_hrms_mobile.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "jew_hrms_mobile.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["jew_hrms_mobile.utils.before_request"]
# after_request = ["jew_hrms_mobile.utils.after_request"]

# Job Events
# ----------
# before_job = ["jew_hrms_mobile.utils.before_job"]
# after_job = ["jew_hrms_mobile.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"jew_hrms_mobile.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []

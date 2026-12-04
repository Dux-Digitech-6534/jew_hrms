"""HR Rules Center – one place to read every HR rule.

    from jew_hrms_mobile import rules
    rules.get("leave.cl_cap")                          # global value
    rules.get("leave.cl_cap", employee="HR-EMP-00693")  # Employee → Project → Company → global

Global value order: JEW HRMS Settings (saved in the Rules Center) → legacy source (site_config / HR Settings)
→ today's hardcoded default. Phase 1: existing code does not call this yet, so nothing changes in behaviour.
"""
import json

import frappe
from frappe.utils import cint, flt, getdate, nowdate

from jew_hrms_mobile.rules_registry import REGISTRY

SETTINGS = "JEW HRMS Settings"
VALUE_TABLE = "JEW HRMS Rule Value"
OVERRIDE = "JEW Rule Override"
CACHE_KEY = "jew_hr_rules_values_v1"
LEVEL_FIELD = {"Company": "company", "Project": "project", "Employee": "employee"}
LEVEL_CODE = {"Company": "C", "Project": "P", "Employee": "E"}


# ---------------------------------------------------------------- casting

def cast(rule, value):
	"""Convert a stored / legacy value to the rule's type. Never raises."""
	if value is None:
		return None
	try:
		if rule.kind == "int":
			return cint(value)
		if rule.kind == "float":
			return flt(value)
		if rule.kind == "check":
			if isinstance(value, str) and value.strip().lower() in ("on", "yes", "true"):
				return 1
			return 1 if cint(value) else 0
		if rule.kind == "json":
			if isinstance(value, (list, dict)):
				return value
			return json.loads(value) if str(value).strip() else None
		if rule.kind == "select" and rule.options:
			v = str(value).strip()
			for o in rule.options:
				if o.lower() == v.lower():
					return o
			return v
		if rule.kind in ("date",):
			return str(getdate(value)) if value else ""
		return "" if value is None else str(value)
	except Exception:
		return value


def to_text(rule, value):
	"""Value as stored in the database (text)."""
	if rule.kind == "json":
		if isinstance(value, str):
			json.loads(value or "null")  # validates
			return value
		return json.dumps(value)
	if rule.kind == "check":
		return "1" if cint(value) else "0"
	return "" if value is None else str(value)


def validate_value(rule, value):
	"""Raise a friendly error when the value does not fit the rule."""
	if rule.kind in ("int", "float"):
		try:
			n = float(value)
		except (TypeError, ValueError):
			frappe.throw(f"{rule.label}: enter a number")
		if n < 0:
			frappe.throw(f"{rule.label}: cannot be negative")
	elif rule.kind == "select" and rule.options and str(value) not in rule.options:
		frappe.throw(f"{rule.label}: choose one of {', '.join(rule.options)}")
	elif rule.kind == "json":
		try:
			json.loads(value) if isinstance(value, str) else json.dumps(value)
		except Exception:
			frappe.throw(f"{rule.label}: not valid JSON")
	elif rule.kind == "time" and value:
		import re
		if not re.match(r"^\d{1,2}:\d{2}(:\d{2})?$", str(value)):
			frappe.throw(f"{rule.label}: use HH:MM")


# ---------------------------------------------------------------- global value

def _stored_values():
	data = frappe.cache().get_value(CACHE_KEY)
	if data is None:
		data = {}
		if frappe.db.table_exists(VALUE_TABLE):
			for row in frappe.get_all(VALUE_TABLE, filters={"parent": SETTINGS, "parenttype": SETTINGS},
			                          fields=["rule_key", "value"]):
				data[row.rule_key] = row.value
		frappe.cache().set_value(CACHE_KEY, data)
	return data


def legacy_value(rule):
	"""Today's live value from site_config or a Single DocType, or None."""
	if not rule.legacy:
		return None
	kind, _, ref = rule.legacy.partition(":")
	try:
		if kind == "conf":
			v = frappe.conf.get(ref)
			if isinstance(v, (list, dict)):
				return json.dumps(v)
			return v
		if kind == "single":
			dt, field = ref.split(".", 1)
			return frappe.db.get_single_value(dt, field)
	except Exception:
		return None
	return None


def global_value(key, with_source=False):
	rule = REGISTRY[key]
	stored = _stored_values()
	if key in stored and stored[key] not in (None,):
		val, src = stored[key], "settings"
	else:
		lv = legacy_value(rule)
		if lv not in (None, ""):
			val, src = lv, "legacy"
		else:
			val, src = rule.default, "default"
	val = cast(rule, val)
	return (val, src) if with_source else val


# ---------------------------------------------------------------- scope

def employee_scope(employee):
	if not employee:
		return {}
	e = frappe.get_cached_value("Employee", employee, ["company", "custom_project"], as_dict=True) or {}
	return {"employee": employee, "company": e.get("company"), "project": e.get("custom_project")}


def scope_chain(employee=None, company=None, project=None):
	"""Most specific first: [(level, target), ...]."""
	if employee:
		s = employee_scope(employee)
		company, project = s.get("company"), s.get("project")
	chain = []
	if employee:
		chain.append(("Employee", employee))
	if project:
		chain.append(("Project", project))
	if company:
		chain.append(("Company", company))
	return chain


def find_override(key, level, target, on_date=None):
	if not target or not frappe.db.table_exists(OVERRIDE):
		return None
	d = getdate(on_date or nowdate())
	rows = frappe.get_all(OVERRIDE,
		filters={"rule_key": key, "level": level, LEVEL_FIELD[level]: target, "is_active": 1, "from_date": ("<=", d)},
		or_filters=[{"to_date": ("is", "not set")}, {"to_date": (">=", d)}],
		fields=["name", "value", "from_date", "reason"], order_by="from_date desc, creation desc", limit=1)
	return rows[0] if rows else None


def get(key, employee=None, company=None, project=None, on_date=None, with_source=False):
	"""Value of a rule for a scope. with_source=True → (value, source, level, target)."""
	rule = REGISTRY[key]
	for level, target in scope_chain(employee, company, project):
		if LEVEL_CODE[level] not in (rule.levels or ""):
			continue
		o = find_override(key, level, target, on_date)
		if o:
			v = cast(rule, o.value)
			return (v, "override", level, target) if with_source else v
	v, src = global_value(key, with_source=True)
	return (v, src, None, None) if with_source else v


def live(key, fallback, employee=None):
	"""For wired HRMS code: the Rules Center value ONLY when site_config "jew_hr_rules_live" is on; otherwise, when the
	value is blank, or on any error, `fallback` (today's built-in / site_config value) – so behaviour never breaks."""
	if not frappe.conf.get("jew_hr_rules_live"):
		return fallback
	try:
		v = get(key, employee=employee)
		if v is None or v == "":
			return fallback
		if fallback is None and isinstance(v, (list, dict)) and not v:   # empty list/dict = "not set", same as today
			return fallback
		return v
	except Exception:
		frappe.log_error(title=f"HR Rules Center: {key}", message=frappe.get_traceback())
		return fallback


def clear_cache(*args, **kwargs):
	frappe.cache().delete_value(CACHE_KEY)

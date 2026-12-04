"""Backend API for the HR Rules Center page (/desk/hr-rules-center). Phase 1: view, edit, overrides, change log.
Nothing here changes how attendance, leave or payroll behave – existing code does not read these values yet."""
import json

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate

from jew_hrms_mobile import rules
from jew_hrms_mobile.rules_registry import HEADS, REGISTRY, WIRED

EDIT_ROLES = {"JEW HRMS Rules Admin", "System Manager"}
VIEW_ROLES = EDIT_ROLES | {"JEW HRMS HR", "JEW HRMS Owner", "HR Manager", "JEW HRMS Admin"}
SOURCE_LABEL = {"settings": "Saved in Rules Center", "legacy": "Live value (site_config / HR Settings)",
                "default": "Code default", "override": "Override"}


def _roles():
	return set(frappe.get_roles())


def _check(edit=False):
	if not _roles() & (EDIT_ROLES if edit else VIEW_ROLES):
		frappe.throw(_("Not permitted"), frappe.PermissionError)


def _can_edit():
	return bool(_roles() & EDIT_ROLES)


def _scope_level(company=None, project=None, employee=None):
	"""Deepest level selected → (level, target) or (None, None)."""
	if employee:
		return "Employee", employee
	if project and project != "(none)":
		return "Project", project
	if company:
		return "Company", company
	return None, None


def _target_label(level, target):
	if not target:
		return ""
	if level == "Employee":
		return frappe.db.get_value("Employee", target, "employee_name") or target
	if level == "Project":
		return frappe.db.get_value("Project", target, "project_name") or target
	return target


def _shown(rule, value):
	if rule.kind == "json":
		return json.dumps(value, ensure_ascii=False) if value not in (None, "") else ""
	return value


# ---------------------------------------------------------------- built-in rule edits: name / description shown here, deleted (hidden) rules
# Stored as one JSON in tabDefaultValue under its own parent (not a site-wide default, so it is not sent to every user at boot):
# {rule_key: {"label": .., "help": .., "deleted": 1, "deleted_on": .., "deleted_by": .., "delete_reason": .., "had_saved": 0/1,
#             "saved_value": .., "overrides": [JEW Rule Override names switched off by the delete]}}

META_PARENT = "__jew_hr_rules_meta"
META_KEY = "rules_meta"


def _meta():
	v = frappe.db.sql("select defvalue from `tabDefaultValue` where parent=%s and defkey=%s order by creation desc limit 1", (META_PARENT, META_KEY))
	try:
		m = json.loads(v[0][0]) if v and v[0][0] else {}
		return m if isinstance(m, dict) else {}
	except Exception:
		return {}


def _save_meta(m):
	m = {k: v for k, v in m.items() if v}
	frappe.defaults.set_default(META_KEY, json.dumps(m, ensure_ascii=False, default=str), META_PARENT)


def _label(r, m=None):
	m = m if m is not None else (_meta().get(r.key) or {})
	return m.get("label") or r.label


def _help(r, m=None):
	m = m if m is not None else (_meta().get(r.key) or {})
	return m["help"] if "help" in m else (r.help or "")


def _original(r):
	"""The value the app uses when nothing is saved in the Rules Center: legacy site_config / HR Settings value, else the code default."""
	lv = rules.legacy_value(r)
	if lv not in (None, ""):
		return rules.cast(r, lv), "legacy"
	return rules.cast(r, r.default), "default"


def _not_deleted(key):
	if (_meta().get(key) or {}).get("deleted"):
		frappe.throw(_("This rule is deleted. Restore it from Deleted rules first."))


# ---------------------------------------------------------------- scope pickers

@frappe.whitelist()
def scope_info(company=None, project=None, employee=None):
	_check()
	out = {"companies": frappe.db.sql("""select c.name, c.abbr, count(e.name) employees from tabCompany c
		left join tabEmployee e on e.company=c.name and e.status='Active' group by c.name order by employees desc""", as_dict=True)}
	cond, vals = "e.status='Active'", []
	if company:
		cond += " and e.company=%s"
		vals.append(company)
	out["projects"] = frappe.db.sql(f"""select ifnull(e.custom_project,'(none)') name, ifnull(p.project_name,'No project (office / not posted)') project_name,
		count(*) employees from tabEmployee e left join tabProject p on p.name=e.custom_project where {cond}
		group by e.custom_project order by employees desc""", vals, as_dict=True)
	if employee:
		e = frappe.db.get_value("Employee", employee, ["employee_name", "company", "custom_project", "designation",
			"department", "default_shift", "custom_dept_head_email"], as_dict=True) or {}
		e["project_name"] = frappe.db.get_value("Project", e.get("custom_project"), "project_name") if e.get("custom_project") else ""
		e["head_chain"] = _head_chain(e.get("custom_dept_head_email"))
		out["employee"] = e
	return out


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def project_query(doctype, txt, searchfield, start, page_len, filters):
	"""Projects where employees of the chosen company are posted (projects belong to JEWPL, staff of other companies work on them)."""
	company = (filters or {}).get("company")
	cond, vals = "e.status='Active' and ifnull(e.custom_project,'')!=''", {"txt": f"%{txt}%", "start": start, "len": page_len}
	if company:
		cond += " and e.company=%(company)s"
		vals["company"] = company
	return frappe.db.sql(f"""select p.name, p.project_name, concat(count(e.name), ' employees') from tabProject p
		join tabEmployee e on e.custom_project=p.name where {cond} and (p.name like %(txt)s or p.project_name like %(txt)s)
		group by p.name order by count(e.name) desc limit %(start)s, %(len)s""", vals)


# ---------------------------------------------------------------- rules

@frappe.whitelist()
def get_center(company=None, project=None, employee=None):
	_check()
	if project == "(none)":
		project = None
	level, target = _scope_level(company, project, employee)
	counts = {}
	if frappe.db.table_exists("JEW Rule Override"):
		for r in frappe.db.sql("select rule_key, count(*) n from `tabJEW Rule Override` where is_active=1 group by rule_key", as_dict=True):
			counts[r.rule_key] = r.n
	out, deleted, meta = [], [], _meta()
	for key, r in REGISTRY.items():
		m = meta.get(key) or {}
		gval, gsrc = rules.global_value(key, with_source=True)
		ov, osrc = _original(r)
		if m.get("deleted"):
			deleted.append({"key": key, "head": r.head, "sub": r.sub, "label": _label(r, m), "original_label": r.label, "kind": r.kind,
				"deleted_on": m.get("deleted_on"), "deleted_by": m.get("deleted_by"), "reason": m.get("delete_reason") or "",
				"deleted_by_name": frappe.utils.get_fullname(m.get("deleted_by")) if m.get("deleted_by") else "",
				"had_saved": cint(m.get("had_saved")), "saved_value": m.get("saved_value"), "override_names": m.get("overrides") or [],
				"global_value": _shown(r, gval), "global_source": gsrc, "original_value": _shown(r, ov), "wired": key in WIRED})
			continue
		value, src, o_level, o_target = rules.get(key, employee=employee, company=company, project=project, with_source=True)
		o_row = rules.find_override(key, o_level, o_target) if o_level else None
		out.append({
			"original_value": _shown(r, ov), "original_source": osrc, "original_label": r.label, "original_help": r.help or "",
			"renamed": bool(m.get("label") or "help" in m),
			"key": key, "head": r.head, "sub": r.sub, "label": _label(r, m), "help": _help(r, m), "kind": r.kind,
			"options": r.options, "levels": r.levels, "decision": r.decision, "code": r.source, "legacy": r.legacy,
			"default": _shown(r, rules.cast(r, r.default)), "value": _shown(r, value), "source": src,
			"source_label": SOURCE_LABEL.get(src, src), "override_level": o_level,
			"override_target": o_target, "override_label": _target_label(o_level, o_target),
			"override_name": o_row.name if o_row else None, "override_reason": o_row.reason if o_row else None,
			"global_value": _shown(r, gval), "global_source": gsrc, "override_count": counts.get(key, 0),
			"wired": key in WIRED,
		})
	return {"heads": HEADS, "rules": out, "deleted": deleted, "can_edit": _can_edit(), "scope_level": level,
	        "live": bool(frappe.conf.get("jew_hr_rules_live")), "wired_count": len(WIRED),
	        "scope_target": target, "scope_label": _target_label(level, target)}


@frappe.whitelist(methods=["POST"])
def save_rule(key, value, reason, effective_from=None, company=None, project=None, employee=None):
	_check(edit=True)
	if key not in REGISTRY:
		frappe.throw(_("Unknown rule"))
	if not (reason or "").strip():
		frappe.throw(_("A reason is required"))
	_not_deleted(key)
	if project == "(none)":
		project = None
	r = REGISTRY[key]
	value = rules.to_text(r, value)
	rules.validate_value(r, value)
	eff = str(getdate(effective_from or nowdate()))
	level, target = _scope_level(company, project, employee)
	old = rules.get(key, employee=employee, company=company, project=project)
	if level:
		if rules.LEVEL_CODE[level] not in (r.levels or ""):
			frappe.throw(_("{0} cannot be set per {1}").format(r.label, level.lower()))
		f = rules.LEVEL_FIELD[level]
		name = frappe.db.get_value("JEW Rule Override", {"rule_key": key, "level": level, f: target, "is_active": 1, "from_date": eff})
		doc = frappe.get_doc("JEW Rule Override", name) if name else frappe.new_doc("JEW Rule Override")
		doc.update({"rule_key": key, "level": level, f: target, "value": value, "from_date": eff, "reason": reason, "is_active": 1})
		doc.save()
		scope = f"{level}: {_target_label(level, target)}"
	else:
		s = frappe.get_doc("JEW HRMS Settings")
		row = next((x for x in s.rule_values if x.rule_key == key), None) or s.append("rule_values", {"rule_key": key})
		row.value = value
		s.save()
		scope = "Everyone"
	_log(r, scope, old, rules.cast(r, value), eff, reason)
	rules.clear_cache()
	return get_center(company, project, employee)


@frappe.whitelist(methods=["POST"])
def reset_override(name, reason, company=None, project=None, employee=None):
	"""Stop an override (kept for history) – the inherited value applies again."""
	_check(edit=True)
	if not (reason or "").strip():
		frappe.throw(_("A reason is required"))
	o = frappe.get_doc("JEW Rule Override", name)
	r = REGISTRY.get(o.rule_key)
	o.is_active = 0
	o.save()
	_log(r, f"{o.level}: {_target_label(o.level, o.get(rules.LEVEL_FIELD[o.level]))}", rules.cast(r, o.value), "(inherited)", nowdate(), reason)
	rules.clear_cache()
	return get_center(company, project, employee)


def _log(r, scope, old, new, eff, reason):
	head = next((h["label"] for h in HEADS if h["id"] == r.head), r.head)
	frappe.get_doc({"doctype": "JEW Rules Change Log", "rule_key": r.key, "rule_label": r.label, "head": head, "sub_head": r.sub,
		"scope": scope, "old_value": str(_shown(r, old)), "new_value": str(_shown(r, new)), "effective_from": eff,
		"reason": reason}).insert(ignore_permissions=True)


def _log_entry(rule_key, rule_label, head, sub_head, scope, old, new, reason, eff=None):
	"""Change-log row for things that are not REGISTRY rules (overrides by text, shift policies, Dept Heads)."""
	frappe.get_doc({"doctype": "JEW Rules Change Log", "rule_key": str(rule_key or "")[:140], "rule_label": str(rule_label or "")[:140],
		"head": head or "", "sub_head": sub_head or "", "scope": str(scope or "")[:140],
		"old_value": "" if old is None else str(old), "new_value": "" if new is None else str(new),
		"effective_from": eff or nowdate(), "reason": reason}).insert(ignore_permissions=True)


def _need_reason(reason):
	if not (reason or "").strip():
		frappe.throw(_("A reason is required"))
	return reason.strip()


def _head_label(r):
	return next((h["label"] for h in HEADS if h["id"] == r.head), r.head)


def _rule(key):
	r = REGISTRY.get(key)
	if not r:
		frappe.throw(_("Unknown rule: {0}").format(key))
	return r


# ---------------------------------------------------------------- rule detail / reset / overrides (CRUD)

@frappe.whitelist()
def get_rule_detail(key, company=None, project=None, employee=None):
	"""Everything the rule popup shows: meta, global / effective value, active overrides, last 10 changes."""
	_check()
	r = _rule(key)
	if project == "(none)":
		project = None
	level, target = _scope_level(company, project, employee)
	value, src, o_level, o_target = rules.get(key, employee=employee, company=company, project=project, with_source=True)
	gval, gsrc = rules.global_value(key, with_source=True)
	lv = rules.legacy_value(r)
	saved = any(x.rule_key == key for x in (frappe.get_doc("JEW HRMS Settings").get("rule_values") or []))
	overrides = []
	if frappe.db.table_exists("JEW Rule Override"):
		overrides = frappe.get_all("JEW Rule Override", filters={"rule_key": key, "is_active": 1},
			fields=["name", "rule_key", "rule_label", "level", "company", "project", "employee", "employee_name", "value",
			        "from_date", "to_date", "reason", "modified", "modified_by"], order_by="level, from_date desc")
		for o in overrides:
			o.target = o.get(rules.LEVEL_FIELD[o.level])
			o.target_label = o.employee_name if o.level == "Employee" and o.employee_name else _target_label(o.level, o.target)
	m = _meta().get(key) or {}
	ov, osrc = _original(r)
	return {
		"original_value": _shown(r, ov), "original_source": osrc, "original_label": r.label, "original_help": r.help or "",
		"renamed": bool(m.get("label") or "help" in m), "deleted": cint(m.get("deleted")),
		"key": key, "head": r.head, "head_label": _head_label(r), "sub": r.sub, "label": _label(r, m), "help": _help(r, m), "kind": r.kind,
		"options": r.options, "levels": r.levels, "decision": r.decision, "code": r.source, "legacy": r.legacy,
		"legacy_value": _shown(r, rules.cast(r, lv)) if lv not in (None, "") else "",
		"default": _shown(r, rules.cast(r, r.default)), "value": _shown(r, value), "source": src,
		"source_label": SOURCE_LABEL.get(src, src), "override_level": o_level, "override_label": _target_label(o_level, o_target),
		"global_value": _shown(r, gval), "global_source": gsrc, "global_source_label": SOURCE_LABEL.get(gsrc, gsrc),
		"saved_in_settings": saved, "overrides": overrides, "log": get_change_log(key, 10),
		"scope_level": level, "scope_label": _target_label(level, target),
		"level_allowed": (not level) or rules.LEVEL_CODE[level] in (r.levels or ""),
		"wired": key in WIRED, "live": bool(frappe.conf.get("jew_hr_rules_live")), "can_edit": _can_edit(),
	}


@frappe.whitelist(methods=["POST"])
def reset_rule(key, reason, company=None, project=None, employee=None):
	"""Remove the rule's row from JEW HRMS Settings → the global value falls back to legacy site_config / code default."""
	_check(edit=True)
	reason = _need_reason(reason)
	r = _rule(key)
	s = frappe.get_doc("JEW HRMS Settings")
	keep = [x for x in s.rule_values if x.rule_key != key]
	if len(keep) == len(s.rule_values):
		frappe.throw(_("{0} already uses its original value").format(r.label))
	old = rules.global_value(key)
	s.set("rule_values", keep)
	s.save()
	rules.clear_cache()
	new, src = rules.global_value(key, with_source=True)
	_log_entry(key, r.label, _head_label(r), r.sub, "Everyone", _shown(r, old),
		f"(original) {_shown(r, new)} [{SOURCE_LABEL.get(src, src)}]", reason)
	return get_center(company, project, employee)


def _override_scope(o):
	target = o.get(rules.LEVEL_FIELD[o.level]) if o.level in rules.LEVEL_FIELD else None
	label = (o.get("employee_name") or _target_label(o.level, target)) if o.level == "Employee" else _target_label(o.level, target)
	return f"{o.level}: {label}"


@frappe.whitelist(methods=["POST"])
def save_override(data, reason):
	"""Create (no name) or update (name) a JEW Rule Override. The DocType controller validates level, target, dates, value and clashes."""
	_check(edit=True)
	reason = _need_reason(reason)
	d = frappe.parse_json(data) or {}
	r = _rule(d.get("rule_key"))
	_not_deleted(r.key)
	level = d.get("level")
	if level not in rules.LEVEL_FIELD:
		frappe.throw(_("Choose the level: Company, Project or Employee"))
	f = rules.LEVEL_FIELD[level]
	target = d.get(f) or d.get("target")
	if not target or target == "(none)":
		frappe.throw(_("Select the {0}").format(_(level).lower()))
	try:
		value = rules.to_text(r, d.get("value"))
	except ValueError:
		frappe.throw(_("{0}: not valid JSON").format(r.label))
	rules.validate_value(r, value)
	name = d.get("name")
	if name:
		doc = frappe.get_doc("JEW Rule Override", name)
		old = f"{_shown(r, rules.cast(r, doc.value))} ({_override_scope(doc)}, from {doc.from_date}{' to ' + str(doc.to_date) if doc.to_date else ''})"
	else:
		doc = frappe.new_doc("JEW Rule Override")
		old = "(new override)"
	doc.update({"rule_key": r.key, "level": level, "company": None, "project": None, "employee": None, f: target, "value": value,
		"from_date": str(getdate(d.get("from_date") or nowdate())), "to_date": str(getdate(d["to_date"])) if d.get("to_date") else None,
		"reason": reason, "is_active": 1})
	doc.flags.ignore_permissions = True
	doc.save()
	rules.clear_cache()
	_log_entry(r.key, r.label, _head_label(r), r.sub, _override_scope(doc), old,
		f"{_shown(r, rules.cast(r, value))} (from {doc.from_date}{' to ' + str(doc.to_date) if doc.to_date else ''})", reason, doc.from_date)
	return {"name": doc.name}


@frappe.whitelist(methods=["POST"])
def delete_override(name, reason):
	"""Really delete an override (the inherited value applies again). Logged with its last value."""
	_check(edit=True)
	reason = _need_reason(reason)
	o = frappe.get_doc("JEW Rule Override", name)
	r = REGISTRY.get(o.rule_key)
	scope = _override_scope(o)
	old = f"{_shown(r, rules.cast(r, o.value)) if r else o.value} (from {o.from_date}{' to ' + str(o.to_date) if o.to_date else ''})"
	frappe.delete_doc("JEW Rule Override", name, ignore_permissions=True)
	rules.clear_cache()
	_log_entry(o.rule_key, o.rule_label or (r.label if r else o.rule_key), _head_label(r) if r else "", r.sub if r else "",
		scope, old, "(deleted – inherited value applies)", reason)
	return {"deleted": name}


@frappe.whitelist()
def get_overrides(company=None, project=None, employee=None):
	_check()
	if project == "(none)":
		project = None
	rows = frappe.get_all("JEW Rule Override", filters={"is_active": 1},
		fields=["name", "rule_key", "rule_label", "level", "company", "project", "employee", "employee_name", "value", "from_date", "to_date", "reason"],
		order_by="level, rule_key")
	chain = rules.scope_chain(employee, company, project)
	if chain:
		keep = {(l, t) for l, t in chain}
		rows = [x for x in rows if (x.level, x.get(rules.LEVEL_FIELD[x.level])) in keep]
	for x in rows:
		x.target_label = x.employee_name if x.level == "Employee" else _target_label(x.level, x.get(rules.LEVEL_FIELD[x.level]))
		rr = REGISTRY.get(x.rule_key)
		x.head = next((h["label"] for h in HEADS if rr and h["id"] == rr.head), "")
	return rows


@frappe.whitelist()
def get_change_log(key=None, limit=200):
	_check()
	return frappe.get_all("JEW Rules Change Log", filters={"rule_key": key} if key else {},
		fields=["name", "creation", "owner", "rule_key", "rule_label", "head", "sub_head", "scope", "old_value", "new_value", "effective_from", "reason"],
		order_by="creation desc", limit=int(limit))


# ---------------------------------------------------------------- built-in rules: edit (name, description, value), delete, restore

@frappe.whitelist(methods=["POST"])
def edit_rule(key, reason, label=None, help=None, value=None, change_value=0, effective_from=None, company=None, project=None, employee=None):
	"""Edit a built-in rule in one go: the name / description shown in the Rules Center and (change_value=1) its value for the
	selected scope. The value goes through save_rule (same checks and log); the name / description change is logged too."""
	_check(edit=True)
	reason = _need_reason(reason)
	r = _rule(key)
	_not_deleted(key)
	changed = False
	if cint(change_value):
		save_rule(key, value, reason, effective_from, company, project, employee)
		changed = True
	meta = _meta()
	m = dict(meta.get(key) or {})
	old_label, old_help = _label(r, m), _help(r, m)
	new_label = (label or "").strip() or r.label
	new_help = (help or "").strip() if help is not None else old_help
	if len(new_label) > 140:
		frappe.throw(_("Rule name: keep it under 140 characters"))
	if new_label != old_label or new_help != old_help:
		m.pop("label", None)
		m.pop("help", None)
		if new_label != r.label:
			m["label"] = new_label
		if new_help != (r.help or ""):
			m["help"] = new_help
		meta[key] = m
		_save_meta(meta)
		_log_entry(key, new_label, _head_label(r), r.sub, "Rule name / description",
			f"{old_label} | {old_help or '—'}", f"{new_label} | {new_help or '—'}", reason)
		changed = True
	if not changed:
		frappe.throw(_("Nothing has changed."))
	return get_center(company, project, employee)


@frappe.whitelist(methods=["POST"])
def delete_builtin_rule(key, reason, company=None, project=None, employee=None):
	"""'Delete' a built-in rule: the code still needs the rule, so it cannot really go. It is taken off the lists, its value saved
	here is removed and its active overrides are switched off, so the app uses the original value (site_config / code default).
	Everything removed is remembered, and restore_builtin_rule puts it back."""
	_check(edit=True)
	reason = _need_reason(reason)
	r = _rule(key)
	meta = _meta()
	m = dict(meta.get(key) or {})
	if m.get("deleted"):
		frappe.throw(_("{0} is already deleted").format(_label(r, m)))
	old_global = rules.global_value(key)
	s = frappe.get_doc("JEW HRMS Settings")
	row = next((x for x in s.rule_values if x.rule_key == key), None)
	if row:
		saved = row.value
		s.set("rule_values", [x for x in s.rule_values if x.rule_key != key])
		s.save()
	ovr = frappe.get_all("JEW Rule Override", filters={"rule_key": key, "is_active": 1}, pluck="name") if frappe.db.table_exists("JEW Rule Override") else []
	for n in ovr:
		frappe.db.set_value("JEW Rule Override", n, "is_active", 0)
	rules.clear_cache()
	new, src = rules.global_value(key, with_source=True)
	m.update({"deleted": 1, "deleted_on": frappe.utils.now(), "deleted_by": frappe.session.user, "delete_reason": reason,
		"had_saved": 1 if row else 0, "saved_value": saved if row else None, "overrides": ovr})
	meta[key] = m
	_save_meta(meta)
	_log_entry(key, _label(r, m), _head_label(r), r.sub, "Everyone",
		f"{_shown(r, old_global)}" + (f" + {len(ovr)} override(s)" if ovr else ""),
		f"(rule deleted) app uses the original value {_shown(r, new)} [{SOURCE_LABEL.get(src, src)}]", reason)
	return get_center(company, project, employee)


@frappe.whitelist(methods=["POST"])
def restore_builtin_rule(key, reason, company=None, project=None, employee=None):
	"""Bring a deleted built-in rule back with the value and overrides it had when it was deleted."""
	_check(edit=True)
	reason = _need_reason(reason)
	r = _rule(key)
	meta = _meta()
	m = dict(meta.get(key) or {})
	if not m.get("deleted"):
		frappe.throw(_("{0} is not deleted").format(_label(r, m)))
	if cint(m.get("had_saved")) and m.get("saved_value") is not None:
		s = frappe.get_doc("JEW HRMS Settings")
		if not any(x.rule_key == key for x in s.rule_values):
			s.append("rule_values", {"rule_key": key, "value": m.get("saved_value")})
			s.save()
	back = 0
	for n in m.get("overrides") or []:
		if frappe.db.exists("JEW Rule Override", n):
			frappe.db.set_value("JEW Rule Override", n, "is_active", 1)
			back += 1
	rules.clear_cache()
	for k in ("deleted", "deleted_on", "deleted_by", "delete_reason", "had_saved", "saved_value", "overrides"):
		m.pop(k, None)
	meta[key] = m
	_save_meta(meta)
	new = rules.global_value(key)
	_log_entry(key, _label(r, m), _head_label(r), r.sub, "Everyone", "(deleted)",
		f"(rule restored) {_shown(r, new)}" + (f" + {back} override(s)" if back else ""), reason)
	return get_center(company, project, employee)


# ---------------------------------------------------------------- shift policies

POLICY_DT = "JEW Shift Attendance Policy"
# fieldname → type, exactly the fields of jew_shift_attendance_policy.json
POLICY_FIELDS = {
	"shift_name": "Data", "shift_start_time": "Time", "shift_end_time": "Time", "break_minutes": "Int",
	"full_day_minimum_hours": "Float", "half_day_minimum_hours": "Float", "late_coming_grace_minutes": "Int",
	"early_going_grace_minutes": "Int", "max_late_coming_allowed_per_month": "Int", "max_early_going_allowed_per_month": "Int",
	"max_short_hours_allowed_per_month": "Int", "action_after_late_limit": "Select", "action_after_early_limit": "Select",
	"action_after_short_hours_limit": "Select", "is_active": "Check",
}


def _policy_fields():
	meta = frappe.get_meta(POLICY_DT)
	return [f for f in POLICY_FIELDS if meta.has_field(f)]


def _time_str(v):
	if v in (None, ""):
		return ""
	if hasattr(v, "total_seconds"):
		s = int(v.total_seconds())
		return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"
	p = str(v).split(".")[0].split(":")
	p = (p + ["0", "0", "0"])[:3]
	try:
		return f"{int(p[0]):02d}:{int(p[1]):02d}:{int(p[2]):02d}"
	except ValueError:
		return str(v)


def _policy_value(f, v):
	t = POLICY_FIELDS.get(f)
	if t == "Time":
		return _time_str(v)
	if t in ("Int", "Check"):
		return cint(v)
	if t == "Float":
		return flt(v)
	return "" if v is None else str(v).strip()


def _policy_warning(p):
	def mins(t):
		x = str(t or "0:0").split(":")
		return int(x[0]) * 60 + int(x[1])

	try:
		window = mins(p.get("shift_end_time")) - mins(p.get("shift_start_time"))
	except (ValueError, IndexError):
		return "Start or end time is not valid"
	avail = window - int(p.get("break_minutes") or 0)
	if window <= 0:
		return "End time is before start time"
	if avail < float(p.get("full_day_minimum_hours") or 0) * 60:
		return f"Full day needs {p.get('full_day_minimum_hours')} h, the shift gives {avail // 60} h {avail % 60:02d} m after the break"
	return ""


def _shift_users(shift_name):
	if not shift_name:
		return 0
	return frappe.db.count("Employee", {"status": "Active", "default_shift": shift_name})


@frappe.whitelist()
def get_policies():
	_check()
	if not frappe.db.table_exists(POLICY_DT):
		return []
	rows = frappe.get_all(POLICY_DT, fields=["name"] + _policy_fields(), order_by="shift_name")
	used = {r.default_shift: r.n for r in frappe.db.sql("""select default_shift, count(*) n from tabEmployee
		where status='Active' group by default_shift""", as_dict=True)}
	for r in rows:
		r.shift_start_time, r.shift_end_time = _time_str(r.shift_start_time), _time_str(r.shift_end_time)
		r.employees = used.get(r.shift_name, 0)
		r.warning = _policy_warning(r)
	return rows


@frappe.whitelist()
def get_policy(name):
	_check()
	doc = frappe.get_doc(POLICY_DT, name)
	out = frappe._dict({f: _policy_value(f, doc.get(f)) for f in _policy_fields()})
	out.update({"name": doc.name, "modified": doc.modified, "modified_by": doc.modified_by,
		"employees": _shift_users(doc.shift_name), "can_edit": _can_edit()})
	out.warning = _policy_warning(out)
	return out


def _policy_text(p, fields):
	return "; ".join(f"{f}: {p.get(f)}" for f in fields)


@frappe.whitelist(methods=["POST"])
def save_policy(data, reason):
	"""Create (no name) or update a JEW Shift Attendance Policy. Renaming a shift that employees use is refused."""
	_check(edit=True)
	reason = _need_reason(reason)
	if not frappe.db.table_exists(POLICY_DT):
		frappe.throw(_("JEW Shift Attendance Policy is not installed on this site"))
	d = frappe.parse_json(data) or {}
	fields = _policy_fields()
	name = d.get("name")
	doc = frappe.get_doc(POLICY_DT, name) if name else frappe.new_doc(POLICY_DT)
	before = {f: _policy_value(f, doc.get(f)) for f in fields} if name else {}
	shift = (d.get("shift_name") or doc.get("shift_name") or "").strip()
	if not shift:
		frappe.throw(_("Shift name is required"))
	dup = frappe.db.get_value(POLICY_DT, {"shift_name": shift, "name": ("!=", name or "")})
	if dup:
		frappe.throw(_("Another policy already uses the shift name {0}").format(shift))
	if name and before.get("shift_name") and before["shift_name"] != shift:
		n = _shift_users(before["shift_name"])
		if n:
			frappe.throw(_("{0} active employees have {1} as their default shift. Keep the shift name, or change their default shift first.")
				.format(n, before["shift_name"]))
	for f in fields:
		if f in d and d.get(f) is not None:
			doc.set(f, _policy_value(f, d.get(f)))
	doc.shift_name = shift
	for f in ("shift_start_time", "shift_end_time"):
		if f in fields and not doc.get(f):
			frappe.throw(_("{0} is required").format(f.replace("_", " ").capitalize()))
	doc.flags.ignore_permissions = True
	doc.save()
	after = {f: _policy_value(f, doc.get(f)) for f in fields}
	changed = [f for f in fields if str(before.get(f, "")) != str(after.get(f))] if name else fields
	if changed:
		_log_entry("policy." + shift, shift, "Shift policies", "", "Shift policy",
			_policy_text(before, changed) if name else "(new policy)", _policy_text(after, changed), reason)
	return get_policy(doc.name)


@frappe.whitelist(methods=["POST"])
def delete_policy(name, reason):
	"""Delete a policy – refused while any active Employee has this shift as default shift."""
	_check(edit=True)
	reason = _need_reason(reason)
	doc = frappe.get_doc(POLICY_DT, name)
	n = _shift_users(doc.shift_name)
	if n:
		frappe.throw(_("Cannot delete {0}: {1} active employees have it as their default shift. Change their default shift first, or set the policy inactive instead.")
			.format(doc.shift_name, n))
	fields = _policy_fields()
	old = _policy_text({f: _policy_value(f, doc.get(f)) for f in fields}, fields)
	frappe.delete_doc(POLICY_DT, name, ignore_permissions=True)
	_log_entry("policy." + (doc.shift_name or name), doc.shift_name or name, "Shift policies", "", "Shift policy", old, "(deleted)", reason)
	return {"deleted": name}


# ---------------------------------------------------------------- Dept Head tree

def _emails_of(emp):
	return {str(x).lower() for x in (emp.get("user_id"), emp.get("company_email")) if x}


def _head_chain(head_email, depth=6):
	out, seen, h = [], set(), (head_email or "").lower()
	while h and h not in seen and len(out) < depth:
		seen.add(h)
		e = frappe.db.sql("""select employee_name, custom_dept_head_email from tabEmployee where status='Active'
			and (lower(user_id)=%s or lower(company_email)=%s) limit 1""", (h, h), as_dict=True)
		if not e:
			out.append(h)
			break
		out.append(e[0].employee_name)
		h = (e[0].custom_dept_head_email or "").lower()
	return out


@frappe.whitelist()
def get_hierarchy():
	"""Dept Head tree from Employee → Dept Head Email (the same link the HRMS code uses)."""
	_check()
	emps = frappe.db.sql("""select e.name, e.employee_name, e.designation, e.company, e.user_id, e.company_email,
		lower(ifnull(e.custom_dept_head_email,'')) head, ifnull(p.project_name,'') project from tabEmployee e
		left join tabProject p on p.name=e.custom_project where e.status='Active'""", as_dict=True)
	by_mail, teams = {}, {}
	for e in emps:
		for m in _emails_of(e):
			by_mail[m] = e
		if e.head:
			teams.setdefault(e.head, []).append(e)
	conf = frappe.conf
	special = {
		"od": {str(x).lower() for x in (conf.get("jew_od_approvers") or [])},
		"editors": {str(x).lower() for x in (conf.get("jew_project_attendance_editors") or [])},
		"locks": {str(k).lower(): v for k, v in (conf.get("jew_punch_audit_user_projects") or {}).items()},
		"live": {str(x).lower() for x in (conf.get("jew_hrms_live_check_heads") or [])},
	}
	sole = conf.get("jew_sole_approver") or {}
	sole_count = {}
	for approver in sole.values():
		sole_count[str(approver).lower()] = sole_count.get(str(approver).lower(), 0) + 1
	face = {r.v: r.n for r in frappe.db.sql("""select lower(custom_face_approver_email) v, count(*) n from tabEmployee
		where status='Active' and ifnull(custom_face_approver_email,'')!='' group by v""", as_dict=True)}
	heads = []
	for mail, team in teams.items():
		e = by_mail.get(mail) or {}
		user = e.get("user_id") or mail
		roles = frappe.get_roles(user) if frappe.db.exists("User", user) else []
		by_project = {}
		for t in team:
			by_project[t.project or "No project"] = by_project.get(t.project or "No project", 0) + 1
		powers = []
		if mail in special["od"]:
			powers.append("One-step On Duty approver for NP II / 6J (jew_od_approvers)")
		if mail in special["editors"]:
			powers.append("Edits attendance of the whole NP II + 6J project (jew_project_attendance_editors)")
		if mail in special["locks"]:
			powers.append("Project lock: " + ", ".join(special["locks"][mail]) + " (jew_punch_audit_user_projects)")
		if mail in special["live"]:
			powers.append("Live face check reviewer (jew_hrms_live_check_heads)")
		if face.get(mail):
			powers.append(f"Face approver for {face[mail]} employees")
		if sole_count.get(mail):
			powers.append(f"Sole approver for {sole_count[mail]} employees (jew_sole_approver)")
		heads.append({
			"email": mail, "name": e.get("employee_name") or frappe.db.get_value("User", mail, "full_name") or mail, "designation": e.get("designation") or "",
			"company": e.get("company") or "", "parent": e.get("head") or "", "team": len(team), "projects": by_project,
			"roles": [x for x in roles if x.startswith("JEW HRMS")], "powers": powers,
		})
	known = {h["email"] for h in heads}
	for h in heads:  # parent only if the parent is also a head in the tree
		if h["parent"] not in known:
			h["parent"] = ""
	without = frappe.db.sql("""select company, count(*) n from tabEmployee where status='Active'
		and ifnull(custom_dept_head_email,'')='' group by company order by n desc""", as_dict=True)
	return {"heads": sorted(heads, key=lambda x: -x["team"]), "without_head": without,
	        "active": len(emps), "with_head": sum(len(t) for t in teams.values()), "can_edit": _can_edit()}


# ---------------------------------------------------------------- Dept Head edits (only Employee.custom_dept_head_email changes)

def _employee_by_email(email):
	e = frappe.db.sql("""select name, employee_name, user_id, company_email, custom_dept_head_email from tabEmployee
		where status='Active' and (lower(user_id)=%s or lower(company_email)=%s) limit 1""", (email, email), as_dict=True)
	return e[0] if e else None


def _employee_list(employees):
	lst = frappe.parse_json(employees) if isinstance(employees, str) else employees
	if isinstance(lst, str):
		lst = [lst]
	out = []
	for x in lst or []:
		x = str(x).strip()
		if x and x not in out:
			out.append(x)
	if not out:
		frappe.throw(_("Select at least one employee"))
	if len(out) > 500:
		frappe.throw(_("Select at most 500 employees at a time"))
	rows = frappe.get_all("Employee", filters={"name": ("in", out)},
		fields=["name", "employee_name", "user_id", "company_email", "custom_dept_head_email"])
	missing = set(out) - {r.name for r in rows}
	if missing:
		frappe.throw(_("Employee not found: {0}").format(", ".join(sorted(missing))))
	return rows


@frappe.whitelist()
def employee_email(employee):
	"""Name + the email that identifies an employee as a Dept Head (user_id, else company_email)."""
	_check()
	e = frappe.db.get_value("Employee", employee, ["name", "employee_name", "designation", "company", "status", "user_id",
		"company_email", "custom_dept_head_email"], as_dict=True)
	if not e:
		frappe.throw(_("Employee not found: {0}").format(employee))
	e.email = e.user_id or e.company_email or ""
	return e


@frappe.whitelist()
def get_head_team(head_email):
	"""Active employees whose Dept Head Email is this head (direct team)."""
	_check()
	return frappe.db.sql("""select e.name, e.employee_name, e.designation, e.company, ifnull(p.project_name,'') project
		from tabEmployee e left join tabProject p on p.name=e.custom_project
		where e.status='Active' and lower(ifnull(e.custom_dept_head_email,''))=%s order by e.employee_name""",
		((head_email or "").strip().lower(),), as_dict=True)


@frappe.whitelist(methods=["POST"])
def set_dept_head(employees, head_email, reason):
	"""Set Employee.custom_dept_head_email = head_email for each employee. Nothing else on Employee changes."""
	_check(edit=True)
	reason = _need_reason(reason)
	email = (head_email or "").strip().lower()
	if not email:
		frappe.throw(_("Choose the Dept Head"))
	head = _employee_by_email(email)
	if not head:
		frappe.throw(_("{0} is not the User ID or Company Email of an active employee").format(head_email))
	stored = next((x for x in (head.user_id, head.company_email) if x and x.strip().lower() == email), head_email.strip())
	chain, h = set(), email  # the head and everyone above them – none of them may report to the head (no loops)
	while h and h not in chain and len(chain) < 50:
		chain.add(h)
		up = _employee_by_email(h)
		h = (up.custom_dept_head_email or "").strip().lower() if up else ""
	rows = _employee_list(employees)
	for e in rows:
		if _emails_of(e) & chain:
			frappe.throw(_("{0} cannot report to {1}: that makes a loop in the Dept Head tree").format(e.employee_name, head.employee_name))
	changed = 0
	for e in rows:
		old = (e.custom_dept_head_email or "").strip()
		if old.lower() == email:
			continue
		frappe.db.set_value("Employee", e.name, "custom_dept_head_email", stored)
		_log_entry("hierarchy." + email, f"Dept Head: {head.employee_name}", "Dept Heads", "Team",
			f"Employee: {e.employee_name} ({e.name})", old or "(none)", stored, reason)
		changed += 1
	return {"changed": changed, "unchanged": len(rows) - changed, "head": stored}


@frappe.whitelist(methods=["POST"])
def clear_dept_head(employees, reason, head_email=None):
	"""Clear Employee.custom_dept_head_email. With head_email, only employees currently under that head are touched."""
	_check(edit=True)
	reason = _need_reason(reason)
	only = (head_email or "").strip().lower()
	rows = _employee_list(employees)
	changed = 0
	for e in rows:
		old = (e.custom_dept_head_email or "").strip()
		if not old or (only and old.lower() != only):
			continue
		h = _employee_by_email(old.lower())
		frappe.db.set_value("Employee", e.name, "custom_dept_head_email", None)
		_log_entry("hierarchy." + old.lower(), f"Dept Head: {h.employee_name if h else old}", "Dept Heads", "Team",
			f"Employee: {e.employee_name} ({e.name})", old, "(none)", reason)
		changed += 1
	return {"changed": changed, "unchanged": len(rows) - changed}

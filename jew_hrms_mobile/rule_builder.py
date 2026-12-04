"""HR Rules Center – custom rules (create / edit / delete / test).

A custom rule = WHEN (trigger) + FOR (Company / Project / Employee) + IF (conditions, all or any) + THEN (actions).
Conditions and actions come from the fixed lists below – no code or formula is ever stored or run.
Modes: Active (actions run), Shadow (evaluated and logged only) or Off. rule_engine.py runs them at the HRMS triggers.
Active is allowed only for connected triggers and for the live actions (block / notify / notify email); actions that
would change attendance, approvals or leave balances stay Shadow-only for now.
"""
import json

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate

TRIGGERS = ["Punch IN", "Punch OUT", "Daily attendance (nightly job)", "Leave applied", "Late / early request",
            "On Duty request", "Regularization request", "Face registration", "Request still pending (reminder job)",
            "Month end (payroll)", "Any request"]
# key: (label, type, options)
INPUTS = {
	"late_minutes": ("Late by (minutes)", "number", None), "early_minutes": ("Left early by (minutes)", "number", None),
	"worked_hours": ("Hours worked", "number", None), "late_count_month": ("Late days this month", "number", None),
	"request_count_month": ("Requests of this type this month", "number", None), "punch_time": ("Punch time (HH:MM)", "time", None),
	"punch_count_today": ("Punches today", "number", None), "distance_m": ("Distance from attendance location (m)", "number", None),
	"face_distance": ("Face match distance", "number", None), "clock_drift_s": ("Phone clock difference (seconds)", "number", None),
	"day_type": ("Day type", "select", ["Working day", "Sunday", "Holiday", "National holiday", "Festival day"]),
	"leave_type": ("Leave type", "select", ["Casual Leave", "Privilege Leave", "Sick Leave", "Compensatory Off", "Leave Without Pay"]),
	"leave_days": ("Leave days", "number", None), "backdated_days": ("Back-dated by (days)", "number", None),
	"pending_days": ("Pending for (days)", "number", None), "project": ("Project", "text", None),
	"designation": ("Designation", "text", None), "department": ("Department", "text", None),
	"has_dept_head": ("Has a Dept Head", "select", ["Yes", "No"]), "employee": ("Employee ID", "text", None),
}
OPS = {"number": [">", ">=", "<", "<=", "=", "!="], "time": ["after", "before"], "select": ["is", "is not"], "text": ["is", "is not", "contains"]}
# key: (label, options or None = free text)
ACTIONS = {
	"status": ("Set attendance status", ["Present", "Half Day", "Absent", "Regularization Required"]),
	"count": ("Count as", ["Late day", "Early-going day", "Short-hours day"]),
	"waive": ("Waive", ["Late", "Early going", "Short hours"]),
	"flag": ("Add a punch audit flag", ["Warning", "Serious"]),
	"block": ("Block it with a message", None),
	"approval": ("Require approval by", ["Dept Head", "Dept Head of Dept Head", "HR", "MD", "Face approver"]),
	"sole": ("Only this person approves (email)", None),
	"skip": ("Skip approval stage", ["Dept Head", "MD", "HR"]),
	"auto": ("Auto-approve", ["Yes"]),
	"notify": ("Notify", ["Employee", "Dept Head", "HR", "MD"]),
	"notify_email": ("Notify this email", None),
	"deduct": ("Deduct leave", ["0.5 day CL", "1 day CL", "0.5 day LWP", "1 day LWP"]),
}
MODES = ["Active", "Shadow", "Off"]
DT = "JEW Custom Rule"


def _engine():
	from jew_hrms_mobile import rule_engine
	return rule_engine


def _check(edit=False):
	from jew_hrms_mobile.hr_rules_center import _check as c
	c(edit=edit)


def validate_rule(doc):
	"""Shared by the DocType controller and save_rule."""
	if not (doc.get("rule_name") or "").strip():
		frappe.throw(_("Rule name is required"))
	if doc.get("trigger") not in TRIGGERS:
		frappe.throw(_("Choose a trigger"))
	if doc.get("mode") not in MODES:
		frappe.throw(_("Mode must be Active, Shadow or Off"))
	if doc.get("match") not in ("All", "Any"):
		frappe.throw(_("Match must be All or Any"))
	for i, c in enumerate(doc.get("conditions") or [], 1):
		inp = INPUTS.get(c.get("input"))
		if not inp:
			frappe.throw(_("Condition {0}: choose what to check").format(i))
		if c.get("operator") not in OPS[inp[1]]:
			frappe.throw(_("Condition {0}: operator must be one of {1}").format(i, ", ".join(OPS[inp[1]])))
		if inp[1] == "number":
			try:
				float(c.get("value"))
			except (TypeError, ValueError):
				frappe.throw(_("Condition {0}: {1} needs a number").format(i, inp[0]))
		if inp[2] and c.get("value") not in inp[2]:
			frappe.throw(_("Condition {0}: choose one of {1}").format(i, ", ".join(inp[2])))
	acts = doc.get("actions") or []
	if not acts:
		frappe.throw(_("Add at least one action"))
	for i, a in enumerate(acts, 1):
		act = ACTIONS.get(a.get("action"))
		if not act:
			frappe.throw(_("Action {0}: choose an action").format(i))
		if act[1] and a.get("parameter") not in act[1]:
			frappe.throw(_("Action {0}: choose one of {1}").format(i, ", ".join(act[1])))
		if not act[1] and not (a.get("parameter") or "").strip():
			frappe.throw(_("Action {0}: {1} needs a value").format(i, act[0]))
		if a.get("action") in ("notify_email", "sole") and "@" not in (a.get("parameter") or ""):
			frappe.throw(_("Action {0}: {1} needs an email address").format(i, act[0]))
	if doc.get("mode") == "Active":
		eng = _engine()
		if doc.get("trigger") not in eng.CONNECTED_TRIGGERS:
			frappe.throw(_("{0} is not connected to the rule engine yet – keep this rule in Shadow or Off").format(doc.get("trigger")))
		not_live = [ACTIONS[a["action"]][0] for a in acts if a.get("action") not in eng.LIVE_ACTIONS]
		if not_live:
			frappe.throw(_("Active is possible only with these actions for now: Block it with a message, Notify, Notify this email. "
			               "Keep this rule in Shadow, or remove: {0}").format(", ".join(not_live)))
		if any(a.get("action") == "block" for a in acts) and doc.get("trigger") not in eng.BLOCKABLE_TRIGGERS:
			frappe.throw(_("Block works only on punches and requests, not on {0}").format(doc.get("trigger")))


def sentence(r):
	scope = " › ".join(x for x in [r.get("company"), r.get("project_name") or r.get("project"), r.get("employee_name") or r.get("employee")] if x) or "everyone"
	conds = [f"{INPUTS.get(c['input'], (c['input'],))[0]} {c['operator']} {c['value']}" for c in (r.get("conditions") or [])]
	acts = [f"{ACTIONS.get(a['action'], (a['action'],))[0]}: {a.get('parameter') or ''}".rstrip(": ") for a in (r.get("actions") or [])]
	j = " or " if r.get("match") == "Any" else " and "
	return f"When {r.get('trigger')} for {scope}" + (f", if {j.join(conds)}" if conds else "") + f", then {' and '.join(acts)}"


def _as_dict(name):
	d = frappe.get_doc(DT, name).as_dict()
	d.project_name = frappe.db.get_value("Project", d.project, "project_name") if d.project else ""
	d.employee_name = frappe.db.get_value("Employee", d.employee, "employee_name") if d.employee else ""
	d.conditions = [{"input": c.input, "operator": c.operator, "value": c.value} for c in d.conditions]
	d.actions = [{"action": a.action, "parameter": a.parameter} for a in d.actions]
	d.head = d.get("head") or ""
	d.sentence = sentence(d)
	return d


def _log(name, old, new, reason):
	frappe.get_doc({"doctype": "JEW Rules Change Log", "rule_key": "custom." + name, "rule_label": name, "head": "Custom rules",
	                "sub_head": "", "scope": "Custom rule", "old_value": old or "", "new_value": new or "",
	                "effective_from": nowdate(), "reason": reason}).insert(ignore_permissions=True)


@frappe.whitelist()
def get_meta():
	_check()
	eng = _engine()
	return {"triggers": TRIGGERS, "modes": MODES, "ops": OPS, "engine_on": eng.is_on(),
	        "connected": [t for t in TRIGGERS if t in eng.CONNECTED_TRIGGERS], "blockable": [t for t in TRIGGERS if t in eng.BLOCKABLE_TRIGGERS],
	        "live_actions": [k for k in ACTIONS if k in eng.LIVE_ACTIONS],
	        "inputs": [{"key": k, "label": v[0], "type": v[1], "options": v[2]} for k, v in INPUTS.items()],
	        "actions": [{"key": k, "label": v[0], "options": v[1]} for k, v in ACTIONS.items()]}


def _has_head():
	return frappe.get_meta(DT).has_field("head")


@frappe.whitelist()
def list_rules(head=None):
	"""All custom rules, or only those filed under one HR Rules Center section (head = HEADS id)."""
	_check()
	if not frappe.db.table_exists(DT):
		return []
	filters = {}
	if head:
		if not _has_head():
			return []
		filters["head"] = head
	return [_as_dict(n) for n in frappe.get_all(DT, filters=filters, order_by="modified desc", pluck="name")]


@frappe.whitelist(methods=["POST"])
def save_rule(data, reason=None):
	_check(edit=True)
	d = frappe.parse_json(data)
	if not (reason or "").strip():
		frappe.throw(_("A reason is required"))
	validate_rule(d)
	head = (d.get("head") or "").strip()
	if head:
		from jew_hrms_mobile.rules_registry import HEADS
		if head not in {h["id"] for h in HEADS}:
			frappe.throw(_("Unknown section: {0}").format(head))
	d["head"] = head
	is_new = not d.get("name")
	doc = frappe.new_doc(DT) if is_new else frappe.get_doc(DT, d["name"])
	old = "" if is_new else doc.get("description_text") or sentence(_as_dict(doc.name))
	doc.update({k: d.get(k) for k in ("rule_name", "trigger", "head", "company", "project", "employee", "match", "mode", "from_date", "to_date", "description")})
	doc.set("conditions", [{"input": c["input"], "operator": c["operator"], "value": str(c.get("value") or "")} for c in d.get("conditions") or []])
	doc.set("actions", [{"action": a["action"], "parameter": a.get("parameter") or ""} for a in d.get("actions") or []])
	doc.save()
	# Desk fills Link fields such as Company from the user's defaults on insert – a blank scope must stay blank ("everyone")
	for f in ("company", "project", "employee"):
		if not d.get(f) and doc.get(f):
			doc.db_set(f, None, update_modified=False)
	new = _as_dict(doc.name)
	_log(doc.rule_name, "(new rule)" if is_new else old, f"[{new.mode}] {new.sentence}", reason)
	_engine().clear_cache()
	return new


@frappe.whitelist(methods=["POST"])
def delete_rule(name, reason=None):
	_check(edit=True)
	if not (reason or "").strip():
		frappe.throw(_("A reason is required"))
	r = _as_dict(name)
	frappe.delete_doc(DT, name, ignore_permissions=True)
	_log(r.rule_name, f"[{r.mode}] {r.sentence}", "(deleted)", reason)
	_engine().clear_cache()
	return {"deleted": name}


@frappe.whitelist(methods=["POST"])
def set_mode(name, mode, reason=None):
	_check(edit=True)
	if mode not in MODES:
		frappe.throw(_("Mode must be Active, Shadow or Off"))
	if not (reason or "").strip():
		frappe.throw(_("A reason is required"))
	doc = frappe.get_doc(DT, name)
	old = doc.mode
	doc.mode = mode
	doc.save()   # the controller runs validate_rule – Active is refused for actions that cannot run live yet
	_log(doc.rule_name, old, mode, reason)
	_engine().clear_cache()
	return _as_dict(name)


def evaluate(rule, ctx, employee=None):
	"""Pure evaluation: does the rule match this context? Returns {match, scope_ok, checks: [...]}."""
	e = frappe.db.get_value("Employee", employee, ["company", "custom_project", "designation", "department", "custom_dept_head_email"], as_dict=True) if employee else None
	scope_ok = True
	if e:
		scope_ok = (not rule.get("company") or rule["company"] == e.company) and (not rule.get("project") or rule["project"] == e.custom_project) \
			and (not rule.get("employee") or rule["employee"] == employee)
	derived = {}
	if e:
		derived = {"project": e.custom_project or "", "designation": e.designation or "", "department": e.department or "",
		           "employee": employee, "has_dept_head": "Yes" if e.custom_dept_head_email else "No"}
	checks = []
	for c in rule.get("conditions") or []:
		inp = INPUTS.get(c["input"], ("", "text", None))
		a = derived.get(c["input"], (ctx or {}).get(c["input"]))
		b = c.get("value")
		ok = False
		try:
			if inp[1] == "number":
				x, y = flt(a), flt(b)
				ok = {">": x > y, ">=": x >= y, "<": x < y, "<=": x <= y, "=": x == y, "!=": x != y}[c["operator"]]
			elif inp[1] == "time":
				ok = (str(a) > str(b)) if c["operator"] == "after" else (str(a) < str(b))
			else:
				A, B = str(a or "").lower(), str(b or "").lower()
				ok = {"is": A == B, "is not": A != B, "contains": B in A}[c["operator"]]
		except Exception:
			ok = False
		checks.append({"label": inp[0], "operator": c["operator"], "value": b, "sample": a, "ok": bool(ok)})
	cond = all(x["ok"] for x in checks) if rule.get("match") != "Any" else any(x["ok"] for x in checks)
	if not checks:
		cond = True
	return {"match": bool(scope_ok and cond), "scope_ok": scope_ok, "checks": checks}


@frappe.whitelist(methods=["POST"])
def test_rule(data, employee=None, sample=None):
	_check()
	d = frappe.parse_json(data)
	return evaluate(d, frappe.parse_json(sample) if sample else {}, employee)


# ------------------------------------------------------------------ setup (run once per site)
TEMPLATES = [
	{"rule_name": "NP II / 6J On Duty goes to the OD approver only", "trigger": "On Duty request", "match": "Any",
	 "conditions": [{"input": "project", "operator": "is", "value": "PROJ-0004"}, {"input": "project", "operator": "is", "value": "PROJ-0003"}],
	 "actions": [{"action": "approval", "parameter": "Dept Head"}, {"action": "skip", "parameter": "HR"}],
	 "description": "Today hardcoded: api.py:6855-7010 + site_config jew_od_approvers (Bharat Jha). Template – Off."},
	{"rule_name": "Late arrival: Half Day after 5 free late days", "trigger": "Daily attendance (nightly job)", "match": "All",
	 "conditions": [{"input": "late_minutes", "operator": ">", "value": "15"}, {"input": "late_count_month", "operator": ">", "value": "5"}],
	 "actions": [{"action": "status", "parameter": "Half Day"}],
	 "description": "Today hardcoded: api.py:88-96 (now also a setting under Late / early). Template – Off."},
	{"rule_name": "Sunday with no record counts as Present", "trigger": "Daily attendance (nightly job)", "match": "All",
	 "conditions": [{"input": "day_type", "operator": "is", "value": "Sunday"}, {"input": "punch_count_today", "operator": "=", "value": "0"}],
	 "actions": [{"action": "status", "parameter": "Present"}],
	 "description": "Today: site_config jew_sunday_default_present (now a setting under Sunday / holidays). Template – Off."},
]


def setup():
	for dt in ("jew_custom_rule_condition", "jew_custom_rule_action", "jew_custom_rule", "jew_custom_rule_run"):
		frappe.reload_doc("jew_hrms_mobile", "doctype", dt, force=True)
	frappe.db.commit()
	n = 0
	for t in TEMPLATES:
		if frappe.db.exists(DT, {"rule_name": t["rule_name"]}):
			continue
		doc = frappe.new_doc(DT)
		doc.update({k: t[k] for k in ("rule_name", "trigger", "match", "description")})
		doc.mode = "Off"
		doc.set("conditions", t["conditions"])
		doc.set("actions", t["actions"])
		doc.flags.ignore_permissions = True
		doc.insert()
		n += 1
	frappe.db.commit()
	print("custom rule doctypes synced; templates added:", n)

"""HR Rules Center – rule engine.

Runs the custom rules (JEW Custom Rule) at the HRMS trigger points in api.py:
  Shadow  – the rule is evaluated; when it matches, a "Would apply" line is written to JEW Custom Rule Run. Nothing else.
  Active  – the same, and its actions run. Only the safe actions run live for now: Block it with a message, Notify,
            Notify this email. Actions that change attendance, approvals or leave balances stay Shadow-only
            (rule_builder.validate_rule refuses Active for them).

Safety:
  * Does nothing unless site_config jew_hr_rules_live = 1 (other sites on the bench are untouched).
  * When no Shadow / Active rule exists for a trigger, fire() returns before building any context (one cached lookup).
  * fire() never raises. Any error is written to the Error Log and the HRMS flow carries on as before.
"""
import json

import frappe
from frappe.utils import add_days, cint, date_diff, flt, get_datetime, get_first_day, get_last_day, getdate, now_datetime, today

CACHE_KEY = "jew_custom_rules_engine_v1"
RUN_DT = "JEW Custom Rule Run"
REQUEST_TRIGGERS = {"Leave applied", "Late / early request", "On Duty request", "Regularization request"}
SCHEDULED_TRIGGERS = {"Daily attendance (nightly job)", "Request still pending (reminder job)"}
CONNECTED_TRIGGERS = {"Punch IN", "Punch OUT", "Any request"} | REQUEST_TRIGGERS | SCHEDULED_TRIGGERS
BLOCKABLE_TRIGGERS = {"Punch IN", "Punch OUT", "Any request"} | REQUEST_TRIGGERS
LIVE_ACTIONS = {"block", "notify", "notify_email"}


def is_on():
	return bool(frappe.conf.get("jew_hr_rules_live"))


def clear_cache():
	try:
		frappe.cache.delete_value(CACHE_KEY)
	except Exception:
		pass


def _load_rules():
	if not frappe.db.table_exists("JEW Custom Rule"):
		return []
	out = []
	for n in frappe.get_all("JEW Custom Rule", filters={"mode": ["in", ["Active", "Shadow"]]}, pluck="name"):
		d = frappe.get_doc("JEW Custom Rule", n)
		out.append({
			"name": d.name, "rule_name": d.rule_name, "trigger": d.trigger, "mode": d.mode, "match": d.match,
			"company": d.company or "", "project": d.project or "", "employee": d.employee or "",
			"from_date": str(d.from_date) if d.from_date else "", "to_date": str(d.to_date) if d.to_date else "",
			"conditions": [{"input": c.input, "operator": c.operator, "value": c.value} for c in d.conditions],
			"actions": [{"action": a.action, "parameter": a.parameter or ""} for a in d.actions],
		})
	return out


def _all_rules():
	return frappe.cache.get_value(CACHE_KEY, generator=_load_rules) or []


def rules_for(trigger, on_date=None):
	d = str(getdate(on_date or today()))
	wanted = {trigger} | ({"Any request"} if trigger in REQUEST_TRIGGERS else set())
	return [r for r in _all_rules() if r["trigger"] in wanted
	        and (not r["from_date"] or r["from_date"] <= d) and (not r["to_date"] or r["to_date"] >= d)]


def has_rules(trigger, on_date=None):
	if not is_on():
		return False
	try:
		return bool(rules_for(trigger, on_date))
	except Exception:
		return False


# ------------------------------------------------------------------ main entry
def fire(trigger, employee, ctx=None, ref_doctype=None, ref_name=None, for_date=None, once_per_day=False):
	"""Evaluate the trigger's Shadow / Active rules for one employee.

	ctx: dict or a callable returning the dict (only called when rules exist).
	Returns None when nothing ran, else {"blocked": message or None, "runs": n}. Never raises."""
	if not is_on():
		return None
	try:
		rules = rules_for(trigger, for_date)
		if not rules:
			return None
		from jew_hrms_mobile.rule_builder import ACTIONS, evaluate
		c = ctx() if callable(ctx) else dict(ctx or {})
		day = getdate(for_date or today())
		emp = frappe.db.get_value("Employee", employee, ["name", "employee_name", "custom_dept_head_email", "user_id",
		                                                  "company_email", "personal_email", "prefered_email"], as_dict=True) if employee else None
		blocked, runs = None, 0
		for r in rules:
			try:
				if once_per_day and frappe.db.exists(RUN_DT, {"rule": r["name"], "employee": employee or "", "for_date": day,
				                                               "reference_name": ref_name or ""}):
					continue
				res = evaluate(r, c, employee)
				if not res["match"]:
					continue
				acts = "; ".join(f"{ACTIONS.get(a['action'], (a['action'],))[0]}: {a['parameter']}".rstrip(": ") for a in r["actions"])
				outcome, msg = "Would apply", ""
				if r["mode"] == "Active":
					block, notes = _apply(r, emp, employee, trigger, res["checks"], ref_doctype, ref_name)
					outcome = "Blocked" if block else ("Partly applied" if any(n.startswith("not run") or n.startswith("failed") for n in notes) else "Applied")
					msg = "; ".join(notes)
					if block and not blocked:
						blocked = block
				_log_run(r, emp, employee, trigger, outcome, acts, res["checks"], msg, ref_doctype, ref_name, day)
				runs += 1
			except Exception:
				frappe.log_error(title=f"HR rule engine: {r.get('rule_name')}"[:140], message=frappe.get_traceback())
		return {"blocked": blocked, "runs": runs} if runs else None
	except Exception:
		frappe.log_error(title=f"HR rule engine: {trigger}"[:140], message=frappe.get_traceback())
		return None


def _log_run(r, emp, employee, trigger, outcome, acts, checks, msg, ref_doctype, ref_name, day):
	frappe.get_doc({
		"doctype": RUN_DT, "rule": r["name"], "rule_name": r["rule_name"], "trigger": trigger, "mode": r["mode"],
		"outcome": outcome, "employee": employee or None, "employee_name": (emp or {}).get("employee_name") or "",
		"for_date": day, "reference_doctype": ref_doctype or "", "reference_name": ref_name or "",
		"actions_text": acts, "checks": json.dumps(checks, default=str), "message": msg or "",
	}).insert(ignore_permissions=True)


# ------------------------------------------------------------------ live actions
def _apply(r, emp, employee, trigger, checks, ref_doctype, ref_name):
	block, notes = None, []
	for a in r["actions"]:
		k, p = a["action"], (a.get("parameter") or "").strip()
		try:
			if k == "block":
				if trigger in BLOCKABLE_TRIGGERS:
					block = p or "This is not allowed by an HR rule."
					notes.append("blocked")
				else:
					notes.append("not run: block is only possible on punches and requests")
			elif k == "notify":
				notes.append(_notify(p, r, emp, employee, trigger, checks, ref_doctype, ref_name))
			elif k == "notify_email":
				notes.append(_email([p], r, emp, employee, trigger, checks, ref_doctype, ref_name, p))
			else:
				notes.append(f"not run live yet: {k}")
		except Exception:
			frappe.log_error(title=f"HR rule engine action: {r.get('rule_name')}"[:140], message=frappe.get_traceback())
			notes.append(f"failed: {k}")
	return block, notes


def _text(r, emp, employee, trigger, checks):
	who = f"{(emp or {}).get('employee_name') or ''} ({employee})" if employee else "—"
	seen = "".join(f"<li>{frappe.utils.escape_html(c['label'])} {frappe.utils.escape_html(c['operator'])} "
	               f"{frappe.utils.escape_html(c['value'])} – seen: {frappe.utils.escape_html(c['sample'])}</li>" for c in checks)
	return (f"<p>HR rule <b>{frappe.utils.escape_html(r['rule_name'])}</b> matched.</p>"
	        f"<p>Employee: {frappe.utils.escape_html(who)}<br>When: {frappe.utils.escape_html(trigger)}</p>"
	        + (f"<ul>{seen}</ul>" if seen else "")
	        + "<p style='color:#888'>Sent by the HR Rules Center (custom rule, Active).</p>")


def _email(recipients, r, emp, employee, trigger, checks, ref_doctype, ref_name, label):
	recipients = sorted({x.strip() for x in recipients if x and "@" in x})
	if not recipients:
		return f"not run: no email for {label}"
	from jew_hrms_mobile import api
	frappe.sendmail(recipients=recipients, sender=api._hrms_sender_email(), subject=f"HR rule: {r['rule_name']} – {(emp or {}).get('employee_name') or employee or ''}"[:140],
	                message=_text(r, emp, employee, trigger, checks), reference_doctype=ref_doctype or None,
	                reference_name=ref_name or None, now=False)
	return f"emailed {label}"


def _notify(target, r, emp, employee, trigger, checks, ref_doctype, ref_name):
	from jew_hrms_mobile import api
	if target == "Employee":
		if not employee:
			return "not run: no employee"
		api._safe_insert_notification(employee, f"HR rule: {r['rule_name']}"[:140],
		                              f"The HR rule \"{r['rule_name']}\" applies to this {trigger.lower()}.", "Warning", ref_doctype or None, ref_name or None)
		return "notified Employee (in app)"
	if target == "Dept Head":
		return _email([(emp or {}).get("custom_dept_head_email")], r, emp, employee, trigger, checks, ref_doctype, ref_name, "Dept Head")
	if target == "HR":
		return _email(list(api._hr_emails() or []), r, emp, employee, trigger, checks, ref_doctype, ref_name, "HR")
	if target == "MD":
		return _email(list(api._md_emails() or []), r, emp, employee, trigger, checks, ref_doctype, ref_name, "MD")
	return f"not run: unknown target {target}"


# ------------------------------------------------------------------ context builders (called only when rules exist)
def _hhmm(v):
	if not v:
		return ""
	s = str(v)
	if " " in s:
		s = s.split(" ", 1)[1]
	return s[:5].rjust(5, "0") if ":" in s else s


def _minutes(t):
	try:
		h, m = str(t).split(":")[:2]
		return int(h) * 60 + int(float(m))
	except Exception:
		return None


def day_type(employee, d):
	from jew_hrms_mobile import api
	d = getdate(d)
	try:
		if api._np26_national_holidays(d, d):
			return "National holiday"
		if api._get_festival_exemption(d):
			return "Festival day"
	except Exception:
		pass
	if d.weekday() == 6:
		return "Sunday"
	company = frappe.db.get_value("Employee", employee, "company") if employee else None
	if company:
		hl = frappe.db.get_value("Company", company, "default_holiday_list")
		if hl and frappe.db.exists("Holiday", {"parent": hl, "holiday_date": d}):
			return "Holiday"
	return "Working day"


def _late_count_month(employee, d):
	from jew_hrms_mobile import api
	try:
		return cint(api._issue_count(employee, "Late Coming", d)) + cint(api._issue_count(employee, "Late Arrival", d))
	except Exception:
		return 0


def _shift_times(employee):
	from jew_hrms_mobile import api
	try:
		p = api._get_active_policy(employee=employee, shift=frappe.db.get_value("Employee", employee, "default_shift"))
		return (_minutes(p.shift_start_time), _minutes(p.shift_end_time)) if p else (None, None)
	except Exception:
		return (None, None)


def punch_context(employee, log_type, when, face_distance=None, distance_m=None, client_ts=None):
	when = get_datetime(when)
	d = when.date()
	start, end = _shift_times(employee)
	mins = when.hour * 60 + when.minute
	checkins = frappe.get_all("Employee Checkin", filters={"employee": employee, "time": ["between", [f"{d} 00:00:00", f"{d} 23:59:59"]]},
	                          fields=["log_type", "time"], order_by="time")
	ctx = {"punch_time": f"{when.hour:02d}:{when.minute:02d}", "punch_count_today": len(checkins), "day_type": day_type(employee, d),
	       "late_count_month": _late_count_month(employee, d), "face_distance": face_distance, "distance_m": distance_m,
	       "clock_drift_s": abs((now_datetime() - when).total_seconds()) if client_ts else 0}
	if log_type == "IN":
		ctx["late_minutes"] = max(mins - start, 0) if start is not None else 0
	else:
		ctx["early_minutes"] = max(end - mins, 0) if end is not None else 0
		first_in = next((c.time for c in checkins if c.log_type == "IN"), None)
		ctx["worked_hours"] = round((when - get_datetime(first_in)).total_seconds() / 3600, 2) if first_in else 0
	return ctx


def request_context(employee, kind, from_date=None, to_date=None, half_day=False, leave_type=None, at_time=None):
	d1 = getdate(from_date or today())
	d2 = getdate(to_date or d1)
	m1, m2 = get_first_day(d1), get_last_day(d1)
	count = 0
	try:
		if kind == "leave":
			count = frappe.db.count("Leave Application", {"employee": employee, "docstatus": ["<", 2], "from_date": ["between", [m1, m2]]})
		elif kind == "od":
			count = frappe.db.count("Attendance Request", {"employee": employee, "docstatus": ["<", 2], "from_date": ["between", [m1, m2]]})
		elif kind == "late_early":
			count = frappe.db.count("JEW Late Early Application", {"employee": employee, "application_date": ["between", [m1, m2]], "status": ["!=", "Rejected"]})
		elif kind == "regularization":
			count = frappe.db.count("JEW Attendance Regularization", {"employee": employee, "attendance_date": ["between", [m1, m2]]})
	except Exception:
		count = 0
	ctx = {"request_count_month": count, "backdated_days": max(date_diff(getdate(today()), d1), 0), "day_type": day_type(employee, d1),
	       "leave_days": 0.5 if half_day else date_diff(d2, d1) + 1, "late_count_month": _late_count_month(employee, d1)}
	if leave_type:
		ctx["leave_type"] = leave_type
	if at_time:
		ctx["punch_time"] = _hhmm(at_time)
	return ctx


def daily_context(employee, d):
	checkins = frappe.get_all("Employee Checkin", filters={"employee": employee, "time": ["between", [f"{d} 00:00:00", f"{d} 23:59:59"]]},
	                          fields=["log_type", "time"], order_by="time")
	ins = [c.time for c in checkins if c.log_type == "IN"]
	outs = [c.time for c in checkins if c.log_type == "OUT"]
	start, end = _shift_times(employee)
	ctx = {"punch_count_today": len(checkins), "day_type": day_type(employee, d), "late_count_month": _late_count_month(employee, d),
	       "late_minutes": 0, "early_minutes": 0, "worked_hours": 0}
	if ins:
		t = get_datetime(ins[0])
		ctx["punch_time"] = f"{t.hour:02d}:{t.minute:02d}"
		if start is not None:
			ctx["late_minutes"] = max(t.hour * 60 + t.minute - start, 0)
	if outs:
		t = get_datetime(outs[-1])
		if end is not None:
			ctx["early_minutes"] = max(end - (t.hour * 60 + t.minute), 0)
		if ins:
			ctx["worked_hours"] = round((t - get_datetime(ins[0])).total_seconds() / 3600, 2)
	return ctx


# ------------------------------------------------------------------ scheduled triggers
def run_daily(for_date=None):
	"""Nightly: evaluate 'Daily attendance (nightly job)' rules for every active employee in their scope, for yesterday.
	Called at the end of api.process_missing_attendance; also safe to run by hand. One run line per rule / employee / day."""
	if not is_on():
		return {"skipped": "switch off"}
	d = getdate(for_date or add_days(today(), -1))
	rules = rules_for("Daily attendance (nightly job)", d)
	if not rules:
		return {"rules": 0}
	emps = frappe.get_all("Employee", filters={"status": "Active"}, fields=["name", "company", "custom_project"])
	n = 0
	for e in emps:
		if not any((not r["company"] or r["company"] == e.company) and (not r["project"] or r["project"] == e.custom_project)
		           and (not r["employee"] or r["employee"] == e.name) for r in rules):
			continue
		res = fire("Daily attendance (nightly job)", e.name, lambda e=e: daily_context(e.name, d), for_date=d, once_per_day=True)
		n += (res or {}).get("runs", 0)
	frappe.db.commit()
	return {"date": str(d), "rules": len(rules), "runs": n}


# ------------------------------------------------------------------ page API
@frappe.whitelist()
def list_runs(rule=None, limit=100):
	from jew_hrms_mobile.hr_rules_center import _check
	_check()
	if not frappe.db.table_exists(RUN_DT):
		return []
	filters = {"rule": rule} if rule else {}
	rows = frappe.get_all(RUN_DT, filters=filters, fields=["name", "rule", "rule_name", "trigger", "mode", "outcome", "employee", "employee_name",
	                                                     "for_date", "reference_doctype", "reference_name", "actions_text", "checks", "message", "creation"],
	                      order_by="creation desc", limit_page_length=min(cint(limit) or 100, 500))
	for r in rows:
		try:
			r.checks = json.loads(r.checks or "[]")
		except Exception:
			r.checks = []
	return rows

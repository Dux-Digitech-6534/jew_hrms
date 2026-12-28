"""Daily project attendance mail (e.g. 6J Chhatarpur): TODAY so far + the PREVIOUS DAY, as an HTML mail with an Excel attached.

Who gets what lives in site_config `jew_project_daily_mail`:
    [{"project": "PROJ-0003", "recipients": ["someone@example.com"]}]
    18 Dec 2026: several projects in ONE mail and ONE Excel (a Today + Last day sheet per project):
    [{"projects": ["PROJ-0003", "PROJ-0004"], "recipients": ["someone@example.com"]}]
    28 Dec 2026: these reports go from the "JEW" Email Account, not from "HRMS" like the other HRMS mails: see _sender().
The Server Script "JEW Project Daily Attendance Mail" (Scheduler Event, Cron 0 14 * * * = 2:00 PM Asia/Kolkata) calls run_scheduled().
Statuses come from punch_audit._report(), so the mail matches the Punch audit page (Mark IN/OUT, late, leave, half day, on duty).
"""

import frappe
from frappe.utils import add_days, escape_html, formatdate, getdate, now_datetime, today

CONF_KEY = "jew_project_daily_mail"
MAIL_ACCOUNT = "JEW"   # Email Account the daily reports are sent from
STATUS = {"P": "Present", "HD": "Half day", "A": "Absent", "L": "Leave", "OD": "On duty", "H": "Holiday", "WO": "Week off"}
TODAY_ORDER = ["Present", "Not punched yet", "Leave", "Half day", "On duty", "Holiday", "Week off", "Absent"]
DAY_ORDER = ["Present", "Half day", "Absent", "Leave", "On duty", "Holiday", "Week off", "Not tracked yet"]


def _day_rows(project, d, is_today, res=None):
	"""One row per employee of `project` for day `d` (everyone the Punch audit report shows for that day). `res` = an
	already built punch_audit._report for that day (several projects in one mail share it)."""
	from jew_hrms_mobile import punch_audit as pa

	ids = set(frappe.get_all("Employee", filters={"custom_project": project}, pluck="name"))
	if not ids:
		return []
	if res is None:
		res = pa._report("month", d, d, str(d))
	ds = str(d)
	rows = []
	for e in res["employees"]:
		if e["id"] not in ids:
			continue
		c = (res["cells"].get(e["id"]) or {}).get(ds) or {}
		if e.get("left") and not c:
			continue          # left before this day
		code = c.get("s") or ""
		status = STATUS.get(code) or ("Not punched yet" if is_today else "Not tracked yet")
		note = []
		if c.get("lt"):
			note.append(c["lt"])
		if code == "HD" and c.get("hr"):
			note.append(c["hr"])
		if c.get("od"):
			note.append("On duty: " + c["od"])
		if c.get("lp"):
			note.append("Leave pending: " + c["lp"])
		if c.get("odp"):
			note.append("On duty pending")
		if c.get("i"):
			note.append("Mark Out missing")
		if code == "A" and c.get("nr"):
			note.append("No punch, no leave")
		rows.append({
			"id": e["id"], "name": e["name"], "desig": e.get("desig") or "", "status": status,
			"in": c.get("in") or "", "out": c.get("out") or "",
			"hrs": round(c["m"] / 60.0, 2) if c.get("m") else "",
			"late": c.get("late") or "", "early": c.get("early") or "", "note": "; ".join(note),
		})
	rows.sort(key=lambda r: r["name"].lower())
	return rows


def _counts(rows, order):
	cnt = {}
	for r in rows:
		cnt[r["status"]] = cnt.get(r["status"], 0) + 1
	return [(k, cnt[k]) for k in order if cnt.get(k)] + [(k, v) for k, v in cnt.items() if k not in order]


CELL = "border:1px solid #d0d5dd;padding:4px 7px;font-size:12.5px;"
HEAD = CELL + "background:#4f46e5;color:#fff;text-align:left;"
COLORS = {"Present": "#067647", "Not punched yet": "#b42318", "Absent": "#b42318", "Leave": "#6941c6", "Half day": "#b54708",
          "On duty": "#175cd3", "Holiday": "#475467", "Week off": "#475467", "Not tracked yet": "#475467"}


def _table(rows, cols):
	h = "".join('<th style="%s">%s</th>' % (HEAD, escape_html(t)) for t, _k in cols)
	body = []
	for i, r in enumerate(rows, 1):
		tds = []
		for _t, k in cols:
			v = i if k == "sn" else r.get(k, "")
			style = CELL + ("color:%s;font-weight:600;" % COLORS.get(v, "#101828") if k == "status" else "")
			tds.append('<td style="%s">%s</td>' % (style, escape_html(str(v))))
		body.append("<tr>%s</tr>" % "".join(tds))
	return '<table style="border-collapse:collapse;margin:6px 0 18px 0;">%s%s</table>' % ("<tr>%s</tr>" % h, "".join(body))


def _summary(counts):
	return " &nbsp;·&nbsp; ".join('<b style="color:%s">%s: %d</b>' % (COLORS.get(k, "#101828"), escape_html(k), v) for k, v in counts)


TODAY_COLS = [("S.No", "sn"), ("Emp ID", "id"), ("Name", "name"), ("Designation", "desig"), ("Status", "status"), ("Mark In", "in"),
              ("Late (min)", "late"), ("Note", "note")]
DAY_COLS = [("S.No", "sn"), ("Emp ID", "id"), ("Name", "name"), ("Designation", "desig"), ("Status", "status"), ("Mark In", "in"),
            ("Mark Out", "out"), ("Hours", "hrs"), ("Late (min)", "late"), ("Early (min)", "early"), ("Note", "note")]


def build(project, on_date=None):
	"""(subject, html, xlsx bytes, file name) for `project`: `on_date` (default today) so far + the day before."""
	from jew_hrms_mobile import punch_audit as pa

	d = getdate(on_date or today())
	y = add_days(d, -1)
	title = frappe.db.get_value("Project", project, "project_name") or project
	t_rows, y_rows = _day_rows(project, d, True), _day_rows(project, y, False)
	at = now_datetime().strftime("%H:%M")
	html = (
		'<div style="font-family:Arial,sans-serif;color:#101828;">'
		'<p>Namaste,</p><p><b>{title}</b> attendance report.</p>'
		'<h3 style="margin:14px 0 4px 0;">1. Daily attendance: today, {d} (till {at})</h3><p style="margin:2px 0;">{ts}</p>{tt}'
		'<h3 style="margin:14px 0 4px 0;">2. Last day attendance: {y}</h3><p style="margin:2px 0;">{ys}</p>{yt}'
		'<p style="color:#667085;font-size:12px;">The same data is attached as Excel. Auto mail from JEW HRMS, sent every day at 2:00 PM.<br>Regards,<br>HR</p>'
		"</div>"
	).format(title=escape_html(title), d=formatdate(d, "dd-mm-yyyy"), at=at, y=formatdate(y, "dd-mm-yyyy"),
	         ts=_summary(_counts(t_rows, TODAY_ORDER)), tt=_table(t_rows, TODAY_COLS),
	         ys=_summary(_counts(y_rows, DAY_ORDER)), yt=_table(y_rows, DAY_COLS))

	def sheet(rows, cols):
		out = [[t for t, _k in cols]]
		for i, r in enumerate(rows, 1):
			out.append([i if k == "sn" else r.get(k, "") for _t, k in cols])
		return out

	xlsx = pa._xlsx_book([
		("Today %s" % formatdate(d, "dd-mm-yyyy"), sheet(t_rows, TODAY_COLS), [6, 14, 28, 22, 16, 10, 10, 40], "A2"),
		("Last day %s" % formatdate(y, "dd-mm-yyyy"), sheet(y_rows, DAY_COLS), [6, 14, 28, 22, 14, 10, 10, 8, 10, 10, 40], "A2"),
	])
	subject = "{0} - Daily Attendance {1} & Last Day {2}".format(title, formatdate(d, "dd-mm-yyyy"), formatdate(y, "dd-mm-yyyy"))
	fname = "{0}_Attendance_{1}.xlsx".format("".join(ch if ch.isalnum() else "_" for ch in title).strip("_"), formatdate(d, "dd-mm-yyyy"))
	return subject, html, xlsx, fname


def _sheet_name(title, what, day):
	bad = '[]:*?/\\'
	t = "".join(ch for ch in title if ch not in bad).strip()
	return ("%s %s %s" % (t[:13].strip(), what, formatdate(day, "dd-mm")))[:31]


def build_many(projects, on_date=None):
	"""Several projects in ONE mail: (subject, html, xlsx bytes, file name). The mail has a section per project, the Excel a
	"Today" and a "Last day" sheet per project. A single project gives the same mail as build()."""
	from jew_hrms_mobile import punch_audit as pa

	projects = [p for p in (projects or []) if p]
	if len(projects) == 1:
		return build(projects[0], on_date)
	d = getdate(on_date or today())
	y = add_days(d, -1)
	res_d, res_y = pa._report("month", d, d, str(d)), pa._report("month", y, y, str(y))
	at = now_datetime().strftime("%H:%M")
	titles, parts, sheets = [], [], []

	def sheet(rows, cols):
		out = [[t for t, _k in cols]]
		for i, r in enumerate(rows, 1):
			out.append([i if k == "sn" else r.get(k, "") for _t, k in cols])
		return out

	for n, project in enumerate(projects, 1):
		title = frappe.db.get_value("Project", project, "project_name") or project
		titles.append(title)
		t_rows, y_rows = _day_rows(project, d, True, res_d), _day_rows(project, y, False, res_y)
		# counts only in the mail body (a long body is cut by Gmail above ~100 KB); every name is in the Excel
		parts.append(
			'<h3 style="margin:18px 0 4px 0;color:#4f46e5;">{n}. {title} ({cnt} staff)</h3>'
			'<p style="margin:2px 0;">Today, {d} (till {at}): {ts}</p>'
			'<p style="margin:2px 0;">Last day, {y}: {ys}</p>'.format(
				n=n, title=escape_html(title), cnt=len(t_rows), d=formatdate(d, "dd-mm-yyyy"), at=at, y=formatdate(y, "dd-mm-yyyy"),
				ts=_summary(_counts(t_rows, TODAY_ORDER)), ys=_summary(_counts(y_rows, DAY_ORDER))))
		sheets.append((_sheet_name(title, "Today", d), sheet(t_rows, TODAY_COLS), [6, 14, 28, 22, 16, 10, 10, 40], "A2"))
		sheets.append((_sheet_name(title, "Last day", y), sheet(y_rows, DAY_COLS), [6, 14, 28, 22, 14, 10, 10, 8, 10, 10, 40], "A2"))
	names = " + ".join(titles)
	html = (
		'<div style="font-family:Arial,sans-serif;color:#101828;">'
		'<p>Namaste,</p><p><b>{names}</b> attendance report.</p>{parts}'
		'<p style="margin-top:14px;"><b>Mark In / Mark Out, hours, late / early and notes of every employee are in the attached Excel</b>'
		'(a Today and a Last day sheet for each project).</p>'
		'<p style="color:#667085;font-size:12px;">'
		'Auto mail from JEW HRMS, sent every day at 2:00 PM.<br>Regards,<br>HR</p></div>'
	).format(names=escape_html(names), parts="".join(parts))
	subject = "{0} - Daily Attendance {1} & Last Day {2}".format(names, formatdate(d, "dd-mm-yyyy"), formatdate(y, "dd-mm-yyyy"))
	fname = "{0}_Attendance_{1}.xlsx".format("".join(ch if ch.isalnum() else "_" for ch in "_".join(titles)).strip("_"), formatdate(d, "dd-mm-yyyy"))
	return subject, html, pa._xlsx_book(sheets), fname


def _sender():
	"""Address the daily reports are sent from: the MAIL_ACCOUNT Email Account, or the HRMS account if that one is gone / off.
	The HRMS account runs into Gmail's sending limit almost every day. A report it accepted 1-2 seconds before the limit error
	was "Sent" in the Email Queue but the reader did not get it (24 and 28 Dec 2026). email_failover still backs up both."""
	from jew_hrms_mobile import api

	return frappe.db.get_value("Email Account", {"name": MAIL_ACCOUNT, "enable_outgoing": 1}, "email_id") or api._hrms_sender_email()


def send(project, recipients, on_date=None):
	"""`project` = one project, or a list of projects that go together in one mail / one Excel (18 Dec 2026)."""
	recipients = [r.strip() for r in (recipients or []) if r and "@" in r]
	if not recipients:
		return None
	projects = list(project) if isinstance(project, (list, tuple)) else [project]
	subject, html, xlsx, fname = build_many(projects, on_date)
	frappe.sendmail(recipients=recipients, subject=subject, message=html, sender=_sender(),
	                attachments=[{"fname": fname, "fcontent": xlsx}], reference_doctype="Project", reference_name=projects[0])
	return {"project": projects, "sent_to": recipients, "subject": subject}


@frappe.whitelist()
def run_scheduled():
	"""Send every mail configured in site_config jew_project_daily_mail. Called by the Server Script at 2:00 PM."""
	frappe.only_for("System Manager")
	out = []
	for entry in frappe.conf.get(CONF_KEY) or []:
		try:
			res = send(entry.get("projects") or entry.get("project"), entry.get("recipients"))
			if res:
				out.append(res)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW project daily attendance mail failed ({0})".format(entry.get("projects") or entry.get("project")))
	return out

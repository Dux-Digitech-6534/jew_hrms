import frappe
from frappe import _
from frappe.model.document import Document


class JEWAttendanceModificationLog(Document):
	"""Append-only audit trail of manual attendance changes: an entry can never be edited or deleted."""

	def validate(self):
		if not self.is_new():
			frappe.throw(_("Attendance modification history cannot be changed."))

	def on_trash(self):
		frappe.throw(_("Attendance modification history cannot be deleted."))

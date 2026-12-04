import frappe
from frappe.model.document import Document


class JEWRulesChangeLog(Document):
	def validate(self):
		if not self.is_new():
			frappe.throw("Change Log entries cannot be edited")

	def on_trash(self):
		if frappe.session.user != "Administrator":
			frappe.throw("Change Log entries cannot be deleted")

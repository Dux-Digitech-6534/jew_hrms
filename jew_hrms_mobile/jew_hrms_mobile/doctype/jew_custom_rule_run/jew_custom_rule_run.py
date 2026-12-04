import frappe
from frappe.model.document import Document


class JEWCustomRuleRun(Document):
	def validate(self):
		if not self.is_new():
			frappe.throw("Rule run entries cannot be edited")

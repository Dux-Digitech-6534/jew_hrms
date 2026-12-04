import frappe
from frappe.model.document import Document
from frappe.utils import getdate

LEVEL_FIELD = {"Company": "company", "Project": "project", "Employee": "employee"}
LEVEL_CODE = {"Company": "C", "Project": "P", "Employee": "E"}


class JEWRuleOverride(Document):
	def validate(self):
		from jew_hrms_mobile.rules import validate_value
		from jew_hrms_mobile.rules_registry import REGISTRY

		rule = REGISTRY.get(self.rule_key)
		if not rule:
			frappe.throw(f"Unknown rule: {self.rule_key}")
		self.rule_label = rule.label
		if LEVEL_CODE[self.level] not in (rule.levels or ""):
			frappe.throw(f"{rule.label} cannot be set per {self.level.lower()}")
		target_field = LEVEL_FIELD[self.level]
		if not self.get(target_field):
			frappe.throw(f"Select the {self.level.lower()}")
		for f in LEVEL_FIELD.values():  # keep only the target of this level
			if f != target_field:
				self.set(f, None)
		if self.level != "Employee":
			self.employee_name = None
		if self.to_date and getdate(self.to_date) < getdate(self.from_date):
			frappe.throw("Effective To is before Effective From")
		if not (self.reason or "").strip():
			frappe.throw("A reason is required")
		validate_value(rule, self.value)
		if self.is_active:
			clash = frappe.db.get_value("JEW Rule Override", {
				"rule_key": self.rule_key, "level": self.level, target_field: self.get(target_field),
				"is_active": 1, "from_date": self.from_date, "name": ("!=", self.name)})
			if clash:
				frappe.throw(f"An active override for this rule and {self.level.lower()} already starts on {self.from_date} ({clash})")

	def on_update(self):
		from jew_hrms_mobile.rules import clear_cache
		clear_cache()

	def on_trash(self):
		from jew_hrms_mobile.rules import clear_cache
		clear_cache()

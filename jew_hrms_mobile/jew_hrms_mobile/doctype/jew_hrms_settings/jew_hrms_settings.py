import frappe
from frappe.model.document import Document


class JEWHRMSSettings(Document):
	def validate(self):
		from jew_hrms_mobile.rules import validate_value
		from jew_hrms_mobile.rules_registry import REGISTRY
		seen = set()
		for row in self.rule_values:
			rule = REGISTRY.get(row.rule_key)
			if not rule:
				frappe.throw(f"Row {row.idx}: unknown rule {row.rule_key}")
			if row.rule_key in seen:
				frappe.throw(f"Row {row.idx}: {rule.label} is listed twice")
			seen.add(row.rule_key)
			row.label = rule.label
			validate_value(rule, row.value)

	def on_update(self):
		from jew_hrms_mobile.rules import clear_cache
		clear_cache()

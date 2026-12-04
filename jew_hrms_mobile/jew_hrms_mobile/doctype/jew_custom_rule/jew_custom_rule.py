import frappe
from frappe.model.document import Document


class JEWCustomRule(Document):
	def validate(self):
		from jew_hrms_mobile.rule_builder import validate_rule
		validate_rule({"rule_name": self.rule_name, "trigger": self.trigger, "mode": self.mode, "match": self.match,
			"conditions": [c.as_dict() for c in self.conditions], "actions": [a.as_dict() for a in self.actions]})

	def on_update(self):
		from jew_hrms_mobile import rule_engine
		rule_engine.clear_cache()

	def on_trash(self):
		from jew_hrms_mobile import rule_engine
		rule_engine.clear_cache()

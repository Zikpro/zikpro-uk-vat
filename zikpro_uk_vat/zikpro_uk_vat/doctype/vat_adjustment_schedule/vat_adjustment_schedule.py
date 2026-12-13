"""VAT Adjustment Schedule — a forward plan that GENERATES VAT Adjustments.

Models the recurring/time-triggered UK adjustments (bad-debt relief 6-month
trigger, capital goods scheme intervals, partial-exemption annual true-up) as
ERPNext's Asset Depreciation Schedule does: a submitted plan whose entries are
materialised into actual VAT Adjustments when their trigger date arrives (see
zikpro_uk_vat.vat_adjustment_schedule.generate_due_adjustments, run daily).

See [[project-uk-mtd-vat-ledger-design]].
"""

import frappe
from frappe.model.document import Document
from frappe.utils import flt

from zikpro_uk_vat.cockpit import amount_problem, wrong_company

_DERIVED_BOXES = ("Box 3", "Box 5")


class VATAdjustmentSchedule(Document):
	def validate(self):
		if self.vat_box in _DERIVED_BOXES:
			frappe.throw(frappe._("Box 3 and Box 5 are calculated automatically — schedule Box 1, 2, 4, 6 or 7."))
		problem = amount_problem(flt(self.amount)) or wrong_company(self.reference_doctype, self.reference_name, self.company)
		if problem:
			frappe.throw(frappe._(problem))

	def on_cancel(self):
		# Cancelling the plan reverses every adjustment it produced (which unwinds their effect
		# on the boxes + clears their ledger events): the first one, and any bad-debt relief since
		# repaid or taken again. Leaving a repayment behind would understate Box 4.
		from zikpro_uk_vat.vat_adjustment_schedule import later_adjustments
		names = [a.name for a in later_adjustments(self)] if self.reference_name else []
		for name in [*names, self.generated_adjustment]:
			if name and frappe.db.get_value("VAT Adjustment", name, "docstatus") == 1:
				adjustment = frappe.get_doc("VAT Adjustment", name)
				adjustment.flags.ignore_permissions = self.flags.ignore_permissions
				adjustment.cancel()
		self.db_set("status", "Cancelled")

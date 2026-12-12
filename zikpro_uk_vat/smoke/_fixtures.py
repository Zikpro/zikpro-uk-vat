"""What the verify_* scripts need, taken from the site they run on. They used to name one
developer's demo company, so they failed everywhere else and nobody noticed."""

import frappe

from zikpro_uk_vat import cockpit as ck


def company():
	return frappe.db.get_single_value("Global Defaults", "default_company")


def vat_account():
	return ck.vat_accounts(ck.OUTPUT_VAT)[0]


def customer():
	return frappe.db.get_value("Customer", {"disabled": 0}, "name")


def item(line="none"):
	"""One service item per kind of line: ERPNext refuses the same item twice on an invoice."""
	code = f"VAT-VERIFY {line or 'none'}"
	if not frappe.db.exists("Item", code):
		frappe.get_doc({"doctype": "Item", "item_code": code, "item_name": code, "is_stock_item": 0, "stock_uom": "Nos",
						"item_group": frappe.db.get_value("Item Group", {"is_group": 0}, "name")}).insert(
			ignore_permissions=True)
	return code


def tax_template(title, rate):
	title = f"Verify {title}"
	name = frappe.db.get_value("Item Tax Template", {"title": title, "company": company()}, "name")
	if name:
		return name
	doc = frappe.get_doc({"doctype": "Item Tax Template", "title": title, "company": company(),
						  "taxes": [{"tax_type": vat_account(), "tax_rate": rate}]})
	return doc.insert(ignore_permissions=True).name

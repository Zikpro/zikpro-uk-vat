"""Point sandbox connections at the sandbox broker's own domain.

"Get sandbox access" used to store the broker's hosting address. The broker answers on both, but only
the domain follows it when it moves to another server.
"""

import frappe

OLD = "https://zikops.frappe.cloud"
NEW = "https://oauth.ziktax.com"


def execute():
	for row in frappe.get_all("VAT Settings", fields=["name", "broker_url"]):
		if (row.broker_url or "").rstrip("/") == OLD:
			frappe.db.set_value("VAT Settings", row.name, "broker_url", NEW, update_modified=False)

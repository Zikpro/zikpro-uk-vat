"""The app reaches each broker by our own domain, so a broker can move server.

* prove_broker_addresses_are_our_own   neither broker address is a hosting address
* prove_old_sandbox_address_is_moved   the patch changes only the old sandbox address, and is safe twice
"""

from urllib.parse import urlparse

import frappe


def _done(label, res):
	print(f"{label} {sum(1 for v in res.values() if v)}/{len(res)}: {res}", flush=True)
	return res


def prove_broker_addresses_are_our_own():
	from zikpro_uk_vat import cockpit

	res = {}
	for name in ("DEFAULT_BROKER_URL", "SANDBOX_BROKER_URL"):
		url = urlparse(getattr(cockpit, name))
		res[name] = url.scheme == "https" and url.netloc.endswith(".ziktax.com")
	return _done("BROKER ADDRESS PROOF", res)


def prove_old_sandbox_address_is_moved():
	from zikpro_uk_vat import cockpit
	from zikpro_uk_vat.patches.v1_0 import sandbox_broker_own_domain as patch

	name = cockpit._connection()["settings"]
	saved = frappe.db.get_value("VAT Settings", name, "broker_url")
	cases = {
		"old_address": ("https://zikops.frappe.cloud", cockpit.SANDBOX_BROKER_URL),
		"old_address_with_slash": ("https://zikops.frappe.cloud/", cockpit.SANDBOX_BROKER_URL),
		"live_broker_untouched": ("https://auth.ziktax.com", "https://auth.ziktax.com"),
		"other_broker_untouched": ("https://broker.example.com", "https://broker.example.com"),
		"empty_untouched": (None, None),
	}
	res = {}
	try:
		for label, (before, after) in cases.items():
			frappe.db.set_value("VAT Settings", name, "broker_url", before)
			patch.execute()
			patch.execute()
			res[label] = (frappe.db.get_value("VAT Settings", name, "broker_url") or None) == after
	finally:
		frappe.db.set_value("VAT Settings", name, "broker_url", saved)
	return _done("SANDBOX ADDRESS MOVE PROOF", res)
